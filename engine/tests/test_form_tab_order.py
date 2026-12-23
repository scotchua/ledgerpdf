"""The form field list and the saved /Tabs follow the order a reader's Tab key uses."""
from __future__ import annotations

from hashlib import sha256

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest

from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_copy import form_fields, form_fill_apply, form_fill_preview


def _blank(path, *, pages=1, rotate=0, prepare=None):
    with pikepdf.new() as pdf:
        for _ in range(pages):
            pdf.add_blank_page(page_size=(612, 792))
            if rotate:
                pdf.pages[-1].obj[Name("/Rotate")] = rotate
        if prepare:
            prepare(pdf)
        pdf.save(path)
    return path


def _field(name, rect, page=1, kind="text", **extra):
    return {"kind": kind, "name": name, "page_number": page, "rect": rect, **extra}


def _author(source, output, fields, mode="explicit"):
    command = {"path": str(source), "expected_sha256": sha256(source.read_bytes()).hexdigest(),
               "preview_page_number": 1, "tab_order_mode": mode, "fields": fields}
    preview = form_author_preview(command)
    form_author_apply({**command, "preview_id": preview["preview_id"], "output_path": str(output)})
    return output


def _listed(path, page_index=0):
    result = form_fields({"path": str(path), "page_index": page_index})
    return [field.get("name", field["label"]) for field in result["fields"]]


def _tabs(path, page_index=0):
    with pikepdf.open(path) as pdf:
        return pdf.pages[page_index].obj.get(Name("/Tabs"))


def test_list_follows_the_authors_order_not_creation_order(tmp_path):
    source = _blank(tmp_path / "s.pdf", pages=2)
    out = _author(source, tmp_path / "o.pdf", [
        _field("preparer_sig", [0.1, 0.8, 0.3, 0.06], kind="signature", tab_index=1),
        _field("filing_status", [0.1, 0.1, 0.3, 0.05], tab_index=0),
        _field("doubled_revenue", [0.1, 0.4, 0.3, 0.05], page=2, tab_index=3),
        _field("reviewed", [0.1, 0.2, 0.05, 0.04], page=2, kind="checkbox", tab_index=2),
    ])
    assert _listed(out, 0) == ["filing_status", "preparer_sig"]
    assert _listed(out, 1) == ["reviewed", "doubled_revenue"]
    assert _tabs(out, 0) is None and _tabs(out, 1) is None


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("mode,tabs,expected", [
    ("row", "/R", ["top_left", "top_right", "bottom_left", "bottom_right"]),
    ("column", "/C", ["top_left", "bottom_left", "top_right", "bottom_right"]),
])
def test_two_columns_on_rotated_pages(tmp_path, rotate, mode, tabs, expected):
    source = _blank(tmp_path / "s.pdf", rotate=rotate)
    out = _author(source, tmp_path / "o.pdf", [
        _field("bottom_right", [0.6, 0.5, 0.25, 0.05]),
        _field("top_right", [0.6, 0.205, 0.25, 0.05]),
        _field("bottom_left", [0.1, 0.5, 0.25, 0.05]),
        _field("top_left", [0.1, 0.2, 0.25, 0.05]),
    ], mode)
    assert _listed(out) == expected
    assert _tabs(out) == Name(tabs)


def _foreign(tmp_path, tabs=None, *, tagged=()):
    """A form as another tool might write it: field tree order unlike annotation order."""
    source = _author(_blank(tmp_path / "s.pdf"), tmp_path / "a.pdf", [
        _field("alpha", [0.1, 0.5, 0.25, 0.05]),
        _field("bravo", [0.1, 0.1, 0.25, 0.05]),
        _field("charlie", [0.1, 0.3, 0.25, 0.05]),
    ])
    out = tmp_path / "foreign.pdf"
    with pikepdf.open(source) as pdf:
        page = pdf.pages[0].obj
        widgets = {str(widget.T): widget for widget in page.Annots}
        page[Name("/Annots")] = Array([widgets[name] for name in ("charlie", "alpha", "bravo")])
        if Name("/Tabs") in page:
            del page[Name("/Tabs")]
        if tabs:
            page[Name("/Tabs")] = Name(tabs)
        if tagged:
            kids = Array([pdf.make_indirect(Dictionary(
                Type=Name("/StructElem"), S=Name("/Form"),
                K=Dictionary(Type=Name("/OBJR"), Obj=widgets[name]))) for name in tagged])
            pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(
                Dictionary(Type=Name("/StructTreeRoot"), K=kids))
        pdf.save(out)
    return out


@pytest.mark.parametrize("tabs", [None, "/A", "/W"])
def test_other_tools_annotation_order_is_followed(tmp_path, tabs):
    assert _listed(_foreign(tmp_path, tabs)) == ["charlie", "alpha", "bravo"]


@pytest.mark.parametrize("tabs", ["/R", "/C"])
def test_other_tools_geometric_order_is_followed(tmp_path, tabs):
    assert _listed(_foreign(tmp_path, tabs)) == ["bravo", "charlie", "alpha"]


