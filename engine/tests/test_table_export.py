import hashlib
import io
import os
import tempfile

import openpyxl
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.table_export import _number, table_export, TableExportRefusal


def _make_pdf() -> bytes:
    """Return the bytes of a simple 3-column table PDF."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 12)
    # Header
    c.drawString(50, 700, "Account")
    c.drawString(200, 700, "2025")
    c.drawString(350, 700, "2026")
    # Row 1
    c.drawString(50, 680, "Cash")
    c.drawString(200, 680, "1,250.00")
    c.drawString(350, 680, "(300.00)")
    # Row 2
    c.drawString(50, 660, "Receivables")
    c.drawString(200, 660, "$4,000")
    c.drawString(350, 660, "12.5%")
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture
def pdf_bytes():
    return _make_pdf()


def test_whole_page_export(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    result = table_export({
        "path": str(src),
        "page": 1,
        "output_path": str(out),
    })
    assert result["page"] == 1
    assert result["rows"] == 3
    assert result["columns"] == 3
    assert result["numeric_cells"] == 4  # 1,250.00, (300.00), $4,000, 12.5%
    assert result["output_path"] == str(out)
    assert result["source_sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    assert out.exists()
    assert result["output_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()

    wb = openpyxl.load_workbook(out)
    ws = wb["Table"]
    # Header row
    assert ws.cell(1, 1).value == "Account"
    assert ws.cell(1, 2).value == "2025"
    assert ws.cell(1, 3).value == "2026"
    # Row 1
    assert ws.cell(2, 1).value == "Cash"
    assert ws.cell(2, 2).value == 1250.0
    assert ws.cell(2, 2).number_format == '#,##0.00;(#,##0.00)'
    assert ws.cell(2, 3).value == -300.0
    assert ws.cell(2, 3).number_format == '#,##0.00;(#,##0.00)'
    # Row 2
    assert ws.cell(3, 1).value == "Receivables"
    assert ws.cell(3, 2).value == 4000.0
    assert ws.cell(3, 3).value == 0.125
    assert ws.cell(3, 3).number_format == '0.00%'


def test_rect_limits_export(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out_rect.xlsx"
    # Normalised display coords run from the top: page 612x792, baseline
    # y=700 is about 0.116 from the top, y=680 about 0.141, y=660 about 0.167.
    # x=50->0.0817, x=200->0.3268, x=350->0.5719
    # Rect that keeps the first two columns and the top two rows only.
    result = table_export({
        "path": str(src),
        "page": 1,
        "rect": [0.05, 0.09, 0.50, 0.145],
        "output_path": str(out),
    })
    assert result["rows"] == 2
    assert result["columns"] == 2
    wb = openpyxl.load_workbook(out)
    ws = wb["Table"]
    assert ws.cell(1, 1).value == "Account"
    assert ws.cell(1, 2).value == "2025"
    assert ws.cell(2, 1).value == "Cash"
    assert ws.cell(2, 2).value == 1250.0


def test_blank_page_no_text(tmp_path):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.showPage()
    c.save()
    src = tmp_path / "blank.pdf"
    src.write_bytes(buf.getvalue())
    out = tmp_path / "out.xlsx"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert exc.value.code == "NO_TEXT"


def test_bad_page_number(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 2, "output_path": str(out)})
    assert exc.value.code == "UNSUPPORTED_PDF"


def test_bad_rect(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "rect": [0, 0, 2, 1], "output_path": str(out)})
    assert exc.value.code == "UNSUPPORTED_PDF"


def test_output_exists(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    out.write_text("existing")
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert exc.value.code == "OUTPUT_EXISTS"
    # File must be untouched
    assert out.read_text() == "existing"


def test_non_xlsx_output(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.txt"
    with pytest.raises(TableExportRefusal) as exc:
        table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert exc.value.code == "WRITE_FAILED"


def test_source_unchanged(pdf_bytes, tmp_path):
    src = tmp_path / "source.pdf"
    src.write_bytes(pdf_bytes)
    out = tmp_path / "out.xlsx"
    table_export({"path": str(src), "page": 1, "output_path": str(out)})
    assert src.read_bytes() == pdf_bytes


def _export(tmp_path, draw):
    """Export a page drawn by `draw` and return the result and the written rows."""
    src, out = tmp_path / "drawn.pdf", tmp_path / "drawn.xlsx"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.setFont("Helvetica", 11)
    draw(c)
    c.showPage()
    c.save()
    result = table_export({"path": str(src), "page": 1, "output_path": str(out)})
    sheet = openpyxl.load_workbook(out)["Table"]
    return result, [[cell.value for cell in row] for row in sheet.iter_rows()], sheet


TRIAL_BALANCE = [("Cash and Equivalents", "12,500.00"), ("Accounts Receivable", "8,250.00"),
                 ("Loans", "(4,000.00)")]


def test_title_and_sentences_do_not_merge_the_columns(tmp_path):
    def draw(c):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(60, 730, "Sample Co. 2025 Fixture Trial Balance for the Whole Year")
        c.setFont("Helvetica", 11)
        for i, (name, amount) in enumerate(TRIAL_BALANCE):
            c.drawString(60, 690 - 18 * i, name)
            c.drawRightString(420, 690 - 18 * i, amount)
        c.drawString(60, 610, "This synthetic page was prepared for a test and runs across both of the columns.")

    result, rows, _ = _export(tmp_path, draw)
    assert result["columns"] == 2 and result["numeric_cells"] == 3
    assert rows[0] == ["Sample Co. 2025 Fixture Trial Balance for the Whole Year", None]
    assert rows[1:4] == [["Cash and Equivalents", 12500], ["Accounts Receivable", 8250], ["Loans", -4000]]
    assert rows[4] == ["This synthetic page was prepared for a test and runs across both of the columns.", None]


def test_words_read_left_to_right_even_when_their_heights_differ(tmp_path):
    _, rows, _ = _export(tmp_path, lambda c: [
        c.drawString(60, 700, "average gain (net) on assets"), c.drawString(300, 700, "10.00"),
        c.drawString(60, 680, "Your copy, page one"), c.drawString(300, 680, "20.00")])
    assert rows == [["average gain (net) on assets", 10], ["Your copy, page one", 20]]


def test_a_heading_over_two_columns_keeps_them_apart(tmp_path):
    def draw(c):
        c.drawString(60, 720, "Account")
        c.drawString(215, 720, "Year ended December 31, both years")
        c.drawString(215, 702, "2025")
        c.drawString(350, 702, "2024")
        for i in range(4):
            c.drawString(60, 684 - 18 * i, f"Line {i}")
            c.drawString(215, 684 - 18 * i, f"1,00{i}.00")
            c.drawString(350, 684 - 18 * i, f"2,00{i}.00")

    result, rows, _ = _export(tmp_path, draw)
    assert result["columns"] == 3
    assert rows[0] == ["Account", "Year ended December 31, both years", None]
    assert rows[1] == [None, "2025", "2024"]
    assert rows[2] == ["Line 0", 1000, 2000]


def test_dollar_signs_set_apart_and_dot_leaders(tmp_path):
    def draw(c):
        for i, (name, amount) in enumerate(TRIAL_BALANCE):
            y = 700 - 18 * i
            c.drawString(60, y, f"{name} . . . . . . .")
            c.drawString(330, y, "$")
            c.drawRightString(440, y, amount)

    _, rows, _ = _export(tmp_path, draw)
    assert rows == [["Cash and Equivalents", 12500], ["Accounts Receivable", 8250], ["Loans", -4000]]


def test_account_numbers_and_formula_text_stay_what_they_were(tmp_path):
    def draw(c):
        for i, row in enumerate([("Number", "Name", "Amount"), ("1001", "=SUM(A1)", "5.00"),
                                 ("0042", "Nan", "($6.50)"), ("1003", "Rate", "(2.5%)")]):
            for x, text in zip((60, 200, 340), row):
                c.drawString(x, 700 - 18 * i, text)

    _, rows, sheet = _export(tmp_path, draw)
    assert rows[1:] == [[1001, "=SUM(A1)", 5], ["0042", "Nan", -6.5], [1003, "Rate", -0.025]]
    assert sheet["A2"].number_format == "0"
    assert sheet["B2"].data_type == "s"


def test_a_table_with_no_heading_keeps_its_first_figure(tmp_path):
    _, rows, _ = _export(tmp_path, lambda c: [
        c.drawString(60, 700, "Cash"), c.drawString(300, 700, "1,250.00"),
        c.drawString(60, 680, "Loans"), c.drawString(300, 680, "300.00")])
    assert rows == [["Cash", 1250], ["Loans", 300]]


@pytest.mark.parametrize("lines", [
    ["Only a paragraph of ordinary text is on this page.", "It has no columns, so there is no table."],
    ["Total due"],
])
def test_a_page_without_a_table_is_refused_and_writes_nothing(tmp_path, lines):
    with pytest.raises(TableExportRefusal) as exc:
        _export(tmp_path, lambda c: [c.drawString(60, 700 - 18 * i, t) for i, t in enumerate(lines)])
    assert exc.value.code == "NO_TABLE"
    assert not (tmp_path / "drawn.xlsx").exists()


def _close_columns(tmp_path, rows, rights):
    def draw(c):
        c.setFont("Helvetica", 10)
        for i, row in enumerate(rows):
            c.drawString(60, 700 - 18 * i, row[0])
            for x, text in zip(rights, row[1:]):
                c.drawRightString(x, 700 - 18 * i, text)
    return _export(tmp_path, draw)[1]


def test_two_close_figures_are_never_joined_into_one(tmp_path):
    rows = _close_columns(tmp_path, [("Item", "Note", "Amount"), ("Cash", "5", "1,234,567"),
                                     ("Bank", "6", "2,345,678"), ("Loans", "7", "3,456,789")], (250, 300))
    assert [row[1:] for row in rows[1:]] == [[5, 1234567], [6, 2345678], [7, 3456789]]


def test_a_zero_dash_is_not_the_sign_of_the_next_column(tmp_path):
    rows = _close_columns(tmp_path, [("Item", "2025", "2024"), ("Cash", "1,200.00", "89,235.00"),
                                     ("Rent", "-", "12,400.00"), ("Fees", "-", "$ 71,000.00")], (250, 311))
    assert [row[1:] for row in rows[1:]] == [[1200, 89235], ["-", 12400], ["-", 71000]]


@pytest.mark.parametrize("text", ["5 1,234", "- 89,235.00", "12.00 -", "$ - 500.00", "1 234"])
def test_text_with_a_gap_in_it_is_not_read_as_a_figure(text):
    assert _number(text) is None


@pytest.mark.parametrize("text,value", [("$ 5.00", 5), ("-$ 5.00", -5), ("( 5.00 )", -5), ("$ (5.00)", -5),
                                        ("5.00 %", 0.05), ("5.00-", -5), ("\u22125.00", -5)])
def test_a_sign_set_apart_from_its_figure_still_counts(text, value):
    assert _number(text)[0] == pytest.approx(value)


def test_a_long_label_close_to_its_amount_is_kept_apart(tmp_path):
    rows = _close_columns(tmp_path, [("Item", "Amount"), ("Accounts receivable", "2,167,579.79"),
                                     ("Fee of 5.00 paid", "300.00")], (212,))
    assert rows[1:] == [["Accounts receivable", 2167579.79], ["Fee of 5.00 paid", 300]]


@pytest.mark.parametrize("font", ["Helvetica", "Courier"])
@pytest.mark.parametrize("above", ["500.00", "1,500.00"])
@pytest.mark.parametrize("minus,value", [("- 300.00", -300), ("- $300.00", -300), ("- $ 300.00", -300), ("300.00 -", -300)])
def test_a_minus_sign_with_a_space_keeps_its_figure_negative(tmp_path, font, above, minus, value):
    def draw(c):
        c.setFont(font, 10)
        for i, row in enumerate([("Item", "2025", "2024"), ("Cash", above, above), ("Loans", minus, minus),
                                 ("Rent", "400.00", "400.00")]):
            c.drawString(60, 700 - 18 * i, row[0])
            c.drawRightString(300, 700 - 18 * i, row[1])
            c.drawRightString(400, 700 - 18 * i, row[2])
    assert _export(tmp_path, draw)[1][2] == ["Loans", value, value]


def test_a_dash_that_could_be_a_sign_or_a_zero_is_refused(tmp_path):
    # Every entry of the middle column is a zero and nothing names it, so only the gap could tell.
    with pytest.raises(TableExportRefusal, match="minus sign or a zero"):
        _close_columns(tmp_path, [("Cash", "13.23", "-", "641,338.68"), ("Rent", "20.00", "-", "85.14")], (250, 258.4, 320))
    rows = _close_columns(tmp_path, [("Item", "2025", "2024", "2023"), ("Cash", "13.23", "-", "641,338.68"),
                                     ("Rent", "20.00", "-", "85.14")], (250, 278, 340))
    assert [row[1:] for row in rows[1:]] == [[13.23, "-", 641338.68], [20, "-", 85.14]]


def test_minus_signs_drawn_apart_from_their_figures_stay_minus(tmp_path):
    def draw(c):
        c.setFont("Helvetica", 10)
        for i, (label, sign, amount) in enumerate([("Item", "", "2025"), ("Cash", "", "1,500.00"),
                                                   ("Loans", "-", "300.00"), ("Fees", "-", "250.00")]):
            c.drawString(60, 700 - 18 * i, label)
            c.drawRightString(300, 700 - 18 * i, amount)
            c.drawRightString(300 - c.stringWidth(amount + " "), 700 - 18 * i, sign)
    assert [row[1] for row in _export(tmp_path, draw)[1]] == ["2025", 1500, -300, -250]


@pytest.mark.parametrize("font", ["Helvetica", "Courier"])
def test_labels_holding_a_dash_or_a_rate_stay_whole(tmp_path, font):
    labels = ["1000 - Cash", "0 - 9,950", "9,951 - 40,525", "Loan at 6.00%", "Bond 5.25% due 2030", "Lease 2 of 3"]

    def draw(c):
        c.setFont(font, 10)
        for i, label in enumerate(["Description", *labels]):
            c.drawString(60, 700 - 18 * i, label)
            c.drawRightString(330, 700 - 18 * i, f"{i}25.00" if i else "2025")
    assert [row[0] for row in _export(tmp_path, draw)[1][1:]] == labels


def test_aging_headings_stay_whole(tmp_path):
    def draw(c):
        for i, row in enumerate([("Customer", "1 - 30", "31 - 60"), ("Sample", "10.00", "20.00"),
                                 ("Other", "30.00", "40.00")]):
            for x, text in zip((60, 200, 340), row):
                c.drawString(x, 700 - 18 * i, text)
    assert _export(tmp_path, draw)[1][0] == ["Customer", "1 - 30", "31 - 60"]


def test_a_count_that_looks_like_a_year_stays_a_number(tmp_path):
    rows = _close_columns(tmp_path, [("Item", "Units"), ("Bolts", "500"), ("Nuts", "1950"), ("Gears", "2300")], (300,))
    assert [row[1] for row in rows] == ["Units", 500, 1950, 2300]


@pytest.mark.parametrize("minus_x", [275, 287])
def test_minus_drawn_apart_from_the_dollar_sign_stays_in_the_amount_column(tmp_path, minus_x):
    def draw(c):
        for y, label, amount in [(700, "Item", "Amount"), (680, "Cash", "500.00"), (660, "Loans", "300.00")]:
            c.drawString(60, y, label)
            c.drawString(324 if y == 700 else 330, y, amount)
            if y != 700:
                c.drawString(280, y, "$")
        c.drawString(minus_x, 660, "-")

    _, rows, _ = _export(tmp_path, draw)
    assert rows == [["Item", "Amount"], ["Cash", 500], ["Loans", -300]]


@pytest.mark.parametrize("printed,value,fmt", [
    ("1,234,567,890,123,456.78", "1,234,567,890,123,456.78", "General"),
    ("0.0040", 0.004, "#,##0.0000;(#,##0.0000)"),
    ("0.004%", 0.00004, "0.000%"),
    ("123.0", 123, "#,##0.00;(#,##0.00)"),
    ("$125", 125, "#,##0.00;(#,##0.00)"),
])
def test_workbook_preserves_amount_precision(tmp_path, printed, value, fmt):
    def draw(c):
        c.drawString(60, 700, "Item")
        c.drawString(300, 700, "Amount")
        c.drawString(60, 680, "Cash")
        c.drawString(300, 680, printed)

    _, _, sheet = _export(tmp_path, draw)
    assert (sheet["B2"].value, sheet["B2"].number_format) == (value, fmt)


@pytest.mark.parametrize("alignment", ["left", "right"])
@pytest.mark.parametrize("zero", ["$-", "-$"])
@pytest.mark.parametrize("next_cell,expected", [
    ("1,200.00", 1200),
    ("$1,200.00", 1200),
    ("$ 1,200.00", 1200),
    ("-$1,200.00", -1200),
    ("(1,200.00)", -1200),
    ("$-", "$-"),
    ("-$", "-$"),
])
def test_printed_currency_zero_keeps_the_next_column_separate(tmp_path, alignment, zero, next_cell, expected):
    def draw(c):
        draw_amount = c.drawRightString if alignment == "right" else c.drawString
        for i, (item, prior, current) in enumerate([
            ("Item", "2025", "2026"),
            ("Cash", "500.00", "900.00"),
            ("Rent", zero, next_cell),
            ("Fees", "75.00", "80.00"),
        ]):
            y = 700 - 18 * i
            c.drawString(60, y, item)
            draw_amount(300, y, prior)
            draw_amount(450, y, current)

    _, rows, _ = _export(tmp_path, draw)
    assert rows == [["Item", "2025", "2026"], ["Cash", 500, 900],
                    ["Rent", zero, expected], ["Fees", 75, 80]]


def test_currency_minus_and_amount_drawn_as_one_string_stay_negative(tmp_path):
    def draw(c):
        for i, (item, amount) in enumerate([("Item", "2025"), ("Cash", "500.00"), ("Rent", "-$ 300.00")]):
            c.drawString(60, 700 - 18 * i, item)
            c.drawRightString(300, 700 - 18 * i, amount)

    _, rows, _ = _export(tmp_path, draw)
    assert rows == [["Item", "2025"], ["Cash", 500], ["Rent", -300]]
