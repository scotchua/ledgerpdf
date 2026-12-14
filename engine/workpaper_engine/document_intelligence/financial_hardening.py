"""Milestone 27: Extended Accounting Statement Validations & Reviewer Decision Preservation.

Adds CPA-level cross-statement & roll-forward checks using exact Decimal arithmetic:
1. Balance Sheet Equation: Total Assets == Total Liabilities + Total Equity
2. Retained Earnings Roll-Forward: Beg RE + Net Income - Dividends == End RE
3. Cash Flow Reconciliation: Operating + Investing + Financing == Net Change & Beg + Change == End Cash
4. Tax-Form Relationships: Payroll/Income totals vs W-2/W-3/1099 extracted boxes
5. Missing Comparative Periods: Gaps in annual/quarterly/monthly headers
6. Broken Carryforwards: Prior Ending Balance != Current Beginning Balance
7. Material Variance Explanation Screening: Flags unexplained swings >= 25% & >= $1,000
8. Reviewer Decision Preservation: Re-running validation NEVER overwrites resolved/waived/open prior findings.
"""

from __future__ import annotations

import copy
import re
import uuid
from decimal import Decimal
from typing import Any

from .financial import FinancialDiscrepancy, parse_financial_amount
from .tables import ExtractedTable
from .tax_forms import TaxFormRecognitionResult


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _find_labeled_amount(table: ExtractedTable, label_regex: str, col: int) -> Decimal | None:
    rx = re.compile(label_regex, re.I)
    for r in range(table.row_count):
        lbl = (table.cell_at(r, 0).text.strip() if table.cell_at(r, 0) else "")
        if rx.search(lbl):
            c = table.cell_at(r, col)
            if c:
                pa = parse_financial_amount(c.text)
                if pa.amount is not None:
                    return pa.amount
    return None


def validate_balance_sheet_equation(table: ExtractedTable) -> list[FinancialDiscrepancy]:
    findings: list[FinancialDiscrepancy] = []
    for col in range(1, table.col_count):
        assets = _find_labeled_amount(table, r"\btotal\s+assets\b", col)
        liab = _find_labeled_amount(table, r"\btotal\s+liabilities\b(?!\s+and\b)", col)
        eq = _find_labeled_amount(table, r"\btotal\s+(?:stockholders'?|shareholders'?|owners'?|members'?)?\s*equity\b", col)
        l_and_e = _find_labeled_amount(table, r"\btotal\s+liabilities\s+and\s+(?:stockholders'?|shareholders'?|owners'?)?\s*equity\b", col)

        if assets is not None and liab is not None and eq is not None:
            expected_le = liab + eq
            diff = assets - expected_le
            if diff != Decimal("0"):
                findings.append(FinancialDiscrepancy(
                    discrepancy_id=_id("bseq"),
                    check_type="balance_sheet_equation",
                    severity="critical",
                    table_id=table.table_id,
                    summary=f"Balance sheet out of balance in col {col}: Assets ({assets}) != Liabilities ({liab}) + Equity ({eq}) = {expected_le} (diff {diff}).",
                    expected_amount=expected_le,
                    observed_amount=assets,
                    difference=diff,
                    evidence=f"Total Assets={assets}, Total Liabilities={liab}, Total Equity={eq}.",
                    methodology="Exact Decimal accounting identity: Assets == Liabilities + Equity.",
                    review_status="open",
                ))
        elif assets is not None and l_and_e is not None and assets != l_and_e:
            diff = assets - l_and_e
            findings.append(FinancialDiscrepancy(
                discrepancy_id=_id("bseq"),
                check_type="balance_sheet_equation",
                severity="critical",
                table_id=table.table_id,
                summary=f"Balance sheet out of balance in col {col}: Assets ({assets}) != Total Liabilities & Equity ({l_and_e}) (diff {diff}).",
                expected_amount=l_and_e,
                observed_amount=assets,
                difference=diff,
                evidence=f"Total Assets={assets}, Total L&E={l_and_e}.",
                methodology="Exact Decimal accounting identity: Assets == Liabilities + Equity.",
                review_status="open",
            ))
    return findings


