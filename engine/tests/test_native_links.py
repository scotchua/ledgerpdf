"""Native named and explicit link destinations across binder assembly."""

from __future__ import annotations

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String
from decimal import Decimal

from workpaper_engine import binder, native_links, session_store

NAME = "review-point"
RECT = [72, 700, 200, 720]


def _pages(pdf, count: int, prefix: str) -> None:
    for number in range(count):
        page = pdf.add_blank_page(page_size=(612, 792))
        page.obj[Name("/TestId")] = String(f"{prefix}{number}")


def _link(value, *, kind: str) -> pikepdf.Object:
    annot = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array(RECT),
                       Border=Array([0, 0, 0]))
    if kind == "dest":
        annot[Name("/Dest")] = value
    else:
        annot[Name("/A")] = Dictionary(S=Name.GoTo, D=value)
    return annot


def _add_tree(pdf, entries: list[tuple[str, object]]) -> None:
    """A two-level name tree; unrelated entries sit in a separate leaf."""
    decoy = pdf.make_indirect(Dictionary(
        Limits=Array([String("alpha"), String("alpha")]),
        Names=Array([String("alpha"), Array([pdf.pages[0].obj, Name.Fit])])))
    flat = []
    for key, value in entries:
        flat.extend([String(key), value])
    leaf = pdf.make_indirect(Dictionary(Names=Array(flat)))
    pdf.Root[Name("/Names")] = Dictionary(Dests=pdf.make_indirect(
        Dictionary(Kids=Array([decoy, leaf]))))


def _source(path, prefix: str, *, store: str, kind: str, target: int, anchor: list | bytes) -> None:
    with pikepdf.new() as pdf:
        _pages(pdf, 3, prefix)
        if isinstance(anchor, bytes):
            # Parsed whole: pikepdf zeroes tiny reals placed in a Python-built Array.
            dest = pikepdf.Object.parse(b"[0 " + anchor + b"]")
            dest[0] = pdf.pages[target].obj
        else:
            dest = Array([pdf.pages[target].obj, *anchor])
        if store in ("tree", "both"):
            _add_tree(pdf, [(NAME, dest)])
        if store in ("legacy", "both"):
            legacy = Dictionary()
            legacy[f"/{NAME}"] = dest
            pdf.Root[Name("/Dests")] = legacy
        value = Name(f"/{NAME}") if store == "legacy" else String(NAME)
        pdf.pages[0].obj[Name("/Annots")] = Array([pdf.make_indirect(_link(value, kind=kind))])
        pdf.save(path)


def _export(tmp_path, sources: dict, order: list[tuple[str, int]], *, flatten: bool,
            name: str = "out.pdf") -> dict:
    spec = {
        "sources": {key: str(path) for key, path in sources.items()},
        "pages": [{"id": f"p{n}", "source": key, "index": index}
                  for n, (key, index) in enumerate(order)],
        "flatten": flatten,
        "output": str(tmp_path / name),
    }
    if not flatten:
        spec["session"] = {"formatVersion": 7, "pages": []}
    result = binder.export_binder(spec)
    result["spec"] = spec
    return result


def _test_id(page) -> str:
    return str(page.obj.get(Name("/TestId")))


def _destinations(pdf) -> dict[str, tuple]:
    """Link-bearing page id -> (target page id, mode, numeric arguments)."""
    found = {}
    for page in pdf.pages:
        for annot in page.obj.get(Name.Annots, []):
            if annot.get(Name.Subtype) != Name.Link:
                continue
            dest = annot.get(Name("/Dest"))
            if dest is None:
                dest = annot[Name("/A")][Name("/D")]
            assert isinstance(dest, Array)
            owners = [p for p in pdf.pages if p.obj.objgen == dest[0].objgen]
            assert len(owners) == 1
            found[_test_id(page)] = (
                _test_id(owners[0]), str(dest[1]),
                [None if v is None else float(v) for v in list(dest)[2:]])
    return found


