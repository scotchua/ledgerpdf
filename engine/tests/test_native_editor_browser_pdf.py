"""PDFs printed from a browser can be edited.

The browser scales and flips the whole page once, without undoing it, and places letters one by one.
"""

from __future__ import annotations

from io import BytesIO
import shutil

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
import pytest
from reportlab.lib.colors import HexColor
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from workpaper_engine.native_editor.api import _execute_single_op
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.models import NativeEditRefusal, Paragraph
from workpaper_engine.native_editor.paragraph_editor import _state_ops_of_empty_block, replace_paragraph_bytes
from workpaper_engine.native_editor.tagged_editor import replace_tagged_paragraph_bytes, validate_tagged_consistency
from workpaper_engine.native_editor.verifier import _pdfium_page_text, _poppler_page_text

# 0.24 points per unit from the top of the page, as Chromium writes it.
PAGE = b".24 0 0 -.24 0 792 cm\n"


def _text(x: float, y: float, text: str, *, size: float = 12, kern: float = 0, space_kern: float = 0) -> bytes:
    """Letters placed one by one, x and y in points from the top left. kern pulls each one back."""
    out = f"BT /F1 {size / 0.24:g} Tf 1 0 0 -1 {x / 0.24:.4f} {y / 0.24:.4f} Tm "
    for ch in text:
        advance = stringWidth(ch, "Helvetica", size / 0.24) - kern - (space_kern if ch == " " else 0)
        out += f"({ch}) Tj {advance:.4f} 0 Td "
    return (out + "ET\n").encode()


def _pdf(streams: list[bytes], pdf: pikepdf.Pdf) -> bytes:
    page = pdf.add_blank_page(page_size=(612, 792))
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding)
    page.Resources = Dictionary(
        Font=Dictionary(F1=pdf.make_indirect(font)), ExtGState=Dictionary(Faded=Dictionary(ca=0.6))
    )
    parts = [pdf.make_stream(stream) for stream in streams]
    page.Contents = parts[0] if len(parts) == 1 else Array(parts)
    out = BytesIO()
    pdf.save(out)
    return out.getvalue()


def _make(*streams: bytes) -> bytes:
    with pikepdf.Pdf.new() as pdf:
        return _pdf(list(streams), pdf)


def _replace(data: bytes, old: str, new: str) -> bytes:
    with pikepdf.open(BytesIO(data)) as pdf:
        found = next(p for p in inspect_page(pdf, 0).paragraphs if old in p.text)
    assert found.editable, found.refusal_reason
    return replace_paragraph_bytes(data, 0, found.id, found.text.replace(old, new))[0]


def _image(data: bytes) -> np.ndarray:
    doc = pdfium.PdfDocument(data)
    try:
        return doc[0].render(scale=2, grayscale=True).to_numpy().astype(int)
    finally:
        doc.close()


def _lines(data: bytes) -> list[str]:
    with pikepdf.open(BytesIO(data)) as pdf:
        return sorted(p.text for p in inspect_page(pdf, 0).paragraphs)


def _assert_reader_order(data: bytes, expected: list[str]) -> None:
    assert _pdfium_page_text(data, 0).split() == expected
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    poppler = _poppler_page_text(data, 0)
    assert poppler is not None and poppler.split() == expected


LAYOUTS = {
    "one stream": lambda a, b: [PAGE + a + b],
    "clipped inside": lambda a, b: [PAGE + b"q 100 100 2300 3000 re W* n q\n" + a + b + b"Q Q"],
    "clip never undone": lambda a, b: [PAGE + b"100 100 2300 3000 re W* n\n" + a + b],
    "group left open": lambda a, b: [PAGE + b"q\n" + a + b],
    "several streams": lambda a, b: [PAGE, a, b],
}


@pytest.mark.parametrize("layout", LAYOUTS)
def test_text_on_a_scaled_page_can_be_edited_again_and_again(layout: str) -> None:
    make = LAYOUTS[layout]
    source = _make(*make(_text(72, 100, "Total due 125.00"), _text(72, 200, "Net paid 480.00")))
    expected = _make(*make(_text(72, 100, "Total due 152.00"), _text(72, 200, "Net paid 408.00")))
    once = _replace(source, "125", "512")
    twice = _replace(once, "480", "408")
    done = _replace(twice, "512", "152")
    # Same place, size and direction as if the browser had printed it.
    assert (abs(_image(done) - _image(expected)) > 90).mean() < 0.0005
    _assert_reader_order(done, "Total due 152.00 Net paid 408.00".split())


