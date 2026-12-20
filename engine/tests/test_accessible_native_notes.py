"""Ordinary native sticky notes (/Text) in accessible binder export (UA-MIXED-NOTE-01..05).

A note with a reciprocal /Popup is tagged as ONE /Annot element holding both /OBJRs (UA-NOTE-POPUP).

Every fixture is a real text-only PDF with an embedded accessible font (repo-owned
LiberationSans) and standard /Text comments built by the engine's own native-note
appearance code. Positive tests go through the real `export_binder` API and the existing
structural validator on the reopened bytes; negative tests assert refusal before output and
that neither the source nor a prior destination changes.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
import types

import pikepdf
from pikepdf import Array, Dictionary, Name, String
from PIL import ImageChops
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine import appearance
from workpaper_engine.accessible_export import (
    AccessibleExportRefusal,
    apply_accessible_tagging,
    validate_accessible_file,
    validate_pdfua_structural,
)
from workpaper_engine.binder import export_binder
from workpaper_engine.geometry import page_geom

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"
FONT_NAME = "NativeNoteTestFont"
UNICODE_BODY = "Réconciliation à vérifier: 12 345 € ≠ 12 354 € ✓"
UNICODE_AUTHOR = "Dana Ünal"


# ----------------------------------------------------------------------------- fixtures


def _font() -> str:
    if FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT_NAME, str(LIBERATION_TTF)))
    return FONT_NAME


def make_text_pdf(path: Path, pages: int = 2, blank_pages: tuple[int, ...] = ()) -> None:
    """Text-only pages: a 14 pt title, a 11 pt line near the top and a 11 pt line low on the page."""
    name = _font()
    pen = canvas.Canvas(str(path), pagesize=letter, initialFontName=name, initialFontSize=11,
                        pageCompression=0)
    for number in range(pages):
        if number not in blank_pages:
            pen.setFont(name, 14)
            pen.drawString(72, 740, f"Schedule {number + 1}")
            pen.setFont(name, 11)
            pen.drawString(72, 700, "Opening balance agrees to prior year.")
            pen.drawString(72, 300, "Closing balance pending confirmation.")
        pen.showPage()
    pen.save()


def attach_note(pdf, page, nx, ny, contents, author="Casey Reviewer", *, popup=False, nm=None,
                extra=None, drop=()):
    """Add an ordinary /Text note (engine appearance code) plus an optional standard /Popup."""
    page_obj = pdf.pages[page].obj
    if "/Annots" not in page_obj:
        page_obj.Annots = pdf.make_indirect(Array([]))
    annots = page_obj.Annots
    note = appearance.make_native_note(
        pdf, page_geom(page_obj),
        {"nx": nx, "ny": ny, "author": author, "contents": contents},
        nm or f"note-p{page}-{len(annots)}",
    )
    note[Name("/P")] = page_obj
    for key, value in (extra or {}).items():
        note[Name(key)] = value
    for key in drop:
        del note[Name(key)]
    annots.append(note)
    if popup:
        rect = [float(v) for v in note.Rect]
        window = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Popup"),
            Rect=Array([rect[2], rect[1] - 120, rect[2] + 200, rect[1]]),
            Parent=note, Open=False, P=page_obj,
        ))
        note[Name("/Popup")] = window
        annots.append(window)
    return note


def edit(path: Path, change) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        change(pdf)
        pdf.save(path)


def add_notes(path: Path, specs: list[dict]) -> None:
    def change(pdf):
        for spec in specs:
            attach_note(pdf, **spec)
    edit(path, change)


def binder_spec(src: Path, out: Path, pages: list[int] | None = None, **meta) -> dict:
    order = pages if pages is not None else [0, 1]
    return {
        "sources": {"A": str(src)},
        "pages": [{"id": f"p{i}", "source": "A", "index": index} for i, index in enumerate(order)],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "Native Note Binder", "lang": "en-US", **meta},
        "output": str(out),
    }


def three_notes(src: Path) -> None:
    make_text_pdf(src)
    add_notes(src, [
        dict(page=0, nx=0.5, ny=0.5, contents="Tie this balance to the lead sheet.", popup=True,
             nm="note-first"),
        dict(page=0, nx=0.8, ny=0.9, contents=UNICODE_BODY, author=UNICODE_AUTHOR, nm="note-second"),
        dict(page=1, nx=0.3, ny=0.2, contents="Second page note.", nm="note-third"),
    ])


def accessible_fixture(tmp_path: Path):
    src = tmp_path / "source.pdf"
    three_notes(src)
    out = tmp_path / "accessible.pdf"
    result = export_binder(binder_spec(src, out))
    return src, out, result


def describe(path: Path) -> list[list[dict]]:
    pages = []
    with pikepdf.open(path) as pdf:
        for page in pdf.pages:
            rows = []
            for annot in page.obj.get("/Annots", []):
                if annot.get("/Subtype") != Name("/Text"):
                    continue
                rows.append({
                    "rect": [float(v) for v in annot.Rect],
                    "contents": str(annot.Contents),
                    "author": str(annot.T),
                    "nm": str(annot.NM),
                    "flags": int(annot.F),
                    "appearance": bytes(annot.AP.N.read_bytes()),
                    "has_popup": "/Popup" in annot,
                })
            pages.append(rows)
    return pages


def key_map(pdf) -> dict[int, object]:
    nums = list(pdf.Root.StructTreeRoot.ParentTree.Nums)
    return {int(nums[i]): nums[i + 1] for i in range(0, len(nums), 2)}


def set_map(pdf, mapping: dict[int, object]) -> None:
    flat = []
    for key in sorted(mapping):
        flat.extend([key, mapping[key]])
    pdf.Root.StructTreeRoot.ParentTree[Name("/Nums")] = Array(flat)


def notes_of(pdf) -> list:
    return [a for page in pdf.pages for a in page.obj.get("/Annots", [])
            if a.get("/Subtype") == Name("/Text")]


def elem_of(pdf, note):
    return key_map(pdf)[int(note.StructParent)]


def snapshot(pdf) -> bytes:
    buffer = BytesIO()
    pdf.save(buffer, static_id=True)
    return buffer.getvalue()


def failing(report: dict) -> dict[str, str]:
    return {c["rule"]: c["detail"] for c in report["checks"] if not c["passed"]}


def render(path: Path, index: int):
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[index]
        try:
            return page.render(scale=1.5).to_pil().convert("RGB")
        finally:
            page.close()
    finally:
        doc.close()


def page_text(path: Path, index: int) -> str:
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[index]
        text_page = page.get_textpage()
        try:
            count = text_page.count_chars()
            return text_page.get_text_range(0, count) if count else ""
        finally:
            text_page.close()
            page.close()
    finally:
        doc.close()


def kids_of(elem) -> list:
    return list(elem.K) if isinstance(elem.K, Array) else [elem.K]


def popups_of(pdf) -> list:
    return [a for page in pdf.pages for a in page.obj.get("/Annots", [])
            if a.get("/Subtype") == Name("/Popup")]


def check_associations(path: Path, total_notes: int) -> None:
    """Every note: one OBJR (plus its popup OBJR), unique StructParents, dictionary ParentTree entries."""
    with pikepdf.open(path) as pdf:
        tree = pdf.Root.StructTreeRoot
        mapping = key_map(pdf)
        nums = list(tree.ParentTree.Nums)
        assert len(nums) == 2 * len(mapping)
        assert [int(nums[i]) for i in range(0, len(nums), 2)] == sorted(mapping)
        page_keys = [int(page.obj.StructParents) for page in pdf.pages]
        assert page_keys == list(range(len(pdf.pages)))
        assert all(isinstance(mapping[key], Array) for key in page_keys)
        popup_count = len(popups_of(pdf))
        assert int(tree.ParentTreeNextKey) == len(pdf.pages) + total_notes + popup_count

        sect_children: dict[tuple[int, int], int] = {}
        annot_elems = 0
        for sect in tree.K[0].K:
            for child in sect.K:
                sect_children[child.objgen] = sect_children.get(child.objgen, 0) + 1
                if child.S == Name("/Annot"):
                    annot_elems += 1
        assert annot_elems == total_notes

        used: set[int] = set()
        for page in pdf.pages:
            assert page.obj.Tabs == Name("/S")
            for note in notes_of_page(page):
                key = int(note.StructParent)
                assert key >= len(pdf.pages) and key not in used
                used.add(key)
                elem = mapping[key]
                assert isinstance(elem, Dictionary) and not isinstance(elem, Array)
                assert elem.S == Name("/Annot")
                assert elem.Pg.objgen == page.obj.objgen
                kids = kids_of(elem)
                objr = kids[0]
                assert objr.Type == Name("/OBJR")
                assert objr.Obj.objgen == note.objgen
                assert objr.Pg.objgen == page.obj.objgen
                assert elem.P.S == Name("/Sect") and elem.P.Pg.objgen == page.obj.objgen
                assert sect_children[elem.objgen] == 1
                assert "/ActualText" not in elem
                popup = note.get("/Popup")
                if popup is None:
                    assert len(kids) == 1 and "/Alt" not in elem
                else:
                    # One element, two OBJRs (note then popup), two keys to the same element.
                    assert len(kids) == 2
                    assert kids[1].Type == Name("/OBJR")
                    assert kids[1].Obj.objgen == popup.objgen
                    assert kids[1].Pg.objgen == page.obj.objgen
                    popup_key = int(popup.StructParent)
                    assert popup_key >= len(pdf.pages) and popup_key not in used
                    used.add(popup_key)
                    assert mapping[popup_key].objgen == elem.objgen
                    assert str(elem.Alt) == str(note.Contents)
        assert len(used) == total_notes + popup_count


def notes_of_page(page) -> list:
    return [a for a in page.obj.get("/Annots", []) if a.get("/Subtype") == Name("/Text")]


# ------------------------------------------------------------------- positive round trips


def test_notes_round_trip_through_binder_with_order_popup_and_appearance(tmp_path):
    src = tmp_path / "source.pdf"
    three_notes(src)
    source_bytes = src.read_bytes()
    before = describe(src)
    out = tmp_path / "accessible.pdf"

    result = export_binder(binder_spec(src, out))
    assert src.read_bytes() == source_bytes
    info = result["accessible"]
    assert info["annotationCount"] == 3 and info["mcidCount"] == 6
    assert info["complianceVerified"] is False and info["preservedExistingTree"] is False

    report = validate_pdfua_structural(out.read_bytes())
    assert report["passed"] is True, failing(report)
    assert any(c["rule"] == "annotations_tagged" and c["passed"] for c in report["checks"])
    check_associations(out, 3)

    # Appearance, Unicode body, author, identity, flags and placement are untouched.
    after = describe(out)
    assert after == before
    assert after[0][1]["contents"] == UNICODE_BODY and after[0][1]["author"] == UNICODE_AUTHOR

    with pikepdf.open(out) as pdf:
        # Page-local reading order: notes sit between the paragraphs they visually follow.
        sect0, sect1 = list(pdf.Root.StructTreeRoot.K[0].K)
        assert [str(k.S) for k in sect0.K] == ["/P", "/P", "/Annot", "/P", "/Annot"]
        assert [str(k.S) for k in sect1.K] == ["/P", "/P", "/Annot", "/P"]
        notes = notes_of(pdf)
        assert [elem_of(pdf, n).objgen for n in notes] == [
            sect0.K[2].objgen, sect0.K[4].objgen, sect1.K[2].objgen]

        # The standard popup is retained once (not hidden or duplicated), still reciprocal, and
        # shares its note's single /Annot element through its own OBJR and StructParent.
        first = notes[0]
        popups = popups_of(pdf)
        assert len(popups) == 1
        assert first.Popup.objgen == popups[0].objgen and popups[0].Parent.objgen == first.objgen
        assert len(pdf.pages[0].obj.Annots) == 3 and len(pdf.pages[1].obj.Annots) == 1
        first_elem = elem_of(pdf, first)
        kids = kids_of(first_elem)
        assert [k.Obj.objgen for k in kids] == [first.objgen, popups[0].objgen]
        assert key_map(pdf)[int(popups[0].StructParent)].objgen == first_elem.objgen
        assert int(popups[0].StructParent) != int(first.StructParent)
        assert str(first_elem.Alt) == "Tie this balance to the lead sheet."
        # Alternate text is only ever a popup-bearing note's own exact /Contents.
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and obj.get("/Type") == Name("/StructElem"):
                assert "/ActualText" not in obj
                if "/Alt" in obj:
                    assert obj.objgen == first_elem.objgen

    # Real annotations still render identically and the page text is intact.
    for index in (0, 1):
        assert ImageChops.difference(render(src, index), render(out, index)).getbbox() is None
    assert "Opening balance agrees to prior year." in page_text(out, 0)

    validation = validate_accessible_file({"path": str(out)})
    assert validation["structuralValidation"]["passed"] is True
    if validation["independentValidator"]["status"] == "RAN":
        assert validation["independentValidator"]["passed"] is True
    else:
        assert validation["verifiedCompliant"] is False


def test_identical_bodies_get_separate_associations(tmp_path):
    src = tmp_path / "source.pdf"
    make_text_pdf(src)
    add_notes(src, [
        dict(page=0, nx=0.2, ny=0.4, contents="Agree to bank statement.", nm="same-1"),
        dict(page=0, nx=0.7, ny=0.4, contents="Agree to bank statement.", nm="same-2"),
        dict(page=1, nx=0.2, ny=0.4, contents="Agree to bank statement.", nm="same-3"),
    ])
    out = tmp_path / "accessible.pdf"
    assert export_binder(binder_spec(src, out))["accessible"]["annotationCount"] == 3
    check_associations(out, 3)
    with pikepdf.open(out) as pdf:
        notes = notes_of(pdf)
        assert len({n.objgen for n in notes}) == 3
        assert len({int(n.StructParent) for n in notes}) == 3
        assert len({elem_of(pdf, n).objgen for n in notes}) == 3
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True


def test_note_only_page_and_reordered_pages_keep_their_own_notes(tmp_path):
    src = tmp_path / "source.pdf"
    make_text_pdf(src, pages=2, blank_pages=(1,))
    add_notes(src, [
        dict(page=0, nx=0.5, ny=0.5, contents="Text page note."),
        dict(page=1, nx=0.5, ny=0.5, contents="Blank page note."),
    ])
    out = tmp_path / "reordered.pdf"
    export_binder(binder_spec(src, out, pages=[1, 0]))
    check_associations(out, 2)
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True
    with pikepdf.open(out) as pdf:
        assert str(notes_of_page(pdf.pages[0])[0].Contents) == "Blank page note."
        assert str(notes_of_page(pdf.pages[1])[0].Contents) == "Text page note."
        blank_sect = pdf.Root.StructTreeRoot.K[0].K[0]
        assert [str(k.S) for k in blank_sect.K] == ["/Annot"]
        assert len(key_map(pdf)[0]) == 0  # no MCIDs on the note-only page
        assert b"BDC" not in pdf.pages[0].obj.Contents.read_bytes()


def test_text_only_export_has_no_annotation_structure(tmp_path):
    src = tmp_path / "plain.pdf"
    make_text_pdf(src)
    out = tmp_path / "accessible.pdf"
    info = export_binder(binder_spec(src, out))["accessible"]
    assert info["annotationCount"] == 0 and info["mcidCount"] == 6
    check_associations(out, 0)
    with pikepdf.open(out) as pdf:
        assert sorted(key_map(pdf)) == [0, 1]
        assert all("/Annots" not in page.obj for page in pdf.pages)
        assert int(pdf.Root.StructTreeRoot.ParentTreeNextKey) == 2
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True


def test_already_tagged_noted_output_is_preserved_only_when_associations_are_valid(tmp_path):
    _, out, _ = accessible_fixture(tmp_path)
    with pikepdf.open(out) as pdf:
        assert apply_accessible_tagging(pdf, title="Again")["preservedExistingTree"] is True

    broken = tmp_path / "broken.pdf"
    with pikepdf.open(out) as pdf:
        note = notes_of(pdf)[0]
        elem_of(pdf, note)[Name("/K")] = Array([])
        pdf.save(broken)
    with pikepdf.open(broken) as pdf:
        before = snapshot(pdf)
        with pytest.raises(AccessibleExportRefusal, match="PDFUA_INVALID_EXISTING_STRUCTURE"):
            apply_accessible_tagging(pdf, title="Again")
        assert snapshot(pdf) == before


# ------------------------------------------------- reopen validation (existing validator)


def _no_objr(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Array([])


def _objr_wrong_object(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Dictionary(Type=Name("/OBJR"), Pg=pdf.pages[0].obj, Obj=b)


def _objr_wrong_page(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Dictionary(Type=Name("/OBJR"), Pg=pdf.pages[1].obj, Obj=a)


def _duplicate_struct_parent(pdf, a, b, c):
    b[Name("/StructParent")] = int(a.StructParent)


def _missing_struct_parent(pdf, a, b, c):
    del a[Name("/StructParent")]


def _missing_parent_tree_entry(pdf, a, b, c):
    mapping = key_map(pdf)
    del mapping[int(a.StructParent)]
    set_map(pdf, mapping)


def _mcid_array_entry(pdf, a, b, c):
    mapping = key_map(pdf)
    mapping[int(a.StructParent)] = Array([mapping[int(a.StructParent)]])
    set_map(pdf, mapping)


def _stale_parent_tree_entry(pdf, a, b, c):
    mapping = key_map(pdf)
    mapping[99] = mapping[int(a.StructParent)]
    set_map(pdf, mapping)


def _removed_annotation(pdf, a, b, c):
    del pdf.pages[1].obj[Name("/Annots")]


def _missing_body(pdf, a, b, c):
    del a[Name("/Contents")]


def _key_collides_with_page(pdf, a, b, c):
    b[Name("/StructParent")] = 0


def _popup_not_reciprocal(pdf, a, b, c):
    a[Name("/Popup")][Name("/Parent")] = b


def _popup_unlisted(pdf, a, b, c):
    del pdf.pages[0].obj.Annots[1]


def _wrong_role(pdf, a, b, c):
    elem_of(pdf, a)[Name("/S")] = Name("/P")


def _repeated_nums_key(pdf, a, b, c):
    nums = list(pdf.Root.StructTreeRoot.ParentTree.Nums)
    nums.extend([int(c.StructParent), elem_of(pdf, c)])
    pdf.Root.StructTreeRoot.ParentTree[Name("/Nums")] = Array(nums)


def _objr(pdf, page, obj, **extra):
    return Dictionary(Type=Name("/OBJR"), Pg=pdf.pages[page].obj, Obj=obj, **extra)


def _popup_missing_objr(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Array([_objr(pdf, 0, a)])


def _popup_duplicate_objr(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Array([_objr(pdf, 0, a), _objr(pdf, 0, a.Popup), _objr(pdf, 0, a.Popup)])


def _popup_objr_wrong_page(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Array([_objr(pdf, 0, a), _objr(pdf, 1, a.Popup)])


def _popup_objr_pg_name(pdf, a, b, c):
    # The element's own /Pg is the right page, so an inherited fallback would wrongly pass.
    elem = elem_of(pdf, a)
    objr = _objr(pdf, 0, a.Popup)
    objr[Name("/Pg")] = Name("/NotAPage")
    elem[Name("/K")] = Array([_objr(pdf, 0, a), objr])


def _note_objr_pg_name(pdf, a, b, c):
    elem = elem_of(pdf, c)
    objr = _objr(pdf, 1, c)
    objr[Name("/Pg")] = Name("/NotAPage")
    elem[Name("/K")] = objr


def _note_objr_pg_string(pdf, a, b, c):
    elem = elem_of(pdf, c)
    objr = _objr(pdf, 1, c)
    objr[Name("/Pg")] = String("page")
    elem[Name("/K")] = objr


def _popup_objr_crosswired(pdf, a, b, c):
    elem_of(pdf, a)[Name("/K")] = Array([_objr(pdf, 0, a), _objr(pdf, 0, b)])


def _popup_in_other_element(pdf, a, b, c):
    popup = a.Popup
    elem_of(pdf, a)[Name("/K")] = Array([_objr(pdf, 0, a)])
    elem_of(pdf, b)[Name("/K")] = Array([_objr(pdf, 0, b), _objr(pdf, 0, popup)])


def _popup_key_missing(pdf, a, b, c):
    del a.Popup[Name("/StructParent")]


def _popup_key_duplicate(pdf, a, b, c):
    a.Popup[Name("/StructParent")] = int(b.StructParent)


def _popup_key_page_collision(pdf, a, b, c):
    a.Popup[Name("/StructParent")] = 1


def _popup_key_to_other_element(pdf, a, b, c):
    mapping = key_map(pdf)
    mapping[int(a.Popup.StructParent)] = elem_of(pdf, b)
    set_map(pdf, mapping)


def _popup_key_unmapped(pdf, a, b, c):
    mapping = key_map(pdf)
    del mapping[int(a.Popup.StructParent)]
    set_map(pdf, mapping)


def _popup_key_mcid_array(pdf, a, b, c):
    mapping = key_map(pdf)
    mapping[int(a.Popup.StructParent)] = Array([elem_of(pdf, a)])
    set_map(pdf, mapping)


def _popup_listed_twice(pdf, a, b, c):
    pdf.pages[0].obj.Annots.append(a.Popup)


def _popup_moved_to_other_page(pdf, a, b, c):
    popup = a.Popup
    del pdf.pages[0].obj.Annots[1]
    pdf.pages[1].obj.Annots.append(popup)


def _popup_wrong_page_reference(pdf, a, b, c):
    a.Popup[Name("/P")] = pdf.pages[1].obj


def _popup_shared_by_two_notes(pdf, a, b, c):
    b[Name("/Popup")] = a.Popup


def _alt_stale(pdf, a, b, c):
    elem_of(pdf, a)[Name("/Alt")] = String("Old reviewer text.")


def _alt_missing(pdf, a, b, c):
    del elem_of(pdf, a)[Name("/Alt")]


def _alt_stale_after_body_edit(pdf, a, b, c):
    a[Name("/Contents")] = String("Edited after export.")


def _alt_on_plain_note_blank(pdf, a, b, c):
    elem_of(pdf, b)[Name("/Alt")] = String("   ")


def _alt_on_plain_note_not_text(pdf, a, b, c):
    elem_of(pdf, b)[Name("/Alt")] = Name("/NotText")


def _ap_empty_normal(pdf, a, b, c):
    b.AP[Name("/N")] = Dictionary()


def _ap_state_dictionary(pdf, a, b, c):
    b.AP[Name("/N")] = Dictionary(On=b.AP.N)


def _ap_not_a_form(pdf, a, b, c):
    b.AP[Name("/N")] = pdf.make_stream(b"0 g")


REOPEN_CASES = [
    pytest.param(_popup_missing_objr, "annotations_tagged", r"/Popup \d+ has no /OBJR association",
                 id="popup-missing-objr"),
    pytest.param(_popup_missing_objr, "annotations_tagged", r"/K must hold exactly the note /OBJR then its popup",
                 id="popup-element-lacks-popup-objr"),
    pytest.param(_popup_duplicate_objr, "annotations_tagged", r"/Popup \d+ is referenced by 2 /OBJR",
                 id="popup-duplicate-objr"),
    pytest.param(_popup_objr_wrong_page, "annotations_tagged", r"/Popup \d+ has an /OBJR whose /Pg is not",
                 id="popup-objr-wrong-page"),
    pytest.param(_popup_objr_pg_name, "annotations_tagged", r"/Popup \d+ has an /OBJR with a malformed /Pg",
                 id="popup-objr-pg-name-no-inherited-fallback"),
    pytest.param(_note_objr_pg_name, "annotations_tagged", r"has an /OBJR with a malformed /Pg",
                 id="note-objr-pg-name-no-inherited-fallback"),
    pytest.param(_note_objr_pg_string, "annotations_tagged",
                 r"has an /OBJR with a malformed /Pg", id="note-objr-pg-string"),
    pytest.param(_popup_objr_crosswired, "annotations_tagged", r"/K must hold exactly the note /OBJR",
                 id="popup-objr-crosswired"),
    pytest.param(_popup_in_other_element, "annotations_tagged", r"not under the same /Annot element as its parent",
                 id="popup-in-other-element"),
    pytest.param(_popup_key_missing, "annotations_tagged", r"/Popup \d+ lacks an integer /StructParent",
                 id="popup-key-missing"),
    pytest.param(_popup_key_duplicate, "annotations_tagged", "keys must be unique", id="popup-key-duplicate"),
    pytest.param(_popup_key_page_collision, "annotations_tagged",
                 r"/Popup \d+ /StructParent 1 collides with a page", id="popup-key-page-collision"),
    pytest.param(_popup_key_to_other_element, "annotations_tagged", r"/Popup \d+ /ParentTree owner differs",
                 id="popup-key-cross-wired"),
    pytest.param(_popup_key_unmapped, "annotations_tagged", r"/Popup \d+ /StructParent \d+ has no /ParentTree",
                 id="popup-key-unmapped"),
    pytest.param(_popup_key_mcid_array, "annotations_tagged", r"/Popup \d+ /StructParent \d+ maps to an MCID array",
                 id="popup-key-mcid-array"),
    pytest.param(_popup_listed_twice, "annotations_tagged", "duplicate popup occurrence",
                 id="popup-duplicate-occurrence"),
    pytest.param(_popup_moved_to_other_page, "annotations_tagged", r"/Popup /Parent is not an annotation on the same page",
                 id="popup-wrong-page-listing"),
    pytest.param(_popup_moved_to_other_page, "annotations_tagged", r"/Popup \d+ has an /OBJR whose /Pg is not",
                 id="popup-wrong-page-objr"),
    pytest.param(_popup_wrong_page_reference, "annotations_tagged", r"/Popup \d+ names a different page in /P",
                 id="popup-wrong-page-p"),
    pytest.param(_popup_shared_by_two_notes, "annotations_tagged", "shared or cross-wired popup",
                 id="popup-shared-by-two-notes"),
    pytest.param(_alt_stale, "annotations_tagged", r"/Alt is stale", id="stale-alt"),
    pytest.param(_alt_missing, "annotations_tagged", r"popup has no accessible text", id="missing-alt"),
    pytest.param(_alt_stale_after_body_edit, "annotations_tagged", r"/Alt is stale", id="alt-after-body-edit"),
    pytest.param(_alt_on_plain_note_blank, "annotations_tagged", r"/Alt is malformed", id="blank-alt-plain-note"),
    pytest.param(_alt_on_plain_note_not_text, "annotations_tagged", r"/Alt is malformed",
                 id="non-text-alt-plain-note"),
    pytest.param(_ap_empty_normal, "annotations_tagged", r"empty /AP /N dictionary", id="empty-normal-appearance"),
    pytest.param(_ap_state_dictionary, "annotations_tagged", r"appearance-state dictionary",
                 id="state-dictionary-appearance"),
    pytest.param(_ap_not_a_form, "annotations_tagged", r"not a Form XObject", id="non-form-appearance"),
    pytest.param(_no_objr, "annotations_tagged", "no /OBJR association", id="removed-objr"),
    pytest.param(_objr_wrong_object, "annotations_tagged", "no /OBJR association", id="wrong-objr-target"),
    pytest.param(_objr_wrong_page, "annotations_tagged", "/Pg is not the page that holds it", id="wrong-page"),
    pytest.param(_duplicate_struct_parent, "annotations_tagged", "keys must be unique", id="duplicate-key"),
    pytest.param(_missing_struct_parent, "annotations_tagged", "lacks an integer /StructParent", id="no-key"),
    pytest.param(_missing_parent_tree_entry, "annotations_tagged", "has no /ParentTree entry",
                 id="no-parent-tree-entry"),
    pytest.param(_mcid_array_entry, "annotations_tagged", "maps to an MCID array", id="mcid-array-entry"),
    pytest.param(_stale_parent_tree_entry, "annotations_tagged", "stale entry", id="stale-entry"),
    pytest.param(_removed_annotation, "annotations_tagged", "not an annotation on any page", id="stale-objr"),
    pytest.param(_missing_body, "annotations_tagged", "no meaningful /Contents body", id="missing-body"),
    pytest.param(_key_collides_with_page, "annotations_tagged", "collides with a page", id="page-key-collision"),
    pytest.param(_popup_not_reciprocal, "annotations_tagged", "not the reciprocal popup", id="popup-mismatch"),
    pytest.param(_popup_unlisted, "annotations_tagged", "names a /Popup that is not on the same page",
                 id="popup-unlisted"),
    pytest.param(_wrong_role, "annotations_tagged", "under an /Annot structure element", id="wrong-role"),
    pytest.param(_repeated_nums_key, "mcid_parent_tree_consistent", "repeats key", id="repeated-nums-key"),
]


def test_reopen_validator_passes_the_unmodified_export(tmp_path):
    _, out, _ = accessible_fixture(tmp_path)
    report = validate_pdfua_structural(out.read_bytes())
    assert report["passed"] is True and failing(report) == {}


@pytest.mark.parametrize("mutate, rule, phrase", REOPEN_CASES)
def test_reopen_validator_rejects_broken_associations(tmp_path, mutate, rule, phrase):
    _, out, _ = accessible_fixture(tmp_path)
    broken = tmp_path / "broken.pdf"
    with pikepdf.open(out) as pdf:
        a, b, c = notes_of(pdf)
        mutate(pdf, a, b, c)
        pdf.save(broken)
    report = validate_pdfua_structural(broken.read_bytes())
    assert report["passed"] is False
    problems = failing(report)
    assert rule in problems, problems
    assert re.search(phrase, problems[rule]), problems[rule]


# ---------------------------------------------------------------------- refusal before output


def _note(extra=None, drop=(), contents="Reviewer body text."):
    """One note on page 1; `extra` is a factory so no PDF object is shared between tests."""
    def build(pdf):
        attach_note(pdf, 0, 0.5, 0.5, contents, extra=extra(pdf) if extra else None, drop=drop)
    return build


def _reply(pdf):
    parent = attach_note(pdf, 0, 0.3, 0.3, "Parent note.")
    attach_note(pdf, 0, 0.6, 0.6, "Reply note.", extra={"/IRT": parent})


def _link_only(pdf):
    link = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([72, 690, 300, 710]),
        Border=Array([0, 0, 0])))
    pdf.pages[0].obj.Annots = pdf.make_indirect(Array([link]))


def _free_text(pdf):
    free = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/FreeText"), Rect=Array([72, 400, 300, 440]),
        Contents=String("Typed on the page"), DA=String("/Helv 12 Tf 0 g")))
    pdf.pages[0].obj.Annots = pdf.make_indirect(Array([free]))


def _orphan_popup(pdf):
    note = attach_note(pdf, 0, 0.5, 0.5, "Body text.")
    pdf.pages[0].obj.Annots.append(pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Popup"), Rect=Array([300, 300, 500, 400]),
        Parent=note, Open=False)))


def _popup_wrong_parent(pdf):
    first = attach_note(pdf, 0, 0.3, 0.3, "First body.", popup=True)
    second = attach_note(pdf, 0, 0.6, 0.6, "Second body.")
    first[Name("/Popup")][Name("/Parent")] = second


def _popup_unlisted_ref(pdf):
    attach_note(pdf, 0, 0.5, 0.5, "Body text.", popup=True)
    del pdf.pages[0].obj.Annots[1]


def _popup_with_action(pdf):
    note = attach_note(pdf, 0, 0.5, 0.5, "Body text.", popup=True)
    note.Popup[Name("/A")] = Dictionary(S=Name("/URI"), URI=String("https://example.invalid/"))


def _shared_between_pages(pdf, drop=()):
    note = attach_note(pdf, 0, 0.5, 0.5, "Shared body.", drop=drop)
    pdf.pages[1].obj.Annots = pdf.make_indirect(Array([note]))


def _shared_without_page_reference(pdf):
    """No /P at all, so the shared-object guard is the only check that can refuse it."""
    _shared_between_pages(pdf, drop=("/P",))


def _form_stream(pdf, content=b"0.9 0.8 0.1 rg 0 0 20 20 re f", bbox=(0, 0, 20, 20), subtype="/Form"):
    form = pdf.make_stream(content)
    form.Type = Name("/XObject")
    if subtype:
        form.Subtype = Name(subtype)
    if bbox:
        form.BBox = Array(list(bbox))
    form.Resources = Dictionary()
    return form


def _listed_twice(pdf):
    note = attach_note(pdf, 0, 0.5, 0.5, "Twice body.")
    pdf.pages[0].obj.Annots.append(note)


def _direct_annotation(pdf):
    pdf.pages[0].obj.Annots = Array([Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([100, 500, 124, 524]),
        Contents=String("Direct body."))])


def _wrong_page_reference(pdf):
    attach_note(pdf, 0, 0.5, 0.5, "Body text.", extra={"/P": pdf.pages[1].obj})


UNSUPPORTED = "PDFUA_UNSUPPORTED_ANNOTATION"
REFUSAL_CASES = [
    pytest.param(
        _note(extra=lambda pdf: {"/A": Dictionary(S=Name("/URI"), URI=String("https://example.invalid/"))}),
        f"{UNSUPPORTED}.*carries /A, an action", True, id="action"),
    pytest.param(_note(extra=lambda pdf: {"/AA": Dictionary()}), f"{UNSUPPORTED}.*carries /AA", True,
                 id="additional-action"),
    pytest.param(_note(drop=("/Contents",)), f"{UNSUPPORTED}.*meaningful /Contents", True, id="missing-body"),
    pytest.param(_note(contents="  \n  "), f"{UNSUPPORTED}.*meaningful /Contents", True, id="blank-body"),
    pytest.param(_note(extra=lambda pdf: {"/Contents": Name("/NotText")}),
                 f"{UNSUPPORTED}.*meaningful /Contents", True, id="non-text-body"),
    pytest.param(_note(extra=lambda pdf: {"/F": 2}), f"{UNSUPPORTED}.*hidden or invisible", True, id="hidden"),
    pytest.param(_note(extra=lambda pdf: {"/StructParent": 7}), f"{UNSUPPORTED}.*stale /StructParent", True,
                 id="stale-struct-parent"),
    pytest.param(_note(extra=lambda pdf: {"/RC": String("<body>Rich</body>")}),
                 f"{UNSUPPORTED}.*rich text", True, id="rich-text"),
    pytest.param(_note(extra=lambda pdf: {"/WPT_Data": String("{}")}),
                 f"{UNSUPPORTED}.*private LedgerPDF", True, id="private-payload"),
    pytest.param(_note(extra=lambda pdf: {"/Rect": Array([2000, 2000, 2024, 2024])}),
                 f"{UNSUPPORTED}.*outside the visible page area", True, id="off-page"),
    pytest.param(_reply, f"{UNSUPPORTED}.*carries /IRT", True, id="reply-thread"),
    pytest.param(_link_only, "PDFUA_UNTAGGED_ANNOTATIONS.*Link", True, id="link-annotation"),
    pytest.param(_free_text, "PDFUA_UNTAGGED_ANNOTATIONS.*FreeText", True, id="unexpected-subtype"),
    pytest.param(_orphan_popup, f"{UNSUPPORTED}.*not the reciprocal popup", True, id="orphan-popup"),
    pytest.param(_popup_wrong_parent, f"{UNSUPPORTED}.*whose /Parent is not this note", True,
                 id="popup-wrong-parent"),
    pytest.param(_popup_unlisted_ref, f"{UNSUPPORTED}.*not an annotation on the same page", True,
                 id="popup-not-listed"),
    pytest.param(_popup_with_action, f"{UNSUPPORTED}.*/Popup of .* carries /A", True, id="popup-action"),
    # The binder repoints /P at the last page that shares an object, so the shared-object guard is
    # exercised directly: without /P, and with a controlled /P naming the first page. The binder
    # path is covered separately by test_shared_note_through_the_binder_is_refused_precisely.
    pytest.param(_shared_without_page_reference, f"{UNSUPPORTED}.*shared or listed more than once", False,
                 id="shared-between-pages-no-p"),
    pytest.param(_shared_between_pages, f"{UNSUPPORTED}.*shared or listed more than once", False,
                 id="shared-between-pages-controlled-p"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary()}), f"{UNSUPPORTED}.*no /N normal appearance", True,
                 id="ap-without-normal"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=Dictionary())}),
                 f"{UNSUPPORTED}.*empty /AP /N dictionary", True, id="ap-empty-normal"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=Dictionary(On=_form_stream(pdf), Off=_form_stream(pdf)))}),
                 f"{UNSUPPORTED}.*appearance-state dictionary", True, id="ap-unresolved-states"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=Name("/Nope"))}),
                 f"{UNSUPPORTED}.*wrong type", True, id="ap-wrong-type-name"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=String("form"))}),
                 f"{UNSUPPORTED}.*wrong type", True, id="ap-wrong-type-string"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Name("/Nope")}),
                 f"{UNSUPPORTED}.*malformed /AP", True, id="ap-not-a-dictionary"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=_form_stream(pdf, subtype=None))}),
                 f"{UNSUPPORTED}.*not a Form XObject", True, id="ap-stream-not-a-form"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=_form_stream(pdf, subtype="/Image"))}),
                 f"{UNSUPPORTED}.*not a Form XObject", True, id="ap-image-stream"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=_form_stream(pdf, bbox=None))}),
                 f"{UNSUPPORTED}.*no usable /BBox", True, id="ap-form-without-bbox"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=_form_stream(pdf, bbox=(0, 0, 0, 0)))}),
                 f"{UNSUPPORTED}.*no usable /BBox", True, id="ap-form-empty-bbox"),
    pytest.param(_note(extra=lambda pdf: {"/AP": Dictionary(N=_form_stream(pdf, content=b""))}),
                 f"{UNSUPPORTED}.*no content", True, id="ap-form-empty-content"),
    pytest.param(_listed_twice, f"{UNSUPPORTED}.*shared or listed more than once", True, id="listed-twice"),
    pytest.param(_direct_annotation, f"{UNSUPPORTED}.*direct object", True, id="direct-annotation"),
    # The binder repoints /P at the new page, so a wrong /P is only reachable through the direct API.
    pytest.param(_wrong_page_reference, f"{UNSUPPORTED}.*different page in /P", False, id="wrong-page"),
]


@pytest.mark.parametrize("build, pattern, via_binder", REFUSAL_CASES)
def test_unsupported_or_ambiguous_notes_are_refused_before_output(tmp_path, build, pattern, via_binder):
    src = tmp_path / "source.pdf"
    make_text_pdf(src)
    edit(src, build)
    source_bytes = src.read_bytes()

    # Direct API: refused with the PDF object left exactly as it was.
    with pikepdf.open(src) as pdf:
        before = snapshot(pdf)
        with pytest.raises(AccessibleExportRefusal, match=pattern):
            apply_accessible_tagging(pdf, title="Refusal")
        assert snapshot(pdf) == before

    if not via_binder:
        return
    # Binder API: no output, the prior destination bytes and the source are untouched.
    destination = tmp_path / "existing.pdf"
    prior = b"%PDF-1.7\nprior good binder bytes\n"
    destination.write_bytes(prior)
    with pytest.raises(AccessibleExportRefusal, match=pattern):
        export_binder(binder_spec(src, destination))
    assert destination.read_bytes() == prior
    assert src.read_bytes() == source_bytes
    assert sorted(p.name for p in tmp_path.iterdir()) == ["existing.pdf", "source.pdf"]


# ------------------------------------------- UA-MIXED-NOTE-02/04/05 (visibility, roles, safety)
#
# These tests exercise OUR structural checker (`validate_pdfua_structural` and the preserve-existing
# path). They do not claim, and cannot establish, external PDF/UA conformance (veraPDF).


def _crop_of(crop):
    return crop if crop is not None else (0, 0, 612, 792)


def edge_source(tmp_path: Path, crop) -> Path:
    """One text page with one popup-bearing note, optionally under a non-default CropBox."""
    src = tmp_path / "edge-source.pdf"
    make_text_pdf(src, pages=1)

    def build(pdf):
        if crop is not None:
            pdf.pages[0].obj[Name("/CropBox")] = Array(list(crop))
        attach_note(pdf, 0, 0.5, 0.5, "Edge body.", popup=True, nm="edge-note")

    edit(src, build)
    return src


def tagged_edge_fixture(tmp_path: Path, crop) -> Path:
    """A tagged file produced by the untagged writer from `edge_source` (direct API)."""
    src = edge_source(tmp_path, crop)
    out = tmp_path / "edge-tagged.pdf"
    with pikepdf.open(src) as pdf:
        assert apply_accessible_tagging(pdf, title="Edge")["annotationCount"] == 1
        pdf.save(out)
    return out


def edge_rects(crop):
    """Rects touching only the crop edge/corner (invisible) and rects partly overlapping it."""
    x0, y0, x1, y1 = _crop_of(crop)
    xm, ym = (x0 + x1) // 2, (y0 + y1) // 2
    touching = {
        "left": (x0 - 24, ym, x0, ym + 24),
        "right": (x1, ym, x1 + 24, ym + 24),
        "bottom": (xm, y0 - 24, xm + 24, y0),
        "top": (xm, y1, xm + 24, y1 + 24),
        "corner": (x1, y1, x1 + 24, y1 + 24),
    }
    overlapping = {
        "left": (x0 - 12, ym, x0 + 12, ym + 24),
        "right": (x1 - 12, ym, x1 + 12, ym + 24),
        "bottom": (xm, y0 - 12, xm + 24, y0 + 12),
        "top": (xm, y1 - 12, xm + 24, y1 + 12),
        "corner": (x1 - 12, y1 - 12, x1 + 12, y1 + 12),
    }
    return touching, overlapping


def set_first_note_rect(pdf, rect) -> None:
    notes_of(pdf)[0][Name("/Rect")] = Array(list(rect))


def mutate_tagged(out: Path, tmp_path: Path, change, name: str = "mutated.pdf") -> Path:
    path = tmp_path / name
    with pikepdf.open(out) as pdf:
        change(pdf)
        pdf.save(path)
    return path


def assert_preserve_refuses(path: Path) -> None:
    with pikepdf.open(path) as pdf:
        before = snapshot(pdf)
        with pytest.raises(AccessibleExportRefusal, match="PDFUA_INVALID_EXISTING_STRUCTURE"):
            apply_accessible_tagging(pdf, title="Again")
        assert snapshot(pdf) == before


def assert_preserve_accepts(path: Path) -> Path:
    resaved = path.with_name(path.stem + "-resaved.pdf")
    with pikepdf.open(path) as pdf:
        assert apply_accessible_tagging(pdf, title="Again")["preservedExistingTree"] is True
        pdf.save(resaved)
    assert validate_pdfua_structural(resaved.read_bytes())["passed"] is True
    return resaved


CROP_CASES = [pytest.param(None, id="default-crop"), pytest.param((36, 48, 576, 760), id="offset-crop")]
EDGE_NAMES = ["left", "right", "bottom", "top", "corner"]


@pytest.mark.parametrize("crop", CROP_CASES)
@pytest.mark.parametrize("edge", EDGE_NAMES)
def test_untagged_writer_edge_contact_is_invisible_and_partial_overlap_is_visible(tmp_path, crop, edge):
    touching, overlapping = edge_rects(crop)

    src = edge_source(tmp_path, crop)
    edit(src, lambda pdf: set_first_note_rect(pdf, touching[edge]))
    with pikepdf.open(src) as pdf:
        before = snapshot(pdf)
        with pytest.raises(AccessibleExportRefusal, match=f"{UNSUPPORTED}.*outside the visible page area"):
            apply_accessible_tagging(pdf, title="Edge")
        assert snapshot(pdf) == before

    visible = tmp_path / "visible"
    visible.mkdir()
    src_ok = edge_source(visible, crop)
    edit(src_ok, lambda pdf: set_first_note_rect(pdf, overlapping[edge]))
    out = visible / "tagged.pdf"
    with pikepdf.open(src_ok) as pdf:
        assert apply_accessible_tagging(pdf, title="Edge")["annotationCount"] == 1
        pdf.save(out)
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True


@pytest.mark.parametrize("crop", CROP_CASES)
@pytest.mark.parametrize("edge", EDGE_NAMES)
def test_preserve_and_reopen_edge_contact_is_invisible_and_partial_overlap_is_visible(tmp_path, crop, edge):
    touching, overlapping = edge_rects(crop)
    out = tagged_edge_fixture(tmp_path, crop)
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True

    hidden = mutate_tagged(out, tmp_path, lambda pdf: set_first_note_rect(pdf, touching[edge]), "touching.pdf")
    report = validate_pdfua_structural(hidden.read_bytes())
    assert report["passed"] is False
    assert re.search(r"lies entirely outside the visible page area", failing(report)["annotations_tagged"])
    assert_preserve_refuses(hidden)

    shown = mutate_tagged(out, tmp_path, lambda pdf: set_first_note_rect(pdf, overlapping[edge]), "overlap.pdf")
    assert validate_pdfua_structural(shown.read_bytes())["passed"] is True
    assert_preserve_accepts(shown)


def test_preserve_rejects_an_unusable_note_rect(tmp_path):
    out = tagged_edge_fixture(tmp_path, None)
    for name, rect in (("flat", (100, 100, 100, 130)), ("short", (100, 100, 130))):
        broken = mutate_tagged(out, tmp_path, lambda pdf, r=rect: set_first_note_rect(pdf, r), f"{name}.pdf")
        assert "has no valid /Rect" in failing(validate_pdfua_structural(broken.read_bytes()))["annotations_tagged"]
        assert_preserve_refuses(broken)


ROLE = "under an /Annot structure element"


def _roles(notes_index, role, entries=None, drop_role_map=False, role_map_value=None):
    """Mutator: give the elements of the chosen notes `role` and add /RoleMap `entries`."""
    def change(pdf):
        notes = notes_of(pdf)
        for index in notes_index:
            elem_of(pdf, notes[index])[Name("/S")] = Name(role)
        tree = pdf.Root.StructTreeRoot
        if drop_role_map:
            del tree[Name("/RoleMap")]
        elif role_map_value is not None:
            tree[Name("/RoleMap")] = role_map_value()
        for key, value in (entries or {}).items():
            # Callables build a fresh PDF object per test; names are immutable and shared safely.
            tree.RoleMap[Name(key)] = value() if isinstance(value, types.FunctionType) else value
    return change


ROLE_POSITIVES = [
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/Annot")}), id="direct-custom-role"),
    pytest.param(
        _roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/ReviewNote"), "/ReviewNote": Name("/Annot")}),
        id="chained-custom-role"),
    pytest.param(_roles([0], "/StickyNote", {"/StickyNote": Name("/Annot")}), id="mixed-literal-and-custom"),
    pytest.param(_roles([1], "/Annot"), id="literal-annot-without-mapping"),
]

ROLE_NEGATIVES = [
    pytest.param(_roles([0, 1, 2], "/StickyNote"), "absent from /RoleMap", id="absent-mapping"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", drop_role_map=True), "no usable /RoleMap", id="no-role-map"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", role_map_value=lambda: Array([Name("/Annot")])),
                 "no usable /RoleMap", id="role-map-not-a-dictionary"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/Loop"), "/Loop": Name("/StickyNote")}),
                 "cyclic", id="cyclic-mapping"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/StickyNote")}),
                 "cyclic", id="self-cycle"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": lambda: String("Annot")}),
                 "malformed", id="malformed-string-target"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": lambda: Array([Name("/Annot")])}),
                 "malformed", id="malformed-array-target"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": lambda: Dictionary(S=Name("/Annot"))}),
                 "malformed", id="malformed-dictionary-target"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/P")}),
                 "resolves to /P", id="unrelated-standard-target"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/Note")}),
                 "resolves to /Note", id="unrelated-note-target"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/StickyNote": Name("/Other")}),
                 "custom role /Other is absent", id="chain-ends-unmapped"),
    pytest.param(_roles([0, 1, 2], "/StickyNote", {"/Unrelated": Name("/Annot")}),
                 "absent from /RoleMap", id="mapping-for-a-different-role"),
    pytest.param(_roles([2], "/P"), "resolves to /P", id="plain-note-wrong-standard-role"),
]


@pytest.mark.parametrize("change", ROLE_POSITIVES)
def test_valid_role_mappings_are_honored_and_preserved_on_save(tmp_path, change):
    _, out, _ = accessible_fixture(tmp_path)
    mapped = mutate_tagged(out, tmp_path, change, "mapped.pdf")
    report = validate_pdfua_structural(mapped.read_bytes())
    assert report["passed"] is True, failing(report)

    with pikepdf.open(mapped) as pdf:
        roles_before = [str(elem_of(pdf, n).S) for n in notes_of(pdf)]
        entries_before = {str(k): str(v) for k, v in pdf.Root.StructTreeRoot.RoleMap.items()}

    resaved = assert_preserve_accepts(mapped)
    with pikepdf.open(resaved) as pdf:
        assert [str(elem_of(pdf, n).S) for n in notes_of(pdf)] == roles_before
        entries_after = {str(k): str(v) for k, v in pdf.Root.StructTreeRoot.RoleMap.items()}
        for key, value in entries_before.items():
            assert entries_after[key] == value


@pytest.mark.parametrize("change, phrase", ROLE_NEGATIVES)
def test_absent_cyclic_malformed_or_unrelated_role_mappings_are_rejected(tmp_path, change, phrase):
    _, out, _ = accessible_fixture(tmp_path)
    broken = mutate_tagged(out, tmp_path, change, "role-broken.pdf")
    report = validate_pdfua_structural(broken.read_bytes())
    assert report["passed"] is False
    detail = failing(report)["annotations_tagged"]
    assert ROLE in detail and phrase in detail, detail
    assert_preserve_refuses(broken)


def test_standard_role_remapping_is_still_rejected_even_when_it_points_at_annot(tmp_path):
    _, out, _ = accessible_fixture(tmp_path)
    broken = mutate_tagged(out, tmp_path, _roles([], "/P", {"/P": Name("/Annot")}), "remap.pdf")
    report = validate_pdfua_structural(broken.read_bytes())
    assert failing(report).get("struct_tree_root")
    assert_preserve_refuses(broken)


def _set_on(target, key, factory):
    def mutate(pdf, note):
        holder = note if target == "note" else note[Name("/Popup")]
        holder[Name(key)] = factory(pdf, note)
    return mutate


def _uri_action(pdf, note):
    return Dictionary(S=Name("/URI"), URI=String("https://example.invalid/"))


# (id, mutation, phrase for the untagged writer, phrase for the reopen audit / preserve path)
SAFETY_CASES = [
    pytest.param(_set_on("note", "/A", _uri_action),
                 "carries /A, an action", "carries /A, an action", id="note-action"),
    pytest.param(_set_on("note", "/AA", lambda pdf, note: Dictionary()),
                 "carries /AA, an additional action", "carries /AA, an additional action",
                 id="note-additional-action"),
    pytest.param(_set_on("note", "/Dest", lambda pdf, note: Array([pdf.pages[0].obj, Name("/Fit")])),
                 "carries /Dest, a destination", "carries /Dest, a destination", id="note-destination"),
    pytest.param(_set_on("note", "/RC", lambda pdf, note: String("<body>Rich</body>")),
                 "carries /RC, rich text", "carries /RC, rich text", id="note-rich-text"),
    pytest.param(_set_on("note", "/IRT", lambda pdf, note: note),
                 "carries /IRT, a reply thread", "carries /IRT, a reply thread", id="note-reply"),
    pytest.param(_set_on("note", "/State", lambda pdf, note: String("Accepted")),
                 "carries /State, a review state", "carries /State, a review state", id="note-state"),
    pytest.param(_set_on("note", "/OC", lambda pdf, note: Dictionary(Type=Name("/OCG"))),
                 "carries /OC, optional content", "carries /OC, optional content", id="note-optional-content"),
    pytest.param(_set_on("note", "/FS", lambda pdf, note: Dictionary(Type=Name("/Filespec"))),
                 "carries /FS, a file specification", "carries /FS, a file specification", id="note-file-spec"),
    pytest.param(_set_on("note", "/WPT_Data", lambda pdf, note: String("{}")),
                 "private LedgerPDF", "private LedgerPDF", id="note-private-payload"),
    pytest.param(_set_on("note", "/Zzz", lambda pdf, note: String("x")),
                 "carries /Zzz, an unsupported entry", "carries /Zzz, an unsupported entry",
                 id="note-unsupported-entry"),
    pytest.param(_set_on("note", "/F", lambda pdf, note: 1), "hidden or invisible", "hidden or invisible",
                 id="note-invisible-flag"),
    pytest.param(_set_on("note", "/F", lambda pdf, note: 2), "hidden or invisible", "hidden or invisible",
                 id="note-hidden-flag"),
    pytest.param(_set_on("note", "/F", lambda pdf, note: 32), "hidden or invisible", "hidden or invisible",
                 id="note-no-view-flag"),
    pytest.param(_set_on("note", "/F", lambda pdf, note: -1), "invalid /F flags value", "invalid /F flags value",
                 id="note-negative-flags"),
    pytest.param(_set_on("note", "/F", lambda pdf, note: String("x")),
                 "invalid /F flags value", "invalid /F flags value", id="note-text-flags"),
    pytest.param(_set_on("note", "/Type", lambda pdf, note: Name("/Foo")),
                 "invalid /Type", "invalid /Type", id="note-wrong-type"),
    pytest.param(_set_on("popup", "/A", _uri_action),
                 r"/Popup of .*carries /A, an action", r"/Popup \d+ carries /A, an action", id="popup-action"),
    pytest.param(_set_on("popup", "/AA", lambda pdf, note: Dictionary()),
                 r"/Popup of .*carries /AA, an additional action",
                 r"/Popup \d+ carries /AA, an additional action", id="popup-additional-action"),
    pytest.param(_set_on("popup", "/RC", lambda pdf, note: String("<body>Rich</body>")),
                 r"/Popup of .*carries /RC, rich text", r"/Popup \d+ carries /RC, rich text",
                 id="popup-rich-text"),
    pytest.param(_set_on("popup", "/Zzz", lambda pdf, note: String("x")),
                 r"/Popup of .*carries /Zzz, an unsupported entry",
                 r"/Popup \d+ carries /Zzz, an unsupported entry", id="popup-unsupported-entry"),
]


@pytest.mark.parametrize("mutate, untagged_phrase, tagged_phrase", SAFETY_CASES)
def test_untagged_and_tagged_paths_enforce_the_same_note_safety_checks(
        tmp_path, mutate, untagged_phrase, tagged_phrase):
    # Untagged writer: refused before output, object untouched.
    src = tmp_path / "source.pdf"
    make_text_pdf(src)
    edit(src, lambda pdf: mutate(pdf, attach_note(pdf, 0, 0.5, 0.5, "Body text.", popup=True)))
    with pikepdf.open(src) as pdf:
        before = snapshot(pdf)
        with pytest.raises(AccessibleExportRefusal, match=f"{UNSUPPORTED}.*{untagged_phrase}"):
            apply_accessible_tagging(pdf, title="Safety")
        assert snapshot(pdf) == before

    # Tagged preserve path and reopen audit: the same defect is rejected.
    out = tagged_edge_fixture(tmp_path, None)
    broken = mutate_tagged(out, tmp_path, lambda pdf: mutate(pdf, notes_of(pdf)[0]), "unsafe.pdf")
    report = validate_pdfua_structural(broken.read_bytes())
    assert report["passed"] is False
    assert re.search(tagged_phrase, failing(report)["annotations_tagged"]), failing(report)
    assert_preserve_refuses(broken)


def test_tagged_notes_keep_legitimate_metadata_without_false_rejection(tmp_path):
    out = tagged_edge_fixture(tmp_path, None)

    def decorate(pdf):
        note = notes_of(pdf)[0]
        assert "/StructParent" in note and "/StructParent" in note.Popup
        note[Name("/Subj")] = String("Review")
        note[Name("/CA")] = 1
        note[Name("/M")] = String("D:20260101000000Z")
        note[Name("/Border")] = Array([0, 0, 1])
        note[Name("/F")] = 4
        note.Popup[Name("/Open")] = True

    path = mutate_tagged(out, tmp_path, decorate, "decorated.pdf")
    assert validate_pdfua_structural(path.read_bytes())["passed"] is True
    assert_preserve_accepts(path)


def add_tagged_link(pdf) -> None:
    """A properly tagged /Link annotation, which legitimately carries an /A action."""
    page = pdf.pages[0].obj
    mapping = key_map(pdf)
    key = max(mapping) + 1
    link = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([72, 690, 300, 710]),
        Border=Array([0, 0, 0]), A=Dictionary(S=Name("/URI"), URI=String("https://example.invalid/")),
        StructParent=key, P=page))
    page.Annots.append(link)
    sect = pdf.Root.StructTreeRoot.K[0].K[0]
    elem = pdf.make_indirect(Dictionary(
        Type=Name("/StructElem"), S=Name("/Link"), P=sect, Pg=page,
        K=Dictionary(Type=Name("/OBJR"), Pg=page, Obj=link)))
    sect.K.append(elem)
    mapping[key] = elem
    set_map(pdf, mapping)
    pdf.Root.StructTreeRoot[Name("/ParentTreeNextKey")] = key + 1


def test_non_note_tagged_annotations_are_not_judged_by_note_checks(tmp_path):
    out = tagged_edge_fixture(tmp_path, None)
    linked = mutate_tagged(out, tmp_path, add_tagged_link, "linked.pdf")
    report = validate_pdfua_structural(linked.read_bytes())
    assert report["passed"] is True, failing(report)
    assert_preserve_accepts(linked)

    def unsafe_note(pdf):
        add_tagged_link(pdf)
        notes_of(pdf)[0][Name("/A")] = _uri_action(pdf, None)

    broken = mutate_tagged(out, tmp_path, unsafe_note, "linked-unsafe.pdf")
    detail = failing(validate_pdfua_structural(broken.read_bytes()))["annotations_tagged"]
    assert "carries /A, an action" in detail and "Link" not in detail
    assert_preserve_refuses(broken)


def test_structural_checker_never_claims_external_conformance(tmp_path):
    out = tagged_edge_fixture(tmp_path, None)
    report = validate_pdfua_structural(out.read_bytes())
    assert report["validator"] == "structural_iso14289_1_subset" and report["passed"] is True
    with pikepdf.open(out) as pdf:
        assert apply_accessible_tagging(pdf, title="Again")["complianceVerified"] is False
    validation = validate_accessible_file({"path": str(out)})
    if validation["independentValidator"]["status"] != "RAN":
        assert validation["verifiedCompliant"] is False


def test_shared_note_through_the_binder_is_refused_precisely(tmp_path, tmp_path_factory):
    """The binder, not the source, decides whether two pages still share one note object.

    When it does (it repoints /P at the last sharing page), the first page's note names a
    different page and the export is refused with exactly that reason. When the binder copies the
    note per page, nothing is shared and both notes are tagged. Either way nothing is guessed.
    """
    src = tmp_path / "source.pdf"
    make_text_pdf(src)
    edit(src, _shared_between_pages)
    source_bytes = src.read_bytes()

    probe = tmp_path_factory.mktemp("probe") / "probe.pdf"
    export_binder({**binder_spec(src, probe), "accessible": False})
    with pikepdf.open(probe) as pdf:
        shared = pdf.pages[0].obj.Annots[0].objgen == pdf.pages[1].obj.Annots[0].objgen

    destination = tmp_path / "existing.pdf"
    prior = b"%PDF-1.7\nprior good binder bytes\n"
    destination.write_bytes(prior)
    if shared:
        with pytest.raises(AccessibleExportRefusal, match=f"{UNSUPPORTED}.*Page 1: .*names a different page in /P"):
            export_binder(binder_spec(src, destination))
        assert destination.read_bytes() == prior
        assert sorted(p.name for p in tmp_path.iterdir()) == ["existing.pdf", "source.pdf"]
    else:
        out = tmp_path / "accessible.pdf"
        assert export_binder(binder_spec(src, out))["accessible"]["annotationCount"] == 2
        check_associations(out, 2)
        assert destination.read_bytes() == prior
    assert src.read_bytes() == source_bytes


def test_shared_object_guard_needs_no_page_reference(tmp_path):
    """The guard refuses on object identity alone: no /P is consulted or required."""
    src = tmp_path / "source.pdf"
    make_text_pdf(src)
    edit(src, _shared_without_page_reference)
    with pikepdf.open(src) as pdf:
        assert "/P" not in pdf.pages[0].obj.Annots[0]
        assert pdf.pages[0].obj.Annots[0].objgen == pdf.pages[1].obj.Annots[0].objgen
        with pytest.raises(AccessibleExportRefusal, match=f"{UNSUPPORTED}.*Page 2: .*shared or listed more than once"):
            apply_accessible_tagging(pdf, title="Shared")


def test_explicit_usable_and_absent_appearances_are_accepted(tmp_path):
    src = tmp_path / "source.pdf"
    make_text_pdf(src)

    def build(pdf):
        attach_note(pdf, 0, 0.3, 0.45, "Ordinary native marker note.")
        custom = attach_note(pdf, 0, 0.7, 0.45, "Custom appearance note.")
        custom[Name("/AP")] = Dictionary(N=_form_stream(pdf))
        attach_note(pdf, 1, 0.5, 0.5, "Standard note without a custom appearance.", drop=("/AP",))

    edit(src, build)
    out = tmp_path / "accessible.pdf"
    assert export_binder(binder_spec(src, out))["accessible"]["annotationCount"] == 3
    check_associations(out, 3)
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True
    with pikepdf.open(out) as pdf:
        native, custom, bare = notes_of(pdf)
        assert isinstance(native.AP.N, pikepdf.Stream) and native.AP.N.Subtype == Name("/Form")
        assert isinstance(custom.AP.N, pikepdf.Stream) and custom.AP.N.Subtype == Name("/Form")
        assert "/AP" not in bare


def test_popup_note_keeps_both_objects_and_their_properties(tmp_path):
    src = tmp_path / "source.pdf"
    make_text_pdf(src)
    add_notes(src, [
        dict(page=0, nx=0.4, ny=0.4, contents="Popup bearing note.", author=UNICODE_AUTHOR, popup=True,
             nm="popup-note"),
    ])

    def facts(path):
        with pikepdf.open(path) as pdf:
            note = notes_of(pdf)[0]
            popup = note.Popup
            return {
                "note_rect": [float(v) for v in note.Rect], "note_flags": int(note.F), "author": str(note.T),
                "contents": str(note.Contents), "appearance": bytes(note.AP.N.read_bytes()),
                "popup_rect": [float(v) for v in popup.Rect], "popup_open": bool(popup.Open),
                "popup_flags": int(popup.get("/F", 0)), "annots": len(pdf.pages[0].obj.Annots),
            }

    before = facts(src)
    out = tmp_path / "accessible.pdf"
    export_binder(binder_spec(src, out))
    assert facts(out) == before
    check_associations(out, 1)
    with pikepdf.open(out) as pdf:
        note = notes_of(pdf)[0]
        elem = elem_of(pdf, note)
        # Exactly one /Annot element for the pair; the popup is never a separate element.
        assert sum(1 for o in pdf.objects if isinstance(o, Dictionary) and o.get("/S") == Name("/Annot")) == 1
        assert [k.Obj.objgen for k in kids_of(elem)] == [note.objgen, note.Popup.objgen]
        assert str(elem.Alt) == "Popup bearing note."
    assert validate_pdfua_structural(out.read_bytes())["passed"] is True


def test_popup_objr_without_accessible_text_is_rejected_on_reopen(tmp_path):
    """An extra popup OBJR alone is not enough: the shared element must carry the note's /Alt."""
    _, out, _ = accessible_fixture(tmp_path)
    broken = tmp_path / "broken.pdf"
    with pikepdf.open(out) as pdf:
        del elem_of(pdf, notes_of(pdf)[0])[Name("/Alt")]
        pdf.save(broken)
    report = validate_pdfua_structural(broken.read_bytes())
    assert report["passed"] is False
    assert "popup has no accessible text" in failing(report)["annotations_tagged"]