def _assert_no_destination_trees(pdf) -> None:
    """No source destination table was copied. An editable save legitimately
    carries Names/EmbeddedFiles (its session), so only /Dests is checked."""
    assert Name("/Dests") not in pdf.Root
    names = pdf.Root.get(Name("/Names"))
    assert names is None or Name("/Dests") not in names


EXPECTED = {
    "A0": ("A2", "/XYZ", [72.0, 600.0, 0.0]),
    "B0": ("B1", "/FitH", [500.0]),
}
INTERLEAVED = [("b", 2), ("a", 0), ("b", 1), ("a", 2), ("b", 0), ("a", 1)]


def _two_sources(tmp_path, *, store: str, kind: str) -> dict:
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    _source(a, "A", store=store, kind=kind, target=2, anchor=[Name.XYZ, 72, 600, 0])
    _source(b, "B", store=store, kind=kind, target=1, anchor=[Name.FitH, 500])
    return {"a": a, "b": b}


@pytest.mark.parametrize("flatten", [False, True])
@pytest.mark.parametrize("store,kind", [
    ("tree", "dest"), ("tree", "goto"), ("legacy", "dest"), ("legacy", "goto"),
    ("both", "dest"),
])
def test_same_name_in_two_sources_keeps_each_own_target(tmp_path, store, kind, flatten) -> None:
    sources = _two_sources(tmp_path, store=store, kind=kind)
    before = {key: path.read_bytes() for key, path in sources.items()}
    result = _export(tmp_path, sources, INTERLEAVED, flatten=flatten)
    assert result["link_warnings"] == []
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert [_test_id(p) for p in pdf.pages] == ["B2", "A0", "B1", "A2", "B0", "A1"]
        assert _destinations(pdf) == EXPECTED
        _assert_no_destination_trees(pdf)
    assert {key: path.read_bytes() for key, path in sources.items()} == before


@pytest.mark.parametrize("store,kind", [("tree", "dest"), ("legacy", "goto")])
def test_links_survive_editable_reopen_and_reexport(tmp_path, store, kind) -> None:
    sources = _two_sources(tmp_path, store=store, kind=kind)
    _export(tmp_path, sources, INTERLEAVED, flatten=False, name="first.pdf")
    first = tmp_path / "first.pdf"
    clean = tmp_path / "clean.pdf"
    session_store.clean_copy(str(first), str(clean))
    with pikepdf.open(clean) as pdf:
        assert _destinations(pdf) == EXPECTED
        ids = [_test_id(p) for p in pdf.pages]
    reordered = [("a", ids.index(page_id)) for page_id in
                 ["A1", "B0", "A2", "B2", "A0", "B1"]]
    for flatten in (False, True):
        _export(tmp_path, {"a": clean}, reordered, flatten=flatten, name=f"second-{flatten}.pdf")
        with pikepdf.open(tmp_path / f"second-{flatten}.pdf") as pdf:
            assert [_test_id(p) for p in pdf.pages] == ["A1", "B0", "A2", "B2", "A0", "B1"]
            assert _destinations(pdf) == EXPECTED


def test_omitted_target_removes_only_the_named_link(tmp_path) -> None:
    sources = _two_sources(tmp_path, store="tree", kind="dest")
    result = _export(tmp_path, sources, [("a", 0), ("a", 1), ("b", 0), ("b", 1)], flatten=False)
    assert any("named link" in warning for warning in result["link_warnings"])
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert _destinations(pdf) == {"B0": ("B1", "/FitH", [500.0])}
        assert Name.Annots not in pdf.pages[0].obj


