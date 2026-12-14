"""Phase 5 Regression Tests (Milestones 67-69): Transactional Fault Injection & Concurrent Human+Agent Collaboration."""

from __future__ import annotations

import errno
import hashlib
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.authorization import WriteAuthorizationManager
from workpaper_engine.document_intelligence.batch_runner import BatchQueueRunner
from workpaper_engine.document_intelligence.collaboration import CollaborationSession
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter


def _make_pdf(path: Path, text: str = "Cash $4,500.00") -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Account")
    c.drawRightString(420, 720, "Amount")
    c.drawString(72, 700, text.split()[0])
    c.drawRightString(420, 700, text.split()[-1])
    c.drawString(72, 680, "Total")
    c.drawRightString(420, 680, text.split()[-1])
    c.showPage()
    c.save()
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_milestone68_fault_injection_disk_full_preserves_original_and_leaves_no_partial_file() -> None:
    """M68: Simulated ENOSPC (disk full) during export cleans up temp files, leaves NO partial output, preserves original."""
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        src = _make_pdf(tmp_path / "src.pdf")
        orig_sha = _sha(src)
        out = tmp_path / "diskfull.xlsx"

        def fail_enospc(self, filename):
            Path(filename).write_bytes(b"PARTIAL_CORRUPT_ZIP")
            raise OSError(errno.ENOSPC, "No space left on device")

        with patch.object(openpyxl.Workbook, "save", fail_enospc):
            try:
                export_pdf_to_excel(src, out, options=ExcelExportOptions(overwrite=False))
                raise AssertionError("Expected ENOSPC failure")
            except OSError as exc:
                assert exc.errno == errno.ENOSPC

        assert not out.exists(), "Partial export file must NEVER appear as a completed export!"
        assert list(tmp_path.glob(".ledgerpdf_xlsx_*")) == [], "Stale temp files must be cleaned up!"
        assert _sha(src) == orig_sha


def test_milestone68_readonly_destination_and_corrupt_temp_recovery() -> None:
    """M68: Unwritable destination (EACCES) & corrupted temp failure never leave partial outputs or touch existing files."""
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        src = _make_pdf(tmp_path / "src.pdf")
        orig_sha = _sha(src)
        existing_out = tmp_path / "protected.xlsx"
        existing_out.write_bytes(b"ORIGINAL_EXISTING_REPORT")
        existing_sha = _sha(existing_out)

        def fail_eacces(self, filename):
            raise PermissionError(errno.EACCES, "Read-only destination")

        with patch.object(openpyxl.Workbook, "save", fail_eacces):
            try:
                export_pdf_to_excel(src, existing_out, options=ExcelExportOptions(overwrite=True))
                raise AssertionError("Expected PermissionError")
            except PermissionError as exc:
                assert exc.errno == errno.EACCES

        # Existing destination file and original PDF must BOTH be completely intact!
        assert _sha(existing_out) == existing_sha
        assert _sha(src) == orig_sha
        assert list(tmp_path.glob(".ledgerpdf_xlsx_*")) == []


def test_milestone68_source_modified_mid_export_and_expired_token_strictly_refused() -> None:
    """M68: Concurrent source modification after preview AND expired confirmation tokens are strictly refused."""
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        src = _make_pdf(tmp_path / "live_src.pdf", "Cash $4,500.00")
        out = tmp_path / "out.xlsx"
        adapter = SecureMcpAdapter([tmp_path], state_dir=tmp_path / ".state")

        # 1. Source modified between preview and confirm -> CONFIRM_INPUT_MODIFIED_CONCURRENTLY
        prev = adapter.invoke(
            "document_export_excel",
            {"path": str(src), "output_path": str(out), "overwrite": False, "preview_only": True},
        )
        assert prev["ok"] is True
        tok = prev["result"]["confirmToken"]
        # Mutate source file on disk after preview!
        _make_pdf(src, "Cash $9,999.00")
        conf = adapter.invoke(
            "document_export_excel",
            {"path": str(src), "output_path": str(out), "overwrite": False, "confirm_token": tok},
        )
        assert conf["ok"] is False
        assert conf["error"]["code"] == "CONFIRM_INPUT_MODIFIED_CONCURRENTLY"
        assert not out.exists()

        # 2. Expired confirmation token -> CONFIRM_TOKEN_EXPIRED
        mgr = WriteAuthorizationManager(default_ttl_seconds=0.05, state_file=tmp_path / "exp.sqlite")
        grant = mgr.issue_preview_grant(
            operation="document_export_excel",
            input_paths=[src],
            output_path=out,
            output_format="xlsx",
            overwrite=False,
            config={"overwrite": False},
            ttl_seconds=0.05,
        )
        time.sleep(0.08)
        try:
            mgr.validate_and_consume(
                grant.token,
                operation="document_export_excel",
                input_paths=[src],
                output_path=out,
                output_format="xlsx",
                overwrite=False,
                config={"overwrite": False},
            )
            raise AssertionError("Expected CONFIRM_TOKEN_EXPIRED")
        except DocumentIntelligenceError as exc:
            assert exc.code == "CONFIRM_TOKEN_EXPIRED"