def test_structure_order_is_followed_and_untagged_widgets_come_last(tmp_path):
    out = _foreign(tmp_path, "/S", tagged=("bravo", "alpha"))
    assert _listed(out) == ["bravo", "alpha", "charlie"]


@pytest.mark.parametrize("mode", ["explicit", "row", "column", "structure"])
def test_a_tagged_pages_structure_tabs_is_kept(tmp_path, mode):
    out = _author(_foreign(tmp_path, "/S", tagged=("bravo", "alpha", "charlie")), tmp_path / "o.pdf",
                  [_field("delta", [0.1, 0.7, 0.25, 0.05], tab_index=0)], mode)
    assert _tabs(out) == Name("/S")
    assert _listed(out) == ["bravo", "alpha", "charlie", "delta"]


def test_an_existing_page_order_is_replaced_only_when_the_author_sets_one(tmp_path):
    source = _foreign(tmp_path, "/C")
    plain = _author(source, tmp_path / "plain.pdf", [_field("delta", [0.1, 0.7, 0.25, 0.05])])
    assert _tabs(plain) == Name("/C")
    chosen = _author(source, tmp_path / "chosen.pdf",
                     [_field("delta", [0.1, 0.7, 0.25, 0.05], tab_index=0)])
    assert _tabs(chosen) is None
    assert _listed(chosen) == ["charlie", "alpha", "bravo", "delta"]


@pytest.mark.parametrize("stated_in", ["header", "catalog"])
def test_the_pdf_2_tab_order_value_is_written_only_into_pdf_2_files(tmp_path, stated_in):
    new = [_field("delta", [0.1, 0.7, 0.25, 0.05], tab_index=0)]
    for tabs in (None, "/R", "/C", "/W"):
        folder = tmp_path / str(tabs).lstrip("/")
        folder.mkdir()
        older = _foreign(folder, tabs)
        out = _author(older, folder / "older-out.pdf", new)
        assert _tabs(out) is None
        assert _listed(out) == ["charlie", "alpha", "bravo", "delta"]
        newer = folder / "newer.pdf"
        with pikepdf.open(older) as pdf:
            if stated_in == "catalog":
                pdf.Root[Name("/Version")] = Name("/2.0")
            pdf.save(newer, **({"force_version": "2.0"} if stated_in == "header" else {}))
        out = _author(newer, folder / "newer-out.pdf", new)
        assert _tabs(out) == Name("/W")
        assert _listed(out) == ["charlie", "alpha", "bravo", "delta"]


@pytest.mark.parametrize("mode", ["explicit", "row", "column", "structure"])
def test_an_old_pdf_2_value_is_removed_from_every_page_of_an_older_file(tmp_path, mode):
    first = _author(_blank(tmp_path / "s.pdf", pages=3), tmp_path / "first.pdf", [
        _field("alpha", [0.1, 0.5, 0.25, 0.05]), _field("bravo", [0.1, 0.5, 0.25, 0.05], page=2),
        _field("charlie", [0.1, 0.1, 0.25, 0.05], page=2)])
    source = tmp_path / "old.pdf"
    with pikepdf.open(first) as pdf:
        for page, tabs in zip(pdf.pages, ("/W", "/W", "/R")):
            page.obj[Name("/Tabs")] = Name(tabs)
        pdf.save(source)
    order = _listed(source, 1)
    out = _author(source, tmp_path / "o.pdf", [_field("delta", [0.1, 0.7, 0.25, 0.05])], mode)
    assert _tabs(out, 0) == {"row": Name("/R"), "column": Name("/C")}.get(mode)
    assert _tabs(out, 1) is None and _listed(out, 1) == order == ["bravo", "charlie"]
    assert _tabs(out, 2) == Name("/R")


def test_filling_other_fields_leaves_the_empty_signature_field_intact(tmp_path):
    source = _author(_blank(tmp_path / "s.pdf"), tmp_path / "a.pdf", [
        _field("sign_here", [0.1, 0.8, 0.3, 0.06], kind="signature", tab_index=1),
        _field("client", [0.1, 0.1, 0.3, 0.05], tab_index=0),
    ])
    listing = form_fields({"path": str(source), "page_index": 0})
    client, slot = listing["fields"]
    assert slot["kind"] == "signature" and slot["value"] == "" and slot["signed"] is False
    command = {"path": str(source), "source_sha256": listing["source_sha256"], "page_index": 0,
               "field_id": client["id"], "value": "Synthetic Client"}
    preview = form_fill_preview(command)
    out = tmp_path / "filled.pdf"
    form_fill_apply({**command, "preview_id": preview["preview_id"], "output_path": str(out)})
    assert _listed(out) == ["client", "sign_here"]
    assert _tabs(out) is None
    with pikepdf.open(source) as before, pikepdf.open(out) as after:
        old = next(f for f in before.Root.AcroForm.Fields if f.T == String("sign_here"))
        new = next(f for f in after.Root.AcroForm.Fields if f.T == String("sign_here"))
        assert new.FT == Name("/Sig") and Name("/V") not in new
        assert Name("/SigFlags") not in after.Root.AcroForm
        assert new.AP.N.read_bytes() == old.AP.N.read_bytes()