@pytest.mark.parametrize("tagged", [False, True])
def test_shared_text_object_keeps_reader_order_under_open_transform(tagged: bool) -> None:
    rows = [b"1 0 0 -1 300 416.6667 Tm (Total due 125.00) Tj", b"1 0 0 -1 300 833.3333 Tm (Net paid 480.00) Tj"]
    if tagged:
        rows = [b"/P <</MCID %d>> BDC %s EMC" % (i, row) for i, row in enumerate(rows)]
    source = _make(PAGE + b"BT /F1 50 Tf " + b"\n".join(rows) + b" ET")
    with pikepdf.open(BytesIO(source)) as pdf:
        if tagged:
            page = pdf.pages[0]
            page.StructParents = 0
            root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
            elems = Array([
                pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, P=root, Pg=page.obj, K=i))
                for i in range(len(rows))
            ])
            root.K = elems
            root.ParentTree = Dictionary(Nums=Array([0, elems]))
            pdf.Root.MarkInfo = Dictionary(Marked=True)
            pdf.Root.StructTreeRoot = root
            buf = BytesIO()
            pdf.save(buf)
            source = buf.getvalue()
    with pikepdf.open(BytesIO(source)) as pdf:
        target = next(p for p in inspect_page(pdf, 0).paragraphs if p.text == "Total due 125.00")
    _assert_reader_order(source, "Total due 125.00 Net paid 480.00".split())
    replace = replace_tagged_paragraph_bytes if tagged else replace_paragraph_bytes
    edited = replace(source, 0, target.id, "Total due 152.00")[0]
    if tagged:
        assert validate_tagged_consistency(edited)["valid"]
    _assert_reader_order(edited, "Total due 152.00 Net paid 480.00".split())


def test_unsafe_open_transform_refuses_instead_of_appending() -> None:
    source = _make(
        b"q\n" + PAGE + b"/P <</MCID 0>> BDC\n" + _text(72, 100, "Total due 125.00")
        + b"Q EMC\n" + PAGE + _text(72, 200, "Net paid 480.00")
    )
    with pikepdf.open(BytesIO(source)) as pdf:
        target = inspect_page(pdf, 0).paragraphs[0]
    assert target.editable
    with pytest.raises(NativeEditRefusal, match="active page transform") as refusal:
        replace_paragraph_bytes(source, 0, target.id, "Total due 152.00", target_mcid=0)
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"


def test_a_line_with_tight_letters_still_fits_after_a_same_width_change() -> None:
    source = _make(PAGE + _text(72, 100, "Total due 125.00", kern=0.4))
    assert _lines(_replace(source, "125", "152")) == ["Total due 152.00"]


def _line_boxes(data: bytes) -> dict[str, list[float]]:
    with pikepdf.open(BytesIO(data)) as pdf:
        return {p.text: [round(v, 1) for v in p.bbox_visual.to_list()] for p in inspect_page(pdf, 0).paragraphs}


def test_a_single_line_grows_into_the_empty_space_beside_it() -> None:
    source = _make(PAGE + _text(72, 100, "Total due 125.00") + _text(72, 150, "Net paid 480.00"))
    edited = _replace(source, "125.00", "3,125.00 on April 15 at the latest, by check or by card")
    left, top, right, bottom = _line_boxes(source)["Total due 125.00"]
    new = _line_boxes(edited)["Total due 3,125.00 on April 15 at the latest, by check or by card"]
    assert abs(new[0] - left) < 0.2 and abs(new[1] - top) < 0.5 and abs(new[3] - bottom) < 0.5 and new[2] > right + 100


@pytest.mark.parametrize(
    "beside",
    [
        _text(190, 100, "Net 480.00"),
        b"0 0 0 RG 2 w 250 340 542 100 re S\n",  # a box around the line that ends at 190 points
        b"q 333 0 0 125 916 330 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \xff EI Q\n",
    ],
    ids=["other text", "a box", "an inline image drawn later"],
)
def test_a_single_line_does_not_grow_over_what_is_beside_it(beside: bytes) -> None:
    source = _make(PAGE + _text(72, 100, "Total due 125.00") + beside)
    with pytest.raises(NativeEditRefusal):
        _replace(source, "125.00", "125.00 on April 15 at the latest")


def _width(text: str, size: float = 12) -> float:
    return stringWidth(text, "Helvetica", size)


@pytest.mark.parametrize("align", ["right", "center"])
def test_kerned_text_keeps_its_right_edge_or_center(align: str) -> None:
    kern = 0.6
    lines = ["Balance brought forward from the year before 900.00", "Less all deposits received 480.00", "Net 420.00"]
    drawn = [_width(line) - 0.24 * kern * (len(line) - 1) for line in lines]
    start = [540 - w if align == "right" else 306 - w / 2 for w in drawn]
    source = _make(PAGE + b"".join(_text(x, 100 + 14 * i, t, kern=kern) for i, (x, t) in enumerate(zip(start, lines))))
    edited = _replace(source, "480.00", "48.00")
    with pikepdf.open(BytesIO(edited)) as pdf:
        for line in inspect_page(pdf, 0).lines:
            box = line.bbox_visual
            assert abs(box.right - 540 if align == "right" else (box.left + box.right) / 2 - 306) < 0.8, line.text


