"""Reconciled accessible PDF, formula-safe Excel (.xlsx), and JSON revision reports (Stage 9)."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
from typing import Any

import openpyxl
import pikepdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from ..accessible_export import apply_accessible_tagging
from ..edit_copy_io import _publish_exclusively
from .descriptors import RevisionInputError

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_MAX_SAFE_EXCEL_DIGITS = 15


def excel_safe_str(value: Any) -> str:
    """Neutralize spreadsheet formula injection while preserving display text."""
    s = "" if value is None else str(value)
    if s and s[0] in _FORMULA_PREFIXES:
        return "'" + s
    return s


def _build_reconciled_counts(
    alignment: dict[str, Any],
    financial_findings: list[dict[str, Any]] | None = None,
    rollforward_preview: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    summary = alignment.get("summary", {})
    return {
        "beforePages": int(alignment.get("beforePageCount", 0)),
        "afterPages": int(alignment.get("afterPageCount", 0)),
        "matchedPages": int(summary.get("matchedCount", len(alignment.get("mappings", [])))),
        "groupCount": int(summary.get("groupCount", len(alignment.get("groups", [])))),
        "addedPages": int(summary.get("addedCount", len(alignment.get("added", [])))),
        "removedPages": int(summary.get("removedCount", len(alignment.get("removed", [])))),
        "unresolvedItems": int(summary.get("unresolvedCount", len(alignment.get("unresolved", [])))),
        "financialFindings": len(financial_findings or []),
        "rollforwardItems": len((rollforward_preview or {}).get("items", [])),
        "reviewerDecisions": len(decisions or []),
    }


def preview_report_summary(
    alignment: dict[str, Any],
    *,
    financial_findings: list[dict[str, Any]] | None = None,
    rollforward_preview: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return exact counts and included sections BEFORE writing any report file."""
    counts = _build_reconciled_counts(alignment, financial_findings, rollforward_preview, decisions)
    return {
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
        "counts": counts,
        "sections": [
            "Document Identity & Limitations",
            "Reconciled Counts Summary",
            "Page Mappings",
            "Unresolved / Ambiguous Items",
            "Financial Schedule Findings",
            "Rollforward Inventory",
            "Reviewer Decision History",
        ],
        "embedsEditableSession": False,
        "autoPrintsOrSends": False,
    }


def _atomic_write_new(dest: Path, data: bytes) -> str:
    dest = dest.expanduser().resolve()
    if os.path.lexists(dest):
        raise RevisionInputError("OUTPUT_EXISTS", f"Destination already exists: {dest.name}")
    tmp_name: str | None = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".lpdf-rev-report-", dir=dest.parent)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_exclusively(tmp_name, dest)
    except FileExistsError:
        raise RevisionInputError("OUTPUT_EXISTS", f"Destination already exists: {dest.name}") from None
    except OSError as exc:
        raise RevisionInputError("WRITE_FAILED", f"Could not write report: {type(exc).__name__}") from None
    finally:
        if tmp_name:
            Path(tmp_name).unlink(missing_ok=True)
    return str(dest)


def _ensure_embedded_fonts() -> tuple[str, str]:
    """Register open-licensed Liberation Sans TrueType fonts so PDFs embed every glyph."""
    reg_name, bold_name = "LedgerLibSans", "LedgerLibSans-Bold"
    registered = set(pdfmetrics.getRegisteredFontNames())
    if reg_name in registered and bold_name in registered:
        return reg_name, bold_name
    repo_root = Path(__file__).resolve().parents[3]
    candidates = [
        repo_root / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts",
        repo_root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts",
    ]
    for base in candidates:
        reg_path = base / "LiberationSans-Regular.ttf"
        bold_path = base / "LiberationSans-Bold.ttf"
        if reg_path.is_file() and bold_path.is_file():
            pdfmetrics.registerFont(TTFont(reg_name, str(reg_path)))
            pdfmetrics.registerFont(TTFont(bold_name, str(bold_path)))
            return reg_name, bold_name
    raise RevisionInputError(
        "MISSING_EMBEDDED_FONT",
        "LiberationSans TrueType fonts not found under pdfjs standard_fonts; refusing unembedded PDF/UA report.",
    )