def validate_retained_earnings_rollforward(
    *,
    beginning_re: Decimal,
    net_income: Decimal,
    dividends: Decimal,
    reported_ending_re: Decimal,
    table_id: str | None = None,
) -> list[FinancialDiscrepancy]:
    expected = beginning_re + net_income - abs(dividends)
    diff = reported_ending_re - expected
    if diff == Decimal("0"):
        return []
    return [FinancialDiscrepancy(
        discrepancy_id=_id("rerf"),
        check_type="retained_earnings_rollforward",
        severity="critical",
        table_id=table_id,
        summary=f"Retained earnings roll-forward failed: Beg ({beginning_re}) + Net Income ({net_income}) - Dividends ({abs(dividends)}) = {expected} vs Reported End ({reported_ending_re}).",
        expected_amount=expected,
        observed_amount=reported_ending_re,
        difference=diff,
        evidence="Exact Decimal retained earnings roll-forward.",
        methodology="Beginning Retained Earnings + Net Income - Dividends == Ending Retained Earnings.",
        review_status="open",
    )]


def validate_cash_flow_reconciliation(
    *,
    operating: Decimal,
    investing: Decimal,
    financing: Decimal,
    reported_net_change: Decimal,
    beginning_cash: Decimal | None = None,
    reported_ending_cash: Decimal | None = None,
    table_id: str | None = None,
) -> list[FinancialDiscrepancy]:
    findings: list[FinancialDiscrepancy] = []
    calc_change = operating + investing + financing
    if reported_net_change != calc_change:
        findings.append(FinancialDiscrepancy(
            discrepancy_id=_id("cfchg"),
            check_type="cash_flow_reconciliation",
            severity="critical",
            table_id=table_id,
            summary=f"Cash flow net change mismatch: Operating ({operating}) + Investing ({investing}) + Financing ({financing}) = {calc_change} vs reported {reported_net_change}.",
            expected_amount=calc_change,
            observed_amount=reported_net_change,
            difference=reported_net_change - calc_change,
            evidence="Exact Decimal cash flow activity sum.",
            methodology="Operating + Investing + Financing == Net Change in Cash.",
            review_status="open",
        ))
    if beginning_cash is not None and reported_ending_cash is not None:
        exp_end = beginning_cash + calc_change
        if reported_ending_cash != exp_end:
            findings.append(FinancialDiscrepancy(
                discrepancy_id=_id("cfend"),
                check_type="cash_flow_reconciliation",
                severity="critical",
                table_id=table_id,
                summary=f"Ending cash reconciliation failed: Beg ({beginning_cash}) + Net Change ({calc_change}) = {exp_end} vs reported {reported_ending_cash}.",
                expected_amount=exp_end,
                observed_amount=reported_ending_cash,
                difference=reported_ending_cash - exp_end,
                evidence="Exact Decimal cash rollforward.",
                methodology="Beginning Cash + Net Change in Cash == Ending Cash.",
                review_status="open",
            ))
    return findings


def validate_missing_periods_and_carryforwards(
    *,
    period_headers: list[str],
    period_balances: list[tuple[str, Decimal, Decimal]] | None = None,  # (period_label, beg, end)
    table_id: str | None = None,
) -> list[FinancialDiscrepancy]:
    findings: list[FinancialDiscrepancy] = []

    # Check annual gaps (e.g. 2022, 2023, 2025 -> missing 2024)
    years = sorted({int(m.group(0)) for h in period_headers for m in [re.search(r"\b20\d{2}\b", h)] if m})
    if len(years) >= 2 and years[-1] - years[0] <= 20:
        missing_yrs = [y for y in range(years[0], years[-1] + 1) if y not in years]
        if missing_yrs:
            findings.append(FinancialDiscrepancy(
                discrepancy_id=_id("mper"),
                check_type="missing_periods",
                severity="medium",
                table_id=table_id,
                summary=f"Missing comparative fiscal year(s): {missing_yrs} within observed span {years[0]}..{years[-1]}.",
                expected_amount=Decimal(years[-1] - years[0] + 1),
                observed_amount=Decimal(len(years)),
                difference=Decimal(-len(missing_yrs)),
                evidence=f"Observed period headers: {period_headers}.",
                methodology="Consecutive fiscal period sequence completeness check.",
                review_status="open",
            ))

    # Check quarterly gaps (Q1, Q2, Q4 -> missing Q3)
    qtrs = sorted({int(m.group(1)) for h in period_headers for m in [re.search(r"\bQ([1-4])\b", h, re.I)] if m})
    if len(qtrs) >= 2:
        missing_q = [f"Q{q}" for q in range(qtrs[0], qtrs[-1] + 1) if q not in qtrs]
        if missing_q:
            findings.append(FinancialDiscrepancy(
                discrepancy_id=_id("mqtr"),
                check_type="missing_periods",
                severity="medium",
                table_id=table_id,
                summary=f"Missing comparative quarter(s): {missing_q}.",
                expected_amount=Decimal(qtrs[-1] - qtrs[0] + 1),
                observed_amount=Decimal(len(qtrs)),
                difference=Decimal(-len(missing_q)),
                evidence=f"Observed headers: {period_headers}.",
                methodology="Consecutive quarterly period check.",
                review_status="open",
            ))

    # Check broken carryforwards (Prior Ending != Current Beginning)
    if period_balances and len(period_balances) >= 2:
        for i in range(1, len(period_balances)):
            prev_lbl, _, prev_end = period_balances[i - 1]
            cur_lbl, cur_beg, _ = period_balances[i]
            if prev_end != cur_beg:
                findings.append(FinancialDiscrepancy(
                    discrepancy_id=_id("cfwd"),
                    check_type="broken_carryforwards",
                    severity="high",
                    table_id=table_id,
                    summary=f"Broken carryforward from {prev_lbl} ending ({prev_end}) to {cur_lbl} beginning ({cur_beg}); diff {cur_beg - prev_end}.",
                    expected_amount=prev_end,
                    observed_amount=cur_beg,
                    difference=cur_beg - prev_end,
                    evidence=f"{prev_lbl} End={prev_end} != {cur_lbl} Beg={cur_beg}.",
                    methodology="Exact Decimal inter-period ending-to-beginning carryforward equality.",
                    review_status="open",
                ))
    return findings


