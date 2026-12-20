"""A source page used more than once keeps independent notes in the binder.

Every test saves with ``export_binder``, reopens the file with pikepdf and
checks actual object numbers, never an in-memory view. Source page order is
2,1,2 unless stated: the first and last physical pages are the same source page.
"""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, Stream, String

from workpaper_engine import binder

SAME = "Same body"
TYPED = "Typed after export"
NULL = (0, 0)

# Source layout. Page index 0 ("A") and 1 ("B"); index 2 has no annotations.
#   A: [a1, a1 popup, a1 reply, ax (reply to B's first note)]
#   B: [b1, b1 popup, b2 (reply to b1), b3 (reply to b2), bx (reply to a1)]
# b1, b2 and b3 have byte-identical bodies; only object identity and /IRT differ.
A_PAGE, B_PAGE, PLAIN_PAGE = 0, 1, 2
B_FIRST, B_POPUP, B_REPLY, B_REPLY_2, B_CROSS = range(5)
A_FIRST, A_POPUP, A_REPLY, A_CROSS = range(4)


@pytest.fixture(params=[False, True], ids=["editable", "flat"])
def flatten(request) -> bool:
    return request.param


# ------------------------------------------------------------------ sources


def _appearance(pdf, color: str) -> Stream:
    stream = Stream(pdf, f"{color} rg 0 0 20 20 re f".encode("ascii"))
    stream[Name("/Type")] = Name.XObject
    stream[Name("/Subtype")] = Name("/Form")
    stream[Name("/BBox")] = Array([0, 0, 20, 20])
    return stream


def _note(pdf, page, contents: str, rect: list, *, nm: str | None = None,
          author: str = "Reviewer", color: str = "1 1 0"):
    note = Dictionary(Type=Name.Annot, Subtype=Name("/Text"), Rect=Array(rect),
                      Contents=String(contents), T=String(author), F=4,
                      C=Array([1, 1, 0]), M=String("D:20260102030405Z"), P=page.obj)
    note[Name("/Name")] = Name("/Comment")
    note[Name("/AP")] = Dictionary(N=_appearance(pdf, color))
    if nm is not None:
        note[Name("/NM")] = String(nm)
    return pdf.make_indirect(note)


def _popup(pdf, page, note, rect: list):
    popup = pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name("/Popup"), Rect=Array(rect),
        Parent=note, Open=False, P=page.obj))
    note[Name("/Popup")] = popup
    return popup


def _reply(pdf, page, parent, contents: str, rect: list, *, nm: str | None = None,
           author: str = "Reviewer"):
    reply = _note(pdf, page, contents, rect, nm=nm, author=author)
    reply[Name("/IRT")] = parent
    reply[Name("/RT")] = Name("/R")
    return reply


def _set_annots(pdf, page, items: list, *, indirect: bool) -> None:
    array = Array(items)
    page.obj[Name.Annots] = pdf.make_indirect(array) if indirect else array


def _make_source(path: Path, *, indirect_array: bool = True,
                 unlisted_popup: bool = False) -> None:
    with pikepdf.new() as pdf:
        a = pdf.add_blank_page(page_size=(612, 792))
        b = pdf.add_blank_page(page_size=(612, 792))
        pdf.add_blank_page(page_size=(612, 792))

        a1 = _note(pdf, a, "Alpha", [50, 700, 70, 720], nm="a1", author="Ann")
        a1_popup = _popup(pdf, a, a1, [300, 600, 500, 720])
        a1_reply = _reply(pdf, a, a1, "Alpha reply", [50, 660, 70, 680], nm="a1-reply",
                          author="Bo")

        rect = [50, 500, 70, 520]
        b1 = _note(pdf, b, SAME, rect, author="Same author")
        b1_popup = _popup(pdf, b, b1, [300, 400, 500, 520])
        b2 = _reply(pdf, b, b1, SAME, rect, author="Same author")
        b3 = _reply(pdf, b, b2, SAME, rect, author="Same author")
        bx = _reply(pdf, b, a1, "Cross to A", [50, 460, 70, 480], nm="bx", author="Cy")
        ax = _reply(pdf, a, b1, "Cross to B", [50, 620, 70, 640], nm="ax", author="Di")

        _set_annots(pdf, a, [a1, a1_popup, a1_reply, ax], indirect=indirect_array)
        listed = [b1, b2, b3, bx] if unlisted_popup else [b1, b1_popup, b2, b3, bx]
        _set_annots(pdf, b, listed, indirect=indirect_array)
        pdf.save(path)


def _make_simple_source(path: Path, label: str) -> None:
    """One page: a note with a popup and a reply, same shape in every file."""
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        note = _note(pdf, page, f"From {label}", [50, 700, 70, 720], author=label)
        popup = _popup(pdf, page, note, [300, 600, 500, 720])
        reply = _reply(pdf, page, note, f"Reply from {label}", [50, 660, 70, 680],
                       author=label)
        _set_annots(pdf, page, [note, popup, reply], indirect=True)
        pdf.save(path)