@pytest.mark.parametrize("case", [
    "undefined", "duplicate", "bad_mode", "bad_arg_count", "bad_rect",
    "bad_number", "integer_page", "non_page", "dest_and_action",
])
def test_malformed_or_ambiguous_names_never_redirect(tmp_path, case) -> None:
    path = tmp_path / "bad.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 3, "A")
        page = lambda n: pdf.pages[n].obj  # noqa: E731
        entries = [(NAME, Array([page(1), Name.Fit]))]
        link = _link(String(NAME), kind="dest")
        if case == "undefined":
            entries = [("other", Array([page(1), Name.Fit]))]
        elif case == "duplicate":
            entries = [(NAME, Array([page(1), Name.Fit])), (NAME, Array([page(2), Name.Fit]))]
        elif case == "bad_mode":
            entries = [(NAME, Array([page(1), Name("/Bogus")]))]
        elif case == "bad_arg_count":
            entries = [(NAME, Array([page(1), Name.XYZ, 1]))]
        elif case == "bad_rect":
            entries = [(NAME, Array([page(1), Name.FitR, 100, 100, 50, 50]))]
        elif case == "bad_number":
            entries = [(NAME, Array([page(1), Name.XYZ, String("x"), 0, 0]))]
        elif case == "integer_page":
            entries = [(NAME, Array([1, Name.Fit]))]
        elif case == "non_page":
            entries = [(NAME, Array([pdf.make_indirect(Dictionary(Foo=1)), Name.Fit]))]
        elif case == "dest_and_action":
            link[Name("/A")] = Dictionary(S=Name.GoTo, D=Array([page(2), Name.Fit]))
        _add_tree(pdf, entries)
        note = Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=Array([10, 10, 30, 30]),
                          Contents=String("keep me"))
        page(0)[Name("/Annots")] = Array([pdf.make_indirect(link), pdf.make_indirect(note)])
        pdf.save(path)
    result = _export(tmp_path, {"a": path}, [("a", 0), ("a", 1), ("a", 2)], flatten=False)
    assert any("link was removed" in w or "named link" in w for w in result["link_warnings"])
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert _destinations(pdf) == {}
        annots = list(pdf.pages[0].obj.Annots)
        assert [str(a.Subtype) for a in annots] == ["/Text"]
        assert str(annots[0].Contents) == "keep me"


def test_nonlocal_actions_stay_untouched_and_explicit_links_follow_their_page(tmp_path) -> None:
    path = tmp_path / "mixed.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 3, "A")
        _add_tree(pdf, [(NAME, Array([pdf.pages[2].obj, Name.Fit]))])
        remote = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array(RECT),
                            A=Dictionary(S=Name("/GoToR"), F=String("other.pdf"), D=String(NAME)))
        web = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array(RECT),
                         A=Dictionary(S=Name("/URI"), URI=String("https://example.com/x")))
        explicit = _link(Array([pdf.pages[1].obj, Name.FitV, 40]), kind="dest")
        pdf.pages[0].obj[Name("/Annots")] = Array(
            [pdf.make_indirect(item) for item in (remote, web, explicit)])
        pdf.save(path)
    _export(tmp_path, {"a": path}, [("a", 2), ("a", 0), ("a", 1)], flatten=True)
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        remote, web, explicit = list(pdf.pages[1].obj.Annots)
        assert str(remote.A.S) == "/GoToR" and str(remote.A.F) == "other.pdf"
        assert isinstance(remote.A.D, String) and str(remote.A.D) == NAME
        assert str(web.A.URI) == "https://example.com/x"
        assert explicit.Dest[0].objgen == pdf.pages[2].obj.objgen
        assert str(explicit.Dest[1]) == "/FitV" and float(explicit.Dest[2]) == 40.0


def test_duplicate_source_page_and_cyclic_tree(tmp_path) -> None:
    path = tmp_path / "loop.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 3, "A")
        _add_tree(pdf, [(NAME, Array([pdf.pages[2].obj, Name.Fit]))])
        tree = pdf.Root.Names.Dests
        tree.Kids.append(tree)  # a cycle must neither hang nor hide the entry
        pdf.pages[0].obj[Name("/Annots")] = Array(
            [pdf.make_indirect(_link(String(NAME), kind="goto"))])
        pdf.save(path)
    _export(tmp_path, {"a": path}, [("a", 0), ("a", 2), ("a", 0)], flatten=False)
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        for number in (0, 2):
            annot = list(pdf.pages[number].obj.Annots)[0]
            assert annot.A.D[0].objgen == pdf.pages[1].obj.objgen


