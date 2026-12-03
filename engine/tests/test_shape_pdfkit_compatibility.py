"""Generated shape APs and native annotation geometry in independent readers."""

from __future__ import annotations

import platform
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image
from pikepdf import Array, Name
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.binder import export_binder
from workpaper_engine.geometry import page_geom, visual_to_user


COLORS = {
    "rect": (0.10, 0.33, 0.60),
    "ellipse": (0.13, 0.55, 0.13),
    "arrow": (0.85, 0.45, 0.10),
    "line": (0.72, 0.15, 0.15),
}
SPECS = [
    {"kind": "rect", "nx": .16, "ny": .18, "nx2": .28, "ny2": .29, "color": "blue", "width": 3},
    {"kind": "ellipse", "nx": .39, "ny": .18, "nx2": .51, "ny2": .29, "color": "green", "width": 3},
    {"kind": "arrow", "nx": .61, "ny": .18, "nx2": .74, "ny2": .29, "color": "orange", "width": 3},
    {"kind": "line", "nx": .88, "ny": .18, "nx2": .80, "ny2": .29, "color": "red", "width": 3},
]


def _source(path: Path, rotation: int) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.pages[0].CropBox = Array([50, 100, 500, 700])
        pdf.pages[0].Rotate = rotation
        adjusted = path.with_name("adjusted.pdf")
        pdf.save(adjusted)
    adjusted.replace(path)


def _export(path: Path, source: Path, specs: list[dict]) -> None:
    export_binder({
        "sources": {"s": str(source)},
        "pages": [{"id": "p", "source": "s", "index": 0}],
        "annotations": [{"page": "p", "author": "Synthetic", **s} for s in specs],
        "bookmarks": [], "links": [], "flatten": False, "output": str(path),
    })


def _annots(pdf: pikepdf.Pdf) -> dict[str, pikepdf.Object]:
    return {str(a[Name("/WPT_Kind")]): a for a in pdf.pages[0].Annots}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("reverse", [False, True])
def test_shape_structure_and_true_ordered_line_endpoints(tmp_path, rotation, reverse):
    source, output = tmp_path / "source.pdf", tmp_path / "shapes.pdf"
    _source(source, rotation)
    specs = [{**s, **({"nx": s["nx2"], "ny": s["ny2"],
                       "nx2": s["nx"], "ny2": s["ny"]} if reverse else {})}
             for s in SPECS]
    specs += [
        {"kind": "highlight", "nx": .15, "ny": .55, "nx2": .27, "ny2": .62},
        {"kind": "textbox", "nx": .39, "ny": .55, "nx2": .61, "ny2": .65,
         "text": "Synthetic", "by": "agent"},
    ]
    _export(output, source, specs)
    with pikepdf.open(output) as pdf:
        annots = _annots(pdf)
        assert set(annots) == {s["kind"] for s in specs}
        assert annots["rect"].Subtype == Name.Square
        assert annots["ellipse"].Subtype == Name.Circle
        assert annots["arrow"].Subtype == annots["line"].Subtype == Name.Line
        geom = page_geom(pdf.pages[0].obj)
        for spec in specs:
            annot = annots[spec["kind"]]
            form = annot.AP.N
            assert Name("/Resources") in form
            if spec["kind"] == "highlight":
                assert Name("/ExtGState") in form.Resources
            if spec["kind"] == "textbox":
                assert Name("/Font") in form.Resources
                # The neutral agent outline and the chosen red textbox border
                # are separate stroke-color operators in the decoded AP.
                strokes = [tuple(float(v) for v in match.groups()) for match in
                           re.finditer(rb"(?<!\S)([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+RG\b",
                                       form.read_bytes())]
                assert strokes == [(0.45, 0.45, 0.47), (0.72, 0.15, 0.15)]
            if spec["kind"] in ("line", "arrow"):
                start = visual_to_user(geom, spec["nx"], spec["ny"])
                end = visual_to_user(geom, spec["nx2"], spec["ny2"])
                assert [float(v) for v in annot.L] == pytest.approx([*start, *end])
                if rotation == 90 and spec["kind"] == "arrow":
                    # Independent example: CropBox [50,100,500,700] and 90°
                    # map displayed (.61,.18)->(131,466) and
                    # (.74,.29)->(180.5,544) in PDF user coordinates.
                    expected = ([180.5, 544, 131, 466] if reverse else
                                [131, 466, 180.5, 544])
                    assert [float(v) for v in annot.L] == pytest.approx(expected)
                x0, y0, x1, y1 = map(float, annot.Rect)
                assert all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in (start, end))
                assert Name("/LE") not in annot  # the AP paints the arrowhead once
            else:
                assert Name("/L") not in annot


def _pdfium(path: Path) -> np.ndarray:
    with pdfium.PdfDocument(str(path)) as pdf:
        return np.asarray(pdf[0].render(scale=1.6, draw_annots=True).to_pil().convert("RGB")).copy()


def _poppler(path: Path, stem: Path) -> np.ndarray:
    if not shutil.which("pdftoppm"):
        pytest.skip("Poppler is unavailable")
    subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-singlefile", "-cropbox",
                    "-r", "115.2", "-png", str(path), str(stem)],
                   check=True, capture_output=True)
    with Image.open(str(stem) + ".png") as image:
        return np.asarray(image.convert("RGB")).copy()


