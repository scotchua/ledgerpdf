"""Round 2 regression tests for comment status copy (XF-7, XF-10)."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine.comment_status_copy import (
    CommentStatusRefusal,
    read_comment_statuses,
    set_comment_status_copy,
)


def _pdf_with_note(path: Path) -> Path:
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        n = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Note", T="Alice", NM="n1", P=pg.obj,
        ))
        pg.obj[Name("/Annots")] = Array([n])
        pdf.save(path)
    return path


def test_xf7_status_copy_records_origin_and_actor_while_unmarked_is_unknown(tmp_path: Path):
    src = _pdf_with_note(tmp_path / "src.pdf")
    out_h = tmp_path / "h.pdf"
    out_a = tmp_path / "a.pdf"

    r_h = set_comment_status_copy({
        "path": str(src), "output_path": str(out_h), "page_index": 0,
        "parent_name": "n1", "status": "Accepted", "author": "Scott", "actor_kind": "human",
    })
    r_a = set_comment_status_copy({
        "path": str(out_h), "output_path": str(out_a), "page_index": 0,
        "parent_name": "n1", "status": "Completed", "author": "Agent Reviewer", "actor_kind": "agent",
    })

    st = read_comment_statuses({"path": str(out_a)})
    by_nm = {e["name"]: e for e in st["historyByParent"]["n1"]}
    assert by_nm[r_h["statusAnnotationName"]]["origin"] == "ledgerpdf"
    assert by_nm[r_h["statusAnnotationName"]]["recordedBy"] == "person"
    assert by_nm[r_a["statusAnnotationName"]]["origin"] == "ledgerpdf"
    assert by_nm[r_a["statusAnnotationName"]]["recordedBy"] == "agent"


def test_xf10_status_copy_refuses_perms_and_sigflags_2_allows_sigflags_1(tmp_path: Path):
    perms = _pdf_with_note(tmp_path / "perms.pdf")
    with pikepdf.open(perms, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=Dictionary(Type=Name("/Sig")))
        pdf.save(perms)
    with pytest.raises(CommentStatusRefusal, match="SIGNED_PDF"):
        set_comment_status_copy({
            "path": str(perms), "output_path": str(tmp_path / "o1.pdf"), "page_index": 0,
            "parent_name": "n1", "status": "Accepted", "author": "Reviewer",
        })

    sf3 = _pdf_with_note(tmp_path / "sf3.pdf")
    with pikepdf.open(sf3, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([]), SigFlags=3)
        pdf.save(sf3)
    with pytest.raises(CommentStatusRefusal, match="SIGNED_PDF"):
        set_comment_status_copy({
            "path": str(sf3), "output_path": str(tmp_path / "o2.pdf"), "page_index": 0,
            "parent_name": "n1", "status": "Accepted", "author": "Reviewer",
        })

    sf1 = _pdf_with_note(tmp_path / "sf1.pdf")
    with pikepdf.open(sf1, allow_overwriting_input=True) as pdf:
        placeholder = pdf.make_indirect(Dictionary(FT=Name("/Sig"), T="Unsigned"))
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([placeholder]), SigFlags=1)
        pdf.save(sf1)
    res = set_comment_status_copy({
        "path": str(sf1), "output_path": str(tmp_path / "o3.pdf"), "page_index": 0,
        "parent_name": "n1", "status": "Completed", "author": "Reviewer",
    })
    assert res["state"] == "Completed"
