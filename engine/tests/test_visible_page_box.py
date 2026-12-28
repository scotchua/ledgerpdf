"""Marks and page sizes follow the part of the page a viewer shows, whatever its boxes say."""

import pikepdf
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.binder import export_binder
from workpaper_engine.geometry import page_geom, visual_to_user
from workpaper_engine.probe import probe_pdf

BOXES = {
    "crop past the paper": {"/CropBox": [-40, -60, 700, 900]},
    "crop past two edges": {"/CropBox": [100, 100, 700, 900]},
    "corners swapped": {"/MediaBox": [612, 792, 0, 0]},
    "crop corners swapped": {"/CropBox": [500, 700, 50, 60]},
    "no paper size": {"/MediaBox": [0, 0, 0, 0]},
    "empty crop": {"/CropBox": [10, 10, 10, 10]},
    "odd angle": {"/Rotate": 45},
    "turned past a full circle": {"/Rotate": 450, "/CropBox": [-40, 100, 700, 900]},
}


def _source(tmp_path, boxes):
    path = tmp_path / "boxes.pdf"
    canvas = Canvas(str(path), pagesize=(612, 792))
    canvas.drawString(150, 400, "Cash")
    canvas.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for key, value in boxes.items():
            pdf.pages[0].obj[key] = pikepdf.Array(value) if isinstance(value, list) else value
        pdf.save(path)
    return path


@pytest.mark.parametrize("boxes", BOXES.values(), ids=BOXES)
def test_a_mark_lands_where_the_viewer_shows_it(tmp_path, boxes):
    path = _source(tmp_path, boxes)
    nx, ny = 0.25, 0.4
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        x, y = visual_to_user(page_geom(page.obj), nx, ny)
        page.contents_add(f"\nq 1 0 0 rg {x - 3} {y - 3} 6 6 re f Q".encode())
        pdf.save(path)
    with pdfium.PdfDocument(path) as doc:
        image = doc[0].render(scale=1).to_pil().convert("RGB")
    red = [(i % image.width, i // image.width) for i, (r, g, b) in enumerate(image.getdata()) if r > 200 and g < 80]
    assert red
    assert sum(p[0] for p in red) / len(red) / image.width == pytest.approx(nx, abs=0.01)
    assert sum(p[1] for p in red) / len(red) / image.height == pytest.approx(ny, abs=0.01)


@pytest.mark.parametrize("boxes", BOXES.values(), ids=BOXES)
def test_the_app_is_told_the_size_the_viewer_shows(tmp_path, boxes):
    path = _source(tmp_path, boxes)
    page = probe_pdf(str(path))["pages"][0]
    x0, y0, x1, y1 = page["cropbox"] or page["mediabox"]
    size = (x1 - x0, y1 - y0) if page["rotate"] % 180 == 0 else (y1 - y0, x1 - x0)
    with pdfium.PdfDocument(path) as doc:
        assert size == pytest.approx(doc[0].get_size(), abs=0.01)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("boxes", [*BOXES.values(), {"/CropBox": [700, 800, 900, 1000]}],
                         ids=[*BOXES, "crop off the paper"])
def test_a_saved_mark_stays_put_when_the_page_is_turned(tmp_path, boxes, turn):
    path, out = _source(tmp_path, boxes), tmp_path / "out.pdf"
    export_binder({"output": str(out), "sources": {"s": str(path)}, "flatten": True,
                   "pages": [{"id": "p", "source": "s", "index": 0, "rotate": turn}],
                   "annotations": [{"kind": "cross", "page": "p", "nx": 0.25, "ny": 0.4, "size": 16}]})
    page = probe_pdf(str(path))["pages"][0]
    x0, y0, x1, y1 = page["cropbox"] or page["mediabox"]
    size = (x1 - x0, y1 - y0) if (page["rotate"] + turn) % 180 == 0 else (y1 - y0, x1 - x0)
    with pdfium.PdfDocument(out) as doc:
        assert doc[0].get_size() == pytest.approx(size, abs=0.01)
        image = doc[0].render(scale=2).to_pil().convert("RGB")
    ink = [(i % image.width, i // image.width) for i, (r, g, b) in enumerate(image.getdata()) if r > g + 60]
    assert ink
    assert sum(p[0] for p in ink) / len(ink) / image.width == pytest.approx(0.25, abs=0.015)
    assert sum(p[1] for p in ink) / len(ink) / image.height == pytest.approx(0.4, abs=0.015)