def _pdfkit(path: Path) -> np.ndarray:
    if platform.system() != "Darwin":
        pytest.skip("PDFKit is macOS-only")
    from Foundation import NSURL
    from Quartz import (PDFDocument, kPDFDisplayBoxCropBox, CGBitmapContextCreate,
                        CGBitmapContextGetData, CGColorSpaceCreateDeviceRGB,
                        kCGImageAlphaPremultipliedLast, CGContextFillRect,
                        CGContextScaleCTM, CGContextSetRGBFillColor, CGRectMake)
    doc = PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(str(path)))
    assert doc is not None
    page = doc.pageAtIndex_(0)
    w, h = page.boundsForBox_(kPDFDisplayBoxCropBox)[1]
    if page.rotation() % 180 == 90:
        w, h = h, w
    w, h = round(w * 1.6), round(h * 1.6)
    context = CGBitmapContextCreate(None, w, h, 8, w * 4,
                                    CGColorSpaceCreateDeviceRGB(),
                                    kCGImageAlphaPremultipliedLast)
    CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    CGContextFillRect(context, CGRectMake(0, 0, w, h))
    CGContextScaleCTM(context, 1.6, 1.6)
    page.drawWithBox_toContext_(kPDFDisplayBoxCropBox, context)
    return np.asarray(Image.frombytes("RGBA", (w, h),
        CGBitmapContextGetData(context).as_buffer(w * h * 4)).convert("RGB")).copy()


@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("renderer", [_pdfkit, _pdfium, _poppler])
def test_shape_colors_and_positions_in_independent_readers(tmp_path, rotation, renderer):
    source, base, marked = (tmp_path / name for name in
                            ("source.pdf", "baseline.pdf", "marked.pdf"))
    _source(source, rotation)
    _export(base, source, [])
    _export(marked, source, SPECS)
    if renderer is _poppler:
        blank, ink = renderer(base, tmp_path / "base-render"), renderer(marked, tmp_path / "marked-render")
    else:
        blank, ink = renderer(base), renderer(marked)
    assert blank.shape == ink.shape
    height, width = ink.shape[:2]
    changed = np.max(np.abs(ink.astype(int) - blank.astype(int)), axis=2) > 30
    assert changed.sum() > 500
    for spec in SPECS:
        color = np.asarray(COLORS[spec["kind"]]) * 255
        matching = np.all(np.abs(ink.astype(int) - color) < 14, axis=2) & changed
        ys, xs = np.nonzero(matching)
        assert len(xs) > 35, (renderer.__name__, rotation, spec["kind"], len(xs))
        cx, cy = xs.mean() / width, ys.mean() / height
        target_x = (spec["nx"] + spec["nx2"]) / 2
        target_y = (spec["ny"] + spec["ny2"]) / 2
        assert abs(cx - target_x) < .055, (renderer.__name__, rotation, spec["kind"], cx, target_x)
        assert abs(cy - target_y) < .055, (renderer.__name__, rotation, spec["kind"], cy, target_y)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("renderer", [_pdfium, _pdfkit])
def test_arrowhead_ink_follows_actual_drag_end(tmp_path, rotation, reverse, renderer):
    source = tmp_path / "source.pdf"
    _source(source, rotation)
    arrow = next(s for s in SPECS if s["kind"] == "arrow").copy()
    if reverse:
        arrow["nx"], arrow["nx2"] = arrow["nx2"], arrow["nx"]
        arrow["ny"], arrow["ny2"] = arrow["ny2"], arrow["ny"]
    line = {**arrow, "kind": "line"}
    arrow_pdf, line_pdf = tmp_path / "arrow.pdf", tmp_path / "line.pdf"
    _export(arrow_pdf, source, [arrow])
    _export(line_pdf, source, [line])
    arrow_image, line_image = renderer(arrow_pdf), renderer(line_pdf)
    target = np.asarray(COLORS["arrow"]) * 255
    arrow_mask = np.all(np.abs(arrow_image.astype(int) - target) < 14, axis=2)
    line_mask = np.all(np.abs(line_image.astype(int) - target) < 14, axis=2)
    extra = arrow_mask & ~line_mask
    ys, xs = np.nonzero(extra)
    assert len(xs) > 15, (renderer.__name__, rotation, reverse)
    height, width = extra.shape
    assert abs(xs.mean() / width - arrow["nx2"]) < .025, (renderer.__name__, rotation, reverse)
    assert abs(ys.mean() / height - arrow["ny2"]) < .025, (renderer.__name__, rotation, reverse)


def test_existing_source_annotation_is_not_rewritten(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "binder.pdf"
    _source(source, 0)
    with pikepdf.open(source) as pdf:
        legacy_ap = pdf.make_stream(b"q 0.1 0.3 0.6 RG 3 w 2 2 m 28 28 l S Q")
        legacy_ap.Type = Name.XObject
        legacy_ap.Subtype = Name.Form
        legacy_ap.BBox = Array([0, 0, 30, 30])
        legacy = pdf.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Line, Rect=Array([100, 500, 130, 530]),
            AP=pikepdf.Dictionary(N=legacy_ap), F=4,
        ))
        pdf.pages[0].Annots = Array([legacy])
        amended = tmp_path / "amended.pdf"
        pdf.save(amended)
    amended.replace(source)
    _export(output, source, [])
    with pikepdf.open(output) as pdf:
        annot = pdf.pages[0].Annots[0]
        assert annot.Subtype == Name.Line
        assert Name("/L") not in annot
        assert Name("/Resources") not in annot.AP.N
        assert annot.AP.N.read_bytes() == b"q 0.1 0.3 0.6 RG 3 w 2 2 m 28 28 l S Q"
