"""Tests for CONV-04 PDF/A-2b archival copy export and validation controls."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.pdfa_export import (
    PdfARefusal,
    export_pdfa_copy,
    validate_pdfa_structural,
)

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf"


def _make_embedded_pdf(path: Path) -> None:
    name = "LibSansPdfA"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=name, initialFontSize=10)
    c.setTitle("Synthetic Workpaper A-1")
    c.setAuthor("LedgerPDF Synthetic Test")
    c.setFillColorRGB(0.1, 0.1, 0.1)
    c.drawString(72, 720, "PDF/A-2b Archival Workpaper — Balance $12,345.67")
    c.save()


def test_pdfa_2b_export_valid_and_preserves_source(tmp_path: Path):
    src = tmp_path / "source.pdf"
    out = tmp_path / "archive_pdfa2b.pdf"
    _make_embedded_pdf(src)
    src_bytes_before = src.read_bytes()

    result = export_pdfa_copy({"path": str(src), "output_path": str(out)})
    assert result["profile"] == "PDF/A-2b"
    assert result["standard"] == "ISO 19005-2:2011"
    assert result["structuralValidation"]["passed"] is True
    assert result["output_sha256"] == sha256(out.read_bytes()).hexdigest()
    assert src.read_bytes() == src_bytes_before
    # Honest validator status when veraPDF is absent or ran
    assert result["independentValidator"]["status"] in ("RAN", "NOT_RUN")

    with pikepdf.open(out) as pdf:
        assert "/OutputIntents" in pdf.Root
        assert "/Metadata" in pdf.Root
        xmp = bytes(pdf.Root["/Metadata"].read_bytes()).decode("utf-8")
        assert "<pdfaid:part>2</pdfaid:part>" in xmp
        assert "<pdfaid:conformance>B</pdfaid:conformance>" in xmp


def test_pdfa_invalid_controls_fail_structural_validator(tmp_path: Path):
    src = tmp_path / "source.pdf"
    out = tmp_path / "valid.pdf"
    _make_embedded_pdf(src)
    export_pdfa_copy({"path": str(src), "output_path": str(out)})

    # Control 1: Missing OutputIntent
    bad_oi = tmp_path / "bad_oi.pdf"
    with pikepdf.open(out) as pdf:
        del pdf.Root[Name("/OutputIntents")]
        pdf.save(bad_oi)
    r_oi = validate_pdfa_structural(bad_oi.read_bytes())
    assert r_oi["passed"] is False
    assert any(c["rule"] == "output_intent_icc" and not c["passed"] for c in r_oi["checks"])

    # Control 2: Missing XMP pdfaid declaration
    bad_xmp = tmp_path / "bad_xmp.pdf"
    with pikepdf.open(out) as pdf:
        del pdf.Root[Name("/Metadata")]
        pdf.save(bad_xmp)
    r_xmp = validate_pdfa_structural(bad_xmp.read_bytes())
    assert r_xmp["passed"] is False
    assert any(c["rule"] == "xmp_pdfaid_2b" and not c["passed"] for c in r_xmp["checks"])


def test_pdfa_refuses_unembedded_font_js_cmyk_and_overwrite(tmp_path: Path):
    # Unembedded font
    unemb = tmp_path / "unemb.pdf"
    c = canvas.Canvas(str(unemb), pagesize=letter)
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Not embedded")
    c.save()
    with pytest.raises(PdfARefusal, match="UNEMBEDDED_FONT"):
        export_pdfa_copy({"path": str(unemb), "output_path": str(tmp_path / "o1.pdf")})
    assert not (tmp_path / "o1.pdf").exists()

    # Overwrite refusal
    src = tmp_path / "src.pdf"
    _make_embedded_pdf(src)
    with pytest.raises(PdfARefusal, match="OVERWRITE_REFUSED"):
        export_pdfa_copy({"path": str(src), "output_path": str(src)})

    # JavaScript OpenAction refusal
    js_pdf = tmp_path / "js.pdf"
    with pikepdf.open(src) as pdf:
        pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS="app.alert('hi')")
        pdf.save(js_pdf)
    with pytest.raises(PdfARefusal, match="UNSUPPORTED_CONTENT"):
        export_pdfa_copy({"path": str(js_pdf), "output_path": str(tmp_path / "o2.pdf")})
    assert not (tmp_path / "o2.pdf").exists()

    # DeviceCMYK without CMYK OutputIntent refusal
    cmyk_pdf = tmp_path / "cmyk.pdf"
    name = "LibSansPdfA"
    c2 = canvas.Canvas(str(cmyk_pdf), pagesize=letter, initialFontName=name, initialFontSize=10)
    c2.setFillColorCMYK(0.1, 0.2, 0.3, 0.4)
    c2.drawString(72, 720, "CMYK figure")
    c2.save()
    with pytest.raises(PdfARefusal, match="CMYK_WITHOUT_INTENT"):
        export_pdfa_copy({"path": str(cmyk_pdf), "output_path": str(tmp_path / "o3.pdf")})
    assert not (tmp_path / "o3.pdf").exists()
