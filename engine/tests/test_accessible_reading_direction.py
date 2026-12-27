"""A11Y-02: reading order on sideways and inverted pages (synthetic data only).

Untagged pages are painted bottom-up and right-to-left (reversed paint order) so that neither
stream order nor paint order can produce the expected result by accident. The printed reading
direction comes from the text's own baseline and up axes (text and graphics matrices with the
effective /Rotate and the crop origin). Every check reads the ACTUAL output: the text found in
each MCID, in MCID order, and the structure tree leaves in tree order.
"""

from __future__ import annotations

import hashlib
from itertools import product
from pathlib import Path

import pikepdf
from pikepdf import Array, Name, String
from PIL import ImageChops
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine import appearance
from workpaper_engine.accessible_export import (
    AccessibleExportRefusal,
    _decode_pdf_string,
    _extract_tounicode_map,
    _simple_encoding_table,
    apply_accessible_tagging,
    validate_pdfua_structural,
)
from workpaper_engine.binder import export_binder
from workpaper_engine.geometry import page_geom

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"
FONT = "LibSansReadingDirection"

# The readable page (as a person reads it, turned to be upright): RW x RH, ry measured downward.
RW, RH = 612, 792
INSET = 18

# (text, readable x, readable y from the top, size) in reading order.
ITEMS = [
    ("North", 72, 60, 14),
    ("Comparison", 72, 90, 11),
    ("Account", 72, 116, 11),
    ("Current", 240, 116, 11),
    ("Prior", 390, 116, 11),
    ("Opening", 72, 134, 11),
    ("+$1,250.00", 240, 134, 11),
    ("-$300.00", 390, 134, 11),
    ("Correction", 72, 152, 11),
    ("-$75.00", 240, 152, 11),
    ("+$40.00", 390, 152, 11),
]
EXPECTED_TEXTS = [item[0] for item in ITEMS]
HEADERS = ["Account", "Current", "Prior"]
ROWS = [["Opening", "+$1,250.00", "-$300.00"], ["Correction", "-$75.00", "+$40.00"]]
META = {
    "headings": [{"pageIndex": 0, "level": 1, "text": "North"}],
    "tables": [{"pageIndex": 0, "caption": "Comparison", "headers": HEADERS, "rows": ROWS}],
}
EXPECTED_LEAVES = [
    ("/H1", ["North"]),
    ("/Caption", ["Comparison"]),
    ("/TH", ["Account"]), ("/TH", ["Current"]), ("/TH", ["Prior"]),
    ("/TD", ["Opening"]), ("/TD", ["+$1,250.00"]), ("/TD", ["-$300.00"]),
    ("/TD", ["Correction"]), ("/TD", ["-$75.00"]), ("/TD", ["+$40.00"]),
]

TURNS = (0, 90, 180, 270)
ALL_CASES = list(product(TURNS, TURNS, TURNS))  # (content turn, source /Rotate, binder turn)
# Sideways, inverted and cancelling combinations used by the heavier checks.
SAMPLE_CASES = [
    (0, 0, 0), (0, 90, 0), (0, 0, 180), (0, 0, 270), (0, 90, 90), (0, 90, 180),
    (90, 0, 0), (90, 90, 270), (270, 0, 90), (180, 90, 90), (90, 0, 90), (270, 180, 90),
]


def case_id(case) -> str:
    return "c{}-s{}-b{}".format(*case)


# ------------------------------------------------------------------------------- fixtures


def _font() -> str:
    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT, str(LIBERATION_TTF)))
    return FONT


def page_size(turn: int) -> tuple[int, int]:
    return (RW, RH) if turn in (0, 180) else (RH, RW)


def content_matrix(turn: int) -> tuple[float, ...]:
    """cm that lays the readable page into user space, rotated counter-clockwise by `turn`."""
    return {
        0: (1, 0, 0, 1, 0, 0),
        90: (0, 1, -1, 0, RH, 0),
        180: (-1, 0, 0, -1, RW, RH),
        270: (0, -1, 1, 0, 0, RW),
    }[turn]


