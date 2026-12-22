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
    import reportlab
    candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
    ]
    fp = next((p for p in candidates if p.is_file()), None)
    if fp is None:
        pytest.skip("No embedded TTF test font present")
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

    # P6: PDF/A-1b and PDF/A-3b are removed and refused by name!
    for bad_prof in ("pdfa-1b", "pdfa-3b"):
        with pytest.raises(ProductionRefusal) as exc_bad:
            convert_pdfa(src, tmp_path / f"out_{bad_prof}.pdf", profile=bad_prof)
        assert exc_bad.value.code == "UNSUPPORTED_PDFA_PROFILE"

    # PDF/A-2b
    out2 = tmp_path / "out_2b.pdf"
    r2 = convert_pdfa(src, out2, profile="pdfa-2b", title="Workpaper 2b")
    assert r2["structuralChecksPassed"] is True
    assert r2["independentlyValidatedCompliant"] is False  # veraPDF not installed -> never claim compliance!
    assert r2["independentValidator"]["status"] == "NOT_RUN"
    assert inspect_standards(out2)["xmp"]["pdfaPart"] == 2
    assert inspect_standards(out2)["outputIntents"][0]["components"] == 3

    html = render_standards_report_html(r2)
    assert "PDF/A-2B" in html and "NOT_RUN" in html


def test_pdfa1b_refuses_transparency_and_js_refused(tmp_path: Path):
    src_t = _embedded_font_pdf(tmp_path / "transp.pdf", transparent=True)
    assert inspect_standards(src_t)["transparencyDetected"] is True
    pf_t = run_preflight_profile(src_t, custom_rules={"forbidTransparency": True})
    assert pf_t["passedStructuralRules"] is False
    with pytest.raises(ProductionRefusal) as exc_p1:
        run_preflight_profile(src_t, profile="pdfa-1b")
    assert exc_p1.value.code == "UNSUPPORTED_PDFA_PROFILE"
    with pytest.raises(ProductionRefusal) as exc_t:
        convert_pdfa(src_t, tmp_path / "bad1b.pdf", profile="pdfa-1b")
    assert exc_t.value.code == "UNSUPPORTED_PDFA_PROFILE"

    src_js = _embedded_font_pdf(tmp_path / "js.pdf")
    with pikepdf.open(str(src_js), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS="app.alert('x')")
        pdf.save(str(src_js))
    with pytest.raises(ProductionRefusal) as exc_js:
        convert_pdfa(src_js, tmp_path / "bad_js.pdf", profile="pdfa-2b")
    assert exc_js.value.code == "PDFA_PROHIBITED_CONTENT"
