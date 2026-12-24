"""Tapes and text notes must reach the exported page whole. Synthetic data only."""
from __future__ import annotations

import json
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Array, Name

from workpaper_engine import appearance, shapes
from workpaper_engine.binder import export_binder
from workpaper_engine.geometry import page_geom, user_to_visual

LINES = [
    "1 - 0 |          |           |  ",
    "1 - 1 | Interest | 98,765.43 | +",
    "1 - T | Total    | 98,765.43 | *",
]
NOTE = ("Agreed to the prior year file, no exceptions. "
        "Recomputed the balance from the statement. Total 1,234,567.89")
SHARED = Path(__file__).parent / "fixtures" / "note-layout.json"


def _export(tmp_path, annotation, *, rotate=0, flatten=True, crop=(40, 60, 652, 852)):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(700, 900))
        page.CropBox = Array(list(crop))
        page.Rotate = rotate
        pdf.save(source)
    export_binder({
        "sources": {"s": str(source)}, "pages": [{"id": "p", "source": "s", "index": 0}],
        "annotations": [{"page": "p", **annotation}], "flatten": flatten, "output": str(output),
        **({} if flatten else {"session": {"formatVersion": 7, "pages": []}}),
    })
    return output


def _visible_text(path):
    """Only the text inside the displayed page, the way a reader sees it."""
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[0]
        with pikepdf.open(path) as pdf:
            box = [float(v) for v in pdf.pages[0].CropBox]
        text = page.get_textpage()
        shown = []
        for i in range(text.count_chars()):
            char = text.get_text_range(i, 1)
            left, bottom, right, top = text.get_charbox(i)
            if char.isspace() or (left >= box[0] - .01 and right <= box[2] + .01
                                  and bottom >= box[1] - .01 and top <= box[3] + .01):
                shown.append(char)
        return " ".join("".join(shown).split())
    finally:
        doc.close()


def _drawn_box(path):
    """The annotation's rectangle in points on the displayed page, top left first."""
    with pikepdf.open(path) as pdf:
        page = pdf.pages[0]
        geom = page_geom(page.obj)
        annot = next(a for a in page.Annots if a.Subtype != Name.Link)
        a = user_to_visual(geom, float(annot.Rect[0]), float(annot.Rect[1]))
        b = user_to_visual(geom, float(annot.Rect[2]), float(annot.Rect[3]))
        dw, dh = geom.display_size
    return (min(a[0], b[0]) * dw, min(a[1], b[1]) * dh, max(a[0], b[0]) * dw, max(a[1], b[1]) * dh, dw, dh)


def _tape(nx, ny, lines=LINES, **extra):
    return {"kind": "tape", "nx": nx, "ny": ny, "lines": lines,
            "tape": {"entries": [{"value": 98765.43, "op": "+"}], "total": 98765.43}, **extra}


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("at", [(0.99, 0.5), (0.01, 0.5), (0.5, 0.0), (0.5, 1.0), (1.0, 1.0)])
def test_a_tape_at_an_edge_is_sent_with_its_amounts(tmp_path, rotate, at):
    text = _visible_text(_export(tmp_path, _tape(*at), rotate=rotate))
    assert text.count("98,765.43") == 2
    assert "1 - T | Total" in text


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_a_tape_that_fits_keeps_its_exact_place(tmp_path, rotate):
    path = _export(tmp_path, _tape(0.4, 0.6), rotate=rotate, flatten=False)
    x0, y0, x1, y1, dw, dh = _drawn_box(path)
    w, h = appearance.tape_size(LINES)
    assert (x0, y0, x1, y1) == pytest.approx(
        (0.4 * dw - w / 2, 0.6 * dh - h / 2, 0.4 * dw + w / 2, 0.6 * dh + h / 2), abs=1e-3)


