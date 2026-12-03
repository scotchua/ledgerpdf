"""Reviewed multi-page, image-only redaction with exact per-page receipts."""
from __future__ import annotations

from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess

import numpy as np
import pikepdf
import pypdfium2 as pdfium
from PIL import Image
import pytest
from reportlab.pdfgen.canvas import Canvas

import workpaper_engine.redaction_copy as module
from workpaper_engine.cli import handle
from workpaper_engine.redaction_copy import (
    RedactionRefusal, redaction_batch_apply, redaction_batch_preview,
    redaction_copy_info,
)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.pdf"
    canvas = Canvas(str(path), pagesize=(300, 220), invariant=1)
    for index in range(3):
        canvas.setFont("Helvetica", 12)
        canvas.drawString(60, 120, f"Private line {index}: 123-45-6789")
        canvas.setFillColorRGB(.2, .4, .9)
        canvas.rect(230, 155, 20, 20, fill=1, stroke=0)
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.pages[0].CropBox = [20, 30, 280, 180]
        pdf.pages[0].Rotate = 90
        pdf.pages[1].Rotate = 270
        pdf.docinfo.Title = "Sensitive source title"
        pdf.save(str(path) + ".new")
    Path(str(path) + ".new").replace(path)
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


def _plan(source, areas=None):
    info = redaction_copy_info({"path": str(source)})
    return {"path": str(source), "source_sha256": info["source_sha256"],
            "areas": areas or [
                {"page_index": 0, "rect": [.2, .2, .55, .6]},
                {"page_index": 0, "rect": [.4, .4, .7, .7]},
                {"page_index": 1, "rect": [.15, .35, .6, .8]},
            ]}


def _previews(plan):
    return [redaction_batch_preview({**plan, "page_index": index,
                                     "include_images": True}) for index in (0, 1)]


def _apply(source, output, plan=None, previews=None):
    plan = plan or _plan(source)
    previews = previews or _previews(plan)
    return redaction_batch_apply({**plan, "batch_id": previews[0]["batch_id"],
        "reviewed_pages": [{"page_index": item["page_index"],
                            "page_preview_id": item["page_preview_id"]}
                           for item in reversed(previews)],
        "output_path": str(output)})


