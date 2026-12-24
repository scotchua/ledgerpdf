"""Export the table a person corrected on screen, exactly as it is shown.

The ordinary Excel export reads the PDF again, so it can never hold a
correction. This writer takes the matrix from the table editor instead and puts
every cell where the person sees it. It never re-reads a figure from the PDF to
fill or change a cell.

A second sheet says where the table came from and whether a person changed it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from . import DocumentIntelligenceError
from .export_excel import ExcelExportReport, _atomic_save_workbook

MAX_ROWS = 10_000
MAX_COLS = 256
MAX_CELLS = 200_000
MAX_CELL_CHARS = 32_767  # Excel's own limit
MAX_TOTAL_CHARS = 5_000_000
MAX_PERIOD_CHARS = 200
# Excel keeps 15 significant digits. A longer figure would change, so it stays text.
MAX_SIGNIFICANT_DIGITS = 15

TABLE_SHEET = "Corrected table"
NOTES_SHEET = "About this table"

_FIGURE_RE = re.compile(
    r"(?P<open>\(\s*)?"
    r"(?P<minus1>-\s*)?"
    r"(?P<currency>[$€£¥]\s*)?"
    r"(?P<open2>\(\s*)?"
    r"(?P<minus2>-\s*)?"
    r"(?P<whole>\d{1,3}(?:,\d{3})+|\d+)?"
    r"(?:\.(?P<decimals>\d+))?"
    r"(?P<percent1>\s*%)?"
    r"(?P<trailing>\s*-)?"
    r"(?P<close>\s*\))?"
    r"(?P<percent2>\s*%)?"
)


def _refuse(reason: str) -> DocumentIntelligenceError:
    return DocumentIntelligenceError("CORRECTED_TABLE_INVALID", reason)


@dataclass(frozen=True)
class CorrectedTable:
    matrix: list[list[str]]
    header_row_count: int = 0
    subtotal_rows: frozenset[int] = frozenset()
    column_periods: dict[int, str] = field(default_factory=dict)
    page_index: int | None = None


def _whole_number(value: Any, name: str, *, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise _refuse(f"{name} must be a whole number from {low} to {high}.")
    return value


def parse_corrected_table(raw: Any) -> CorrectedTable:
    """Check the shape and size of a corrected table. Nothing is repaired or guessed."""
    if not isinstance(raw, dict):
        raise _refuse("The corrected table is missing.")
    matrix = raw.get("matrix")
    if not isinstance(matrix, list) or not matrix or len(matrix) > MAX_ROWS:
        raise _refuse(f"The corrected table must have 1 to {MAX_ROWS} rows.")
    width = len(matrix[0]) if isinstance(matrix[0], list) else 0
    if not 1 <= width <= MAX_COLS:
        raise _refuse(f"The corrected table must have 1 to {MAX_COLS} columns.")
    if width * len(matrix) > MAX_CELLS:
        raise _refuse(f"The corrected table has more than {MAX_CELLS} cells.")
    total = 0
    for row in matrix:
        if not isinstance(row, list) or len(row) != width:
            raise _refuse("Every row of the corrected table must have the same number of columns.")
        for text in row:
            if not isinstance(text, str):
                raise _refuse("Every cell of the corrected table must be text.")
            if len(text) > MAX_CELL_CHARS:
                raise _refuse(f"A cell holds more than {MAX_CELL_CHARS} characters.")
            total += len(text)
    if total > MAX_TOTAL_CHARS:
        raise _refuse("The corrected table holds too much text to export.")

    rows = len(matrix)
    header_rows = _whole_number(raw.get("header_row_count", 0), "header_row_count", low=0, high=rows)
    subtotals = raw.get("subtotal_rows") or []
    if not isinstance(subtotals, list) or len(subtotals) > rows:
        raise _refuse("subtotal_rows must list rows of the table.")
    marked = frozenset(_whole_number(r, "subtotal_rows", low=0, high=rows - 1) for r in subtotals)

    raw_periods = raw.get("column_periods") or {}
    if not isinstance(raw_periods, dict) or len(raw_periods) > width:
        raise _refuse("column_periods must name columns of the table.")
    periods: dict[int, str] = {}
    for key, text in raw_periods.items():
        if not re.fullmatch(r"0|[1-9]\d{0,3}", str(key)) or int(key) >= width:
            raise _refuse("column_periods must name columns of the table.")
        if not isinstance(text, str) or len(text) > MAX_PERIOD_CHARS:
            raise _refuse("A column period is too long.")
        if text.strip():
            periods[int(key)] = text.strip()

    page_index = raw.get("page_index")
    if page_index is not None:
        page_index = _whole_number(page_index, "page_index", low=0, high=1_000_000)
    return CorrectedTable(
        matrix=[list(row) for row in matrix],
        header_row_count=header_rows,
        subtotal_rows=marked,
        column_periods=periods,
        page_index=page_index,
    )


def read_figure(text: str) -> tuple[Decimal, str] | None:
    """The value and Excel number format of a typed figure, or None when it is text.

    Only an unmistakable figure counts. Leading zeros, DR/CR letters, dates,
    unusual separators and figures too long for Excel to hold all stay text.
    """
    s = text.strip().replace("\u2212", "-")
    m = _FIGURE_RE.fullmatch(s)
    if not s or not m:
        return None
    whole, decimals = m["whole"] or "", m["decimals"] or ""
    if not whole and not decimals:
        return None
    if len(whole) > 1 and whole.startswith("0"):
        return None
    opened = bool(m["open"]) + bool(m["open2"])
    if opened != bool(m["close"]) or (m["percent1"] and m["percent2"]):
        return None
    signs = bool(opened) + bool(m["minus1"]) + bool(m["minus2"]) + bool(m["trailing"])
    if signs > 1:
        return None
    percent = bool(m["percent1"] or m["percent2"])
    if percent and m["currency"]:
        return None
    digits = whole.replace(",", "") + decimals
    if len(digits.lstrip("0")) > MAX_SIGNIFICANT_DIGITS or len(decimals) > 10:
        return None

    value = Decimal(f"{whole.replace(',', '') or '0'}.{decimals or '0'}")
    if percent:
        value /= 100
    if signs:
        value = -value

    number = "#,##0" if "," in whole else "0"
    if decimals:
        number += "." + "0" * len(decimals)
    symbol = (m["currency"] or "").strip()
    body = (f'"{symbol}"' if symbol else "") + number + ("%" if percent else "")
    if opened:
        return value, f"{body}_);({body})"
    if m["trailing"]:
        return value, f"{body};{body}-"
    return value, f"{body};-{body}"


def _write_text(cell: Any, text: str) -> None:
    """Store text as text. Excel never treats it as a formula, even if it is edited later."""
    cell.value = text
    cell.data_type = "s"
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        cell.quotePrefix = True


def export_corrected_table(
    source_pdf: str | Path,
    output_path: str | Path,
    table: CorrectedTable,
    *,
    extracted_matrix: list[list[str]] | None,
    source_sha256: str,
    overwrite: bool = False,
) -> ExcelExportReport:
    """Write the table shown on screen to its own workbook.

    `extracted_matrix` is what the PDF reads today. It is only compared, so the
    workbook can say truthfully whether a person changed the table.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = TABLE_SHEET
    figures = 0
    guarded = 0
    cleaned = 0
    widths = [10] * len(table.matrix[0])
    for r, row in enumerate(table.matrix):
        header = r < table.header_row_count
        bold = header or r in table.subtotal_rows
        for c, raw in enumerate(row):
            if not raw:
                continue
            text = ILLEGAL_CHARACTERS_RE.sub("", raw)
            if text != raw:
                cleaned += 1
            if not text:
                continue
            cell = ws.cell(row=r + 1, column=c + 1)
            figure = None if header else read_figure(text)
            if figure is not None:
                cell.value, cell.number_format = figure
                cell.alignment = Alignment(horizontal="right")
                figures += 1
            else:
                _write_text(cell, text)
                guarded += bool(cell.quotePrefix)
                cell.alignment = Alignment(wrap_text="\n" in text, vertical="top")
            if bold:
                cell.font = Font(bold=True)
            widths[c] = max(widths[c], min(52, max(len(line) for line in text.split("\n")) + 3))
    for c, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(c)].width = width
    if 0 < table.header_row_count < len(table.matrix):
        ws.freeze_panes = f"A{table.header_row_count + 1}"

    corrected = extracted_matrix != table.matrix
    notes = wb.create_sheet(NOTES_SHEET)
    lines: list[tuple[str, str]] = [
        ("Status", "Corrected by a person" if corrected else "Not corrected"),
        (
            "What this means",
            "A person changed this table in LedgerPDF. Its figures can differ from the PDF."
            if corrected
            else "This table matches what LedgerPDF read from the PDF.",
        ),
        ("Source PDF", Path(source_pdf).name),
    ]
    if table.page_index is not None:
        lines.append(("Page", str(table.page_index + 1)))
    lines.append(("Source fingerprint (SHA-256)", source_sha256))
    for col, period in sorted(table.column_periods.items()):
        lines.append((f"Period, column {get_column_letter(col + 1)}", period))
    if cleaned:
        lines.append(("Hidden characters removed", f"{cleaned} cell(s) held characters Excel cannot store."))
    for r, (label, text) in enumerate(lines, start=1):
        notes.cell(row=r, column=1, value=label).font = Font(bold=True)
        _write_text(notes.cell(row=r, column=2), ILLEGAL_CHARACTERS_RE.sub("", text))
    notes.column_dimensions["A"].width = 32
    notes.column_dimensions["B"].width = 80

    out = Path(output_path)
    _atomic_save_workbook(wb, out, overwrite=overwrite, source_paths=[Path(source_pdf)])
    return ExcelExportReport(
        output_path=str(out),
        profile="corrected_table" if corrected else "table_as_shown",
        layout_mode="one_sheet_per_table",
        sheet_names=list(wb.sheetnames),
        table_count=1,
        cell_count=len(table.matrix) * len(table.matrix[0]),
        numeric_cell_count=figures,
        sanitized_formula_cells=guarded,
        discrepancy_count=0,
        warnings=[f"Removed hidden characters from {cleaned} cell(s)."] if cleaned else [],
    )