def _make_link_source(path: Path) -> None:
    with pikepdf.new() as pdf:
        target = pdf.add_blank_page(page_size=(612, 792))
        page = pdf.add_blank_page(page_size=(612, 792))
        uri = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([72, 400, 200, 420]),
            Border=Array([0, 0, 0]), P=page.obj,
            A=Dictionary(S=Name("/URI"), URI=String("https://example.invalid/review"))))
        local = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([72, 300, 200, 320]),
            Border=Array([0, 0, 0]), P=page.obj, Dest=Array([target.obj, Name.Fit])))
        note = _note(pdf, page, "Beside the links", [50, 700, 70, 720])
        popup = _popup(pdf, page, note, [300, 600, 500, 720])
        _set_annots(pdf, page, [uri, local, note, popup], indirect=True)
        pdf.save(path)


def _make_form_source(path: Path) -> None:
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        field = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Widget, FT=Name("/Tx"), T=String("client_name"),
            V=String("Client Value"), Rect=Array([72, 600, 300, 620]), F=4, P=page.obj,
            DA=String("/Helv 10 Tf 0 g")))
        note = _note(pdf, page, "Beside the field", [50, 700, 70, 720])
        popup = _popup(pdf, page, note, [300, 640, 500, 720])
        _set_annots(pdf, page, [field, note, popup], indirect=True)
        pdf.Root[Name("/AcroForm")] = Dictionary(
            Fields=Array([field]), DA=String("/Helv 10 Tf 0 g"),
            DR=Dictionary(Font=Dictionary(Helv=Dictionary(
                Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))))
        pdf.save(path)


#   Mixed source: a form page and a plain page.
#   Form page: [widget, note, note popup, reply to note, reply to reply]
#   Plain page: [note, popup, reply to the form page's note]
F_WIDGET, F_NOTE, F_POPUP, F_REPLY, F_REPLY_2 = range(5)
P_NOTE, P_POPUP, P_CROSS = range(3)
FORM_PAGE, PLAIN_MIXED_PAGE = 0, 1


def _text(label: str, base: str) -> str:
    return f"{base} {label}".strip()


def _make_mixed_source(path: Path, *, label: str = "", unlisted_popup: bool = False) -> None:
    """A form field, a note with popup and a reply chain on one page, and a
    reply on the next page that answers the first page's note."""
    with pikepdf.new() as pdf:
        form = pdf.add_blank_page(page_size=(612, 792))
        plain = pdf.add_blank_page(page_size=(612, 792))
        field = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Widget, FT=Name("/Tx"), T=String("client_name"),
            V=String(_text(label, "Client Value")), Rect=Array([72, 600, 300, 620]), F=4,
            P=form.obj, DA=String("/Helv 10 Tf 0 g")))
        note = _note(pdf, form, _text(label, "Beside the field"), [50, 700, 70, 720],
                     author=label or "Reviewer")
        popup = _popup(pdf, form, note, [300, 640, 500, 720])
        reply = _reply(pdf, form, note, _text(label, "Field reply"), [50, 660, 70, 680])
        reply_2 = _reply(pdf, form, reply, _text(label, "Field reply two"), [50, 620, 70, 640])
        plain_note = _note(pdf, plain, _text(label, "Plain note"), [50, 700, 70, 720])
        plain_popup = _popup(pdf, plain, plain_note, [300, 640, 500, 720])
        cross = _reply(pdf, plain, note, _text(label, "Cross to form"), [50, 660, 70, 680])
        listed = [field, note, reply, reply_2] if unlisted_popup else [
            field, note, popup, reply, reply_2]
        _set_annots(pdf, form, listed, indirect=True)
        _set_annots(pdf, plain, [plain_note, plain_popup, cross], indirect=True)
        pdf.Root[Name("/AcroForm")] = Dictionary(
            Fields=Array([field]), DA=String("/Helv 10 Tf 0 g"),
            DR=Dictionary(Font=Dictionary(Helv=Dictionary(
                Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))))
        pdf.save(path)


# ------------------------------------------------------------------ helpers


def _export(tmp_path: Path, sources: dict, order: list, *, flatten: bool,
            rotate: dict | None = None, marks: list | None = None,
            name: str = "out.pdf") -> Path:
    pages = []
    for number, (key, index) in enumerate(order):
        entry = {"id": f"p{number}", "source": key, "index": index}
        if rotate and number in rotate:
            entry["rotate"] = rotate[number]
        pages.append(entry)
    spec = {"sources": {key: str(path) for key, path in sources.items()},
            "pages": pages, "flatten": flatten, "output": str(tmp_path / name)}
    if marks:
        spec["annotations"] = marks
    if not flatten:
        spec["session"] = {"formatVersion": 7, "pages": []}
    binder.export_binder(spec)
    return tmp_path / name