def test_overlapping_same_page_and_multi_page_exact_pixels(source, tmp_path):
    original = source.read_bytes()
    plan = _plan(source)
    previews = _previews(plan)
    assert previews[0]["batch_id"] == previews[1]["batch_id"]
    assert previews[0]["page_preview_id"] != previews[1]["page_preview_id"]
    assert [item["page_index"] for item in previews[0]["areas"]] == [0, 0, 1]
    assert "before_png" in previews[0] and "after_png" in previews[0]
    before = np.asarray(Image.open(BytesIO(b64decode(previews[0]["before_png"]))).convert("RGB"))
    after = np.asarray(Image.open(BytesIO(b64decode(previews[0]["after_png"]))).convert("RGB"))
    expected = before.copy()
    for area in previews[0]["areas"][:2]:
        l, t, r, b = area["mask_pixels"]
        expected[t:b, l:r] = 0
    assert np.array_equal(after, expected)
    # Scalar preview omits images while retaining the exact same receipt.
    scalar = redaction_batch_preview({**plan, "page_index": 0})
    assert scalar["page_preview_id"] == previews[0]["page_preview_id"]
    assert "before_png" not in scalar and "after_png" not in scalar
    output = tmp_path / "batch.pdf"
    saved = _apply(source, output, plan, previews)
    assert source.read_bytes() == original
    assert saved["batch_id"] == previews[0]["batch_id"]
    assert saved["areas"] == previews[0]["areas"]
    assert saved["verified_pages"] == [
        {"page_index": item["page_index"], "page_preview_id": item["page_preview_id"]}
        for item in previews]
    assert saved["verified_page_count"] == 3
    assert saved["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert "before_png" not in saved and "after_png" not in saved
    assert b"Private line" not in output.read_bytes()
    assert b"Sensitive source title" not in output.read_bytes()
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 3 and "/Info" not in pdf.trailer
        for index, page in enumerate(pdf.pages):
            assert "/Annots" not in page.obj and "/Rotate" not in page.obj
            image = page.obj.Resources.XObject.Im0
            decoded = np.frombuffer(image.read_bytes(), dtype=np.uint8).reshape(
                int(image.Height), int(image.Width), 3)
            expected = _render(source, index)
            for area in saved["areas"]:
                if area["page_index"] == index:
                    l, t, r, b = area["mask_pixels"]
                    expected[t:b, l:r] = 0
                    assert not decoded[t:b, l:r].any()
            assert np.array_equal(decoded, expected)
            assert np.array_equal(_render(output, index), decoded)
    assert not subprocess.run(["pdftotext", str(output), "-"], check=True,
                              capture_output=True, text=True).stdout.strip()
    # A separate renderer sees every affected mask as opaque black, while the
    # unselected third physical page remains a pixel-identical image copy.
    for index in range(3):
        prefix = tmp_path / f"poppler-{index}"
        subprocess.run(["pdftoppm", "-f", str(index+1), "-l", str(index+1),
                        "-r", "144", "-singlefile", "-png", str(output), str(prefix)],
                       check=True, capture_output=True)
        pixels = np.asarray(Image.open(str(prefix) + ".png").convert("RGB"))
        for area in saved["areas"]:
            if area["page_index"] == index:
                l, t, r, b = area["mask_pixels"]
                assert not pixels[t+2:b-2, l+2:r-2].any()
        if index == 2:
            # Poppler resamples the already verified PDFium raster at glyph
            # edges; the embedded RGB and PDFium output above are exact.
            assert np.abs(pixels.astype('int16') - _render(source, index).astype('int16')).mean() < 2


@pytest.mark.parametrize("mutation", [
    lambda plan, previews: {"reviewed_pages": [
        {"page_index": 0, "page_preview_id": previews[0]["page_preview_id"]}]},
    lambda plan, previews: {"reviewed_pages": [
        {"page_index": 0, "page_preview_id": previews[0]["page_preview_id"]}] * 2},
    lambda plan, previews: {"reviewed_pages": [
        {"page_index": item["page_index"], "page_preview_id": item["page_preview_id"]}
        for item in previews] + [{"page_index": 2, "page_preview_id": "0"*64}]},
    lambda plan, previews: {"reviewed_pages": [
        {"page_index": 0, "page_preview_id": "0"*64},
        {"page_index": 1, "page_preview_id": previews[1]["page_preview_id"]}]},
    lambda plan, previews: {"batch_id": "0"*64},
    lambda plan, previews: {"areas": list(reversed(plan["areas"]))},
    lambda plan, previews: {"areas": plan["areas"][:-1]},
    lambda plan, previews: {"areas": plan["areas"] +
        [{"page_index": 2, "rect": [.1, .1, .2, .2]}]},
    lambda plan, previews: {"areas": [{**plan["areas"][0], "rect": [.2, .2, .56, .6]}]
                             + plan["areas"][1:]},
])
def test_stale_missing_duplicate_removed_or_extra_review_refuses(source, tmp_path, mutation):
    plan, previews = _plan(source), None
    previews = _previews(plan)
    command = {**plan, "batch_id": previews[0]["batch_id"],
               "reviewed_pages": [{"page_index": item["page_index"],
                                   "page_preview_id": item["page_preview_id"]}
                                  for item in previews],
               "output_path": str(tmp_path / "refused.pdf")}
    with pytest.raises(RedactionRefusal, match="REDACTION_(SOURCE_CHANGED|INVALID_RECT)"):
        redaction_batch_apply({**command, **mutation(plan, previews)})
    assert not (tmp_path / "refused.pdf").exists()


def test_source_change_collision_and_late_recheck(source, tmp_path, monkeypatch):
    plan, previews = _plan(source), None
    previews = _previews(plan)
    existing = tmp_path / "existing.pdf"
    existing.write_bytes(b"sentinel")
    with pytest.raises(RedactionRefusal, match="REDACTION_OUTPUT_EXISTS"):
        _apply(source, existing, plan, previews)
    assert existing.read_bytes() == b"sentinel"
    original_publish = module.publish_new_pdf
    def changed_during_publish(path, data, *, before_publish):
        source.write_bytes(source.read_bytes() + b" ")
        return original_publish(path, data, before_publish=before_publish)
    monkeypatch.setattr(module, "publish_new_pdf", changed_during_publish)
    output = tmp_path / "late.pdf"
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        _apply(source, output, plan, previews)
    assert not output.exists()
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        redaction_batch_preview({**plan, "page_index": 0})


def test_renderer_drift_invalidates_one_page_receipt(source, tmp_path, monkeypatch):
    plan = _plan(source)
    previews = _previews(plan)
    original_render = module._render
    def changed(document, index, size):
        image = original_render(document, index, size)
        if index == 1:
            image.putpixel((0, 0), (1, 2, 3))
        return image
    monkeypatch.setattr(module, "_render", changed)
    with pytest.raises(RedactionRefusal, match="REDACTION_SOURCE_CHANGED"):
        _apply(source, tmp_path / "drift.pdf", plan, previews)
    assert not (tmp_path / "drift.pdf").exists()


@pytest.mark.parametrize("areas", [[], [None], [{"page_index": True, "rect": [.1, .1, .2, .2]}],
    [{"page_index": 0, "rect": [.1, .1, .1, .2]}],
    [{"page_index": 0, "rect": [.1, .1, .2, .2], "extra": 1}],
    [{"page_index": 0, "rect": [.1, .1, .2, .2]}] * 65])
def test_invalid_area_or_limit_refuses_before_render(source, areas):
    info = redaction_copy_info({"path": str(source)})
    with pytest.raises(RedactionRefusal, match="REDACTION_INVALID_RECT"):
        redaction_batch_preview({"path": str(source), "source_sha256": info["source_sha256"],
                                 "areas": areas, "page_index": 0})


def test_unaffected_page_preview_refuses_and_cli_dispatch(source):
    plan = _plan(source)
    with pytest.raises(RedactionRefusal, match="REDACTION_INVALID_RECT"):
        redaction_batch_preview({**plan, "page_index": 2})
    response = handle({"cmd": "redaction_batch_preview", **plan, "page_index": 1})
    assert response["ok"] and response["result"]["page_index"] == 1
    assert "before_png" not in response["result"]
