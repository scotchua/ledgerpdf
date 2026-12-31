"""Milestone 4: Enterprise Multi-Strategy Table Extraction Engine.

Implements three independent extraction strategies plus competing-interpretation
selection, multi-page table continuation joining, and an interactive reversible
TableCorrectionSession with reusable JSON extraction configs:

1. VectorLineStrategy        — bordered & partially bordered tables from PDF vector rules
2. RasterLineStrategy        — OpenCV morphological H/V line detection for scanned tables
3. AlignmentWhitespaceStrategy — borderless financial/accounting tables via X-projection
                               gutters, numeric right-edge alignment, indented hierarchy,
                               side-by-side table splitting, and prose-interruption splitting

All cells preserve exact auditable `SourceRef` coordinates and provenance
(`extracted` | `ocr` | `inferred`). Zero AGPL/GPL dependencies.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import os
if os.environ.get("LEDGERPDF_NO_OPENCV", "").strip().lower() in ("1", "true", "yes"):
    cv2 = None  # type: ignore[assignment]
else:
    try:
        import cv2
    except ImportError:
        cv2 = None  # type: ignore[assignment]
import numpy as np
import pypdfium2 as pdfium

from . import (
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)
from .analyzer import AnalysisOptions, analyze_pdf
from .ir import (
    BBox,
    DocumentModel,
    FontStyle,
    PageModel,
    SourceRef,
    TableCellIR,
    TableIR,
    WordSpan,
)
from .ocr_engine import OcrOptions, ocr_pdf

_CURRENCY_RE = re.compile(
    r"^\s*[\$\€\£\¥]?\s*\(?\s*-?\d{1,3}(?:[,\.\s]\d{3})*(?:[\.,]\d+)?\s*-?\s*\)?\s*(?:CR|DR)?\s*$",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"^\s*\(?\s*-?\d+(?:[\.,]\d+)?\s*%?\s*\)?\s*%$")
_DATE_RE = re.compile(
    r"^(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})$",
    re.IGNORECASE,
)
_DASH_EMPTY_RE = re.compile(r"^\s*[—–\-]+\s*$")
_SUBTOTAL_RE = re.compile(r"\b(?:subtotal|sub-total|total\s+(?!assets\b|liabilities\b|equity\b|revenue\b|expenses\b))\b", re.IGNORECASE)
_GRAND_TOTAL_RE = re.compile(
    r"^\s*(?:grand\s+total|total\s+assets|total\s+liabilities(?:\s+and\s+(?:stockholders'?|shareholders'?|owners'?)\s+equity)?|"
    r"net\s+income|net\s+loss|total\s+revenue|total\s+expenses|ending\s+balance|total)\b",
    re.IGNORECASE,
)


def infer_cell_data_type(text: str) -> str:
    s = text.strip()
    if not s or _DASH_EMPTY_RE.match(s):
        return "empty"
    if "%" in s and _PERCENT_RE.match(s):
        return "percent"
    if _DATE_RE.match(s):
        return "date"
    if any(ch in s for ch in ("$", "€", "£", "¥")) and _CURRENCY_RE.match(s):
        return "currency"
    if _CURRENCY_RE.match(s):
        return "number"
    return "text"


# Period labels that are column headings, not amounts (e.g. "2025", "FY2025", "Q4 2025")
_PERIOD_LABEL_RE = re.compile(r"(?:FY\s*)?(?:19|20)\d{2}|Q[1-4]\s*(?:19|20)\d{2}", re.IGNORECASE)
# Unformatted decimal amounts the grouped-number pattern does not cover (e.g. "15663.23", "-2500.10", "(812.5)")
_UNGROUPED_DECIMAL_AMOUNT_RE = re.compile(
    r"^\s*[\$\€\£\¥]?\s*\(?\s*[-−]?\s*[\$\€\£\¥]?\s*\d+\.\d+\s*\)?\s*-?\s*(?:CR|DR)?\s*$",
    re.IGNORECASE,
)


def cell_text_is_amount(text: str) -> bool:
    """True when a cell carries a numeric/monetary amount (grouped or ungrouped), never a period label."""
    s = (text or "").strip()
    if not s or _PERIOD_LABEL_RE.fullmatch(s):
        return False
    if infer_cell_data_type(s) in ("number", "currency", "percent"):
        return True
    return bool(_UNGROUPED_DECIMAL_AMOUNT_RE.match(s))


def resolve_header_rows(table: "ExtractedTable") -> list[int]:
    """Header rows consumers must exclude from data, without ever promoting a data row to a header.

    - Explicit `header_rows` (extractor inference or a human `set_header_rows` decision) are honored.
    - A table carrying no header metadata gets row 0 as a header only when that row carries no
      amount (e.g. "Account | Amount" or "Account | 2024 | 2025"). A headerless schedule whose first
      row is "Advisory Services | 15,663.23" keeps that row as data.
    """
    if table.header_rows:
        return sorted({h for h in table.header_rows if 0 <= h < table.row_count})
    if table.row_count < 1:
        return []
    row0 = [c for c in table.cells if c.row == 0 and c.text.strip()]
    if not row0:
        return []
    if any(cell_text_is_amount(c.text) for c in row0):
        return []
    return [0]


@dataclass
class ExtractedCell:
    row: int
    col: int
    row_span: int
    col_span: int
    text: str
    box: BBox
    is_header: bool = False
    data_type: str = "text"
    alignment: str = "left"  # "left" | "right" | "center"
    indent_level: int = 0
    row_role: str = "data"  # "header" | "data" | "subtotal" | "grand_total" | "section_header" | "blank"
    provenance: str = "extracted"
    confidence: float = 1.0
    source_ref: SourceRef | None = None

    def to_ir(self) -> TableCellIR:
        return TableCellIR(
            row=self.row,
            col=self.col,
            row_span=self.row_span,
            col_span=self.col_span,
            text=self.text,
            box=self.box,
            is_header=self.is_header,
            data_type=self.data_type,
            provenance=self.provenance,
            confidence=self.confidence,
            source_ref=self.source_ref,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "col": self.col,
            "rowSpan": self.row_span,
            "colSpan": self.col_span,
            "text": self.text,
            "box": self.box.to_list(),
            "isHeader": self.is_header,
            "dataType": self.data_type,
            "alignment": self.alignment,
            "indentLevel": self.indent_level,
            "rowRole": self.row_role,
            "provenance": self.provenance,
            "confidence": round(self.confidence, 4),
            "sourceRef": self.source_ref.to_dict() if self.source_ref else None,
        }


@dataclass
class CompetingInterpretation:
    strategy: str
    row_count: int
    col_count: int
    score: float
    reason: str


@dataclass
class ExtractedTable:
    table_id: str
    page_index: int
    source_pages: list[int]
    box: BBox
    row_count: int
    col_count: int
    col_boundaries: list[float]  # len = col_count + 1
    row_boundaries: list[float]  # len = row_count + 1
    cells: list[ExtractedCell]
    strategy: str
    confidence: float
    uncertain: bool = False
    competing_interpretations: list[CompetingInterpretation] = field(default_factory=list)
    repeated_header_removed: bool = False
    header_rows: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    file_sha256: str = ""

    def cell_at(self, row: int, col: int) -> ExtractedCell | None:
        for c in self.cells:
            if c.row <= row < c.row + c.row_span and c.col <= col < c.col + c.col_span:
                return c
        return None

    def to_matrix(self) -> list[list[str]]:
        grid = [["" for _ in range(self.col_count)] for _ in range(self.row_count)]
        for c in self.cells:
            if 0 <= c.row < self.row_count and 0 <= c.col < self.col_count:
                grid[c.row][c.col] = c.text
        return grid

    def to_ir(self) -> TableIR:
        return TableIR(
            table_id=self.table_id,
            page_index=self.page_index,
            box=self.box,
            row_count=self.row_count,
            col_count=self.col_count,
            cells=tuple(c.to_ir() for c in self.cells),
            strategy=self.strategy,
            confidence=self.confidence,
            uncertain=self.uncertain,
            warnings=tuple(self.warnings),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tableId": self.table_id,
            "pageIndex": self.page_index,
            "sourcePages": self.source_pages,
            "box": self.box.to_list(),
            "rowCount": self.row_count,
            "colCount": self.col_count,
            "colBoundaries": [round(x, 5) for x in self.col_boundaries],
            "rowBoundaries": [round(y, 5) for y in self.row_boundaries],
            "strategy": self.strategy,
            "confidence": round(self.confidence, 4),
            "uncertain": self.uncertain,
            "competingInterpretations": [asdict(ci) for ci in self.competing_interpretations],
            "repeatedHeaderRemoved": self.repeated_header_removed,
            "headerRows": self.header_rows,
            "warnings": self.warnings,
            "cells": [c.to_dict() for c in self.cells],
            "matrix": self.to_matrix(),
        }


@dataclass
class TableExtractionResult:
    file_sha256: str
    page_count: int
    tables: list[ExtractedTable]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fileSha256": self.file_sha256,
            "pageCount": self.page_count,
            "tableCount": len(self.tables),
            "tables": [t.to_dict() for t in self.tables],
            "warnings": self.warnings,
        }


# ---------------------------------------------------------------------------
# Helpers: clustering, word assignment, row roles, indentation
# ---------------------------------------------------------------------------

def _cluster_coords(values: list[float], tol: float = 0.006) -> list[float]:
    if not values:
        return []
    vals = sorted(values)
    clusters: list[list[float]] = [[vals[0]]]
    for v in vals[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _words_in_region(words: tuple[WordSpan, ...], region: BBox | None) -> list[WordSpan]:
    if region is None:
        return list(words)
    return [
        w for w in words
        if region.x0 - 0.004 <= w.box.cx <= region.x1 + 0.004
        and region.y0 - 0.004 <= w.box.cy <= region.y1 + 0.004
    ]


def _join_words_sorted(words: list[WordSpan]) -> str:
    if not words:
        return ""
    # Group words into visual lines within the cell
    sorted_w = sorted(words, key=lambda w: (round(w.box.cy, 3), w.box.x0))
    lines: list[list[WordSpan]] = []
    for w in sorted_w:
        if not lines:
            lines.append([w])
            continue
        ref_h = max(0.008, lines[-1][0].box.height)
        if abs(w.box.cy - lines[-1][0].box.cy) <= ref_h * 0.65:
            lines[-1].append(w)
        else:
            lines.append([w])
    rendered = [" ".join(w.text for w in sorted(ln, key=lambda x: x.box.x0)) for ln in lines]
    return "\n".join(rendered).strip()


def _detect_column_alignments(cells: list[ExtractedCell], col_count: int, col_bounds: list[float]) -> None:
    for c in range(col_count):
        col_cells = [cell for cell in cells if cell.col == c and not cell.is_header and cell.text.strip()]
        if not col_cells:
            continue
        num_like = sum(1 for cell in col_cells if cell.data_type in ("number", "currency", "percent"))
        if num_like / len(col_cells) >= 0.5:
            for cell in cells:
                if cell.col == c:
                    cell.alignment = "right"
        else:
            col_cx = (col_bounds[c] + col_bounds[c + 1]) * 0.5
            centered = sum(1 for cell in col_cells if abs(cell.box.cx - col_cx) < 0.015)
            align = "center" if centered / len(col_cells) >= 0.7 else "left"
            for cell in cells:
                if cell.col == c:
                    cell.alignment = align


def _detect_indents_and_roles(
    cells: list[ExtractedCell],
    row_count: int,
    col_count: int,
    explicit_header_rows: list[int] | None = None,
) -> list[int]:
    by_row: dict[int, list[ExtractedCell]] = {r: [] for r in range(row_count)}
    for cell in cells:
        by_row.setdefault(cell.row, []).append(cell)

    # Identify header rows (top rows containing non-numeric labels before first numeric row)
    header_rows: list[int] = list(explicit_header_rows) if explicit_header_rows is not None else []
    if explicit_header_rows is None:
        for r in range(min(3, row_count)):
            row_cells = by_row.get(r, [])
            non_empty = [c for c in row_cells if c.text.strip()]
            if not non_empty:
                continue
            num_cells = [
                c for c in non_empty
                if c.data_type in ("number", "currency", "percent") or cell_text_is_amount(c.text)
            ]
            if not num_cells:
                header_rows.append(r)
            else:
                break
        if not header_rows and row_count >= 2:
            # Check if row 0 is purely text/date headers (e.g. "2024", "2025")
            r0 = by_row.get(0, [])
            if any(re.fullmatch(r"(?:FY\s*)?20\d{2}|Q[1-4]\s*20\d{2}", c.text.strip()) for c in r0):
                header_rows.append(0)

    for r in header_rows:
        for cell in by_row.get(r, []):
            cell.is_header = True
            cell.row_role = "header"

    # Compute left-column indentation levels for data rows
    first_col_x0s = [
        c.box.x0 for c in cells
        if c.col == 0 and not c.is_header and c.text.strip()
    ]
    indent_stops = _cluster_coords(first_col_x0s, tol=0.008) if first_col_x0s else []

    for r in range(row_count):
        if r in header_rows:
            continue
        row_cells = sorted(by_row.get(r, []), key=lambda c: c.col)
        non_empty = [c for c in row_cells if c.text.strip()]
        if not non_empty:
            for c in row_cells:
                c.row_role = "blank"
            continue

        label_text = row_cells[0].text.strip() if row_cells else ""
        has_numeric = any(
            c.data_type in ("number", "currency", "percent") or cell_text_is_amount(c.text)
            for c in row_cells[1:]
        )
        role = "data"
        if _GRAND_TOTAL_RE.match(label_text) and has_numeric:
            role = "grand_total"
        elif _SUBTOTAL_RE.search(label_text) and has_numeric:
            role = "subtotal"
        elif label_text and not has_numeric and len(non_empty) == 1:
            role = "section_header"

        for c in row_cells:
            c.row_role = role
            if c.col == 0 and indent_stops and c.text.strip():
                nearest_idx = min(range(len(indent_stops)), key=lambda i: abs(indent_stops[i] - c.box.x0))
                c.indent_level = nearest_idx

    return header_rows


def _build_table_from_grid(
    *,
    table_id: str,
    page: PageModel,
    file_sha256: str,
    words: list[WordSpan],
    x_bounds: list[float],
    y_bounds: list[float],
    strategy: str,
    h_segments: list[tuple[float, float, float]] | None = None,
    v_segments: list[tuple[float, float, float]] | None = None,
    base_confidence: float = 0.9,
) -> ExtractedTable | None:
    if len(x_bounds) < 2 or len(y_bounds) < 2:
        return None
    row_count = len(y_bounds) - 1
    col_count = len(x_bounds) - 1
    if row_count < 1 or col_count < 1:
        return None

    # Determine merged cells when vector/raster segments are supplied
    def has_v_wall(x: float, y0: float, y1: float) -> bool:
        if v_segments is None:
            return True
        span = max(1e-5, y1 - y0)
        covered = 0.0
        for vx, vy0, vy1 in v_segments:
            if abs(vx - x) <= 0.008:
                ov = max(0.0, min(y1, vy1) - max(y0, vy0))
                covered += ov
        return covered >= span * 0.55

    def has_h_wall(y: float, x0: float, x1: float) -> bool:
        if h_segments is None:
            return True
        span = max(1e-5, x1 - x0)
        covered = 0.0
        for hy, hx0, hx1 in h_segments:
            if abs(hy - y) <= 0.008:
                ov = max(0.0, min(x1, hx1) - max(x0, hx0))
                covered += ov
        return covered >= span * 0.55

    visited = [[False] * col_count for _ in range(row_count)]
    cells: list[ExtractedCell] = []
    used_word_ids: set[str] = set()

    for r in range(row_count):
        for c in range(col_count):
            if visited[r][c]:
                continue
            c_end = c
            while c_end + 1 < col_count and not visited[r][c_end + 1]:
                if not has_v_wall(x_bounds[c_end + 1], y_bounds[r], y_bounds[r + 1]):
                    c_end += 1
                else:
                    break
            r_end = r
            while r_end + 1 < row_count:
                if any(visited[r_end + 1][cc] for cc in range(c, c_end + 1)):
                    break
                if not has_h_wall(y_bounds[r_end + 1], x_bounds[c], x_bounds[c_end + 1]):
                    r_end += 1
                else:
                    break

            for rr in range(r, r_end + 1):
                for cc in range(c, c_end + 1):
                    visited[rr][cc] = True

            cell_box = BBox(x_bounds[c], y_bounds[r], x_bounds[c_end + 1], y_bounds[r_end + 1])
            cell_words = [
                w for w in words
                if cell_box.x0 - 0.004 <= w.box.cx <= cell_box.x1 + 0.004
                and cell_box.y0 - 0.004 <= w.box.cy <= cell_box.y1 + 0.004
                and w.word_id not in used_word_ids
            ]
            for w in cell_words:
                used_word_ids.add(w.word_id)

            text = _join_words_sorted(cell_words)
            if cell_words:
                tight_box = cell_words[0].box
                for w in cell_words[1:]:
                    tight_box = tight_box.union(w.box)
                prov = "ocr" if any(w.provenance == "ocr" for w in cell_words) else "extracted"
                conf = sum(w.confidence for w in cell_words) / len(cell_words)
                engine = cell_words[0].engine
            else:
                tight_box = cell_box
                prov = "extracted"
                conf = base_confidence
                engine = strategy

            cells.append(
                ExtractedCell(
                    row=r,
                    col=c,
                    row_span=r_end - r + 1,
                    col_span=c_end - c + 1,
                    text=text,
                    box=tight_box,
                    data_type=infer_cell_data_type(text),
                    provenance=prov,
                    confidence=round(conf, 4),
                    source_ref=SourceRef(
                        file_sha256=file_sha256,
                        page_index=page.page_index,
                        page_number=page.page_number,
                        box=tight_box,
                        provenance=prov,
                        confidence=round(conf, 4),
                        engine=engine,
                    ),
                )
            )

    non_empty = [cell for cell in cells if cell.text.strip()]
    if len(non_empty) < 2:
        return None

    header_rows = _detect_indents_and_roles(cells, row_count, col_count)
    _detect_column_alignments(cells, col_count, x_bounds)

    tbox = BBox(x_bounds[0], y_bounds[0], x_bounds[-1], y_bounds[-1])
    avg_conf = sum(c.confidence for c in non_empty) / len(non_empty)
    return ExtractedTable(
        table_id=table_id,
        page_index=page.page_index,
        source_pages=[page.page_index],
        box=tbox,
        row_count=row_count,
        col_count=col_count,
        col_boundaries=x_bounds,
        row_boundaries=y_bounds,
        cells=cells,
        strategy=strategy,
        confidence=round(min(0.99, (base_confidence + avg_conf) * 0.5), 4),
        header_rows=header_rows,
        file_sha256=file_sha256,
    )


# ---------------------------------------------------------------------------
# Strategy 1: VectorLineStrategy (bordered & partially bordered PDF tables)
# ---------------------------------------------------------------------------

class VectorLineStrategy:
    name = "vector_lines"

    def extract(
        self,
        page: PageModel,
        file_sha256: str,
        words: list[WordSpan],
        region: BBox | None = None,
    ) -> list[ExtractedTable]:
        h_segs: list[tuple[float, float, float]] = []
        v_segs: list[tuple[float, float, float]] = []

        for vec in page.vectors:
            b = vec.box
            if region is not None and not b.intersects(region, pad=0.01):
                continue
            if vec.kind == "rect" and b.width >= 0.02 and b.height >= 0.01:
                h_segs.append((b.y0, b.x0, b.x1))
                h_segs.append((b.y1, b.x0, b.x1))
                v_segs.append((b.x0, b.y0, b.y1))
                v_segs.append((b.x1, b.y0, b.y1))
            elif vec.kind == "line":
                if b.height <= 0.005 and b.width >= 0.03:
                    h_segs.append((b.cy, b.x0, b.x1))
                elif b.width <= 0.005 and b.height >= 0.015:
                    v_segs.append((b.cx, b.y0, b.y1))

        if len(h_segs) < 2:
            return []

        # Group connected/overlapping vector boxes AND aligned horizontal-only table rules (DI-004)
        seg_boxes = [BBox(x0, y - 0.003, x1, y + 0.003) for y, x0, x1 in h_segs] + [
            BBox(x - 0.003, y0, x + 0.003, y1) for x, y0, y1 in v_segs
        ]

        aws_probe = AlignmentWhitespaceStrategy()

        def _boxes_belong_to_same_table(a: BBox, b: BBox) -> bool:
            if a.intersects(b, pad=0.012):
                return True
            # Horizontal-only rules sharing the same column span
            x_ov = max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0))
            min_w = max(1e-5, min(a.width, b.width))
            if x_ov / min_w >= 0.72:
                y_gap = max(0.0, max(a.y0, b.y0) - min(a.y1, b.y1))
                if y_gap <= 0.048:
                    return True
                # Classic accounting 3-rule table: header underline + unruled multi-column body rows + total rules
                # Full-page financial schedules often span 70-88% of page height between header rule and total rule.
                if y_gap <= 0.92:
                    y_lo_g = min(a.y1, b.y1)
                    y_hi_g = max(a.y0, b.y0)
                    x_lo_g = min(a.x0, b.x0) - 0.008
                    x_hi_g = max(a.x1, b.x1) + 0.008
                    between = [
                        w for w in words
                        if x_lo_g <= w.box.cx <= x_hi_g and y_lo_g <= w.box.cy <= y_hi_g
                    ]
                    if between:
                        b_rows = aws_probe._group_visual_rows(between)
                        multi_col = sum(1 for r in b_rows if len(aws_probe._row_chunks(r, gap_thresh=0.015)) >= 2)
                        # Merge only when intervening rows are overwhelmingly multi-column tabular data (not prose)
                        if b_rows and (multi_col / len(b_rows)) >= 0.8:
                            return True
            return False

        groups: list[BBox] = []
        for sb in seg_boxes:
            merged = False
            for i, gb in enumerate(groups):
                if _boxes_belong_to_same_table(gb, sb):
                    groups[i] = gb.union(sb)
                    merged = True
                    break
            if not merged:
                groups.append(sb)
        # Converge multi-row horizontal rule merges
        changed = True
        while changed:
            changed = False
            new_groups: list[BBox] = []
            for gb in groups:
                hit = False
                for i, ng in enumerate(new_groups):
                    if _boxes_belong_to_same_table(ng, gb):
                        new_groups[i] = ng.union(gb)
                        hit = True
                        changed = True
                        break
                if not hit:
                    new_groups.append(gb)
            groups = new_groups

        tables: list[ExtractedTable] = []
        for idx, gbox in enumerate(sorted(groups, key=lambda b: (b.y0, b.x0))):
            gh = [s for s in h_segs if gbox.y0 - 0.01 <= s[0] <= gbox.y1 + 0.01 and s[2] >= gbox.x0 - 0.01 and s[1] <= gbox.x1 + 0.01]
            gv = [s for s in v_segs if gbox.x0 - 0.01 <= s[0] <= gbox.x1 + 0.01 and s[2] >= gbox.y0 - 0.01 and s[1] <= gbox.y1 + 0.01]
            ys = _cluster_coords([s[0] for s in gh], tol=0.006)
            xs = _cluster_coords([s[0] for s in gv], tol=0.006)

            # Use tight vertical bounds [ys[0], ys[-1]] when horizontal rules frame the table,
            # while rescuing an underline-style multi-column header row sitting immediately above ys[0]
            # (never sucking in single-chunk spanning titles sitting above the table!).
            y_lo = (ys[0] - 0.002) if len(ys) >= 2 else (gbox.y0 - 0.005)
            y_hi = (ys[-1] + 0.002) if len(ys) >= 2 else (gbox.y1 + 0.005)
            gwords = [
                w for w in words
                if gbox.x0 - 0.008 <= w.box.cx <= gbox.x1 + 0.008
                and y_lo <= w.box.cy <= y_hi
            ]
            if len(ys) >= 2:
                gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1) if ys[i + 1] - ys[i] > 0.005]
                row_h = sorted(gaps)[len(gaps) // 2] if gaps else 0.024
                above_cands = [
                    w for w in words
                    if gbox.x0 - 0.008 <= w.box.cx <= gbox.x1 + 0.008
                    and (ys[0] - row_h * 1.25) <= w.box.cy < y_lo
                ]
                if above_cands:
                    aws = AlignmentWhitespaceStrategy()
                    above_rows = aws._group_visual_rows(above_cands)
                    # Check closest visual row immediately above ys[0]
                    cand_hdr = above_rows[-1]
                    if len(aws._row_chunks(cand_hdr, gap_thresh=0.015)) >= 2:
                        gwords = list(cand_hdr) + gwords
                # Similarly rescue contiguous multi-column trailing rows (e.g. unshaded Total row
                # immediately below alternating-background shaded zebra rows!)
                below_cands = [
                    w for w in words
                    if gbox.x0 - 0.008 <= w.box.cx <= gbox.x1 + 0.008
                    and y_hi < w.box.cy <= (ys[-1] + row_h * 1.55)
                ]
                if below_cands:
                    aws_b = AlignmentWhitespaceStrategy()
                    below_rows = aws_b._group_visual_rows(below_cands)
                    if below_rows and len(aws_b._row_chunks(below_rows[0], gap_thresh=0.015)) >= 2:
                        gwords = gwords + list(below_rows[0])
            if len(gwords) < 2:
                continue

            if len(xs) >= 3 and len(ys) >= 3:
                # Full bordered grid (may have merged cells!)
                tbl = _build_table_from_grid(
                    table_id=f"p{page.page_index}_vec_{idx}",
                    page=page,
                    file_sha256=file_sha256,
                    words=gwords,
                    x_bounds=xs,
                    y_bounds=ys,
                    strategy="vector_lines",
                    h_segments=gh,
                    v_segments=gv,
                    base_confidence=0.96,
                )
                if tbl is not None:
                    tables.append(tbl)
            elif len(gh) >= 2:
                # Partially bordered table (horizontal rules only — infer columns from whitespace/alignment!)
                inferred = AlignmentWhitespaceStrategy().extract_from_band(
                    page=page,
                    file_sha256=file_sha256,
                    words=gwords,
                    table_id=f"p{page.page_index}_vecpart_{idx}",
                    strategy_name="vector_partial_hybrid",
                    base_confidence=0.92,
                    hint_h_rules=ys,
                )
                if inferred is not None:
                    tables.append(inferred)
        return tables


# ---------------------------------------------------------------------------
# Strategy 2: RasterLineStrategy (OpenCV morphological H/V grid on scanned pages)
# ---------------------------------------------------------------------------

class RasterLineStrategy:
    name = "raster_lines"

    def extract(
        self,
        pdf_path: Path,
        page: PageModel,
        file_sha256: str,
        words: list[WordSpan],
        region: BBox | None = None,
        dpi: int = 200,
    ) -> list[ExtractedTable]:
        from . import PDFIUM_LOCK
        with PDFIUM_LOCK:
            doc = pdfium.PdfDocument(str(pdf_path))
            try:
                p = doc[page.page_index]
                pil_img = p.render(scale=dpi / 72.0).to_pil().convert("L")
            finally:
                doc.close()

        gray = np.array(pil_img)
        h_px, w_px = gray.shape[:2]
        if h_px < 40 or w_px < 40:
            return []

        if cv2 is None:
            return []
        inv = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 5
        )
        # Morphological line extraction
        h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, w_px // 20), 1))
        v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h_px // 25)))

        h_lines_img = cv2.morphologyEx(inv, cv2.MORPH_OPEN, h_kernel, iterations=1)
        v_lines_img = cv2.morphologyEx(inv, cv2.MORPH_OPEN, v_kernel, iterations=1)

        # Extract line segments via connected components
        h_segs: list[tuple[float, float, float]] = []
        num_h, _, stats_h, _ = cv2.connectedComponentsWithStats(h_lines_img)
        for i in range(1, num_h):
            x, y, bw, bh, _ = stats_h[i]
            if bw >= w_px * 0.12 and bh <= max(12, h_px * 0.02):
                ny = (y + bh * 0.5) / h_px
                nx0, nx1 = x / w_px, (x + bw) / w_px
                if region is None or (region.y0 - 0.01 <= ny <= region.y1 + 0.01 and nx1 >= region.x0 and nx0 <= region.x1):
                    h_segs.append((ny, nx0, nx1))

        v_segs: list[tuple[float, float, float]] = []
        num_v, _, stats_v, _ = cv2.connectedComponentsWithStats(v_lines_img)
        for i in range(1, num_v):
            x, y, bw, bh, _ = stats_v[i]
            if bh >= h_px * 0.05 and bw <= max(12, w_px * 0.02):
                nx = (x + bw * 0.5) / w_px
                ny0, ny1 = y / h_px, (y + bh) / h_px
                if region is None or (region.x0 - 0.01 <= nx <= region.x1 + 0.01 and ny1 >= region.y0 and ny0 <= region.y1):
                    v_segs.append((nx, ny0, ny1))

        ys = _cluster_coords([s[0] for s in h_segs], tol=0.008)
        xs = _cluster_coords([s[0] for s in v_segs], tol=0.008)
        if len(xs) < 3 or len(ys) < 3:
            return []

        tbl = _build_table_from_grid(
            table_id=f"p{page.page_index}_raster_0",
            page=page,
            file_sha256=file_sha256,
            words=words,
            x_bounds=xs,
            y_bounds=ys,
            strategy="raster_lines",
            h_segments=h_segs,
            v_segments=v_segs,
            base_confidence=0.89,
        )
        if tbl is None:
            return []

        # Refine empty or low-confidence cells by cropping cell interior without black borders
        import shutil
        from .. import bundled_tesseract
        from .ocr_engine import _run_tesseract_tsv

        tess_exe = bundled_tesseract.find(lambda: shutil.which("tesseract"))
        if tess_exe:
            pad_x = max(4, int(w_px * 0.005))
            pad_y = max(4, int(h_px * 0.005))
            for cell in tbl.cells:
                if cell.text.strip() and cell.confidence >= 0.75:
                    continue
                x0_px = max(0, int(xs[cell.col] * w_px) + pad_x)
                x1_px = min(w_px, int(xs[cell.col + cell.col_span] * w_px) - pad_x)
                y0_px = max(0, int(ys[cell.row] * h_px) + pad_y)
                y1_px = min(h_px, int(ys[cell.row + cell.row_span] * h_px) - pad_y)
                if x1_px - x0_px < 10 or y1_px - y0_px < 10:
                    continue
                crop = pil_img.crop((x0_px, y0_px, x1_px, y1_px))
                # Upscale 2x with white border padding for crisp single-line/cell OCR
                crop_2x = crop.resize((crop.width * 2, crop.height * 2))
                rows_tsv = _run_tesseract_tsv(tess_exe, crop_2x, lang="eng", psm=6)
                if not rows_tsv:
                    rows_tsv = _run_tesseract_tsv(tess_exe, crop_2x, lang="eng", psm=7)
                if rows_tsv:
                    new_txt = " ".join(r["text"] for r in rows_tsv).strip()
                    new_conf = sum(r["conf"] for r in rows_tsv) / len(rows_tsv) / 100.0
                    if new_txt and (not cell.text.strip() or new_conf > cell.confidence):
                        cell.text = new_txt
                        cell.data_type = infer_cell_data_type(new_txt)
                        cell.provenance = "ocr"
                        cell.confidence = round(min(1.0, max(0.0, new_conf)), 4)
                        cell.source_ref = SourceRef(
                            file_sha256=file_sha256,
                            page_index=page.page_index,
                            page_number=page.page_number,
                            box=BBox(
                                xs[cell.col],
                                ys[cell.row],
                                xs[cell.col + cell.col_span],
                                ys[cell.row + cell.row_span],
                            ),
                            provenance="ocr",
                            confidence=cell.confidence,
                            engine="tesseract-cell-crop",
                        )
            _detect_indents_and_roles(tbl.cells, tbl.row_count, tbl.col_count)
            _detect_column_alignments(tbl.cells, tbl.col_count, xs)

        return [tbl]


# ---------------------------------------------------------------------------
# Strategy 3: AlignmentWhitespaceStrategy (borderless financial/accounting tables)
# ---------------------------------------------------------------------------

class AlignmentWhitespaceStrategy:
    name = "alignment_whitespace"

    def _group_visual_rows(self, words: list[WordSpan]) -> list[list[WordSpan]]:
        if not words:
            return []
        ordered = sorted(words, key=lambda w: (w.box.cy, w.box.x0))
        rows: list[list[WordSpan]] = []
        for w in ordered:
            if not rows:
                rows.append([w])
                continue
            ref_cy = sum(x.box.cy for x in rows[-1]) / len(rows[-1])
            ref_h = max(0.009, sum(x.box.height for x in rows[-1]) / len(rows[-1]))
            if abs(w.box.cy - ref_cy) <= ref_h * 0.55:
                rows[-1].append(w)
            else:
                rows.append([w])
        for r in rows:
            r.sort(key=lambda w: w.box.x0)
        return rows

    def _row_chunks(self, row: list[WordSpan], gap_thresh: float = 0.018) -> list[list[WordSpan]]:
        """Split a visual row into horizontal phrase chunks separated by wide gaps."""
        if not row:
            return []
        chunks: list[list[WordSpan]] = [[row[0]]]
        for w in row[1:]:
            prev = chunks[-1][-1]
            gap = w.box.x0 - prev.box.x1
            if gap >= gap_thresh:
                chunks.append([w])
            else:
                chunks[-1].append(w)
        return chunks

    def _is_prose_row(self, row: list[WordSpan], chunks: list[list[WordSpan]]) -> bool:
        if not row:
            return False
        span = row[-1].box.x1 - row[0].box.x0
        text = " ".join(w.text for w in row)
        word_count = len(row)
        # A single continuous wide phrase with many words and no multi-column gutter is prose
        if len(chunks) == 1 and span >= 0.45 and word_count >= 7:
            return True
        if len(chunks) == 1 and span >= 0.55 and word_count >= 5 and text.endswith((".", ":", ";")):
            return True
        return False

    def _split_side_by_side(self, words: list[WordSpan]) -> list[list[WordSpan]]:
        """Detect two independent tables sitting side-by-side separated by an abnormally wide gutter.

        Never splits a single evenly-spaced multi-column financial schedule: requires the candidate
        center gutter to be >= max(0.085, 2.2 * median_internal_gutter) AND the right half's first
        column to be predominantly text labels (like a second account column), NOT numeric amounts
        continuing the left half's columns (DI-004).
        """
        if len(words) < 8:
            return [words]
        rows = self._group_visual_rows(words)
        if len(rows) < 3:
            return [words]

        bins = 400
        occ = np.zeros(bins, dtype=np.int32)
        for w in words:
            b0 = max(0, min(bins - 1, int(w.box.x0 * bins)))
            b1 = max(0, min(bins, int(w.box.x1 * bins) + 1))
            occ[b0:b1] += 1

        # Collect ALL full-height empty gutters inside the band's [min_x, max_x]
        min_b = max(0, int(min(w.box.x0 for w in words) * bins) + 1)
        max_b = min(bins - 1, int(max(w.box.x1 for w in words) * bins))
        all_gutters: list[tuple[float, float]] = []  # (width, mid_x)
        i = min_b
        while i < max_b:
            if occ[i] == 0:
                j = i
                while j < max_b and occ[j] == 0:
                    j += 1
                w_g = (j - i) / bins
                if w_g >= 0.008:
                    all_gutters.append((w_g, ((i + j) * 0.5) / bins))
                i = j
            else:
                i += 1

        if len(all_gutters) < 3:
            return [words]

        # Compare candidate center gutter: side-by-side tables transition from left table's trailing
        # numeric column across a wide gutter (>= 0.08) to right table's leading text-label column!
        best_split: float | None = None
        for g_w, mid in sorted(all_gutters, key=lambda x: x[0], reverse=True):
            if not (0.28 <= mid <= 0.72) or g_w < 0.08:
                continue
            others = [w for w, m in all_gutters if abs(m - mid) > 1e-6]
            med_other = sorted(others)[len(others) // 2] if others else 0.0
            left_w = [w for w in words if w.box.cx < mid]
            right_w = [w for w in words if w.box.cx > mid]
            left_rows = self._group_visual_rows(left_w)
            right_rows = self._group_visual_rows(right_w)
            left_multi = sum(1 for r in left_rows if len(self._row_chunks(r, 0.015)) >= 2)
            right_multi = sum(1 for r in right_rows if len(self._row_chunks(r, 0.015)) >= 2)
            if left_multi < 2 or right_multi < 2:
                continue
            # Check left table's last column (data rows) is numeric/currency AND right table's first column is text labels
            left_last_types = []
            for lr in left_rows[1:]:
                lchunks = self._row_chunks(lr, 0.015)
                if lchunks:
                    left_last_types.append(infer_cell_data_type(" ".join(w.text for w in lchunks[-1])))
            right_first_types = []
            for rr in right_rows[1:]:
                rchunks = self._row_chunks(rr, 0.015)
                if rchunks:
                    right_first_types.append(infer_cell_data_type(" ".join(w.text for w in rchunks[0])))
            if not left_last_types or not right_first_types:
                continue
            left_num_ratio = sum(1 for dt in left_last_types if dt in ("number", "currency", "percent", "empty")) / len(left_last_types)
            right_text_ratio = sum(1 for dt in right_first_types if dt == "text") / len(right_first_types)
            if left_num_ratio >= 0.60 and right_text_ratio >= 0.65 and (g_w >= med_other * 0.95 or g_w >= 0.14):
                best_split = mid
                break

        if best_split is not None:
            left_w = [w for w in words if w.box.cx < best_split]
            right_w = [w for w in words if w.box.cx > best_split]
            return self._split_side_by_side(left_w) + self._split_side_by_side(right_w)
        return [words]

    def extract_from_band(
        self,
        *,
        page: PageModel,
        file_sha256: str,
        words: list[WordSpan],
        table_id: str,
        strategy_name: str = "alignment_whitespace",
        base_confidence: float = 0.87,
        hint_h_rules: list[float] | None = None,
    ) -> ExtractedTable | None:
        rows = self._group_visual_rows(words)
        if len(rows) < 2:
            return None

        # Compute X-projection gutters across all phrase chunks in the band
        all_chunks: list[BBox] = []
        for r in rows:
            for ch in self._row_chunks(r, gap_thresh=0.015):
                cb = ch[0].box
                for w in ch[1:]:
                    cb = cb.union(w.box)
                all_chunks.append(cb)

        if not all_chunks:
            return None

        min_x = min(b.x0 for b in all_chunks)
        max_x = max(b.x1 for b in all_chunks)
        bins = 500
        occ = np.zeros(bins, dtype=np.int32)
        for cb in all_chunks:
            b0 = max(0, min(bins - 1, int(cb.x0 * bins)))
            b1 = max(0, min(bins, int(cb.x1 * bins) + 1))
            occ[b0:b1] += 1

        # Find whitespace rivers inside [min_x, max_x]
        start_bin = max(0, int(min_x * bins) + 1)
        end_bin = min(bins - 1, int(max_x * bins))
        gutters: list[float] = []
        i = start_bin
        while i < end_bin:
            if occ[i] == 0:
                j = i
                while j < end_bin and occ[j] == 0:
                    j += 1
                if (j - i) / bins >= 0.008:
                    gutters.append(((i + j) * 0.5) / bins)
                i = j
            else:
                i += 1

        if not gutters:
            # Fallback: cluster chunk right-edges for numeric columns + left-edge of first column
            num_chunks = [
                ch for r in rows for ch in self._row_chunks(r, 0.015)
                if infer_cell_data_type(" ".join(w.text for w in ch)) in ("number", "currency", "percent")
            ]
            if not num_chunks:
                return None
            right_edges = _cluster_coords([ch[-1].box.x1 for ch in num_chunks], tol=0.025)
            if not right_edges:
                return None
            # Estimate column separators between description and right-aligned numeric columns
            col_starts = []
            for re_x in right_edges:
                matching = [ch[0].box.x0 for ch in num_chunks if abs(ch[-1].box.x1 - re_x) <= 0.025]
                if matching:
                    col_starts.append(min(matching) - 0.005)
            gutters = sorted(x for x in col_starts if x > min_x + 0.04)

        x_bounds = [max(0.0, min_x - 0.005)] + sorted(gutters) + [min(1.0, max_x + 0.005)]
        if len(x_bounds) < 3:
            return None

        # Merge wrapped multi-line description continuations into preceding row
        merged_rows: list[list[WordSpan]] = []
        for r in rows:
            # Check which columns have content in this visual row
            cols_hit = set()
            for w in r:
                for ci in range(len(x_bounds) - 1):
                    if x_bounds[ci] <= w.box.cx <= x_bounds[ci + 1]:
                        cols_hit.add(ci)
                        break
            if (
                merged_rows
                and cols_hit == {0}
                and len(merged_rows) >= 2
                and (r[0].box.y0 - merged_rows[-1][-1].box.y1) <= max(0.012, r[0].box.height * 0.85)
            ):
                # Continuation of previous row's col 0 ONLY if previous row had numeric data
                prev_cols = set()
                for pw in merged_rows[-1]:
                    for ci in range(len(x_bounds) - 1):
                        if x_bounds[ci] <= pw.box.cx <= x_bounds[ci + 1]:
                            prev_cols.add(ci)
                            break
                if len(prev_cols) >= 2 and not _GRAND_TOTAL_RE.match(" ".join(w.text for w in r)):
                    merged_rows[-1].extend(r)
                    continue
            merged_rows.append(list(r))

        # Compute row boundaries
        row_y_bounds: list[float] = [max(0.0, min(w.box.y0 for w in merged_rows[0]) - 0.004)]
        for idx in range(len(merged_rows) - 1):
            y_prev_bot = max(w.box.y1 for w in merged_rows[idx])
            y_next_top = min(w.box.y0 for w in merged_rows[idx + 1])
            row_y_bounds.append((y_prev_bot + y_next_top) * 0.5)
        row_y_bounds.append(min(1.0, max(w.box.y1 for w in merged_rows[-1]) + 0.004))

        return _build_table_from_grid(
            table_id=table_id,
            page=page,
            file_sha256=file_sha256,
            words=[w for r in merged_rows for w in r],
            x_bounds=x_bounds,
            y_bounds=row_y_bounds,
            strategy=strategy_name,
            base_confidence=base_confidence,
        )

    def extract(
        self,
        page: PageModel,
        file_sha256: str,
        words: list[WordSpan],
        region: BBox | None = None,
    ) -> list[ExtractedTable]:
        # Exclude only extreme-margin page chrome (e.g. page numbers at bottom),
        # never stripping multi-column table headers sitting at a 1-inch top margin.
        filtered = words
        if region is None:
            filtered = [
                w for w in words
                if 0.035 <= w.box.cy <= 0.945
            ]
        if len(filtered) < 4:
            return []

        rows = self._group_visual_rows(filtered)
        # Segment into tabular bands separated by explanatory prose or large vertical gaps
        bands: list[list[list[WordSpan]]] = []
        current: list[list[WordSpan]] = []

        for row in rows:
            chunks = self._row_chunks(row, gap_thresh=0.015)
            if self._is_prose_row(row, chunks):
                if len(current) >= 2:
                    bands.append(current)
                current = []
                continue

            if current:
                prev_y1 = max(w.box.y1 for w in current[-1])
                cur_y0 = min(w.box.y0 for w in row)
                if cur_y0 - prev_y1 > 0.055:
                    if len(current) >= 2:
                        bands.append(current)
                    current = []

            if len(chunks) >= 2 or current:
                current.append(row)

        if len(current) >= 2:
            bands.append(current)

        tables: list[ExtractedTable] = []
        t_idx = 0
        for band in bands:
            # Trim trailing single-chunk non-table rows
            while len(band) >= 2 and len(self._row_chunks(band[-1], 0.015)) < 2:
                text_last = " ".join(w.text for w in band[-1])
                if len(band[-1]) >= 4 and not _GRAND_TOTAL_RE.match(text_last):
                    band.pop()
                else:
                    break
            multi_rows = sum(1 for r in band if len(self._row_chunks(r, 0.015)) >= 2)
            if multi_rows < 2:
                continue

            band_words = [w for r in band for w in r]
            sub_groups = self._split_side_by_side(band_words)
            for sg in sub_groups:
                tbl = self.extract_from_band(
                    page=page,
                    file_sha256=file_sha256,
                    words=sg,
                    table_id=f"p{page.page_index}_align_{t_idx}",
                )
                if tbl is not None and tbl.col_count >= 2 and tbl.row_count >= 2:
                    tables.append(tbl)
                    t_idx += 1
        return tables


# ---------------------------------------------------------------------------
# Strategy Selector & Multi-page Table Joining
# ---------------------------------------------------------------------------

def _score_candidate(tbl: ExtractedTable, total_words_in_box: int) -> float:
    non_empty = [c for c in tbl.cells if c.text.strip()]
    density = len(non_empty) / max(1, tbl.row_count * tbl.col_count)
    num_cols = 0
    for col in range(tbl.col_count):
        col_cells = [c for c in non_empty if c.col == col and not c.is_header]
        if col_cells and sum(1 for c in col_cells if c.data_type in ("number", "currency", "percent")) / len(col_cells) >= 0.5:
            num_cols += 1
    strategy_bonus = {
        "vector_lines": 0.14,
        "vector_partial_hybrid": 0.10,
        "raster_lines": 0.11,
        "alignment_whitespace": 0.06,
    }.get(tbl.strategy, 0.0)
    score = (
        0.45 * tbl.confidence
        + 0.25 * min(1.0, density * 1.2)
        + 0.15 * min(1.0, num_cols / max(1, tbl.col_count - 1))
        + strategy_bonus
    )
    return round(min(1.0, score), 4)


def _select_page_tables(
    candidates_by_strategy: dict[str, list[ExtractedTable]],
    page_words: list[WordSpan],
) -> list[ExtractedTable]:
    all_cands: list[tuple[float, ExtractedTable]] = []
    for strat_tables in candidates_by_strategy.values():
        for tbl in strat_tables:
            in_box = sum(1 for w in page_words if tbl.box.intersects(w.box, pad=0.005))
            all_cands.append((_score_candidate(tbl, in_box), tbl))

    if not all_cands:
        return []

    # Group overlapping candidates across strategies
    all_cands.sort(key=lambda item: item[0], reverse=True)
    selected: list[ExtractedTable] = []

    for score, cand in all_cands:
        overlapping_idx = None
        for idx, existing in enumerate(selected):
            if existing.box.intersects(cand.box, pad=0.005):
                # Check IoU / overlap ratio
                ix0 = max(existing.box.x0, cand.box.x0)
                iy0 = max(existing.box.y0, cand.box.y0)
                ix1 = min(existing.box.x1, cand.box.x1)
                iy1 = min(existing.box.y1, cand.box.y1)
                inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
                min_area = min(
                    max(1e-6, existing.box.width * existing.box.height),
                    max(1e-6, cand.box.width * cand.box.height),
                )
                if inter / min_area >= 0.45:
                    overlapping_idx = idx
                    break

        if overlapping_idx is None:
            selected.append(cand)
        else:
            winner = selected[overlapping_idx]
            if cand.strategy != winner.strategy:
                winner_score = _score_candidate(winner, 1)
                if (cand.col_count != winner.col_count or abs(cand.row_count - winner.row_count) >= 2) and abs(winner_score - score) <= 0.14:
                    winner.uncertain = True
                    winner.competing_interpretations.append(
                        CompetingInterpretation(
                            strategy=cand.strategy,
                            row_count=cand.row_count,
                            col_count=cand.col_count,
                            score=score,
                            reason=(
                                f"Competing strategy '{cand.strategy}' proposed "
                                f"{cand.row_count}x{cand.col_count} vs chosen '{winner.strategy}' "
                                f"{winner.row_count}x{winner.col_count}."
                            ),
                        )
                    )
                    if "Competing table interpretations detected; reviewer verification recommended." not in winner.warnings:
                        winner.warnings.append(
                            "Competing table interpretations detected; reviewer verification recommended."
                        )

    selected.sort(key=lambda t: (t.box.y0, t.box.x0))
    return selected


def join_multipage_tables(tables: list[ExtractedTable]) -> list[ExtractedTable]:
    """Join tables that continue across consecutive pages with matching columns."""
    if len(tables) <= 1:
        return tables

    joined: list[ExtractedTable] = [tables[0]]
    for nxt in tables[1:]:
        prev = joined[-1]
        consecutive = nxt.page_index == prev.source_pages[-1] + 1
        same_cols = nxt.col_count == prev.col_count
        # Check column boundary compatibility
        col_align = same_cols and all(
            abs(a - b) <= 0.045 for a, b in zip(prev.col_boundaries, nxt.col_boundaries)
        )
        near_edges = prev.box.y1 >= 0.45 and nxt.box.y0 <= 0.45

        if consecutive and same_cols and col_align and near_edges:
            # Check if nxt repeats prev's header row(s)
            prev_h0 = [
                (prev.cell_at(0, c).text.strip().lower() if prev.cell_at(0, c) else "")
                for c in range(prev.col_count)
            ]
            nxt_h0 = [
                (nxt.cell_at(0, c).text.strip().lower() if nxt.cell_at(0, c) else "")
                for c in range(nxt.col_count)
            ]
            skip_rows = set()
            repeated_header = False
            # Only a genuine header row repeats; an identical first DATA row (same label and amount on
            # both pages) is a legitimate repeated value and must never be dropped.
            if (
                prev_h0 == nxt_h0
                and any(prev_h0)
                and 0 in resolve_header_rows(prev)
                and 0 in resolve_header_rows(nxt)
            ):
                skip_rows.add(0)
                repeated_header = True

            # Append cells with shifted row indices, preserving original SourceRef!
            row_offset = prev.row_count
            new_row_map: dict[int, int] = {}
            cur_r = row_offset
            for r in range(nxt.row_count):
                if r not in skip_rows:
                    new_row_map[r] = cur_r
                    cur_r += 1

            for cell in nxt.cells:
                if cell.row in skip_rows:
                    continue
                shifted = copy.copy(cell)
                shifted.row = new_row_map[cell.row]
                shifted.is_header = False
                if shifted.row_role == "header":
                    shifted.row_role = "data"
                prev.cells.append(shifted)

            prev.row_count = cur_r
            prev.source_pages.extend(nxt.source_pages)
            prev.repeated_header_removed = prev.repeated_header_removed or repeated_header
            prev.row_boundaries.extend(nxt.row_boundaries[1 + len(skip_rows):])
            prev.confidence = round((prev.confidence + nxt.confidence) * 0.5, 4)
            prev.warnings.extend(w for w in nxt.warnings if w not in prev.warnings)
        else:
            joined.append(nxt)

    return joined


# ---------------------------------------------------------------------------
# Public Entry Point
# ---------------------------------------------------------------------------

def extract_tables(
    pdf_path: str | Path,
    *,
    doc_model: DocumentModel | None = None,
    pages: list[int] | None = None,
    region: BBox | None = None,
    strategy: str = "auto",  # "auto" | "vector_lines" | "raster_lines" | "alignment_whitespace"
    join_multipage: bool = True,
    ocr_if_scanned: bool = True,
    cancel: CancelToken = None,
    progress_cb: ProgressCallback = None,
) -> TableExtractionResult:
    """Extract structured tables from a PDF using multi-strategy detection."""
    path = Path(pdf_path)
    model = doc_model or analyze_pdf(
        str(path),
        options=AnalysisOptions(page_indices=tuple(pages) if pages is not None else None),
        cancel=cancel,
    )
    selected_set = set(pages) if pages is not None else None

    target_pages = [
        p for p in model.pages
        if selected_set is None or p.page_index in selected_set
    ]
    total = max(1, len(target_pages))

    vec_strat = VectorLineStrategy()
    ras_strat = RasterLineStrategy()
    aln_strat = AlignmentWhitespaceStrategy()

    # Run OCR on scanned/image-only pages if needed
    ocr_words_by_page: dict[int, list[WordSpan]] = {}
    if ocr_if_scanned:
        scanned_indices = [
            p.page_index for p in target_pages
            if p.classification.source_kind in ("scanned", "image_only") and len(p.words) < 4
        ]
        if scanned_indices:
            ocr_res = ocr_pdf(
                str(path),
                options=OcrOptions(page_indices=tuple(scanned_indices)),
                cancel=cancel,
            )
            for op in ocr_res["pages"]:
                ocr_words_by_page[op.page_index] = [
                    WordSpan(
                        word_id=ow.word_id,
                        text=ow.text,
                        box=ow.box,
                        font=FontStyle(),
                        provenance="ocr",
                        confidence=round(min(1.0, max(0.0, ow.confidence / 100.0)), 4),
                        engine=ow.engine,
                        char_count=len(ow.text),
                    )
                    for ow in op.words
                ]

    all_tables: list[ExtractedTable] = []
    warnings: list[str] = list(model.warnings)

    for idx, page in enumerate(target_pages):
        check_cancelled(cancel, phase=f"table_extraction_page_{page.page_number}")
        emit_progress(progress_cb, idx, total, f"Extracting tables from page {page.page_number}/{model.page_count}")

        words = _words_in_region(
            tuple(ocr_words_by_page.get(page.page_index, page.words)),
            region,
        )
        candidates: dict[str, list[ExtractedTable]] = {}

        if strategy in ("auto", "vector_lines"):
            candidates["vector_lines"] = vec_strat.extract(page, model.file_sha256, words, region=region)
        if strategy in ("auto", "alignment_whitespace"):
            candidates["alignment_whitespace"] = aln_strat.extract(page, model.file_sha256, words, region=region)
        if strategy == "raster_lines" or (
            strategy == "auto"
            and page.classification.source_kind in ("scanned", "image_only", "hybrid")
            and not candidates.get("vector_lines")
        ):
            candidates["raster_lines"] = ras_strat.extract(path, page, model.file_sha256, words, region=region)

        page_tables = _select_page_tables(candidates, words)
        all_tables.extend(page_tables)

    if join_multipage and len(all_tables) > 1:
        all_tables = join_multipage_tables(all_tables)

    emit_progress(progress_cb, total, total, "Table extraction complete")
    return TableExtractionResult(
        file_sha256=model.file_sha256,
        page_count=model.page_count,
        tables=all_tables,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Interactive Table Correction Session (Undo/Redo + Reusable JSON Config)
# ---------------------------------------------------------------------------

@dataclass
class CorrectionAuditEntry:
    action: str
    params: dict[str, Any]


class TableCorrectionSession:
    """Reversible interactive table editor with reusable JSON extraction config."""

    def __init__(self, table: ExtractedTable, page_words: list[WordSpan] | None = None) -> None:
        self._table = copy.deepcopy(table)
        self._page_words = list(page_words) if page_words else []
        self._undo_stack: list[ExtractedTable] = []
        self._redo_stack: list[ExtractedTable] = []
        self.audit_log: list[CorrectionAuditEntry] = []

    @property
    def table(self) -> ExtractedTable:
        return self._table

    def _snapshot(self, action: str, params: dict[str, Any]) -> None:
        self._undo_stack.append(copy.deepcopy(self._table))
        self._redo_stack.clear()
        self.audit_log.append(CorrectionAuditEntry(action=action, params=params))

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(copy.deepcopy(self._table))
        self._table = self._undo_stack.pop()
        self.audit_log.append(CorrectionAuditEntry(action="undo", params={}))
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(copy.deepcopy(self._table))
        self._table = self._redo_stack.pop()
        self.audit_log.append(CorrectionAuditEntry(action="redo", params={}))
        return True

    def add_column_boundary(self, x: float) -> ExtractedTable:
        if not (self._table.col_boundaries[0] < x < self._table.col_boundaries[-1]):
            raise DocumentIntelligenceError("INVALID_BOUNDARY", "Column boundary must lie strictly inside table X bounds.")
        self._snapshot("add_column_boundary", {"x": round(x, 5)})
        insert_col = 0
        for i in range(len(self._table.col_boundaries) - 1):
            if self._table.col_boundaries[i] < x < self._table.col_boundaries[i + 1]:
                insert_col = i + 1
                break
        self._table.col_boundaries.insert(insert_col, x)
        self._table.col_count += 1

        new_cells: list[ExtractedCell] = []
        for cell in self._table.cells:
            if cell.col >= insert_col:
                cell.col += 1
                new_cells.append(cell)
            elif cell.col < insert_col < cell.col + cell.col_span:
                cell.col_span += 1
                new_cells.append(cell)
            elif cell.col == insert_col - 1 and cell.col_span == 1:
                # Split cell at x
                left_box = BBox(self._table.col_boundaries[cell.col], cell.box.y0, x, cell.box.y1)
                right_box = BBox(x, cell.box.y0, self._table.col_boundaries[cell.col + 2], cell.box.y1)
                if self._page_words:
                    lw = [w for w in self._page_words if left_box.x0 - 0.004 <= w.box.cx <= left_box.x1 and cell.box.y0 - 0.005 <= w.box.cy <= cell.box.y1 + 0.005]
                    rw = [w for w in self._page_words if right_box.x0 < w.box.cx <= right_box.x1 + 0.004 and cell.box.y0 - 0.005 <= w.box.cy <= cell.box.y1 + 0.005]
                    ltxt, rtxt = _join_words_sorted(lw), _join_words_sorted(rw)
                else:
                    parts = cell.text.split()
                    mid = max(1, len(parts) // 2) if len(parts) >= 2 else len(parts)
                    ltxt, rtxt = " ".join(parts[:mid]), " ".join(parts[mid:])
                left_cell = copy.deepcopy(cell)
                left_cell.text = ltxt
                left_cell.box = left_box
                left_cell.data_type = infer_cell_data_type(ltxt)
                right_cell = copy.deepcopy(cell)
                right_cell.col = insert_col
                right_cell.text = rtxt
                right_cell.box = right_box
                right_cell.data_type = infer_cell_data_type(rtxt)
                new_cells.extend([left_cell, right_cell])
            else:
                new_cells.append(cell)
        self._table.cells = new_cells
        return self._table

    def remove_column_boundary(self, boundary_index: int) -> ExtractedTable:
        """Remove an internal column boundary (1 <= boundary_index < col_count), merging cols."""
        if not (1 <= boundary_index < self._table.col_count):
            raise DocumentIntelligenceError("INVALID_BOUNDARY", "boundary_index must reference an internal column divider.")
        self._snapshot("remove_column_boundary", {"boundary_index": boundary_index})
        self._table.col_boundaries.pop(boundary_index)
        self._table.col_count -= 1

        left_col = boundary_index - 1
        right_col = boundary_index
        merged: list[ExtractedCell] = []
        by_row_right: dict[int, ExtractedCell] = {c.row: c for c in self._table.cells if c.col == right_col}

        for cell in self._table.cells:
            if cell.col == right_col:
                continue
            if cell.col == left_col:
                rc = by_row_right.get(cell.row)
                if rc and rc.text.strip():
                    cell.text = f"{cell.text} {rc.text}".strip()
                    cell.box = cell.box.union(rc.box)
                    cell.data_type = infer_cell_data_type(cell.text)
                merged.append(cell)
            elif cell.col > right_col:
                cell.col -= 1
                merged.append(cell)
            else:
                merged.append(cell)
        self._table.cells = merged
        return self._table

    def move_row_boundary(self, boundary_index: int, new_y: float) -> ExtractedTable:
        if not (1 <= boundary_index < self._table.row_count):
            raise DocumentIntelligenceError("INVALID_BOUNDARY", "boundary_index must reference an internal row divider.")
        if not (self._table.row_boundaries[boundary_index - 1] < new_y < self._table.row_boundaries[boundary_index + 1]):
            raise DocumentIntelligenceError("INVALID_BOUNDARY", "new_y must remain ordered between neighboring row boundaries.")
        self._snapshot("move_row_boundary", {"boundary_index": boundary_index, "new_y": round(new_y, 5)})
        self._table.row_boundaries[boundary_index] = new_y
        # Re-populate affected two rows if page_words are available
        if self._page_words:
            for r in (boundary_index - 1, boundary_index):
                y0, y1 = self._table.row_boundaries[r], self._table.row_boundaries[r + 1]
                for cell in self._table.cells:
                    if cell.row == r:
                        x0 = self._table.col_boundaries[cell.col]
                        x1 = self._table.col_boundaries[cell.col + cell.col_span]
                        cw = [
                            w for w in self._page_words
                            if x0 - 0.004 <= w.box.cx <= x1 + 0.004
                            and y0 - 0.003 <= w.box.cy <= y1 + 0.003
                        ]
                        cell.text = _join_words_sorted(cw)
                        cell.box = BBox(x0, y0, x1, y1)
                        cell.data_type = infer_cell_data_type(cell.text)
        return self._table

    def merge_cells(self, r0: int, c0: int, r1: int, c1: int) -> ExtractedTable:
        if not (0 <= r0 <= r1 < self._table.row_count and 0 <= c0 <= c1 < self._table.col_count):
            raise DocumentIntelligenceError("INVALID_RANGE", "Merge range out of table bounds.")
        self._snapshot("merge_cells", {"r0": r0, "c0": c0, "r1": r1, "c1": c1})
        targets = [c for c in self._table.cells if r0 <= c.row <= r1 and c0 <= c.col <= c1]
        if not targets:
            return self._table
        targets.sort(key=lambda c: (c.row, c.col))
        anchor = copy.deepcopy(targets[0])
        anchor.row = r0
        anchor.col = c0
        anchor.row_span = r1 - r0 + 1
        anchor.col_span = c1 - c0 + 1
        anchor.text = " ".join(c.text for c in targets if c.text.strip()).strip()
        for c in targets[1:]:
            anchor.box = anchor.box.union(c.box)
        anchor.data_type = infer_cell_data_type(anchor.text)
        remaining = [c for c in self._table.cells if not (r0 <= c.row <= r1 and c0 <= c.col <= c1)]
        remaining.append(anchor)
        remaining.sort(key=lambda c: (c.row, c.col))
        self._table.cells = remaining
        return self._table

    def split_cell(self, row: int, col: int) -> ExtractedTable:
        target = self._table.cell_at(row, col)
        if target is None or (target.row_span == 1 and target.col_span == 1):
            return self._table
        self._snapshot("split_cell", {"row": row, "col": col})
        self._table.cells = [c for c in self._table.cells if c is not target]
        for r in range(target.row, target.row + target.row_span):
            for c in range(target.col, target.col + target.col_span):
                txt = target.text if (r == target.row and c == target.col) else ""
                b = BBox(
                    self._table.col_boundaries[c],
                    self._table.row_boundaries[r],
                    self._table.col_boundaries[c + 1],
                    self._table.row_boundaries[r + 1],
                )
                self._table.cells.append(
                    ExtractedCell(
                        row=r,
                        col=c,
                        row_span=1,
                        col_span=1,
                        text=txt,
                        box=b,
                        is_header=target.is_header,
                        data_type=infer_cell_data_type(txt),
                        provenance=target.provenance,
                        confidence=target.confidence,
                        source_ref=target.source_ref,
                    )
                )
        self._table.cells.sort(key=lambda c: (c.row, c.col))
        return self._table

    def reassign_cell_text(self, row: int, col: int, new_text: str) -> ExtractedTable:
        cell = self._table.cell_at(row, col)
        if cell is None:
            raise DocumentIntelligenceError("CELL_NOT_FOUND", f"No cell at ({row}, {col}).")
        self._snapshot("reassign_cell_text", {"row": row, "col": col, "new_text": new_text})
        cell.text = new_text
        cell.data_type = infer_cell_data_type(new_text)
        cell.provenance = "inferred"
        return self._table

    def set_cell_data_type(self, row: int, col: int, data_type: str) -> ExtractedTable:
        if data_type not in ("text", "number", "currency", "percent", "date", "empty"):
            raise DocumentIntelligenceError("INVALID_DATA_TYPE", f"Unsupported data type '{data_type}'.")
        cell = self._table.cell_at(row, col)
        if cell is None:
            raise DocumentIntelligenceError("CELL_NOT_FOUND", f"No cell at ({row}, {col}).")
        self._snapshot("set_cell_data_type", {"row": row, "col": col, "data_type": data_type})
        cell.data_type = data_type
        return self._table

    def set_header_rows(self, header_rows: list[int]) -> ExtractedTable:
        self._snapshot("set_header_rows", {"header_rows": list(header_rows)})
        self._table.header_rows = list(header_rows)
        hset = set(header_rows)
        for cell in self._table.cells:
            cell.is_header = cell.row in hset
            if cell.is_header:
                cell.row_role = "header"
            elif cell.row_role == "header":
                cell.row_role = "data"
        return self._table

    def join_with_table(self, other: ExtractedTable) -> ExtractedTable:
        self._snapshot("join_with_table", {"other_table_id": other.table_id})
        joined = join_multipage_tables([copy.deepcopy(self._table), copy.deepcopy(other)])
        if len(joined) == 1:
            self._table = joined[0]
        else:
            # Force manual join even if column geometry differed slightly
            row_offset = self._table.row_count
            for cell in copy.deepcopy(other.cells):
                if cell.col < self._table.col_count:
                    cell.row += row_offset
                    self._table.cells.append(cell)
            self._table.row_count += other.row_count
            self._table.source_pages.extend(other.source_pages)
        return self._table

    def save_config(self, config_path: str | Path) -> Path:
        payload = {
            "schemaVersion": "1.0.0",
            "strategy": self._table.strategy,
            "colBoundaries": [round(x, 5) for x in self._table.col_boundaries],
            "rowBoundaries": [round(y, 5) for y in self._table.row_boundaries],
            "headerRows": self._table.header_rows,
            "columnDataTypes": {
                str(col): next(
                    (c.data_type for c in self._table.cells if c.col == col and not c.is_header and c.text.strip()),
                    "text",
                )
                for col in range(self._table.col_count)
            },
        }
        out = Path(config_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return out

    @staticmethod
    def apply_saved_config(
        config_path: str | Path,
        page: PageModel,
        file_sha256: str,
    ) -> ExtractedTable | None:
        cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
        tbl = _build_table_from_grid(
            table_id=f"p{page.page_index}_cfg",
            page=page,
            file_sha256=file_sha256,
            words=list(page.words),
            x_bounds=[float(x) for x in cfg["colBoundaries"]],
            y_bounds=[float(y) for y in cfg["rowBoundaries"]],
            strategy=f"saved_config:{cfg.get('strategy', 'custom')}",
            base_confidence=0.95,
        )
        if tbl is None:
            return None
        sess = TableCorrectionSession(tbl, list(page.words))
        if cfg.get("headerRows"):
            sess.set_header_rows(cfg["headerRows"])
        col_types = cfg.get("columnDataTypes", {})
        for cell in sess.table.cells:
            if not cell.is_header and str(cell.col) in col_types and cell.text.strip():
                cell.data_type = col_types[str(cell.col)]
        return sess.table
