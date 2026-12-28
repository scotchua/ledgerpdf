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
import sys
from decimal import Decimal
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


BARE_FMT = '0'

# The widest ordinary space between two words, in average letter widths.
WORD_SPACE = 0.85

_FIGURE = re.compile(r"(?P<before>[-$(]*)(?P<digits>\d{1,3}(?:,\d{3})+(?:\.\d*)?|\d+(?:\.\d*)?|\.\d+)(?P<after>[%)-]*)")
_LEADER = re.compile(r"[._\u2026\u00b7]+")
# A dash alone is how a printed schedule shows zero.
_ZERO_DASH = re.compile(r"[$(]?\s*[-\u2012-\u2015\u2212]\s*\)?|-\$")


def _figure(text: str) -> tuple[Decimal, str] | None:
    """Exact value and cell format for a printed figure.

    Digits with no comma, decimal, currency or sign are more often an account
    number or a count than an amount, so they keep their printed form. A space
    may set apart a currency sign, parenthesis or percent sign. One between
    digits, or beside a dash, may be the gap between two columns.
    """
    text = text.strip().replace("\u2212", "-")
    if re.search(r"[\d.,]\s+[\d.,]|(?<!\$)-\s|\s-$", text):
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
        return Decimal(digits), BARE_FMT
    negative = "-" in before or "(" in before or after == "-"
    percent = "%" in after
    value = Decimal(("-" if negative else "") + digits.replace(",", "") + ("e-2" if percent else ""))
    places = max(2, len(digits.partition(".")[2]))
    fraction = "." + "0" * places
    if percent:
        return value, f"0{fraction}%"
    pattern = f"#,##0{fraction}"
    return value, f"{pattern};({pattern})"


def _number(text: str) -> tuple[int | float, str] | None:
    parsed = _figure(text)
    if parsed is None:
        return None
    value, cell_format = parsed
    if cell_format == BARE_FMT:
        return int(value), cell_format
    as_float = float(value)
    # A decimal must survive Excel's 15 significant digits and normal float range.
    if (value and abs(as_float) < sys.float_info.min) or Decimal(format(as_float, ".15g")) != value:
        return None
    # Excel limits custom format strings to 255 characters.
    if len(cell_format) > 255:
        return None
    return as_float, cell_format


