"""Milestone 5 tests: Exact Decimal financial parsing, dash-safety, 22 types, 14 validation checks."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.financial import (
    FINANCIAL_DOCUMENT_TYPES,
    VALIDATION_CHECK_TYPES,
    analyze_financial_pdf,
    classify_financial_document,
    parse_financial_amount,
    parse_row_amounts_dash_safe,
    validate_financial_tables,
)
from workpaper_engine.document_intelligence.ir import BBox
from workpaper_engine.document_intelligence.tables import ExtractedCell, ExtractedTable


def _make_cell(r: int, c: int, txt: str, *, is_header: bool = False, role: str = "data") -> ExtractedCell:
    return ExtractedCell(
        row=r,
        col=c,
        row_span=1,
        col_span=1,
        text=txt,
        box=BBox(0.1 * c, 0.1 * r, 0.1 * (c + 1), 0.1 * (r + 1)),
        is_header=is_header,
        row_role=role,
    )


def _make_table(tid: str, rows: list[list[str]], roles: dict[int, str] | None = None) -> ExtractedTable:
    roles = roles or {}
    cells: list[ExtractedCell] = []
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            cells.append(_make_cell(r, c, val, is_header=(r == 0), role=roles.get(r, "header" if r == 0 else "data")))
    return ExtractedTable(
        table_id=tid,
        page_index=0,
        source_pages=[0],
        box=BBox(0.05, 0.05, 0.95, 0.90),
        row_count=len(rows),
        col_count=len(rows[0]),
        col_boundaries=[i / len(rows[0]) for i in range(len(rows[0]) + 1)],
        row_boundaries=[i / len(rows) for i in range(len(rows) + 1)],
        cells=cells,
        strategy="synthetic",
        confidence=1.0,
        header_rows=[0],
    )


class Milestone5FinancialIntelligenceTests(unittest.TestCase):
    def test_all_14_numeric_formats_six_states_and_dash_safety(self) -> None:
        cases = [
            ("1,234.56", "verified_positive", Decimal("1234.56"), 123456),
            ("$1,234.56", "verified_positive", Decimal("1234.56"), 123456),
            ("(1,234.56)", "verified_negative", Decimal("-1234.56"), -123456),
            ("( 1,234.56 )", "verified_negative", Decimal("-1234.56"), -123456),
            ("-1,234.56", "verified_negative", Decimal("-1234.56"), -123456),
            ("1,234.56-", "verified_negative", Decimal("-1234.56"), -123456),
            ("1,234.56 -", "verified_negative", Decimal("-1234.56"), -123456),
            ("$ (1,234.56)", "verified_negative", Decimal("-1234.56"), -123456),
            ("1.234,56", "verified_positive", Decimal("1234.56"), 123456),
            ("1 234,56", "verified_positive", Decimal("1234.56"), 123456),
            ("—", "missing", None, None),
            ("–", "missing", None, None),
            ("-0.00", "verified_zero", Decimal("0.00"), 0),
        ]
        for raw, exp_state, exp_dec, exp_cents in cases:
            p = parse_financial_amount(raw)
            self.assertEqual(p.state, exp_state, f"Failed state for {raw!r}: got {p.state}")
            self.assertEqual(p.amount, exp_dec, f"Failed Decimal for {raw!r}: got {p.amount}")
            self.assertEqual(p.amount_cents, exp_cents, f"Failed cents for {raw!r}")

        # Negative zero flag
        nz = parse_financial_amount("-0.00")
        self.assertTrue(nz.was_negative_zero)

        # CR/DR without explicit normal_balance MUST be ambiguous (never silently guessed!)
        cr_amb = parse_financial_amount("1,234.56 CR")
        self.assertEqual(cr_amb.state, "ambiguous")
        self.assertEqual(cr_amb.dr_cr, "CR")
        # With explicit normal_balance="DR", CR is negative!
        cr_ctx = parse_financial_amount("1,234.56 CR", normal_balance="DR")
        self.assertEqual(cr_ctx.state, "verified_negative")
        self.assertEqual(cr_ctx.amount, Decimal("-1234.56"))
        dr_ctx = parse_financial_amount("1,234.56 DR", normal_balance="DR")
        self.assertEqual(dr_ctx.state, "verified_positive")

        # Unreadable state
        unr = parse_financial_amount("$12,3X4.56")
        self.assertEqual(unr.state, "unreadable")

        # STRICT DASH-SAFETY: dash in col 1 MUST NEVER invert positive $8,175.00 in col 2!
        row_cells = [
            _make_cell(1, 0, "Consulting"),
            _make_cell(1, 1, "—"),
            _make_cell(1, 2, "$8,175.00"),
            _make_cell(1, 3, "—   $500.00"),  # Simulated OCR bleed of em-dash + space + amount
        ]
        parsed_row = parse_row_amounts_dash_safe(row_cells)
        self.assertEqual(parsed_row[1].state, "missing")
        self.assertEqual(parsed_row[2].state, "verified_positive")
        self.assertEqual(parsed_row[2].amount, Decimal("8175.00"))
        # Bled em-dash refuses to invert sign and flags ambiguous!
        self.assertEqual(parsed_row[3].state, "ambiguous")

        # Scale multiplier (in thousands)
        scaled = parse_financial_amount("$1,250", scale_multiplier=Decimal("1000"))
        self.assertEqual(scaled.scaled_amount, Decimal("1250000"))
        self.assertEqual(scaled.amount_cents, 125000000)

    def test_classify_all_22_financial_document_types(self) -> None:
        self.assertEqual(len(FINANCIAL_DOCUMENT_TYPES), 22)
        samples = {
            "balance_sheet": "Consolidated Balance Sheet (in thousands) Total Assets Total Liabilities Stockholders' Equity",
            "income_statement": "Income Statement For the Year Ended Dec 31, 2025 Gross Profit Operating Income Net Income",
            "cash_flow_statement": "Statement of Cash Flows Operating Activities Investing Activities Financing Activities",
            "statement_of_equity": "Statement of Changes in Stockholders' Equity Retained Earnings Additional Paid-in Capital",
            "trial_balance": "Adjusted Trial Balance Account Debit Credit",
            "general_ledger": "General Ledger Detail Account Ledger Journal Entry Posting Date Running Balance",
            "bank_statement": "Bank Statement Checking Account Beginning Balance Deposits Withdrawals Ending Balance",
            "credit_card_statement": "Credit Card Statement Cardmember Minimum Payment Due New Balance Credit Limit APR",
            "brokerage_statement": "Brokerage Statement Portfolio Summary Cost Basis Market Value Unrealized Gain Dividends",
            "ar_aging": "Accounts Receivable Aging A/R Aging 1-30 31-60 61-90 Over 90",
            "ap_aging": "Accounts Payable Aging A/P Aging 1-30 31-60 61-90 Over 90",
            "payroll_register": "Payroll Register Pay Period Gross Pay Net Pay FICA Withholding",
            "depreciation_schedule": "Depreciation Schedule MACRS Useful Life Method Current Depreciation Accumulated Depreciation",
            "fixed_asset_schedule": "Fixed Asset Schedule Acquisition Date Disposals Net Book Value",
            "loan_amortization_schedule": "Loan Amortization Schedule Payment Principal Interest Ending Balance",
            "invoice": "Invoice #1045 Bill To Due Date Amount Due",
            "vendor_bill": "Vendor Bill Remit Payment To Vendor Due Date",
            "receipt": "Sales Receipt Thank you for your purchase Subtotal Sales Tax Paid",
            "purchase_order": "Purchase Order P.O. Number Ship To Authorized By Qty",
            "expense_report": "Expense Report Reimbursement Request Employee Category Merchant Mileage",
            "tax_workpaper": "Tax Workpaper Schedule M-1 Book-to-Tax Prepared By Taxable Income Book Income",
            "financial_statement_notes": "Notes to the Consolidated Financial Statements Note 1 - Summary of Significant Accounting Policies",
        }
        for expected_type, sample_text in samples.items():
            res = classify_financial_document(sample_text)
            self.assertEqual(res.primary_type, expected_type, f"Expected {expected_type}, got {res.primary_type}")

    def test_all_14_validation_checks_catch_seeded_errors_and_never_auto_waive(self) -> None:
        self.assertEqual(len(VALIDATION_CHECK_TYPES), 14)

        # Table 1: Comparative statement with footing error, cross-foot error, subtotal error,
        # grand total error, comparative $ change error, % change error, sign flip, and $1 rounding diff
        t_comp = _make_table(
            "t_comp",
            [
                ["Account", "2024", "2025", "Total", "$ Change", "% Change"],
                ["1000 Audit", "100.00", "150.00", "250.00", "50.00", "50.00%"],
                ["1010 Tax", "200.00", "-50.00", "160.00", "-240.00", "-10.00%"],  # cross-foot (150!=160), $chg (-250!=-240), %chg (-125%!=-10%), sign flip!
                ["Subtotal Operating", "301.00", "125.00", "410.00", "-190.00", "0.00%"],  # col 1 rounding ($1), col 2 subtotal error ($25)
                ["2000 Advisory", "50.00", "50.00", "100.00", "0.00", "0.00%"],
                ["Subtotal Other", "50.00", "50.00", "100.00", "0.00", "0.00%"],
                ["Grand Total", "400.00", "175.00", "510.00", "-190.00", "0.00%"],  # col 1 grand total error (351 != 400)
            ],
            roles={3: "subtotal", 5: "subtotal", 6: "grand_total"},
        )

        # Table 2: Simple column footing error (no subtotals)
        t_foot = _make_table(
            "t_foot",
            [
                ["Expense", "Amount"],
                ["Rent", "$1,000.00"],
                ["Utilities", "$250.00"],
                ["Total", "$1,300.00"],  # $50 footing error!
            ],
            roles={3: "grand_total"},
        )

        # Table 3: Beginning-to-ending bank reconciliation + duplicates + sequence gap + date disorder
        t_bank = _make_table(
            "t_bank",
            [
                ["Date", "Check No.", "Description", "Amount"],
                ["2025-01-01", "", "Beginning Balance", "$1,000.00"],
                ["2025-01-05", "1001", "Deposit", "$500.00"],
                ["2025-01-05", "1001", "Deposit", "$500.00"],  # Duplicate transaction!
                ["2025-01-03", "1003", "Withdrawal", "$200.00"],  # Out-of-order date + missing check 1002!
                ["2025-02-05", "", "Ending Balance", "$1,900.00"],  # Recon error (1000+500+500-200=1800 != 1900) + out of period!
            ],
        )

        # Table 4: Unbalanced trial balance
        t_tb = _make_table(
            "t_tb",
            [
                ["Account", "Debit", "Credit"],
                ["1000 Cash", "$5,000.00", "—"],
                ["3000 Equity", "—", "$4,950.00"],
                ["Total", "$5,000.00", "$4,950.00"],  # $50 out of balance!
            ],
            roles={3: "grand_total"},
        )

        # Page 2 of 3 missing in full_text!
        res = validate_financial_tables(
            [t_comp, t_foot, t_bank, t_tb],
            full_text="Trial Balance\nPage 1 of 3\nPage 3 of 3",
            statement_period=("2025-01-01", "2025-01-31"),
        )

        found_types = {d.check_type for d in res.discrepancies}
        for required_check in VALIDATION_CHECK_TYPES:
            self.assertIn(required_check, found_types, f"Check {required_check} did not fire! Found: {sorted(found_types)}")
        # Ensure zero discrepancies are auto-waived
        for d in res.discrepancies:
            self.assertEqual(d.review_status, "open")

    def test_end_to_end_pdf_financial_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "income_stmt.pdf"
            c = canvas.Canvas(str(pdf), pagesize=letter)
            c.setFont("Helvetica-Bold", 12)
            c.drawString(72, 740, "Income Statement (in thousands)")
            c.setFont("Helvetica-Bold", 10)
            c.drawString(72, 705, "Account")
            c.drawRightString(420, 705, "2024")
            c.drawRightString(520, 705, "2025")
            c.setFont("Helvetica", 10)
            c.drawString(72, 685, "Audit Revenue")
            c.drawRightString(420, 685, "$400.00")
            c.drawRightString(520, 685, "$500.00")
            c.drawString(72, 667, "Tax Revenue")
            c.drawRightString(420, 667, "$300.00")
            c.drawRightString(520, 667, "$350.00")
            c.setFont("Helvetica-Bold", 10)
            c.drawString(72, 649, "Total Revenue")
            c.drawRightString(420, 649, "$700.00")
            c.drawRightString(520, 649, "$800.00")  # Intentional $50 footing error in 2025!
            c.showPage()
            c.save()

            res = analyze_financial_pdf(pdf)
            self.assertEqual(res.classification.primary_type, "income_statement")
            self.assertEqual(res.classification.scale_multiplier, Decimal("1000"))
            foot_errs = [d for d in res.discrepancies if d.check_type == "column_footing"]
            self.assertEqual(len(foot_errs), 1)
            self.assertEqual(foot_errs[0].expected_amount, Decimal("850.00"))
            self.assertEqual(foot_errs[0].observed_amount, Decimal("800.00"))
            self.assertEqual(foot_errs[0].difference, Decimal("-50.00"))


if __name__ == "__main__":
    unittest.main()
