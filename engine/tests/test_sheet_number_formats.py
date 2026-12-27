"""A spreadsheet page must show the figure the workbook shows. Synthetic data only."""
from __future__ import annotations

import datetime as dt

import openpyxl
import pypdfium2 as pdfium
import pytest

from workpaper_engine import sheets

ACCOUNTING = '_(* #,##0.00_);_(* \\(#,##0.00\\);_(* "-"??_);_(@_)'
ACCOUNTING_USD = '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'

SHOWN = [
    # The reported bug: a rate printed as 0.07.
    (0.0725, "0.00%", "7.25%"),
    (0.0725, "0%", "7%"),
    (0.655, "General", "0.655"),
    (0.655, "0.000", "0.655"),
    (0.1429, "0.0000", "0.1429"),
    (-0.05, "0.0%", "-5.0%"),
    # No format: an amount in cents reads as money, without float noise. Anything
    # finer shows every digit, and a whole number may be an account number.
    (1234.5600000000001, "General", "1,234.56"),
    (5310.4, "General", "5,310.40"),
    (-41850.25, "General", "-41,850.25"),
    (0.1 + 0.2, "General", "0.30"),
    (0.0725, "General", "0.0725"),
    (1234.567, "General", "1234.567"),
    (1001, "General", "1001"),
    (1001.0, "0", "1001"),
    (-42, "General", "-42"),
    # Fixed decimals, grouping and Excel's rounding.
    (12500, "#,##0.00", "12,500.00"),
    (12500.0, "#,##0", "12,500"),
    (1.005, "0.00", "1.01"),
    (2.5, "0", "3"),
    (-2.5, "0", "-3"),
    (0.5, "#.##", ".5"),
    (7, "0000", "0007"),
    (1234567, "#,##0,", "1,235"),
    # Currency.
    (1234.5, "$#,##0.00", "$1,234.50"),
    (1234.5, '"$"#,##0.00', "$1,234.50"),
    (1234.5, "[$$-409]#,##0.00", "$1,234.50"),
    (-1234.5, "$#,##0.00", "-$1,234.50"),
    # Negatives in parentheses, and the accounting formats.
    (-1234.5, "#,##0.00_);(#,##0.00)", "(1,234.50)"),
    (1234.5, "#,##0.00_);(#,##0.00)", "1,234.50"),
    (1234.5, ACCOUNTING, "1,234.50"),
    (-1234.5, ACCOUNTING, "(1,234.50)"),
    (0, ACCOUNTING, "-"),
    (-1234.5, ACCOUNTING_USD, "$(1,234.50)"),
    (0, "0;-0;;@", ""),
    # A negative shown only by its color would lose its sign on the page.
    (-1234.5, "#,##0.00;[Red]#,##0.00", "-1,234.50"),
    (-1234.5, "#,##0.00_);[Red](#,##0.00)", "(1,234.50)"),
    (-5, '#,##0.00" DR";#,##0.00" CR"', "5.00 CR"),
    (-1500, '#,##0;[Red]#,##0"K"', "-1,500K"),
    (-5, '#,##0;[Red]"USD "#,##0', "-USD 5"),
    (-5, '#,##0" units";#,##0" units"', "-5 units"),
    (-5, '$#,##0;#,##0', "-5"),
]

# Not supported, or a format that would hide the number: the whole stored value.
WHOLE = [
    (0.125, "# ?/?", "0.125"),
    (1234.5678, "0.00E+00", "1234.5678"),
    (1234.5678, "[>1000]0.0;0.00", "1234.5678"),
    # A condition decides the section, not the sign.
    (-450, '[<1000]#,##0;#,##0,"K"', "-450"),
    (0, '[<=999]0;[<=999999]0,"K";0,,"M"', "0"),
    (1234.5678, ";;;", "1234.5678"),
    (-1234.5678, '"see note"', "-1234.5678"),
    (5551234, "000-0000", "5551234"),
]


def _workbook(path, cells):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["Item", "Amount"])
    for i, (value, fmt) in enumerate(cells, start=2):
        sheet.cell(row=i, column=1, value=f"Line {i}")
        cell = sheet.cell(row=i, column=2, value=value)
        cell.number_format = fmt
    book.save(path)
    return path


def _column(path):
    grids, warnings = sheets.read_grids(path)
    assert warnings == []
    return [row[1] if len(row) > 1 else "" for row in grids[0][1][1:]]


def test_each_format_shows_the_figure_excel_shows(tmp_path):
    path = _workbook(tmp_path / "formats.xlsx", [(v, f) for v, f, _ in SHOWN])
    assert _column(path) == [text for _, _, text in SHOWN]


