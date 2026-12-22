"""Round 1 regression tests for comment status copy (XF-1, XF-4, XF-5)."""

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


def test_xf1_status_copy_refuses_shared_annots_with_direct_unnamed_note(tmp_path: Path):
    src = tmp_path / "shared_status.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page(page_size=(612, 792))
        p1 = pdf.add_blank_page(page_size=(612, 792))
        parent = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Named parent", T="Alice", NM="p-ok", P=p0.obj,
        ))
        direct_unnamed = Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([100, 700, 120, 720]),
            Contents="Unnamed direct sibling", T="Bob",
        )
        shared = pdf.make_indirect(Array([parent, direct_unnamed]))
        p0.obj[Name("/Annots")] = shared
        p1.obj[Name("/Annots")] = shared
        pdf.save(src)

    # Note: even if parent is uniquely placed on one page via separate array, test shared array with direct unnamed sibling:
    src2 = tmp_path / "shared_direct_sibling.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page(page_size=(612, 792))
        p1 = pdf.add_blank_page(page_size=(612, 792))
        p2 = pdf.add_blank_page(page_size=(612, 792))
        parent = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Unique parent", T="Alice", NM="p-unique", P=p0.obj,
        ))
        p0.obj[Name("/Annots")] = Array([parent])
        direct_unnamed = Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([100, 700, 120, 720]),
            Contents="Unnamed direct on shared", T="Bob",
        )
        shared = pdf.make_indirect(Array([direct_unnamed]))
        p1.obj[Name("/Annots")] = shared
        p2.obj[Name("/Annots")] = shared
        pdf.save(src2)

    out = tmp_path / "out.pdf"
    with pytest.raises(CommentStatusRefusal, match="IDENTITY_CONFLICT"):
        set_comment_status_copy({
            "path": str(src2),
            "output_path": str(out),
            "page_index": 0,
            "parent_name": "p-unique",
            "status": "Accepted",
            "author": "Reviewer",
        })
    assert not out.exists()


@pytest.mark.parametrize("mode", ["child_ft_and_v", "inherited_ft", "inherited_ft_and_v"])
def test_xf5_status_copy_refuses_nested_signed_field(tmp_path: Path, mode: str):
    src = tmp_path / f"status_nested_{mode}.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page(page_size=(612, 792))
        parent_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Note", T="Alice", NM="n1", P=p0.obj,
        ))
        p0.obj[Name("/Annots")] = Array([parent_annot])

        sig_val = pdf.make_indirect(Dictionary(Type=Name("/Sig"), Filter=Name("/Adobe.PPKLite")))
        child = Dictionary(T="ChildSig")
        parent_f = Dictionary(T="ParentGroup")
        if mode == "child_ft_and_v":
            child[Name("/FT")] = Name("/Sig")
            child[Name("/V")] = sig_val
        elif mode == "inherited_ft":
            parent_f[Name("/FT")] = Name("/Sig")
            child[Name("/V")] = sig_val
        else:
            parent_f[Name("/FT")] = Name("/Sig")
            parent_f[Name("/V")] = sig_val
        parent_f[Name("/Kids")] = Array([pdf.make_indirect(child)])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([pdf.make_indirect(parent_f)]))
        pdf.save(src)

    out = tmp_path / "status_signed_out.pdf"
    with pytest.raises(CommentStatusRefusal, match="SIGNED_PDF"):
        set_comment_status_copy({
            "path": str(src),
            "output_path": str(out),
            "page_index": 0,
            "parent_name": "n1",
            "status": "Accepted",
            "author": "Reviewer",
        })
    assert not out.exists()


def test_xf5_status_copy_allows_cyclic_unsigned_placeholder_and_xf4_marks_native(tmp_path: Path):
    src = tmp_path / "status_unsigned.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page(page_size=(612, 792))
        parent_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Note", T="Alice", NM="n1", P=p0.obj,
        ))
        p0.obj[Name("/Annots")] = Array([parent_annot])
        pf = pdf.make_indirect(Dictionary(T="SigContainer", FT=Name("/Sig")))
        cf = pdf.make_indirect(Dictionary(T="Unsigned"))
        pf[Name("/Kids")] = Array([cf])
        cf[Name("/Kids")] = Array([pf])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([pf]))
        pdf.save(src)

    out = tmp_path / "status_ok.pdf"
    res = set_comment_status_copy({
        "path": str(src),
        "output_path": str(out),
        "page_index": 0,
        "parent_name": "n1",
        "status": "Completed",
        "author": "Reviewer",
    })
    assert res["state"] == "Completed"
    statuses = read_comment_statuses({"path": str(out)})
    entry = statuses["historyByParent"]["n1"][0]
    assert entry["origin"] == "ledgerpdf"
    assert entry["imported"] is False
    assert entry["importedBy"] is None
    assert statuses["latestStatusMetaByParent"]["n1"]["origin"] == "ledgerpdf"
