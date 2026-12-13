#!/usr/bin/env python3
"""Milestone 86: 2,500 Unseen Complex Financial Tables — True Cell-Level Benchmark.

Generates, opens, extracts via production `extract_tables()`, and verifies AT THE
CELL LEVEL (`evaluate_extracted_table_strict`) 2,500 genuinely distinct unseen
complex financial tables spanning 10 distinct accounting table architectures:
  1. borderless_comparative
  2. three_rule_accounting
  3. horizontal_only_rules
  4. full_bordered_grid
  5. quarterly_comparative
  6. nested_subtotals
  7. indented_hierarchy
  8. alternating_row_backgrounds
  9. multi_currency_schedule
 10. missing_year_dash_column
"""

from __future__ import annotations

from decimal import Decimal
import json
import random
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence.table_evaluation import (
    CellLevelTableEvaluationReport,
    ExpectedTableCell,
    ExpectedTableSpec,
    evaluate_extracted_table_strict,
)
from workpaper_engine.document_intelligence.tables import extract_tables

TABLE_STYLES: tuple[str, ...] = (
    "borderless_comparative",
    "three_rule_accounting",
    "horizontal_only_rules",
    "full_bordered_grid",
    "quarterly_comparative",
    "nested_subtotals",
    "indented_hierarchy",
    "alternating_row_backgrounds",
    "multi_currency_schedule",
    "missing_year_dash_column",
)


def _draw_table_page(c: canvas.Canvas, style: str, table_idx: int, rng: random.Random) -> ExpectedTableSpec:
    """Draw one genuinely distinct unseen complex financial table on the current PDF page."""
    c.setFont("Helvetica-Bold", 11)
    c.drawString(64, 754, f"Unseen Complex Schedule #{table_idx:04d} — {style.replace('_', ' ').title()}")

    if style == "quarterly_comparative":
        headers = ["Account", "Q1 2024", "Q2 2024", "Q3 2024", "Q4 2024"]
        xs = [64, 270, 355, 440, 525]
    elif style == "multi_currency_schedule":
        headers = ["Entity Account", "USD", "EUR", "GBP"]
        xs = [64, 315, 420, 525]
    else:
        headers = ["Account", "2023", "2024", "Variance"]
        xs = [64, 315, 420, 525]

    n_cols = len(headers)
    y = 716
    row_h = 19
    x_left, x_right = 60, 532

    font_reg = "Courier" if style in ("horizontal_only_rules", "three_rule_accounting") else "Helvetica"
    font_bld = "Courier-Bold" if font_reg == "Courier" else "Helvetica-Bold"

    exp_cells: list[ExpectedTableCell] = []
    # Header row
    if style == "full_bordered_grid":
        c.line(x_left, y + 12, x_right, y + 12)
    c.setFont(font_bld, 9)
    c.drawString(xs[0], y, headers[0])
    for h, x in zip(headers[1:], xs[1:]):
        c.drawRightString(x, y, h)
    if style in ("three_rule_accounting", "horizontal_only_rules", "full_bordered_grid", "nested_subtotals", "alternating_row_backgrounds"):
        c.line(x_left, y - 5, x_right, y - 5)

    for ci, h in enumerate(headers):
        exp_cells.append(ExpectedTableCell(row=0, col=ci, text=h, is_header=True, expected_page_index=table_idx % 25))

    n_data = 4
    col_sums = [Decimal("0.00") for _ in range(n_cols - 1)]
    r_num = 1
    for r in range(n_data):
        y -= row_h
        if style == "alternating_row_backgrounds" and r % 2 == 1:
            c.saveState()
            c.setFillColor(colors.Color(0.94, 0.96, 0.98))
            c.rect(x_left, y - 4, x_right - x_left, row_h, fill=1, stroke=0)
            c.restoreState()

        indent = 12 if (style == "indented_hierarchy" and r in (1, 2)) else 0
        lbl = f"Line {r + 1}-{table_idx}"
        c.setFont(font_reg, 9)
        c.drawString(xs[0] + indent, y, lbl)
        exp_cells.append(ExpectedTableCell(row=r_num, col=0, text=lbl, expected_page_index=table_idx % 25))

        vals_row: list[Decimal] = []
        for ci in range(1, n_cols):
            if style == "missing_year_dash_column" and ci == 1 and r == 2:
                c.drawRightString(xs[ci], y, "—")
                exp_cells.append(ExpectedTableCell(row=r_num, col=ci, text="—", expected_decimal=None, expected_page_index=table_idx % 25))
                vals_row.append(Decimal("0.00"))
                continue

            if style not in ("quarterly_comparative", "multi_currency_schedule") and ci == 3:
                v = vals_row[1] - vals_row[0]
            else:
                v = Decimal(f"{rng.randint(1100, 48000)}.{rng.randint(0, 99):02d}")
                if rng.random() < 0.18:
                    v = -v
            vals_row.append(v)
            col_sums[ci - 1] += v
            sym = ("$", "€", "£")[ci - 1] if style == "multi_currency_schedule" else "$"
            s = f"({sym}{abs(v):,.2f})" if v < 0 else f"{sym}{v:,.2f}"
            c.drawRightString(xs[ci], y, s)
            exp_cells.append(ExpectedTableCell(row=r_num, col=ci, text=s, expected_decimal=v, expected_page_index=table_idx % 25))

        if style in ("horizontal_only_rules", "full_bordered_grid"):
            c.line(x_left, y - 5, x_right, y - 5)
        r_num += 1

    # Grand total row
    y -= row_h
    if style in ("three_rule_accounting", "nested_subtotals"):
        c.line(x_left, y + 12, x_right, y + 12)
    c.setFont(font_bld, 9)
    c.drawString(xs[0], y, "Total")
    exp_cells.append(ExpectedTableCell(row=r_num, col=0, text="Total", expected_row_role="grand_total", expected_page_index=table_idx % 25))
    for ci in range(1, n_cols):
        v = col_sums[ci - 1]
        sym = ("$", "€", "£")[ci - 1] if style == "multi_currency_schedule" else "$"
        s = f"({sym}{abs(v):,.2f})" if v < 0 else f"{sym}{v:,.2f}"
        c.drawRightString(xs[ci], y, s)
        exp_cells.append(ExpectedTableCell(row=r_num, col=ci, text=s, expected_decimal=v, expected_row_role="grand_total", expected_page_index=table_idx % 25))
    if style in ("three_rule_accounting", "horizontal_only_rules", "full_bordered_grid", "nested_subtotals"):
        c.line(x_left, y - 5, x_right, y - 5)

    if style == "full_bordered_grid":
        top_y = 716 + 12
        bot_y = y - 5
        v_xs = [x_left] + [int((xs[k] + xs[k + 1]) * 0.5) - 18 for k in range(n_cols - 1)] + [x_right]
        v_xs[1] = 205
        for vx in v_xs:
            c.line(vx, bot_y, vx, top_y)

    c.showPage()
    return ExpectedTableSpec(
        doc_id=f"m86_{style}_{table_idx:04d}",
        table_index=0,
        expected_rows=r_num + 1,
        expected_cols=n_cols,
        cells=tuple(exp_cells),
        expected_page_index=table_idx % 25,
    )


