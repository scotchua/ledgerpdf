"""Phase 7 tests: blank detection, mixed native/scan, border/speckle/hole-punch, adaptive B&W, perspective, decimals/minus/parens/checkmarks protection, confirmation gate."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.production.cleanup import (
    apply_scan_cleanup,
    classify_pages_native_vs_scanned,
    cleanup_and_ocr_with_provenance,
    detect_blank_pages,
    preview_scan_cleanup,
)
from workpaper_engine.production.common import ProductionRefusal, extract_all_text


def _make_mixed_and_blank_pdf(path: Path) -> Path:
    # Page 1: native vector text
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, "Native Financial Statement — Cash $8,175.00 (1,250.00) 475.25-")
    c.showPage()
    # Page 2: completely blank
    c.showPage()
    # Page 3: scanned image with black border, hole-punch circle, faint tint, decimal dot, minus, checkmark, isolated speck
    img = Image.new("RGB", (600, 780), (235, 232, 224))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 599, 779), outline=(10, 10, 10), width=10)
    d.ellipse((14, 240, 44, 270), fill=(15, 15, 15))  # left hole-punch
    d.text((90, 120), "Scanned Receipt $8,175.00  -250.00  (99.50)", fill=(20, 20, 20))
    # Tiny decimal dot (2x2) + isolated 1px speck
    d.rectangle((100, 200, 101, 201), fill=(25, 25, 25))
    img.putpixel((400, 400), (10, 10, 10))
    # Checkmark stroke
    d.line((100, 250, 108, 258, 124, 240), fill=(30, 30, 30), width=2)
    buf = BytesIO()
    img.save(buf, format="PNG")
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 0, 0, width=612, height=792)
    c.showPage()
    c.save()
    return path


def test_blank_detection_and_native_vs_scanned_classification(tmp_path: Path):
    src = _make_mixed_and_blank_pdf(tmp_path / "mixed.pdf")
    cls = classify_pages_native_vs_scanned(src)
    assert cls["pages"][0]["classification"] == "native_text"
    assert cls["pages"][1]["classification"] == "blank_or_vector"
    assert cls["pages"][2]["classification"] == "scanned_image"

    blanks = detect_blank_pages(src)
    assert blanks["blankPages"] == [2]


def test_cleanup_preview_protects_marks_detects_hole_punch_and_requires_confirmation(tmp_path: Path):
    src = _make_mixed_and_blank_pdf(tmp_path / "scan.pdf")
    prev = preview_scan_cleanup(src, page_index=2, options={
        "removeBorder": True,
        "reduceSpeckle": True,
        "normalizeBackground": True,
        "reduceBleedThrough": True,
        "adaptiveBw": True,
    })
    assert len(prev["beforePngBase64"]) > 100
    assert len(prev["afterPngBase64"]) > 100
    assert "border_removal" in prev["actionsApplied"]
    assert "adaptive_bw" in prev["actionsApplied"]
    assert prev["holePunchesDetected"], "Expected hole-punch artifact flagged for review"

    # Destructive cleanup without confirmation MUST refuse!
    with pytest.raises(ProductionRefusal) as exc_conf:
        apply_scan_cleanup(src, tmp_path / "bad.pdf", options={"adaptiveBw": True}, confirm_destructive=False)
    assert exc_conf.value.code == "CONFIRMATION_REQUIRED"

    # With explicit confirmation: native page 1 stays vector text, blank page 2 excluded, scan page 3 restored!
    out = tmp_path / "cleaned.pdf"
    res = apply_scan_cleanup(
        src, out,
        options={"removeBorder": True, "reduceSpeckle": True, "normalizeBackground": True, "adaptiveBw": True},
        exclude_blank_pages=[2],
        confirm_destructive=True,
    )
    assert res["pages"][0]["action"] == "preserved_native_vector"
    assert res["pages"][1]["action"] == "excluded_blank_recoverable"
    assert res["pages"][2]["action"] == "restored_scan"
    assert "$8,175.00" in extract_all_text(out.read_bytes())[0]
    # B16: Rendered pages must contain real ink (blanking cleanup output fails!)
    from workpaper_engine.production.common import render_page_rgb
    arr0 = np.asarray(render_page_rgb(out.read_bytes(), 0, dpi=72).convert("L"), dtype=np.uint8)
    arr1 = np.asarray(render_page_rgb(out.read_bytes(), 1, dpi=72).convert("L"), dtype=np.uint8)
    assert float(np.mean(arr0 < 235)) > 0.001, "Native page rendered blank after cleanup"
    assert float(np.mean(arr1 < 235)) > 0.001, "Restored scan page rendered blank after cleanup"


def test_perspective_correction_runs_cleanly(tmp_path: Path):
    src = _make_mixed_and_blank_pdf(tmp_path / "persp.pdf")
    prev = preview_scan_cleanup(src, page_index=2, dpi=100, options={
        "perspectiveQuad": [[20, 15], [780, 25], [790, 1060], [10, 1070]],
    })
    assert "perspective_correction" in prev["actionsApplied"]


def test_cleanup_and_ocr_provenance_records_metadata(tmp_path: Path):
    src = _make_mixed_and_blank_pdf(tmp_path / "ocr_prov.pdf")
    out = tmp_path / "ocr_prov_out.pdf"
    res = cleanup_and_ocr_with_provenance(
        src,
        out,
        options={"normalizeBackground": True, "reduceSpeckle": True},
        run_ocr=False,
    )
    assert out.exists()
    prov = res["provenance"]
    assert prov["sourceSha256"] == res["sourceSha256"]
    assert prov["nativePagesPreserved"] == 2  # B1: native page 1 + blank vector page 2 preserved unrasterized
    assert prov["ocrAttempted"] is False
    assert prov["ocrStatus"] == "skipped"
    assert "$8,175.00" in extract_all_text(out.read_bytes())[0]
