"""Milestones 6-8 tests: Independent reopen validation of PDF->Excel, PDF->Word (+LibreOffice), and PDF->PowerPoint."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import docx
import openpyxl
from pptx import Presentation
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.export_excel import (
    ExcelExportOptions,
    export_pdf_to_excel,
)
from workpaper_engine.document_intelligence.export_pptx import (
    PptxExportOptions,
    export_pdf_to_pptx,
)
from workpaper_engine.document_intelligence.export_word import (
    WordExportOptions,
    export_pdf_to_word,
)


def _make_rich_accounting_pdf(path: Path) -> None:
    """Create a 2-page PDF (portrait + landscape) with headings, hyperlink, table, formula-injection trap, and footing error."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, 740, "Q4 Financial Review Report")
    c.setFont("Helvetica", 10)
    c.drawString(72, 718, "Prepared for client verification. Reference: https://example.org/audit-guide")

    # Bordered table with formula injection trap cell `=CMD|' /C calc'!A0` and footing error
    xs = [72, 290, 410, 530]
    ys = [680, 655, 630, 605, 580]
    c.setStrokeColor(colors.black)
    for y in ys:
        c.line(xs[0], y, xs[-1], y)
    for x in xs:
        c.line(x, ys[0], x, ys[-1])

    c.setFont("Helvetica-Bold", 10)
    c.drawString(80, 663, "Account")
    c.drawString(320, 663, "2024")
    c.drawString(440, 663, "2025")

    c.setFont("Helvetica", 10)
    c.drawString(80, 638, "=SUM(A1:A9) Malicious")
    c.drawRightString(400, 638, "$1,000.00")
    c.drawRightString(520, 638, "$1,250.50")

    c.drawString(80, 613, "Advisory Fees")
    c.drawRightString(400, 613, "$500.00")
    c.drawRightString(520, 613, "$750.00")

    c.setFont("Helvetica-Bold", 10)
    c.drawString(80, 588, "Total Revenue")
    c.drawRightString(400, 588, "$1,500.00")
    c.drawRightString(520, 588, "$2,100.50")  # Intentional $100 footing error!

    c.setFont("Helvetica", 8)
    c.drawString(72, 95, "1. All figures expressed in USD.")
    c.showPage()

    # Page 2: Landscape executive summary
    c.setPageSize(landscape(letter))
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 540, "Landscape Schedule Summary")
    c.setFont("Helvetica", 10)
    c.drawString(72, 515, "- Confirmed cash balances")
    c.drawString(72, 495, "- Reviewed accounts receivable aging")
    c.showPage()
    c.save()


class Milestones6to8OfficeExportTests(unittest.TestCase):
    def test_milestone6_excel_export_typed_cells_formula_safety_and_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "report.pdf"
            xlsx = Path(td) / "report.xlsx"
            _make_rich_accounting_pdf(pdf)

            rep = export_pdf_to_excel(
                pdf,
                xlsx,
                options=ExcelExportOptions(
                    profile="evidence_linked",
                    layout_mode="one_sheet_per_table",
                    include_formulas=True,
                    include_reconciliation_sheet=True,
                ),
            )
            self.assertTrue(xlsx.exists())
            self.assertGreaterEqual(rep.numeric_cell_count, 6)
            self.assertGreaterEqual(rep.sanitized_formula_cells, 1)
            self.assertGreaterEqual(rep.discrepancy_count, 1)

            # Independently reopen with openpyxl and verify structure!
            wb = openpyxl.load_workbook(str(xlsx), data_only=False)
            self.assertIn("Reconciliation", wb.sheetnames)
            self.assertIn("Source_Provenance", wb.sheetnames)
            ws = wb[wb.sheetnames[0]]
            # Malicious formula cell MUST be neutralized with leading single quote!
            val_a2 = str(ws["A2"].value)
            self.assertTrue(val_a2.startswith("'="), f"Formula injection NOT neutralized: {val_a2!r}")
            # Numeric cells MUST be genuine numbers, not strings!
            self.assertIsInstance(ws["B2"].value, (int, float))
            self.assertAlmostEqual(float(ws["C2"].value), 1250.50, places=2)
            # Check formula row added separately without overwriting observed total in row 4!
            self.assertAlmostEqual(float(ws["C4"].value), 2100.50, places=2)
            self.assertTrue(str(ws["C5"].value).startswith("=SUM("))

    def test_milestone7_word_export_editable_structure_and_libreoffice_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "report.pdf"
            docx_out = Path(td) / "report.docx"
            _make_rich_accounting_pdf(pdf)

            rep = export_pdf_to_word(
                pdf,
                docx_out,
                options=WordExportOptions(
                    profile="max_editability",
                    verify_roundtrip_visual=True,
                ),
            )
            self.assertTrue(docx_out.exists())
            self.assertGreaterEqual(rep.table_count, 1)
            self.assertGreaterEqual(rep.hyperlink_count, 1)
            # LibreOffice 7.4 is installed in sandbox -> real visual similarity measured!
            self.assertIsNotNone(rep.roundtrip_visual_similarity)
            assert rep.roundtrip_visual_similarity is not None
            self.assertGreater(rep.roundtrip_visual_similarity, 0.5)

            # Independently reopen with python-docx
            d = docx.Document(str(docx_out))
            self.assertEqual(len(d.sections), 2)
            self.assertGreater(d.sections[1].page_width, d.sections[1].page_height)  # Landscape section preserved!
            self.assertGreaterEqual(len(d.tables), 1)
            self.assertIn("Total Revenue", d.tables[0].cell(3, 0).text)

    def test_milestone8_pptx_export_editable_slides_tables_and_notes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "report.pdf"
            pptx_out = Path(td) / "report.pptx"
            _make_rich_accounting_pdf(pdf)

            rep = export_pdf_to_pptx(
                pdf,
                pptx_out,
                options=PptxExportOptions(mode="editable_reconstruction"),
            )
            self.assertTrue(pptx_out.exists())
            self.assertEqual(rep.slide_count, 2)
            self.assertGreaterEqual(rep.native_tables, 1)
            self.assertGreaterEqual(rep.editable_text_boxes, 2)

            # Independently reopen with python-pptx
            prs = Presentation(str(pptx_out))
            self.assertEqual(len(prs.slides), 2)
            has_table = any(shp.has_table for shp in prs.slides[0].shapes)
            self.assertTrue(has_table)
            self.assertIn("SHA-256", prs.slides[0].notes_slide.notes_text_frame.text)


if __name__ == "__main__":
    unittest.main()