def _annots(pdf, number: int) -> list:
    page_obj = pdf.pages[number].obj
    return list(page_obj.Annots) if Name.Annots in page_obj else []


def _ids(pdf, number: int) -> list:
    return [annot.objgen for annot in _annots(pdf, number)]


def _describe(annot) -> tuple:
    appearance = annot.get("/AP")
    return (str(annot.Subtype), str(annot.get("/Contents", "")), str(annot.get("/T", "")),
            str(annot.get("/NM", "")), tuple(float(v) for v in annot.Rect),
            bytes(appearance.N.read_bytes()) if appearance is not None else None)


def _source_description(path: Path, index: int) -> list:
    with pikepdf.open(path) as pdf:
        return [_describe(annot) for annot in _annots(pdf, index)]


def _page_id(pdf, number: int) -> tuple:
    return pdf.pages[number].obj.objgen


def _assert_own_page(pdf, number: int) -> None:
    for annot in _annots(pdf, number):
        assert annot["/P"].objgen == _page_id(pdf, number), (number, annot.objgen)


def _assert_b_page(pdf, number: int) -> list:
    """A page-B occurrence: popup, equal-body reply chain and /P all local."""
    annots = _annots(pdf, number)
    note, popup = annots[B_FIRST], annots[B_POPUP]
    reply, reply_2 = annots[B_REPLY], annots[B_REPLY_2]
    assert note["/Popup"].objgen == popup.objgen
    assert popup["/Parent"].objgen == note.objgen
    assert reply["/IRT"].objgen == note.objgen
    assert reply_2["/IRT"].objgen == reply.objgen
    assert str(reply["/RT"]) == "/R" and str(reply_2["/RT"]) == "/R"
    _assert_own_page(pdf, number)
    return annots


def _assert_a_page(pdf, number: int) -> list:
    annots = _annots(pdf, number)
    note, popup, reply = annots[A_FIRST], annots[A_POPUP], annots[A_REPLY]
    assert note["/Popup"].objgen == popup.objgen
    assert popup["/Parent"].objgen == note.objgen
    assert reply["/IRT"].objgen == note.objgen
    _assert_own_page(pdf, number)
    return annots


def _assert_form_page(pdf, number: int, label: str = "", *, popup_listed: bool = True) -> tuple:
    """A mixed-source form page: every relation names an object this page lists
    (or, for an unlisted popup, one that belongs to this note alone)."""
    annots = _annots(pdf, number)
    assert annots[F_WIDGET]["/Subtype"] == Name.Widget
    note = annots[F_NOTE]
    assert str(note.Contents) == _text(label, "Beside the field")
    if popup_listed:
        popup, reply, reply_2 = annots[F_POPUP], annots[F_REPLY], annots[F_REPLY_2]
        assert popup.objgen in _ids(pdf, number)
    else:
        reply, reply_2 = annots[F_POPUP], annots[F_REPLY]
        popup = note["/Popup"]
        assert popup.objgen not in _ids(pdf, number)
    assert str(reply.Contents) == _text(label, "Field reply")
    assert str(reply_2.Contents) == _text(label, "Field reply two")
    assert note["/Popup"].objgen == popup.objgen
    assert popup["/Parent"].objgen == note.objgen
    assert popup["/P"].objgen == _page_id(pdf, number)
    assert reply["/IRT"].objgen == note.objgen
    assert reply_2["/IRT"].objgen == reply.objgen
    _assert_own_page(pdf, number)
    return annots, popup


def _top_field(widget):
    node = widget
    for _ in range(16):
        parent = node.get("/Parent")
        if not isinstance(parent, Dictionary):
            return node
        node = parent
    raise AssertionError("field tree is too deep")


def _assert_references_are_listed(pdf) -> None:
    """No note, popup or reply anywhere names an object no page lists."""
    listed = {oid for number in range(len(pdf.pages)) for oid in _ids(pdf, number)}
    for number in range(len(pdf.pages)):
        for annot in _annots(pdf, number):
            if annot.get("/Subtype") == Name.Widget:
                continue
            for key in ("/Popup", "/IRT", "/Parent"):
                ref = annot.get(key)
                if isinstance(ref, Dictionary):
                    assert ref.objgen in listed, (number, key, annot.objgen)


# ------------------------------------------------------------------ positive


