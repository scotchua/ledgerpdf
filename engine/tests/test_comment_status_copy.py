"""Tests for MK-04 native review status replies (Accepted, Rejected, Cancelled, Completed)."""

from __future__ import annotations

from hashlib import sha256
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
from workpaper_engine.source_comments import source_comments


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


def test_repeated_name_on_one_page_requires_an_exact_parent_id(tmp_path: Path):
    source = tmp_path / "original.pdf"
    name = _make_pdf_with_note(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        annots = pdf.pages[0].Annots
        other = pdf.make_indirect(Dictionary(annots[0]))
        other.Rect = Array([150, 700, 170, 720])
        other.Contents = "Other comment"
        annots.append(other)
        pdf.save(source)

    digest = sha256(source.read_bytes()).hexdigest()
    listing = source_comments({"path": str(source), "pages": [0], "expected_sha256": digest})
    ids = [row["id"] for row in listing["pages"][0]["rows"]]
    output = tmp_path / "reviewed.pdf"
    request = {
        "path": str(source), "output_path": str(output), "page_index": 0,
        "status": "Rejected", "author": "Reviewer", "expected_sha256": digest,
    }
    for parent in ({"parent_name": name}, {"parent_id": ids[1], "parent_name": "wrong-name"}):
        with pytest.raises(CommentStatusRefusal, match="PARENT_NOT_FOUND"):
            set_comment_status_copy({**request, **parent})
        assert not output.exists()
        assert sha256(source.read_bytes()).hexdigest() == digest

    set_comment_status_copy({**request, "parent_id": ids[1]})
    with pikepdf.open(output) as pdf:
        first, second, decision = pdf.pages[0].Annots
        assert decision.IRT.objgen == second.objgen != first.objgen
    result = read_comment_statuses({"path": str(output)})
    assert list(result["latestStatusByParent"].values()) == ["Rejected"]
    history, = result["historyByParent"].values()
    assert [(entry["parentName"], entry["parentPageIndex"], entry["parentSlot"]) for entry in history] == [(name, 0, 1)]


def test_status_refuses_a_parent_object_present_on_multiple_pages(tmp_path: Path):
    source = tmp_path / "original.pdf"
    name = _make_pdf_with_note(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.add_blank_page().obj["/Annots"] = Array([pdf.pages[0].Annots[0]])
        pdf.save(source)
    digest = sha256(source.read_bytes()).hexdigest()
    output = tmp_path / "refused.pdf"
    with pytest.raises(CommentStatusRefusal, match="PARENT_NOT_FOUND"):
        set_comment_status_copy({
            "path": str(source), "output_path": str(output), "page_index": 0,
            "parent_name": name, "status": "Accepted", "author": "Reviewer",
        })
    assert not output.exists()
    assert sha256(source.read_bytes()).hexdigest() == digest