def _build_pdf_bytes(payload: dict[str, Any]) -> bytes:
    font_regular, font_bold = _ensure_embedded_fonts()
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1, initialFontName=font_regular, initialFontSize=9)
    c.setTitle("LedgerPDF Revision Comparison Report")
    y = 740
    c.setFont(font_bold, 15)
    c.drawString(54, y, "LedgerPDF Revision Comparison Report")
    y -= 20
    c.setFont(font_regular, 9)
    c.drawString(54, y, f"Before SHA-256: {payload['beforeSha256']}")
    y -= 13
    c.drawString(54, y, f"After SHA-256:  {payload['afterSha256']}")
    y -= 18
    c.setFont(font_bold, 11)
    c.drawString(54, y, "Reconciled Summary Counts")
    y -= 15
    c.setFont(font_regular, 9)
    for k, v in payload["counts"].items():
        c.drawString(64, y, f"{k}: {v}")
        y -= 13
        if y < 60:
            c.showPage()
            y = 740
            c.setFont(font_regular, 9)

    y -= 8
    c.setFont(font_bold, 11)
    c.drawString(54, y, f"Page Mappings ({len(payload['mappings'])})")
    y -= 14
    c.setFont(font_regular, 8)
    for m in payload["mappings"][:120]:
        line = f"p.{m['beforePage']+1} ({m.get('beforeLabel','')}) -> p.{m['afterPage']+1} ({m.get('afterLabel','')}) | {m['kind']} | score={m['score']} | {m['status']}"
        c.drawString(64, y, line[:110])
        y -= 11
        if y < 60:
            c.showPage()
            y = 740
            c.setFont(font_regular, 8)

    c.showPage()
    c.save()
    raw = buf.getvalue()
    # Apply accessible PDF/UA-1 structural tagging (no embedded session, no original content)
    with pikepdf.open(BytesIO(raw)) as pdf:
        apply_accessible_tagging(pdf, title="LedgerPDF Revision Comparison Report", lang="en-US")
        out = BytesIO()
        pdf.save(out, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        return out.getvalue()


def _build_xlsx_bytes(payload: dict[str, Any]) -> bytes:
    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum.append(["Metric", "Value"])
    ws_sum.append(["Before SHA-256", excel_safe_str(payload["beforeSha256"])])
    ws_sum.append(["After SHA-256", excel_safe_str(payload["afterSha256"])])
    for k, v in payload["counts"].items():
        ws_sum.append([excel_safe_str(k), int(v)])
    ws_sum.auto_filter.ref = ws_sum.dimensions

    ws_map = wb.create_sheet("Mappings")
    ws_map.append(["Before Page", "Before Label", "After Page", "After Label", "Kind", "Status", "Score", "Confidence", "Explanation"])
    for m in payload["mappings"]:
        ws_map.append([
            int(m["beforePage"]) + 1,
            excel_safe_str(m.get("beforeLabel", "")),
            int(m["afterPage"]) + 1,
            excel_safe_str(m.get("afterLabel", "")),
            excel_safe_str(m["kind"]),
            excel_safe_str(m["status"]),
            float(m["score"]),
            excel_safe_str(m["confidence"]),
            excel_safe_str(m.get("explanation", "")),
        ])
    ws_map.auto_filter.ref = ws_map.dimensions

    ws_fin = wb.create_sheet("FinancialFindings")
    ws_fin.append(["Kind", "Label", "Before Exact", "After Exact", "Delta Cents", "Numeric Value", "Waiver Status"])
    for f in payload["financialFindings"]:
        dc = f.get("deltaCents")
        num_val = None
        if isinstance(dc, int) and len(str(abs(dc))) <= _MAX_SAFE_EXCEL_DIGITS:
            num_val = dc / 100.0
        ws_fin.append([
            excel_safe_str(f.get("kind", "")),
            excel_safe_str(f.get("label", "")),
            excel_safe_str((f.get("beforeValue") or {}).get("rawText", "")),
            excel_safe_str((f.get("afterValue") or {}).get("rawText", "")),
            dc,
            num_val,
            excel_safe_str(f.get("waiverStatus") or ""),
        ])
    ws_fin.auto_filter.ref = ws_fin.dimensions

    ws_unr = wb.create_sheet("Unresolved")
    ws_unr.append(["Side", "Page", "Reason", "Explanation"])
    for u in payload["unresolved"]:
        pg = (u.get("beforePage") if u.get("side") == "before" else u.get("afterPage"))
        ws_unr.append([
            excel_safe_str(u.get("side", "")),
            int(pg) + 1 if pg is not None else "",
            excel_safe_str(u.get("reason", "")),
            excel_safe_str(u.get("explanation", "")),
        ])
    ws_unr.auto_filter.ref = ws_unr.dimensions

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_revision_reports(
    alignment: dict[str, Any],
    *,
    output_dir: str | Path,
    stem: str = "revision-report",
    financial_findings: list[dict[str, Any]] | None = None,
    rollforward_preview: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Export reconciled accessible PDF, filterable XLSX, and versioned JSON reports."""
    counts = _build_reconciled_counts(alignment, financial_findings, rollforward_preview, decisions)
    payload = {
        "schemaVersion": 1,
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
        "counts": counts,
        "mappings": alignment.get("mappings", []),
        "groups": alignment.get("groups", []),
        "added": alignment.get("added", []),
        "removed": alignment.get("removed", []),
        "unresolved": alignment.get("unresolved", []),
        "financialFindings": financial_findings or [],
        "rollforwardItems": (rollforward_preview or {}).get("items", []),
        "reviewerDecisions": decisions or [],
        "limitations": [
            "Recipient report contains zero embedded working sessions or hidden original PDF content.",
            "PDF/UA-1 conformance remains pending independent veraPDF ua1 validation when absent.",
        ],
    }
    json_bytes = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    pdf_bytes = _build_pdf_bytes(payload)
    xlsx_bytes = _build_xlsx_bytes(payload)

    # Reconcile counts across XLSX Summary sheet vs JSON payload before publishing
    with BytesIO(xlsx_bytes) as bio:
        wb = openpyxl.load_workbook(bio, read_only=True)
        ws = wb["Summary"]
        xlsx_counts = {str(r[0]): r[1] for r in ws.iter_rows(min_row=2, values_only=True) if r[0] in counts}
        wb.close()
    assert xlsx_counts == counts, f"Report count mismatch: {xlsx_counts} != {counts}"

    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = _atomic_write_new(out_dir / f"{stem}.json", json_bytes)
    pdf_path = _atomic_write_new(out_dir / f"{stem}.pdf", pdf_bytes)
    xlsx_path = _atomic_write_new(out_dir / f"{stem}.xlsx", xlsx_bytes)

    return {
        "counts": counts,
        "reconciled": True,
        "json": {"path": json_path, "sha256": sha256(json_bytes).hexdigest(), "bytes": len(json_bytes)},
        "pdf": {"path": pdf_path, "sha256": sha256(pdf_bytes).hexdigest(), "bytes": len(pdf_bytes)},
        "xlsx": {"path": xlsx_path, "sha256": sha256(xlsx_bytes).hexdigest(), "bytes": len(xlsx_bytes)},
    }