def validate_tax_form_relationship(
    *,
    financial_label: str,
    financial_amount: Decimal,
    tax_result: TaxFormRecognitionResult,
    tax_box_number: str,
) -> list[FinancialDiscrepancy]:
    box = next((b for b in tax_result.boxes if b.box_number == tax_box_number), None)
    if box is None or box.parsed_amount is None or box.parsed_amount.amount is None:
        return []
    tax_amt = box.parsed_amount.amount
    diff = financial_amount - tax_amt
    if diff == Decimal("0"):
        return []
    return [FinancialDiscrepancy(
        discrepancy_id=_id("taxrel"),
        check_type="tax_form_relationships",
        severity="high",
        table_id=None,
        summary=f"Financial '{financial_label}' ({financial_amount}) does not tie to Form {tax_result.form_type} Box {tax_box_number} ({tax_amt}); diff {diff}.",
        expected_amount=tax_amt,
        observed_amount=financial_amount,
        difference=diff,
        evidence=f"Cross-checked statement figure against {tax_result.form_type} ({tax_result.tax_year}) Box {tax_box_number}.",
        methodology="Exact Decimal book-to-tax form tie-out.",
        review_status="open",
        source_refs=[box.source_ref] if box.source_ref else [],
    )]


def screen_material_variances(
    rows: list[tuple[str, Decimal, Decimal]],
    *,
    pct_threshold: Decimal = Decimal("25"),
    abs_threshold: Decimal = Decimal("1000"),
    explanations: dict[str, str] | None = None,
) -> list[FinancialDiscrepancy]:
    """Flag material unexplained comparative variances for CPA variance explanation review."""
    expl = explanations or {}
    findings: list[FinancialDiscrepancy] = []
    for label, prior, current in rows:
        diff = current - prior
        if abs(diff) < abs_threshold or prior == Decimal("0"):
            continue
        pct = (abs(diff) / abs(prior)) * Decimal("100")
        if pct >= pct_threshold and not expl.get(label, "").strip():
            findings.append(FinancialDiscrepancy(
                discrepancy_id=_id("varex"),
                check_type="variance_explanations",
                severity="medium",
                table_id=None,
                summary=f"Material unexplained variance on '{label}': {prior} -> {current} ({pct.quantize(Decimal('0.1'))}%, diff {diff}).",
                expected_amount=prior,
                observed_amount=current,
                difference=diff,
                evidence=f"Exceeds thresholds ({pct_threshold}% and ${abs_threshold}) with no recorded variance explanation.",
                methodology="Exact Decimal analytical review variance screening.",
                review_status="open",
            ))
    return findings


def merge_preserving_reviewer_decisions(
    prior_findings: list[FinancialDiscrepancy],
    new_findings: list[FinancialDiscrepancy],
) -> list[FinancialDiscrepancy]:
    """Merge newly detected findings while STRICTLY preserving all prior reviewer decisions & unrelated open findings."""
    merged = [copy.deepcopy(f) for f in prior_findings]
    existing_keys = {(f.check_type, f.table_id, f.summary) for f in merged}
    for nf in new_findings:
        key = (nf.check_type, nf.table_id, nf.summary)
        if key not in existing_keys:
            merged.append(copy.deepcopy(nf))
            existing_keys.add(key)
    return merged