def test_milestone68_interrupted_batch_recovery() -> None:
    """M68: Interrupted SQLite batch resumes without re-processing already completed items & preserves originals."""
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        src1 = _make_pdf(tmp_path / "b1.pdf", "Cash $1,000.00")
        src2 = _make_pdf(tmp_path / "b2.pdf", "Cash $2,000.00")
        orig_sha1, orig_sha2 = _sha(src1), _sha(src2)

        ckpt = tmp_path / "batch_ckpt.sqlite"
        processed_calls: list[str] = []

        def flaky_worker(doc_path: Path) -> dict:
            processed_calls.append(doc_path.name)
            if doc_path.name == "b2.pdf" and processed_calls.count("b2.pdf") == 1:
                raise RuntimeError("Simulated power loss on doc 2")
            return {"ok": True, "file": doc_path.name}

        runner1 = BatchQueueRunner(checkpoint_db=ckpt, max_workers=1, max_retries=0)
        runner1.enqueue([src1, src2])
        rep1 = runner1.run(flaky_worker, deduplicate=False)
        assert rep1["counts"].get("completed", 0) == 1 and rep1["counts"].get("failed", 0) == 1

        # Simulate power-loss crash leaving b2.pdf stuck in 'running' state in SQLite checkpoint DB!
        with runner1._connect() as conn:
            conn.execute("UPDATE batch_items SET status = 'running' WHERE status = 'failed'")
            conn.commit()
        runner2 = BatchQueueRunner(checkpoint_db=ckpt, max_workers=1, max_retries=0)
        rep2 = runner2.run(flaky_worker, deduplicate=False)
        assert rep2["counts"].get("completed", 0) == 2 and rep2["counts"].get("failed", 0) == 0
        assert processed_calls.count("b1.pdf") == 1, "Completed item must NOT be re-executed on crash recovery!"
        assert processed_calls.count("b2.pdf") == 2
        assert _sha(src1) == orig_sha1 and _sha(src2) == orig_sha2


def test_milestone69_concurrent_human_and_agent_collaboration_and_impersonation_guard() -> None:
    """M69: Human edits while agent proposes, selective accept/reject, stale-revision refusal,
    unrelated exception stays open, agent cannot impersonate human, and undo/redo preserves intentions.
    """
    sess = CollaborationSession(
        document_id="doc_collab_1",
        initial_values={"cash": "$1,000.00", "receivables": "$2,500.00", "payables": "$800.00"},
        open_exceptions=["exc_250_unresolved", "exc_75_timing"],
    )

    # Agent snapshots revision 1 and submits two proposals
    p1 = sess.submit_agent_proposal(
        agent_id="ledgerpdf-mcp-agent",
        target_key="receivables",
        current_value="$2,500.00",
        proposed_value="$2,550.00",
        explanation="OCR candidate matches bank advice",
        confidence=0.91,
        expected_revision=1,
    )
    p2 = sess.submit_agent_proposal(
        agent_id="ledgerpdf-mcp-agent",
        target_key="payables",
        current_value="$800.00",
        proposed_value="$850.00",
        explanation="Proposed vendor adjustment",
        confidence=0.72,
        expected_revision=1,
    )

    # Agent CANNOT impersonate human to approve its own proposal or resolve an exception!
    try:
        sess.human_decide(p1.proposal_id, reviewer_id="ledgerpdf-mcp-agent", actor_role="agent", decision="accept")
        raise AssertionError("Agent must never impersonate human reviewer!")
    except DocumentIntelligenceError as exc:
        assert exc.code == "AGENT_CANNOT_IMPERSONATE_HUMAN"

    try:
        sess.resolve_exception("exc_250_unresolved", reviewer_id="agent-01", actor_role="agent", note="auto-clear")
        raise AssertionError("Agent must never clear an exception!")
    except DocumentIntelligenceError as exc:
        assert exc.code == "AGENT_CANNOT_IMPERSONATE_HUMAN"

    # Human concurrently edits 'cash' (advancing revision 1 -> 2)
    sess.apply_human_edit(target_key="cash", new_value="$1,100.00", reviewer_id="SE")
    assert sess.revision == 2

    # Stale agent trying to submit against revision 1 MUST be rejected!
    try:
        sess.submit_agent_proposal(
            agent_id="stale-agent",
            target_key="cash",
            current_value="$1,000.00",
            proposed_value="$1,050.00",
            explanation="Stale read",
            confidence=0.80,
            expected_revision=1,
        )
        raise AssertionError("Expected CONCURRENT_EDIT_CONFLICT")
    except DocumentIntelligenceError as exc:
        assert exc.code == "CONCURRENT_EDIT_CONFLICT"

    # Human selectively accepts p1 and rejects p2
    sess.human_decide(p1.proposal_id, reviewer_id="SE", actor_role="human", decision="accept")
    sess.human_decide(p2.proposal_id, reviewer_id="SE", actor_role="human", decision="reject", note="Keep $800 per invoice")
    assert sess.values["receivables"] == "$2,550.00"
    assert sess.values["payables"] == "$800.00"
    assert sess.values["cash"] == "$1,100.00"

    # Human resolves exc_75_timing while exc_250_unresolved MUST remain open!
    sess.resolve_exception("exc_75_timing", reviewer_id="SE", actor_role="human", note="Cleared in Feb statement")
    assert "exc_250_unresolved" in sess.open_exceptions
    assert "exc_75_timing" not in sess.open_exceptions

    # Undo/redo: undo exception resolution, then undo accepted proposal p1 -> cash edit preserved!
    assert sess.undo(reviewer_id="SE") is True
    assert "exc_75_timing" in sess.open_exceptions
    assert sess.undo(reviewer_id="SE") is True
    assert sess.values["receivables"] == "$2,500.00"
    assert sess.values["cash"] == "$1,100.00"
    # Redo both -> receivables & exception resolution restored cleanly!
    assert sess.redo(reviewer_id="SE") is True
    assert sess.values["receivables"] == "$2,550.00"
    assert sess.redo(reviewer_id="SE") is True
    assert "exc_75_timing" not in sess.open_exceptions
    assert "exc_250_unresolved" in sess.open_exceptions