def _dashes(parts: list[dict], elsewhere: list[dict], char: float, joined) -> list[dict]:
    """Join a dash to the words it belongs to, and leave a dash that shows zero on its own.

    A dash with a space beside it can be a minus sign (- 300.00), part of a label
    (1000 - Cash, 31 - 60) or a zero in the column next to a figure. It is a zero
    when other rows have an entry above or below it that stops short of the figure.
    """
    def zero(dash: dict, a: dict, b: dict) -> bool:
        for other in elsewhere:
            if other["x0"] > dash["x0"] or other["x1"] < dash["x1"] - 0.1 * char or \
                    _ZERO_DASH.fullmatch(other["text"]):  # another dash is just as unclear
                continue
            if (other["x1"] < b["x0"] if a is dash else other["x0"] > a["x1"]):
                # Words of one string share a column unless the dash lines up with an amount.
                if not joined(a, b) or (_figure(other["text"]) and abs(other["x1"] - dash["x1"]) < 0.6 * char):
                    return True
        return False

    def near(a: dict, b: dict) -> bool:
        return b["x0"] - a["x1"] <= (2 if joined(a, b) else 1.5) * char

    def close(a: dict, b: dict, dash: dict) -> bool:
        return near(a, b) and not zero(dash, a, b)

    def sure(a: dict, b: dict) -> None:
        # Drawn apart, more than a word space from the figure, and nothing above or below to tell.
        if not joined(a, b) and b["x0"] - a["x1"] > WORD_SPACE * char:
            _refuse("NO_TABLE", "A dash on this page could be a minus sign or a zero. No workbook was written.")

    def join(i: int, count: int, space: str) -> None:
        run = parts[i:i + count]
        parts[i:i + count] = [{"text": space.join(p["text"] for p in run), "x0": run[0]["x0"], "x1": run[-1]["x1"],
                               "first": run[0]["first"], "last": run[-1]["last"]}]

    for i in range(len(parts) - 1, -1, -1):
        dash = parts[i]
        if dash["text"] == "-$" and i + 1 < len(parts):
            high = parts[i + 1]
            if high["text"][0] in ".0123456789" and _figure(high["text"]) and \
                    joined(dash, high) and close(dash, high, dash):
                join(i, 2, " ")
            continue
        if not re.fullmatch(r"[-\u2012-\u2015\u2212]", dash["text"]):
            continue
        low, high = parts[i - 1] if i else None, parts[i + 1] if i + 1 < len(parts) else None
        left = low and _figure(low["text"])
        right = high and _figure(high["text"])
        after = high and (close(dash, high, dash) or (
            high["text"].startswith("$") and joined(dash, high) and not zero(dash, dash, high)))
        before = low and close(low, dash, dash)
        if left and right:
            # An aging heading such as 31 - 60 is one label.
            aging = low["text"].isdigit() and high["text"].isdigit() and \
                max(dash["x0"] - low["x1"], high["x0"] - dash["x1"]) <= 1.3 * char
            printed = joined(low, dash) and joined(dash, high) and near(low, dash) and near(dash, high)
            if left[0] < right[0] and (aging or printed or (before and after)):
                join(i - 1, 3, " ")
                continue
        if after and re.match(r"[^\W\d_]", high["text"]) and not (left and left[1] != BARE_FMT):
            join(i, 2, " ")
        elif after and (high["text"] == "$" or (right and high["text"][0] in "$.0123456789")):
            sure(dash, high)
            dash["text"] = "-"
            join(i, 2, "")
            if high["text"] == "$":
                parts[i]["dollar_x"] = high["x0"]
        elif before and low["text"] == "$" and right and high["text"][0] in ".0123456789" and \
                not zero(dash, dash, high):
            sure(low, dash)
            dash["text"] = "-"
            join(i - 1, 2, "")
            parts[i - 1]["dollar_x"] = low["x0"]
        elif before and left and left[1] != BARE_FMT and not after and low["text"][-1] in "0123456789.":
            sure(low, dash)
            dash["text"] = "-"
            join(i - 1, 2, "")
        elif high and high["text"].startswith("$") and not zero(dash, dash, high):
            sure(dash, high)
    return parts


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
        return _figure(text) is not None or _ZERO_DASH.fullmatch(text) is not None

    lines: list[list[dict]] = []
    anchor = None
    # Display space runs top to bottom (ny grows downward), like mark positions.
    for w in sorted(words, key=lambda w: w["ny"]):
        if anchor is None or w["ny"] - anchor > 0.6 * height:
            lines.append([])
            anchor = w["ny"]
        lines[-1].append(w)

    def measured(w: dict) -> dict:
        drawn = [glyph[0] for glyph in w.get("_glyphs") or [None]]
        return {"text": w["t"], "x0": w["box"][0], "x1": w["box"][2], "first": drawn[0], "last": drawn[-1]}

    def joined(a: dict, b: dict) -> bool:
        """Whether two words were drawn as one string."""
        return a["last"] is not None and a["last"] == b["first"]

    split = [[measured(w) for w in sorted(line, key=lambda w: w["box"][0])] for line in lines]
    accounting_columns = [
        (line, sign["x0"], peer["x0"], peer["x1"])
        for line in split for sign, peer in zip(line, line[1:])
        if sign["text"] == "$" and _figure(peer["text"])
    ]
    rows = []
    for line in split:
        elsewhere = [part for other in split if other is not line for part in other]
        parts = _dashes(list(line), elsewhere, char, joined)
        row: list[dict] = []
        for part in parts:
            last = row[-1] if row else None
            opens = part["text"] in ("$", "(", "$(", "($")
            parsed = _figure(part["text"])
            amount = "$" in part["text"] or (parsed is not None and parsed[1] != BARE_FMT)
            starts_figure = opens or figure(part["text"])
            # A currency sign is often printed at the far edge of its column.
            near = last is not None and part["x0"] - last["x1"] <= (
                2 * char if joined(last, part) else WORD_SPACE * char if amount else gap)
            accounting = False
            if last and last["text"] in ("-$", "$-") and "dollar_x" in last and \
                    parsed and part["text"][0] in ".0123456789":
                # A distant amount needs another row showing the same accounting column.
                accounting = near or any(
                    other is not line and abs(dollar_x - last["dollar_x"]) <= WORD_SPACE * char and
                    min(abs(left - part["x0"]), abs(right - part["x1"])) <= WORD_SPACE * char
                    for other, dollar_x, left, right in accounting_columns
                )
            if last and (last["text"] == "$" or accounting or
                         (near and not (figure(last["text"]) and starts_figure))):
                last["text"] += f" {part['text']}"
                last["x1"] = max(last["x1"], part["x1"])
                last["last"] = part["last"]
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
            elif _figure(cell["text"]) or _figure(out[at]):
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
    formatted = [any((_figure(text) or (0, BARE_FMT))[1] != BARE_FMT for text in row if text)
                 for row in grid]

    def year(value) -> bool:
        return 1900 <= value <= 2100

    def numbered(row) -> bool:
        # Columns headed 1, 2, 3 are labels. Any other plain figure in the first
        # row is an amount: a table carried over from the last page has no heading.
        figures = [n[0] for n in map(_number, filter(None, row)) if n]
        return len(figures) > 1 and figures == list(range(1, len(figures) + 1))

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
                    (ri <= first_table_row and not formatted[ri] and (
                        ri < first_table_row or year(parsed[0]) or numbered(row)))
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