# ----------------------------------------------------------------- raw keys

ASCII_KEY = b"North"
UTF16_KEY = b"\xfe\xff" + "North".encode("utf-16-be")


def _raw_tree(pdf, pairs: list[tuple[bytes, object]], *, split: bool = False) -> None:
    """A name tree whose keys are exact byte strings, optionally one pair per leaf."""
    if split:
        leaves = [pdf.make_indirect(Dictionary(Names=Array([String(key), value])))
                  for key, value in pairs]
        tree = pdf.make_indirect(Dictionary(Kids=Array(leaves)))
    else:
        flat = []
        for key, value in pairs:
            flat.extend([String(key), value])
        tree = pdf.make_indirect(Dictionary(Names=Array(flat)))
    pdf.Root[Name("/Names")] = Dictionary(Dests=tree)


def _save_plain(pdf, path) -> None:
    pdf.save(path, object_stream_mode=pikepdf.ObjectStreamMode.disable)


@pytest.mark.parametrize("flatten", [False, True])
@pytest.mark.parametrize("kind", ["dest", "goto"])
@pytest.mark.parametrize("split", [False, True])
def test_ascii_and_utf16_keys_stay_distinct(tmp_path, kind, flatten, split) -> None:
    path = tmp_path / "keys.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 3, "A")
        _raw_tree(pdf, [
            (ASCII_KEY, Array([pdf.pages[1].obj, Name.FitH, 190])),
            (UTF16_KEY, Array([pdf.pages[2].obj, Name.FitH, 380])),
        ], split=split)
        for number, key in ((0, ASCII_KEY), (1, UTF16_KEY)):
            pdf.pages[number].obj[Name("/Annots")] = Array(
                [pdf.make_indirect(_link(String(key), kind=kind))])
        _save_plain(pdf, path)
    before = path.read_bytes()
    result = _export(tmp_path, {"a": path}, [("a", 0), ("a", 1), ("a", 2)], flatten=flatten)
    assert result["link_warnings"] == []
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert _destinations(pdf) == {"A0": ("A1", "/FitH", [190.0]),
                                      "A1": ("A2", "/FitH", [380.0])}
        _assert_no_destination_trees(pdf)
    assert path.read_bytes() == before


def test_literal_coordinate_precision_is_kept(tmp_path) -> None:
    path = tmp_path / "precision.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 2, "A")
        _raw_tree(pdf, [(ASCII_KEY, Array([pdf.pages[1].obj, Name.XYZ, 72.25, 190.125, 0]))])
        pdf.pages[0].obj[Name("/Annots")] = Array(
            [pdf.make_indirect(_link(String(ASCII_KEY), kind="dest"))])
        _save_plain(pdf, path)
    _export(tmp_path, {"a": path}, [("a", 0), ("a", 1)], flatten=True)
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert _destinations(pdf) == {"A0": ("A1", "/XYZ", [72.25, 190.125, 0.0])}


def test_name_and_string_namespaces_are_separate(tmp_path) -> None:
    path = tmp_path / "spaces.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 4, "A")
        # String "same" -> page 1 (tree only). Name /same -> page 2 (legacy only).
        _raw_tree(pdf, [(b"same", Array([pdf.pages[1].obj, Name.Fit])),
                        (b"treeonly", Array([pdf.pages[1].obj, Name.Fit]))])
        legacy = Dictionary()
        legacy["/same"] = Array([pdf.pages[2].obj, Name.Fit])
        legacy["/legacyonly"] = Array([pdf.pages[2].obj, Name.Fit])
        pdf.Root[Name("/Dests")] = legacy
        links = [String(b"same"), Name("/same"), Name("/treeonly"), String(b"legacyonly")]
        pdf.pages[0].obj[Name("/Annots")] = Array(
            [pdf.make_indirect(_link(value, kind="dest")) for value in links])
        _save_plain(pdf, path)
    result = _export(tmp_path, {"a": path}, [("a", n) for n in range(4)], flatten=True)
    assert len(result["link_warnings"]) == 2
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        targets = [list(a.Dest)[0].objgen for a in pdf.pages[0].obj.Annots]
        assert targets == [pdf.pages[1].obj.objgen, pdf.pages[2].obj.objgen]


