"""Synthetic, independent checks for the one-rectangle image-only redaction copy."""
from __future__ import annotations

from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import subprocess

import numpy as np
import pikepdf
from pikepdf import Dictionary, Name
import pypdfium2 as pdfium
from PIL import Image
import pytest
from reportlab.pdfgen.canvas import Canvas

import workpaper_engine.redaction_copy as redaction_module
from workpaper_engine.cli import handle
from workpaper_engine.page_labels import write_page_labels
from workpaper_engine.redaction_copy import (
    RedactionRefusal, redaction_copy_apply, redaction_copy_info, redaction_copy_preview,
)

RECT = [.431, .181, .611, .701]


def _fixture(path: Path):
    canvas = Canvas(str(path), pagesize=(300, 220), invariant=1)
    canvas.setFont("Helvetica", 10)
    canvas.drawString(80, 100, "SECRET 123-45-6789")
    canvas.setFillColorRGB(0, .35, .8)
    canvas.rect(225, 145, 25, 20, fill=1)
    canvas.showPage()
    canvas.drawString(60, 80, "Unchanged page two")
    canvas.showPage()
    canvas.drawString(90, 100, "Unchanged page three")
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.pages[0].CropBox = [20, 30, 280, 180]
        pdf.pages[0].Rotate = 90
        pdf.pages[2].CropBox = [40, 30, 260, 190]
        pdf.pages[2].Rotate = 270
        pdf.docinfo.Title = "Sensitive source title"
        write_page_labels(pdf, ["Rotated secret", "Control", "Control"])
        pdf.save(str(path) + ".new")
    Path(str(path) + ".new").replace(path)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.pdf"
    _fixture(path)
    return path


def _render(path, index):
    with pdfium.PdfDocument(str(path)) as document:
        page = document[index]
        try:
            bitmap = page.render(scale=2, draw_annots=True, may_draw_forms=False,
                                 fill_color=(255, 255, 255, 255), optimize_mode=None,
                                 no_smoothtext=False, no_smoothimage=False,
                                 no_smoothpath=False)
            try:
                return np.asarray(bitmap.to_pil().convert("RGB")).copy()
            finally:
                bitmap.close()
        finally:
            page.close()


def _operation(source, rect=RECT, images=False):
    info = redaction_copy_info({"path": str(source)})
    command = {"path": str(source), "source_sha256": info["source_sha256"],
               "page_index": 0, "rect": rect, "include_images": images}
    preview = redaction_copy_preview(command)
    return info, command, preview


