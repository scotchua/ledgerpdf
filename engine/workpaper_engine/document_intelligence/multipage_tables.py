"""Milestone 87: Multi-Page Financial Statement Continuity & Deduplicated Joining.

Joins multi-page tables and statements reliably across page boundaries while:
- Detecting and stripping repeated headers on continuation pages
- Detecting `Carried Forward` / `Brought Forward` / `Balance Forward` / repeated page totals
  so financial amounts are NEVER double-counted when summing across pages
- Joining wrapped/continued account descriptions across page breaks
- Detecting section boundaries, embedded notes, and accounting period changes
- Preserving every cell's exact original physical `SourceRef` (file SHA-256, page_index, box)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .tables import ExtractedCell, ExtractedTable, resolve_header_rows

_CARRIED_FORWARD_RE = re.compile(r"\b(?:carried\s+forward|balance\s+carried|subtotal\s+carried|page\s+total)\b", re.IGNORECASE)
_BROUGHT_FORWARD_RE = re.compile(r"\b(?:brought\s+forward|balance\s+brought|balance\s+forward|continued\s+from)\b", re.IGNORECASE)
_CONTINUED_HDR_RE = re.compile(r"\b(?:continued|cont['.]?d?)\b", re.IGNORECASE)
_PERIOD_TOKEN_RE = re.compile(r"\b(?:FY\s*)?20\d{2}|Q[1-4]\s*20\d{2}\b", re.IGNORECASE)


@dataclass
class MultiPageContinuityReport:
    joined_table: ExtractedTable
    source_table_ids: list[str]
    source_pages: list[int]
    stripped_repeated_header_rows: int = 0
    flagged_carried_forward_rows: int = 0
    flagged_brought_forward_rows: int = 0
    merged_continued_descriptions: int = 0
    period_change_detected: bool = False
    embedded_note_rows: int = 0
    deduplicated_amount_rows: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "joinedTableId": self.joined_table.table_id,
            "sourceTableIds": self.source_table_ids,
            "sourcePages": self.source_pages,
            "rowCount": self.joined_table.row_count,
            "colCount": self.joined_table.col_count,
            "strippedRepeatedHeaderRows": self.stripped_repeated_header_rows,
            "flaggedCarriedForwardRows": self.flagged_carried_forward_rows,
            "flaggedBroughtForwardRows": self.flagged_brought_forward_rows,
            "mergedContinuedDescriptions": self.merged_continued_descriptions,
            "periodChangeDetected": self.period_change_detected,
            "embeddedNoteRows": self.embedded_note_rows,
            "deduplicatedAmountRows": self.deduplicated_amount_rows,
            "allCellsHavePhysicalSourceRef": all(
                c.source_ref is not None and bool(c.source_ref.file_sha256)
                for c in self.joined_table.cells
                if c.text.strip()
            ),
            "warnings": list(self.warnings),
        }


def _row_texts(tbl: ExtractedTable, r: int) -> list[str]:
    return [((tbl.cell_at(r, c).text if tbl.cell_at(r, c) else "") or "").strip() for c in range(tbl.col_count)]


def _normalize_hdr_sig(texts: list[str]) -> tuple[str, ...]:
    out = []
    for t in texts:
        s = _CONTINUED_HDR_RE.sub("", t.lower())
        s = re.sub(r"[^a-z0-9]+", " ", s).strip()
        out.append(s)
    return tuple(out)


def _periods_in_row(texts: list[str]) -> tuple[str, ...]:
    found: list[str] = []
    for t in texts:
        for m in _PERIOD_TOKEN_RE.findall(t):
            found.append(m.upper().replace(" ", ""))
    return tuple(found)


def stitch_multipage_statement_tables(tables: list[ExtractedTable]) -> MultiPageContinuityReport:
    """Stitch sequential page tables into a single continuous financial statement with full provenance."""
    if not tables:
        raise ValueError("At least one ExtractedTable is required to stitch.")
    ordered = sorted(tables, key=lambda t: (t.page_index, t.box.y0))
    first = ordered[0]
    col_count = first.col_count
    # Never promote a headerless first page's first DATA row to a header (it would be dropped from
    # footing and used as a "repeated header" signature that strips matching data rows later).
    first_hdr_rows = resolve_header_rows(first)
    first_hdr_sigs = {_normalize_hdr_sig(_row_texts(first, hr)) for hr in first_hdr_rows if hr < first.row_count}
    first_periods = set()
    for hr in first_hdr_rows:
        if hr < first.row_count:
            first_periods.update(_periods_in_row(_row_texts(first, hr)))

    stitched_cells: list[ExtractedCell] = []
    out_row = 0
    stripped_hdrs = 0
    cf_rows = 0
    bf_rows = 0
    merged_desc = 0
    note_rows = 0
    dedup_rows = 0
    period_changed = False
    warnings: list[str] = []

    for t_idx, tbl in enumerate(ordered):
        if tbl.col_count != col_count:
            warnings.append(f"Column count mismatch on page {tbl.page_index + 1} ({tbl.col_count} vs {col_count}); padding/clamping.")
        for r in range(tbl.row_count):
            r_texts = _row_texts(tbl, r)
            joined_line = " ".join(x for x in r_texts if x).strip()
            if not joined_line:
                continue

            # 1. Strip repeated header rows on continuation pages (and detect accounting period shifts!)
            if t_idx > 0 and r <= 1:
                sig = _normalize_hdr_sig(r_texts)
                row_periods = set(_periods_in_row(r_texts))
                if first_periods and row_periods and row_periods != first_periods:
                    period_changed = True
                    warnings.append(f"Accounting period change detected on page {tbl.page_index + 1}: {sorted(first_periods)} -> {sorted(row_periods)}")
                if sig in first_hdr_sigs or (all(c.is_header for c in [tbl.cell_at(r, k) for k in range(tbl.col_count) if tbl.cell_at(r, k)]) and r == 0):
                    stripped_hdrs += 1
                    continue

            # 2. Mark Carried-Forward / Brought-Forward / Repeated Page Totals so they are NEVER double-counted!
            role_override: str | None = None
            if _CARRIED_FORWARD_RE.search(joined_line):
                cf_rows += 1
                dedup_rows += 1
                role_override = "carried_forward_non_additive"
            elif _BROUGHT_FORWARD_RE.search(joined_line):
                bf_rows += 1
                dedup_rows += 1
                role_override = "brought_forward_non_additive"
            elif joined_line.lower().startswith(("note ", "see note", "*")):
                note_rows += 1
                role_override = "embedded_note"

            # 3. Continuation of a wrapped account description across page break (col 0 text only, no numbers on row)
            if (
                t_idx > 0
                and r <= 2
                and role_override is None
                and r_texts[0]
                and all(not x for x in r_texts[1:])
                and stitched_cells
                and out_row > 0
            ):
                prev_col0 = next((c for c in reversed(stitched_cells) if c.row == out_row - 1 and c.col == 0), None)
                if prev_col0 is not None and not prev_col0.is_header and prev_col0.row_role == "data":
                    prev_col0.text = f"{prev_col0.text} {r_texts[0]}".strip()
                    merged_desc += 1
                    continue

            # Emit row preserving EVERY cell's exact original physical SourceRef!
            for c_i in range(col_count):
                orig = tbl.cell_at(r, c_i) if c_i < tbl.col_count else None
                if orig is None:
                    continue
                stitched_cells.append(
                    ExtractedCell(
                        row=out_row,
                        col=c_i,
                        row_span=orig.row_span,
                        col_span=orig.col_span,
                        text=orig.text,
                        box=orig.box,
                        is_header=(t_idx == 0 and orig.is_header),
                        data_type=orig.data_type,
                        alignment=orig.alignment,
                        indent_level=orig.indent_level,
                        row_role=role_override or orig.row_role,
                        confidence=orig.confidence,
                        source_ref=orig.source_ref,  # Exact physical page & bbox preserved!
                    )
                )
            out_row += 1

    joined_tbl = ExtractedTable(
        table_id=f"{first.table_id}_stitched_{len(ordered)}p",
        page_index=first.page_index,
        source_pages=[t.page_index for t in ordered],
        box=first.box,
        row_count=out_row,
        col_count=col_count,
        col_boundaries=list(first.col_boundaries),
        row_boundaries=[round(i / max(1, out_row), 4) for i in range(out_row + 1)],
        cells=stitched_cells,
        strategy=f"{first.strategy}+multipage_continuity",
        confidence=min(t.confidence for t in ordered),
        repeated_header_removed=stripped_hdrs > 0,
        header_rows=first_hdr_rows,
        warnings=list(warnings),
        file_sha256=first.file_sha256,
    )
    return MultiPageContinuityReport(
        joined_table=joined_tbl,
        source_table_ids=[t.table_id for t in ordered],
        source_pages=[t.page_index for t in ordered],
        stripped_repeated_header_rows=stripped_hdrs,
        flagged_carried_forward_rows=cf_rows,
        flagged_brought_forward_rows=bf_rows,
        merged_continued_descriptions=merged_desc,
        period_change_detected=period_changed,
        embedded_note_rows=note_rows,
        deduplicated_amount_rows=dedup_rows,
        warnings=warnings,
    )