def _duplicate_source(path, second_page: int, *, split: bool) -> None:
    with pikepdf.new() as pdf:
        _pages(pdf, 3, "A")
        _raw_tree(pdf, [(ASCII_KEY, Array([pdf.pages[1].obj, Name.FitH, 190])),
                        (ASCII_KEY, Array([pdf.pages[second_page].obj, Name.FitH, 190]))],
                  split=split)
        pdf.pages[0].obj[Name("/Annots")] = Array(
            [pdf.make_indirect(_link(String(ASCII_KEY), kind="dest"))])
        _save_plain(pdf, path)


@pytest.mark.parametrize("split", [False, True])
def test_conflicting_duplicate_byte_key_is_serialized_and_refused(tmp_path, split) -> None:
    path = tmp_path / "dup.pdf"
    _duplicate_source(path, 2, split=split)
    # The duplicate really is in the file (two key literals plus the link's),
    # and a raw walk of the reopened source finds both entries: nothing
    # recovered or merged them before lookup.
    assert path.read_bytes().count(b"(North)") == 3
    with pikepdf.open(path) as source:
        found = native_links._Source(source)
        found._load_tree()
        assert len(found._tree[ASCII_KEY]) == 2
    result = _export(tmp_path, {"a": path}, [("a", 0), ("a", 1), ("a", 2)], flatten=False)
    assert any("named link" in warning for warning in result["link_warnings"])
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert _destinations(pdf) == {}
        assert Name.Annots not in pdf.pages[0].obj


def test_identical_duplicate_byte_key_resolves(tmp_path) -> None:
    path = tmp_path / "same.pdf"
    _duplicate_source(path, 1, split=True)
    result = _export(tmp_path, {"a": path}, [("a", 0), ("a", 1)], flatten=True)
    assert result["link_warnings"] == []
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert _destinations(pdf) == {"A0": ("A1", "/FitH", [190.0])}


@pytest.mark.parametrize("depth,found", [(native_links.MAX_DEPTH - 2, True),
                                         (native_links.MAX_DEPTH + 10, False)])
def test_tree_depth_is_bounded_and_overdeep_tree_is_refused(tmp_path, depth, found) -> None:
    path = tmp_path / "deep.pdf"
    with pikepdf.new() as pdf:
        _pages(pdf, 2, "A")
        node = pdf.make_indirect(Dictionary(Names=Array(
            [String(ASCII_KEY), Array([pdf.pages[1].obj, Name.Fit])])))
        for _ in range(depth):
            node = pdf.make_indirect(Dictionary(Kids=Array([node]),
                                                Limits=Array([String("z"), String("a")])))
        pdf.Root[Name("/Names")] = Dictionary(Dests=node)
        pdf.pages[0].obj[Name("/Annots")] = Array(
            [pdf.make_indirect(_link(String(ASCII_KEY), kind="dest"))])
        _save_plain(pdf, path)
    result = _export(tmp_path, {"a": path}, [("a", 0), ("a", 1)], flatten=True)
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        if found:
            assert result["link_warnings"] == []
            assert _destinations(pdf) == {"A0": ("A1", "/Fit", [])}
        else:
            assert any("named link" in w for w in result["link_warnings"])
            assert _destinations(pdf) == {}


def test_tiny_nonzero_coordinate_is_preserved(tmp_path) -> None:
    path = tmp_path / "tiny.pdf"
    _source(path, "A", store="tree", kind="dest", target=1,
            anchor=b"/XYZ 72 600 0.0000001")
    result = _export(tmp_path, {"a": path}, [("a", 0), ("a", 1)], flatten=True)
    assert result["link_warnings"] == []
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        dests = _destinations(pdf)
        assert "A0" in dests
        _, _, args = dests["A0"]
        assert args[2] != 0.0
