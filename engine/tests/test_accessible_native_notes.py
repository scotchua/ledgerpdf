"""Ordinary native sticky notes (/Text) in accessible binder export (UA-MIXED-NOTE-01).

Every fixture is a real text-only PDF with an embedded accessible font (repo-owned
LiberationSans) and standard /Text comments built by the engine's own native-note
appearance code. Positive tests go through the real `export_binder` API and the existing
structural validator on the reopened bytes; negative tests assert refusal before output and
that neither the source nor a prior destination changes.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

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


def check_associations(path: Path, total_notes: int) -> None:
    """Every note: one OBJR, one unique StructParent, a dictionary ParentTree entry, page-consistent."""
    with pikepdf.open(path) as pdf:
        tree = pdf.Root.StructTreeRoot
        mapping = key_map(pdf)
        nums = list(tree.ParentTree.Nums)
        assert len(nums) == 2 * len(mapping)
        assert [int(nums[i]) for i in range(0, len(nums), 2)] == sorted(mapping)
        page_keys = [int(page.obj.StructParents) for page in pdf.pages]
        assert page_keys == list(range(len(pdf.pages)))
        assert all(isinstance(mapping[key], Array) for key in page_keys)
        assert int(tree.ParentTreeNextKey) == len(pdf.pages) + total_notes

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
                objr = elem.K
                assert objr.Type == Name("/OBJR")
                assert objr.Obj.objgen == note.objgen
                assert objr.Pg.objgen == page.obj.objgen
                assert elem.P.S == Name("/Sect") and elem.P.Pg.objgen == page.obj.objgen
                assert sect_children[elem.objgen] == 1
                assert "/ActualText" not in elem and "/Alt" not in elem
        assert len(used) == total_notes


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

        # The standard popup is retained once, still reciprocal, and is not tagged or duplicated.
        first = notes[0]
        popups = [a for page in pdf.pages for a in page.obj.get("/Annots", [])
                  if a.get("/Subtype") == Name("/Popup")]
        assert len(popups) == 1
        assert first.Popup.objgen == popups[0].objgen and popups[0].Parent.objgen == first.objgen
        assert "/StructParent" not in popups[0]
        assert len(pdf.pages[0].obj.Annots) == 3 and len(pdf.pages[1].obj.Annots) == 1
        objr_targets = {elem_of(pdf, n).K.Obj.objgen for n in notes}
        assert popups[0].objgen not in objr_targets
        # Never invented alternate text anywhere in the structure tree.
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and obj.get("/Type") == Name("/StructElem"):
                assert "/Alt" not in obj and "/ActualText" not in obj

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


REOPEN_CASES = [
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
    assert phrase in problems[rule], problems[rule]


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


def _shared_between_pages(pdf):
    note = attach_note(pdf, 0, 0.5, 0.5, "Shared body.")
    pdf.pages[1].obj.Annots = pdf.make_indirect(Array([note]))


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
    pytest.param(_shared_between_pages, f"{UNSUPPORTED}.*shared or listed more than once", True,
                 id="shared-between-pages"),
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