def test_an_amount_lined_up_on_the_right_grows_to_the_left() -> None:
    amounts = ["90.00", "350.00", "605.00"]
    source = _make(PAGE + b"".join(_text(400 - _width(a), 100 + 30 * i, a) for i, a in enumerate(amounts)))
    boxes = _line_boxes(_replace(source, "605.00", "1,605.00"))
    assert all(abs(box[2] - 400) < 0.5 for box in boxes.values())


@pytest.mark.parametrize("open_transform", [False, True])
def test_equal_width_amounts_keep_their_left_edge(open_transform: bool) -> None:
    contents = PAGE + _text(72, 100, "900.00") + _text(72, 130, "605.00")
    source = _make(contents if open_transform else b"q\n" + contents + b"Q\n")
    boxes = _line_boxes(_replace(source, "605.00", "65.00"))
    assert abs(boxes["65.00"][0] - boxes["900.00"][0]) < 0.2


def test_amounts_in_a_balanced_transform_keep_main_placement() -> None:
    source = _make(b"q\n" + PAGE + _text(400 - _width("90.00"), 100, "90.00")
                   + _text(400 - _width("605.00"), 130, "605.00") + b"Q\n")
    boxes = _line_boxes(_replace(source, "605.00", "65.00"))
    assert abs(boxes["65.00"][0] - _line_boxes(source)["605.00"][0]) < 0.2


@pytest.mark.parametrize(
    "entries, old, new",
    [
        (["Account", "1010", "1020", "1200"], "1020", "10200"),
        (["1010", "1020", "1200"], "1020", "102"),
        (["01/15/2025", "01/16/2025"], "01/16/2025", "1/6/2025"),
        (["Amount", "900.00", "605.00"], "605.00", "1,605.00"),
    ],
)
def test_entries_that_start_at_the_same_place_keep_it(entries: list[str], old: str, new: str) -> None:
    source = _make(PAGE + b"".join(_text(72, 100 + 30 * i, entry) for i, entry in enumerate(entries)))
    assert abs(_line_boxes(_replace(source, old, new))[new][0] - 72) < 0.5


def test_a_tight_line_does_not_run_under_an_inline_image() -> None:
    text = "Payments received from the tenant total 1,250.00"
    image_left = (72 + _width(text) - 0.24 * 0.75 * len(text) + 2) / 0.24
    image = f"q 300 0 0 125 {image_left:.2f} 330 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \xc8 EI Q\n".encode("latin-1")
    source = _make(PAGE + _text(72, 100, text, kern=0.75) + image)
    with pytest.raises(NativeEditRefusal):
        _replace(source, "1,250", "1,520")


