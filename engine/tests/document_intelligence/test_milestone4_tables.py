"""Milestone 4 tests: Multi-strategy table extraction, multipage joining & interactive corrections."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.tables import (
    TableCorrectionSession,
    extract_tables,
)


def _make_bordered_merged_pdf(path: Path) -> None:
    """Create a bordered PDF table with a merged top header cell."""
    c = canvas.Canvas(str(path), pagesize=letter)
    w, h = letter
    # Outer & inner grid: cols at x=72, 260, 400, 540; rows at y=700, 670, 640, 610, 580
    xs = [72, 260, 400, 540]
    ys = [700, 670, 640, 610, 580]
    c.setStrokeColor(colors.black)
    c.setLineWidth(1)
    for y in ys:
        c.line(xs[0], y, xs[-1], y)
    # Outer vertical lines full height
    c.line(xs[0], ys[0], xs[0], ys[-1])
    c.line(xs[-1], ys[0], xs[-1], ys[-1])
    # Internal vertical lines: col 1 full height, col 2 starts BELOW row 0 (so row 0 cols 1-2 merged!)
    c.line(xs[1], ys[0], xs[1], ys[-1])
    c.line(xs[2], ys[1], xs[2], ys[-1])

    c.setFont("Helvetica-Bold", 10)
    c.drawString(80, 680, "Account")
    c.drawString(350, 680, "Fiscal Comparison")
    c.drawString(80, 650, "Description")
    c.drawString(290, 650, "2024")
    c.drawString(430, 650, "2025")

    c.setFont("Helvetica", 10)
    c.drawString(80, 620, "Cash & Equivalents")
    c.drawRightString(390, 620, "$120,000.00")
    c.drawRightString(530, 620, "$145,500.00")
    c.drawString(80, 590, "Total Assets")
    c.drawRightString(390, 590, "$120,000.00")
    c.drawRightString(530, 590, "$145,500.00")
    c.showPage()
    c.save()


def _make_borderless_financial_and_side_by_side_pdf(path: Path) -> None:
    """Create borderless indented financial table + prose interruption + side-by-side tables."""
    c = canvas.Canvas(str(path), pagesize=letter)
    # Page 1: Borderless financial statement with hierarchy & prose interruption
    c.setFont("Helvetica-Bold", 11)
    c.drawString(72, 740, "Account")
    c.drawRightString(420, 740, "2024")
    c.drawRightString(530, 740, "2025")

    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Operating Revenue")
    c.drawString(92, 702, "Audit Services")
    c.drawRightString(420, 702, "$450,000.00")
    c.drawRightString(530, 702, "$510,000.00")
    c.drawString(92, 684, "Tax Preparation")
    c.drawRightString(420, 684, "$320,000.00")
    c.drawRightString(530, 684, "$365,000.00")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 666, "Total Revenue")
    c.drawRightString(420, 666, "$770,000.00")
    c.drawRightString(530, 666, "$875,000.00")

    # Prose interruption
    c.setFont("Helvetica", 10)
    c.drawString(
        72,
        625,
        "Explanatory Note: The following two schedules compare domestic and international segments side by side.",
    )

    # Side-by-side borderless tables separated by wide gutter around x=305..355
    c.setFont("Helvetica-Bold", 9)
    c.drawString(72, 575, "Domestic")
    c.drawRightString(270, 575, "Amount")
    c.drawString(360, 575, "International")
    c.drawRightString(545, 575, "Amount")

    c.setFont("Helvetica", 9)
    c.drawString(72, 558, "West Region")
    c.drawRightString(270, 558, "$300,000")
    c.drawString(360, 558, "Canada")
    c.drawRightString(545, 558, "$110,000")

    c.drawString(72, 541, "East Region")
    c.drawRightString(270, 541, "$250,000")
    c.drawString(360, 541, "UK")
    c.drawRightString(545, 541, "$95,000")

    c.showPage()
    c.save()


def _make_multipage_ledger_pdf(path: Path) -> None:
    """Create a 2-page continuation table with repeated headers."""
    c = canvas.Canvas(str(path), pagesize=letter)
    for page_idx, rows in enumerate([
        [("2025-01-05", "Office Supplies", "$420.00"), ("2025-01-12", "Software License", "$1,200.00"), ("2025-01-20", "Courier", "$85.00")],
        [("2025-02-01", "Cloud Hosting", "$950.00"), ("2025-02-14", "Audit Fee", "$4,500.00")],
    ]):
        y_start = 420 if page_idx == 0 else 720
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, y_start, "Date")
        c.drawString(180, y_start, "Description")
        c.drawRightString(520, y_start, "Amount")
        y = y_start - 20
        c.setFont("Helvetica", 10)
        for dt, desc, amt in rows:
            c.drawString(72, y, dt)
            c.drawString(180, y, desc)
            c.drawRightString(520, y, amt)
            y -= 18
        c.showPage()
    c.save()


def _make_scanned_bordered_table_pdf(path: Path) -> None:
    """Create an image-only scanned PDF with a clean bordered grid table for RasterLineStrategy + OCR."""
    img = Image.new("RGB", (1200, 900), "white")
    draw = ImageDraw.Draw(img)
    xs = [100, 500, 800, 1100]
    ys = [150, 240, 330, 420]
    for y in ys:
        draw.line([(xs[0], y), (xs[-1], y)], fill="black", width=4)
    for x in xs:
        draw.line([(x, ys[0]), (x, ys[-1])], fill="black", width=4)

    # Use default scaled text via reportlab rendered to raster for crisp readable OCR
    c = canvas.Canvas(str(path.with_suffix(".tmp.pdf")), pagesize=(600, 450))
    c.setLineWidth(2)
    for y in [375, 330, 285, 240]:
        c.line(50, y, 550, y)
    for x in [50, 250, 400, 550]:
        c.line(x, 375, x, 240)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(65, 348, "Item")
    c.drawString(270, 348, "Qty")
    c.drawString(420, 348, "Total")
    c.setFont("Helvetica", 14)
    c.drawString(65, 303, "Consulting")
    c.drawString(270, 303, "10")
    c.drawString(420, 303, "$2,500.00")
    c.drawString(65, 258, "Filing Fee")
    c.drawString(270, 258, "1")
    c.drawString(420, 258, "$350.00")
    c.showPage()
    c.save()

    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(path.with_suffix(".tmp.pdf")))
    pil = doc[0].render(scale=200 / 72.0).to_pil().convert("RGB")
    doc.close()
    pil.save(str(path), "PDF", resolution=200.0)
    path.with_suffix(".tmp.pdf").unlink()


class Milestone4TableExtractionTests(unittest.TestCase):
    def test_vector_bordered_table_with_merged_header_and_corrections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "bordered.pdf"
            _make_bordered_merged_pdf(pdf)

            res = extract_tables(pdf)
            self.assertEqual(len(res.tables), 1)
            tbl = res.tables[0]
            self.assertEqual(tbl.strategy, "vector_lines")
            self.assertEqual(tbl.row_count, 4)
            self.assertEqual(tbl.col_count, 3)

            # Verify merged cell at row 0, col 1 spanning 2 columns!
            merged_hdr = tbl.cell_at(0, 1)
            self.assertIsNotNone(merged_hdr)
            assert merged_hdr is not None
            self.assertEqual(merged_hdr.col_span, 2)
            self.assertIn("Fiscal Comparison", merged_hdr.text)

            # Verify SourceRef provenance on currency cell
            amt_cell = tbl.cell_at(2, 2)
            self.assertIsNotNone(amt_cell)
            assert amt_cell is not None
            self.assertEqual(amt_cell.data_type, "currency")
            self.assertIn("145,500.00", amt_cell.text)
            self.assertIsNotNone(amt_cell.source_ref)

            # Exercise interactive TableCorrectionSession (undo/redo, split, merge, config save/replay)
            model = analyze_pdf(str(pdf))
            sess = TableCorrectionSession(tbl, list(model.pages[0].words))
            sess.split_cell(0, 1)
            self.assertEqual(sess.table.cell_at(0, 1).col_span, 1)
            sess.undo()
            self.assertEqual(sess.table.cell_at(0, 1).col_span, 2)
            sess.redo()
            self.assertEqual(sess.table.cell_at(0, 1).col_span, 1)

            sess.reassign_cell_text(2, 0, "Cash and Cash Equivalents")
            self.assertEqual(sess.table.cell_at(2, 0).text, "Cash and Cash Equivalents")
            sess.set_cell_data_type(2, 1, "currency")

            cfg_path = Path(td) / "table_config.json"
            sess.save_config(cfg_path)
            replayed = TableCorrectionSession.apply_saved_config(cfg_path, model.pages[0], model.file_sha256)
            self.assertIsNotNone(replayed)
            assert replayed is not None
            self.assertEqual(replayed.col_count, 3)

    def test_borderless_financial_hierarchy_and_side_by_side_splitting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "borderless.pdf"
            _make_borderless_financial_and_side_by_side_pdf(pdf)

            res = extract_tables(pdf)
            # Should detect 3 distinct tables: top financial table + left Domestic + right International
            self.assertGreaterEqual(len(res.tables), 3, f"Got {len(res.tables)} tables: {[t.to_matrix() for t in res.tables]}")

            fin = res.tables[0]
            self.assertEqual(fin.col_count, 3)
            # Check indentation hierarchy (Audit Services indented deeper than Operating Revenue)
            op_cell = next((c for c in fin.cells if "Operating Revenue" in c.text), None)
            aud_cell = next((c for c in fin.cells if "Audit Services" in c.text), None)
            tot_cell = next((c for c in fin.cells if "Total Revenue" in c.text), None)
            self.assertIsNotNone(op_cell)
            self.assertIsNotNone(aud_cell)
            self.assertIsNotNone(tot_cell)
            assert op_cell and aud_cell and tot_cell
            self.assertGreater(aud_cell.indent_level, op_cell.indent_level)
            self.assertEqual(tot_cell.row_role, "grand_total")

            # Verify prose note was NOT swallowed into tables
            all_text = " ".join(c.text for t in res.tables for c in t.cells)
            self.assertNotIn("Explanatory Note", all_text)

    def test_multipage_table_joining_deduplicates_repeated_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "multipage.pdf"
            _make_multipage_ledger_pdf(pdf)

            res = extract_tables(pdf, join_multipage=True)
            self.assertEqual(len(res.tables), 1)
            joined = res.tables[0]
            self.assertEqual(joined.source_pages, [0, 1])
            self.assertTrue(joined.repeated_header_removed)
            # 1 header + 3 page-1 rows + 2 page-2 rows = 6 rows total
            self.assertEqual(joined.row_count, 6)
            # Confirm last row's SourceRef points to page 1 (physical page 2)!
            last_cell = joined.cell_at(5, 1)
            self.assertIsNotNone(last_cell)
            assert last_cell and last_cell.source_ref
            self.assertEqual(last_cell.source_ref.page_index, 1)

    def test_scanned_raster_line_table_with_ocr(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "scanned_grid.pdf"
            _make_scanned_bordered_table_pdf(pdf)

            res = extract_tables(pdf, ocr_if_scanned=True)
            self.assertGreaterEqual(len(res.tables), 1)
            tbl = res.tables[0]
            self.assertEqual(tbl.strategy, "raster_lines")
            self.assertEqual(tbl.row_count, 3)
            self.assertEqual(tbl.col_count, 3)
            joined_txt = " ".join(c.text for c in tbl.cells)
            self.assertIn("Consulting", joined_txt)
            self.assertIn("2,500.00", joined_txt)
            self.assertTrue(any(c.provenance == "ocr" for c in tbl.cells if c.text.strip()))


if __name__ == "__main__":
    unittest.main()
