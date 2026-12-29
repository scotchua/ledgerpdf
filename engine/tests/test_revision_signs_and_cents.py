"""Trailing minus signs and exact cents in the revision comparison."""

import pytest

from workpaper_engine.revision.financial import _extract_schedule_row, compare_financial_schedules, parse_exact_amount


@pytest.mark.parametrize("raw, cents", [
    ("1,234.50-", -123450), ("$99.50\u2212", -9950), ("(99.50)", -9950), ("-99.50", -9950),
    ("0.00-", 0), ("9" * 28 + ".11", int("9" * 28 + "11")), ("(" + "9" * 28 + ".12)", -int("9" * 28 + "12")),
    ("12.5", 1250), ("7", 700), ("$2024-", -202400), ("$1999-", -199900),
])
def test_amounts_read_to_the_exact_cent(raw, cents):
    assert parse_exact_amount(raw).cents == cents


@pytest.mark.parametrize("raw", ["(99.50)-", "-99.50-"])
def test_two_signs_are_not_guessed(raw):
    assert parse_exact_amount(raw).kind == "uncertain_ocr"


@pytest.mark.parametrize("line, cents", [
    ("Cash 1,234.50- 200.00", [-123450, 20000]),
    # A spaced dash is an empty column, and a dash between figures is a range.
    ("Cash 1,234.50 -", [123450]),
    ("Fees 10-20", [1000, 2000]),
])
def test_rows_keep_each_columns_sign(line, cents):
    row = _extract_schedule_row(line, 0)
    assert [value["cents"] for value in row["values"]][:len(cents)] == cents


def test_a_year_with_a_dash_is_still_a_possible_year():
    row = _extract_schedule_row("Balance 2024- 5.00", 0)
    assert row["values"][0]["possibleYear"] is True


def test_a_dollar_amount_that_looks_like_a_year_keeps_its_trailing_minus():
    row = _extract_schedule_row("Refund $2024- $2,024.00", 0)
    assert [value["cents"] for value in row["values"]] == [-202400, 202400]


def test_a_difference_too_long_for_a_javascript_number_travels_as_text():
    found = compare_financial_schedules(["Cash 90,071,992,547,409.91"], ["Cash 180,143,985,094,819.85"])["findings"][0]
    assert found["deltaCents"] is None and found["deltaCentsExact"] == "9007199254740994"
    small = compare_financial_schedules(["Cash 10.00"], ["Cash 10.01"])["findings"][0]
    assert small["deltaCents"] == 1 and small["deltaCentsExact"] == "1"
