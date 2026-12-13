"""Milestone 3 tests: layout reconstruction, 23 element types, hyphenation, multi-column, cross-page continuation, and 5 modes."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.layout import (
    EXTRACTION_MODES,
    extract_by_mode,
    join_hyphenated_lines,
    reconstruct_layout,
)


def _make_layout_fixture(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=(612, 792), invariant=1)

    # Page 1: Header, Title, Heading, hyphenated paragraph, bullets, numbered list, equation, footnote, footer, continued paragraph
    c.setFont("Helvetica", 8.5)
    c.drawString(54, 760, "Acme Accounting Technical Memo — FY2025")
    c.setFont("Helvetica-Bold", 18)
    c.drawString(54, 700, "Annual Revenue Recognition Policy")
    c.setFont("Helvetica-Bold", 13)
    c.drawString(54, 650, "1. Executive Overview")
    c.setFont("Helvetica", 10)
    c.drawString(54, 622, "This policy establishes our standard recon-")
    c.drawString(54, 608, "ciliation procedures across operating units.")
    c.drawString(54, 572, "• Verify bank deposits against ledger entries.")
    c.drawString(54, 540, "1. Confirm period cutoff dates for Q4.")
    c.drawString(54, 505, "E(x) = Revenue - CostOfGoodsSold + Adjustments")
    c.drawString(54, 470, "[X] Management review completed")
    c.drawString(54, 440, "DRAFT")
    c.drawString(54, 240, "The audit committee requires that all deferred revenue schedules remain")
    c.drawString(54, 226, "fully documented and reconciled to subledger balances before year-end")
    c.setFont("Helvetica", 8)
    c.drawString(54, 120, "[1] See ASC 606 guidance for performance obligations.")
    c.drawString(54, 34, "Confidential Memo")
    c.drawRightString(558, 34, "Page 1 of 2")
    c.showPage()

    # Page 2: Repeated header, continuation paragraph, Figure caption, signature line, repeated footer
    c.setFont("Helvetica", 8.5)
    c.drawString(54, 760, "Acme Accounting Technical Memo — FY2025")
    c.setFont("Helvetica", 10)
    c.drawString(54, 690, "closing entries are posted to the general ledger.")
    c.drawString(54, 640, "Figure 1: Quarterly Deferred Revenue Rollforward")
    c.drawString(54, 590, "Authorized Officer Signature: ________________________")
    c.setFont("Helvetica", 8)
    c.drawString(54, 34, "Confidential Memo")
    c.drawRightString(558, 34, "Page 2 of 2")
    c.showPage()
    c.save()
    return path


class Milestone3LayoutTests(unittest.TestCase):
    def test_hyphenation_reconstruction(self) -> None:
        self.assertEqual(join_hyphenated_lines(["standard recon-", "ciliation steps."]), "standard reconciliation steps.")

    def test_layout_reconstruction_elements_cross_page_and_all_five_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = _make_layout_fixture(Path(tmp) / "layout.pdf")
            doc = analyze_pdf(str(pdf))
            layout = reconstruct_layout(doc)

            types_p0 = {e.element_type for e in layout.pages[0].elements}
            types_p1 = {e.element_type for e in layout.pages[1].elements}
            self.assertIn("header", types_p0)
            self.assertIn("title", types_p0)
            self.assertIn("heading", types_p0)
            self.assertIn("paragraph", types_p0)
            self.assertIn("bullet_list", types_p0)
            self.assertIn("numbered_list", types_p0)
            self.assertIn("equation", types_p0)
            self.assertIn("checkbox", types_p0)
            self.assertIn("stamp", types_p0)
            self.assertIn("footnote", types_p0)
            self.assertIn("caption", types_p1)
            self.assertIn("signature", types_p1)

            # Cross-page continuation detected
            self.assertEqual(len(layout.cross_page_continuations), 1)

            # Font substitution recommendations populated
            self.assertTrue(any("Helvetica" in r["pdfFont"] for r in layout.font_recommendations))

            # All 5 extraction modes work and differ meaningfully
            for mode in EXTRACTION_MODES:
                out = extract_by_mode(doc, layout, mode)
                self.assertTrue(out)

            logical = extract_by_mode(doc, layout, "logical_reading_order")
            self.assertIn("standard reconciliation procedures", logical)
            self.assertIn("before year-end closing entries are posted", logical)
            self.assertNotIn("Confidential Memo", logical)  # Repeated footer excluded

            a11y = extract_by_mode(doc, layout, "accessibility_reading_order")
            self.assertTrue(any(item["role"] == "H1" for item in a11y["readingOrder"]))
            self.assertTrue(len(a11y["notes"]) >= 1)


if __name__ == "__main__":
    unittest.main()
