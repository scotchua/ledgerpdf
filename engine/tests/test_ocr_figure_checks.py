"""Checks that do not need readings to disagree: printed form, column, and a 5 read as a dollar sign."""
from __future__ import annotations

from PIL import Image
import pytest

from workpaper_engine import ocr_careful
from workpaper_engine.ocr_careful import Reading, read_page

PLAN = (Reading(300, "page"), Reading(240, "block"), Reading(200, "block"))
PAGE = Image.new("L", (600, 800), 255)


def word(text, box):
    return {"t": text, "box": list(box), "conf": 90.0}


def read_words(words, close_ups=(), fives_as_dollars=True):
    """Every full-page pass sees these words. Close-ups answer in order, then see nothing."""
    later = iter(close_ups)

    def read(_image, layout):
        if layout == "line":
            seen = next(later, "")
            return [word(seen, (.1, .1, .9, .9))] if seen else []
        return [dict(w) for w in words]

    return read_page(PAGE, 300, read, PLAN, fives_as_dollars=fives_as_dollars)


def column(texts, right=.6, wide=.06):
    return [word(text, (right - wide, .1 + .03 * row, right, .12 + .03 * row)) for row, text in enumerate(texts)]


@pytest.mark.parametrize("text", [
    "(1,165,66)", "1,23.45", "1,2345.00", "12,34,567", "38,457,69", "2,919.5315271", "$,432.10", "1234,567.00",
    "(1,234.56", "1,234.56)", "0.50)",
])
def test_a_figure_no_ledger_prints_is_malformed(text):
    assert ocr_careful._malformed(text)


@pytest.mark.parametrize("text", [
    "1,165.66", "(1,165.66)", "($1,165.66)", "-$1,165.66", "$1,165.66-", "1,234,567", "0.50", "6250", "(311)",
    "12/31/2024", "12-31-2024", "31,", "4.5%", "1,234.5%", "(907)", "555-0134", "(907)555-0134", "555.123.4567",
    "12-3456789", "INV-1,204A", "1.2.3", "0.0825", "Q4", "",
])
def test_dates_percentages_and_reference_numbers_are_never_malformed(text):
    assert not ocr_careful._malformed(text)


def test_a_malformed_figure_is_marked_even_when_every_pass_agrees():
    out = read_words([word("(1,165,66)", (.5, .5, .6, .52))])
    assert (out[0]["t"], out[0]["review"], out[0]["conf"]) == ("(1,165,66)", True, 45.0)


def marked(texts):
    return [w["t"] for w in read_words(column(texts)) if w.get("review")]


def test_a_figure_unlike_its_column_is_marked_and_not_changed():
    assert marked(["6050", "6100", "6150", "6200", "62.50", "6300", "6350"]) == ["62.50"]
    assert marked(["6050", "6100", "6150", "6200", "62.50"]) == ["62.50"]  # last in its column
    assert marked(["10.00", "1,200.50", "83.10", "4512", "77.20", "9.99"]) == ["4512"]


@pytest.mark.parametrize("texts", [
    ["6050", "1,200", "6150", "(311)", "$6,300"],
    ["2024", "10.00", "1,200.50", "83.10", "77.20"],  # a year above a column of money
    ["10.00", "12", "83.10", "15", "77.20", "9"],  # a mixed column has no usual kind
    ["01/05", "01/06", "12.50", "01/09", "01/12"],  # dates are neither kind
    ["6050", "62.50", "6100"],  # too few to compare
])
def test_an_ordinary_column_is_not_marked(texts):
    # Close-ups confirm the one real dollar sign.
    out = read_words(column(texts), ["$6,300"] * 12)
    assert [w["t"] for w in out if w.get("review")] == []


def dollar(text, close_ups, others=("10.00", "83.10", "77.20", "9.99")):
    out = read_words(column([*others[:2], text, *others[2:]]), close_ups)
    return next(w for w in out if w["box"][1] == pytest.approx(.16))


def test_a_five_that_every_pass_read_as_a_dollar_sign_is_found_by_close_ups():
    once = dollar("$3,168.90", ["$3,168.90"] * 5 + ["53,168.90"])
    assert (once["t"], once["review"]) == ("53,168.90", True)
    twice = dollar("$3,168.90", ["$3,168.90", "53,168.90", "", "53,168.90"])
    assert (twice["t"], twice.get("review")) == ("53,168.90", None)


def test_a_dollar_sign_keeps_its_value_without_a_reading_of_a_five():
    assert dollar("$3,168.90", ["$3,168.90"]).get("review") is None
    unseen = dollar("$3,168.90", [])
    assert (unseen["t"], unseen["review"]) == ("$3,168.90", True)


def test_a_dollar_sign_before_a_comma_is_never_accepted():
    assert dollar("$,432.10", ["5,432.10"] * 2)["t"] == "5,432.10"
    broken = dollar("$,432.10", ["$,432.10"] * 12)
    assert (broken["t"], broken["review"]) == ("$,432.10", True)


def test_an_engine_that_makes_both_mistakes_keeps_its_dollar_sign():
    out = read_words(column(["10.00", "83.10", "$3,168.90", "77.20", "9.99"]), ["53,168.90"] * 12, fives_as_dollars=False)
    assert [w["t"] for w in out] == ["10.00", "83.10", "$3,168.90", "77.20", "9.99"]


def test_a_column_of_dollar_signs_is_not_questioned():
    assert dollar("$3,168.90", ["53,168.90"] * 12, ("$10.00", "$83.10", "$77.20", "$9.99"))["t"] == "$3,168.90"


def test_a_figure_half_the_passes_missed_is_read_again():
    def read(image, layout):
        if layout == "line":
            return [word("431,499.91", (.1, .1, .9, .9))]
        return [word("431,499.92", (.5, .5, .6, .52))] if image.width >= 480 else []

    out = read_page(PAGE, 300, read, (*PLAN, Reading(150, "block")))
    assert (out[0]["t"], out[0]["review"]) == ("431,499.91", True)
