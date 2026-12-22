"""Round-4 repair tests: written date linkers, non-bare-year amounts, and two-digit year dates."""

from __future__ import annotations

import pytest

from workpaper_engine.revision.financial import compare_financial_schedules


@pytest.mark.parametrize(
    "before_line,after_line,expected_label,expected_delta_cents",
    [
        ("Balance December 31, 2025 -2000.00", "Balance December 31, 2025 -2050.00", "Balance", -5000),
        ("Balance December 31, 2025 -2000", "Balance December 31, 2025 -2050", "Balance", -5000),
        ("Balance December 31, 2025, 2000.00", "Balance December 31, 2025, 2050.00", "Balance", 5000),
        ("Balance December 31, 2025 and 2000.00", "Balance December 31, 2025 and 2050.00", "Balance and", 5000),
        ("Balance 31 December 2025 -2000.00", "Balance 31 December 2025 -2050.00", "Balance", -5000),
        ("Accrued rent 6/30/25 1,500.00", "Accrued rent 6/30/26 1,700.00", "Accrued rent", 20000),
    ],
)
def test_rf9_round4_confirmed_exact_differences(
    before_line: str, after_line: str, expected_label: str, expected_delta_cents: int,
):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["flaggedYearChecks"] == [], f"Unexpected flagged check for {before_line!r}: {res['flaggedYearChecks']}"
    assert res["flaggedYearCount"] == 0
    assert res["changedCount"] == 1, f"Expected 1 confirmed change for {before_line!r} -> {after_line!r}, got {res}"
    assert len(res["findings"]) == 1
    f = res["findings"][0]
    assert f["label"] == expected_label
    assert f["deltaCents"] == expected_delta_cents


def test_rf9_round4_spaced_dash_after_date_confirmed_5000():
    # _AMOUNT_TOKEN_RE parses `- 2000.00` as a separated negative minus sign (-2000.00 -> -2050.00 => -50.00).
    res = compare_financial_schedules(
        ["Balance December 31, 2025 - 2000.00"],
        ["Balance December 31, 2025 - 2050.00"],
    )
    assert res["flaggedYearChecks"] == []
    assert res["changedCount"] == 1
    assert len(res["findings"]) == 1
    assert res["findings"][0]["label"] == "Balance"
    assert abs(res["findings"][0]["deltaCents"]) == 5000
    assert res["findings"][0]["deltaCents"] == -5000


@pytest.mark.parametrize(
    "before_line,after_line,expected_label,expected_before,expected_after",
    [
        ("Balance December 31, 2025, 2000", "Balance December 31, 2025, 2050", "Balance", "2000", "2050"),
        ("Balance December 31, 2025 2000", "Balance December 31, 2025 2050", "Balance", "2000", "2050"),
    ],
)
def test_rf9_round4_flagged_bare_year_after_date(
    before_line: str, after_line: str, expected_label: str, expected_before: str, expected_after: str,
):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["findings"] == [], f"Must NOT be confirmed finding: {res['findings']}"
    assert res["changedCount"] == 0
    assert res["flaggedYearCount"] == 1
    assert len(res["flaggedYearChecks"]) == 1
    item = res["flaggedYearChecks"][0]
    assert item["message"] == "may be a year, check"
    assert item["label"] == expected_label
    assert item["beforeValue"]["rawText"] == expected_before
    assert item["afterValue"]["rawText"] == expected_after


@pytest.mark.parametrize(
    "before_line,after_line",
    [
        ("Accrued rent 6/30/25 1,500.00", "Accrued rent 6/30/26 1,500.00"),
        ("Accrued rent 12/31/25 1,500.00", "Accrued rent 12/31/26 1,500.00"),
        ("Accrued rent 12-31-25 1,500.00", "Accrued rent 12-31-26 1,500.00"),
        ("12/31/25", "12/31/26"),
        ("December 31, 2025, 2024", "December 31, 2026, 2025"),
        ("December 31, 2025 and 2024", "December 31, 2026 and 2025"),
        ("December 31, 2025 & 2024", "December 31, 2026 & 2025"),
        ("December 31, 2025 to 2026", "December 31, 2026 to 2027"),
        ("December 31, 2025 through 2026", "December 31, 2026 through 2027"),
        ("December 31, 2025/2024", "December 31, 2026/2025"),
    ],
)
def test_rf9_round4_no_finding_and_no_flag(before_line: str, after_line: str):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["findings"] == [], f"Unexpected confirmed finding for {before_line!r} -> {after_line!r}: {res['findings']}"
    assert res["changedCount"] == 0
    assert res["flaggedYearChecks"] == [], f"Unexpected flagged check for {before_line!r} -> {after_line!r}: {res['flaggedYearChecks']}"
    assert res["flaggedYearCount"] == 0


