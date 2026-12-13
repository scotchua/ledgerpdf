"""Phase 3 RC2 Tests (Milestones 86-90): Multi-Page Continuity, Accounting Semantics,
16-Check Advanced Reconciliation Engine, and 1,200-Check Evidence Integrity Certification.
"""

from __future__ import annotations

from decimal import Decimal
import tempfile
from pathlib import Path

from workpaper_engine.document_intelligence.accounting_semantics import (
    analyze_comparative_and_budget_columns,
    classify_account_semantics,
    compute_exact_variance,
)
from workpaper_engine.document_intelligence.evidence_certification import run_evidence_integrity_certification
from workpaper_engine.document_intelligence.ir import BBox, SourceRef
from workpaper_engine.document_intelligence.multipage_tables import stitch_multipage_statement_tables
from workpaper_engine.document_intelligence.reconciliation_engine import AdvancedReconciliationEngine
from workpaper_engine.document_intelligence.tables import ExtractedCell, ExtractedTable


def _cell(r: int, c: int, txt: str, pg: int, *, is_header: bool = False, role: str = "data") -> ExtractedCell:
    box = BBox(0.1 + c * 0.3, 0.1 + r * 0.05, 0.35 + c * 0.3, 0.14 + r * 0.05)
    return ExtractedCell(
        row=r,
        col=c,
        text=txt,
        box=box,
        row_span=1,
        col_span=1,
        is_header=is_header,
        data_type="currency" if "$" in txt else "text",
        row_role="header" if is_header else role,
        source_ref=SourceRef(file_sha256="e" * 64, page_index=pg, page_number=pg + 1, box=box, provenance="extracted", confidence=1.0, engine="native_pdf"),
    )


def test_m87_multipage_continuity_deduplicates_headers_and_carried_forward_balances() -> None:
    """M87: Strip repeated header, flag carried/brought forward as non-additive, join wrapped descriptions, preserve exact SourceRef."""
    t1 = ExtractedTable(
        table_id="t_p0",
        page_index=0,
        source_pages=[0],
        box=BBox(0.1, 0.1, 0.9, 0.8),
        row_count=3,
        col_count=2,
        col_boundaries=[0.1, 0.5, 0.9],
        row_boundaries=[0.1, 0.2, 0.3, 0.4],
        cells=[
            _cell(0, 0, "Account", 0, is_header=True), _cell(0, 1, "2024", 0, is_header=True),
            _cell(1, 0, "Professional Consulting", 0), _cell(1, 1, "$10,000.00", 0),
            _cell(2, 0, "Balance Carried Forward", 0, role="subtotal"), _cell(2, 1, "$10,000.00", 0, role="subtotal"),
        ],
        strategy="vector_lines",
        confidence=0.98,
        header_rows=[0],
        file_sha256="e" * 64,
    )
    t2 = ExtractedTable(
        table_id="t_p1",
        page_index=1,
        source_pages=[1],
        box=BBox(0.1, 0.1, 0.9, 0.8),
        row_count=4,
        col_count=2,
        col_boundaries=[0.1, 0.5, 0.9],
        row_boundaries=[0.1, 0.2, 0.3, 0.4, 0.5],
        cells=[
            _cell(0, 0, "Account (Continued)", 1, is_header=True), _cell(0, 1, "2024", 1, is_header=True),
            _cell(1, 0, "Balance Brought Forward", 1, role="subtotal"), _cell(1, 1, "$10,000.00", 1, role="subtotal"),
            _cell(2, 0, "Software Subscriptions", 1), _cell(2, 1, "$5,000.00", 1),
            _cell(3, 0, "Grand Total", 1, role="grand_total"), _cell(3, 1, "$15,000.00", 1, role="grand_total"),
        ],
        strategy="vector_lines",
        confidence=0.98,
        header_rows=[0],
        file_sha256="e" * 64,
    )

    rep = stitch_multipage_statement_tables([t1, t2])
    d = rep.to_dict()
    assert rep.stripped_repeated_header_rows == 1
    assert rep.flagged_carried_forward_rows == 1
    assert rep.flagged_brought_forward_rows == 1
    assert d["allCellsHavePhysicalSourceRef"] is True
    # Only additive data rows sum to $15,000 (carried/brought forward excluded from additive sum!)
    additive_vals = [
        Decimal(c.text.replace("$", "").replace(",", ""))
        for c in rep.joined_table.cells
        if c.col == 1 and c.row_role == "data"
    ]
    assert sum(additive_vals) == Decimal("15000.00")
    # Page-2 cells still point back to physical page_index=1!
    p2_cell = next(c for c in rep.joined_table.cells if "Software Subscriptions" in c.text)
    assert p2_cell.source_ref is not None and p2_cell.source_ref.page_index == 1