def test_a_full_line_wraps_at_the_page_margin() -> None:
    full = "Prepared for the owner of the business and its accountant, and for nobody else at all"
    source = _make(PAGE + _text(72, 100, full))
    with pikepdf.open(BytesIO(source)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    edited = replace_paragraph_bytes(source, 0, found.id, full + " today", allow_expand_into_clear_space=True)[0]
    assert all(box[2] <= 540 for box in _line_boxes(edited).values())


@pytest.mark.parametrize("drawing", ["inline image", "shading"])
def test_downward_expansion_with_unlisted_drawing_is_refused(drawing: str) -> None:
    text = "Total due 125.00"
    prefix = {
        "inline image": b"q 300 0 0 100 300 440 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \xc8 EI Q\n",
        "shading": b"q 300 440 300 100 re W n /Fade sh Q\n",
    }[drawing]
    with pikepdf.open(BytesIO(_make(PAGE + prefix + _text(72, 100, text)))) as pdf:
        if drawing == "shading":
            pdf.pages[0].Resources.Shading = Dictionary(Fade=Dictionary(
                ShadingType=2, ColorSpace=Name.DeviceGray, Coords=Array([300, 440, 600, 440]),
                Function=Dictionary(FunctionType=2, Domain=Array([0, 1]), C0=Array([0.8]), C1=Array([0.9]), N=1),
            ))
        model = inspect_page(pdf, 0)
        assert model.unlisted_drawing
        found, = model.paragraphs
        buf = BytesIO()
        pdf.save(buf)
    source = buf.getvalue()
    assert _lines(_replace(source, "125", "152")) == ["Total due 152.00"]
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(source, 0, found.id, text + " today", allow_expand_into_clear_space=True)
    assert refusal.value.code == "PARAGRAPH_COLLISION"


@pytest.mark.parametrize("second_heading", [False, True])
def test_double_spaced_lines_under_a_heading_stay_one_paragraph(second_heading: bool) -> None:
    body = ["The owner paid the balance on April 15 and asked for a", "receipt, which the office sent the same day together with", "a copy of the signed return."]
    source = _make(
        PAGE
        + _text(72, 100, "Sample Harbor", size=16)
        + b"".join(_text(72, 124 + 27.6 * i, line) for i, line in enumerate(body))
        # A heading in the size of the text, with the usual gap under it.
        + (_text(72, 230, "Rent and deposits") if second_heading else b"")
        + b"".join(_text(72, 248 + 27.6 * i, line) for i, line in enumerate(body) if second_heading)
    )
    counts = sorted(len(text.split("\n")) for text in _lines(source))
    assert counts == ([1, 1, 3, 3] if second_heading else [1, 3])


def _first_block(lines: list[tuple[float, str]]) -> tuple[bytes, Paragraph]:
    source = _make(PAGE + _text(72, 100, "Sample Harbor", size=18) + b"".join(_text(72, y, t) for y, t in lines))
    with pikepdf.open(BytesIO(source)) as pdf:
        return source, next(p for p in inspect_page(pdf, 0).paragraphs if lines[0][1] in p.text)


def test_paragraphs_with_uneven_gaps_read_as_one_are_not_editable() -> None:
    _, found = _first_block(
        [
            (125, "Prepared for the owner of the business and its accountant."),
            (150, "This second paragraph is long enough that the browser wrapped"),
            (164, "it onto another line."),
        ]
    )
    assert len(found.lines) == 3 and not found.editable


@pytest.mark.parametrize(
    "texts",
    [
        ["The balance due is 1,250.00 after the deposit on 3/15.", "Please pay by April 30."],
        ["The April rent of 1,250.00 was paid in full.", "The deposit of 480.00 is held by the bank for the owner."],
        ["Sample Harbor Holdings LLC", "100 Dock Street"],
        ["The office is open on weekdays.", "ask for the front desk"],
        ["Sample Harbor Holdings LLC", "office@example.com"],
    ],
)
def test_separate_texts_read_as_one_keep_their_line_breaks(texts: list[str]) -> None:
    source, found = _first_block([(125 + 20 * i, text) for i, text in enumerate(texts)])
    assert found.editable and found.flow_text == "\n".join(texts)
    first = texts[0].split()
    shorter = " ".join(first[:1] + first[2:])
    done = replace_paragraph_bytes(source, 0, found.id, found.flow_text.replace(texts[0], shorter))[0]
    assert "\n".join([shorter, *texts[1:]]) in _lines(done)
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(source, 0, found.id, " ".join([shorter, *texts[1:]]))
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"


@pytest.mark.parametrize("blank", ["\n{}", "{}\n", "{}\n\n", "{}\n \n"])
def test_blank_lines_cannot_replace_a_protected_break(blank: str) -> None:
    source, found = _first_block([(125, "Sample Harbor Holdings LLC"), (145, "100 Dock Street")])
    assert found.keeps_line_breaks
    joined = blank.format("Harbor 100 Dock Street")
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(source, 0, found.id, joined, allow_expand_into_clear_space=True)
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"


def test_doubled_newline_between_text_cannot_replace_a_protected_break() -> None:
    source, found = _first_block(
        [(125, "Sample Harbor Holdings LLC"), (145, "Office at 100 Dock Street"), (165, "Suite 200, Sample Harbor")]
    )
    assert found.keeps_line_breaks and len(found.lines) == 3
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(
            source, 0, found.id, "Harbor 100 Dock Street\n\nSuite 200, Sample Harbor", allow_expand_into_clear_space=True
        )
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"


@pytest.mark.parametrize("overlaps", [False, True])
def test_drawing_between_paragraph_text_objects_cannot_cover_later_text(overlaps: bool) -> None:
    first, second = "Sample Harbor Holdings LLC", "100 Dock Street"
    x = 250 if overlaps else 1400
    drawing = f"/Faded gs 1 g {x} 480 900 180 re f\n".encode()
    source = _make(PAGE + _text(72, 125, first) + b"q\n" + drawing + b"Q\n" + _text(72, 145, second))
    with pikepdf.open(BytesIO(source)) as pdf:
        found, = inspect_page(pdf, 0).paragraphs
    assert found.editable and found.keeps_line_breaks
    updated = f"Harbor Holdings LLC\n{second}"
    if overlaps:
        with pytest.raises(NativeEditRefusal) as refusal:
            replace_paragraph_bytes(source, 0, found.id, updated)
        assert refusal.value.code == "PARAGRAPH_COLLISION"
    else:
        assert _lines(replace_paragraph_bytes(source, 0, found.id, updated)[0]) == [updated]


def _justified(y: float, text: str, indent: float = 0) -> bytes:
    """Text wrapped at 300 points, with every line but the last stretched to that width, as a browser does."""
    lines, out = [""], b""
    for word in text.split():
        longer = f"{lines[-1]} {word}".strip()
        if stringWidth(longer, "Helvetica", 12) > 300 - (indent if len(lines) == 1 else 0):
            lines.append(word)
        else:
            lines[-1] = longer
    for i, line in enumerate(lines):
        words, x = line.split(), 72 + (indent if i == 0 else 0)
        used = sum(stringWidth(word, "Helvetica", 12) for word in words)
        gap = (372 - x - used) / (len(words) - 1) if i < len(lines) - 1 else stringWidth(" ", "Helvetica", 12)
        for word in words:
            out += _text(x, y + 14 * i, word + " ")
            x += stringWidth(word, "Helvetica", 12) + gap
    return out


@pytest.mark.parametrize("wide_heading", [False, True])
@pytest.mark.parametrize("indent", [0, 24])
@pytest.mark.parametrize("count", [2, 4])
def test_justified_browser_text_is_refused(count: int, indent: float, wide_heading: bool) -> None:
    text = "Repairs of 3,250.00 in April were charged to expense, and the bank paid. "
    text += "" if count == 2 else "The lease runs through June 30, 2025 and renews by notice. The owner paid the bill for the month in cash."
    heading = _text(72, 80, "Sample Harbor and the other tenants of the building on Dock Street") if wide_heading else b""
    source = _make(PAGE + heading + _justified(125, text, indent))
    with pikepdf.open(BytesIO(source)) as pdf:
        found = next(p for p in inspect_page(pdf, 0).paragraphs if "Repairs" in p.text)
    assert len(found.lines) == count
    assert not found.editable and "justified" in found.refusal_reason
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(source, 0, found.id, text.replace("April", "March"))
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"


def test_balanced_transform_keeps_existing_paragraph_behavior() -> None:
    text = "Repairs of 3,250.00 in April were charged to expense, and the bank paid. "
    source = _make(b"q " + PAGE + _justified(125, text) + b"Q")
    with pikepdf.open(BytesIO(source)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    assert len(found.lines) == 2 and found.editable
    assert found.flow_text == text.strip()
    assert found.center_x is None and not found.keeps_line_breaks


def test_two_justified_texts_read_as_one_are_not_editable() -> None:
    text = "Repairs of 3,250.00 in April were charged to expense, and the bank paid all of them on the first day."
    source = _make(PAGE + _justified(125, text) + _justified(153, text))
    with pikepdf.open(BytesIO(source)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    assert len(found.lines) == 4 and not found.editable


@pytest.mark.parametrize(
    "first",
    [
        _text(72, 125, "Sample Harbor Holdings LLC", size=13),
        # The space before a figure, as wide as a column gap.
        _text(72, 125, "Rent ") + _text(150, 125, "1,250.00 received from the tenant"),
    ],
)
def test_a_larger_line_or_a_wide_gap_is_not_justified_text(first: bytes) -> None:
    source = _make(PAGE + first + _text(72, 140, "100 Dock Street"))
    with pikepdf.open(BytesIO(source)) as pdf:
        for found in inspect_page(pdf, 0).paragraphs:
            assert found.alignment != "justify"
            assert len(found.lines) == 1 or "\n" in found.flow_text


def test_stretched_words_without_space_characters_are_refused() -> None:
    x = 72.0
    first = b""
    for word in "Sample Harbor Holdings LLC".split():
        first += _text(x, 125, word)
        x += _width(word) + 6
    source = _make(PAGE + first + _text(72, 140, "100 Dock Street"))
    with pikepdf.open(BytesIO(source)) as pdf:
        found, = inspect_page(pdf, 0).paragraphs
    assert not found.editable and "justified" in found.refusal_reason


# Spacing in em. A browser can position every letter, or just adjust the spaces.
_SPACING = [(0, 0, False)] + [
    (tracking, space, first_only)
    for first_only in (False, True)
    for tracking, space in [(0, -0.02), (0, 0.02), (-0.012, 0), (0.005, 0), (0.01, 0), (0.025, 0)]
]


def _placed(line: str, index: int, align: str, tracking: float, space: float, size: float = 12) -> bytes:
    width = _width(line, size) + size * (tracking * (len(line) - 1) + space * line.count(" "))
    x = 72 + {"left": 0, "center": 0.5, "right": 1}[align] * (350 - width)
    return _text(x, 125 + 15 * index, line, size=size, kern=-tracking * size / 0.24, space_kern=-space * size / 0.24)


@pytest.mark.parametrize("tracking,space,first_only", _SPACING)
@pytest.mark.parametrize("size,address", [(12, "100 Dock Street"), (12, "accounts payable"), (13, "accounts payable")])
def test_browser_spacing_never_joins_address_lines(
    first_only: bool, tracking: float, space: float, size: float, address: str
) -> None:
    lines = ["Sample Harbor Holdings LLC", address]
    source = _make(PAGE + _placed(lines[0], 0, "left", tracking, space, size)
                   + _placed(lines[1], 1, "left", 0 if first_only else tracking, 0 if first_only else space))
    with pikepdf.open(BytesIO(source)) as pdf:
        found, = inspect_page(pdf, 0).paragraphs
    assert found.editable and found.keeps_line_breaks and found.flow_text == "\n".join(lines)
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(source, 0, found.id, " ".join(lines))
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"
    shorter = f"Harbor Holdings LLC\n{address}"
    done = replace_paragraph_bytes(source, 0, found.id, shorter)[0]
    assert shorter in _lines(done)


@pytest.mark.parametrize("align", ["left", "center", "right"])
@pytest.mark.parametrize("tracking,space,first_only", _SPACING)
def test_browser_wrapped_prose_stays_editable(align: str, first_only: bool, tracking: float, space: float) -> None:
    lines = ["The owner paid the balance on April 15 and asked for a",
             "receipt, which the office sent the same day together with",
             "a copy of the signed return."]
    source = _make(PAGE + b"".join(
        _placed(line, i, align, tracking, space) if not first_only or i == 0 else _placed(line, i, align, 0, 0)
        for i, line in enumerate(lines)
    ))
    with pikepdf.open(BytesIO(source)) as pdf:
        found, = inspect_page(pdf, 0).paragraphs
    assert found.editable and found.alignment == align
    assert found.flow_text == " ".join(lines)
    done = replace_paragraph_bytes(source, 0, found.id, found.flow_text.replace("April 15", "April 16"))[0]
    assert "April 16" in " ".join(_lines(done))


@pytest.mark.parametrize("align", ["left", "center", "right"])
def test_lines_of_nearly_the_same_length_keep_their_alignment(align: str) -> None:
    lines = ["The owner paid the rent on April 15 and asked for", "a receipt, which the office sent by post the same", "day together with a copy of the signed return, so"]
    widths = [stringWidth(line, "Helvetica", 12) for line in lines]
    shift = {"left": 0.0, "center": 0.5, "right": 1.0}[align]
    source = _make(PAGE + b"".join(_text(72 + (300 - w) * shift, 100 + 14 * i, t) for i, (t, w) in enumerate(zip(lines, widths))))
    with pikepdf.open(BytesIO(source)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    assert len(found.lines) == 3 and found.alignment == align
    done = replace_paragraph_bytes(source, 0, found.id, found.flow_text.replace("15", "51"))[0]
    with pikepdf.open(BytesIO(done)) as pdf:
        after = inspect_page(pdf, 0).paragraphs[0]
    assert all(abs(a.left_x - b.left_x) < 1 for a, b in zip(found.lines, after.lines))


@pytest.mark.parametrize("gap", [14, 18])
def test_one_wrapped_paragraph_stays_editable(gap: float) -> None:
    lines = ["The owner paid the balance on April 15 and asked for a", "receipt, which the office sent the same day together with", "a copy of the signed return."]
    source = _make(PAGE + b"".join(_text(72, 100 + gap * i, line) for i, line in enumerate(lines)))
    with pikepdf.open(BytesIO(source)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    assert found.flow_text == " ".join(lines)
    done = replace_paragraph_bytes(source, 0, found.id, found.flow_text.replace("April 15", "April 16"))[0]
    assert "April 16" in _lines(done)[0]


FADED = b"/Faded gs 1 g 250 350 900 80 re f\n"


def test_tagged_text_stays_under_what_is_drawn_over_it() -> None:
    def page(text: str) -> bytes:
        return _make(PAGE + b"/P <</MCID 0>> BDC\n" + _text(72, 100, text) + b"EMC\n" + FADED)

    source = page("Total due 125.00")
    with pikepdf.open(BytesIO(source)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    edited = replace_paragraph_bytes(source, 0, found.id, "Total due 152.00", target_mcid=0)[0]
    assert (abs(_image(edited) - _image(page("Total due 152.00"))) > 90).mean() < 0.0005
    assert _image(edited).min() > 120

    # The transform is undone inside the block itself, so the text can only go at the end.
    awkward = _make(b"q\n" + PAGE + b"/P <</MCID 0>> BDC\n" + _text(72, 100, "Total due 125.00") + b"Q EMC\n" + PAGE + FADED)
    with pikepdf.open(BytesIO(awkward)) as pdf:
        found = inspect_page(pdf, 0).paragraphs[0]
    with pytest.raises(NativeEditRefusal, match="drawn over this text"):
        replace_paragraph_bytes(awkward, 0, found.id, "Total due 152.00", target_mcid=0)


def test_an_emptied_marked_block_leaves_its_colors_and_groups_behind() -> None:
    block = b"/P <</MCID 3>> BDC q 1 0 0 rg BT /F1 9 Tf 1 0 0 1 7 7 Tm 0 Tr ET .7 0 0 rg /Span BMC EMC q Q EMC"
    with pikepdf.Pdf.new() as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.make_stream(block)))
        kept = [str(operator) for _args, operator in _state_ops_of_empty_block(ops)]
    assert kept == ["q", "rg", "Tf", "Tr", "rg"]


def _chromium_page(text: str, *, tagged: bool = False, render_mode: int = 0) -> bytes:
    content = PAGE + b"q 100 100 2300 3000 re W* n q 3.125 0 0 3.125 0 0 cm /G3 gs\n"
    if tagged:
        content += b"/NonStruct <</MCID 0>> BDC\n"
    content += _text(24, 32, text, size=3.84).replace(b"BT ", f"BT {render_mode} Tr ".encode())
    content += b"Q Q\n"
    later = _text(75, 200, "Net paid 480.00")
    content += b"EMC /NonStruct <</MCID 1>> BDC\n" + later + b"EMC\n" if tagged else later
    with pikepdf.open(BytesIO(_make(content))) as pdf:
        page = pdf.pages[0]
        page.Resources.ExtGState.G3 = Dictionary(BM=Name.Normal, CA=1, ca=1, LC=0, LJ=0, LW=1, ML=4, SA=True)
        if tagged:
            page.StructParents = 0
            root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
            elems = Array([
                pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.NonStruct, P=root, Pg=page.obj, K=i))
                for i in range(2)
            ])
            root.K = elems
            root.ParentTree = Dictionary(Nums=Array([0, elems]))
            pdf.Root.MarkInfo = Dictionary(Marked=True)
            pdf.Root.StructTreeRoot = root
        out = BytesIO()
        pdf.save(out)
        return out.getvalue()


@pytest.mark.parametrize("tagged", [False, True])
def test_chromium_g3_replacement_stays_in_place(tagged: bool) -> None:
    source = _chromium_page("Total due 125.00", tagged=tagged)
    with pikepdf.open(BytesIO(source)) as pdf:
        target = inspect_page(pdf, 0).paragraphs[0]
    expected = "Total due 152.00"
    edited, _ = _execute_single_op(
        source, 0, {"kind": "replace_paragraph", "paragraphId": target.id, "text": expected}, tagged
    )
    assert (abs(_image(edited) - _image(_chromium_page(expected, tagged=tagged))) > 90).mean() < 0.0005
    _assert_reader_order(edited, (expected + " Net paid 480.00").split())
    if tagged:
        report = validate_tagged_consistency(edited)
        assert report["valid"]
        assert [(node["role"], node["mcids"]) for node in report["readingOrder"]] == [
            ("NonStruct", [0]), ("NonStruct", [1])
        ]
        with pikepdf.open(BytesIO(edited)) as pdf:
            ops = pikepdf.parse_content_stream(pdf.pages[0])
            assert [(str(args[0]), int(args[1].MCID)) for args, op in ops if str(op) == "BDC"] == [
                ("/NonStruct", 0), ("/NonStruct", 1)
            ]


@pytest.mark.parametrize("render_mode", [1, 2, 5, 6])
def test_chromium_stroked_text_is_still_refused(render_mode: int) -> None:
    source = _chromium_page("Total due 125.00", render_mode=render_mode)
    with pikepdf.open(BytesIO(source)) as pdf:
        target = inspect_page(pdf, 0).paragraphs[0]
    with pytest.raises(NativeEditRefusal, match=f"render mode Tr {render_mode}") as refusal:
        replace_paragraph_bytes(source, 0, target.id, "Total due 152.00")
    assert refusal.value.code == "PARAGRAPH_UNEDITABLE"


def test_chromium_header_edit_stays_in_its_artifact_and_clip() -> None:
    date = "12/26/26, 1:24 AM"
    shortened = "12/26/2, 1:24 AM"
    source = _make(
        PAGE + b"q 290 370 465 60 re W n /Artifact <</Type /Pagination /Subtype /Header>> BDC\n"
        + _text(72, 100, date) + b"Q EMC\n" + _text(72, 200, "Net paid 480.00")
    )
    with pikepdf.open(BytesIO(source)) as pdf:
        target = inspect_page(pdf, 0).paragraphs[0]
    edited, _ = replace_paragraph_bytes(source, 0, target.id, shortened)
    _assert_reader_order(edited, (shortened + " Net paid 480.00").split())
    with pikepdf.open(BytesIO(edited)) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        start, = [i for i, (args, op) in enumerate(ops) if str(op) == "BDC" and args[0] == Name.Artifact]
        end, = [i for i, (_, op) in enumerate(ops) if str(op) == "EMC"]
        assert any(str(op) == "Tj" and bytes(args[0]) == shortened.encode() for args, op in ops[start:end])
        clip, = [i for i, (_, op) in enumerate(ops) if str(op) == "W"]
        del ops[clip]
        pdf.pages[0].Contents.write(pikepdf.unparse_content_stream(ops))
        unclipped = BytesIO()
        pdf.save(unclipped)
    assert np.array_equal(_image(edited), _image(unclipped.getvalue()))
    with pytest.raises(NativeEditRefusal, match="clipping region") as refusal:
        replace_paragraph_bytes(source, 0, target.id, f"{shortened}\n{date}", allow_expand_into_clear_space=True)
    assert refusal.value.code == "PARAGRAPH_CLIPPED"


@pytest.mark.parametrize("drawing", ["inline logo", "gradient header", "frame painted mid"])
def test_ordinary_pdf_edits_match_main_with_page_drawings(drawing: str) -> None:
    out = BytesIO()
    page = canvas.Canvas(out, invariant=1)
    if drawing == "inline logo":
        from PIL import Image

        page.drawInlineImage(Image.new("RGB", (8, 8), (10, 20, 200)), 72, 750, 40, 30)
    elif drawing == "gradient header":
        page.saveState()
        clip = page.beginPath()
        clip.rect(72, 760, 468, 20)
        page.clipPath(clip, stroke=0)
        page.linearGradient(72, 760, 540, 780, (HexColor("#003366"), HexColor("#6699cc")))
        page.restoreState()

    lines = [
        "The owner paid the balance on April 15 and asked for a",
        "receipt, which the office sent the same day together with",
        "a copy of the signed return.",
    ]
    page.setFont("Helvetica", 11)
    for i, line in enumerate(lines):
        page.drawString(72, 700 - 14 * i, line)
        if i == 0 and drawing == "frame painted mid":
            page.rect(60, 640, 400, 90)
    page.save()
    source = out.getvalue()
    with pikepdf.open(BytesIO(source)) as pdf:
        target, = inspect_page(pdf, 0).paragraphs
    assert len(target.lines) == 3
    old = target.flow_text
    longer = old.replace("signed return", "signed return and every one of the schedules that support it, in full, today")
    edits = [(longer, 4)]
    if drawing == "frame painted mid":
        edits.extend([(old.replace("balance", "payment"), 3), (old.replace("signed ", ""), 3)])
    for updated, line_count in edits:
        edited, _ = replace_paragraph_bytes(
            source, 0, target.id, updated, allow_expand_into_clear_space=line_count > 3
        )
        with pikepdf.open(BytesIO(edited)) as pdf:
            result, = inspect_page(pdf, 0).paragraphs
        assert len(result.lines) == line_count
        assert result.flow_text == updated


@pytest.mark.parametrize("drawing", ["clear outline", "thick outline", "fill"])
def test_browser_frame_between_text_objects_checks_painted_area(drawing: str) -> None:
    frame = {
        "clear outline": b"1 w 250 350 900 290 re S",
        "thick outline": b"125 w 250 350 900 290 re S",
        "fill": b"/Faded gs 1 g 250 350 900 290 re f",
    }[drawing]
    first, second = "Sample Harbor Holdings LLC", "100 Dock Street"
    source = _make(PAGE + _text(72, 105, first) + b"q " + frame + b" Q\n" + _text(72, 125, second))
    with pikepdf.open(BytesIO(source)) as pdf:
        target, = inspect_page(pdf, 0).paragraphs
    updated = f"Harbor Holdings LLC\n{second}"
    if drawing == "clear outline":
        edited, _ = replace_paragraph_bytes(source, 0, target.id, updated)
        assert _lines(edited) == [updated]
    else:
        with pytest.raises(NativeEditRefusal) as refusal:
            replace_paragraph_bytes(source, 0, target.id, updated)
        assert refusal.value.code == "PARAGRAPH_COLLISION"


@pytest.mark.parametrize("kind", ["inline", "shading"])
@pytest.mark.parametrize("overlaps", [True, False])
def test_browser_paint_between_lines_cannot_hide_unchanged_digits(kind: str, overlaps: bool) -> None:
    x = 250 if overlaps else 1400
    if kind == "inline":
        paint = f"q 140 0 0 90 {x} 530 cm ".encode() + b"BI /W 1 /H 1 /BPC 8 /CS /G ID \xc8 EI Q\n"
    else:
        paint = f"q {x} 530 140 90 re W n /Fade sh Q\n".encode()
    raw = _make(PAGE + _text(72, 125, "Sample Harbor Holdings LLC") + paint + _text(72, 145, "100 Dock Street"))
    with pikepdf.open(BytesIO(raw)) as pdf:
        if kind == "shading":
            pdf.pages[0].Resources.Shading = Dictionary(Fade=Dictionary(
                ShadingType=2, ColorSpace=Name.DeviceGray, Coords=Array([x, 480, x + 900, 480]),
                Function=Dictionary(FunctionType=2, Domain=Array([0, 1]), C0=Array([0.8]), C1=Array([0.9]), N=1),
            ))
        buf = BytesIO()
        pdf.save(buf)
    source = buf.getvalue()
    with pikepdf.open(BytesIO(source)) as pdf:
        target, = inspect_page(pdf, 0).paragraphs
    updated = "Harbor Holdings LLC\n100 Dock Street"
    if overlaps:
        with pytest.raises(NativeEditRefusal) as exc:
            replace_paragraph_bytes(source, 0, target.id, updated)
        assert exc.value.code == "PARAGRAPH_COLLISION"
    else:
        edited, _ = replace_paragraph_bytes(source, 0, target.id, updated)
        assert _lines(edited) == [updated]
        assert np.array_equal(_image(source)[266:311], _image(edited)[266:311])
