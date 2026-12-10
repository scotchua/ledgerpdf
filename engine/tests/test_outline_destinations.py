"""Native bookmark destinations survive import, page remapping, save and reopen."""

from __future__ import annotations

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from workpaper_engine.binder import export_binder
from workpaper_engine.outline_dest import checked_view
from workpaper_engine.probe import probe_pdf


def _write_outline(pdf, entries):
    items = [pdf.make_indirect(Dictionary(Title=String(title), **extra)) for title, extra in entries]
    root = pdf.make_indirect(Dictionary(Type=Name("/Outlines"), Count=len(items)))
    for i, item in enumerate(items):
        item.Parent = root
        if i:
            item.Prev = items[i - 1]
        if i + 1 < len(items):
            item.Next = items[i + 1]
    root.First = items[0]
    root.Last = items[-1]
    pdf.Root.Outlines = root


def _source(path):
    with pikepdf.new() as pdf:
        for _ in range(5):
            pdf.add_blank_page(page_size=(612, 792))
        p = [page.obj for page in pdf.pages]
        pdf.Root.Dests = pdf.make_indirect(Dictionary({
            "/legacy": Array([p[2], Name("/XYZ"), 5, 6, 2]),
        }))
        pdf.Root.Names = pdf.make_indirect(Dictionary(Dests=Dictionary(
            Names=Array([String("tree.one"), Dictionary(D=Array([p[3], Name("/FitH"), 100]))]))))
        goto = lambda *dest: Dictionary(S=Name("/GoTo"), D=Array(list(dest)))  # noqa: E731
        _write_outline(pdf, [
            ("xyz-all", {"Dest": Array([p[1], Name("/XYZ"), 72, 600, 1.25])}),
            ("xyz-y-only", {"Dest": Array([p[2], Name("/XYZ"), None, 500, None])}),
            ("xyz-nulls", {"Dest": Array([p[0], Name("/XYZ"), None, None, None])}),
            ("fit", {"Dest": Array([p[0], Name("/Fit")])}),
            ("fitb", {"Dest": Array([p[1], Name("/FitB")])}),
            ("fith", {"Dest": Array([p[2], Name("/FitH"), 300.5])}),
            ("fith-null", {"Dest": Array([p[2], Name("/FitH"), None])}),
            ("fitbh", {"Dest": Array([p[3], Name("/FitBH"), 410])}),
            ("fitv", {"Dest": Array([p[3], Name("/FitV"), 55])}),
            ("fitbv", {"Dest": Array([p[4], Name("/FitBV"), None])}),
            ("fitr", {"Dest": Array([p[4], Name("/FitR"), 10, 20, 300, 400])}),
            ("named-legacy", {"Dest": Name("/legacy")}),
            ("named-tree", {"Dest": String("tree.one")}),
            ("goto-action", {"A": goto(p[1], Name("/FitV"), 9)}),
            ("goto-chained", {"A": Dictionary(S=Name("/GoTo"), D=Array([p[0], Name("/Fit")]),
                                              Next=Dictionary(S=Name("/URI"), URI=String("https://example.invalid")))}),
            ("named-missing", {"Dest": String("nope")}),
            ("uri", {"A": Dictionary(S=Name("/URI"), URI=String("https://example.invalid"))}),
            ("script", {"A": Dictionary(S=Name("/JavaScript"), JS=String("app.alert(1)"))}),
            ("remote", {"A": Dictionary(S=Name("/GoToR"), F=String("other.pdf"),
                                        D=Array([0, Name("/Fit")]))}),
            ("no-dest", {}),
            ("bad-rect", {"Dest": Array([p[1], Name("/FitR"), 300, 20, 10, 400])}),
            ("bad-count", {"Dest": Array([p[1], Name("/XYZ"), 1, 2])}),
            ("bad-zoom", {"Dest": Array([p[1], Name("/XYZ"), 1, 2, -1])}),
            ("bad-operand", {"Dest": Array([p[1], Name("/FitH"), Name("/Top")])}),
        ])
        pdf.save(path)


EXPECTED = {
    "xyz-all": (1, "XYZ", [72, 600, 1.25]),
    "xyz-y-only": (2, "XYZ", [None, 500, None]),
    "xyz-nulls": (0, "XYZ", [None, None, None]),
    "fit": (0, "Fit", []),
    "fitb": (1, "FitB", []),
    "fith": (2, "FitH", [300.5]),
    "fith-null": (2, "FitH", [None]),
    "fitbh": (3, "FitBH", [410]),
    "fitv": (3, "FitV", [55]),
    "fitbv": (4, "FitBV", [None]),
    "fitr": (4, "FitR", [10, 20, 300, 400]),
    "named-legacy": (2, "XYZ", [5, 6, 2]),
    "named-tree": (3, "FitH", [100]),
    "goto-action": (1, "FitV", [9]),
    "goto-chained": (0, "Fit", []),
}
PAGE_ONLY = {"bad-rect": 1, "bad-count": 1, "bad-zoom": 1, "bad-operand": 1}
NOT_IMPORTED = ("named-missing", "uri", "script", "remote", "no-dest")