def test_rotated_crop_one_mask_and_image_only_output(source, tmp_path):
    original = source.read_bytes()
    info = redaction_copy_info({"path": str(source)})
    assert info == {"source_sha256": sha256(original).hexdigest(), "page_count": 3,
                    "labels": ["Rotated secret", "Control", "Control"], "raster_dpi": 144}
    pinned = redaction_copy_info({"path": str(source), "source_sha256": info["source_sha256"],
                                  "page_index": 0, "include_images": True})
    assert pinned["page_index"] == 0 and pinned["label"] == "Rotated secret"
    assert (pinned["width_pixels"], pinned["height_pixels"]) == (300, 520)
    assert Image.open(BytesIO(b64decode(pinned["before_png"]))).size == (300, 520)
    _, command, preview = _operation(source, images=True)
    assert preview["page_count"] == 3 and preview["label"] == "Rotated secret"
    assert preview["width_pixels"] == 300 and preview["height_pixels"] == 520
    expected_mask = [math.floor(RECT[0] * 300), math.floor(RECT[1] * 520),
                     math.ceil(RECT[2] * 300), math.ceil(RECT[3] * 520)]
    assert preview["mask_pixels"] == expected_mask
    assert preview["raster_dpi"] == 144
    before = Image.open(BytesIO(b64decode(preview["before_png"]))).convert("RGB")
    after = Image.open(BytesIO(b64decode(preview["after_png"]))).convert("RGB")
    assert before.size == after.size == (300, 520)
    original_view = _render(source, 0)
    assert np.array_equal(np.asarray(before), original_view)
    expected = original_view.copy()
    l, t, r, b = expected_mask
    expected[t:b, l:r, :] = 0
    assert np.array_equal(np.asarray(after), expected)

    output = tmp_path / "fresh-redacted.pdf"
    saved = redaction_copy_apply({**command, "preview_id": preview["preview_id"],
                                 "output_path": str(output)})
    assert source.read_bytes() == original
    assert saved["preview_id"] == preview["preview_id"]
    assert saved["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert "before_png" not in saved and "after_png" not in saved
    assert not output.read_bytes().startswith(original)
    assert b"SECRET 123-45-6789" not in output.read_bytes()
    assert b"Sensitive source title" not in output.read_bytes()
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 3
        assert set(pdf.Root.keys()) == {"/Type", "/Pages"}
        assert "/Info" not in pdf.trailer
        assert "/PageLabels" not in pdf.Root and "/Names" not in pdf.Root
        assert "/Outlines" not in pdf.Root and "/AcroForm" not in pdf.Root
        for index, page in enumerate(pdf.pages):
            assert set(page.obj.keys()) == {"/Type", "/Parent", "/MediaBox", "/Resources", "/Contents"}
            assert "/Annots" not in page.obj and "/Rotate" not in page.obj
            assert set(page.obj.Resources.keys()) == {"/XObject"}
            assert set(page.obj.Resources.XObject.keys()) == {"/Im0"}
            image = page.obj.Resources.XObject.Im0
            assert image.Subtype == Name.Image and image.ColorSpace == Name.DeviceRGB
            assert image.BitsPerComponent == 8
            decoded = np.frombuffer(image.read_bytes(), dtype=np.uint8).reshape(
                int(image.Height), int(image.Width), 3)
            assert np.array_equal(decoded, expected if index == 0 else _render(source, index))
            assert np.array_equal(_render(output, index), decoded)
            if index == 0:
                assert not decoded[t:b, l:r, :].any()
    text = subprocess.run(["pdftotext", str(output), "-"], capture_output=True,
                          check=True, text=True).stdout
    assert not text.strip()
    # Poppler is independent of PDFium and must show the same solid mask.
    prefix = tmp_path / "poppler-redacted"
    subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-r", "144", "-singlefile",
                    "-png", str(output), str(prefix)], check=True, capture_output=True)
    poppler = np.asarray(Image.open(str(prefix) + ".png").convert("RGB"))
    assert not poppler[t+3:b-3, l+3:r-3, :].any()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_fractional_rotated_crop_retains_every_rendered_pixel(source, tmp_path, rotation):
    with pikepdf.open(source) as pdf:
        pdf.pages[0].CropBox = [20.15, 30.35, 279.8, 180.1]
        pdf.pages[0].Rotate = rotation
        pdf.save(str(source) + ".new")
    Path(str(source) + ".new").replace(source)
    _, command, preview = _operation(source)
    output = tmp_path / "fractional-redacted.pdf"
    redaction_copy_apply({**command, "preview_id": preview["preview_id"], "output_path": str(output)})
    expected = _render(source, 0)
    left, top, right, bottom = preview["mask_pixels"]
    expected[top:bottom, left:right] = 0
    assert np.array_equal(_render(output, 0), expected)
    with pikepdf.open(output) as pdf:
        width, height = (float(n) for n in pdf.pages[0].MediaBox[2:])
        physical = (149.75, 259.65) if rotation % 180 else (259.65, 149.75)
        assert (width, height) == pytest.approx(physical, abs=0.001)


def test_visible_stamp_becomes_pixels_without_its_private_comment(source, tmp_path):
    with pikepdf.open(source) as pdf:
        appearance = pdf.make_stream(b"0 1 0 rg 0 0 20 20 re f")
        appearance.Type, appearance.Subtype = Name.XObject, Name.Form
        appearance.BBox = [0, 0, 20, 20]
        page = pdf.pages[1].obj
        stamp = Dictionary(Type=Name.Annot, Subtype=Name.Stamp, Rect=[40, 40, 60, 60],
                           Contents="private stamp comment", F=4, AP=Dictionary(N=appearance))
        page.Annots = [pdf.make_indirect(stamp)]
        pdf.save(str(source) + ".new")
    Path(str(source) + ".new").replace(source)
    _, command, preview = _operation(source)
    output = tmp_path / "flattened-stamp.pdf"
    redaction_copy_apply({**command, "preview_id": preview["preview_id"], "output_path": str(output)})
    reference = _render(source, 1)
    assert np.all(reference[340, 100] == [0, 255, 0])
    assert np.array_equal(_render(output, 1), reference)
    with pikepdf.open(output) as pdf:
        assert "/Annots" not in pdf.pages[1].obj
    assert b"private stamp comment" not in output.read_bytes()


def test_stale_preview_source_and_existing_output_fail_closed(source, tmp_path):
    _, command, preview = _operation(source)
    output = tmp_path / "never.pdf"
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        redaction_copy_apply({**command, "rect": [.2, .2, .4, .4],
                              "preview_id": preview["preview_id"], "output_path": str(output)})
    assert not output.exists()
    sentinel = tmp_path / "existing.pdf"
    sentinel.write_bytes(b"untouched")
    with pytest.raises(RedactionRefusal, match="REDACTION_OUTPUT_EXISTS"):
        redaction_copy_apply({**command, "preview_id": preview["preview_id"],
                              "output_path": str(sentinel)})
    assert sentinel.read_bytes() == b"untouched"
    source.write_bytes(source.read_bytes() + b" ")
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        redaction_copy_apply({**command, "preview_id": preview["preview_id"],
                              "output_path": str(output)})
    assert not output.exists()


