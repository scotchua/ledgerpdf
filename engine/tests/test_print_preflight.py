"""Tests for CONV-03 print preflight and vector print spool preservation."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter, legal, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.print_preflight import (
    PreflightRefusal,
    print_preflight,
    verify_vector_spool,
)

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf"


def _make_vector_hairline_pdf(path: Path) -> None:
    font_name = "LibSansPreflight"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=font_name, initialFontSize=5.0)
    # Page 1: Letter portrait with 0.25pt hairline grid and 5pt / 6pt small type
    c.setLineWidth(0.25)
    c.setStrokeColorRGB(0.1, 0.2, 0.3)
    for x in range(72, 540, 36):
        c.line(x, 72, x, 720)
    for y in range(72, 720, 36):
        c.line(72, y, 540, y)
    c.setFont(font_name, 5.0)
    c.drawString(76, 700, "Hairline 0.25pt grid — 5pt small vector type test $1,234.56")
    c.setFont(font_name, 6.0)
    c.drawString(76, 688, "6pt accounting caption — exact vector outlines preserved")
    c.showPage()

    # Page 2: Landscape legal with CMYK stroke and clipping path
    c.setPageSize(landscape(legal))
    c.saveState()
    p = c.beginPath()
    p.rect(50, 50, 800, 480)
    c.clipPath(p, stroke=0, fill=0)
    c.setStrokeColorCMYK(0.2, 0.4, 0.0, 0.1)
    c.setLineWidth(0.25)
    c.rect(60, 60, 780, 460)
    c.setFont(font_name, 6.0)
    c.drawString(72, 500, "Page 2 Landscape Legal — CMYK + Clipping Path")
    c.restoreState()
    c.showPage()
    c.save()


def _make_unembedded_font_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Unembedded Standard-14 Helvetica")
    c.save()


def _make_raster_wrapped_pdf(path: Path) -> None:
    from PIL import Image
    img = Image.new("RGB", (612, 792), (255, 255, 255))
    img.save(str(path), "PDF", resolution=72.0)


def test_preflight_mixed_vector_hairline_pdf(tmp_path: Path):
    pdf_path = tmp_path / "vector_hairline.pdf"
    _make_vector_hairline_pdf(pdf_path)

    report = print_preflight({"path": str(pdf_path)})
    assert report["pageCount"] == 2
    assert report["mixedPageSizes"] is True
    assert len(report["distinctSizesPt"]) == 2
    assert report["unembeddedFonts"] == 0
    assert report["vectorReady"] is True
    assert "DeviceRGB" in report["colorSpaces"]
    assert "DeviceCMYK" in report["colorSpaces"]

    codes = {f["code"] for f in report["findings"]}
    assert "MIXED_PAGE_SIZES" in codes
    assert "CMYK_NO_OUTPUT_INTENT" in codes
    assert "CLIP_PATHS_PRESENT" in codes

    p1 = report["pages"][0]
    assert p1["hasTextOps"] is True
    assert p1["hasPathOps"] is True
    assert any(f["embedded"] for f in p1["fonts"])

    p2 = report["pages"][1]
    assert p2["clipOpCount"] >= 1


def test_preflight_detects_unembedded_font_and_clipping_risk_and_rotation(tmp_path: Path):
    pdf_path = tmp_path / "issues.pdf"
    _make_unembedded_font_pdf(pdf_path)
    with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0].obj
        page[Name("/Rotate")] = 90
        # CropBox extending beyond MediaBox triggers clipping risk
        page[Name("/CropBox")] = Array([0, 0, 700, 900])
        pdf.save(pdf_path)

    report = print_preflight({"path": str(pdf_path)})
    assert report["unembeddedFonts"] == 1
    assert report["pages"][0]["rotate"] == 90
    assert report["pages"][0]["clippingRisks"]
    codes = {f["code"] for f in report["findings"]}
    assert "FONT_NOT_EMBEDDED" in codes
    assert "BOX_CLIPPING_RISK" in codes


def test_preflight_refuses_stale_sha(tmp_path: Path):
    pdf_path = tmp_path / "simple.pdf"
    _make_unembedded_font_pdf(pdf_path)
    with pytest.raises(PreflightRefusal, match="SOURCE_CHANGED"):
        print_preflight({"path": str(pdf_path), "expected_sha256": "0" * 64})


def test_vector_spool_verification_accepts_vector_and_rejects_raster(tmp_path: Path):
    vec_pdf = tmp_path / "vec.pdf"
    _make_vector_hairline_pdf(vec_pdf)
    vec_res = verify_vector_spool({"path": str(vec_pdf)})
    assert vec_res["isVectorPreserved"] is True
    assert vec_res["rasterWrappedPages"] == []
    assert vec_res["vectorPages"] == [1, 2]

    ras_pdf = tmp_path / "ras.pdf"
    _make_raster_wrapped_pdf(ras_pdf)
    ras_res = verify_vector_spool({"path": str(ras_pdf)})
    assert ras_res["isVectorPreserved"] is False
    assert ras_res["rasterWrappedPages"] == [1]


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/sbin/cupsfilter").exists(),
    reason="macOS cupsfilter virtual spool check",
)
def test_virtual_cupsfilter_vector_print_two_resolutions(tmp_path: Path):
    vec_pdf = tmp_path / "hairline_src.pdf"
    _make_vector_hairline_pdf(vec_pdf)
    rendered_sizes = {}
    for dpi in (300, 600):
        spool = tmp_path / f"spool_{dpi}dpi.pdf"
        proc = subprocess.run(
            ["/usr/sbin/cupsfilter", "-m", "application/pdf", "-o", f"Resolution={dpi}dpi", str(vec_pdf)],
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
        assert proc.stdout.startswith(b"%PDF-")
        spool.write_bytes(proc.stdout)

        check = verify_vector_spool({"path": str(spool)})
        assert check["isVectorPreserved"] is True
        assert check["unembeddedFonts"] == 0
        assert check["mixedPageSizes"] is True

        # Independent Poppler pdffonts check confirms embedded vector fonts remain
        if shutil.which("pdffonts"):
            fonts_out = subprocess.run(["pdffonts", str(spool)], capture_output=True, text=True, check=True).stdout
            assert "yes" in fonts_out
        if shutil.which("pdfimages"):
            imgs_out = subprocess.run(["pdfimages", "-list", str(spool)], capture_output=True, text=True, check=True).stdout
            # Header + separator lines only; zero rasterized page images
            data_lines = [line for line in imgs_out.splitlines()[2:] if line.strip()]
            assert data_lines == [], f"Unexpected raster images in vector spool: {data_lines}"

        # Render at target resolution to confirm crisp scaling without clipping
        with pdfium.PdfDocument(str(spool)) as doc:
            assert len(doc) == 2
            scale = dpi / 72.0
            img = doc[0].render(scale=scale).to_pil()
            rendered_sizes[dpi] = img.size
            img.close()

    # 600 DPI rasterization of the same vector spool must yield ~2x pixels per axis vs 300 DPI
    assert rendered_sizes[600][0] > rendered_sizes[300][0] * 1.9
    assert rendered_sizes[600][1] > rendered_sizes[300][1] * 1.9