@pytest.mark.parametrize(
    "before_line,after_line,expected_delta_cents",
    [
        ("Balance December 31, 2025 and $2000", "Balance December 31, 2025 and $2050", 5000),
        ("Balance December 31, 2025 and (2000)", "Balance December 31, 2025 and (2050)", -5000),
        ("Balance December 31, 2025 and -2000", "Balance December 31, 2025 and -2050", -5000),
        ("Balance December 31, 2025 and 2,000", "Balance December 31, 2025 and 2,050", 5000),
        ("Balance December 31, 2025 and 2000 CR", "Balance December 31, 2025 and 2050 CR", 5000),
    ],
)
def test_rf9_round4_linked_year_rejects_decorated_amounts(
    before_line: str, after_line: str, expected_delta_cents: int,
):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["flaggedYearChecks"] == []
    assert res["changedCount"] == 1
    assert res["findings"][0]["deltaCents"] == expected_delta_cents


_DATE_STYLES = [
    ("December 31, 2025", "December 31, 2026"),
    ("31 December 2025", "31 December 2026"),
    ("December 31, 2025 and 2024", "December 31, 2026 and 2025"),
    ("12/31/2025", "12/31/2026"),
    ("2025-12-31", "2026-12-31"),
    ("6/30/25", "6/30/26"),
    ("12/31/25", "12/31/26"),
    ("12-31-25", "12-31-26"),
]

_AMOUNT_STYLES = [
    ("2000.00", "2050.00", "confirmed"),
    ("-2000.00", "-2050.00", "confirmed"),
    ("(2000.00)", "(2050.00)", "confirmed"),
    ("$2000", "$2050", "confirmed"),
    ("2,000.00", "2,050.00", "confirmed"),
    ("2000", "2050", "flagged"),
    ("1,234.56", "9,234.56", "confirmed"),
]


@pytest.mark.parametrize("date_before,date_after", _DATE_STYLES)
@pytest.mark.parametrize("amt_before,amt_after,expected_kind", _AMOUNT_STYLES)
def test_rf9_round4_combined_date_and_amount_cross_product(
    date_before: str, date_after: str, amt_before: str, amt_after: str, expected_kind: str,
):
    # 1. Change amount only: every pair must be confirmed or flagged, never silent.
    res_amt = compare_financial_schedules(
        [f"Balance {date_before} {amt_before}"],
        [f"Balance {date_before} {amt_after}"],
    )
    if expected_kind == "confirmed":
        assert len(res_amt["findings"]) == 1, (
            f"Expected confirmed finding for date={date_before!r}, amt={amt_before!r}->{amt_after!r}, got {res_amt}"
        )
        assert res_amt["flaggedYearCount"] == 0
    else:
        assert res_amt["findings"] == [], f"Bare 2000 must be flagged, not confirmed: {res_amt}"
        assert res_amt["flaggedYearCount"] == 1, (
            f"Expected flagged check for date={date_before!r}, amt={amt_before!r}->{amt_after!r}, got {res_amt}"
        )

    # 2. Change date's year only: every pair must give no finding and no flag.
    res_date = compare_financial_schedules(
        [f"Balance {date_before} {amt_before}"],
        [f"Balance {date_after} {amt_before}"],
    )
    assert res_date["findings"] == [], (
        f"Unexpected finding when only date changed: {date_before!r}->{date_after!r} ({amt_before!r}): {res_date['findings']}"
    )
    assert res_date["flaggedYearChecks"] == [], (
        f"Unexpected flag when only date changed: {date_before!r}->{date_after!r} ({amt_before!r}): {res_date['flaggedYearChecks']}"
    )
