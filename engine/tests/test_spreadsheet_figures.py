"""Figures survive every trip between a spreadsheet and a PDF."""

import zipfile
from datetime import datetime

import pypdfium2
import pytest
from openpyxl import Workbook, load_workbook
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.document_intelligence.convert_to_pdf import convert_to_pdf
from workpaper_engine.document_intelligence.export_excel import export_pdf_to_excel
from workpaper_engine.sheets import read_cells
from workpaper_engine.table_export import table_export


def _pages(path):
    with pypdfium2.PdfDocument(path) as pdf:
        return [page.get_textpage().get_text_bounded() for page in pdf]


def _book(tmp_path, areas=None):
    book = Workbook()
    sheet = book.active
    sheet.append(["Item", "Amount", "Rate"])
    sheet.append(["Reserve", -1234.5, .0725])
    sheet.append(["Total", "=SUM(B2:B2)"])
    sheet["B2"].number_format = "#,##0.00;(#,##0.00)"
    sheet["C2"].number_format = "0.00%"
    if areas:
        sheet.print_area = areas
    source = tmp_path / "book.xlsx"
    book.save(source)
    report = convert_to_pdf(source, tmp_path / "book.pdf")
    return report, _pages(tmp_path / "book.pdf")


def test_a_converted_sheet_prints_figures_as_excel_shows_them(tmp_path):
    _, pages = _book(tmp_path)
    assert "(1,234.50)" in pages[0] and "7.25%" in pages[0]


def test_a_total_nobody_calculated_prints_its_formula_and_says_so(tmp_path):
    report, pages = _book(tmp_path)
    assert "=SUM(B2:B2)" in pages[0]
    assert any("1 formula cell(s) had no calculated value" in warning for warning in report.warnings)


def test_every_print_area_is_printed_on_its_own_page(tmp_path):
    _, pages = _book(tmp_path, ["A1:B3", "C1:C3"])
    assert len(pages) == 2
    assert "(1,234.50)" in pages[0] and "7.25%" not in pages[0]
    assert "7.25%" in pages[1]


def test_a_one_cell_print_area_is_respected(tmp_path):
    _, pages = _book(tmp_path, "B2")
    assert "(1,234.50)" in pages[0] and "Reserve" not in pages[0]


def test_a_print_area_that_cannot_be_read_is_reported(tmp_path):
    _book(tmp_path, "A1:B3")
    with zipfile.ZipFile(tmp_path / "book.xlsx") as made, zipfile.ZipFile(tmp_path / "columns.xlsx", "w") as out:
        for name in made.namelist():
            out.writestr(name, made.read(name).replace(b"$A$1:$B$3", b"$A:$B"))
    report = convert_to_pdf(tmp_path / "columns.xlsx", tmp_path / "columns.pdf")
    assert any("printed in full" in warning for warning in report.warnings)


def test_two_columns_with_one_heading_keep_their_own_figures(tmp_path):
    source = tmp_path / "twice.csv"
    source.write_text("Item,Amount,Amount,Amount (2)\nReserve,\"(1,234.50)\",75.00,6.00\n")
    sheet = read_cells(source)["sheets"][0]
    assert sheet["headers"] == ["Item", "Amount", "Amount (3)", "Amount (2)"]
    assert [sheet["rows"][0]["cells"][h] for h in sheet["headers"]] == ["Reserve", "(1,234.50)", "75.00", "6.00"]


def _drawn(tmp_path, rows):
    source = tmp_path / "drawn.pdf"
    canvas = Canvas(str(source), pagesize=(612, 792))
    for i, row in enumerate(rows):
        for x, text in zip((60, 220, 380), row):
            canvas.drawString(x, 710 - 24 * i, text)
    canvas.save()
    return source


def test_a_figure_longer_than_excel_can_hold_keeps_every_digit(tmp_path):
    source = _drawn(tmp_path, [("Item", "Previous", "Current"), ("Reserve", "12.50", "34.125678901234567"),
                               ("Trade", "(1,234.50)", "0.1234"), ("Rate", "7.125%", "5.00")])
    report = export_pdf_to_excel(source, tmp_path / "out.xlsx")
    sheet = load_workbook(tmp_path / "out.xlsx").active
    assert sheet["C2"].value == "34.125678901234567"
    assert any("more digits than Excel can hold" in w and "!C2" in w for w in report.warnings)
    assert (sheet["B3"].value, sheet["C3"].value) == (-1234.5, 0.1234)
    assert sheet["C3"].number_format.startswith("#,##0.0000;")
    assert (sheet["B4"].value, sheet["B4"].number_format) == (0.07125, "0.000%")


@pytest.mark.parametrize("rows, first", [
    ([("Reserve", "125"), ("Trade", "75"), ("Total", "200")], ["Reserve", 125]),
    ([("Item", "2025"), ("Trade", "75"), ("Total", "75")], ["Item", "2025"]),
    ([("Week", "1", "2"), ("Trade", "75", "80"), ("Total", "75", "80")], ["Week", "1", "2"]),
])
def test_the_first_row_of_a_continued_table_is_figures_not_a_heading(tmp_path, rows, first):
    source = _drawn(tmp_path, rows)
    table_export({"path": str(source), "page": 1, "output_path": str(tmp_path / "t.xlsx")})
    assert [cell.value for cell in load_workbook(tmp_path / "t.xlsx").active[1]] == first


def test_a_long_percentage_is_never_rounded_without_a_warning(tmp_path):
    source = _drawn(tmp_path, [["Item", "Rate"], ["Long", "100000000000000000000000000000.1%"], ["Short", "7.25%"]])
    report = export_pdf_to_excel(source, tmp_path / "out.xlsx")
    cells = [cell.value for row in load_workbook(tmp_path / "out.xlsx").worksheets[0].iter_rows() for cell in row]
    assert "100000000000000000000000000000.1%" in cells and 0.0725 in cells
    assert any("more digits than Excel can hold" in warning for warning in report.warnings)


def test_a_time_prints_its_seconds(tmp_path):
    book = Workbook()
    book.active.append(["Posted", datetime(2026, 12, 31, 9, 5, 7)])
    book.active.append(["Closed", datetime(2026, 12, 31, 17, 30)])
    book.save(tmp_path / "log.xlsx")
    convert_to_pdf(tmp_path / "log.xlsx", tmp_path / "log.pdf")
    page = _pages(tmp_path / "log.pdf")[0]
    assert "2026-12-31 09:05:07" in page and "2026-12-31 17:30" in page and "17:30:00" not in page