def test_the_source_link_moves_with_the_tape(tmp_path):
    tape = _tape(0.99, 0.5, source_links=[
        {"entry_index": 0, "line_index": 1, "target_page": "p", "rect_n": [.1, .1, .2, .12]}])
    path = _export(tmp_path, tape, flatten=False)
    x0, y0, x1, y1, dw, dh = _drawn_box(path)
    with pikepdf.open(path) as pdf:
        geom = page_geom(pdf.pages[0].obj)
        link = next(a for a in pdf.pages[0].Annots if a.Subtype == Name.Link)
        left, bottom = user_to_visual(geom, float(link.Rect[0]), float(link.Rect[1]))
        right, top = user_to_visual(geom, float(link.Rect[2]), float(link.Rect[3]))
    assert x0 <= left * dw < right * dw <= x1 <= dw + 1e-6
    assert y0 <= top * dh < bottom * dh <= y1


def test_a_tape_larger_than_the_page_stops_the_sent_copy_but_not_a_save(tmp_path):
    long = [LINES[0], *[LINES[1]] * 90, LINES[2]]
    with pytest.raises(ValueError, match="calculator tape on page 1 is larger than the page"):
        _export(tmp_path, _tape(0.5, 0.5, long))
    assert not (tmp_path / "out.pdf").exists()
    assert _export(tmp_path, _tape(0.5, 0.5, long), flatten=False).exists()


def _note(nx, ny, nx2, ny2, text=NOTE, **extra):
    return {"kind": "textbox", "nx": nx, "ny": ny, "nx2": nx2, "ny2": ny2, "text": text,
            "color": "red", "width": 1.5, **extra}


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("box", [
    (0.2, 0.3, 0.45, 0.33), (0.45, 0.33, 0.2, 0.3), (0.7, 0.96, 0.99, 0.99), (0.5, 0.5, 0.505, 0.52)])
def test_a_note_too_small_for_its_words_is_sent_with_every_word(tmp_path, rotate, box):
    text = _visible_text(_export(tmp_path, _note(*box), rotate=rotate))
    assert text.replace(" ", "") == NOTE.replace(" ", "")


def test_a_note_that_fits_keeps_its_exact_box(tmp_path):
    path = _export(tmp_path, _note(0.2, 0.3, 0.8, 0.5), flatten=False)
    x0, y0, x1, y1, dw, dh = _drawn_box(path)
    assert (x0, y0, x1, y1) == pytest.approx(
        (0.2 * dw - 1.5, 0.3 * dh - 1.5, 0.8 * dw + 1.5, 0.5 * dh + 1.5), abs=1e-3)


def test_a_note_larger_than_the_page_stops_the_sent_copy_but_not_a_save(tmp_path):
    note = _note(0.2, 0.2, 0.4, 0.3, "Line\n" * 80 + "Last")
    with pytest.raises(ValueError, match="text note on page 1 has more words than the page can hold"):
        _export(tmp_path, note)
    assert not (tmp_path / "out.pdf").exists()
    assert _export(tmp_path, note, flatten=False).exists()


def test_the_saved_note_keeps_the_box_the_person_drew(tmp_path):
    path = _export(tmp_path, _note(0.2, 0.3, 0.45, 0.33), flatten=False)
    with pikepdf.open(path) as pdf:
        data = json.loads(str(pdf.pages[0].Annots[0][Name("/WPT_Data")]))
    assert [data[k] for k in ("nx", "ny", "nx2", "ny2")] == [0.2, 0.3, 0.45, 0.33]


def test_the_layout_matches_the_cases_the_screen_is_tested_on():
    """app/scripts/verify-marks-on-page.ts reads the same file."""
    shared = json.loads(SHARED.read_text(encoding="utf-8"))
    assert shapes.helvetica_widths() == shared["widths"]
    for case in shared["cases"]:
        box, lines = shapes.note_layout(case["text"], *case["box"], *case["page"], )
        assert lines == case["lines"], case["name"]
        assert list(box) == pytest.approx(case["drawn"], abs=1e-9), case["name"]
