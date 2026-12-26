"""PDFs printed from a browser can be edited.

The browser scales and flips the whole page once, without undoing it, and places letters one by one.
"""

from __future__ import annotations

from io import BytesIO

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase.pdfmetrics import stringWidth

from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.paragraph_editor import _state_ops_of_empty_block, replace_paragraph_bytes

# 0.24 points per unit from the top of the page, as Chromium writes it.
PAGE = b".24 0 0 -.24 0 792 cm\n"


def _text(x: float, y: float, text: str, *, size: float = 12, kern: float = 0) -> bytes:
    """Letters placed one by one, x and y in points from the top left. kern pulls each one back."""
    out = f"BT /F1 {size / 0.24:g} Tf 1 0 0 -1 {x / 0.24:.4f} {y / 0.24:.4f} Tm "
    for ch in text:
        out += f"({ch}) Tj {stringWidth(ch, 'Helvetica', size / 0.24) - kern:.4f} 0 Td "
    return (out + "ET\n").encode()


def _pdf(streams: list[bytes], pdf: pikepdf.Pdf) -> bytes:
    page = pdf.add_blank_page(page_size=(612, 792))
    font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding)
    page.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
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
    assert _lines(done) == ["Net paid 408.00", "Total due 152.00"]
    # Same place, size and direction as if the browser had printed it.
    assert (abs(_image(done) - _image(expected)) > 90).mean() < 0.0005


def test_a_line_with_tight_letters_still_fits_after_a_same_width_change() -> None:
    source = _make(PAGE + _text(72, 100, "Total due 125.00", kern=0.4))
    assert _lines(_replace(source, "125", "152")) == ["Total due 152.00"]


def test_the_gap_under_a_heading_does_not_join_the_paragraphs_below_it() -> None:
    source = _make(
        PAGE
        + _text(72, 100, "Sample Harbor", size=18)
        + _text(72, 125, "Prepared for the owner of the business and its accountant.")
        + _text(72, 150, "This second paragraph is long enough that the browser wrapped")
        + _text(72, 164, "it onto another line.")
    )
    assert len(_lines(source)) == 3
    edited = _replace(source, "owner", "owners")
    below = slice(int(139 * 2), int(170 * 2))
    assert (_image(edited)[below] == _image(source)[below]).all()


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
    ],
    ids=["other text", "a box"],
)
def test_a_single_line_does_not_grow_over_what_is_beside_it(beside: bytes) -> None:
    source = _make(PAGE + _text(72, 100, "Total due 125.00") + beside)
    with pytest.raises(NativeEditRefusal):
        _replace(source, "125.00", "125.00 on April 15 at the latest")


def test_an_emptied_marked_block_leaves_its_colors_and_groups_behind() -> None:
    block = b"/P <</MCID 3>> BDC q 1 0 0 rg BT /F1 9 Tf 1 0 0 1 7 7 Tm 0 Tr ET .7 0 0 rg /Span BMC EMC q Q EMC"
    with pikepdf.Pdf.new() as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.make_stream(block)))
        kept = [str(operator) for _args, operator in _state_ops_of_empty_block(ops)]
    assert kept == ["q", "rg", "Tf", "Tr", "rg"]
