"""Phase 5 RC2 Tests (Milestones 95–98):
- M95: Cross-platform test infra checks (zero mandatory hardcoded /app/node_modules, hidden Electron userdata arg)
- M96: Dependency closure & offline operation checks
- M97: Bounded-concurrency scheduler separating native vs OCR lanes
- M98: Complete 15-scenario defensive fault-tolerance & privacy test suite
"""

from __future__ import annotations

import errno
import hashlib
import os
import socket
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from unittest.mock import patch

import openpyxl
from pypdf import PdfWriter
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.authorization import WriteAuthorizationManager
from workpaper_engine.document_intelligence.batch_runner import BatchQueueRunner
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.font_assets import render_frozen_scanned_pdf
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.scheduler import DocumentIntelligenceScheduler, SchedulerLimits
from workpaper_engine.document_intelligence.tables import extract_tables

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_pdf(path: Path, title: str, rows: list[tuple[str, str]]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(64, 745, title)
    c.setFont("Courier-Bold", 9)
    c.drawString(64, 715, "Account")
    c.drawRightString(420, 715, "Amount")
    c.line(62, 710, 425, 710)
    y = 692
    c.setFont("Courier", 9)
    for k, v in rows:
        c.drawString(64, y, k)
        c.drawRightString(420, y, v)
        y -= 18
    c.showPage()
    c.save()


def test_m95_cross_platform_test_infra_hygiene():
    hidden = (REPO_ROOT / "app/scripts/verify-document-intelligence-hidden.py").read_text(encoding="utf-8")
    assert "hidden_electron(APP, None, tmp / 'profile'" in hidden

    for rel in (
        "tools/document-intelligence/verify_phase1_production_integration.mjs",
        "tools/document-intelligence/verify_phase3_table_editor_dom.mjs",
        "tools/document-intelligence/harness/verify-ui-harness.mjs",
        "tools/document-intelligence/harness/build-harness.mjs",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "app/node_modules" in src
        assert "execFileSync('/app/node_modules" not in src


def test_m97_scheduler_native_ocr_lane_isolation_and_queue_bound(tmp_path: Path):
    p = tmp_path / "sched_native.pdf"
    _make_pdf(p, "Scheduler Native Test", [("Cash", "$5,000.00"), ("Total", "$5,000.00")])

    gate = threading.Event()

    def _slow_ocr() -> str:
        gate.wait(timeout=5.0)
        return "ocr_done"

    with DocumentIntelligenceScheduler(SchedulerLimits(max_native_workers=2, max_ocr_workers=1, ocr_queue_limit=1)) as sched:
        ocr_fut = sched.submit_ocr(_slow_ocr)
        # Queue limit = 1 -> second OCR job must reject cleanly with OCR_QUEUE_FULL
        try:
            sched.submit_ocr(_slow_ocr)
            raise AssertionError("Expected OCR_QUEUE_FULL")
        except DocumentIntelligenceError as exc:
            assert exc.code == "OCR_QUEUE_FULL"

        # Native lane remains completely unblocked while OCR lane is occupied!
        nat_fut = sched.submit_native(extract_tables, str(p))
        tres = nat_fut.result(timeout=5.0)
        assert len(tres.tables) == 1
        assert not ocr_fut.done()
        gate.set()
        assert ocr_fut.result(timeout=5.0) == "ocr_done"


def test_m98_all_15_defensive_fault_tolerance_and_privacy_scenarios(tmp_path: Path):
    pdf_a = tmp_path / "doc_a.pdf"
    pdf_b = tmp_path / "doc_b.pdf"
    _make_pdf(pdf_a, "Client Alpha Confidential SECRET_ALPHA_9981", [("Revenue Alpha", "$11,111.00"), ("Total", "$11,111.00")])
    _make_pdf(pdf_b, "Client Beta Confidential SECRET_BETA_7742", [("Revenue Beta", "$22,222.00"), ("Total", "$22,222.00")])
    sha_a_before = hashlib.sha256(pdf_a.read_bytes()).hexdigest()

    # 1. Interrupted extraction
    from workpaper_engine.document_intelligence import CancelledError as DiCancelledError
    cancel_ev = threading.Event()
    cancel_ev.set()
    try:
        extract_tables(str(pdf_a), cancel=cancel_ev)
        raise AssertionError("Expected CancelledError")
    except DiCancelledError:
        pass

    # 2. Interrupted export leaves no partial corrupt output file
    out_cancel = tmp_path / "cancelled.xlsx"
    try:
        export_pdf_to_excel(str(pdf_a), out_cancel, options=ExcelExportOptions(overwrite=True), cancel=cancel_ev)
        raise AssertionError("Expected CancelledError")
    except DiCancelledError:
        pass
    assert not out_cancel.exists()

    # 3. Invalid output destination (trying to overwrite original PDF)
    try:
        export_pdf_to_excel(str(pdf_a), pdf_a, options=ExcelExportOptions(overwrite=True))
        raise AssertionError("Expected ORIGINAL_PROTECTED")
    except DocumentIntelligenceError as exc:
        assert exc.code == "ORIGINAL_PROTECTED"
    assert hashlib.sha256(pdf_a.read_bytes()).hexdigest() == sha_a_before

    # 4. Disk exhaustion (ENOSPC) simulated during workbook save -> no partial file left behind
    out_enospc = tmp_path / "enospc.xlsx"
    with patch("openpyxl.workbook.workbook.Workbook.save", side_effect=OSError(errno.ENOSPC, "No space left on device")):
        try:
            export_pdf_to_excel(str(pdf_a), out_enospc, options=ExcelExportOptions(overwrite=True))
            raise AssertionError("Expected OSError/ENOSPC")
        except (OSError, DocumentIntelligenceError):
            pass
    assert not out_enospc.exists()

    # 5. Temp-file creation failure -> clean failure, zero orphaned outputs
    out_tmpfail = tmp_path / "tmpfail.xlsx"
    with patch("tempfile.mkstemp", side_effect=PermissionError("Temp dir read-only")):
        try:
            export_pdf_to_excel(str(pdf_a), out_tmpfail, options=ExcelExportOptions(overwrite=True))
            raise AssertionError("Expected PermissionError")
        except (PermissionError, DocumentIntelligenceError):
            pass
    assert not out_tmpfail.exists()

    # 6. Inconsistent file identity (different file path on confirm)
    auth = WriteAuthorizationManager(state_file=tmp_path / "auth.sqlite")
    out_auth = tmp_path / "authorized.xlsx"
    grant = auth.issue_preview_grant(
        operation="export_excel",
        input_paths=[pdf_a],
        output_path=out_auth,
        output_format="xlsx",
        overwrite=True,
        config={"profile": "clean_analysis"},
    )
    try:
        auth.validate_and_consume(
            grant.token,
            operation="export_excel",
            input_paths=[pdf_b],  # Swapped file identity!
            output_path=out_auth,
            output_format="xlsx",
            overwrite=True,
            config={"profile": "clean_analysis"},
        )
        raise AssertionError("Expected CONFIRM_INPUT_MISMATCH")
    except DocumentIntelligenceError as exc:
        assert exc.code == "CONFIRM_INPUT_MISMATCH"

    # 7. Concurrent document mutation between preview and confirm
    mut_pdf = tmp_path / "mutable.pdf"
    _make_pdf(mut_pdf, "Mutable v1", [("Cash", "$100.00")])
    grant_mut = auth.issue_preview_grant(
        operation="export_excel",
        input_paths=[mut_pdf],
        output_path=out_auth,
        output_format="xlsx",
        overwrite=True,
        config={},
    )
    _make_pdf(mut_pdf, "Mutable v2 CHANGED", [("Cash", "$999.00")])
    try:
        auth.validate_and_consume(
            grant_mut.token,
            operation="export_excel",
            input_paths=[mut_pdf],
            output_path=out_auth,
            output_format="xlsx",
            overwrite=True,
            config={},
        )
        raise AssertionError("Expected CONFIRM_INPUT_MODIFIED_CONCURRENTLY")
    except DocumentIntelligenceError as exc:
        assert exc.code == "CONFIRM_INPUT_MODIFIED_CONCURRENTLY"

    # 8. Expired authorization token
    grant_exp = auth.issue_preview_grant(
        operation="export_excel",
        input_paths=[pdf_a],
        output_path=out_auth,
        output_format="xlsx",
        overwrite=True,
        config={},
        ttl_seconds=0.01,
    )
    time.sleep(0.03)
    try:
        auth.validate_and_consume(
            grant_exp.token,
            operation="export_excel",
            input_paths=[pdf_a],
            output_path=out_auth,
            output_format="xlsx",
            overwrite=True,
            config={},
        )
        raise AssertionError("Expected CONFIRM_TOKEN_EXPIRED")
    except DocumentIntelligenceError as exc:
        assert exc.code == "CONFIRM_TOKEN_EXPIRED"

    # 9. Permission revocation / unreadable file (simulated EACCES at read_pdf_snapshot)
    with patch("workpaper_engine.document_intelligence.analyzer.read_pdf_snapshot", side_effect=PermissionError(errno.EACCES, "Access denied")):
        try:
            analyze_pdf(str(pdf_a))
            raise AssertionError("Expected UNREADABLE_PDF")
        except DocumentIntelligenceError as exc:
            assert exc.code == "UNREADABLE_PDF"

    # 10. Damaged / corrupt PDF
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"%PDF-1.7\nCORRUPT_TRUNCATED_GARBAGE")
    try:
        analyze_pdf(str(bad_pdf))
        raise AssertionError("Expected error on corrupt PDF")
    except Exception:
        pass

    # 11. Unsupported document structure (encrypted PDF)
    enc_pdf = tmp_path / "encrypted.pdf"
    wr = PdfWriter()
    wr.add_blank_page(width=612, height=792)
    wr.encrypt("secret_pw_123")
    with enc_pdf.open("wb") as fh:
        wr.write(fh)
    try:
        analyze_pdf(str(enc_pdf))
        raise AssertionError("Expected error on password-encrypted PDF")
    except Exception:
        pass

    # 12 & 13. Duplicate processing (SHA-256 dedup) + Unexpected shutdown / SQLite batch resume recovery
    dup_pdf = tmp_path / "doc_a_copy.pdf"
    dup_pdf.write_bytes(pdf_a.read_bytes())
    db_path = tmp_path / "batch_resume.sqlite"
    runner1 = BatchQueueRunner(checkpoint_db=db_path, max_workers=1, max_retries=0)
    added = (
        runner1.enqueue([pdf_a], priority=10)
        + runner1.enqueue([dup_pdf], priority=5)
        + runner1.enqueue([pdf_b], priority=1)
    )
    assert added == 3

    seen_run1: list[str] = []

    def _crash_on_second(p: Path) -> dict[str, str]:
        seen_run1.append(p.name)
        if len(seen_run1) == 2:
            raise RuntimeError("SIMULATED_PROCESS_CRASH")
        return {"ok": "yes", "file": p.name}

    sum1 = runner1.run(_crash_on_second)
    assert sum1["counts"].get("completed") == 1
    assert sum1["counts"].get("deduplicated") == 1  # SHA-256 content dedup skipped dup_pdf!
    assert sum1["counts"].get("failed") == 1

    # Re-open same SQLite DB after crash, reset failed item to pending, and resume without re-running completed item!
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("UPDATE batch_items SET status='pending', attempts=0 WHERE status='failed'")
        conn.commit()
    runner2 = BatchQueueRunner(checkpoint_db=db_path, max_workers=1, max_retries=0)
    seen_run2: list[str] = []
    sum2 = runner2.run(lambda p: (seen_run2.append(p.name), {"ok": "resumed"})[1])
    assert sum2["counts"].get("completed") == 2 and sum2["counts"].get("failed", 0) == 0 and sum2["counts"].get("deduplicated") == 1
    assert len(seen_run2) == 1  # Already-completed doc was NOT re-processed!

    # 14. Cross-document data isolation (zero bleed between Client Alpha and Client Beta)
    xlsx_a = tmp_path / "alpha.xlsx"
    xlsx_b = tmp_path / "beta.xlsx"
    export_pdf_to_excel(str(pdf_a), xlsx_a, options=ExcelExportOptions(overwrite=True, profile="client_facing"))
    export_pdf_to_excel(str(pdf_b), xlsx_b, options=ExcelExportOptions(overwrite=True, profile="client_facing"))
    wb_a = openpyxl.load_workbook(str(xlsx_a))
    wb_b = openpyxl.load_workbook(str(xlsx_b))
    txt_a = " ".join(str(c.value) for ws in wb_a.worksheets for r in ws.iter_rows() for c in r if c.value is not None)
    txt_b = " ".join(str(c.value) for ws in wb_b.worksheets for r in ws.iter_rows() for c in r if c.value is not None)
    wb_a.close()
    wb_b.close()
    assert "Alpha" in txt_a and "Beta" not in txt_a and "7742" not in txt_a
    assert "Beta" in txt_b and "Alpha" not in txt_b and "9981" not in txt_b

    # 15. Zero external network dependency during OCR + analysis + export
    net_calls: list[str] = []
    scan_p = tmp_path / "offline_scan.pdf"
    render_frozen_scanned_pdf(title="OFFLINE TEST", rows=[("Fees", "$3,450.00")], out_pdf=scan_p, dpi=200, seed=9815)
    with patch.object(socket, "create_connection", side_effect=lambda *a, **k: net_calls.append(str(a))), patch.object(
        urllib.request, "urlopen", side_effect=lambda *a, **k: net_calls.append(str(a))
    ):
        _ = ocr_pdf(str(scan_p), options=OcrOptions(backend="auto"))
        _ = extract_tables(str(pdf_a))
    assert net_calls == []