def user_point(turn: int, rx: float, ry: float) -> tuple[float, float]:
    if turn == 0:
        return (rx, RH - ry)
    if turn == 90:
        return (ry, rx)
    if turn == 180:
        return (RW - rx, ry)
    return (RH - ry, RW - rx)


def user_rect(turn: int, rx0: float, ry0: float, rx1: float, ry1: float) -> list[float]:
    (ax, ay), (bx, by) = user_point(turn, rx0, ry0), user_point(turn, rx1, ry1)
    return [min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)]


def draw_items(path: Path, turn: int, items=ITEMS, matrix=None, extra=None) -> None:
    """Paint the readable page in REVERSED order (last item first, last cell first)."""
    name = _font()
    width, height = page_size(turn)
    pen = canvas.Canvas(str(path), pagesize=(width, height), initialFontName=name,
                        initialFontSize=11, pageCompression=0)
    pen.transform(*(matrix or content_matrix(turn)))
    for text, rx, ry, size in reversed(items):
        pen.setFont(name, size)
        pen.drawString(rx, RH - ry, text)
    if extra is not None:
        extra(pen, name)
    pen.showPage()
    pen.save()


def finish_source(path: Path, turn: int, source_turn: int, mutate=None) -> None:
    width, height = page_size(turn)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        page.obj.CropBox = Array([INSET, INSET, width - INSET, height - INSET])
        if source_turn:
            page.obj.Rotate = source_turn
        if mutate is not None:
            mutate(pdf, turn)
        pdf.save(path)


def make_source(tmp_path: Path, case, mutate=None, name="src.pdf") -> Path:
    turn, source_turn, _ = case
    path = tmp_path / name
    draw_items(path, turn)
    finish_source(path, turn, source_turn, mutate)
    return path


def spec(src: Path, out: Path, binder_turn: int, meta: dict | None = None, accessible: bool = True) -> dict:
    entry = {"id": "p1", "source": "A", "index": 0}
    if binder_turn:
        entry["rotate"] = binder_turn
    result = {
        "sources": {"A": str(src)},
        "pages": [entry],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "output": str(out),
    }
    if accessible:
        result["accessible"] = True
        result["accessible_meta"] = {"title": "Synthetic North Comparison", "lang": "en-US", **(meta or {})}
    return result


# ------------------------------------------------------------------------------- readers


def painted_texts(page) -> list[tuple[int | str | None, str]]:
    """(MCID, /Artifact or None, decoded text) for every text show in paint order."""
    fonts = page.obj.Resources.Font
    cache: dict[str, tuple] = {}
    painted: list[tuple[int | str | None, str]] = []
    mark = None
    font = None
    for operands, operator in pikepdf.parse_content_stream(page):
        op = str(operator)
        if op == "BDC":
            mark = int(operands[1]["/MCID"])
        elif op == "BMC":
            mark = str(operands[0])
        elif op == "EMC":
            mark = None
        elif op == "Tf":
            font = str(operands[0])
        elif op in ("Tj", "TJ"):
            if font not in cache:
                fobj = fonts[font]
                cmap, code_len = _extract_tounicode_map(fobj)
                cache[font] = (fobj, cmap, code_len, _simple_encoding_table(fobj))
            fobj, cmap, code_len, table = cache[font]
            strings = [operands[0]] if op == "Tj" else [e for e in operands[0] if isinstance(e, pikepdf.String)]
            text = "".join(_decode_pdf_string(bytes(s), fobj, cmap, code_len, table)[0] for s in strings)
            painted.append((mark, text))
    return painted


def texts_by_mcid(page) -> dict[int, str]:
    """The text painted inside each MCID of the output page (decoded from the real fonts)."""
    found: dict[int, list[str]] = {}
    for mcid, text in painted_texts(page):
        if mcid == "/Artifact":
            continue
        assert isinstance(mcid, int), "text painted outside any marked-content sequence"
        found.setdefault(mcid, []).append(text)
    return {key: "".join(value) for key, value in found.items()}