def test_standalone_note_independent_alt_is_preserved_verbatim_and_reopens(tmp_path):
    """A standalone note's own distinct, meaningful /Alt survives preservation unchanged."""
    _, out, _ = accessible_fixture(tmp_path)
    tagged = tmp_path / "tagged.pdf"
    custom_alt = "Callout flagging the lead sheet tie-out for reviewer follow-up."
    with pikepdf.open(out) as pdf:
        _, b, _ = notes_of(pdf)
        assert "/Popup" not in b
        contents = str(b.Contents)
        assert custom_alt != contents
        elem_of(pdf, b)[Name("/Alt")] = String(custom_alt)
        pdf.save(tagged)
    assert validate_pdfua_structural(tagged.read_bytes())["passed"] is True

    # Existing-tag preservation path (not export_binder, whose structure copier rejects OBJR sources).
    preserved = tmp_path / "preserved.pdf"
    with pikepdf.open(tagged) as pdf:
        result = apply_accessible_tagging(pdf, title="Preserved Notes", lang="en-US")
        assert result["preservedExistingTree"] is True
        pdf.save(preserved)
    assert validate_pdfua_structural(preserved.read_bytes())["passed"] is True
    with pikepdf.open(preserved) as pdf:
        notes = notes_of(pdf)
        match = [n for n in notes if str(n.Contents) == contents]
        assert len(match) == 1
        note = match[0]
        elem = elem_of(pdf, note)
        assert str(elem.Alt) == custom_alt
        assert str(note.Contents) == contents
        assert elem.S == Name("/Annot")
        kids = kids_of(elem)
        assert len(kids) == 1 and kids[0].Type == Name("/OBJR")
        assert kids[0].Obj.objgen == note.objgen
        assert elem.Pg.objgen == next(
            p.obj.objgen for p in pdf.pages if note.objgen in [a.objgen for a in p.obj.Annots]
        )

    # Negative: an emptied independent /Alt is still rejected after the preservation path.
    broken = tmp_path / "broken.pdf"
    with pikepdf.open(preserved) as pdf:
        match = [n for n in notes_of(pdf) if str(n.Contents) == contents]
        elem_of(pdf, match[0])[Name("/Alt")] = String("")
        pdf.save(broken)
    report = validate_pdfua_structural(broken.read_bytes())
    assert report["passed"] is False
    assert "annotations_tagged" in failing(report)