@pytest.mark.parametrize("indirect_array", [True, False], ids=["indirect-array", "direct-array"])
def test_every_occurrence_owns_its_annotations(tmp_path, flatten, indirect_array):
    source = tmp_path / "in.pdf"
    _make_source(source, indirect_array=indirect_array)
    before = source.read_bytes()
    expected_a = _source_description(source, A_PAGE)
    expected_b = _source_description(source, B_PAGE)

    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
                  flatten=flatten)

    with pikepdf.open(out) as pdf:
        assert len(pdf.pages) == 3
        first, middle, last = (_ids(pdf, n) for n in range(3))
        assert len(first) == len(last) == 5 and len(middle) == 4
        for ids in (first, middle, last):
            assert len(set(ids)) == len(ids)
        assert set(first).isdisjoint(last)
        assert set(first).isdisjoint(middle)
        assert set(middle).isdisjoint(last)
        arrays = [pdf.pages[n].obj.Annots.objgen for n in (0, 2)]
        assert arrays[0] != arrays[1] or arrays[0] == NULL

        # Content, author, rectangle, appearance and order survive per page.
        assert [_describe(a) for a in _annots(pdf, 0)] == expected_b
        assert [_describe(a) for a in _annots(pdf, 2)] == expected_b
        assert [_describe(a) for a in _annots(pdf, 1)] == expected_a

        _assert_b_page(pdf, 0)
        _assert_b_page(pdf, 2)
        _assert_a_page(pdf, 1)
        assert pdf.check_pdf_syntax() == []
    assert source.read_bytes() == before


@pytest.mark.parametrize("edit_position", [0, 2])
def test_typing_in_one_repeated_note_leaves_the_other_unchanged(tmp_path, flatten, edit_position):
    source = tmp_path / "in.pdf"
    _make_source(source)
    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
                  flatten=flatten)
    other = 2 if edit_position == 0 else 0

    edited = tmp_path / "edited.pdf"
    with pikepdf.open(out) as pdf:
        note = _annots(pdf, edit_position)[B_FIRST]
        note[Name("/Contents")] = String(TYPED)
        note["/Popup"][Name("/Open")] = True
        pdf.save(edited)

    with pikepdf.open(edited) as pdf:
        changed, untouched = _annots(pdf, edit_position), _annots(pdf, other)
        assert str(changed[B_FIRST].Contents) == TYPED
        assert str(untouched[B_FIRST].Contents) == SAME
        assert bool(changed[B_POPUP]["/Open"]) is True
        assert bool(untouched[B_POPUP]["/Open"]) is False
        # Replies still belong to the note on their own page.
        _assert_b_page(pdf, edit_position)
        _assert_b_page(pdf, other)
        assert str(_annots(pdf, 1)[A_FIRST].Contents) == "Alpha"


def test_cross_page_replies_follow_the_matching_occurrence(tmp_path, flatten):
    """A is used twice and B twice, interleaved. The n-th copy of a page links to
    the n-th copy of its target page, and no cross-page reply is dropped."""
    source = tmp_path / "in.pdf"
    _make_source(source)
    order = [("A", A_PAGE), ("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)]
    out = _export(tmp_path, {"A": source}, order, flatten=flatten)

    with pikepdf.open(out) as pdf:
        a_pages, b_pages = (0, 2), (1, 3)
        for number in a_pages:
            _assert_a_page(pdf, number)
        for number in b_pages:
            _assert_b_page(pdf, number)
        assert len({oid for n in range(4) for oid in _ids(pdf, n)}) == 4 + 5 + 4 + 5
        for n, (a_number, b_number) in enumerate(zip(a_pages, b_pages)):
            a_cross = _annots(pdf, a_number)[A_CROSS]
            b_cross = _annots(pdf, b_number)[B_CROSS]
            assert str(a_cross.Contents) == "Cross to B"
            assert str(b_cross.Contents) == "Cross to A"
            assert a_cross["/IRT"].objgen == _annots(pdf, b_number)[B_FIRST].objgen
            assert b_cross["/IRT"].objgen == _annots(pdf, a_number)[A_FIRST].objgen


def test_cross_page_reply_to_a_page_used_once_is_kept_for_every_copy(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source)
    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
                  flatten=flatten)
    with pikepdf.open(out) as pdf:
        only_note = _annots(pdf, 1)[A_FIRST]
        for number in (0, 2):
            cross = _annots(pdf, number)[B_CROSS]
            assert str(cross.Contents) == "Cross to A"
            assert cross["/IRT"].objgen == only_note.objgen
        # The single copy of A links to the first copy of B.
        assert _annots(pdf, 1)[A_CROSS]["/IRT"].objgen == _annots(pdf, 0)[B_FIRST].objgen


def test_reply_to_a_page_outside_the_binder_is_not_discarded(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source)
    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", B_PAGE)], flatten=flatten)
    with pikepdf.open(out) as pdf:
        for number in (0, 1):
            _assert_b_page(pdf, number)
            cross = _annots(pdf, number)[B_CROSS]
            assert str(cross.Contents) == "Cross to A"
            assert isinstance(cross["/IRT"], Dictionary)
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 1))