def test_source_change_during_generation_refuses_publication(source, tmp_path, monkeypatch):
    _, command, preview = _operation(source)
    actual_publish = redaction_module.publish_new_pdf

    def changed_before_publish(path, data, *, before_publish):
        source.write_bytes(source.read_bytes() + b" ")
        return actual_publish(path, data, before_publish=before_publish)

    monkeypatch.setattr(redaction_module, "publish_new_pdf", changed_before_publish)
    output = tmp_path / "never-published.pdf"
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        redaction_copy_apply({**command, "preview_id": preview["preview_id"],
                              "output_path": str(output)})
    assert not output.exists()
    assert not list(tmp_path.glob(".ledgerpdf-edit-*"))


def test_renderer_drift_invalidates_preview_id(source, tmp_path, monkeypatch):
    _, command, preview = _operation(source)
    actual_render = redaction_module._render
    altered = False

    def drifted(document, index, size):
        nonlocal altered
        image = actual_render(document, index, size)
        if not altered and index == 1:
            image.putpixel((0, 0), (1, 2, 3))
            altered = True
        return image

    monkeypatch.setattr(redaction_module, "_render", drifted)
    output = tmp_path / "never-published.pdf"
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        redaction_copy_apply({**command, "preview_id": preview["preview_id"],
                              "output_path": str(output)})
    assert not output.exists()


@pytest.mark.parametrize("rect", [[0, 0, 0, .1], [0, 0, 1.1, 1], [math.nan, 0, 1, 1],
                                  [0, .7, .4, .2], [False, 0, 1, 1], "all"])
def test_invalid_rectangle_refuses_without_output(source, tmp_path, rect):
    info = redaction_copy_info({"path": str(source)})
    with pytest.raises(RedactionRefusal, match="REDACTION_INVALID_RECT"):
        redaction_copy_preview({"path": str(source), "source_sha256": info["source_sha256"],
                                "page_index": 0, "rect": rect})
    assert not (tmp_path / "redacted.pdf").exists()


@pytest.mark.parametrize("change", [
    lambda pdf: pdf.Root.__setitem__(Name("/WPT_Review"), Dictionary()),
    lambda pdf: pdf.Root.__setitem__(Name("/WPT_EditCopy"), Dictionary()),
    lambda pdf: pdf.Root.__setitem__(Name.AcroForm, Dictionary(Fields=[])),
    lambda pdf: pdf.pages[0].obj.__setitem__(Name.Annots, [Dictionary(Subtype=Name.Link)]),
    lambda pdf: pdf.pages[0].obj.__setitem__(Name.Annots, [Dictionary(Subtype=Name.Text)]),
])
def test_private_edit_interactive_sources_refuse_at_info(source, change):
    with pikepdf.open(source) as pdf:
        change(pdf)
        pdf.save(str(source) + ".new")
    Path(str(source) + ".new").replace(source)
    with pytest.raises(RedactionRefusal, match="REDACTION_UNSUPPORTED_PDF"):
        redaction_copy_info({"path": str(source)})


def test_page_and_total_bounds_refuse_before_preview(tmp_path):
    path = tmp_path / "too-many.pdf"
    canvas = Canvas(str(path), pagesize=(72, 72), invariant=1)
    for _ in range(31):
        canvas.drawString(10, 50, "x")
        canvas.showPage()
    canvas.save()
    with pytest.raises(RedactionRefusal, match="REDACTION_UNSUPPORTED_PDF"):
        redaction_copy_info({"path": str(path)})
    large = tmp_path / "huge.pdf"
    canvas = Canvas(str(large), pagesize=(1800, 1800), invariant=1)
    canvas.drawString(50, 50, "x")
    canvas.save()
    with pytest.raises(RedactionRefusal, match="REDACTION_UNSUPPORTED_PDF"):
        redaction_copy_info({"path": str(large)})
    aggregate = tmp_path / "too-many-pixels.pdf"
    canvas = Canvas(str(aggregate), pagesize=(1000, 1000), invariant=1)
    for _ in range(17):  # 17 × 4 million pixels exceeds the 64 million cap.
        canvas.drawString(10, 20, "x")
        canvas.showPage()
    canvas.save()
    with pytest.raises(RedactionRefusal, match="REDACTION_UNSUPPORTED_PDF"):
        redaction_copy_info({"path": str(aggregate)})


def test_cli_dispatch_keeps_images_opt_in(source):
    info = handle({"cmd": "redaction_copy_info", "path": str(source)})
    assert info["ok"] and "before_png" not in info["result"]
    pinned = handle({"cmd": "redaction_copy_info", "path": str(source),
                     "source_sha256": info["result"]["source_sha256"],
                     "page_index": 0, "include_images": True})
    assert pinned["ok"] and "before_png" in pinned["result"]
