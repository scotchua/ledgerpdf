"""Milestone 25 regression tests: Tax year vs prep/print/filing/payment dates, all 19 forms x revisions, cross-box checks & duplicates."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.tax_forms import (
    FORM_REVISION_REGISTRY,
    SUPPORTED_TAX_FORMS,
    detect_duplicate_and_multipage_tax_forms,
    recognize_tax_form_pdf,
    recognize_tax_form_text,
)


class Milestone25TaxRecognitionTests(unittest.TestCase):
    def test_codex_audit_2024_w2_with_2026_preparation_date(self) -> None:
        """Codex's exact audit case: a 2024 W-2 containing a 2026 preparation date MUST classify as 2024, NEVER 2026!"""
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "w2_2024_prep_2026.pdf"
            c = canvas.Canvas(str(pdf), pagesize=letter)
            c.setFont("Helvetica-Bold", 13)
            c.drawString(72, 750, "Form W-2 Wage and Tax Statement 2024")
            c.setFont("Helvetica", 10)
            c.drawString(72, 730, "Prepared: 02/14/2026   Printed on: 02/15/2026   Filed: 02/16/2026")
            c.drawString(72, 710, "Payment Date: 01/31/2025   Employee SSN: 123-45-6789")
            c.drawString(72, 685, "Box 1 Wages, tips, other compensation $92,000.00")
            c.drawString(72, 665, "Box 2 Federal income tax withheld $14,500.00")
            c.drawString(72, 645, "Box 3 Social security wages $92,000.00")
            c.drawString(72, 625, "Box 4 Social security tax withheld $5,704.00")
            c.drawString(72, 605, "Box 5 Medicare wages and tips $92,000.00")
            c.drawString(72, 585, "Box 6 Medicare tax withheld $1,334.00")
            c.showPage()
            c.save()

            res = recognize_tax_form_pdf(pdf)
            self.assertEqual(res.form_type, "W-2")
            self.assertEqual(res.tax_year, 2024)
            self.assertTrue(res.revision_verified)
            self.assertFalse(res.tax_year_ambiguous)
            self.assertIn("02/14/2026", " ".join(res.other_dates["preparation_date"]))
            self.assertIn("02/15/2026", " ".join(res.other_dates["printing_date"]))
            self.assertIn("02/16/2026", " ".join(res.other_dates["filing_date"]))
            self.assertIn("01/31/2025", " ".join(res.other_dates["payment_date"]))
            self.assertEqual(len(res.cross_box_findings), 0)
            self.assertNotIn("123-45-6789", str(res.to_dict()))

    def test_ambiguous_missing_and_unsupported_revisions_refused(self) -> None:
        # 1. Conflicting tax years -> explicit ambiguity refusal
        amb = recognize_tax_form_text(
            "Tax Year 2024\nTax Year 2025\nForm 1099-INT Interest Income\nBox 1 Interest income $500.00"
        )
        self.assertTrue(amb.tax_year_ambiguous)
        self.assertFalse(amb.revision_verified)
        self.assertTrue(amb.refused_unknown_revision)
        self.assertEqual(len(amb.boxes), 0)

        # 2. Missing tax year -> NEVER verified!
        miss = recognize_tax_form_text("Form 1099-NEC Nonemployee Compensation\nPrepared: 03/01/2025\nBox 1 Nonemployee compensation $10,000.00")
        self.assertIsNone(miss.tax_year)
        self.assertFalse(miss.revision_verified)
        self.assertTrue(miss.refused_unknown_revision)

        # 3. Unverified future year (2026) -> refused because not in FORM_REVISION_REGISTRY!
        fut = recognize_tax_form_text("Form W-2 Wage and Tax Statement 2026\nBox 1 Wages, tips, other compensation $50,000.00")
        self.assertEqual(fut.tax_year, 2026)
        self.assertFalse(fut.revision_verified)
        self.assertTrue(fut.refused_unknown_revision)

    def test_cross_box_consistency_validations_and_duplicate_detection(self) -> None:
        # W-2 with withholding > wages and wrong SS tax
        bad_w2 = recognize_tax_form_text(
            "Form W-2 Wage and Tax Statement 2024\n"
            "Box 1 Wages, tips, other compensation $50,000.00\n"
            "Box 2 Federal income tax withheld $60,000.00\n"
            "Box 3 Social security wages $50,000.00\n"
            "Box 4 Social security tax withheld $1,000.00\n"
        )
        rule_ids = {f.rule_id for f in bad_w2.cross_box_findings}
        self.assertIn("w2_withholding_exceeds_wages", rule_ids)
        self.assertIn("w2_ss_tax_rate_mismatch", rule_ids)

        # 1099-DIV where qualified > ordinary
        bad_div = recognize_tax_form_text(
            "Form 1099-DIV Dividends and Distributions 2025\n"
            "Box 1a Total ordinary dividends $1,000.00\n"
            "Box 1b Qualified dividends $1,500.00\n"
        )
        self.assertIn("1099div_qualified_exceeds_ordinary", {f.rule_id for f in bad_div.cross_box_findings})

        # Duplicate detection across identical W-2s
        w2_a = recognize_tax_form_text("Form W-2 Wage and Tax Statement 2025\nBox 1 Wages, tips, other compensation $75,000.00")
        w2_b = recognize_tax_form_text("Form W-2 Wage and Tax Statement 2025\nBox 1 Wages, tips, other compensation $75,000.00")
        pkt = detect_duplicate_and_multipage_tax_forms([w2_a, w2_b])
        self.assertEqual(len(pkt["duplicateGroups"]), 1)

    def test_every_supported_form_and_revision_in_registry_verifies(self) -> None:
        self.assertEqual(len(SUPPORTED_TAX_FORMS), 19)
        for form_type in SUPPORTED_TAX_FORMS:
            for yr in (2023, 2024, 2025):
                self.assertIn((form_type, yr), FORM_REVISION_REGISTRY)
                spec = FORM_REVISION_REGISTRY[(form_type, yr)]
                self.assertTrue(spec.irs_source_ref.startswith("https://www.irs.gov/"))
                first_box, (lbl, _, _) = next(iter(spec.boxes.items()))
                prefix = "Line" if form_type in ("1040", "1065", "1120", "1120-S", "1041", "1095-A") else "Box"
                hdr = f"Schedule K-1 (Form {form_type.split('(')[1].rstrip(')')}) {yr}" if form_type.startswith("K-1") else f"Form {form_type} {yr}"
                sample = f"{hdr}\nPrepared: 03/15/2026\n{prefix} {first_box} {lbl} $12,345.67"
                res = recognize_tax_form_text(sample)
                self.assertEqual(res.form_type, form_type, f"Mismatch for {form_type} {yr}")
                self.assertEqual(res.tax_year, yr, f"Prep date 2026 polluted tax_year for {form_type} {yr}!")
                self.assertTrue(res.revision_verified)
                self.assertEqual(res.boxes[0].parsed_amount.amount, Decimal("12345.67"))


if __name__ == "__main__":
    unittest.main()