def _by_title(info):
    return {node["title"]: node for node in info["outline"]}


def test_probe_reads_native_views_and_named_destinations(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    nodes = _by_title(probe_pdf(str(source)))
    for title, (page, mode, args) in EXPECTED.items():
        assert nodes[title]["dest_page"] == page, title
        assert nodes[title]["dest"] == {"mode": mode, "args": args}, title


def test_probe_keeps_page_only_for_invalid_views_and_reports_it(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    info = probe_pdf(str(source))
    nodes = _by_title(info)
    for title, page in PAGE_ONLY.items():
        assert nodes[title]["dest_page"] == page and "dest" not in nodes[title], title
    warnings = " ".join(info["warnings"])
    assert "kept their page but not their exact view" in warnings


def test_probe_never_imports_unsafe_actions_and_reports_them(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    info = probe_pdf(str(source))
    nodes = _by_title(info)
    for title in NOT_IMPORTED:
        assert nodes[title]["dest_page"] is None and "dest" not in nodes[title], title
    warnings = " ".join(info["warnings"])
    assert "run an action other than going to a page" in warnings
    assert "does not resolve to a page" in warnings
    assert "have no destination" in warnings
    assert "extra actions that were not carried over" in warnings


def _bookmarks(info):
    """What the session layer hands the engine: page ids plus the native view."""
    return [{"title": node["title"], "page": f"p{node['dest_page']}", "children": [],
             **({"dest": node["dest"]} if "dest" in node else {})}
            for node in info["outline"] if node["dest_page"] is not None]


def _read_output(path):
    with pikepdf.open(path) as pdf:
        index = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
        rows = {}
        node = pdf.Root.Outlines.get("/First")
        while node is not None:
            assert node.get("/A") is None, "no action may be written"
            dest = node.Dest
            assert isinstance(dest, Array)
            rows[str(node.Title)] = (
                index[dest[0].objgen], str(dest[1])[1:],
                [None if value is None else float(value) for value in list(dest)[2:]])
            node = node.get("/Next")
        assert not pdf.check_pdf_syntax()
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and Name("/S") in obj:
                assert obj.get("/S") not in (Name("/URI"), Name("/JavaScript"), Name("/GoToR"))
        return rows


def _export(source, output, order, bookmarks, **extra):
    return export_binder({
        "sources": {"s": str(source)},
        "pages": [{"id": f"p{index}" if not dup else f"p{index}-copy", "source": "s", "index": index}
                  for index, dup in order],
        "bookmarks": bookmarks, "annotations": [], "output": str(output), **extra,
    })


def _same(actual, expected):
    assert actual[:2] == expected[:2]
    assert len(actual[2]) == len(expected[2])
    for got, want in zip(actual[2], expected[2]):
        assert (got is None and want is None) or got == pytest.approx(want)


def test_export_remaps_pages_for_reorder_duplicate_and_session_save(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    info = probe_pdf(str(source))
    # Reordered, with source page 1 repeated; the bookmark follows the original id.
    order = [(4, False), (3, False), (1, False), (1, True), (0, False), (2, False)]
    output = tmp_path / "out.pdf"
    result = _export(source, output, order, _bookmarks(info),
                     session={"formatVersion": 12, "pages": []})
    assert result["link_warnings"] == []
    position = {index: i for i, (index, dup) in enumerate(order) if not dup}
    rows = _read_output(output)
    for title, (page, mode, args) in EXPECTED.items():
        _same(rows[title], (position[page], mode, args))
    for title, page in PAGE_ONLY.items():
        _same(rows[title], (position[page], "Fit", []))


def test_reopen_and_reexport_keep_the_views(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    first = tmp_path / "first.pdf"
    _export(source, first, [(4, False), (3, False), (2, False), (1, False), (0, False)],
            _bookmarks(probe_pdf(str(source))), session={"formatVersion": 12, "pages": []})
    reopened = probe_pdf(str(first))
    nodes = _by_title(reopened)
    for title, (page, mode, args) in EXPECTED.items():
        _same((nodes[title]["dest_page"], nodes[title]["dest"]["mode"], nodes[title]["dest"]["args"]),
              (4 - page, mode, args))
    # Reopened binder becomes the only source; rearrange again and re-export.
    second = tmp_path / "second.pdf"
    export_binder({
        "sources": {"binder": str(first)},
        "pages": [{"id": f"p{i}", "source": "binder", "index": i} for i in (1, 0, 4, 3, 2)],
        "bookmarks": _bookmarks(reopened), "annotations": [], "output": str(second),
    })
    rows = _read_output(second)
    new_position = {1: 0, 0: 1, 4: 2, 3: 3, 2: 4}
    for title, (page, mode, args) in EXPECTED.items():
        _same(rows[title], (new_position[4 - page], mode, args))


def test_invalid_saved_view_falls_back_to_fit_and_is_reported(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    bad = [{"mode": "FitR", "args": [5, 5, 1, 1]}, {"mode": "XYZ", "args": [float("nan"), 1, 1]},
           {"mode": "Launch", "args": []}, {"mode": "XYZ", "args": [1, 2]}, "XYZ"]
    marks = [{"title": f"bad-{i}", "page": "p1", "children": [], "dest": dest}
             for i, dest in enumerate(bad)]
    output = tmp_path / "out.pdf"
    result = _export(source, output, [(1, False)], marks)
    assert len(result["link_warnings"]) == len(bad)
    assert all(row == (0, "Fit", []) for row in _read_output(output).values())


def test_legacy_bookmarks_without_a_view_still_export_fit(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    output = tmp_path / "out.pdf"
    _export(source, output, [(2, False), (0, False)],
            [{"title": "legacy", "page": "p0", "children": [{"title": "child", "page": "p2"}]}])
    rows = _read_output(output)
    assert rows["legacy"] == (1, "Fit", [])
    with pikepdf.open(output) as pdf:
        child = pdf.Root.Outlines.First.First
        assert child.Dest[0].objgen == pdf.pages[0].obj.objgen and child.Dest[1] == Name.Fit


def test_small_decimal_operands_survive_probe_save_reopen_and_export(tmp_path):
    source = tmp_path / "source.pdf"
    tiny_literals = [b"0.0000004", b"12.1234567", b"0.0000001"]
    long_literal = b"0.12345678901234567890"

    def literal_dest(page, *tokens):
        # Independent literal PDF array source, not the Python Decimal conversion.
        dest = pikepdf.Object.parse(b"[0 /XYZ " + b" ".join(tokens) + b"]")
        dest[0] = page
        return dest

    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        page = pdf.pages[0].obj
        _write_outline(pdf, [
            ("tiny", {"Dest": literal_dest(page, *tiny_literals)}),
            ("long", {"Dest": literal_dest(page, b"1", b"2", long_literal)}),
        ])
        pdf.save(source, object_stream_mode=pikepdf.ObjectStreamMode.disable)

    def operands(path, title):
        with pikepdf.open(path) as pdf:
            node = pdf.Root.Outlines.get("/First")
            while node is not None:
                if str(node.Title) == title:
                    # Indexing yields Decimal; the whole array keeps exact literals.
                    text = node.Dest.unparse()
                    tail = text.split(b"/XYZ", 1)[1]
                    return tail.split(b"]", 1)[0].split()
                node = node.get("/Next")
        raise AssertionError(title)

    # The on-disk source really carries the literals, before any export.
    raw = source.read_bytes()
    assert b"0.0000004 12.1234567 0.0000001" in raw
    assert long_literal in raw
    assert operands(source, "tiny") == tiny_literals
    assert operands(source, "long")[2] == long_literal
    info = probe_pdf(str(source))
    nodes = _by_title(info)
    assert nodes["tiny"]["dest"]["args"] == [4e-07, 12.1234567, 1e-07]
    # Unrepresentable operand: page kept, view reported, never rounded.
    assert "dest" not in nodes["long"] and nodes["long"]["dest_page"] == 0
    output = tmp_path / "out.pdf"
    _export(source, output, [(0, False)], _bookmarks(info))
    # Saved and reopened operands keep the tiny nonzero zoom exactly.
    assert operands(output, "tiny") == tiny_literals
    assert float(operands(output, "tiny")[2]) != 0


@pytest.mark.parametrize("mode,args,ok", [
    ("XYZ", [None, None, None], True), ("XYZ", [0, 0, 0], True), ("FitH", [None], True),
    ("FitV", [1.5], True), ("FitR", [0, 0, 1, 1], True), ("Fit", [], True),
    ("FitR", [0, 0, 0, 1], False), ("FitR", [None, 0, 1, 1], False), ("XYZ", [1, 2, -0.5], False),
    ("FitH", [float("inf")], False), ("FitB", [1], False), ("XYZ", [True, 1, 1], False),
    ("Named", [], False),
])
def test_checked_view_rules(mode, args, ok):
    assert (checked_view(mode, args) is not None) is ok


def test_bare_integer_out_of_range_is_unresolved(tmp_path):
    source = tmp_path / "source.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        _write_outline(pdf, [
            ("out-of-range", {"Dest": Array([5])}),
        ])
        pdf.save(source)
    info = probe_pdf(str(source))
    nodes = _by_title(info)
    assert nodes["out-of-range"]["dest_page"] is None
    assert "dest" not in nodes["out-of-range"]
    warnings = " ".join(info["warnings"])
    assert "does not resolve to a page" in warnings
