"""Export a PDF page's native text as an Excel table.

One command: table_export.  Reads the same painted words the evidence
extractor uses, groups them into rows and columns, parses numbers, and
writes a single-sheet .xlsx workbook.
"""
from __future__ import annotations

import hashlib
import io
import os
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
        data, digest = read_pdf_snapshot(path, operation="Table export")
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

    # ---- row grouping ----
    heights = [w["box"][3] - w["box"][1] for w in words]
    median_height = statistics.median(heights) if heights else 0.01
    row_tolerance = 0.6 * median_height

    # Display space runs top to bottom (ny grows downward), like mark positions.
    ordered = sorted(words, key=lambda w: w["ny"])
    rows: list[list[dict]] = []
    current: list[dict] = []
    anchor = None
    for w in ordered:
        if anchor is None:
            current.append(w)
            anchor = w["ny"]
        elif w["ny"] - anchor > row_tolerance:
            rows.append(current)
            current = [w]
            anchor = w["ny"]
        else:
            current.append(w)
    if current:
        rows.append(current)

    # ---- column detection ----
    char_widths = []
    for w in words:
        text = w["t"]
        if len(text) > 0:
            char_widths.append((w["box"][2] - w["box"][0]) / len(text))
    median_char_width = statistics.median(char_widths) if char_widths else 0.01
    merge_gap = 0.5 * median_char_width

    intervals = sorted((w["box"][0], w["box"][2]) for w in words)
    merged: list[list[float]] = []
    for x0, x1 in intervals:
        if not merged:
            merged.append([x0, x1])
        else:
            last = merged[-1]
            if x0 <= last[1] + merge_gap:
                last[1] = max(last[1], x1)
            else:
                merged.append([x0, x1])
    columns = [(c[0], c[1]) for c in merged]

    # Assign every word to the column that contains its centre x
    word_col: dict[int, int] = {}
    for w in words:
        cx = w["nx"]
        for ci, (col_x0, col_x1) in enumerate(columns):
            if col_x0 <= cx <= col_x1:
                word_col[id(w)] = ci
                break
        else:
            # Fallback: nearest column centre
            centres = [(col_x0 + col_x1) / 2 for col_x0, col_x1 in columns]
            ci = min(range(len(centres)), key=lambda i: abs(cx - centres[i]))
            word_col[id(w)] = ci

    n_rows = len(rows)
    n_cols = len(columns)
    grid = [[[] for _ in range(n_cols)] for _ in range(n_rows)]
    for ri, row_words in enumerate(rows):
        for w in row_words:
            ci = word_col[id(w)]
            grid[ri][ci].append(w["t"])

    # ---- value parsing ----
    NUMBER_FMT = '#,##0.00;(#,##0.00)'
    PERCENT_FMT = '0.00%'

    def _parse_number(text: str):
        t = text.strip()
        if not t:
            return None
        if t.endswith('%'):
            body = t[:-1].strip().replace('$', '').replace(',', '').replace(' ', '')
            neg = False
            if body.startswith('(') and body.endswith(')'):
                body = body[1:-1]
                neg = True
            elif body.startswith('-'):
                body = body[1:]
                neg = True
            try:
                val = float(body)
            except ValueError:
                return None
            if neg:
                val = -val
            return val / 100, PERCENT_FMT
        # plain number
        s = t.replace('$', '').replace(',', '').replace(' ', '')
        neg = False
        if s.startswith('(') and s.endswith(')'):
            s = s[1:-1]
            neg = True
        elif s.startswith('-'):
            s = s[1:]
            neg = True
        try:
            val = float(s)
        except ValueError:
            return None
        if neg:
            val = -val
        return val, NUMBER_FMT

    wb = Workbook()
    ws = wb.active
    ws.title = "Table"
    numeric = 0
    # A first row with any text cell is a header: keep all of it as text, so a
    # year heading such as 2025 is not turned into 2,025.00.
    header_row = n_rows > 1 and any(
        grid[0][ci] and _parse_number(" ".join(grid[0][ci])) is None for ci in range(n_cols))
    for ri in range(n_rows):
        for ci in range(n_cols):
            parts = grid[ri][ci]
            if not parts:
                continue
            joined = " ".join(parts)
            parsed = None if (ri == 0 and header_row) else _parse_number(joined)
            if parsed is not None:
                value, fmt = parsed
                cell = ws.cell(row=ri + 1, column=ci + 1, value=value)
                cell.number_format = fmt
                numeric += 1
            else:
                ws.cell(row=ri + 1, column=ci + 1, value=joined)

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
