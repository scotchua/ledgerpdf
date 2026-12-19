"""Tests for MK-04 native review status replies (Accepted, Rejected, Cancelled, Completed)."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.comment_status_copy import (
    CommentStatusRefusal,
    VALID_REVIEW_STATUSES,
    read_comment_statuses,
    set_comment_status_copy,
)


def _make_pdf_with_note(path: Path) -> str:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Workpaper schedule line item: $12,345.00")
    c.save()
    nm = "note-parent-001"
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 700, 120, 720]),
            Contents="Check variance ($250.00)",
            T="Preparer A",
            NM=nm,
            P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([note])
        pdf.save(path)
    return nm


def test_all_four_standard_review_statuses_and_history(tmp_path: Path):
    cur = tmp_path / "base.pdf"
    nm = _make_pdf_with_note(cur)
    orig_bytes = cur.read_bytes()

    for idx, st in enumerate(VALID_REVIEW_STATUSES):
        nxt = tmp_path / f"step_{idx}_{st}.pdf"
        res = set_comment_status_copy({
            "path": str(cur),
            "output_path": str(nxt),
            "page_index": 0,
            "parent_name": nm,
            "status": st,
            "author": f"Reviewer {idx + 1}",
            "actor_kind": "human",
        })
        assert res["state"] == st
        assert res["stateModel"] == "Review"
        cur = nxt

    assert (tmp_path / "base.pdf").read_bytes() == orig_bytes
    history = read_comment_statuses({"path": str(cur)})
    assert history["latestStatusByParent"][nm] == "Completed"
    states = [e["state"] for e in history["historyByParent"][nm]]
    assert states == ["Accepted", "Rejected", "Cancelled", "Completed"]

    # Inspect raw PDF ISO 32000-1 dictionary fields
    with pikepdf.open(cur) as pdf:
        annots = pdf.pages[0].obj["/Annots"]
        assert len(annots) == 5  # 1 parent + 4 status replies
        for st_annot in annots[1:]:
            assert str(st_annot["/StateModel"]) == "Review"
            assert str(st_annot["/RT"]) == "/R"
            assert st_annot["/IRT"].objgen == annots[0].objgen


def test_status_refuses_invalid_status_overwrite_and_agent_impersonation(tmp_path: Path):
    src = tmp_path / "s.pdf"
    nm = _make_pdf_with_note(src)

    with pytest.raises(CommentStatusRefusal, match="INVALID_STATUS"):
        set_comment_status_copy({
            "path": str(src), "output_path": str(tmp_path / "o1.pdf"),
            "page_index": 0, "parent_name": nm, "status": "Maybe", "author": "R1",
        })
    with pytest.raises(CommentStatusRefusal, match="OVERWRITE_REFUSED"):
        set_comment_status_copy({
            "path": str(src), "output_path": str(src),
            "page_index": 0, "parent_name": nm, "status": "Accepted", "author": "R1",
        })
    with pytest.raises(CommentStatusRefusal, match="AGENT_ATTRIBUTION_REQUIRED"):
        set_comment_status_copy({
            "path": str(src), "output_path": str(tmp_path / "o2.pdf"),
            "page_index": 0, "parent_name": nm, "status": "Accepted",
            "author": "Scott Edwards", "actor_kind": "agent",
        })
    with pytest.raises(CommentStatusRefusal, match="IMPERSONATION_REFUSED"):
        set_comment_status_copy({
            "path": str(src), "output_path": str(tmp_path / "o3.pdf"),
            "page_index": 0, "parent_name": nm, "status": "Accepted",
            "author": "Agent Reviewer", "actor_kind": "agent", "impersonate_human": True,
        })
