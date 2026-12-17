"""image_copy_targets reports the visible page size in points for direct placement.

The optional ``pageWidthPt``/``pageHeightPt`` fields let a client turn a click
on the rendered page into a point offset. They must be the visible (CropBox)
width and height in PDF points, never the pixel size of the image XObject or
of the rendered preview, and they are omitted where a move is unsupported.
"""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path

from PIL import Image
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine.image_copy import image_copy_targets

# Image pixels deliberately differ from both the placed size and the page size.
IMAGE_PX = (64, 32)


def _pdf(path: Path, *, crop=None, rotate=None, unit=None) -> None:
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(500, 400))
        pdf.add_blank_page(page_size=(500, 400))
        image = pdf.make_stream(bytes((210, 25, 25)) * (IMAGE_PX[0] * IMAGE_PX[1]))
        image[Name("/Type")] = Name("/XObject")
        image[Name("/Subtype")] = Name("/Image")
        image[Name("/Width")] = IMAGE_PX[0]
        image[Name("/Height")] = IMAGE_PX[1]
        image[Name("/ColorSpace")] = Name("/DeviceRGB")
        image[Name("/BitsPerComponent")] = 8
        page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(ImA=image))
        page.obj[Name("/Contents")] = pdf.make_stream("".join(
            f"q 100 0 0 50 {x} 250 cm /ImA Do Q\n" for x in (40, 200, 360)).encode())
        if crop is not None:
            page.obj[Name("/CropBox")] = Array(crop)
        if rotate is not None:
            page.obj[Name("/Rotate")] = rotate
        if unit is not None:
            page.obj[Name("/UserUnit")] = unit
        pdf.save(path)


def _png_size(encoded: str) -> tuple[int, int]:
    with Image.open(BytesIO(base64.b64decode(encoded))) as image:
        return image.size


@pytest.mark.parametrize("options,size,origin", [
    ({}, (500, 400), (0, 400)),
    ({"unit": 1}, (500, 400), (0, 400)),
    # Nonzero crop origin: visible size is the CropBox, not the MediaBox.
    ({"crop": [20, 30, 470, 380]}, (450, 350), (20, 380)),
])
def test_upright_default_unit_reports_visible_points(tmp_path, options, size, origin):
    source = tmp_path / "source.pdf"
    _pdf(source, **options)
    listing = image_copy_targets({"path": str(source), "pageIndex": 0, "includePageImage": True})
    assert listing["targetCount"] == 3
    width, height = listing["pageWidthPt"], listing["pageHeightPt"]
    assert type(width) in (int, float) and type(height) in (int, float)
    assert width == pytest.approx(size[0], abs=.01)
    assert height == pytest.approx(size[1], abs=.01)

    # Not the image XObject's pixel size, nor the rendered preview's.
    middle = listing["targets"][1]
    assert (middle["width"], middle["height"]) == IMAGE_PX
    assert (width, height) != pytest.approx(IMAGE_PX)
    preview = _png_size(listing["pageImage"])
    assert abs(preview[0] - width) > 1 and abs(preview[1] - height) > 1, preview
    assert preview[0] / preview[1] == pytest.approx(width / height, rel=.01)

    # The size is the frame of the normalized target rect: the middle image's
    # top-left corner is (200, 300) in user space, and its center is 250,125
    # from the top of a plain 500 by 400 page.
    left, top = origin
    rect = middle["rect"]
    assert rect[0] * width == pytest.approx(200 - left, abs=.05)
    assert rect[1] * height == pytest.approx(top - 300, abs=.05)
    assert (rect[2] - rect[0]) * width == pytest.approx(100, abs=.05)
    assert (rect[3] - rect[1]) * height == pytest.approx(50, abs=.05)
    if not options:
        center = ((rect[0] + rect[2]) / 2 * width, (rect[1] + rect[3]) / 2 * height)
        assert center == pytest.approx((250, 125), abs=.05)


def test_dimensions_follow_page_index(tmp_path):
    source = tmp_path / "source.pdf"
    _pdf(source, crop=[20, 30, 470, 380])
    second = image_copy_targets({"path": str(source), "pageIndex": 1})
    assert second["targetCount"] == 0
    assert second["pageWidthPt"] == pytest.approx(500, abs=.01)
    assert second["pageHeightPt"] == pytest.approx(400, abs=.01)


@pytest.mark.parametrize("options", [
    {"rotate": 90, "crop": [20, 20, 480, 380]},
    {"rotate": 180},
    {"rotate": 270},
    {"unit": 2},
    {"unit": 2, "crop": [20, 30, 470, 380]},
])
def test_unsupported_rotation_or_user_unit_omits_dimensions(tmp_path, options):
    source = tmp_path / "source.pdf"
    _pdf(source, **options)
    try:
        listing = image_copy_targets({"path": str(source), "pageIndex": 0})
    except ValueError:
        pytest.skip("targets cannot be listed for this page")
    assert "pageWidthPt" not in listing
    assert "pageHeightPt" not in listing