def test_an_unsupported_format_shows_the_whole_stored_value(tmp_path):
    path = _workbook(tmp_path / "other.xlsx", [(v, f) for v, f, _ in WHOLE])
    assert _column(path) == [text for _, _, text in WHOLE]


def test_the_rate_reaches_the_page(tmp_path):
    path = _workbook(tmp_path / "rate.xlsx", [(0.0725, "0.00%"), (-1234.5, ACCOUNTING)])
    target = tmp_path / "rate.pdf"
    with sheets.sheet_to_pdf(path) as pdf:
        pdf.save(target)
    doc = pdfium.PdfDocument(str(target))
    try:
        text = doc[0].get_textpage().get_text_range()
    finally:
        doc.close()
    assert "7.25%" in text and "(1,234.50)" in text
    assert "0.07" not in text


def test_text_dates_and_csv_cells_are_untouched(tmp_path):
    path = _workbook(tmp_path / "text.xlsx", [
        ("00123", "0.00"), (dt.date(2025, 12, 31), "mm-dd-yy"), (True, "0.00")])
    assert _column(path) == ["00123", "2025-12-31", "TRUE"]
    csv = tmp_path / "rates.csv"
    csv.write_text("Item,Rate\nFee,0.0725\nCode,00123\n", encoding="utf-8")
    assert _column(csv) == ["0.0725", "00123"]


def test_a_hidden_zero_is_not_reported_as_a_missing_formula_result(tmp_path):
    path = _workbook(tmp_path / "zero.xlsx", [(0, "0;-0;;@")])
    assert _column(path) == [""]


@pytest.mark.parametrize("figure", ["7.25%", "$1,234.50", "(1,234.50)", "$(1,234.50)", "-$5.00", "-"])
def test_formatted_figures_still_align_and_mark_data_rows(figure):
    rows = [["Company", ""], ["Item", "Amount"], ["Line", figure], ["Line", figure]]
    assert sheets._numeric_columns(rows, 2) == [False, True]
    if figure != "-":
        assert sheets._header_row([["Company", ""], ["Line", figure], ["Item", "Amount"]]) == 2


def test_parentheses_around_a_suffix_do_not_mark_the_amount_negative(tmp_path):
    path = _workbook(tmp_path / "estimates.xlsx", [
        (-5, '0" (est.)";[Red]0" (est.)"'),
        (-5, '0" (est.)";[Red](0)" (est.)"'),
        (-5, '0" (est.)";[Red]"(est.) "0'),
    ])
    assert _column(path) == ["-5 (est.)", "(5) (est.)", "-(est.) 5"]


@pytest.mark.parametrize("fmt,expected", [
    ("[$USD] #,##0.00;-[$USD] #,##0.00", "-USD 5.00"),
    ("[$CHF ]#,##0.00;[Red]-[$CHF ]#,##0.00", "-CHF 5.00"),
    ("[$R$-416] #,##0.00;-[$R$-416] #,##0.00", "-R$ 5.00"),
    ('"US"$#,##0;-"US"$#,##0', "-US$5"),
])
def test_negative_currency_format_keeps_one_sign(tmp_path, fmt, expected):
    path = _workbook(tmp_path / "currency.xlsx", [(-5, fmt)])
    assert _column(path) == [expected]


def test_hyphen_in_a_literal_word_does_not_mark_the_amount_negative(tmp_path):
    path = _workbook(tmp_path / "literal.xlsx", [
        (-5, '0" co-op";0" co-op"'),
        (-5, '0" co"-"op";0" co"-"op"'),
    ])
    assert _column(path) == ["-5 co-op", "-5 co-op"]


@pytest.mark.parametrize("value,fmt,expected", [
    (-5, '0;"(-) "0', "(-) 5"),
    (-5, '0;"(-)" 0', "(-) 5"),
    # A label in parentheses or with a hyphen is not a sign, and neither is color.
    (-5, '0;"(est.) "0', "-(est.) 5"),
    (-5, '0;"(pre-tax) "0', "-(pre-tax) 5"),
    (-5, '0;"co-op "0', "-co-op 5"),
    (-5, "0;[Red]0", "-5"),
    # Ordinary controls.
    (5, '0;"(-) "0', "5"),
    (-5, "0;-0", "-5"),
    (-5, "0;(0)", "(5)"),
    (-5, "0", "-5"),
])
def test_a_parenthesized_sign_marks_the_negative_once(tmp_path, value, fmt, expected):
    path = _workbook(tmp_path / "sign.xlsx", [(value, fmt)])
    assert _column(path) == [expected]