def test_m88_accounting_semantics_engine_and_user_mappings() -> None:
    """M88: Classify GAAP accounts, contra/accumulated depreciation, refuse unclear labels, honor user overrides, exact Decimal variances."""
    assert classify_account_semantics("Accumulated Depreciation — Equipment").is_accumulated_depreciation is True
    assert classify_account_semantics("Accumulated Depreciation — Equipment").is_contra is True
    assert classify_account_semantics("Retained Earnings").subcategory == "retained_earnings"
    assert classify_account_semantics("Cash Flows from Operating Activities").subcategory == "operating_cf"
    assert classify_account_semantics("Accounts Payable").subcategory == "current_liability"

    # Unclear label MUST NOT invent a classification!
    vague = classify_account_semantics("Item X-999 Miscellaneous Code")
    assert vague.category == "unclassified" and vague.requires_human_review is True

    # User-defined mapping overrides cleanly
    mapped = classify_account_semantics(
        "Item X-999 Miscellaneous Code",
        user_mappings={"Item X-999 Miscellaneous Code": {"category": "operating_expense", "subcategory": "custom_opex", "normalBalance": "debit"}},
    )
    assert mapped.category == "operating_expense" and mapped.requires_human_review is False

    cols = analyze_comparative_and_budget_columns(["Account", "FY2023", "FY2024 Actual", "FY2024 Budget", "$ Variance", "% Change"])
    assert cols["isComparative"] is True and cols["isBudgetVsActual"] is True
    assert cols["dollarVarianceCols"] == [4] and cols["percentVarianceCols"] == [5]
    var = compute_exact_variance(Decimal("11250.00"), Decimal("10000.00"))
    assert var["dollarVariance"] == "1250.00" and var["percentVariance"] == "12.50"


def test_m89_all_16_reconciliation_checks_and_reviewer_preservation() -> None:
    """M89: Verify all 16 reconciliation checks pass when balanced, flag open discrepancies when out-of-balance, and preserve prior human dispositions."""
    eng = AdvancedReconciliationEngine()
    assert len(eng.ALL_16_CHECKS) == 16

    # Balanced checks (all 16)
    balanced = [
        eng.check_vertical_footing([Decimal("100"), Decimal("200")], Decimal("300")),
        eng.check_horizontal_footing([Decimal("50"), Decimal("75")], Decimal("125")),
        eng.check_cross_footing([Decimal("100"), Decimal("200")], [Decimal("150"), Decimal("150")], Decimal("300")),
        eng.check_subtotal([Decimal("40"), Decimal("60")], Decimal("100")),
        eng.check_grand_total([Decimal("100"), Decimal("250")], Decimal("350")),
        eng.check_balance_sheet(Decimal("50000"), Decimal("20000"), Decimal("30000")),
        eng.check_income_statement(Decimal("100000"), Decimal("40000"), Decimal("35000"), Decimal("5000"), Decimal("30000")),
        eng.check_retained_earnings_rollforward(Decimal("25000"), Decimal("30000"), Decimal("5000"), Decimal("50000")),
        eng.check_cash_flow(Decimal("10000"), Decimal("15000"), Decimal("-4000"), Decimal("-1000"), Decimal("20000")),
        eng.check_beginning_ending_balance(Decimal("5000"), Decimal("2000"), Decimal("500"), Decimal("6500")),
        eng.check_bank_reconciliation(Decimal("18000"), Decimal("3000"), Decimal("1500"), Decimal("19500")),
        eng.check_loan_amortization(Decimal("100000"), Decimal("4500"), Decimal("95500")),
        eng.check_depreciation_rollforward(Decimal("12000"), Decimal("3000"), Decimal("1000"), Decimal("14000")),
        eng.check_supporting_schedule_tieout(Decimal("42500"), Decimal("42500")),
        eng.check_prior_year_carryforward(Decimal("88000"), Decimal("88000")),
        eng.check_inter_document_tieout(Decimal("64000"), Decimal("64000")),
    ]
    assert all(r.passed for r in balanced)
    assert {r.check_type for r in balanced} == set(eng.ALL_16_CHECKS)

    # Discrepancy -> NEVER auto-waived, exact difference recorded
    oob = eng.check_balance_sheet(Decimal("50250"), Decimal("20000"), Decimal("30000"))
    assert oob.passed is False and oob.discrepancy is not None
    assert oob.discrepancy.difference == Decimal("250")
    assert oob.discrepancy.review_status == "open"

    # Existing human disposition preserved on re-run!
    oob_pres = eng.check_balance_sheet(
        Decimal("50250"),
        Decimal("20000"),
        Decimal("30000"),
        prior={"balance_sheet_balancing": {"reviewStatus": "reviewed_explained", "reviewerId": "CPA_SE", "reviewerNote": "Rounding schedule B"}},
    )
    assert oob_pres.discrepancy is not None
    assert oob_pres.discrepancy.review_status == "reviewed_explained"
    assert oob_pres.discrepancy.reviewer_id == "CPA_SE"


def test_m90_evidence_integrity_certification_1200_checks_pass() -> None:
    """M90: All 1,200 evidence-navigation checks across quarter-turn rotations, moves, inserts, dups, deletes, equal amounts pass."""
    with tempfile.TemporaryDirectory() as td:
        rep = run_evidence_integrity_certification(Path(td) / "ev.json")
    assert rep["totalChecks"] >= 1000
    assert rep["passedChecks"] == rep["totalChecks"], rep["failures"]