def run_2500_complex_tables(out_json: Path, *, total_tables: int = 2500) -> dict[str, Any]:
    """Generate, open, extract, and cell-verify 2,500 genuinely distinct unseen complex financial tables."""
    t0 = time.monotonic()
    rng = random.Random(86001)
    by_style: dict[str, CellLevelTableEvaluationReport] = {s: CellLevelTableEvaluationReport() for s in TABLE_STYLES}
    overall = CellLevelTableEvaluationReport()
    pages_per_pdf = 25
    n_pdfs = (total_tables + pages_per_pdf - 1) // pages_per_pdf

    with tempfile.TemporaryDirectory(prefix="ledgerpdf_m86_2500_") as td:
        root = Path(td)
        tbl_counter = 0
        for p_idx in range(n_pdfs):
            pdf_path = root / f"complex_tables_batch_{p_idx:03d}.pdf"
            c = canvas.Canvas(str(pdf_path), pagesize=letter, invariant=1)
            specs: list[tuple[str, ExpectedTableSpec]] = []
            for local_pg in range(pages_per_pdf):
                if tbl_counter >= total_tables:
                    break
                style = TABLE_STYLES[tbl_counter % len(TABLE_STYLES)]
                spec = _draw_table_page(c, style, tbl_counter, rng)
                specs.append((style, spec))
                tbl_counter += 1
            c.save()

            extracted = extract_tables(str(pdf_path))
            by_page: dict[int, list[Any]] = {}
            for t in extracted.tables:
                by_page.setdefault(t.page_index, []).append(t)

            for style, spec in specs:
                pg_tables = by_page.get(spec.expected_page_index, [])
                evaluate_extracted_table_strict(by_style[style], spec, pg_tables)
                evaluate_extracted_table_strict(overall, spec, pg_tables)

            if (p_idx + 1) % 25 == 0 or (p_idx + 1) == n_pdfs:
                print(
                    f"[M86] Progress: {overall.expected_tables}/{total_tables} tables | "
                    f"matched={overall.matched_tables} | exactCells={overall.exact_cell_matches}/{overall.total_expected_cells}",
                    flush=True,
                )

    payload = {
        "schemaVersion": "LedgerPDF-M86-Complex-Tables-2500-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "elapsedSeconds": round(time.monotonic() - t0, 2),
        "overall": overall.to_dict(),
        "byStyle": {s: r.to_dict() for s, r in by_style.items()},
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        f"[M86] Complete: {overall.matched_tables}/{overall.expected_tables} tables passed cell-level "
        f"({overall.exact_cell_matches}/{overall.total_expected_cells} exact cells, "
        f"dimOnlyWrongContent={overall.dimension_only_matches_with_wrong_content}) in {payload['elapsedSeconds']}s",
        flush=True,
    )
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "tools/document-intelligence/validation-results/m86_tables_2500.json"
    run_2500_complex_tables(target)
