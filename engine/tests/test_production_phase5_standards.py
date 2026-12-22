"""Phase 5 tests: standards inspector, preflight rules engine, PDF/A-1b/2b/3b, ICC, HTML report."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import ProductionRefusal
from workpaper_engine.production.standards import (
    convert_pdfa,
    inspect_standards,
    render_standards_report_html,
    run_preflight_profile,
)


def _embedded_font_pdf(path: Path, *, transparent: bool = False) -> Path:
    candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
    ]
    fp = next((p for p in candidates if p.is_file()), None)
    if fp is None:
        pytest.skip("LiberationSans-Regular.ttf not present")
    if "ProdLibSans" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("ProdLibSans", str(fp)))
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName="ProdLibSans")
    c.setFont("ProdLibSans", 12)
    if transparent:
        c.setFillAlpha(0.5)
    c.drawString(54, 720, "Archival Financial Statement — $8,175.00")
    c.showPage()
    c.save()
    return path


def test_pdfa_1b_2b_3b_conversion_and_honest_validation(tmp_path: Path):
    src = _embedded_font_pdf(tmp_path / "clean.pdf")
    std_before = inspect_standards(src)
    assert std_before["outputIntents"] == []

    # PDF/A-1b
    out1 = tmp_path / "out_1b.pdf"
    r1 = convert_pdfa(src, out1, profile="pdfa-1b", title="Tax Archive 1b")
    assert r1["conversionSucceeded"] is True
    assert r1["attemptedConversion"] is True
    assert r1["independentlyValidatedCompliant"] is False  # veraPDF not installed -> never claim compliance!
    assert r1["independentValidator"]["status"] == "NOT_RUN"
    std1 = inspect_standards(out1)
    assert std1["pdfVersion"] == "1.4"
    assert std1["xmp"]["pdfaPart"] == 1
    assert std1["outputIntents"][0]["components"] == 3

    # PDF/A-2b
    out2 = tmp_path / "out_2b.pdf"
    r2 = convert_pdfa(src, out2, profile="pdfa-2b", title="Workpaper 2b")
    assert r2["structuralChecksPassed"] is True
    assert inspect_standards(out2)["xmp"]["pdfaPart"] == 2

    # PDF/A-3b with associated CSV file
    csv_file = tmp_path / "trial_balance.csv"
    csv_file.write_text("Account,Amount\nCash,8175.00\n", encoding="utf-8")
    out3 = tmp_path / "out_3b.pdf"
    r3 = convert_pdfa(
        src, out3, profile="pdfa-3b", title="Package 3b",
        embedded_files=[{"path": str(csv_file), "relationship": "Data", "mimeType": "text/csv", "description": "Trial balance CSV"}],
    )
    assert r3["structuralChecksPassed"] is True
    std3 = inspect_standards(out3)
    assert std3["xmp"]["pdfaPart"] == 3
    assert std3["embeddedFileCount"] == 1

    html = render_standards_report_html(r2)
    assert "PDF/A-2B" in html and "NOT_RUN" in html


def test_pdfa1b_refuses_transparency_and_js_refused(tmp_path: Path):
    src_t = _embedded_font_pdf(tmp_path / "transp.pdf", transparent=True)
    pf1 = run_preflight_profile(src_t, profile="pdfa-1b")
    assert any(i["code"] == "TRANSPARENCY_FORBIDDEN" for i in pf1["issues"])
    with pytest.raises(ProductionRefusal) as exc_t:
        convert_pdfa(src_t, tmp_path / "bad1b.pdf", profile="pdfa-1b")
    assert exc_t.value.code == "PDFA1B_TRANSPARENCY"

    src_js = _embedded_font_pdf(tmp_path / "js.pdf")
    with pikepdf.open(str(src_js), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS="app.alert('x')")
        pdf.save(str(src_js))
    with pytest.raises(ProductionRefusal) as exc_js:
        convert_pdfa(src_js, tmp_path / "bad_js.pdf", profile="pdfa-2b")
    assert exc_js.value.code == "PDFA_PROHIBITED_CONTENT"
