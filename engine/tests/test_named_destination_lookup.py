"""Named destination lookup matches raw PDF string bytes, not decoded text."""

from __future__ import annotations

import pikepdf
from pikepdf import Array, Dictionary, Name, String

from workpaper_engine.outline_dest import lookup_named, resolve_destination

# Two distinct raw strings that decode to the same text: plain ASCII, and the
# same text as UTF-16BE with a byte order mark.
RAW_PLAIN = b"AB"
RAW_UTF16 = b"\xfe\xff\x00A\x00B"


def _pdf(pages=4):
    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(612, 792))
    return pdf, [page.obj for page in pdf.pages]


def _tree(pdf, pairs):
    names = Array()
    for raw, dest in pairs:
        names.append(String(raw))
        names.append(dest)
    pdf.Root.Names = pdf.make_indirect(Dictionary(Dests=Dictionary(Names=names)))


def _dest(page):
    return Array([page, Name("/Fit")])


def _page_of(pdf, found, pages):
    assert found is not None
    return [p.objgen for p in pages].index(found[0].objgen)


def test_decoded_equal_keys_resolve_by_raw_bytes():
    pdf, p = _pdf()
    _tree(pdf, [(RAW_PLAIN, _dest(p[1])), (RAW_UTF16, _dest(p[2]))])
    assert str(String(RAW_PLAIN)) == str(String(RAW_UTF16))
    assert _page_of(pdf, lookup_named(pdf, String(RAW_PLAIN)), p) == 1
    assert _page_of(pdf, lookup_named(pdf, String(RAW_UTF16)), p) == 2


def test_exact_duplicate_raw_keys_are_refused():
    pdf, p = _pdf()
    _tree(pdf, [(RAW_PLAIN, _dest(p[1])), (RAW_PLAIN, _dest(p[2]))])
    assert lookup_named(pdf, String(RAW_PLAIN)) is None
    assert resolve_destination(pdf, String(RAW_PLAIN), {}).problem == "unresolved"


def test_duplicates_across_kids_are_refused():
    pdf, p = _pdf()
    left = Dictionary(Names=Array([String(RAW_PLAIN), _dest(p[1])]))
    right = Dictionary(Names=Array([String(RAW_PLAIN), _dest(p[2])]))
    pdf.Root.Names = pdf.make_indirect(Dictionary(Dests=Dictionary(Kids=Array([left, right]))))
    assert lookup_named(pdf, String(RAW_PLAIN)) is None


def test_single_tree_entry_in_kids_resolves():
    pdf, p = _pdf()
    leaf = Dictionary(Names=Array([String(b"only"), Dictionary(D=_dest(p[3]))]))
    pdf.Root.Names = pdf.make_indirect(Dictionary(Dests=Dictionary(Kids=Array([leaf]))))
    assert _page_of(pdf, lookup_named(pdf, String(b"only")), p) == 3


def test_legacy_uses_actual_name_and_ignores_name_tree():
    pdf, p = _pdf()
    pdf.Root.Dests = pdf.make_indirect(Dictionary({"/legacy": _dest(p[1])}))
    _tree(pdf, [(b"legacy", _dest(p[2]))])
    assert _page_of(pdf, lookup_named(pdf, Name("/legacy")), p) == 1


def test_name_is_not_guessed_from_name_tree():
    pdf, p = _pdf()
    _tree(pdf, [(b"tree", _dest(p[2]))])
    assert lookup_named(pdf, Name("/tree")) is None


def test_string_is_not_guessed_from_legacy_dictionary():
    pdf, p = _pdf()
    pdf.Root.Dests = pdf.make_indirect(Dictionary({"/legacy": _dest(p[1])}))
    assert lookup_named(pdf, String(b"legacy")) is None


def test_missing_key_is_unresolved():
    pdf, p = _pdf()
    _tree(pdf, [(RAW_PLAIN, _dest(p[1]))])
    assert lookup_named(pdf, String(b"nope")) is None


def test_unsupported_destination_value_still_warns():
    pdf, p = _pdf()
    _tree(pdf, [(b"bad", Dictionary(S=Name("/URI")))])
    assert resolve_destination(pdf, String(b"bad"), {}).problem == "unresolved"


def test_exceeding_depth_limit_returns_none():
    pdf, p = _pdf()
    key = b"dup"
    # Build a chain of Kids deeper than _NAME_TREE_DEPTH (32).
    leaf = Dictionary(Names=Array([String(key), _dest(p[0])]))
    node = leaf
    for _ in range(33):
        node = Dictionary(Kids=Array([node]))
    shallow = Dictionary(Names=Array([String(key), _dest(p[1])]))
    root_dests = Dictionary(Kids=Array([shallow, node]))
    pdf.Root.Names = pdf.make_indirect(Dictionary(Dests=root_dests))
    assert lookup_named(pdf, String(key)) is None