def test_popup_missing_from_annots_is_copied_for_the_repeated_note(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source, unlisted_popup=True)
    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
                  flatten=flatten)
    with pikepdf.open(out) as pdf:
        first, last = _annots(pdf, 0), _annots(pdf, 2)
        assert len(first) == len(last) == 4
        popup_first, popup_last = first[B_FIRST]["/Popup"], last[B_FIRST]["/Popup"]
        assert popup_first.objgen != popup_last.objgen
        assert popup_first["/Parent"].objgen == first[B_FIRST].objgen
        assert popup_last["/Parent"].objgen == last[B_FIRST].objgen
        assert popup_first["/P"].objgen == _page_id(pdf, 0)
        assert popup_last["/P"].objgen == _page_id(pdf, 2)
        assert last[1]["/IRT"].objgen == last[0].objgen


def test_same_name_pdfs_stay_separate(tmp_path, flatten):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    one, two = tmp_path / "one" / "notes.pdf", tmp_path / "two" / "notes.pdf"
    _make_simple_source(one, "one")
    _make_simple_source(two, "two")
    out = _export(tmp_path, {"A": one, "B": two},
                  [("A", 0), ("B", 0), ("A", 0), ("B", 0)], flatten=flatten)
    with pikepdf.open(out) as pdf:
        every = [oid for n in range(4) for oid in _ids(pdf, n)]
        assert len(every) == len(set(every)) == 12
        for number, label in enumerate(["one", "two", "one", "two"]):
            note, popup, reply = _annots(pdf, number)
            assert str(note.Contents) == f"From {label}"
            assert str(reply.Contents) == f"Reply from {label}"
            assert note["/Popup"].objgen == popup.objgen
            assert popup["/Parent"].objgen == note.objgen
            assert reply["/IRT"].objgen == note.objgen
            _assert_own_page(pdf, number)


def test_rotated_copy_keeps_its_own_notes_and_geometry(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source)
    expected_b = _source_description(source, B_PAGE)
    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
                  flatten=flatten, rotate={2: 90})
    with pikepdf.open(out) as pdf:
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == 0
        assert int(pdf.pages[2].obj.get("/Rotate", 0)) == 90
        for number in (0, 2):
            assert [_describe(a) for a in _annots(pdf, number)] == expected_b
            _assert_b_page(pdf, number)
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 2))


def test_added_marks_land_only_on_their_own_repeated_page(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source)
    marks = [{"kind": "tick", "page": "p2", "nx": 0.5, "ny": 0.5}]
    out = _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
                  flatten=flatten, marks=marks)
    with pikepdf.open(out) as pdf:
        def ours(number):
            return [a for a in _annots(pdf, number) if "/WPT_Data" in a]
        assert ours(0) == [] and ours(1) == []
        assert len(ours(2)) == (0 if flatten else 1)
        assert len(_annots(pdf, 0)) == 5
        assert len(_annots(pdf, 2)) == 5 + (0 if flatten else 1)
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 2))


def test_links_on_a_repeated_page_are_separate_and_still_resolve(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_link_source(source)
    out = _export(tmp_path, {"A": source}, [("A", 1), ("A", 0), ("A", 1)], flatten=flatten)
    with pikepdf.open(out) as pdf:
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 2))
        for number in (0, 2):
            uri, local, note, popup = _annots(pdf, number)
            assert str(uri.A.URI) == "https://example.invalid/review"
            assert local["/Dest"][0].objgen == _page_id(pdf, 1)
            assert str(local["/Dest"][1]) == "/Fit"
            assert note["/Popup"].objgen == popup.objgen
            assert popup["/Parent"].objgen == note.objgen
            _assert_own_page(pdf, number)


def test_form_fields_and_notes_on_a_repeated_page(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_form_source(source)
    out = _export(tmp_path, {"A": source}, [("A", 0), ("A", 0)], flatten=flatten)
    with pikepdf.open(out) as pdf:
        assert pdf.check_pdf_syntax() == []
        notes = []
        for number in (0, 1):
            widgets = [a for a in _annots(pdf, number) if a.get("/Subtype") == Name.Widget]
            assert len(widgets) == 1
            field = widgets[0] if "/T" in widgets[0] else widgets[0]["/Parent"]
            assert str(field["/V"]) == "Client Value"
            text = [a for a in _annots(pdf, number) if a.get("/Subtype") == Name("/Text")]
            assert len(text) == 1 and str(text[0].Contents) == "Beside the field"
            assert text[0]["/Popup"]["/Parent"].objgen == text[0].objgen
            notes.append(text[0].objgen)
        assert notes[0] != notes[1]
        assert pdf.Root.AcroForm.Fields is not None


MIXED_ORDER = [("A", FORM_PAGE), ("A", PLAIN_MIXED_PAGE), ("A", FORM_PAGE)]


def test_reply_beside_a_field_follows_the_listed_note_on_each_copy(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source)
    before = source.read_bytes()
    out = _export(tmp_path, {"A": source}, MIXED_ORDER, flatten=flatten)
    with pikepdf.open(out) as pdf:
        assert pdf.check_pdf_syntax() == []
        first, first_popup = _assert_form_page(pdf, 0)
        last, last_popup = _assert_form_page(pdf, 2)
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 2))
        assert first_popup.objgen != last_popup.objgen
        _assert_own_page(pdf, 1)
        _assert_references_are_listed(pdf)
        # The reply on the plain page answers the first copy of the form note.
        assert str(_annots(pdf, 1)[P_CROSS].Contents) == "Cross to form"
        assert _annots(pdf, 1)[P_CROSS]["/IRT"].objgen == first[F_NOTE].objgen
        assert last[F_NOTE].objgen != first[F_NOTE].objgen
    assert source.read_bytes() == before


