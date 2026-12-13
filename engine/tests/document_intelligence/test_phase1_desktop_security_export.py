"""Phase 1 Regression Tests (Milestones 50, 51, 53 & 67): DI-001, DI-002, DI-015, DI-018."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import openpyxl
from docx import Document as DocxDocument
from pptx import Presentation
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter


def _make_financial_pdf(path: Path, *, title: str = "Trial Balance", amount: str = "$8,175.00") -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, title)
    c.setFont("Helvetica", 10)
    rows = [
        ("Account", "2024", "2025"),
        ("Cash and Equivalents", "$12,400.00", "$15,200.00"),
        ("Accounts Receivable", "$8,175.00", amount),
        ("Total Current Assets", "$20,575.00", "$23,375.00"),
    ]
    y = 700
    for r_idx, row in enumerate(rows):
        if r_idx == 0:
            c.setFont("Helvetica-Bold", 10)
        else:
            c.setFont("Helvetica", 10)
        c.drawString(72, y, row[0])
        c.drawRightString(360, y, row[1])
        c.drawRightString(480, y, row[2])
        c.line(72, y - 4, 490, y - 4)
        y -= 20
    c.showPage()
    c.save()
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_di018_single_file_grant_blocks_sibling_read_and_write(tmp_path: Path) -> None:
    """DI-018: Selecting fileA.pdf must NEVER authorize reading or writing sibling fileB.pdf in same folder."""
    folder = tmp_path / "client_binder_folder"
    folder.mkdir()
    file_a = _make_financial_pdf(folder / "fileA.pdf", title="Approved Engagement File")
    file_b = _make_financial_pdf(folder / "fileB_confidential_sibling.pdf", title="Unrelated Client Return")
    chosen_out = folder / "approved_export.xlsx"
    unapproved_out = folder / "unapproved_sibling_export.xlsx"

    adapter = SecureMcpAdapter(
        approved_roots=[],
        approved_files=[file_a],
        approved_outputs=[chosen_out],
        state_dir=tmp_path / "isolated_state",
    )

    # 1. Reading explicitly chosen fileA succeeds
    res_a = adapter.invoke("document_analyze", {"path": str(file_a)})
    assert res_a["ok"] is True, res_a

    # 2. Reading sibling fileB in the SAME directory MUST BE DENIED
    res_b = adapter.invoke("document_analyze", {"path": str(file_b)})
    assert res_b["ok"] is False
    assert res_b["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"

    # 3. Writing to an unapproved sibling output path MUST BE DENIED
    res_bad_out = adapter.invoke(
        "document_export_excel",
        {"path": str(file_a), "output_path": str(unapproved_out), "preview_only": True, "overwrite": False},
    )
    assert res_bad_out["ok"] is False
    assert res_bad_out["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"

    # 4. Overwriting the original source fileA in place MUST BE DENIED even if in approved_outputs
    adapter_inplace = SecureMcpAdapter(
        approved_roots=[folder],
        state_dir=tmp_path / "isolated_state2",
    )
    res_inplace = adapter_inplace.invoke(
        "document_export_universal",
        {"path": str(file_a), "format": "txt", "output_path": str(file_a), "preview_only": True, "overwrite": True},
    )
    assert res_inplace["ok"] is False
    assert res_inplace["error"]["code"] == "ORIGINAL_DOCUMENT_PRESERVATION"

    # 5. Writing to the explicitly chosen destination succeeds via preview -> confirm
    orig_sha = _sha256(file_a)
    prev = adapter.invoke(
        "document_export_excel",
        {"path": str(file_a), "profile": "editable_accounting", "output_path": str(chosen_out), "preview_only": True, "overwrite": False},
    )
    assert prev["ok"] is True, prev
    tok = prev["result"]["confirmToken"]
    assert prev["result"]["overwrite"] is False

    conf = adapter.invoke(
        "document_export_excel",
        {"path": str(file_a), "profile": "editable_accounting", "output_path": str(chosen_out), "confirm_token": tok, "overwrite": False},
    )
    assert conf["ok"] is True, conf
    assert chosen_out.exists()
    assert _sha256(file_a) == orig_sha


def test_di002_overwrite_mismatch_blocked_and_all_16_formats_complete_lifecycle(tmp_path: Path) -> None:
    """DI-002 / M51: Confirm with mismatched overwrite fails; matching overwrite succeeds across all 16 formats."""
    src = _make_financial_pdf(tmp_path / "source_tb.pdf", amount="$8,175.00")
    src_sha = _sha256(src)
    adapter = SecureMcpAdapter([tmp_path], state_dir=tmp_path / ".state")

    # 1. Verify strict engine guard STILL blocks the old DI-002 mismatch bug
    bad_out = tmp_path / "mismatch.xlsx"
    p_bad = adapter.invoke(
        "document_export_universal",
        {"path": str(src), "format": "xlsx", "output_path": str(bad_out), "preview_only": True},
    )
    assert p_bad["ok"] is True
    c_bad = adapter.invoke(
        "document_export_universal",
        {
            "path": str(src),
            "format": "xlsx",
            "output_path": str(bad_out),
            "confirm_token": p_bad["result"]["confirmToken"],
            "overwrite": True,
        },
    )
    assert c_bad["ok"] is False
    assert c_bad["error"]["code"] == "CONFIRM_OVERWRITE_MISMATCH"
    assert not bad_out.exists()

    # 2. Full real workflow for Excel, Word, PowerPoint + all remaining universal formats
    all_formats = [
        "xlsx", "docx", "pptx", "csv", "tsv", "json", "xml", "html",
        "markdown", "txt", "rtf", "png", "jpeg", "tiff", "webp", "svg",
    ]
    for fmt in all_formats:
        out = tmp_path / f"export_test.{fmt}"
        if fmt == "xlsx":
            tool = "document_export_excel"
            base = {"path": str(src), "profile": "editable_accounting", "output_path": str(out), "overwrite": False}
        else:
            tool = "document_export_universal"
            base = {"path": str(src), "format": fmt, "output_path": str(out), "overwrite": False}

        prev = adapter.invoke(tool, {**base, "preview_only": True})
        assert prev["ok"] is True, f"{fmt} preview failed: {prev}"
        tok = prev["result"]["confirmToken"]
        conf = adapter.invoke(tool, {**base, "confirm_token": tok})
        assert conf["ok"] is True, f"{fmt} confirm failed: {conf}"
        assert out.exists() and out.stat().st_size > 0

        # Replay of consumed token MUST fail
        replay = adapter.invoke(tool, {**base, "confirm_token": tok})
        assert replay["ok"] is False
        assert replay["error"]["code"] == "CONFIRM_TOKEN_REPLAYED"

    # 3. Reopen actual Excel, Word, and PowerPoint artifacts independently
    wb = openpyxl.load_workbook(tmp_path / "export_test.xlsx", data_only=False)
    all_excel_text = " ".join(
        str(cell.value)
        for ws in wb.worksheets
        for row in ws.iter_rows()
        for cell in row
        if cell.value is not None
    )
    assert "8175" in all_excel_text or "8,175" in all_excel_text

    doc = DocxDocument(tmp_path / "export_test.docx")
    docx_text = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        cell.text for tbl in doc.tables for r in tbl.rows for cell in r.cells
    )
    assert "8,175.00" in docx_text

    prs = Presentation(tmp_path / "export_test.pptx")
    assert len(prs.slides) >= 1

    # 4. Explicit overwrite=True on an existing file works when bound identically on preview & confirm
    existing = tmp_path / "export_test.xlsx"
    p_ov = adapter.invoke(
        "document_export_excel",
        {"path": str(src), "profile": "editable_accounting", "output_path": str(existing), "overwrite": True, "preview_only": True},
    )
    assert p_ov["ok"] is True and p_ov["result"]["overwrite"] is True
    c_ov = adapter.invoke(
        "document_export_excel",
        {"path": str(src), "profile": "editable_accounting", "output_path": str(existing), "overwrite": True, "confirm_token": p_ov["result"]["confirmToken"]},
    )
    assert c_ov["ok"] is True

    # 5. Source PDF strictly unchanged byte-for-byte
    assert _sha256(src) == src_sha


def test_cli_sidecar_enforces_approved_files_boundary(tmp_path: Path) -> None:
    """DI-018 over the real workpaper_engine.cli stdio process boundary."""
    folder = tmp_path / "docs"
    folder.mkdir()
    file_a = _make_financial_pdf(folder / "chosen.pdf")
    file_b = _make_financial_pdf(folder / "sibling.pdf")

    def run_cli(payload: dict) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "workpaper_engine.cli"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=str(Path(__file__).resolve().parents[2]),
            check=False,
        )
        return json.loads(proc.stdout)

    ok_res = run_cli({
        "cmd": "docintel_invoke",
        "tool": "document_analyze",
        "args": {"path": str(file_a)},
        "approved_roots": [],
        "approved_files": [str(file_a)],
        "state_dir": str(tmp_path / "cli_state"),
    })
    assert ok_res["ok"] is True

    blocked_res = run_cli({
        "cmd": "docintel_invoke",
        "tool": "document_analyze",
        "args": {"path": str(file_b)},
        "approved_roots": [],
        "approved_files": [str(file_a)],
        "state_dir": str(tmp_path / "cli_state"),
    })
    assert blocked_res["ok"] is False
    assert blocked_res["result"]["error"]["code"] == "PATH_OUTSIDE_APPROVED_ROOTS"
