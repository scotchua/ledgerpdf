"""Tests for Phase 3 (Milestones 32-35): Professional Conversion Upgrades."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import openpyxl
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.convert_to_pdf import (
    CombineToPdfOptions,
    combine_to_pdf,
)
from workpaper_engine.document_intelligence.export_excel import (
    ExcelExportOptions,
    export_large_table_streaming,
    export_pdf_to_excel,
)
from workpaper_engine.document_intelligence.export_pptx import (
    PptxExportOptions,
    export_pdf_to_pptx,
)
from workpaper_engine.document_intelligence.export_word import (
    WordExportOptions,
    export_pdf_to_word,
    verify_docx_edit_roundtrip,
)


def _make_financial_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 745, "Quarterly Revenue Summary")
    c.setFont("Helvetica", 10)
    c.drawString(72, 725, "Prepared for annual audit review. See https://example.org/audit")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 695, "Division")
    c.drawRightString(360, 695, "2024")
    c.drawRightString(490, 695, "2025")
    c.setFont("Helvetica", 10)
    rows = [
        ("  Audit Practice", "$310,400.00", "$355,200.00"),
        ("  Tax Practice", "$220,100.00", "$245,800.00"),
        ("  Advisory Practice", "$115,000.00", "$140,000.00"),
        ("Total Revenue", "$645,500.00", "$741,000.00"),
    ]
    y = 675
    for lbl, v24, v25 in rows:
        c.drawString(72, y, lbl)
        c.drawRightString(360, y, v24)
        c.drawRightString(490, y, v25)
        y -= 20
    c.showPage()
    c.save()


class Milestones32to35ConversionsTests(unittest.TestCase):
    def test_milestone32_excel_confidence_grouping_and_streaming(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pdf_path = td_path / "rev.pdf"
            _make_financial_pdf(pdf_path)

            xlsx_out = td_path / "rev_accounting.xlsx"
            rep = export_pdf_to_excel(
                pdf_path,
                xlsx_out,
                options=ExcelExportOptions(
                    profile="editable_accounting",
                    include_formulas=True,
                    include_confidence_columns=True,
                    enable_row_grouping=True,
                    overwrite=True,
                ),
            )
            self.assertTrue(xlsx_out.exists())
            wb = openpyxl.load_workbook(str(xlsx_out), data_only=False)
            ws = wb[rep.sheet_names[0]]
            hdrs = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
            self.assertIn("Row Confidence", hdrs)
            self.assertIn("Review Flag", hdrs)
            # Verify formula check row exists without overwriting observed PDF totals
            formulas = [
                ws.cell(row=r, column=c).value
                for r in range(1, ws.max_row + 1)
                for c in range(1, ws.max_column + 1)
                if isinstance(ws.cell(row=r, column=c).value, str) and ws.cell(row=r, column=c).value.startswith("=SUM(")
            ]
            self.assertGreaterEqual(len(formulas), 2)

            # Streaming >5,000 rows workbook
            big_rows = [["Row", "Account", "Amount"]] + [
                [i, f"Acct-{i:05d}", f"${i * 1.25:,.2f}"] for i in range(1, 5501)
            ]
            big_xlsx = td_path / "streaming_5500.xlsx"
            srep = export_large_table_streaming(big_rows, big_xlsx, overwrite=True)
            self.assertTrue(srep.streaming_mode_used)
            self.assertEqual(srep.numeric_cell_count, 11000)
            self.assertTrue(big_xlsx.exists())

    def test_milestone33_word_edit_reopen_save_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pdf_path = td_path / "rev.pdf"
            _make_financial_pdf(pdf_path)
            docx_out = td_path / "rev.docx"
            wrep = export_pdf_to_word(
                pdf_path,
                docx_out,
                options=WordExportOptions(profile="max_editability", overwrite=True),
            )
            self.assertTrue(docx_out.exists())
            self.assertGreaterEqual(wrep.table_count, 1)

            rt = verify_docx_edit_roundtrip(docx_out, edit_marker="M33_ROUNDTRIP_OK")
            self.assertTrue(rt["passed"], f"Round-trip edit check failed: {rt}")
            self.assertTrue(rt["paragraphPersisted"])
            self.assertTrue(rt["tablePersisted"])
            if rt["libreofficeAvailable"]:
                self.assertTrue(rt["renderedPdfOk"])
                self.assertTrue(rt["renderedTextHasEdit"])

    def test_milestone34_pptx_editable_slides_and_native_chart_reconstruction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            pdf_path = td_path / "rev.pdf"
            _make_financial_pdf(pdf_path)
            pptx_out = td_path / "rev.pptx"
            prep = export_pdf_to_pptx(
                pdf_path,
                pptx_out,
                options=PptxExportOptions(mode="editable_reconstruction", reconstruct_charts=True, overwrite=True),
            )
            self.assertTrue(pptx_out.exists())
            self.assertEqual(prep.slide_count, 1)
            self.assertEqual(prep.editable_slides, 1)
            self.assertEqual(prep.raster_fallback_slides, 0)
            self.assertGreaterEqual(prep.native_tables, 1)
            self.assertGreaterEqual(prep.native_charts, 1)

            prs = Presentation(str(pptx_out))
            charts = [shp for shp in prs.slides[0].shapes if shp.has_chart]
            self.assertGreaterEqual(len(charts), 1)

    def test_milestone35_combine_multiple_heterogeneous_sources_to_bookmarked_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            md_src = td_path / "01_cover_memo.md"
            md_src.write_text("# Engagement Cover Memo\n\nAll schedules attached locally.\n", encoding="utf-8")

            csv_src = td_path / "02_trial_balance.csv"
            csv_src.write_text("Account,Debit,Credit\nCash,10000.00,\nEquity,,10000.00\n", encoding="utf-8")

            img_src = td_path / "03_receipt_scan.png"
            Image.new("RGB", (400, 300), color=(240, 245, 255)).save(str(img_src))

            pdf_src = td_path / "04_financial_summary.pdf"
            _make_financial_pdf(pdf_src)

            combined_out = td_path / "engagement_packet.pdf"
            crep = combine_to_pdf(
                [md_src, csv_src, img_src, pdf_src],
                combined_out,
                options=CombineToPdfOptions(add_page_numbers=True, add_bookmarks=True, overwrite=True),
            )
            self.assertTrue(combined_out.exists())
            self.assertEqual(crep.source_count, 4)
            self.assertEqual(crep.total_pages, 4)
            self.assertEqual(len(crep.bookmarks), 4)

            reader = PdfReader(str(combined_out))
            self.assertEqual(len(reader.pages), 4)
            self.assertGreaterEqual(len(reader.outline), 4)
            p1_txt = reader.pages[0].extract_text() or ""
            self.assertIn("Page 1 of 4", p1_txt)


if __name__ == "__main__":
    unittest.main()
