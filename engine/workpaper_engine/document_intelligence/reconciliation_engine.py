"""Milestone 89: 16-Check Advanced Accounting Reconciliation Engine.

Implements and verifies all 16 core accounting reconciliations using exact
`Decimal` arithmetic:
  1. vertical_footing
  2. horizontal_footing
  3. cross_footing
  4. subtotal_validation
  5. grand_total_validation
  6. balance_sheet_balancing
  7. income_statement_subtotals
  8. retained_earnings_rollforward
  9. cash_flow_reconciliation
 10. beginning_ending_balance
 11. bank_reconciliation
 12. loan_amortization
 13. depreciation_rollforward
 14. supporting_schedule_tieout
 15. prior_year_carryforward
 16. inter_document_total_comparison

NONNEGOTIABLE INVARIANTS:
- Every discrepancy includes expected amount, printed amount, exact difference,
  source figures, exact source locations, calculation explanation, confidence,
  and review_status="open".
- NEVER auto-waives a discrepancy; preserves existing human reviewer dispositions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import uuid
from typing import Any


@dataclass
class ReconciliationDiscrepancy:
    discrepancy_id: str
    check_type: str
    expected_amount: Decimal
    printed_amount: Decimal
    difference: Decimal
    source_figures: dict[str, str]
    source_locations: list[dict[str, Any]]
    calculation_explanation: str
    confidence: float = 0.99
    review_status: str = "open"  # open | reviewed_explained | reviewed_immaterial (human-only!)
    reviewer_id: str | None = None
    reviewer_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "discrepancyId": self.discrepancy_id,
            "checkType": self.check_type,
            "expectedAmount": str(self.expected_amount),
            "printedAmount": str(self.printed_amount),
            "difference": str(self.difference),
            "sourceFigures": dict(self.source_figures),
            "sourceLocations": list(self.source_locations),
            "calculationExplanation": self.calculation_explanation,
            "confidence": round(self.confidence, 4),
            "reviewStatus": self.review_status,
            "reviewerId": self.reviewer_id,
            "reviewerNote": self.reviewer_note,
        }


@dataclass
class ReconciliationCheckResult:
    check_type: str
    passed: bool
    expected_amount: Decimal
    printed_amount: Decimal
    difference: Decimal
    explanation: str
    discrepancy: ReconciliationDiscrepancy | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkType": self.check_type,
            "passed": self.passed,
            "expectedAmount": str(self.expected_amount),
            "printedAmount": str(self.printed_amount),
            "difference": str(self.difference),
            "explanation": self.explanation,
            "discrepancy": self.discrepancy.to_dict() if self.discrepancy else None,
        }


def _d(v: Decimal | str | int) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _evaluate(
    *,
    check_type: str,
    expected: Decimal,
    printed: Decimal,
    source_figures: dict[str, str],
    source_locations: list[dict[str, Any]] | None,
    explanation: str,
    tolerance: Decimal = Decimal("0.00"),
    prior_dispositions: dict[str, dict[str, str]] | None = None,
) -> ReconciliationCheckResult:
    diff = printed - expected
    passed = abs(diff) <= tolerance
    disc: ReconciliationDiscrepancy | None = None
    if not passed:
        prior = (prior_dispositions or {}).get(check_type)
        disc = ReconciliationDiscrepancy(
            discrepancy_id=f"rec_{check_type}_{uuid.uuid4().hex[:8]}",
            check_type=check_type,
            expected_amount=expected,
            printed_amount=printed,
            difference=diff,
            source_figures=source_figures,
            source_locations=list(source_locations or []),
            calculation_explanation=explanation,
            review_status=prior["reviewStatus"] if prior else "open",
            reviewer_id=prior.get("reviewerId") if prior else None,
            reviewer_note=prior.get("reviewerNote", "") if prior else "",
        )
    return ReconciliationCheckResult(
        check_type=check_type,
        passed=passed,
        expected_amount=expected,
        printed_amount=printed,
        difference=diff,
        explanation=explanation,
        discrepancy=disc,
    )


class AdvancedReconciliationEngine:
    """16-check exact-Decimal accounting reconciliation engine with reviewer-decision preservation."""

    ALL_16_CHECKS: tuple[str, ...] = (
        "vertical_footing",
        "horizontal_footing",
        "cross_footing",
        "subtotal_validation",
        "grand_total_validation",
        "balance_sheet_balancing",
        "income_statement_subtotals",
        "retained_earnings_rollforward",
        "cash_flow_reconciliation",
        "beginning_ending_balance",
        "bank_reconciliation",
        "loan_amortization",
        "depreciation_rollforward",
        "supporting_schedule_tieout",
        "prior_year_carryforward",
        "inter_document_total_comparison",
    )

    def check_vertical_footing(self, items: list[Decimal], printed_total: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = sum((_d(x) for x in items), Decimal("0.00"))
        return _evaluate(check_type="vertical_footing", expected=exp, printed=_d(printed_total), source_figures={"itemCount": str(len(items)), "sum": str(exp)}, source_locations=locs, explanation=f"Sum of {len(items)} vertical lines = {exp} vs printed {printed_total}", prior_dispositions=prior)

    def check_horizontal_footing(self, cols: list[Decimal], printed_row_total: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = sum((_d(x) for x in cols), Decimal("0.00"))
        return _evaluate(check_type="horizontal_footing", expected=exp, printed=_d(printed_row_total), source_figures={"colCount": str(len(cols)), "sum": str(exp)}, source_locations=locs, explanation=f"Horizontal sum of {len(cols)} columns = {exp} vs printed {printed_row_total}", prior_dispositions=prior)

    def check_cross_footing(self, row_totals: list[Decimal], col_totals: list[Decimal], printed_grand_total: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        sum_r = sum((_d(x) for x in row_totals), Decimal("0.00"))
        sum_c = sum((_d(x) for x in col_totals), Decimal("0.00"))
        exp = sum_r if sum_r == sum_c else sum_r
        printed = _d(printed_grand_total) if sum_r == sum_c else sum_c
        return _evaluate(check_type="cross_footing", expected=exp, printed=printed, source_figures={"sumRowTotals": str(sum_r), "sumColTotals": str(sum_c), "grandTotal": str(printed_grand_total)}, source_locations=locs, explanation=f"Cross-foot: sum(row totals)={sum_r}, sum(col totals)={sum_c}, grand total={printed_grand_total}", prior_dispositions=prior)

    def check_subtotal(self, items: list[Decimal], printed_subtotal: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = sum((_d(x) for x in items), Decimal("0.00"))
        return _evaluate(check_type="subtotal_validation", expected=exp, printed=_d(printed_subtotal), source_figures={"computedSubtotal": str(exp)}, source_locations=locs, explanation=f"Subtotal validation: {exp} vs printed {printed_subtotal}", prior_dispositions=prior)

    def check_grand_total(self, subtotals: list[Decimal], printed_grand_total: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = sum((_d(x) for x in subtotals), Decimal("0.00"))
        return _evaluate(check_type="grand_total_validation", expected=exp, printed=_d(printed_grand_total), source_figures={"sumSubtotals": str(exp)}, source_locations=locs, explanation=f"Grand total validation: sum(subtotals)={exp} vs printed {printed_grand_total}", prior_dispositions=prior)

    def check_balance_sheet(self, total_assets: Decimal, total_liabilities: Decimal, total_equity: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(total_liabilities) + _d(total_equity)
        return _evaluate(check_type="balance_sheet_balancing", expected=exp, printed=_d(total_assets), source_figures={"assets": str(total_assets), "liabilities": str(total_liabilities), "equity": str(total_equity)}, source_locations=locs, explanation=f"Balance Sheet: Assets ({total_assets}) vs Liabilities ({total_liabilities}) + Equity ({total_equity}) = {exp}", prior_dispositions=prior)

    def check_income_statement(self, revenue: Decimal, cogs: Decimal, opex: Decimal, other_net: Decimal, printed_net_income: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(revenue) - _d(cogs) - _d(opex) + _d(other_net)
        return _evaluate(check_type="income_statement_subtotals", expected=exp, printed=_d(printed_net_income), source_figures={"revenue": str(revenue), "cogs": str(cogs), "opex": str(opex), "otherNet": str(other_net)}, source_locations=locs, explanation=f"Income Statement: {revenue} - {cogs} - {opex} + {other_net} = {exp} vs printed Net Income {printed_net_income}", prior_dispositions=prior)

    def check_retained_earnings_rollforward(self, beg_re: Decimal, net_income: Decimal, dividends: Decimal, printed_end_re: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(beg_re) + _d(net_income) - _d(dividends)
        return _evaluate(check_type="retained_earnings_rollforward", expected=exp, printed=_d(printed_end_re), source_figures={"begRE": str(beg_re), "netIncome": str(net_income), "dividends": str(dividends)}, source_locations=locs, explanation=f"Retained Earnings Roll-Forward: {beg_re} + {net_income} - {dividends} = {exp} vs printed {printed_end_re}", prior_dispositions=prior)

    def check_cash_flow(self, beg_cash: Decimal, operating: Decimal, investing: Decimal, financing: Decimal, printed_end_cash: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(beg_cash) + _d(operating) + _d(investing) + _d(financing)
        return _evaluate(check_type="cash_flow_reconciliation", expected=exp, printed=_d(printed_end_cash), source_figures={"begCash": str(beg_cash), "operating": str(operating), "investing": str(investing), "financing": str(financing)}, source_locations=locs, explanation=f"Cash Flow: {beg_cash} + {operating} + {investing} + {financing} = {exp} vs printed {printed_end_cash}", prior_dispositions=prior)

    def check_beginning_ending_balance(self, beginning: Decimal, additions: Decimal, deductions: Decimal, printed_ending: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(beginning) + _d(additions) - _d(deductions)
        return _evaluate(check_type="beginning_ending_balance", expected=exp, printed=_d(printed_ending), source_figures={"beginning": str(beginning), "additions": str(additions), "deductions": str(deductions)}, source_locations=locs, explanation=f"Roll-Forward: {beginning} + {additions} - {deductions} = {exp} vs printed {printed_ending}", prior_dispositions=prior)

    def check_bank_reconciliation(self, bank_balance: Decimal, deposits_in_transit: Decimal, outstanding_checks: Decimal, printed_book_balance: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(bank_balance) + _d(deposits_in_transit) - _d(outstanding_checks)
        return _evaluate(check_type="bank_reconciliation", expected=exp, printed=_d(printed_book_balance), source_figures={"bankBalance": str(bank_balance), "depositsInTransit": str(deposits_in_transit), "outstandingChecks": str(outstanding_checks)}, source_locations=locs, explanation=f"Bank Recon: {bank_balance} + {deposits_in_transit} - {outstanding_checks} = {exp} vs Book {printed_book_balance}", prior_dispositions=prior)

    def check_loan_amortization(self, beg_principal: Decimal, principal_paid: Decimal, printed_end_principal: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(beg_principal) - _d(principal_paid)
        return _evaluate(check_type="loan_amortization", expected=exp, printed=_d(printed_end_principal), source_figures={"begPrincipal": str(beg_principal), "principalPaid": str(principal_paid)}, source_locations=locs, explanation=f"Loan Amortization: {beg_principal} - {principal_paid} = {exp} vs printed {printed_end_principal}", prior_dispositions=prior)

    def check_depreciation_rollforward(self, beg_accum: Decimal, depr_expense: Decimal, disposals: Decimal, printed_end_accum: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        exp = _d(beg_accum) + _d(depr_expense) - _d(disposals)
        return _evaluate(check_type="depreciation_rollforward", expected=exp, printed=_d(printed_end_accum), source_figures={"begAccum": str(beg_accum), "deprExpense": str(depr_expense), "disposals": str(disposals)}, source_locations=locs, explanation=f"Accumulated Depreciation Roll-Forward: {beg_accum} + {depr_expense} - {disposals} = {exp} vs printed {printed_end_accum}", prior_dispositions=prior)

    def check_supporting_schedule_tieout(self, schedule_total: Decimal, lead_sheet_line: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        return _evaluate(check_type="supporting_schedule_tieout", expected=_d(schedule_total), printed=_d(lead_sheet_line), source_figures={"scheduleTotal": str(schedule_total), "leadSheetLine": str(lead_sheet_line)}, source_locations=locs, explanation=f"Supporting Schedule Tie-Out: schedule {schedule_total} vs lead sheet {lead_sheet_line}", prior_dispositions=prior)

    def check_prior_year_carryforward(self, prior_year_closing: Decimal, current_year_opening: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        return _evaluate(check_type="prior_year_carryforward", expected=_d(prior_year_closing), printed=_d(current_year_opening), source_figures={"priorClosing": str(prior_year_closing), "currentOpening": str(current_year_opening)}, source_locations=locs, explanation=f"Prior-Year Carryforward: PY closing {prior_year_closing} vs CY opening {current_year_opening}", prior_dispositions=prior)

    def check_inter_document_tieout(self, doc_a_total: Decimal, doc_b_total: Decimal, locs: list[dict[str, Any]] | None = None, prior: dict[str, dict[str, str]] | None = None) -> ReconciliationCheckResult:
        return _evaluate(check_type="inter_document_total_comparison", expected=_d(doc_a_total), printed=_d(doc_b_total), source_figures={"docATotal": str(doc_a_total), "docBTotal": str(doc_b_total)}, source_locations=locs, explanation=f"Inter-Document Tie-Out: Doc A {doc_a_total} vs Doc B {doc_b_total}", prior_dispositions=prior)
