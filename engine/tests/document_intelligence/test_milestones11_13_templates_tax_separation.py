"""Milestones 11-13 tests: Accounting Templates + drift refusal, all 19 US Tax Forms + PII redaction, and Intelligent Separation."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import openpyxl
from pypdf import PdfReader
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.ir import BBox
from workpaper_engine.document_intelligence.separation import (
    BOUNDARY_CUES,
    SeparationReviewSession,
    detect_document_boundaries,
)
from workpaper_engine.document_intelligence.tax_forms import (
    SUPPORTED_TAX_FORMS,
    recognize_tax_form_pdf,
    recognize_tax_form_text,
    redact_tax_pii,
)
from workpaper_engine.document_intelligence.templates import (
    ExtractionTemplate,
    TemplateAnchor,
    TemplateFieldSpec,
    apply_template,
    export_template_batch_to_excel,
)


def _make_vendor_invoice_pdf(path: Path, *, invoice_no: str, amount: str, shift_y: float = 0.0) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740 - shift_y, "ACME AUDIT SUPPLY INVOICE")
    c.setFont("Helvetica", 11)
    c.drawString(72, 700 - shift_y, "Invoice Number:")
    c.drawString(200, 700 - shift_y, invoice_no)
    c.drawString(72, 675 - shift_y, "Total Due:")
    c.drawString(200, 675 - shift_y, amount)
    c.showPage()
    c.save()


def _make_w2_pdf(path: Path, tax_year: int = 2025) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, f"Form W-2 Wage and Tax Statement {tax_year}")
    c.setFont("Helvetica", 10)
    c.drawString(72, 715, "[X] CORRECTED   Employee SSN: 123-45-6789   Employer EIN: 12-3456789")
    c.drawString(72, 690, "Box 1 Wages, tips, other compensation $95,400.00")
    c.drawString(72, 670, "Box 2 Federal income tax withheld $14,250.50")
    c.drawString(72, 650, "Box 3 Social security wages $95,400.00")
    c.showPage()
    c.save()


def _make_mixed_tax_packet_pdf(path: Path) -> None:
    """5-page packet: W-2 (p1), blank separator (p2), 2-page Bank Statement (p3-p4 with continuation), Form 1099-INT (p5)."""
    c = canvas.Canvas(str(path), pagesize=letter)
    # Page 1: Form W-2
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, "Form W-2 Wage and Tax Statement 2025")
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Box 1 Wages, tips, other compensation $88,000.00")
    c.showPage()

    # Page 2: Blank separator page
    c.showPage()

    # Page 3: Bank Statement Page 1 of 2
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, "First National Bank — Checking Account Statement")
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Account Number: XXXX-4412   Page 1 of 2")
    c.drawString(72, 690, "Beginning Balance $10,000.00   Deposits $2,000.00")
    c.showPage()

    # Page 4: Bank Statement Page 2 of 2 (continuation!)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, "First National Bank — Checking Account Statement")
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Account Number: XXXX-4412   Page 2 of 2 Continued")
    c.drawString(72, 690, "Ending Balance $12,000.00")
    c.showPage()

    # Page 5: Form 1099-INT
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, "Form 1099-INT Interest Income 2025")
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Page 1 of 1   Box 1 Interest income $1,420.75")
    c.showPage()
    c.save()


class Milestones11to13Tests(unittest.TestCase):
    def test_milestone11_templates_drift_refusal_and_batch_excel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            inv_ok = td_p / "inv_ok.pdf"
            inv_drifted = td_p / "inv_drifted.pdf"
            _make_vendor_invoice_pdf(inv_ok, invoice_no="INV-2025-001", amount="$4,250.00", shift_y=0.0)
            _make_vendor_invoice_pdf(inv_drifted, invoice_no="INV-2025-002", amount="$9,999.00", shift_y=180.0)  # Huge layout drift!

            tpl = ExtractionTemplate(
                template_id="acme_inv",
                name="Acme Audit Invoice",
                version="1.0.0",
                document_type="invoice",
                match_keywords=["ACME AUDIT SUPPLY", "Invoice Number"],
                anchors=[
                    TemplateAnchor("title", "ACME AUDIT SUPPLY", BBox(0.11, 0.04, 0.55, 0.09), max_drift=0.08),
                    TemplateAnchor("inv_lbl", "Invoice Number:", BBox(0.11, 0.09, 0.30, 0.14), max_drift=0.08),
                ],
                fields=[
                    TemplateFieldSpec("invoice_no", "text", region=BBox(0.30, 0.095, 0.60, 0.128), required=True, regex_validator=r"^INV-\d{4}-\d{3}$"),
                    TemplateFieldSpec("total_due", "currency", region=BBox(0.30, 0.132, 0.60, 0.160), required=True, min_amount="0.01"),
                ],
            )
            # Round-trip JSON save/load
            tpl_json = td_p / "acme.tpl.json"
            tpl.save(tpl_json)
            loaded = ExtractionTemplate.load(tpl_json)

            res_ok = apply_template(inv_ok, loaded)
            self.assertFalse(res_ok.refused)
            self.assertEqual(res_ok.status, "extracted")
            self.assertEqual(res_ok.fields["invoice_no"].parsed_value, "INV-2025-001")
            self.assertEqual(res_ok.fields["total_due"].parsed_value, "4250.00")

            # Drifted document MUST be refused!
            res_drift = apply_template(inv_drifted, loaded)
            self.assertTrue(res_drift.refused)
            self.assertEqual(res_drift.status, "drift_detected")
            self.assertGreaterEqual(len(res_drift.drift_details), 1)

            # Consolidated Excel export
            out_xlsx = export_template_batch_to_excel([res_ok, res_drift], td_p / "batch.xlsx")
            wb = openpyxl.load_workbook(str(out_xlsx))
            ws = wb["Consolidated_Extract"]
            self.assertEqual(ws["D2"].value, "extracted")
            self.assertEqual(ws["E3"].value, "YES")

    def test_milestone12_all_19_tax_forms_unknown_revision_refusal_and_pii_redaction(self) -> None:
        self.assertEqual(len(SUPPORTED_TAX_FORMS), 19)

        # Verify all 19 forms recognize accurately
        samples = {
            "W-2": "Form W-2 Wage and Tax Statement 2025 Box 1 Wages, tips, other compensation $80,000.00",
            "W-3": "Form W-3 Transmittal of Wage and Tax Statements 2025 Box 1 Wages, tips $500,000.00",
            "1099-INT": "Form 1099-INT Interest Income 2025 Box 1 Interest income $312.40",
            "1099-DIV": "Form 1099-DIV Dividends and Distributions 2025 Box 1a Total ordinary dividends $1,200.00",
            "1099-NEC": "Form 1099-NEC Nonemployee Compensation 2025 Box 1 Nonemployee compensation $15,000.00",
            "1099-MISC": "Form 1099-MISC Miscellaneous Information 2025 Box 1 Rents $24,000.00",
            "1099-R": "Form 1099-R Distributions From Pensions 2025 Box 1 Gross distribution $32,000.00",
            "1099-B": "Form 1099-B Proceeds From Broker 2025 Box 1d Proceeds $45,100.00",
            "1098": "Form 1098 Mortgage Interest Statement 2025 Box 1 Mortgage interest received $11,850.00",
            "1098-T": "Form 1098-T Tuition Statement 2025 Box 1 Payments received for qualified tuition $18,500.00",
            "1095-A": "Form 1095-A Health Insurance Marketplace Statement 2025 Line 33A Annual Enrollment Premiums $7,200.00",
            "K-1 (1065)": "Schedule K-1 (Form 1065) Partner's Share of Income 2025 Box 1 Ordinary business income $64,000.00",
            "K-1 (1120-S)": "Schedule K-1 (Form 1120-S) Shareholder's Share of Income 2025 Box 1 Ordinary business income $92,000.00",
            "K-1 (1041)": "Schedule K-1 (Form 1041) Beneficiary's Share of Income 2025 Box 1 Interest income $4,100.00",
            "1040": "Form 1040 U.S. Individual Income Tax Return 2025 Line 11 Adjusted gross income $145,000.00",
            "1065": "Form 1065 U.S. Return of Partnership Income 2025 Line 22 Ordinary business income $210,000.00",
            "1120": "Form 1120 U.S. Corporation Income Tax Return 2025 Line 30 Taxable income $400,000.00",
            "1120-S": "Form 1120-S U.S. Income Tax Return for an S Corporation 2025 Line 21 Ordinary business income $310,000.00",
            "1041": "Form 1041 U.S. Income Tax Return for Estates and Trusts 2025 Line 9 Total income $55,000.00",
        }
        for exp_form, txt in samples.items():
            r = recognize_tax_form_text(txt)
            self.assertEqual(r.form_type, exp_form, f"Expected {exp_form}, got {r.form_type}")
            self.assertTrue(r.revision_verified)
            self.assertGreaterEqual(len(r.boxes), 1, f"No boxes extracted for {exp_form}")

        # Unknown revision year (2016) MUST be refused!
        old_res = recognize_tax_form_text("Form W-2 Wage and Tax Statement 2016 Box 1 Wages $50,000.00")
        self.assertTrue(old_res.refused_unknown_revision)
        self.assertEqual(len(old_res.boxes), 0)

        # End-to-end PDF + strict PII redaction check
        with tempfile.TemporaryDirectory() as td:
            w2_pdf = Path(td) / "w2.pdf"
            _make_w2_pdf(w2_pdf, tax_year=2025)
            res = recognize_tax_form_pdf(w2_pdf)
            self.assertEqual(res.form_type, "W-2")
            self.assertTrue(res.flags["corrected"])
            b1 = next(b for b in res.boxes if b.box_number == "1")
            self.assertEqual(b1.parsed_amount.amount, Decimal("95400.00"))
            # Confirm SSN/EIN never leak into summary or serialized dict!
            dumped = str(res.to_dict())
            self.assertNotIn("123-45-6789", dumped)
            self.assertNotIn("12-3456789", dumped)
            self.assertEqual(redact_tax_pii("SSN 123-45-6789 EIN 12-3456789"), "SSN [REDACTED-SSN] EIN [REDACTED-EIN]")

    def test_milestone13_intelligent_separation_and_review_export(self) -> None:
        self.assertEqual(len(BOUNDARY_CUES), 13)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            packet = td_p / "client_packet.pdf"
            _make_mixed_tax_packet_pdf(packet)

            sep = detect_document_boundaries(packet)
            # Expect 3 logical documents: W-2 (p0), Bank Statement (p2, p3 with p1 blank excluded!), 1099-INT (p4)
            self.assertEqual(len(sep.groups), 3, f"Groups: {[g.to_dict() for g in sep.groups]}")
            self.assertEqual(sep.groups[0].page_indices, [0])
            self.assertEqual(sep.groups[1].page_indices, [2, 3])
            self.assertEqual(sep.groups[1].excluded_blank_pages, [1])
            self.assertEqual(sep.groups[2].page_indices, [4])

            # Reviewer operations + bookmark & split exports
            sess = SeparationReviewSession(sep)
            sess.confirm_group(sep.groups[0].group_id)
            sess.rename_group(sep.groups[1].group_id, "First National Bank Jan 2025")

            bm_pdf = sess.export_bookmarked_copy(td_p / "bookmarked.pdf")
            self.assertEqual(len(PdfReader(str(bm_pdf)).pages), 5)

            exp = sess.export_split_packets(td_p / "split_out", organize_by_category=True)
            self.assertEqual(len(exp["documents"]), 3)
            self.assertTrue(Path(exp["inventoryJson"]).exists())
            self.assertTrue(Path(exp["inventoryCsv"]).exists())
            # Original packet untouched (5 pages)
            self.assertEqual(len(PdfReader(str(packet)).pages), 5)


if __name__ == "__main__":
    unittest.main()
