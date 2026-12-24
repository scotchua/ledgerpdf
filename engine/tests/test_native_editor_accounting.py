"""Phase 9 regression tests: accounting workpaper preservation across all 7 mandatory fixtures."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine import session_store
from workpaper_engine.native_editor.api import (
    native_edit_apply,
    native_edit_inspect,
    native_edit_preview,
)
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.text import extract_text


def _build_accounting_binder_pdf(tmp_path: Path) -> tuple[Path, str]:
    """Build a 2-page synthetic workpaper binder containing all 7 mandatory accounting fixtures:
      1. Unresolved $250 variance on a Reviewed page (page 0)
      2. Two identical $8,175.00 amounts in different locations on page 0
      3. Matching row labels with distinct accounting periods (2025 vs 2024)
      4. Negative number represented by separated parentheses: (   1,250.00   )
      5. Prior-year comparison column
      6. Calculator tape with multiple evidence-linked operands (exact integer cents)
      7. Existing human waiver with an audit reason
      Plus bookmarks, tick marks, cross-references, and a separate narrative page (page 1).
    """
    pdf_path = tmp_path / "workpaper_binder.pdf"
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))

    # Page 0: Reviewed financial schedule + narrative
    p0 = pdf.add_blank_page(page_size=(612, 792))
    p0.Resources = Dictionary(Font=Dictionary(F1=font))
    p0_stream = (
        b"BT /F1 11 Tf\n"
        # Left narrative note (isolated from schedule)
        b"1 0 0 1 48 720 Tm (Schedule A-1: Cash and) Tj\n"
        b"1 0 0 1 48 705 Tm (working capital overview.) Tj\n"
        # Financial schedule with 2025 (Current) & 2024 (Prior Year) columns
        b"1 0 0 1 250 740 Tm (Account) Tj\n"
        b"1 0 0 1 410 740 Tm (2025) Tj\n"
        b"1 0 0 1 500 740 Tm (2024) Tj\n"
        b"1 0 0 1 250 710 Tm (Cash - Operating) Tj\n"
        b"1 0 0 1 410 710 Tm (8,175.00) Tj\n"
        b"1 0 0 1 500 710 Tm (7,500.00) Tj\n"
        b"1 0 0 1 250 690 Tm (Cash - Operating) Tj\n"
        b"1 0 0 1 410 690 Tm (8,175.00) Tj\n"
        b"1 0 0 1 500 690 Tm (6,200.00) Tj\n"
        b"1 0 0 1 250 670 Tm (Accrued Rebate) Tj\n"
        b"1 0 0 1 402 670 Tm (\\() Tj\n"
        b"1 0 0 1 412 670 Tm (1,250.00) Tj\n"
        b"1 0 0 1 462 670 Tm (\\)) Tj\n"
        b"1 0 0 1 500 670 Tm (900.00) Tj\n"
        b"1 0 0 1 250 645 Tm (Stated Total) Tj\n"
        b"1 0 0 1 410 645 Tm (15,350.00) Tj\n"
        b"ET\n"
    )
    p0.Contents = pdf.make_stream(p0_stream)

    # Page 1: Supporting narrative memo (no linked operands)
    p1 = pdf.add_blank_page(page_size=(612, 792))
    p1.Resources = Dictionary(Font=Dictionary(F1=font))
    p1.Contents = pdf.make_stream(
        b"BT /F1 11 Tf\n"
        b"1 0 0 1 72 720 Tm (Supporting Memo: bank confirmation) Tj\n"
        b"1 0 0 1 72 705 Tm (received without exceptions.) Tj\n"
        b"ET\n"
    )

    # Bookmark outline
    with pdf.open_outline() as outline:
        outline.root.append(pikepdf.OutlineItem("A-1 Cash Schedule", 0))
        outline.root.append(pikepdf.OutlineItem("A-2 Supporting Memo", 1))

    # Build tmp PDF to get exact validated word boxes on page 0
    tmp_raw = tmp_path / "raw_for_boxes.pdf"
    pdf.save(tmp_raw)
    pdf.close()

    words = extract_text({"path": str(tmp_raw), "pages": [0], "validated_pdf_words": True})["pages"][0]["words"]
    cash_occurrences = [w for w in words if w["t"] == "8,175.00"]
    assert len(cash_occurrences) == 2
    neg_fig = next(w for w in words if w["t"] == "(1,250.00)")
    stated = next(w for w in words if w["t"] == "15,350.00")

    fp0 = sha256(b"source_0").hexdigest()
    # Exact cents: 817500 + 817500 - 125000 = 1510000 ($15,100.00) vs stated $15,350.00 => unresolved $250.00 variance!
    session = {
        "formatVersion": 14,
        "sources": [{"id": "src_0", "name": "trial_balance.pdf", "sha256": fp0, "pageCount": 1}],
        "pages": [
            {"id": "pg_sched", "label": "A-1", "status": "reviewed", "sourceId": "src_0", "sourceIndex": 0},
            {"id": "pg_memo", "label": "A-2", "status": "prepared"},
        ],
        "marks": [
            {"id": "mk_1", "page": "pg_sched", "kind": "tick", "nx": 0.78, "ny": 0.11, "author": "CP"},
        ],
        "connectors": [
            {"id": "cn_1", "a": {"page": "pg_sched", "nx": 0.85, "ny": 0.14}, "b": {"page": "pg_memo", "nx": 0.2, "ny": 0.1}},
        ],
        "tapes": [
            {
                "id": "tp_cash",
                "page": "pg_sched",
                "title": "Cash Footing",
                "entries": [
                    {
                        "op": "+",
                        "amount": "8,175.00",
                        "cents": 817500,
                        "source": {
                            "page": "pg_sched",
                            "fingerprint": fp0,
                            "sourceIndex": 0,
                            "text": "8,175.00",
                            "rect": cash_occurrences[0]["box"],
                        },
                    },
                    {
                        "op": "+",
                        "amount": "8,175.00",
                        "cents": 817500,
                        "source": {
                            "page": "pg_sched",
                            "fingerprint": fp0,
                            "sourceIndex": 0,
                            "text": "8,175.00",
                            "rect": cash_occurrences[1]["box"],
                        },
                    },
                    {
                        "op": "+",
                        "amount": "-1,250.00",
                        "cents": -125000,
                        "source": {
                            "page": "pg_sched",
                            "fingerprint": fp0,
                            "sourceIndex": 0,
                            "text": "(1,250.00)",
                            "rect": neg_fig["box"],
                        },
                    },
                ],
                "totalCents": 1510000,
                "footing": {
                    "expectedCents": 1535000,
                    "statedSource": {
                        "page": "pg_sched",
                        "fingerprint": fp0,
                        "sourceIndex": 0,
                        "text": "15,350.00",
                        "rect": stated["box"],
                    },
                },
            }
        ],
        "footingExceptions": [
            {
                "id": "fx_open_250",
                "page": "pg_sched",
                "tapeId": "tp_cash",
                "detail": "Cash Footing DOES NOT FOOT. Difference 250.00.",
                "actor": "human",
                "author": "CP",
                "created": "2026-12-10T00:00:00Z",
                "followUps": [],
            },
            {
                "id": "fx_waived_py",
                "page": "pg_sched",
                "detail": "Prior year rounding immaterial (1.00).",
                "actor": "human",
                "author": "CP",
                "created": "2026-12-10T00:05:00Z",
                "followUps": [],
                "disposition": {
                    "decision": "waived",
                    "reason": "Confirmed immaterial rounding per partner review",
                    "by": "CP",
                    "at": "2026-12-10T01:00:00Z",
                    "actor": "human",
                },
            },
        ],
    }

    with pikepdf.open(tmp_raw) as pdf2:
        session_store.embed_session(pdf2, session)
        pdf2.save(pdf_path)

    return pdf_path, sha256(pdf_path.read_bytes()).hexdigest()


def test_unrelated_edits_preserve_all_accounting_evidence_variances_waivers_and_figures(tmp_path: Path):
    binder_path, sha_orig = _build_accounting_binder_pdf(tmp_path)

    # 1. Edit unrelated supporting memo on page 1 -> page 0 evidence stays 100% intact!
    insp_p1 = native_edit_inspect({"path": str(binder_path), "pageIndex": 1, "includePageImage": False})
    p1_para = insp_p1["page"]["paragraphs"][0]
    ops_p1 = [{"kind": "replace_paragraph", "paragraphId": p1_para["id"], "text": "Supporting Memo: bank confirmation verified.", "allowExpandIntoClearSpace": True}]
    prev_p1 = native_edit_preview({"path": str(binder_path), "expectedSha256": sha_orig, "pageIndex": 1, "operations": ops_p1})
    assert prev_p1["evidenceImpact"]["invalidatedLinks"] == []

    out_p1 = tmp_path / "edited_memo.pdf"
    apply_p1 = native_edit_apply({
        "path": str(binder_path),
        "expectedSha256": sha_orig,
        "pageIndex": 1,
        "operations": ops_p1,
        "previewId": prev_p1["previewId"],
        "output": str(out_p1),
        "actor": "user",
    })
    assert apply_p1["evidenceImpact"]["invalidatedLinks"] == []

    # Reopen saved copy: verify all tapes, exact cents, $250 open variance, waiver, marks, connectors, bookmarks, and separated parens survive!
    with pikepdf.open(out_p1) as reopened:
        rec = session_store.read_session(reopened)
        assert rec["found"] and rec["payload_intact"]
        # Page 0 ("pg_sched") must NOT be flagged as changed because page 1 was edited!
        assert "pg_sched" not in rec.get("changed_evidence_page_ids", [])
        sess = rec["session"]
        assert sess["pages"][0]["status"] == "reviewed"
        assert sess["tapes"][0]["totalCents"] == 1510000
        assert len(sess["footingExceptions"]) == 2
        assert sess["footingExceptions"][0]["id"] == "fx_open_250"
        assert "disposition" not in sess["footingExceptions"][0]
        assert sess["footingExceptions"][1]["disposition"]["decision"] == "waived"
        assert len(sess["marks"]) == 1
        assert len(sess["connectors"]) == 1
        with reopened.open_outline() as ol:
            assert [item.title for item in ol.root] == ["A-1 Cash Schedule", "A-2 Supporting Memo"]

    words_p0 = extract_text({"path": str(out_p1), "pages": [0], "validated_pdf_words": True})["pages"][0]["words"]
    assert sum(1 for w in words_p0 if w["t"] == "8,175.00") == 2
    assert any(w["t"] == "(1,250.00)" for w in words_p0)
    assert any(w["t"] == "15,350.00" for w in words_p0)

    # 2. Edit left-hand narrative on page 0 beside the schedule -> schedule figures & parens stay intact,
    # while page-level evidence revision marks page 0 for review without losing open variance or waiver!
    insp_p0 = native_edit_inspect({"path": str(binder_path), "pageIndex": 0, "includePageImage": False})
    left_para = next(p for p in insp_p0["page"]["paragraphs"] if "Schedule A-1" in p["text"])
    ops_p0 = [{"kind": "replace_paragraph", "paragraphId": left_para["id"], "text": "Schedule A-1: Cash overview updated.", "allowExpandIntoClearSpace": True}]
    prev_p0 = native_edit_preview({"path": str(binder_path), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops_p0})
    # Narrative does NOT overlap any operand box
    assert prev_p0["evidenceImpact"]["invalidatedLinks"] == []
    assert prev_p0["evidenceImpact"]["pageLinkedCount"] == 3

    out_p0 = tmp_path / "edited_sched_note.pdf"
    native_edit_apply({
        "path": str(binder_path),
        "expectedSha256": sha_orig,
        "pageIndex": 0,
        "operations": ops_p0,
        "previewId": prev_p0["previewId"],
        "output": str(out_p0),
        "actor": "agent",
        "who": "AuditBot",
    })
    with pikepdf.open(out_p0) as reopened0:
        rec0 = session_store.read_session(reopened0)
        assert rec0["found"] and rec0["payload_intact"]
        # Page 0 WAS edited, so LedgerPDF flags pg_sched for reviewer verification!
        assert "pg_sched" in rec0.get("changed_evidence_page_ids", [])
        assert rec0["session"]["footingExceptions"][0]["id"] == "fx_open_250"
        assert rec0["session"]["footingExceptions"][1]["disposition"]["decision"] == "waived"

    # 3. Editing an evidence-linked figure directly MUST detect the exact invalidated source link!
    cash_para = next(p for p in insp_p0["page"]["paragraphs"] if "8,175.00" in p["text"])
    ops_hit = [{"kind": "replace_paragraph", "paragraphId": cash_para["id"], "text": "9,999.00", "allowExpandIntoClearSpace": True}]
    prev_hit = native_edit_preview({"path": str(binder_path), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops_hit})
    assert len(prev_hit["evidenceImpact"]["invalidatedLinks"]) >= 1

    # 4. Stale SHA rejection (simulating concurrent desktop/agent write)
    with pytest.raises(NativeEditRefusal) as exc_stale:
        native_edit_apply({
            "path": str(binder_path),
            "expectedSha256": "0" * 64,
            "pageIndex": 1,
            "operations": ops_p1,
            "previewId": prev_p1["previewId"],
            "output": str(tmp_path / "stale.pdf"),
            "actor": "agent",
        })
    assert exc_stale.value.code == "SOURCE_CHANGED"
