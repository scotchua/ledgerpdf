"""Round-5 repair tests: RF-21 date ranges, neutral boundary marker, and negative signs after dates."""

from __future__ import annotations

import json

import pytest

from workpaper_engine.revision.financial import compare_financial_schedules

_DATE_CASES = [
    ("1/1/2025 - 12/31/2025", "1/1/2026 - 12/31/2026"),
    ("1/1/2025-12/31/2025", "1/1/2026-12/31/2026"),
    ("1/1/25 - 12/31/25", "1/1/26 - 12/31/26"),
    ("1/1/25-12/31/25", "1/1/26-12/31/26"),
    ("1/1/2025 to 12/31/2025", "1/1/2026 to 12/31/2026"),
    ("1/1/25 through 12/31/25", "1/1/26 through 12/31/26"),
    ("1/1/2025 \u2013 12/31/2025", "1/1/2026 \u2013 12/31/2026"),
    ("1/1/2025\u201312/31/2025", "1/1/2026\u201312/31/2026"),
    ("January 1, 2025 - December 31, 2025", "January 1, 2026 - December 31, 2026"),
    ("January 1, 2025-December 31, 2025", "January 1, 2026-December 31, 2026"),
    ("January 1 - December 31, 2025", "January 1 - December 31, 2026"),
    ("Jan 1-Dec 31, 2025", "Jan 1-Dec 31, 2026"),
    ("1/1 - 12/31/2025", "1/1 - 12/31/2026"),
    ("2025-01-01 - 2025-12-31", "2026-01-01 - 2026-12-31"),
    ("(1/1/25 - 12/31/25)", "(1/1/26 - 12/31/26)"),
    ("- 12/31/25", "- 12/31/26"),
    ("- December 31, 2025", "- December 31, 2026"),
]


def test_rf21_lease_date_range_positive_delta():
    res = compare_financial_schedules(
        ["Lease 1/1/2025 - 12/31/2025 1,500.00"],
        ["Lease 1/1/2025 - 12/31/2025 1,700.00"],
    )
    assert res["flaggedYearChecks"] == []
    assert res["changedCount"] == 1
    f = res["findings"][0]
    assert f["label"] == "Lease"
    assert f["beforeValue"]["rawText"] == "1,500.00"
    assert f["deltaCents"] == 20000
    assert "\x01" not in json.dumps(res) and "\x1f" not in json.dumps(res)


@pytest.mark.parametrize("date_before,date_after", _DATE_CASES)
def test_rf21_positive_change_1500_to_1700(date_before: str, date_after: str):
    res = compare_financial_schedules(
        [f"Prepaid insurance {date_before} 1,500.00"],
        [f"Prepaid insurance {date_before} 1,700.00"],
    )
    assert res["flaggedYearChecks"] == [], f"Unexpected flag for {date_before!r}: {res['flaggedYearChecks']}"
    assert res["changedCount"] == 1, f"Expected 1 finding for {date_before!r}, got {res}"
    f = res["findings"][0]
    assert f["label"] == "Prepaid insurance", f"Bad label for {date_before!r}: {f['label']!r}"
    assert f["beforeValue"]["rawText"] == "1,500.00", f"Bad before rawText for {date_before!r}: {f['beforeValue']}"
    assert f["deltaCents"] == 20000, f"Expected +20000 for {date_before!r}, got {f['deltaCents']}"
    assert "\x01" not in json.dumps(res) and "\x1f" not in json.dumps(res)


@pytest.mark.parametrize("date_before,date_after", _DATE_CASES)
@pytest.mark.parametrize("amt_before,amt_after", [("(1,500.00)", "(1,700.00)"), ("-1,500.00", "-1,700.00")])
def test_rf21_negative_change_minus_200(date_before: str, date_after: str, amt_before: str, amt_after: str):
    res = compare_financial_schedules(
        [f"Prepaid insurance {date_before} {amt_before}"],
        [f"Prepaid insurance {date_before} {amt_after}"],
    )
    assert res["flaggedYearChecks"] == [], f"Unexpected flag for {date_before!r} {amt_before!r}: {res['flaggedYearChecks']}"
    assert res["changedCount"] == 1, f"Expected 1 finding for {date_before!r} {amt_before!r}, got {res}"
    f = res["findings"][0]
    assert f["label"] == "Prepaid insurance"
    assert f["deltaCents"] == -20000, f"Expected -20000 for {date_before!r} {amt_before!r}, got {f['deltaCents']}"
    assert "\x01" not in json.dumps(res) and "\x1f" not in json.dumps(res)


@pytest.mark.parametrize("date_before,date_after", _DATE_CASES)
def test_rf21_year_only_change_silent(date_before: str, date_after: str):
    res = compare_financial_schedules(
        [f"Prepaid insurance {date_before} 1,500.00"],
        [f"Prepaid insurance {date_after} 1,500.00"],
    )
    assert res["findings"] == [], f"Unexpected finding for {date_before!r} -> {date_after!r}: {res['findings']}"
    assert res["changedCount"] == 0
    assert res["flaggedYearChecks"] == [], f"Unexpected flag for {date_before!r} -> {date_after!r}: {res['flaggedYearChecks']}"
    assert res["flaggedYearCount"] == 0


@pytest.mark.parametrize("date_before,date_after", _DATE_CASES)
def test_rf21_bare_2000_to_2050_flagged_not_confirmed(date_before: str, date_after: str):
    res = compare_financial_schedules(
        [f"Prepaid insurance {date_before} 2000"],
        [f"Prepaid insurance {date_before} 2050"],
    )
    assert res["findings"] == [], f"Bare 2000 must not be confirmed for {date_before!r}: {res['findings']}"
    assert res["changedCount"] == 0
    assert res["flaggedYearCount"] == 1, f"Expected 1 flagged check for {date_before!r}, got {res}"
    fy = res["flaggedYearChecks"][0]
    assert fy["message"] == "may be a year, check"
    assert fy["label"] == "Prepaid insurance"
    assert fy["beforeValue"]["rawText"] == "2000"
    assert fy["afterValue"]["rawText"] == "2050"
    assert "\x01" not in json.dumps(res) and "\x1f" not in json.dumps(res)


@pytest.mark.parametrize(
    "before_line,after_line,expected_delta_cents",
    [
        ("Balance 12/31/25 -2000.00", "Balance 12/31/25 -2050.00", -5000),
        ("Balance 12/31/25 - 2000.00", "Balance 12/31/25 - 2050.00", -5000),
    ],
)
def test_rf21_rule3_dash_after_date_stays_negative(before_line: str, after_line: str, expected_delta_cents: int):
    res = compare_financial_schedules([before_line], [after_line])
    assert res["flaggedYearChecks"] == []
    assert res["changedCount"] == 1
    assert res["findings"][0]["deltaCents"] == expected_delta_cents
    assert res["findings"][0]["label"] == "Balance"
