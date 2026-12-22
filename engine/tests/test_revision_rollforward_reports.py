"""Tests for Stages 7, 8 & 9: session persistence, rollforward, and reconciled reports."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import openpyxl
import pikepdf
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.revision.alignment import align_documents
from workpaper_engine.revision.descriptors import RevisionInputError, index_document
from workpaper_engine.revision.reports import excel_safe_str, export_revision_reports, preview_report_summary
from workpaper_engine.revision.rollforward import apply_rollforward, preview_rollforward
from workpaper_engine.revision.session_store_compare import (
    create_comparison_session,
    load_comparison_session,
    record_reviewer_action,
    redo_reviewer_action,
    save_comparison_session,
    undo_reviewer_action,
)


def _sha(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _make_pair(tmp_path: Path) -> tuple[Path, Path]:
    b = tmp_path / "before.pdf"
    a = tmp_path / "after.pdf"
    cb = canvas.Canvas(str(b), pagesize=letter, invariant=1)
    cb.drawString(72, 720, "Lead Sheet A-1 Cash $8,175.00 Open Variance $250.00")
    cb.showPage()
    cb.drawString(72, 720, "Removed Support Schedule")
    cb.showPage()
    cb.save()

    ca = canvas.Canvas(str(a), pagesize=letter, invariant=1)
    ca.drawString(72, 720, "Inserted Revised Cover 2026")
    ca.showPage()
    ca.drawString(72, 720, "Lead Sheet A-1 Cash $8,175.00 Open Variance $250.00")
    ca.showPage()
    ca.save()
    return b, a


def test_comparison_session_journal_undo_redo_and_stale_detection(tmp_path: Path):
    b, a = _make_pair(tmp_path)
    bi, ai = index_document(b), index_document(a)
    sess = create_comparison_session(
        before_sha256=bi["sha256"], after_sha256=ai["sha256"],
        before_name="before.pdf", after_name="after.pdf", settings_hash=bi["settingsHash"],
    )
    sess = record_reviewer_action(sess, action="pin", before_page=0, after_page=1, author="Alice")
    sess = record_reviewer_action(sess, action="ignore", before_page=1, reason="Retired page", author="Alice")
    assert sess["overrides"]["pins"] == [[0, 1]]
    assert len(sess["notes"]) == 1

    # Agent cannot accept or ignore on behalf of human
    with pytest.raises(RevisionInputError, match="AGENT_SIGN_OFF_REFUSED"):
        record_reviewer_action(sess, action="accept", actor_kind="agent", before_page=0, after_page=1)

    sess = undo_reviewer_action(sess)
    assert len(sess["notes"]) == 0
    sess = redo_reviewer_action(sess)
    assert len(sess["notes"]) == 1

    out = tmp_path / "session.json"
    save_comparison_session(sess, out)
    # Never overwrite existing session
    with pytest.raises(RevisionInputError, match="OUTPUT_EXISTS"):
        save_comparison_session(sess, out)

    reopened = load_comparison_session(out, before_path=b, after_path=a)
    assert reopened["overrides"]["pins"] == [[0, 1]]

    # Mutate source -> stale refusal
    a.write_bytes(a.read_bytes() + b"\n% mutated\n")
    with pytest.raises(RevisionInputError, match="SOURCE_CHANGED"):
        load_comparison_session(out, before_path=b, after_path=a)


def test_rollforward_preserves_open_250_and_refuses_waivers_signoffs_signatures(tmp_path: Path):
    b, a = _make_pair(tmp_path)
    orig_b_sha, orig_a_sha = _sha(b), _sha(a)
    al = align_documents(index_document(b), index_document(a))
    prior_session = {
        "pages": [{"id": "p1", "source": "B", "index": 0}, {"id": "p2", "source": "B", "index": 1}],
        "bookmarks": [{"title": "Cash Lead Sheet", "page": "p1"}],
        "marks": [{"id": "m1", "kind": "tick", "page": "p1", "nx": 0.25, "ny": 0.3, "note": "Agreed"}],
        "links": [],
        "footingExceptions": [
            {"id": "fe_open", "page": "p1", "status": "open", "detail": "Open $250.00 variance"},
            {"id": "fe_closed", "page": "p1", "status": "waived", "detail": "Prior waived item"},
        ],
        "waivers": [{"id": "w1", "reason": "Old waiver"}],
        "signoffs": [{"id": "so_1", "initials": "SE", "title": "Reviewed FY25"}],
        "signatures": [{"fieldName": "Sig1"}],
    }
    prev = preview_rollforward(al, prior_session=prior_session)
    by_id = {it["itemId"]: it for it in prev["items"]}
    assert by_id["bm:0"]["classification"] == "transferable"
    assert by_id["bm:0"]["afterPage"] == 1  # shifted by inserted cover!
    assert by_id["exc:fe_open"]["classification"] == "transferable"
    assert by_id["exc:fe_closed"]["classification"] == "refused_policy"
    assert by_id["waiver:w1"]["classification"] == "refused_policy"
    assert by_id["signoff:so_1"]["classification"] == "refused_policy"
    assert by_id["sig:0"]["classification"] == "refused_policy"

    out_pdf = tmp_path / "rolled_forward.pdf"
    # Refuses transferring a policy-refused item
    with pytest.raises(RevisionInputError, match="TRANSFER_REFUSED"):
        apply_rollforward(
            prev, revised_after_path=a, output_binder_path=out_pdf,
            selected_item_ids=["signoff:so_1"],
            expected_preview_id=prev["previewId"], expected_after_sha256=orig_a_sha,
        )
    assert not out_pdf.exists()

    applied = apply_rollforward(
        prev, revised_after_path=a, output_binder_path=out_pdf,
        selected_item_ids=["bm:0", "mark:m1", "exc:fe_open"],
        expected_preview_id=prev["previewId"], expected_after_sha256=orig_a_sha,
    )
    assert applied["reopenVerified"] is True
    assert applied["preservedOpenExceptions"] == 1
    assert _sha(b) == orig_b_sha and _sha(a) == orig_a_sha


def test_reports_reconcile_counts_formula_safe_and_accessible(tmp_path: Path):
    b, a = _make_pair(tmp_path)
    al = align_documents(index_document(b), index_document(a))
    fin = [{"kind": "one_cent_change", "label": "=SUM(A1:A2)", "beforeValue": {"rawText": "100.00"}, "afterValue": {"rawText": "100.01"}, "deltaCents": 1}]
    prev = preview_report_summary(al, financial_findings=fin)
    assert prev["embedsEditableSession"] is False
    assert prev["autoPrintsOrSends"] is False

    out = export_revision_reports(al, output_dir=tmp_path / "reports", stem="rev", financial_findings=fin)
    assert out["reconciled"] is True
    assert excel_safe_str("=1+1") == "'=1+1"

    wb = openpyxl.load_workbook(out["xlsx"]["path"])
    assert wb["FinancialFindings"]["B2"].value == "'=SUM(A1:A2)"
    assert wb["FinancialFindings"].auto_filter.ref is not None
    wb.close()

    with pikepdf.open(out["pdf"]["path"]) as pdf:
        assert "/StructTreeRoot" in pdf.Root
        assert pdf.Root["/MarkInfo"]["/Marked"] is True
