"""Export a PDF page's native text as an Excel table.

One command: table_export.  Reads the same painted words the evidence
extractor uses, groups them into rows and columns, parses numbers, and
writes a single-sheet .xlsx workbook.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import statistics
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
from openpyxl import Workbook

from .geometry import page_geom
from .pdf_snapshot import read_pdf_snapshot
from .text import _page_words


class TableExportRefusal(ValueError):
    """A structured refusal that carries a stable code for the UI."""
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _refuse(code: str, message: str) -> None:
    raise TableExportRefusal(code, message)


NUMBER_FMT = '#,##0.00;(#,##0.00)'
PERCENT_FMT = '0.00%'
BARE_FMT = '0'

_FIGURE = re.compile(r"(?P<before>[-$(]*)(?P<digits>\d{1,3}(?:,\d{3})+(?:\.\d*)?|\d+(?:\.\d*)?|\.\d+)(?P<after>[%)-]*)")
_LEADER = re.compile(r"[._\u2026\u00b7]+")
# A dash alone is how a printed schedule shows zero.
_ZERO_DASH = re.compile(r"[$(]?\s*[-\u2012-\u2015\u2212]\s*\)?")


def _number(text: str) -> tuple[int | float, str] | None:
    """(value, cell format) for a figure, or None when the text is not one.

    Digits with no comma, decimal, currency or sign are more often an account
    number or a count than an amount, so they keep their printed form. A space
    may set apart a currency sign, parenthesis or percent sign. One between
    digits, or beside a dash, may be the gap between two columns.
    """
    text = text.strip().replace("\u2212", "-")
    if re.search(r"[\d.,]\s+[\d.,]|-\s|\s-$", text):
        return None
    compact = text.replace(" ", "")
    match = _FIGURE.fullmatch(compact)
    if match is None:
        return None
    before, digits, after = match["before"], match["digits"], match["after"]
    if before not in ("", "$", "-", "-$", "$-", "(", "($", "$(") or after not in ("", "%", ")", "%)", ")%", "-"):
        return None
    if ("(" in before) != (")" in after) or (after == "-" and before not in ("", "$")):
        return None
    if compact == digits and digits.isdigit():
        # Excel would drop leading zeros and anything past 15 digits.
        if len(digits) > 15 or (len(digits) > 1 and digits[0] == "0"):
            return None
        return int(digits), BARE_FMT
    value = float(digits.replace(",", ""))
    if "%" in after:
        value /= 100
    if "-" in before or "(" in before or after == "-":
        value = -value
    return value, PERCENT_FMT if "%" in after else NUMBER_FMT


def _rows(words: list[dict]) -> list[list[dict]]:
    """Rows from top to bottom, each a left-to-right list of cells.

    A cell is a run of words with ordinary word spacing between them. Two
    figures are never one cell, however close their columns are printed.
    """
    words = [w for w in words if not _LEADER.fullmatch(w["t"])]
    if not words:
        return []
    height = statistics.median(w["box"][3] - w["box"][1] for w in words)
    char = statistics.median((w["box"][2] - w["box"][0]) / len(w["t"]) for w in words)
    gap = 1.5 * char

    def figure(text: str) -> bool:
        return _number(text) is not None or _ZERO_DASH.fullmatch(text) is not None

    lines: list[list[dict]] = []
    anchor = None
    # Display space runs top to bottom (ny grows downward), like mark positions.
    for w in sorted(words, key=lambda w: w["ny"]):
        if anchor is None or w["ny"] - anchor > 0.6 * height:
            lines.append([])
            anchor = w["ny"]
        lines[-1].append(w)

    rows = []
    for line in lines:
        row: list[dict] = []
        parts = [{"text": w["t"], "x0": w["box"][0], "x1": w["box"][2]}
                 for w in sorted(line, key=lambda w: w["box"][0])]
        for i in range(len(parts) - 3, -1, -1):
            if len(parts) < i + 3:
                continue
            low, dash, high = parts[i:i + 3]
            # An aging heading such as 31 - 60 is one label.
            if low["text"].isdigit() and high["text"].isdigit() and _ZERO_DASH.fullmatch(dash["text"]) and \
                    max(dash["x0"] - low["x1"], high["x0"] - dash["x1"]) <= 1.3 * char and \
                    int(low["text"]) < int(high["text"]):
                parts[i:i + 3] = [{"text": f"{low['text']} {dash['text']} {high['text']}",
                                   "x0": low["x0"], "x1": high["x1"]}]
        for part in parts:
            last = row[-1] if row else None
            own = max(char, (part["x1"] - part["x0"]) / len(part["text"]))
            opens = part["text"] in ("$", "(", "$(", "($", "-$")
            amount = "$" in part["text"] or (_number(part["text"]) or (0, BARE_FMT))[1] != BARE_FMT
            starts_figure = opens or figure(part["text"])
            # A currency sign is often printed at the far edge of its column.
            near = last is not None and part["x0"] - last["x1"] <= (own if amount else gap)
            if last and (last["text"] == "$" or (near and not (figure(last["text"]) and starts_figure))):
                last["text"] += f" {part['text']}"
                last["x1"] = max(last["x1"], part["x1"])
            else:
                row.append(part)
        rows.append(row)
    return rows


def _overlap(a: dict, b: dict) -> float:
    return min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])


def _grid(rows: list[list[dict]]) -> list[list[str | None]]:
    """Place every cell in a column, or refuse when the columns are not clear."""
    table = [row for row in rows if len(row) > 1]
    if len(table) < 2:
        _refuse("NO_TABLE", "No table with rows and columns was found on this page. No workbook was written.")

    def spans(cell: dict, own: list[dict]) -> bool:
        # A heading over several columns covers cells that other rows keep apart.
        covered = [sum(_overlap(cell, other) > 0 for other in row) for row in table if row is not own]
        across = sum(n > 1 for n in covered)
        return across > 0 and 2 * across >= sum(n > 0 for n in covered)

    # Titles and sentences stand alone on their row, so they never set a column.
    columns: list[dict] = []
    for cell in sorted((c for row in table for c in row if not spans(c, row)), key=lambda c: c["x0"]):
        if columns and cell["x0"] <= columns[-1]["x1"]:
            columns[-1]["x1"] = max(columns[-1]["x1"], cell["x1"])
        else:
            columns.append({"x0": cell["x0"], "x1": cell["x1"]})
    if len(columns) < 2:
        _refuse("NO_TABLE", "The columns on this page could not be told apart. No workbook was written.")

    grid: list[list[str | None]] = []
    for row in rows:
        out: list[str | None] = [None] * len(columns)
        for cell in row:
            under = [i for i, col in enumerate(columns) if _overlap(cell, col) > 0]
            if len(under) > 1 and (len(row) == 1 or spans(cell, row)):
                at = under[0]
            else:
                at = max(range(len(columns)), key=lambda i: _overlap(cell, columns[i]))
            if out[at] is None:
                out[at] = cell["text"]
            elif _number(cell["text"]) or _number(out[at]):
                # Two cells in one place would run a figure into its neighbor.
                _refuse("NO_TABLE", "The columns on this page could not be told apart. No workbook was written.")
            else:
                out[at] += f" {cell['text']}"
        grid.append(out)
    return grid


def table_export(command: dict) -> dict:
    path = command.get("path")
    if not isinstance(path, str):
        _refuse("UNSUPPORTED_PDF", "A source PDF path is required.")
    page_num = command.get("page")
    if not isinstance(page_num, int) or page_num < 1:
        _refuse("UNSUPPORTED_PDF", "A valid page number (1-based) is required.")
    rect = command.get("rect")
    if rect is not None:
        if not isinstance(rect, list) or len(rect) != 4 or not all(isinstance(v, (int, float)) for v in rect):
            _refuse("UNSUPPORTED_PDF", "rect must be [x0, y0, x1, y1] with numbers.")
        x0, y0, x1, y1 = rect
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            _refuse("UNSUPPORTED_PDF", "rect coordinates must be within 0..1 and x0<x1, y0<y1.")
    output_path = command.get("output_path")
    if not isinstance(output_path, str) or not output_path.lower().endswith(".xlsx"):
        _refuse("WRITE_FAILED", "Output path must end with .xlsx")
    if os.path.exists(output_path):
        _refuse("OUTPUT_EXISTS", f"Output file already exists: {output_path}")

    # Snapshot the source PDF
    try:
        data, digest = read_pdf_snapshot(path, operation="Table export",
                                         expected=command.get("expected_sha256"))
    except OSError:
        _refuse("UNSUPPORTED_PDF", "The source file is no longer available.")
    except ValueError as exc:
        _refuse("UNSUPPORTED_PDF", str(exc))

    # Validate page and get geometry
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            if pdf.is_encrypted:
                _refuse("UNSUPPORTED_PDF", "Encrypted PDFs cannot be exported.")
            page_count = len(pdf.pages)
            if page_num > page_count:
                _refuse("UNSUPPORTED_PDF", f"Page {page_num} is out of range (1-{page_count}).")
            geom = page_geom(pdf.pages[page_num - 1].obj)
    except pikepdf.PdfError:
        _refuse("UNSUPPORTED_PDF", "The file is not a readable PDF.")

    # Extract painted words (the same words the evidence system trusts)
    doc = pdfium.PdfDocument(data)
    try:
        page = doc[page_num - 1]
        text_page = page.get_textpage()
        try:
            words, truncated = _page_words(text_page, geom, 10000, painted_only=True)
        finally:
            text_page.close()
    finally:
        doc.close()

    if not words:
        _refuse("NO_TEXT", "Run OCR first, then try again.")

    # Optional crop rectangle (normalised display coordinates)
    if rect is not None:
        x0, y0, x1, y1 = rect
        words = [w for w in words if x0 <= w["nx"] <= x1 and y0 <= w["ny"] <= y1]
        if not words:
            _refuse("NO_TEXT", "Run OCR first, then try again.")
    if truncated:
        _refuse("UNSUPPORTED_PDF", "This page has too much text to export as one table.")

    rows = _rows(words)
    first_table_row = next((i for i, row in enumerate(rows) if len(row) > 1), len(rows))
    grid = _grid(rows)
    n_rows = len(grid)
    n_cols = len(grid[0])
    formatted = [any((_number(text) or (0, BARE_FMT))[1] != BARE_FMT for text in row if text)
                 for row in grid]

    def year(value) -> bool:
        return 1900 <= value <= 2100

    # Headings end at the first amount, or at the first plain figure that is not a year.
    first_figures = next((ri for ri, row in enumerate(grid) if formatted[ri] or (
        ri > first_table_row and any(not year(n[0]) for n in map(_number, filter(None, row)) if n))), n_rows)

    wb = Workbook()
    ws = wb.active
    ws.title = "Table"
    numeric = 0
    for ri, row in enumerate(grid):
        for ci, text in enumerate(row):
            if text is None:
                continue
            parsed = _number(text)
            # A year heading such as 2025 is a label, not an amount.
            if parsed is not None and parsed[1] == BARE_FMT and (
                    (ri <= first_table_row and not formatted[ri])
                    or (ri < first_figures and year(parsed[0]))):
                parsed = None
            cell = ws.cell(row=ri + 1, column=ci + 1)
            if parsed is None:
                cell.value = text
                cell.data_type = "s"  # text starting with "=" is never a formula
            else:
                cell.value, cell.number_format = parsed
                numeric += 1

    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()
    output_sha256 = hashlib.sha256(xlsx_bytes).hexdigest()

    # Write the file exclusively (fail if it already exists)
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'xb') as f:
        f.write(xlsx_bytes)

    return {
        "source_sha256": digest,
        "page": page_num,
        "rows": n_rows,
        "columns": n_cols,
        "numeric_cells": numeric,
        "output_path": output_path,
        "output_sha256": output_sha256,
    }
