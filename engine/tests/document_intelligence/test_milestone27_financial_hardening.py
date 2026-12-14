"""Milestone 27 tests: Unicode minus, sub-cent precision, OCR ambiguity refusal, contextual DR/CR, and expanded accounting checks."""

from __future__ import annotations

import unittest
from decimal import Decimal

from workpaper_engine.document_intelligence.financial import (
    FinancialDiscrepancy,
    parse_financial_amount,
)
from workpaper_engine.document_intelligence.financial_hardening import (
    merge_preserving_reviewer_decisions,
    screen_material_variances,
    validate_balance_sheet_equation,
    validate_cash_flow_reconciliation,
    validate_missing_periods_and_carryforwards,
    validate_retained_earnings_rollforward,
    validate_tax_form_relationship,
)
from workpaper_engine.document_intelligence.ir import BBox
from workpaper_engine.document_intelligence.tables import ExtractedCell, ExtractedTable
from workpaper_engine.document_intelligence.tax_forms import recognize_tax_form_text


class Milestone27FinancialHardeningTests(unittest.TestCase):
    def test_unicode_minus_sub_cent_ocr_ambiguity_and_contextual_drcr(self) -> None:
        # Unicode minus (U+2212) leading & trailing
        u1 = parse_financial_amount("−1,234.56")
        self.assertEqual(u1.state, "verified_negative")
        self.assertEqual(u1.amount, Decimal("-1234.56"))
        u2 = parse_financial_amount("$1,234.56−")
        self.assertEqual(u2.state, "verified_negative")
        self.assertEqual(u2.amount, Decimal("-1234.56"))

        # Exact sub-cent precision preserved without rounding loss!
        sub = parse_financial_amount("$0.0025")
        self.assertEqual(sub.state, "verified_positive")
        self.assertEqual(sub.amount, Decimal("0.0025"))

        # OCR digit/letter ambiguities MUST be marked ambiguous, NEVER silently coerced!
        for amb_raw in ("$1,O00.00", "$1,23l.56", "$S00.00"):
            pa = parse_financial_amount(amb_raw)
            self.assertEqual(pa.state, "ambiguous", f"Expected ambiguous for {amb_raw!r}, got {pa.state}")
            self.assertIsNone(pa.amount)

        # Separated DR/CR without context -> ambiguous; WITH contextual account_label -> resolved accurately!
        no_ctx = parse_financial_amount("500.00   CR")
        self.assertEqual(no_ctx.state, "ambiguous")

        cash_cr = parse_financial_amount("500.00   CR", account_label="1000 Cash")
        self.assertEqual(cash_cr.state, "verified_negative")
        self.assertEqual(cash_cr.amount, Decimal("-500.00"))

        rev_cr = parse_financial_amount("500.00   CR", account_label="4000 Audit Revenue")
        self.assertEqual(rev_cr.state, "verified_positive")
        self.assertEqual(rev_cr.amount, Decimal("500.00"))

    def test_expanded_statement_validations_and_reviewer_preservation(self) -> None:
        # 1. Balance sheet equation (Assets != Liabilities + Equity)
        rows = [
            ["Account", "2025"],
            ["Total Assets", "$100,000.00"],
            ["Total Liabilities", "$60,000.00"],
            ["Total Equity", "$35,000.00"],  # $5,000 out of balance!
        ]
        cells = [
            ExtractedCell(r, c, 1, 1, val, BBox(0.1 * c, 0.1 * r, 0.1 * (c + 1), 0.1 * (r + 1)), is_header=(r == 0))
            for r, row in enumerate(rows) for c, val in enumerate(row)
        ]
        bs = ExtractedTable("bs", 0, [0], BBox(0, 0, 1, 1), len(rows), 2, [0, 0.5, 1], [0, 0.25, 0.5, 0.75, 1], cells, "syn", 1.0, header_rows=[0])
        bs_f = validate_balance_sheet_equation(bs)
        self.assertEqual(len(bs_f), 1)
        self.assertEqual(bs_f[0].difference, Decimal("5000.00"))

        # 2. Retained earnings roll-forward
        re_f = validate_retained_earnings_rollforward(
            beginning_re=Decimal("50000"), net_income=Decimal("20000"), dividends=Decimal("5000"), reported_ending_re=Decimal("64000")
        )
        self.assertEqual(len(re_f), 1)
        self.assertEqual(re_f[0].difference, Decimal("-1000"))

        # 3. Cash flow reconciliation
        cf_f = validate_cash_flow_reconciliation(
            operating=Decimal("10000"), investing=Decimal("-4000"), financing=Decimal("-1000"),
            reported_net_change=Decimal("4500"), beginning_cash=Decimal("20000"), reported_ending_cash=Decimal("24500"),
        )
        self.assertEqual(len(cf_f), 2)

        # 4. Missing periods & broken carryforwards
        mp_f = validate_missing_periods_and_carryforwards(
            period_headers=["FY 2022", "FY 2023", "FY 2025", "Q1", "Q2", "Q4"],
            period_balances=[("2024", Decimal("100"), Decimal("250")), ("2025", Decimal("275"), Decimal("400"))],
        )
        types = {f.check_type for f in mp_f}
        self.assertIn("missing_periods", types)
        self.assertIn("broken_carryforwards", types)

        # 5. Tax form relationship tie-out
        w2 = recognize_tax_form_text("Form W-2 Wage and Tax Statement 2025\nBox 1 Wages, tips, other compensation $90,000.00")
        tx_f = validate_tax_form_relationship(financial_label="Payroll Wages", financial_amount=Decimal("92500.00"), tax_result=w2, tax_box_number="1")
        self.assertEqual(len(tx_f), 1)
        self.assertEqual(tx_f[0].difference, Decimal("2500.00"))

        # 6. Material variance screening
        var_f = screen_material_variances([("Travel Expense", Decimal("10000"), Decimal("16000"))])
        self.assertEqual(len(var_f), 1)

        # 7. Reviewer decision preservation (resolved/waived & unrelated open findings MUST survive re-run!)
        prior_waived = FinancialDiscrepancy("d1", "column_footing", "high", "t1", "Old waived item", Decimal("100"), Decimal("105"), Decimal("5"), "ev", "meth", review_status="waived")
        prior_open = FinancialDiscrepancy("d2", "unrelated_open", "critical", "t2", "Unresolved $250 exception", Decimal("1000"), Decimal("750"), Decimal("-250"), "ev", "meth", review_status="open")
        merged = merge_preserving_reviewer_decisions([prior_waived, prior_open], [bs_f[0]])
        self.assertEqual(len(merged), 3)
        self.assertEqual(next(m for m in merged if m.discrepancy_id == "d1").review_status, "waived")
        self.assertEqual(next(m for m in merged if m.discrepancy_id == "d2").review_status, "open")


if __name__ == "__main__":
    unittest.main()
