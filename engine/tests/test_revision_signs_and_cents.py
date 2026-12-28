"""Trailing minus signs and exact cents in the revision comparison."""

import pytest

from workpaper_engine.revision.financial import _extract_schedule_row, parse_exact_amount


@pytest.mark.parametrize("raw, cents", [
    ("1,234.50-", -123450), ("$99.50\u2212", -9950), ("(99.50)", -9950), ("-99.50", -9950),
    ("0.00-", 0), ("9" * 28 + ".11", int("9" * 28 + "11")), ("(" + "9" * 28 + ".12)", -int("9" * 28 + "12")),
    ("12.5", 1250), ("7", 700),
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
