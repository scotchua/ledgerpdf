"""Phase 4 Regression Tests (Milestones 64-66): DI-010, DI-011, DI-012, 6 Excel Profiles, Word/PPTX Round-Trip."""

from __future__ import annotations

import ast
import sys
from decimal import Decimal
from pathlib import Path

import openpyxl
from docx import Document as DocxDocument
from pptx import Presentation
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.export_excel import (
    EXCEL_PROFILES,
    ExcelExportOptions,
    export_pdf_to_excel,
)
from workpaper_engine.document_intelligence.export_pptx import PptxExportOptions, export_pdf_to_pptx
from workpaper_engine.document_intelligence.export_word import WordExportOptions, export_pdf_to_word
from workpaper_engine.document_intelligence.tax_forms import extract_tax_dates, recognize_tax_form_pdf

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_comparative_pdf(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 745, "Consolidated Comparative Financial Summary")
    c.setFont("Helvetica", 10)
    c.drawString(72, 725, "This management memo summarizes operating revenues and expenses across comparative fiscal years.")
    rows = [
        ("Account", "FY2024", "FY2025"),
        ("Audit Revenue", "$120,000.00", "$145,000.00"),
        ("Tax Revenue", "$80,000.00", "$92,000.00"),
        ("Total Revenue", "$200,000.00", "$237,000.00"),
    ]
    y = 685
    for ri, r in enumerate(rows):
        c.setFont("Helvetica-Bold" if ri in (0, 3) else "Helvetica", 10)
        c.drawString(72, y, r[0])
        c.drawRightString(360, y, r[1])
        c.drawRightString(490, y, r[2])
        c.line(72, y - 4, 495, y - 4)
        y -= 20
    c.showPage()
    c.save()
    return path


def test_di012_bare_year_misleading_dates_do_not_suppress_valid_tax_year(tmp_path: Path) -> None:
    """DI-012: Codex's exact bare-year trap string must recognize 2024 W-2 cleanly without ambiguity."""
    text = (
        "2024 Form W-2\n"
        "Prepared 2026\n"
        "Printed 2025\n"
        "Preparation Date: 03/15/2026\n"
        "Filed 2025\n"
        "Tax Year Ending December 31, 2024\n"
        "Box 1 Wages, tips, other compensation $91,250.00\n"
    )
    dates = extract_tax_dates(text)
    assert dates["taxYear"] == 2024, dates
    assert dates["ambiguous"] is False, dates
    assert len(dates["otherDates"]["preparation_date"]) >= 2
    assert len(dates["otherDates"]["printing_date"]) >= 1
    assert len(dates["otherDates"]["filing_date"]) >= 1

    pdf = tmp_path / "di012_w2.pdf"
    c = canvas.Canvas(str(pdf), pagesize=letter)
    c.setFont("Helvetica", 10)
    y = 740
    for ln in text.splitlines():
        c.drawString(64, y, ln)
        y -= 18
    c.showPage()
    c.save()

    res = recognize_tax_form_pdf(pdf)
    assert res.form_type == "W-2"
    assert res.tax_year == 2024
    assert res.revision_verified is True
    assert res.tax_year_ambiguous is False
    b1 = next((b for b in res.boxes if b.box_number == "1"), None)
    assert b1 is not None and b1.parsed_amount is not None and b1.parsed_amount.amount == Decimal("91250.00")


def test_di011_independent_tax_oracle_has_zero_registry_imports_and_passes_100_percent() -> None:
    """DI-011: Verify independent_tax_oracle.py NEVER imports FORM_REVISION_REGISTRY or _BASE_FORM_DEFS, and passes."""
    oracle_path = REPO_ROOT / "tools" / "document-intelligence" / "independent_tax_oracle.py"
    src = oracle_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "tax_forms" in node.module:
            imported_names = {alias.name for alias in node.names}
            assert "FORM_REVISION_REGISTRY" not in imported_names
            assert "_BASE_FORM_DEFS" not in imported_names
            assert "SUPPORTED_TAX_FORMS" not in imported_names
            assert "VERIFIED_TAX_YEARS" not in imported_names

    sys.path.insert(0, str(REPO_ROOT / "tools" / "document-intelligence"))
    import independent_tax_oracle as oracle
    rep = oracle.run_independent_tax_oracle()
    assert rep["oracleImportsProductionRegistry"] is False
    assert rep["formsCovered"] == 19
    assert rep["passedCases"] == rep["totalCases"], f"Tax oracle failures: {rep['failures']}"


