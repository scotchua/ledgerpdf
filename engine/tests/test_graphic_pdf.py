"""Pinned graphic marks in real editable and flattened PDF renders."""

from __future__ import annotations

import base64
import io
import json
import math
import shutil
import subprocess

import pikepdf
import pypdfium2
import pytest
from PIL import Image, ImageDraw
from pikepdf import Array, Name

from workpaper_engine import binder, graphic_stamps, session_store
from workpaper_engine.geometry import page_geom, user_to_visual


BACKGROUND = (240, 220, 180)
STAMP_SIZE = 60


def _asset() -> dict:
    image = Image.new("RGBA", (80, 40), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 39, 19), fill=(230, 30, 20, 255))
    draw.rectangle((40, 0, 79, 19), fill=(20, 210, 35, 255))
    draw.rectangle((0, 20, 39, 39), fill=(20, 30, 230, 128))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return graphic_stamps.canonicalize_stamp({"pngBase64": base64.b64encode(output.getvalue()).decode()})


def _source(path) -> None:
    with pikepdf.new() as pdf:
        for rotate in (0, 90, 180, 270):
            page = pdf.add_blank_page(page_size=(700, 900))
            page.CropBox = Array([50, 60, 650, 840])
            page.Rotate = rotate
            page.contents_add(b"q 0.9412 0.8627 0.7059 rg 0 0 700 900 re f Q")
        pdf.save(path)


def _spec(source, output, asset, *, flatten: bool) -> dict:
    pages = [{"id": f"p{i}", "source": "a", "index": i} for i in range(4)]
    marks = []
    for i in range(4):
        for j, nx in enumerate((0.5, 0.2)):
            marks.append({"kind": "graphic", "page": f"p{i}", "nx": nx, "ny": 0.5 if j == 0 else 0.2,
                          "size": STAMP_SIZE, "assetId": asset["id"], "text": "RC", "meaning": "Receipt checked",
                          "by": "agent" if j == 0 else "human", "author": "QA",
                          "sourcePath": "/private/original-secret-stamp.png"})
    return {"sources": {"a": str(source)}, "pages": pages, "annotations": marks,
            "graphicAssets": {asset["id"]: asset}, "flatten": flatten,
            **({} if flatten else {"session": {"formatVersion": 9, "pages": pages,
                "marks": [{k: v for k, v in m.items() if k != "sourcePath"} for m in marks],
                "graphicAssets": {asset["id"]: asset}}}), "output": str(output)}


def _visual_box(geom, rect):
    a = user_to_visual(geom, float(rect[0]), float(rect[1]))
    b = user_to_visual(geom, float(rect[2]), float(rect[3]))
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])


def _assert_color(actual, expected, tolerance=15):
    assert all(abs(int(a) - int(e)) <= tolerance for a, e in zip(actual[:3], expected)), (actual, expected)


def _check_pixels(image: Image.Image, visual_size: tuple[float, float]) -> None:
    sx, sy = image.width / visual_size[0], image.height / visual_size[1]
    # The central stamp's longest side is 60 points; the native 2:1 aspect
    # makes its displayed box 60 x 30 points for every /Rotate.
    def sample(fx, fy):
        x = round(image.width * .5 + (fx - .5) * STAMP_SIZE * sx)
        y = round(image.height * .5 + (fy - .5) * STAMP_SIZE / 2 * sy)
        return image.getpixel((x, y))
    _assert_color(sample(.25, .25), (230, 30, 20))
    _assert_color(sample(.75, .25), (20, 210, 35))
    _assert_color(sample(.25, .75), (130, 125, 205), tolerance=22)
    _assert_color(sample(.75, .75), BACKGROUND, tolerance=12)
    # The central mark was agent-placed; its neutral outline is drawn over
    # the image rather than hidden beneath opaque red/green pixels.
    left = round(image.width * .5 - STAMP_SIZE / 2 * sx)
    right = round(image.width * .5 + STAMP_SIZE / 2 * sx)
    top = round(image.height * .5 - STAMP_SIZE / 4 * sy)
    bottom = round(image.height * .5 + STAMP_SIZE / 4 * sy)
    outline = 0
    for x in range(left, right):
        for y in (top + 1, top + 2, bottom - 2, bottom - 1):
            r, g, b = image.getpixel((x, y))[:3]
            if 85 <= r <= 150 and abs(r - g) < 18 and abs(g - b) < 18:
                outline += 1
    assert outline > 0, "agent outline is not visible over the graphic"