def test_mixed_page_used_once_keeps_its_references(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source)
    out = _export(tmp_path, {"A": source}, [("A", PLAIN_MIXED_PAGE), ("A", FORM_PAGE)],
                  flatten=flatten)
    with pikepdf.open(out) as pdf:
        _assert_form_page(pdf, 1)
        _assert_references_are_listed(pdf)
        assert (_annots(pdf, 0)[P_CROSS]["/IRT"].objgen
                == _annots(pdf, 1)[F_NOTE].objgen)


@pytest.mark.parametrize("edit_position", [0, 2])
def test_editing_one_repeated_form_page_leaves_the_other_unchanged(tmp_path, flatten,
                                                                    edit_position):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source)
    out = _export(tmp_path, {"A": source}, MIXED_ORDER, flatten=flatten)
    other = 2 if edit_position == 0 else 0

    edited = tmp_path / "edited.pdf"
    with pikepdf.open(out) as pdf:
        annots = _annots(pdf, edit_position)
        annots[F_NOTE][Name("/Contents")] = String(TYPED)
        annots[F_NOTE]["/Popup"][Name("/Open")] = True
        annots[F_REPLY][Name("/Contents")] = String(TYPED)
        pdf.save(edited)

    with pikepdf.open(edited) as pdf:
        changed, untouched = _annots(pdf, edit_position), _annots(pdf, other)
        assert str(changed[F_NOTE].Contents) == TYPED
        assert str(changed[F_REPLY].Contents) == TYPED
        assert bool(changed[F_NOTE]["/Popup"]["/Open"]) is True
        assert str(untouched[F_NOTE].Contents) == "Beside the field"
        assert str(untouched[F_REPLY].Contents) == "Field reply"
        assert bool(untouched[F_NOTE]["/Popup"]["/Open"]) is False
        _assert_form_page(pdf, other)


def test_both_widget_copies_are_registered_and_belong_to_their_own_page(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source)
    out = _export(tmp_path, {"A": source}, MIXED_ORDER, flatten=flatten)
    with pikepdf.open(out) as pdf:
        registered = [field.objgen for field in pdf.Root.AcroForm.Fields]
        assert len(registered) == len(set(registered))
        widgets, tops = [], []
        for number in (0, 2):
            found = [a for a in _annots(pdf, number) if a.get("/Subtype") == Name.Widget]
            assert len(found) == 1
            widget = found[0]
            assert widget["/P"].objgen == _page_id(pdf, number)
            top = _top_field(widget)
            assert top.objgen in registered
            assert str(top["/V"]) == "Client Value"
            widgets.append(widget.objgen)
            tops.append(top.objgen)
        assert widgets[0] != widgets[1]
        assert tops[0] != tops[1]


def test_two_sources_with_identical_names_stay_apart_on_form_pages(tmp_path, flatten):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    one, two = tmp_path / "one" / "mixed.pdf", tmp_path / "two" / "mixed.pdf"
    _make_mixed_source(one, label="one")
    _make_mixed_source(two, label="two")
    order = [("A", FORM_PAGE), ("B", FORM_PAGE), ("A", PLAIN_MIXED_PAGE),
             ("B", PLAIN_MIXED_PAGE), ("A", FORM_PAGE), ("B", FORM_PAGE)]
    out = _export(tmp_path, {"A": one, "B": two}, order, flatten=flatten)
    with pikepdf.open(out) as pdf:
        assert pdf.check_pdf_syntax() == []
        notes = {}
        for number, label in ((0, "one"), (1, "two"), (4, "one"), (5, "two")):
            annots, _ = _assert_form_page(pdf, number, label)
            notes[number] = annots[F_NOTE].objgen
        assert len(set(notes.values())) == 4
        # Each cross reply answers the first form page of its own source.
        for number, home, label in ((2, 0, "one"), (3, 1, "two")):
            cross = _annots(pdf, number)[P_CROSS]
            assert str(cross.Contents) == _text(label, "Cross to form")
            assert cross["/IRT"].objgen == notes[home]
        _assert_references_are_listed(pdf)
        registered = {field.objgen for field in pdf.Root.AcroForm.Fields}
        for number in (0, 1, 4, 5):
            widget = _annots(pdf, number)[F_WIDGET]
            assert _top_field(widget).objgen in registered
            assert widget["/P"].objgen == _page_id(pdf, number)