def test_milestone64_all_6_excel_profiles_produce_valid_reopenable_workbooks(tmp_path: Path) -> None:
    """M64: Every selectable Excel profile generates a clean reopenable workbook with expected sheets & formulas."""
    pdf = _make_comparative_pdf(tmp_path / "comp.pdf")
    required_profiles = (
        "exact_appearance",
        "editable_accounting",
        "normalized_transactions",
        "evidence_linked",
        "prior_year_comparison",
        "reconciliation_review",
    )
    for prof in required_profiles:
        assert prof in EXCEL_PROFILES
        out = tmp_path / f"out_{prof}.xlsx"
        rep = export_pdf_to_excel(pdf, out, options=ExcelExportOptions(profile=prof, include_formulas=True))
        assert out.exists() and rep.numeric_cell_count >= 6
        wb = openpyxl.load_workbook(out, data_only=False)
        if prof == "prior_year_comparison":
            assert "Prior_Year_Comparison" in wb.sheetnames
            ws = wb["Prior_Year_Comparison"]
            assert str(ws.cell(row=2, column=5).value).startswith("=D2-C2")
        if prof in ("evidence_linked", "reconciliation_review"):
            assert "Source_Provenance" in wb.sheetnames
            assert "Reconciliation" in wb.sheetnames
        wb.close()


def test_milestone65_word_and_pptx_editable_roundtrip_and_non_raster_verification(tmp_path: Path) -> None:
    """M65: Word & PowerPoint exports are genuinely editable (edit -> save -> reopen) without counting rasters as editable."""
    pdf = _make_comparative_pdf(tmp_path / "office_src.pdf")

    # 1. Word .docx edit -> save -> reopen round-trip
    docx_out = tmp_path / "editable.docx"
    wrep = export_pdf_to_word(pdf, docx_out, options=WordExportOptions(profile="max_editability"))
    assert docx_out.exists()
    doc = DocxDocument(docx_out)
    all_text = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        c.text for t in doc.tables for r in t.rows for c in r.cells
    )
    assert "145,000.00" in all_text
    assert len(doc.tables) >= 1
    doc.add_paragraph("Reviewer Edit Confirmed: FY2025 Audit Revenue tied to GL.")
    edited_docx = tmp_path / "editable_after_review.docx"
    doc.save(edited_docx)
    doc2 = DocxDocument(edited_docx)
    assert any("Reviewer Edit Confirmed" in p.text for p in doc2.paragraphs)

    # 2. PowerPoint .pptx edit -> save -> reopen round-trip (verify editable text/table shapes, not raster fallback!)
    pptx_out = tmp_path / "editable.pptx"
    prep = export_pdf_to_pptx(pdf, pptx_out, options=PptxExportOptions(mode="editable_reconstruction"))
    assert pptx_out.exists()
    prs = Presentation(pptx_out)
    assert len(prs.slides) >= 1
    editable_texts = []
    for sl in prs.slides:
        for sh in sl.shapes:
            if sh.has_text_frame:
                editable_texts.append(sh.text_frame.text)
            if sh.has_table:
                for r in sh.table.rows:
                    editable_texts.extend(c.text for c in r.cells)
    joined_pptx = " ".join(editable_texts)
    assert "Consolidated Comparative Financial Summary" in joined_pptx
    assert "145,000.00" in joined_pptx
    # Mutate slide text, save, reopen
    for sh in prs.slides[0].shapes:
        if sh.has_text_frame:
            sh.text_frame.paragraphs[0].text += " [REVIEWED]"
            break
    edited_pptx = tmp_path / "editable_after_review.pptx"
    prs.save(edited_pptx)
    prs2 = Presentation(edited_pptx)
    assert any("[REVIEWED]" in sh.text_frame.text for sh in prs2.slides[0].shapes if sh.has_text_frame)