@pytest.mark.parametrize("flatten", [False, True])
def test_graphic_mark_reuses_rgb_and_mask_and_renders_all_rotations(tmp_path, flatten):
    source, output = tmp_path / "source.pdf", tmp_path / "binder.pdf"
    _source(source)
    asset = _asset()
    spec = _spec(source, output, asset, flatten=flatten)
    binder.export_binder(spec)

    image_refs, mask_refs = set(), set()
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 4
        for index, page in enumerate(pdf.pages):
            geom = page_geom(page.obj)
            assert geom.rotate == index * 90
            if flatten:
                assert not any(a.Subtype == Name.Stamp for a in page.get(Name.Annots, []))
                forms = [form for form in page.Resources.XObject.values() if form.Subtype == Name.Form]
            else:
                stamps = [a for a in page.Annots if a.Subtype == Name.Stamp]
                assert len(stamps) == 2
                forms = [a.AP.N for a in stamps]
                rect = _visual_box(geom, stamps[0].Rect)
                assert ((rect[2] - rect[0]) * geom.display_size[0],
                        (rect[3] - rect[1]) * geom.display_size[1]) == pytest.approx((60, 30))
                assert str(stamps[0].Contents) == "RC — Receipt checked"
                assert str(stamps[0].T) == "QA (AI)"
                data = str(stamps[0][Name("/WPT_Data")])
                assert json.loads(data)["assetId"] == asset["id"]
                assert asset["pngBase64"] not in data and "sourcePath" not in data
            assert len(forms) == 2
            for form in forms:
                image = form.Resources.XObject[Name("/Im0")]
                assert image.Subtype == Name.Image and image.ColorSpace == Name.DeviceRGB
                assert image.Width == 80 and image.Height == 40
                assert image.SMask.ColorSpace == Name.DeviceGray
                image_refs.add(image.objgen)
                mask_refs.add(image.SMask.objgen)
            # The central mark is agent-created; its visible outline follows
            # the image paint, including in a flat recipient copy.
            outlined = [form.read_bytes() for form in forms if b" RG " in form.read_bytes()]
            assert len(outlined) == 1
            assert outlined[0].index(b"/Im0 Do") < outlined[0].index(b" RG ")
        assert len(image_refs) == len(mask_refs) == 1
        recovered = session_store.read_session(pdf)
        assert recovered["found"] is (not flatten)
        if flatten:
            assert recovered["flattened"] is True

    pdfium = pypdfium2.PdfDocument(str(output))
    for index, page in enumerate(pdfium):
        with pikepdf.open(output) as pdf:
            size = page_geom(pdf.pages[index].obj).display_size
        _check_pixels(page.render(scale=2).to_pil().convert("RGB"), size)
    # The Windows verification runner ships PDFium. macOS and Linux CI also
    # install Poppler and check the same pixels in that independent renderer.
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        return
    prefix = tmp_path / "poppler"
    subprocess.run([pdftoppm, "-cropbox", "-png", "-r", "144", str(output), str(prefix)], check=True,
                   stdout=subprocess.DEVNULL)
    with pikepdf.open(output) as pdf:
        sizes = [page_geom(page.obj).display_size for page in pdf.pages]
    for index, size in enumerate(sizes, 1):
        with Image.open(tmp_path / f"poppler-{index}.png") as rendered:
            _check_pixels(rendered.convert("RGB"), size)


def test_graphic_mark_refuses_missing_or_tampered_asset_and_label(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    output = tmp_path / "refused.pdf"
    asset = _asset()
    spec = _spec(source, output, asset, flatten=False)
    spec["graphicAssets"] = {}
    with pytest.raises(ValueError, match="unavailable asset"):
        binder.export_binder(spec)
    assert not output.exists()
    spec["graphicAssets"] = {asset["id"]: {**asset, "width": 81}}
    with pytest.raises(ValueError, match="does not match"):
        binder.export_binder(spec)
    assert not output.exists()
    spec["graphicAssets"] = {asset["id"]: asset}
    spec["annotations"][0]["meaning"] = ""
    with pytest.raises(ValueError, match="label and meaning"):
        binder.export_binder(spec)
    assert not output.exists()
    spec["annotations"][0]["meaning"] = "Receipt checked"
    spec["annotations"][0]["size"] = 100
    with pytest.raises(ValueError, match="invalid graphic mark size"):
        binder.export_binder(spec)
    assert not output.exists()
    spec["annotations"][0]["size"] = STAMP_SIZE
    spec["annotations"][0]["nx"] = -0.1
    with pytest.raises(ValueError, match="invalid graphic mark position"):
        binder.export_binder(spec)
    assert not output.exists()


def test_opaque_graphic_has_no_unneeded_soft_mask(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "opaque.pdf"
    _source(source)
    pixels = Image.new("RGBA", (60, 30), (35, 120, 210, 255))
    encoded = io.BytesIO()
    pixels.save(encoded, format="PNG")
    asset = graphic_stamps.canonicalize_stamp({"pngBase64": base64.b64encode(encoded.getvalue()).decode()})
    spec = _spec(source, output, asset, flatten=False)
    spec["annotations"] = spec["annotations"][:1]
    spec["session"]["marks"] = spec["session"]["marks"][:1]
    binder.export_binder(spec)
    with pikepdf.open(output) as pdf:
        image = pdf.pages[0].Annots[0].AP.N.Resources.XObject[Name("/Im0")]
        assert image.ColorSpace == Name.DeviceRGB
        assert Name.SMask not in image