def mcid_reading_order(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        texts = texts_by_mcid(pdf.pages[0])
    assert sorted(texts) == list(range(len(texts))), "MCIDs must be unique and contiguous"
    return [texts[key] for key in sorted(texts)]


def struct_leaves(path: Path):
    """Structure leaves in tree order: (tag, [texts]); an /Annot gives (tag, [its /Alt or ''])."""
    leaves: list[tuple[str, list[str]]] = []
    order: list[int] = []
    with pikepdf.open(path) as pdf:
        texts = texts_by_mcid(pdf.pages[0])

        def walk(elem):
            if elem.get("/S") == Name("/Annot"):
                leaves.append(("/Annot", [str(elem.get("/Alt", ""))]))
                return
            kids = elem.get("/K")
            items = list(kids) if isinstance(kids, Array) else ([kids] if kids is not None else [])
            if items and all(isinstance(k, int) for k in items):
                leaves.append((str(elem.S), [texts[int(k)] for k in items]))
                order.extend(int(k) for k in items)
                return
            for kid in items:
                if isinstance(kid, pikepdf.Dictionary):
                    walk(kid)

        walk(pdf.Root.StructTreeRoot.K[0])
    return leaves, order


def sect_kinds(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        sect = pdf.Root.StructTreeRoot.K[0].K[0]
        return [str(kid.S) for kid in sect.K]


def normalized(instructions) -> list:
    def norm(value):
        if isinstance(value, Array):
            return [norm(v) for v in value]
        if isinstance(value, String):
            return bytes(value)
        if isinstance(value, Name):
            return str(value)
        try:
            return float(value)
        except (TypeError, ValueError):
            return str(value)

    return [([norm(o) for o in operands], str(operator))
            for operands, operator in instructions if str(operator) not in ("BMC", "BDC", "EMC")]


def page_instructions(path: Path):
    with pikepdf.open(path) as pdf:
        return normalized(pikepdf.parse_content_stream(pdf.pages[0]))


def render(path: Path, scale=1):
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[0]
        try:
            return page.render(scale=scale).to_pil().convert("RGB")
        finally:
            page.close()
    finally:
        doc.close()


# ------------------------------------------------------------------------------- ordering


@pytest.mark.parametrize("case", ALL_CASES, ids=case_id)
def test_default_path_reads_in_printed_order_whatever_the_turns(tmp_path, case):
    src = make_source(tmp_path, case)
    out = tmp_path / "out.pdf"
    before = src.read_bytes()
    result = export_binder(spec(src, out, case[2]))
    assert result["accessible"]["mcidCount"] == len(ITEMS)
    assert mcid_reading_order(out) == EXPECTED_TEXTS
    leaves, order = struct_leaves(out)
    assert [text for _, texts in leaves for text in texts] == EXPECTED_TEXTS
    assert order == list(range(len(ITEMS)))
    assert src.read_bytes() == before


@pytest.mark.parametrize("case", ALL_CASES, ids=case_id)
def test_metadata_path_matches_headings_and_tables_whatever_the_turns(tmp_path, case):
    src = make_source(tmp_path, case)
    out = tmp_path / "out.pdf"
    result = export_binder(spec(src, out, case[2], META))
    assert result["accessible"]["mcidCount"] == len(ITEMS)
    leaves, order = struct_leaves(out)
    assert leaves == EXPECTED_LEAVES
    assert order == list(range(len(ITEMS)))
    assert mcid_reading_order(out) == EXPECTED_TEXTS
    assert sect_kinds(out) == ["/H1", "/Table"]
    with pikepdf.open(out) as pdf:
        table = pdf.Root.StructTreeRoot.K[0].K[0].K[1]
        assert [str(k.S) for k in table.K] == ["/Caption", "/TR", "/TR", "/TR"]
        texts = texts_by_mcid(pdf.pages[0])

        def cell_mcids(cell) -> list[int]:
            kids = cell.K
            return [int(k) for k in kids] if isinstance(kids, Array) else [int(kids)]

        header_row, first_row, second_row = table.K[1], table.K[2], table.K[3]
        # Header row: three TH cells, column scope, one MCID each, values from the spec constants.
        assert [str(c.S) for c in header_row.K] == ["/TH"] * 3
        assert all(str(c.A.Scope) == "/Column" for c in header_row.K)
        assert [cell_mcids(c) for c in header_row.K] == [[2], [3], [4]]
        assert ["".join(texts[m] for m in cell_mcids(c)) for c in header_row.K] == HEADERS
        # Both body rows: three TD cells each, in order, with the exact signed values.
        for row, mcids, expected in ((first_row, [[5], [6], [7]], ROWS[0]),
                                     (second_row, [[8], [9], [10]], ROWS[1])):
            assert [str(c.S) for c in row.K] == ["/TD"] * 3
            assert [cell_mcids(c) for c in row.K] == mcids
            assert ["".join(texts[m] for m in cell_mcids(c)) for c in row.K] == expected


@pytest.mark.parametrize("case", SAMPLE_CASES, ids=case_id)
def test_source_painting_is_unchanged_and_only_marked(tmp_path, case):
    src = make_source(tmp_path, case)
    plain, tagged = tmp_path / "plain.pdf", tmp_path / "tagged.pdf"
    export_binder(spec(src, plain, case[2], accessible=False))
    export_binder(spec(src, tagged, case[2], META))
    # Same painted operators and operands, in the same (reversed) paint order.
    assert page_instructions(tagged) == page_instructions(plain)
    # The reversed paint order is real: the source paints the last cell first, North last.
    with pikepdf.open(plain) as pdf:
        paint_order = [text for _, text in painted_texts(pdf.pages[0])]
    assert paint_order == list(reversed(EXPECTED_TEXTS))
    assert ImageChops.difference(render(plain), render(tagged)).getbbox() is None
    with pikepdf.open(tagged) as pdf, pikepdf.open(plain) as base:
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == int(base.pages[0].obj.get("/Rotate", 0))
        assert (int(pdf.pages[0].obj.get("/Rotate", 0)) % 360) == (case[1] + case[2]) % 360


def test_visually_upright_counter_rotated_content_keeps_its_order_and_metadata(tmp_path):
    # Page /Rotate 270 (source 90 + binder 180) is cancelled by content turned 270 counter-clockwise.
    case = (270, 90, 180)
    src = make_source(tmp_path, case)
    out = tmp_path / "out.pdf"
    export_binder(spec(src, out, case[2], META))
    assert struct_leaves(out)[0] == EXPECTED_LEAVES


# ------------------------------------------------------------------------------- notes


NOTE_TOP = (500, 30, 512, 42)       # above "North"
NOTE_MID = (500, 100, 512, 112)     # between "Comparison" and the header row
NOTE_BODY_TOP = "Confirm the opening balance."
NOTE_BODY_MID = "Prior column agrees to the ledger."


def add_two_notes(pdf, turn: int) -> None:
    page_obj = pdf.pages[0].obj
    page_obj.Annots = pdf.make_indirect(Array([]))
    geom = page_geom(page_obj)
    for position, (rect, body, popup) in enumerate(
        ((NOTE_TOP, NOTE_BODY_TOP, False), (NOTE_MID, NOTE_BODY_MID, True))
    ):
        note = appearance.make_native_note(
            pdf, geom, {"nx": 0.5, "ny": 0.5, "author": "Casey Reviewer", "contents": body},
            f"reading-direction-note-{position}",
        )
        note[Name("/Rect")] = Array(user_rect(turn, *rect))
        note[Name("/P")] = page_obj
        page_obj.Annots.append(note)
        if popup:
            ur = user_rect(turn, *rect)
            window = pdf.make_indirect(pikepdf.Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Popup"),
                Rect=Array([ur[2], ur[1] - 120, ur[2] + 200, ur[1]]),
                Parent=note, Open=False, P=page_obj,
            ))
            note[Name("/Popup")] = window
            page_obj.Annots.append(window)


NOTE_CASES = [(0, 90, 0), (0, 0, 180), (0, 0, 270), (0, 90, 180), (90, 0, 0), (270, 0, 90),
              (180, 90, 90), (90, 0, 90), (0, 0, 0)]


@pytest.mark.parametrize("case", NOTE_CASES, ids=case_id)
def test_native_notes_anchor_at_their_printed_position(tmp_path, case):
    src = make_source(tmp_path, case, mutate=add_two_notes)
    with pikepdf.open(src) as pdf:
        source_rects = [[float(v) for v in a.Rect] for a in pdf.pages[0].Annots]

    default_out = tmp_path / "default.pdf"
    export_binder(spec(src, default_out, case[2]))
    assert sect_kinds(default_out) == ["/Annot", "/P", "/P", "/Annot", "/P"]
    leaves, _ = struct_leaves(default_out)
    assert [tag for tag, _ in leaves] == ["/Annot", "/P", "/P", "/Annot", "/P"]
    assert [text for tag, texts in leaves if tag != "/Annot" for text in texts] == EXPECTED_TEXTS
    assert leaves[0][1] == [""]                      # no popup: no /Alt is invented
    assert leaves[3][1] == [NOTE_BODY_MID]            # popup note: /Alt is the exact body
    assert mcid_reading_order(default_out) == EXPECTED_TEXTS

    meta_out = tmp_path / "meta.pdf"
    export_binder(spec(src, meta_out, case[2], META))
    assert sect_kinds(meta_out) == ["/Annot", "/H1", "/Table", "/Annot"]
    leaves, _ = struct_leaves(meta_out)
    assert [t for t in leaves if t[0] != "/Annot"] == EXPECTED_LEAVES

    for out in (default_out, meta_out):
        with pikepdf.open(out) as pdf:
            annots = list(pdf.pages[0].Annots)
            notes = [a for a in annots if a.Subtype == Name("/Text")]
            assert len(annots) == 3 and len(notes) == 2
            assert [str(n.Contents) for n in notes] == [NOTE_BODY_TOP, NOTE_BODY_MID]
            for note, original in zip(notes, source_rects):
                assert [float(v) for v in note.Rect] == pytest.approx(original)
                assert "/StructParent" in note


# ------------------------------------------------------------------------------- refusals


MISMATCH_CASES = [(0, 90, 0), (0, 0, 180), (0, 0, 270), (90, 0, 0), (0, 90, 90), (0, 0, 0)]


def refused(tmp_path, case, meta, code):
    src = make_source(tmp_path, case)
    out = tmp_path / "out.pdf"
    before = src.read_bytes()
    listing = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(AccessibleExportRefusal, match=code):
        export_binder(spec(src, out, case[2], meta))
    assert not out.exists()
    assert src.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == listing


@pytest.mark.parametrize("case", MISMATCH_CASES, ids=case_id)
def test_heading_not_on_the_page_is_refused(tmp_path, case):
    refused(tmp_path, case, {"headings": [{"pageIndex": 0, "level": 1, "text": "South"}]},
            "PDFUA_HEADING_CONTENT_MISMATCH")


@pytest.mark.parametrize("case", MISMATCH_CASES, ids=case_id)
def test_swapped_period_columns_are_refused(tmp_path, case):
    table = {"pageIndex": 0, "headers": ["Account", "Prior", "Current"], "rows": ROWS}
    refused(tmp_path, case, {"tables": [table]}, "PDFUA_TABLE_CONTENT_MISMATCH")


@pytest.mark.parametrize("case", MISMATCH_CASES, ids=case_id)
def test_rows_given_in_the_wrong_order_are_refused(tmp_path, case):
    table = {"pageIndex": 0, "headers": HEADERS, "rows": list(reversed(ROWS))}
    refused(tmp_path, case, {"tables": [table]}, "PDFUA_TABLE_CONTENT_MISMATCH")


@pytest.mark.parametrize("case", MISMATCH_CASES, ids=case_id)
def test_altered_signed_value_is_refused(tmp_path, case):
    rows = [ROWS[0], ["Correction", "+$75.00", "+$40.00"]]
    refused(tmp_path, case, {"tables": [{"pageIndex": 0, "headers": HEADERS, "rows": rows}]},
            "PDFUA_TABLE_CONTENT_MISMATCH")


@pytest.mark.parametrize("case", MISMATCH_CASES, ids=case_id)
def test_caption_that_is_not_the_adjacent_printed_line_is_refused(tmp_path, case):
    table = {"pageIndex": 0, "caption": "North", "headers": HEADERS, "rows": ROWS}
    refused(tmp_path, case, {"tables": [table]}, "PDFUA_TABLE_CAPTION_MISMATCH")


@pytest.mark.parametrize("case", [(0, 90, 0), (0, 0, 180), (90, 0, 0), (0, 0, 270)], ids=case_id)
@pytest.mark.parametrize("flaw", ["outside", "hidden", "action"])
def test_unusable_native_notes_are_refused_before_any_change(tmp_path, case, flaw):
    def mutate(pdf, turn):
        page_obj = pdf.pages[0].obj
        page_obj.Annots = pdf.make_indirect(Array([]))
        note = appearance.make_native_note(
            pdf, page_geom(page_obj), {"nx": 0.5, "ny": 0.5, "author": "A", "contents": "Check this."}, "flawed",
        )
        note[Name("/P")] = page_obj
        rect = (500, 5, 510, 12) if flaw == "outside" else NOTE_MID
        note[Name("/Rect")] = Array(user_rect(turn, *rect))
        if flaw == "hidden":
            note[Name("/F")] = 2
        if flaw == "action":
            note[Name("/A")] = pikepdf.Dictionary(S=Name("/URI"), URI=String("https://example.invalid"))
        page_obj.Annots.append(note)

    src = make_source(tmp_path, case, mutate=mutate)
    with pikepdf.open(src) as pdf:
        with pytest.raises(AccessibleExportRefusal, match="PDFUA_UNSUPPORTED_ANNOTATION"):
            apply_accessible_tagging(pdf)
        assert "/StructTreeRoot" not in pdf.Root
        assert "/StructParent" not in pdf.pages[0].Annots[0]


def draw_extra_mixed(pen, name):
    pen.saveState()
    pen.transform(0, 1, -1, 0, 600, 100)  # one line printed sideways on an upright page
    pen.setFont(name, 11)
    pen.drawString(0, 0, "Margin stamp")
    pen.restoreState()


def draw_extra_skewed(pen, name):
    pen.saveState()
    pen.rotate(45)
    pen.setFont(name, 11)
    pen.drawString(300, 0, "Diagonal")
    pen.restoreState()


def draw_extra_mirrored(pen, name):
    pen.saveState()
    pen.transform(-1, 0, 0, 1, RW, 0)
    pen.setFont(name, 11)
    pen.drawString(100, 40, "Mirrored")
    pen.restoreState()


@pytest.mark.parametrize("extra", [draw_extra_mixed, draw_extra_skewed, draw_extra_mirrored],
                         ids=["mixed", "skewed", "mirrored"])
@pytest.mark.parametrize("source_turn,binder_turn", [(0, 0), (90, 0), (0, 180)])
@pytest.mark.parametrize("meta", [None, META], ids=["default", "metadata"])
def test_inconsistent_or_ambiguous_axes_are_refused_not_guessed(tmp_path, extra, source_turn, binder_turn, meta):
    src = tmp_path / "src.pdf"
    draw_items(src, 0, extra=extra)
    finish_source(src, 0, source_turn)
    out = tmp_path / "out.pdf"
    before = src.read_bytes()
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_AMBIGUOUS_READING_ORDER"):
        export_binder(spec(src, out, binder_turn, meta))
    assert not out.exists()
    assert src.read_bytes() == before


def add_crop_stamp(pdf, _turn, operators, *, same_text_object=False, graphics=b""):
    page = pdf.pages[0]
    instructions = list(pikepdf.parse_content_stream(page))
    font = next(args[0] for args, op in instructions if str(op) == "Tf")
    stamp = f"{font} 11 Tf {operators}".encode("ascii")
    contents = page.Contents.read_bytes()
    if same_text_object:
        # Put the stamp in the same BT..ET as North, so an MCID around the whole
        # text object would wrongly absorb the artifact along with the heading.
        head, end, tail = contents.rpartition(b"ET")
        assert end == b"ET"
        contents = head + stamp + b"\n" + end + tail
    else:
        contents += b"\nq " + graphics + b" BT " + stamp + b" ET Q\n"
    page.Contents = pdf.make_stream(contents)


@pytest.mark.parametrize("source_turn", TURNS)
@pytest.mark.parametrize("operators,same_text_object", [
    ("0 1 -1 0 608 640 Tm (STAMP) Tj", True),
    ("0 1 -1 0 608 640 Tm [240 (ST) -110 (AMP) 6000] TJ", False),
    ("0 -1 1 0 300 810 Tm [6000 (STAMP) -6000] TJ", False),
], ids=["Tj-shared-text-object", "TJ-outside-row", "TJ-along-baseline"])
def test_cropped_stamp_is_marked_but_excluded_from_table_and_reading_order(
    tmp_path, source_turn, operators, same_text_object,
):
    case = (0, source_turn, 0)
    clean = make_source(tmp_path, case, name="clean.pdf")
    src = make_source(tmp_path, case, mutate=lambda pdf, turn: add_crop_stamp(
        pdf, turn, operators, same_text_object=same_text_object,
    ))
    before = src.read_bytes()
    clean_pixels = render(clean, scale=2)
    assert ImageChops.difference(clean_pixels, render(src, scale=2)).getbbox() is None

    out = tmp_path / "tagged.pdf"
    result = export_binder(spec(src, out, 0, META))
    assert result["accessible"]["mcidCount"] == len(ITEMS)
    assert mcid_reading_order(out) == EXPECTED_TEXTS
    assert struct_leaves(out) == (EXPECTED_LEAVES, list(range(len(ITEMS))))
    with pikepdf.open(out) as pdf:
        assert [text for mark, text in painted_texts(pdf.pages[0]) if mark == "/Artifact"] == ["STAMP"]
    assert page_instructions(src) == page_instructions(out)
    assert ImageChops.difference(clean_pixels, render(out, scale=2)).getbbox() is None
    assert src.read_bytes() == before


@pytest.mark.parametrize("source_turn", TURNS)
@pytest.mark.parametrize("operators,graphics", [
    ("0 1 -1 0 565 640 Tm (STAMP) Tj", b""),
    ("0 1 -1 0 598 640 Tm (STAMP) Tj", b""),
    ("0 -1 1 0 300 810 Tm [-5000 (STAMP) 10000] TJ", b""),
    ("50 Ts 0 1 -1 0 608 640 Tm (STAMP) Tj", b""),
    ("400 Tz 0 -1 1 0 300 810 Tm (STAMP) Tj", b""),
    ("0 1 -1 0 304 320 Tm (STAMP) Tj", b"2 0 0 2 0 0 cm"),
], ids=["Tj-visible", "Tj-edge", "TJ-intermediate-displacement", "rise", "text-scale", "graphics-scale"])
def test_crop_does_not_hide_visible_mixed_direction(tmp_path, source_turn, operators, graphics):
    case = (0, source_turn, 0)
    clean = make_source(tmp_path, case, name="clean.pdf")
    src = make_source(tmp_path, case, mutate=lambda pdf, turn: add_crop_stamp(pdf, turn, operators, graphics=graphics))
    before = src.read_bytes()
    assert ImageChops.difference(render(clean, scale=2), render(src, scale=2)).getbbox() is not None

    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_AMBIGUOUS_READING_ORDER"):
        export_binder(spec(src, out, 0, META))
    assert not out.exists()
    assert src.read_bytes() == before


def test_uncertain_font_bounds_cannot_exclude_mixed_direction(tmp_path):
    def mutate(pdf, turn):
        add_crop_stamp(pdf, turn, "0 1 -1 0 608 640 Tm (STAMP) Tj")
        fonts = pdf.pages[0].Resources.Font
        for _, font in fonts.items():
            if font.get("/Subtype") == Name("/TrueType"):
                del font.FontDescriptor["/FontBBox"]

    src = make_source(tmp_path, (0, 0, 0), mutate=mutate)
    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_AMBIGUOUS_READING_ORDER"):
        export_binder(spec(src, out, 0, META))
    assert not out.exists()


def test_crop_only_page_still_wraps_all_of_its_text(tmp_path):
    def only_stamp(pdf, turn):
        add_crop_stamp(pdf, turn, "0 1 -1 0 608 640 Tm (STAMP) Tj")
        page = pdf.pages[0]
        _, save, stamp = page.Contents.read_bytes().rpartition(b"\nq ")
        assert save
        page.Contents = pdf.make_stream(save + stamp)

    clean = make_source(tmp_path, (0, 0, 0), name="clean.pdf")
    clipped = make_source(tmp_path, (0, 0, 0), mutate=only_stamp)
    out = tmp_path / "tagged.pdf"
    command = spec(clean, out, 0, META)
    command["sources"]["B"] = str(clipped)
    command["pages"].append({"id": "p2", "source": "B", "index": 0})
    result = export_binder(command)
    assert result["accessible"]["mcidCount"] == len(ITEMS)
    failures = [check for check in validate_pdfua_structural(out.read_bytes())["checks"] if not check["passed"]]
    assert not failures
    with pikepdf.open(out) as pdf:
        assert painted_texts(pdf.pages[1]) == [("/Artifact", "STAMP")]
        assert page_instructions(clipped) == normalized(pikepdf.parse_content_stream(pdf.pages[1]))


def effective_rotate(page_obj) -> int:
    """The page's effective /Rotate (inherited if needed); absent everywhere means 0."""
    node = page_obj
    while node is not None:
        if "/Rotate" in node:
            return int(node.Rotate) % 360
        node = node.get("/Parent")
    return 0


@pytest.mark.parametrize("input_rotate", ["absent", "explicit-zero"])
def test_upright_page_without_rotation_is_unchanged_control(tmp_path, input_rotate):
    def mutate(pdf, turn):
        page_obj = pdf.pages[0].obj
        if input_rotate == "absent":
            # ReportLab may write an explicit zero; remove the key so the input truly has none.
            if "/Rotate" in page_obj:
                del page_obj["/Rotate"]
        else:
            page_obj.Rotate = 0

    src = make_source(tmp_path, (0, 0, 0), mutate=mutate)
    with pikepdf.open(src) as pdf:
        if input_rotate == "absent":
            assert "/Rotate" not in pdf.pages[0].obj
        else:
            assert "/Rotate" in pdf.pages[0].obj
            assert int(pdf.pages[0].obj.Rotate) == 0
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    out = tmp_path / "out.pdf"
    export_binder(spec(src, out, 0, META))
    assert hashlib.sha256(src.read_bytes()).hexdigest() == digest
    assert struct_leaves(out)[0] == EXPECTED_LEAVES
    with pikepdf.open(out) as pdf:
        # Zero, explicit or implicit, is the same upright page.
        assert effective_rotate(pdf.pages[0].obj) == 0