def test_popup_note_alt_must_still_equal_contents_even_if_meaningful(tmp_path):
    _, out, _ = accessible_fixture(tmp_path)
    broken = tmp_path / "broken.pdf"
    with pikepdf.open(out) as pdf:
        elem_of(pdf, notes_of(pdf)[0])[Name("/Alt")] = String("A different but meaningful description.")
        pdf.save(broken)
    report = validate_pdfua_structural(broken.read_bytes())
    assert report["passed"] is False
    assert "/Alt is stale" in failing(report)["annotations_tagged"]


def test_existing_vector_font_and_content_protections_still_apply_with_notes(tmp_path):
    name = _font()

    vector = tmp_path / "vector.pdf"
    pen = canvas.Canvas(str(vector), pagesize=letter, initialFontName=name, initialFontSize=11)
    pen.drawString(72, 740, "Chart heading")
    pen.setFillColorRGB(0.2, 0.4, 0.7)
    pen.rect(72, 620, 120, 60, fill=1, stroke=0)
    pen.save()
    add_notes(vector, [dict(page=0, nx=0.5, ny=0.5, contents="Note beside a chart.")])

    plain = tmp_path / "helvetica.pdf"
    pen = canvas.Canvas(str(plain), pagesize=letter)
    pen.drawString(72, 740, "Standard fourteen font")
    pen.save()
    add_notes(plain, [dict(page=0, nx=0.5, ny=0.5, contents="Note on an unembedded font page.")])

    for source, code in ((vector, "PDFUA_UNSUPPORTED_CONTENT"), (plain, "PDFUA_UNEMBEDDED_FONT")):
        before = source.read_bytes()
        output = tmp_path / f"{source.stem}-out.pdf"
        with pytest.raises(AccessibleExportRefusal, match=code):
            export_binder(binder_spec(source, output, pages=[0]))
        assert not output.exists() and source.read_bytes() == before
