"""Reconciled accessible PDF, formula-safe Excel (.xlsx), and JSON revision reports (Stage 9)."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
import re
from pathlib import Path
import sys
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
_MAX_EXCEL_TEXT = 32_767


def excel_safe_str(value: Any) -> str:
    """Neutralize spreadsheet formula injection while preserving display text."""
    s = "" if value is None else str(value)
    if s and s[0] in _FORMULA_PREFIXES:
        return "'" + s
    return s


def _format_pair_1based(pair_key: str) -> str:
    """RF-20: Convert zero-based 'b:a' key into 1-based human text 'p.(b+1) -> p.(a+1)'."""
    s = str(pair_key).strip()
    if ":" in s:
        parts = s.split(":", 1)
        try:
            return f"p.{int(parts[0]) + 1} -> p.{int(parts[1]) + 1}"
        except ValueError:
            pass
    return s


def _build_reconciled_counts(
    alignment: dict[str, Any],
    financial_findings: list[dict[str, Any]] | None = None,
    flagged_year_checks: list[dict[str, Any]] | None = None,
    rollforward_preview: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    mappings = list(alignment.get("mappings", []))
    groups = list(alignment.get("groups", []))
    added = list(alignment.get("added", []))
    removed = list(alignment.get("removed", []))
    unresolved = list(alignment.get("unresolved", []))
    fin = list(financial_findings or [])
    flagged = list(flagged_year_checks or [])
    rf = list((rollforward_preview or {}).get("items", []))
    dec = list(decisions or [])
    return {
        "beforePages": int(alignment.get("beforePageCount", 0)),
        "afterPages": int(alignment.get("afterPageCount", 0)),
        "matchedPages": len(mappings),
        "groupCount": len(groups),
        "addedPages": len(added),
        "removedPages": len(removed),
        "unresolvedItems": len(unresolved),
        "financialFindings": len(fin),
        "flaggedYearChecks": len(flagged),
        "rollforwardItems": len(rf),
        "reviewerDecisions": len(dec),
    }


def _sanitize_rollforward_item_for_report(item: dict[str, Any]) -> dict[str, Any]:
    """RF-18: Strip ALL session payloads and private notes; keep only safe metadata."""
    return {
        "itemId": str(item.get("itemId", "")),
        "kind": str(item.get("kind", "")),
        "label": str(item.get("label", ""))[:120],
        "classification": str(item.get("classification", "")),
        "beforePage": item.get("beforePage"),
        "afterPage": item.get("afterPage"),
        "reason": str(item.get("reason", "")),
    }


def _compute_uncompared_pairs(
    alignment: dict[str, Any],
    compared_pairs: list[str] | None,
) -> list[str]:
    """RF-17: Report every current matched pair that was NOT compared for financial findings."""
    seen = set(compared_pairs or ())
    missing: list[str] = []
    for m in alignment.get("mappings", []):
        key = f"{int(m['beforePage'])}:{int(m['afterPage'])}"
        if key not in seen:
            missing.append(key)
    return missing


def preview_report_summary(
    alignment: dict[str, Any],
    *,
    financial_findings: list[dict[str, Any]] | None = None,
    flagged_year_checks: list[dict[str, Any]] | None = None,
    rollforward_preview: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    incomplete_pairs: list[str] | None = None,
    compared_pairs: list[str] | None = None,
) -> dict[str, Any]:
    """Return exact counts and included sections BEFORE writing any report file."""
    counts = _build_reconciled_counts(alignment, financial_findings, flagged_year_checks, rollforward_preview, decisions)
    inc_zero = list(incomplete_pairs or [])
    inc_1based = [_format_pair_1based(x) for x in inc_zero]
    uncomp_zero = _compute_uncompared_pairs(alignment, compared_pairs)
    uncomp_1based = [_format_pair_1based(x) for x in uncomp_zero]
    return {
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
        "counts": counts,
        "incompletePairs": inc_1based,
        "incompletePairsZeroBased": inc_zero,
        "uncomparedPairs": uncomp_1based,
        "uncomparedPairsZeroBased": uncomp_zero,
        "uncomparedPairCount": len(uncomp_1based),
        "sections": [
            "Document Identity & Limitations",
            "Reconciled Counts Summary",
            "Page Mappings",
            "Split / Merge Groups",
            "Added Pages",
            "Removed Pages",
            "Unresolved / Ambiguous Items",
            "Financial Schedule Findings",
            "Possible Year / Ambiguous Number Checks",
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


def _font_candidate_dirs() -> list[Path]:
    """Fixed local font directories: frozen bundle first, then package, then source tree."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", None)
        if isinstance(bundle, str) and bundle:
            dirs.append(Path(bundle) / "workpaper_engine" / "reference_fonts")
    pkg_dir = Path(__file__).resolve().parents[1] / "reference_fonts"
    dirs.append(pkg_dir)
    try:
        repo_root = Path(__file__).resolve().parents[3]
        dirs.append(repo_root / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts")
        dirs.append(repo_root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts")
    except IndexError:
        pass
    return dirs


def _ensure_embedded_fonts() -> tuple[str, str]:
    """Register open-licensed Liberation Sans TrueType fonts so PDFs embed every glyph."""
    reg_name, bold_name = "LedgerLibSans", "LedgerLibSans-Bold"
    registered = set(pdfmetrics.getRegisteredFontNames())
    if reg_name in registered and bold_name in registered:
        return reg_name, bold_name
    for base in _font_candidate_dirs():
        reg_path = base / "LiberationSans-Regular.ttf"
        bold_path = base / "LiberationSans-Bold.ttf"
        if reg_path.is_file() and bold_path.is_file():
            pdfmetrics.registerFont(TTFont(reg_name, str(reg_path)))
            pdfmetrics.registerFont(TTFont(bold_name, str(bold_path)))
            return reg_name, bold_name
    raise RevisionInputError(
        "MISSING_EMBEDDED_FONT",
        "LiberationSans Regular and Bold TrueType fonts not found in packaged reference_fonts or pdfjs standard_fonts.",
    )


def _wrapped(text: str, font: str, size: float, width: float) -> list[str]:
    """The whole text in lines that fit, breaking inside a word only when the word is wider than a line."""
    lines: list[str] = []
    rest = " ".join(text.split())
    while rest:
        used, fits = 0.0, 0
        while fits < len(rest) and (used := used + pdfmetrics.stringWidth(rest[fits], font, size)) <= width:
            fits += 1
        space = rest.rfind(" ", 0, fits + 1) if fits < len(rest) else -1
        cut = space if space > 0 else max(fits, 1)
        lines.append(rest[:cut])
        rest = rest[cut:].lstrip()
    return lines or [""]


def _build_pdf_bytes(payload: dict[str, Any]) -> tuple[bytes, dict[str, int]]:
    font_regular, font_bold = _ensure_embedded_fonts()
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1, initialFontName=font_regular, initialFontSize=9)
    c.setTitle("LedgerPDF Revision Comparison Report")
    y = 740
    written: dict[str, int] = {
        "matchedPages": 0,
        "groupCount": 0,
        "addedPages": 0,
        "removedPages": 0,
        "unresolvedItems": 0,
        "financialFindings": 0,
        "flaggedYearChecks": 0,
        "rollforwardItems": 0,
        "reviewerDecisions": 0,
    }

    def _new_page() -> float:
        c.showPage()
        c.setFont(font_regular, 8)
        return 740.0

    def _ensure_space(needed: float = 18.0) -> None:
        nonlocal y
        if y < 54 + needed:
            y = _new_page()

    def _heading(text: str) -> None:
        nonlocal y
        _ensure_space(30.0)
        y -= 8
        c.setFont(font_bold, 11)
        c.drawString(54, y, text)
        y -= 14
        c.setFont(font_regular, 8)

    def _row(text: str) -> None:
        nonlocal y
        for line in _wrapped(text, font_regular, 8, 612 - 54 - 64):
            _ensure_space(13.0)
            c.drawString(64, y, line)
            y -= 11

    c.setFont(font_bold, 15)
    c.drawString(54, y, "LedgerPDF Revision Comparison Report")
    y -= 20
    c.setFont(font_regular, 9)
    c.drawString(54, y, f"Before SHA-256: {payload['beforeSha256']}")
    y -= 13
    c.drawString(54, y, f"After SHA-256:  {payload['afterSha256']}")
    y -= 13
    c.setFont(font_regular, 8)
    for lim in payload.get("limitations", []):
        _row(f"Limitation: {lim}")
    if payload.get("incompletePairs"):
        _row(f"INCOMPLETE text/financial pairs: {', '.join(str(x) for x in payload['incompletePairs'])}")
    if payload.get("uncomparedPairs"):
        _row(f"UNCOMPARED matched pairs ({len(payload['uncomparedPairs'])}): {', '.join(str(x) for x in payload['uncomparedPairs'][:20])}")

    _heading("Reconciled Summary Counts")
    for k, v in payload["counts"].items():
        _row(f"{k}: {v}")

    # ALL Page Mappings — never truncated at 120!
    mappings = payload.get("mappings", [])
    _heading(f"Page Mappings ({len(mappings)})")
    if not mappings:
        _row("None")
    for m in mappings:
        _row(
            f"p.{m['beforePage']+1} ({m.get('beforeLabel','')}) -> p.{m['afterPage']+1} ({m.get('afterLabel','')})"
            f" | {m['kind']} | score={m['score']} | {m['status']}"
        )
        written["matchedPages"] += 1

    # Split / Merge Groups
    groups = payload.get("groups", [])
    _heading(f"Split / Merge Groups ({len(groups)})")
    if not groups:
        _row("None")
    for g in groups:
        bp = [int(p) + 1 for p in g.get("beforePages", [])]
        ap = [int(p) + 1 for p in g.get("afterPages", [])]
        _row(f"{g.get('kind','group')}: before={bp} -> after={ap} | score={g.get('score','')}")
        written["groupCount"] += 1

    # Added Pages
    added = payload.get("added", [])
    _heading(f"Added Pages ({len(added)})")
    if not added:
        _row("None")
    for a in added:
        ap = a.get("afterPage")
        _row(f"after p.{int(ap)+1 if ap is not None else '?'} ({a.get('afterLabel','')}) | {a.get('kind','added')}")
        written["addedPages"] += 1

    # Removed Pages
    removed = payload.get("removed", [])
    _heading(f"Removed Pages ({len(removed)})")
    if not removed:
        _row("None")
    for r in removed:
        bp = r.get("beforePage")
        _row(f"before p.{int(bp)+1 if bp is not None else '?'} ({r.get('beforeLabel','')}) | {r.get('kind','removed')}")
        written["removedPages"] += 1

    # Unresolved / Ambiguous Items
    unresolved = payload.get("unresolved", [])
    _heading(f"Unresolved / Ambiguous Items ({len(unresolved)})")
    if not unresolved:
        _row("None")
    for u in unresolved:
        pg = u.get("beforePage") if u.get("side") == "before" else u.get("afterPage")
        pg_txt = f"p.{int(pg)+1}" if pg is not None else "p.?"
        _row(f"{u.get('side','?')} {pg_txt} | {u.get('reason','')} | {u.get('explanation','')}")
        written["unresolvedItems"] += 1

    # Financial Schedule Findings
    fin = payload.get("financialFindings", [])
    _heading(f"Financial Schedule Findings ({len(fin)})")
    if not fin:
        _row("None")
    for f in fin:
        bv = (f.get("beforeValue") or {}).get("rawText", "")
        av = (f.get("afterValue") or {}).get("rawText", "")
        _row(f"{f.get('kind','')} | {f.get('label','')} | {bv} -> {av} | deltaCents={f.get('deltaCentsExact') or f.get('deltaCents','')}")
        written["financialFindings"] += 1

    # RF-9: Possible Year / Ambiguous Number Checks (kept strictly separate from confirmed findings)
    flagged = payload.get("flaggedYearChecks", [])
    _heading(f"Possible Year / Ambiguous Number Checks ({len(flagged)})")
    if not flagged:
        _row("None")
    for fy in flagged:
        bv = (fy.get("beforeValue") or {}).get("rawText", "")
        av = (fy.get("afterValue") or {}).get("rawText", "")
        _row(f"{fy.get('label','')} | {bv} -> {av} | {fy.get('message','may be a year, check')}")
        written["flaggedYearChecks"] += 1

    # Rollforward Inventory
    rf = payload.get("rollforwardItems", [])
    _heading(f"Rollforward Inventory ({len(rf)})")
    if not rf:
        _row("None")
    for it in rf:
        tgt = f"p.{int(it['afterPage'])+1}" if it.get("afterPage") is not None else "-"
        _row(f"{it.get('itemId','')} | {it.get('kind','')} | {it.get('classification','')} | tgt={tgt} | {it.get('reason','')}")
        written["rollforwardItems"] += 1

    # Reviewer Decision History
    decs = payload.get("reviewerDecisions", [])
    _heading(f"Reviewer Decision History ({len(decs)})")
    if not decs:
        _row("None")
    for d in decs:
        _row(f"{d.get('at','')} | {d.get('actorKind','')} | {d.get('action','')} | {d.get('reason','')}")
        written["reviewerDecisions"] += 1

    c.showPage()
    c.save()
    raw = buf.getvalue()
    with pikepdf.open(BytesIO(raw)) as pdf:
        apply_accessible_tagging(pdf, title="LedgerPDF Revision Comparison Report", lang="en-US")
        out = BytesIO()
        pdf.save(out, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        return out.getvalue(), written


def _build_xlsx_bytes(payload: dict[str, Any]) -> bytes:
    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum.append(["Metric", "Value"])
    ws_sum.append(["Before SHA-256", excel_safe_str(payload["beforeSha256"])])
    ws_sum.append(["After SHA-256", excel_safe_str(payload["afterSha256"])])
    if payload.get("incompletePairs"):
        ws_sum.append(["IncompletePairs", excel_safe_str(", ".join(str(x) for x in payload["incompletePairs"]))])
    if payload.get("uncomparedPairs"):
        ws_sum.append(["UncomparedPairCount", len(payload["uncomparedPairs"])])
        ws_sum.append(["UncomparedPairs", excel_safe_str(", ".join(str(x) for x in payload["uncomparedPairs"]))])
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

    ws_grp = wb.create_sheet("Groups")
    ws_grp.append(["Kind", "Before Pages", "After Pages", "Score", "Explanation"])
    for g in payload["groups"]:
        ws_grp.append([
            excel_safe_str(g.get("kind", "")),
            excel_safe_str(",".join(str(int(p) + 1) for p in g.get("beforePages", []))),
            excel_safe_str(",".join(str(int(p) + 1) for p in g.get("afterPages", []))),
            g.get("score"),
            excel_safe_str(g.get("explanation", "")),
        ])
    ws_grp.auto_filter.ref = ws_grp.dimensions

    ws_add = wb.create_sheet("Added")
    ws_add.append(["After Page", "After Label", "Kind"])
    for a in payload["added"]:
        ap = a.get("afterPage")
        ws_add.append([int(ap) + 1 if ap is not None else "", excel_safe_str(a.get("afterLabel", "")), excel_safe_str(a.get("kind", "added"))])
    ws_add.auto_filter.ref = ws_add.dimensions

    ws_rem = wb.create_sheet("Removed")
    ws_rem.append(["Before Page", "Before Label", "Kind"])
    for r in payload["removed"]:
        bp = r.get("beforePage")
        ws_rem.append([int(bp) + 1 if bp is not None else "", excel_safe_str(r.get("beforeLabel", "")), excel_safe_str(r.get("kind", "removed"))])
    ws_rem.auto_filter.ref = ws_rem.dimensions

    ws_unr = wb.create_sheet("Unresolved")
    ws_unr.append(["Side", "Page", "Reason", "Explanation"])
    for u in payload["unresolved"]:
        pg = u.get("beforePage") if u.get("side") == "before" else u.get("afterPage")
        ws_unr.append([
            excel_safe_str(u.get("side", "")),
            int(pg) + 1 if pg is not None else "",
            excel_safe_str(u.get("reason", "")),
            excel_safe_str(u.get("explanation", "")),
        ])
    ws_unr.auto_filter.ref = ws_unr.dimensions

    ws_fin = wb.create_sheet("FinancialFindings")
    ws_fin.append(["Kind", "Label", "Before Exact", "After Exact", "Delta Cents", "Numeric Value", "Waiver Status"])
    for f in payload["financialFindings"]:
        dc: Any = f.get("deltaCentsExact")
        if dc is None:
            dc = f.get("deltaCents")
        num_val = None
        if dc is not None and not re.fullmatch(r"-?[0-9]+", str(dc)):
            dc = excel_safe_str(dc)  # not a number of cents, so never a formula
        elif dc is not None and len(str(dc).lstrip("-")) <= _MAX_SAFE_EXCEL_DIGITS:
            dc = int(dc)
            num_val = dc / 100.0
        elif dc is not None:
            dc = str(dc)  # Excel would round it
            if len(dc) > _MAX_EXCEL_TEXT:
                dc = "Too long for a cell. See the PDF report."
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

    ws_fy = wb.create_sheet("FlaggedYearChecks")
    ws_fy.append(["Kind", "Label", "Before Exact", "After Exact", "Message"])
    for fy in payload.get("flaggedYearChecks", []):
        ws_fy.append([
            excel_safe_str(fy.get("kind", "possible_year_check")),
            excel_safe_str(fy.get("label", "")),
            excel_safe_str((fy.get("beforeValue") or {}).get("rawText", "")),
            excel_safe_str((fy.get("afterValue") or {}).get("rawText", "")),
            excel_safe_str(fy.get("message", "may be a year, check")),
        ])
    ws_fy.auto_filter.ref = ws_fy.dimensions

    ws_rf = wb.create_sheet("Rollforward")
    ws_rf.append(["Item ID", "Kind", "Label", "Classification", "Before Page", "After Page", "Reason"])
    for it in payload["rollforwardItems"]:
        bp = it.get("beforePage")
        ap = it.get("afterPage")
        ws_rf.append([
            excel_safe_str(it.get("itemId", "")),
            excel_safe_str(it.get("kind", "")),
            excel_safe_str(it.get("label", "")),
            excel_safe_str(it.get("classification", "")),
            int(bp) + 1 if bp is not None else "",
            int(ap) + 1 if ap is not None else "",
            excel_safe_str(it.get("reason", "")),
        ])
    ws_rf.auto_filter.ref = ws_rf.dimensions

    ws_dec = wb.create_sheet("Decisions")
    ws_dec.append(["Time", "Actor", "Action", "Reason"])
    for d in payload["reviewerDecisions"]:
        ws_dec.append([
            excel_safe_str(d.get("at", "")),
            excel_safe_str(d.get("actorKind", "")),
            excel_safe_str(d.get("action", "")),
            excel_safe_str(d.get("reason", "")),
        ])
    ws_dec.auto_filter.ref = ws_dec.dimensions

    # Text such as "#N/A" copied from a client's page is that text, not an error of ours.
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "e":
                    cell.data_type = "s"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_revision_reports(
    alignment: dict[str, Any],
    *,
    output_dir: str | Path,
    stem: str = "revision-report",
    financial_findings: list[dict[str, Any]] | None = None,
    flagged_year_checks: list[dict[str, Any]] | None = None,
    rollforward_preview: dict[str, Any] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    incomplete_pairs: list[str] | None = None,
    compared_pairs: list[str] | None = None,
) -> dict[str, Any]:
    """Export reconciled accessible PDF, filterable XLSX, and versioned JSON reports."""
    counts = _build_reconciled_counts(alignment, financial_findings, flagged_year_checks, rollforward_preview, decisions)
    inc_zero = list(incomplete_pairs or [])
    inc_1based = [_format_pair_1based(x) for x in inc_zero]
    uncomp_zero = _compute_uncompared_pairs(alignment, compared_pairs)
    uncomp_1based = [_format_pair_1based(x) for x in uncomp_zero]
    limitations = [
        "Recipient report contains zero embedded working sessions or hidden original PDF content.",
        "PDF/UA-1 conformance remains pending independent veraPDF ua1 validation when absent.",
    ]
    if inc_1based:
        limitations.append(f"One or more page pairs had incomplete text extraction: {', '.join(inc_1based)}.")
    if uncomp_1based:
        limitations.append(
            f"{len(uncomp_1based)} matched page pair(s) were not compared for financial findings: {', '.join(uncomp_1based[:20])}."
        )
    safe_rf_items = [
        _sanitize_rollforward_item_for_report(it)
        for it in (rollforward_preview or {}).get("items", [])
    ]
    payload = {
        "schemaVersion": 1,
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
        "counts": counts,
        "incompletePairs": inc_1based,
        "incompletePairsZeroBased": inc_zero,
        "uncomparedPairs": uncomp_1based,
        "uncomparedPairsZeroBased": uncomp_zero,
        "uncomparedPairCount": len(uncomp_1based),
        "mappings": list(alignment.get("mappings", [])),
        "groups": list(alignment.get("groups", [])),
        "added": list(alignment.get("added", [])),
        "removed": list(alignment.get("removed", [])),
        "unresolved": list(alignment.get("unresolved", [])),
        "financialFindings": list(financial_findings or []),
        "flaggedYearChecks": list(flagged_year_checks or []),
        "rollforwardItems": safe_rf_items,
        "reviewerDecisions": list(decisions or []),
        "limitations": limitations,
    }
    json_bytes = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    pdf_bytes, pdf_written = _build_pdf_bytes(payload)
    xlsx_bytes = _build_xlsx_bytes(payload)

    # Reconcile counts against ACTUAL WRITTEN ROWS in PDF, XLSX sheets, and JSON arrays!
    with BytesIO(xlsx_bytes) as bio:
        wb = openpyxl.load_workbook(bio, read_only=True)
        ws_sum = wb["Summary"]
        xlsx_summary_counts = {str(r[0]): r[1] for r in ws_sum.iter_rows(min_row=2, values_only=True) if r[0] in counts}
        sheet_row_counts = {
            "matchedPages": sum(1 for _ in wb["Mappings"].iter_rows(min_row=2, values_only=True)),
            "groupCount": sum(1 for _ in wb["Groups"].iter_rows(min_row=2, values_only=True)),
            "addedPages": sum(1 for _ in wb["Added"].iter_rows(min_row=2, values_only=True)),
            "removedPages": sum(1 for _ in wb["Removed"].iter_rows(min_row=2, values_only=True)),
            "unresolvedItems": sum(1 for _ in wb["Unresolved"].iter_rows(min_row=2, values_only=True)),
            "financialFindings": sum(1 for _ in wb["FinancialFindings"].iter_rows(min_row=2, values_only=True)),
            "flaggedYearChecks": sum(1 for _ in wb["FlaggedYearChecks"].iter_rows(min_row=2, values_only=True)),
            "rollforwardItems": sum(1 for _ in wb["Rollforward"].iter_rows(min_row=2, values_only=True)),
            "reviewerDecisions": sum(1 for _ in wb["Decisions"].iter_rows(min_row=2, values_only=True)),
        }
        wb.close()

    expected_rows = {k: counts[k] for k in sheet_row_counts}
    assert xlsx_summary_counts == counts, f"XLSX Summary mismatch: {xlsx_summary_counts} != {counts}"
    assert sheet_row_counts == expected_rows, f"XLSX sheet row count mismatch: {sheet_row_counts} != {expected_rows}"
    assert pdf_written == expected_rows, f"PDF written row count mismatch: {pdf_written} != {expected_rows}"

    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = _atomic_write_new(out_dir / f"{stem}.json", json_bytes)
    pdf_path = _atomic_write_new(out_dir / f"{stem}.pdf", pdf_bytes)
    xlsx_path = _atomic_write_new(out_dir / f"{stem}.xlsx", xlsx_bytes)

    return {
        "counts": counts,
        "writtenCounts": {"pdf": pdf_written, "xlsx": sheet_row_counts},
        "reconciled": True,
        "json": {"path": json_path, "sha256": sha256(json_bytes).hexdigest(), "bytes": len(json_bytes)},
        "pdf": {"path": pdf_path, "sha256": sha256(pdf_bytes).hexdigest(), "bytes": len(pdf_bytes)},
        "xlsx": {"path": xlsx_path, "sha256": sha256(xlsx_bytes).hexdigest(), "bytes": len(xlsx_bytes)},
    }