def test_rotated_copy_of_a_form_page_keeps_its_own_references(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source)
    out = _export(tmp_path, {"A": source}, MIXED_ORDER, flatten=flatten, rotate={2: 90})
    with pikepdf.open(out) as pdf:
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == 0
        assert int(pdf.pages[2].obj.get("/Rotate", 0)) == 90
        _assert_form_page(pdf, 0)
        _assert_form_page(pdf, 2)
        _assert_references_are_listed(pdf)
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 2))


def test_cross_page_reply_follows_the_matching_form_page_copy(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source)
    order = [("A", FORM_PAGE), ("A", PLAIN_MIXED_PAGE), ("A", FORM_PAGE), ("A", PLAIN_MIXED_PAGE)]
    out = _export(tmp_path, {"A": source}, order, flatten=flatten)
    with pikepdf.open(out) as pdf:
        _assert_form_page(pdf, 0)
        _assert_form_page(pdf, 2)
        assert _annots(pdf, 1)[P_CROSS]["/IRT"].objgen == _annots(pdf, 0)[F_NOTE].objgen
        assert _annots(pdf, 3)[P_CROSS]["/IRT"].objgen == _annots(pdf, 2)[F_NOTE].objgen
        assert set(_ids(pdf, 1)).isdisjoint(_ids(pdf, 3))
        _assert_references_are_listed(pdf)


def test_unlisted_popup_beside_a_field_is_owned_by_each_copy(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_mixed_source(source, unlisted_popup=True)
    out = _export(tmp_path, {"A": source}, MIXED_ORDER, flatten=flatten)
    with pikepdf.open(out) as pdf:
        first, first_popup = _assert_form_page(pdf, 0, popup_listed=False)
        last, last_popup = _assert_form_page(pdf, 2, popup_listed=False)
        assert first_popup.objgen != last_popup.objgen
        assert first_popup["/P"].objgen == _page_id(pdf, 0)
        assert last_popup["/P"].objgen == _page_id(pdf, 2)
        assert first_popup["/Parent"].objgen == first[F_NOTE].objgen
        assert last_popup["/Parent"].objgen == last[F_NOTE].objgen


def test_doubly_listed_annotation_is_refused_without_touching_input_or_destination(
        tmp_path, flatten):
    """One annotation listed twice in /Annots is malformed. The export must be
    refused by validation: input bytes and a pre-existing destination stay as
    they were and no staged temporary file is left behind. No retargeting is
    guessed for the repeated membership."""
    source = tmp_path / "in.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        note = _note(pdf, page, "Odd", [50, 700, 70, 720])
        popup = _popup(pdf, page, note, [300, 600, 500, 720])
        _set_annots(pdf, page, [note, popup, note], indirect=True)
        pdf.save(source)
    destination = tmp_path / "out.pdf"
    destination.write_bytes(b"previous good binder bytes")
    source_before = source.read_bytes()
    destination_before = destination.read_bytes()
    listing_before = sorted(path.name for path in tmp_path.iterdir())

    with pytest.raises(ValueError, match="export validation failed") as refused:
        _export(tmp_path, {"A": source}, [("A", 0), ("A", 0)], flatten=flatten)

    assert "duplicate entry" in str(refused.value)
    assert source.read_bytes() == source_before
    assert destination.read_bytes() == destination_before
    assert sorted(path.name for path in tmp_path.iterdir()) == listing_before


def test_unreadable_irt_string_is_left_alone_on_each_repeated_copy(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        note = _note(pdf, page, "Odd", [50, 700, 70, 720])
        note[Name("/IRT")] = String("not a reference")
        popup = _popup(pdf, page, note, [300, 600, 500, 720])
        _set_annots(pdf, page, [note, popup], indirect=True)
        pdf.save(source)
    before = source.read_bytes()
    out = _export(tmp_path, {"A": source}, [("A", 0), ("A", 0)], flatten=flatten)
    with pikepdf.open(out) as pdf:
        assert pdf.check_pdf_syntax() == []
        assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 1))
        for number in (0, 1):
            annots = _annots(pdf, number)
            assert len(annots) == 2
            assert str(annots[0]["/IRT"]) == "not a reference"
            assert annots[0]["/Popup"].objgen == annots[1].objgen
            assert annots[1]["/Parent"].objgen == annots[0].objgen
    assert source.read_bytes() == before


def _rebind_fixture(tmp_path: Path):
    """A one-page source (note, reply to it) copied into a fresh output whose
    reply /IRT is then pointed at an unlisted decoy. Returns what the helper
    needs plus the output's note, reply and decoy."""
    source = tmp_path / "rebind.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        note = _note(pdf, page, "Parent", [50, 700, 70, 720])
        reply = _reply(pdf, page, note, "Child", [50, 660, 70, 680])
        _set_annots(pdf, page, [note, reply], indirect=True)
        pdf.save(source)
    src = pikepdf.open(source)
    entries = [{"source": "A", "index": 0}]
    graph = binder._capture_annotation_graph({"A": src}, entries)
    out = pikepdf.new()
    out.add_pages_from(src)
    out_note, out_reply = _annots(out, 0)
    decoy = out.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name("/Text"), Rect=Array([1, 2, 3, 4]),
        Contents=String("Decoy")))
    out_reply[Name("/IRT")] = decoy
    return src, out, entries, graph, out_note, out_reply, decoy


def test_rebind_retargets_a_reply_when_the_slots_line_up(tmp_path):
    """Control for the cases below: with matching slots the helper does act."""
    src, out, entries, graph, out_note, out_reply, _ = _rebind_fixture(tmp_path)
    with src, out:
        binder._rebind_imported_references(out, entries, graph)
        assert out_reply["/IRT"].objgen == out_note.objgen


@pytest.mark.parametrize("mismatch", ["rect", "subtype", "slot-count"])
def test_rebind_leaves_a_detectably_mismatched_page_alone(tmp_path, mismatch):
    src, out, entries, graph, out_note, out_reply, decoy = _rebind_fixture(tmp_path)
    with src, out:
        if mismatch == "rect":
            out_note[Name("/Rect")] = Array([60, 710, 80, 730])
        elif mismatch == "subtype":
            out_note[Name.Subtype] = Name("/Square")
        else:
            _annots_array = out.pages[0].obj[Name.Annots]
            _annots_array.append(out.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name("/Text"), Rect=Array([5, 6, 7, 8]))))
        binder._rebind_imported_references(out, entries, graph)
        assert out_reply["/IRT"].objgen == decoy.objgen


# ------------------------------------------------------------------ negative


def test_pages_used_once_or_without_annotations_are_left_alone(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source)
    expected_a = _source_description(source, A_PAGE)
    expected_b = _source_description(source, B_PAGE)
    out = _export(tmp_path, {"A": source},
                  [("A", PLAIN_PAGE), ("A", A_PAGE), ("A", B_PAGE), ("A", PLAIN_PAGE)],
                  flatten=flatten)
    with pikepdf.open(out) as pdf:
        assert Name.Annots not in pdf.pages[0].obj
        assert Name.Annots not in pdf.pages[3].obj
        assert [_describe(a) for a in _annots(pdf, 1)] == expected_a
        assert [_describe(a) for a in _annots(pdf, 2)] == expected_b
        assert len(set(_ids(pdf, 1)) | set(_ids(pdf, 2))) == 9
        _assert_a_page(pdf, 1)
        _assert_b_page(pdf, 2)
        # The single copy of each page keeps its cross-page replies in place.
        assert _annots(pdf, 1)[A_CROSS]["/IRT"].objgen == _annots(pdf, 2)[B_FIRST].objgen
        assert _annots(pdf, 2)[B_CROSS]["/IRT"].objgen == _annots(pdf, 1)[A_FIRST].objgen


def test_export_never_modifies_its_inputs(tmp_path, flatten):
    source = tmp_path / "in.pdf"
    _make_source(source)
    before = source.read_bytes()
    _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
            flatten=flatten, name="first.pdf")
    assert source.read_bytes() == before
    # Re-running over the same source gives the same independent structure.
    _export(tmp_path, {"A": source}, [("A", B_PAGE), ("A", A_PAGE), ("A", B_PAGE)],
            flatten=flatten, name="second.pdf")
    assert source.read_bytes() == before
    with pikepdf.open(tmp_path / "first.pdf") as one, pikepdf.open(tmp_path / "second.pdf") as two:
        for pdf in (one, two):
            assert set(_ids(pdf, 0)).isdisjoint(_ids(pdf, 2))
        assert ([_describe(a) for a in _annots(one, 2)]
                == [_describe(a) for a in _annots(two, 2)])


def test_one_page_of_a_pair_is_not_conflated_with_the_other_source(tmp_path, flatten):
    """Two sources with the same page layout, same text and same bodies stay apart
    even when both are repeated; identity is the object, not the content."""
    one, two = tmp_path / "one.pdf", tmp_path / "two.pdf"
    _make_source(one)
    _make_source(two)
    order = [("A", B_PAGE), ("B", B_PAGE), ("A", B_PAGE), ("B", B_PAGE)]
    out = _export(tmp_path, {"A": one, "B": two}, order, flatten=flatten)
    with pikepdf.open(out) as pdf:
        every = [oid for n in range(4) for oid in _ids(pdf, n)]
        assert len(every) == len(set(every)) == 20
        for number in range(4):
            _assert_b_page(pdf, number)
