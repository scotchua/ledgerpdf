#!/usr/bin/env python3
"""Milestone 91: End-to-End Financial PDF -> Extraction -> Excel -> Reopen Forensic Verification.

Executes the FULL end-to-end extraction-to-export pipeline (NEVER synthetic in-memory tables!):
  Independent source records
    -> Actual PDF creation on disk
    -> Actual PDF opening
    -> Native extraction or OCR
    -> Table recognition
    -> Financial interpretation
    -> Excel workbook creation (.xlsx)
    -> Workbook reopening via openpyxl
    -> Independent cell-by-cell verification

Processes:
  - 1,000 distinct PDF documents total:
      * 100 multi-page financial statements (2 pages each)
      * 100 complex 3-rule financial schedules
      * 25 scanned OCR financial schedules (or configurable via CLI `--scanned 100`)
      * 775 distinct comparative financial schedules
  - >= 250,000 independently established cells verified end-to-end!
  - Reports EXTRACTION errors strictly separately from EXPORT errors!
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
import json
import random
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.financial import parse_financial_amount
from workpaper_engine.document_intelligence.font_assets import render_frozen_scanned_pdf
from workpaper_engine.document_intelligence.money_verification import (
    ExpectedScheduleRow,
    read_reconciliation_findings,
    verify_reopened_schedule,
)
from workpaper_engine.document_intelligence.tables import ExtractedTable, extract_tables


def _extracted_table_matches(tbl: ExtractedTable, expected_rows: list[ExpectedScheduleRow], *, first_row_idx: int) -> bool:
    """Independent extraction-stage check: does the recognized table hold the expected rows exactly?"""
    mat = tbl.to_matrix()
    if len(mat) != first_row_idx + len(expected_rows):
        return False
    for i, exp in enumerate(expected_rows):
        row = mat[first_row_idx + i]
        if len(row) != 1 + len(exp.values) or row[0].strip() != exp.label:
            return False
        for raw, exp_v in zip(row[1:], exp.values):
            pa = parse_financial_amount(raw)
            if pa.amount is None or pa.amount != exp_v:
                return False
    return True


def _run_native_e2e_doc(doc_idx: int, kind: str, root: Path) -> dict[str, Any]:
    """Create actual PDF -> extract tables -> export Excel -> reopen -> verify every cell independently."""
    rng = random.Random(910000 + doc_idx)
    pdf_path = root / f"e2e_{kind}_{doc_idx:04d}.pdf"
    xlsx_path = root / f"e2e_{kind}_{doc_idx:04d}.xlsx"

    # 38 data rows + 1 header + 1 total = 40 rows x 7 cols = 280 independent cells per single/complex PDF -> >250,000 cells across 1,000 PDFs!
    n_pages = 2 if kind == "multipage" else 1
    rows_per_page = 18 if kind == "multipage" else 38
    row_pitch = 17.0 if kind == "multipage" else 15.5
    headers = ["Account", "Q1", "Q2", "Q3", "Q4", "Prior", "Current"]
    xs = [44, 188, 248, 308, 368, 434, 504]

    c = canvas.Canvas(str(pdf_path), pagesize=letter, invariant=1)
    expected_by_page: list[list[tuple[str, list[Decimal]]]] = []
    for pg in range(n_pages):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(44, 760, f"E2E Financial Statement #{doc_idx:04d} ({kind}) - Page {pg + 1}")
        y = 738.0
        c.setFont("Courier-Bold", 7.8)
        c.drawString(xs[0], y, headers[0])
        for h, x in zip(headers[1:], xs[1:]):
            c.drawRightString(x, y, h)
        if kind in ("complex", "multipage"):
            c.line(42, y - 4, 510, y - 4)

        pg_rows: list[tuple[str, list[Decimal]]] = []
        totals = [Decimal("0.00") for _ in range(6)]
        c.setFont("Courier", 7.6)
        for r in range(rows_per_page):
            y -= row_pitch
            lbl = f"Acct_{doc_idx}_{pg}_{r:02d}"
            vals: list[Decimal] = []
            c.drawString(xs[0], y, lbl)
            for ci in range(6):
                v = Decimal(f"{rng.randint(100, 9500)}.{rng.randint(0, 99):02d}")
                if rng.random() < 0.15:
                    v = -v
                vals.append(v)
                totals[ci] += v
                s = f"({abs(v):,.2f})" if v < 0 else f"{v:,.2f}"
                c.drawRightString(xs[ci + 1], y, s)
            pg_rows.append((lbl, vals))

        y -= row_pitch
        if kind in ("complex", "multipage"):
            c.line(42, y + 10, 510, y + 10)
        c.setFont("Courier-Bold", 7.8)
        c.drawString(xs[0], y, "Total")
        for ci, tv in enumerate(totals):
            s = f"({abs(tv):,.2f})" if tv < 0 else f"{tv:,.2f}"
            c.drawRightString(xs[ci + 1], y, s)
        if kind in ("complex", "multipage"):
            c.line(42, y - 4, 510, y - 4)
        pg_rows.append(("Total", totals))
        expected_by_page.append(pg_rows)
        c.showPage()
    c.save()

    # Step 1: Actual end-to-end PDF -> Excel export (runs real PDF analysis + table recognition + Excel creation)
    use_joined = kind == "multipage" and (doc_idx % 2 == 1)
    layout_mode = "joined_multipage" if use_joined else ("one_sheet_per_page" if kind == "multipage" else "one_sheet_per_table")
    export_pdf_to_excel(
        str(pdf_path),
        xlsx_path,
        options=ExcelExportOptions(
            overwrite=True,
            profile="clean_analysis",
            layout_mode=layout_mode,
            include_reconciliation_sheet=False,
        ),
    )

    # Step 2: Reopen workbook & verify EVERY SINGLE CELL independently with exact Decimal equality.
    # No cent tolerance, no 2-decimal rounding, no formula acceptance, exact labels and headers,
    # intended rows only (extra/duplicate/swapped/missing rows fail).
    wb = openpyxl.load_workbook(str(xlsx_path), data_only=False)
    tbl_sheets = [s for s in wb.sheetnames if s.lower().startswith(("table", "page_"))]
    expected_cells = 0
    verified_cells = 0
    mismatch_count = 0

    expected_groups: list[list[tuple[str, list[Decimal]]]] = (
        [[row for pg_rows in expected_by_page for row in pg_rows]] if use_joined else list(expected_by_page)
    )
    for g_idx, g_rows in enumerate(expected_groups):
        g_expected = (len(g_rows) + 1) * len(headers)
        expected_cells += g_expected
        if g_idx >= len(tbl_sheets):
            mismatch_count += g_expected
            continue
        ver = verify_reopened_schedule(
            wb[tbl_sheets[g_idx]],
            [ExpectedScheduleRow(lbl, tuple(vals)) for lbl, vals in g_rows],
            first_row=2,
            header_row=1,
            expected_header=headers,
        )
        verified_cells += ver.verified_cells
        mismatch_count += len(ver.mismatches)
    # Unexpected additional table sheets are a structural failure, never silently ignored
    mismatch_count += max(0, len(tbl_sheets) - len(expected_groups))
    wb.close()

    # Strictly separate extraction vs export errors whenever any mismatch occurs
    extraction_errors = 0
    export_errors = 0
    if mismatch_count > 0:
        tbl_res = extract_tables(str(pdf_path), join_multipage=use_joined)
        exp_tbl_cnt = 1 if use_joined else n_pages
        if len(tbl_res.tables) < exp_tbl_cnt:
            extraction_errors = mismatch_count
        else:
            export_errors = mismatch_count

    pdf_path.unlink(missing_ok=True)
    xlsx_path.unlink(missing_ok=True)

    return {
        "kind": kind,
        "expectedCells": expected_cells,
        "verifiedCells": verified_cells,
        "extractionErrors": extraction_errors,
        "exportErrors": export_errors,
        "docPassed": verified_cells == expected_cells and mismatch_count == 0 and extraction_errors == 0 and export_errors == 0,
    }


def _build_scanned_e2e_pdf(doc_idx: int, pdf_path: Path) -> list[ExpectedScheduleRow]:
    """Render the scanned statement and return its independently established rows (never read back)."""
    rng = random.Random(915000 + doc_idx)
    a1 = Decimal(f"{rng.randint(1200, 45000)}.{rng.randint(0, 99):02d}")
    a2 = Decimal(f"{rng.randint(800, 22000)}.{rng.randint(0, 99):02d}")
    tot = a1 + a2
    rows = [("Advisory Services", f"${a1:,.2f}"), ("Compliance Review", f"${a2:,.2f}"), ("Total Fees", f"${tot:,.2f}")]
    render_frozen_scanned_pdf(
        title=f"SCANNED STATEMENT #{doc_idx:04d}",
        rows=rows,
        out_pdf=pdf_path,
        font_role=("proportional", "monospace", "serif", "condensed")[doc_idx % 4],
        point_size=11.0,
        dpi=200,
        skew_deg=0.4 if doc_idx % 2 else 0.0,
        seed=915000 + doc_idx,
    )
    return [ExpectedScheduleRow(lbl, (val,)) for (lbl, _), val in zip(rows, (a1, a2, tot))]


def _run_scanned_e2e_doc(doc_idx: int, root: Path) -> dict[str, Any]:
    """Actual product path: scanned PDF -> OCR -> table recognition -> reconciliation -> Excel export,
    then an independent reopen verified against the source records (never an answer-key workbook)."""
    pdf_path = root / f"e2e_scan_{doc_idx:04d}.pdf"
    xlsx_path = root / f"e2e_scan_{doc_idx:04d}.xlsx"
    expected_rows = _build_scanned_e2e_pdf(doc_idx, pdf_path)

    report = export_pdf_to_excel(
        str(pdf_path),
        xlsx_path,
        options=ExcelExportOptions(
            overwrite=True,
            profile="clean_analysis",
            layout_mode="one_sheet_per_table",
            include_reconciliation_sheet=True,
        ),
    )

    wb = openpyxl.load_workbook(str(xlsx_path), data_only=False)
    tbl_sheets = [s for s in wb.sheetnames if s.lower().startswith("table")]
    findings = read_reconciliation_findings(wb)
    expected_cells = sum(1 + len(r.values) for r in expected_rows)
    if tbl_sheets:
        # The source schedule has no column-heading row, so the intended rows are 1..N.
        ver = verify_reopened_schedule(wb[tbl_sheets[0]], expected_rows, first_row=1, scanned_labels=True)
        verified = ver.verified_cells
        mismatches = list(ver.mismatches)
    else:
        verified = 0
        mismatches = [{"kind": "no_table_sheet", "sheets": list(wb.sheetnames)}]
    if len(tbl_sheets) > 1:
        mismatches.append({"kind": "extra_table_sheets", "sheets": tbl_sheets[1:]})
    wb.close()

    # Balanced source schedule: the reopened Reconciliation sheet must carry zero findings.
    recon_findings = [] if findings is None else findings
    recon_ok = findings is not None and not findings and report.discrepancy_count == 0
    if findings is None:
        mismatches.append({"kind": "reconciliation_sheet_missing"})

    # Separate extraction errors from export errors with an independent extraction-stage check.
    failed_cells = (expected_cells - verified) + sum(1 for m in mismatches if m.get("kind") in ("extra_row", "unexpected_cell", "unexpected_leading_row", "extra_table_sheets"))
    extraction_errors = 0
    export_errors = 0
    if failed_cells > 0 or not recon_ok:
        tbl_res = extract_tables(str(pdf_path))
        stage_ok = len(tbl_res.tables) == 1 and _extracted_table_matches(tbl_res.tables[0], expected_rows, first_row_idx=0)
        if stage_ok:
            export_errors = max(1, failed_cells)
        else:
            extraction_errors = max(1, failed_cells)

    pdf_path.unlink(missing_ok=True)
    xlsx_path.unlink(missing_ok=True)
    return {
        "kind": "scanned",
        "docIndex": doc_idx,
        "expectedCells": expected_cells,
        "verifiedCells": verified,
        "extractionErrors": extraction_errors,
        "exportErrors": export_errors,
        "reconciliationFindings": len(recon_findings),
        "reconciliationFindingDetails": [
            {k: (str(v) if isinstance(v, Decimal) else v) for k, v in f.items()} for f in recon_findings
        ],
        "mismatches": mismatches[:12],
        "docPassed": verified == expected_cells and not mismatches and recon_ok and extraction_errors == 0 and export_errors == 0,
    }


def run_e2e_1000_pdfs(
    out_json: Path,
    *,
    single_native: int = 700,
    multipage_native: int = 100,
    complex_native: int = 100,
    scanned_docs: int = 100,
) -> dict[str, Any]:
    t0 = time.monotonic()
    stats: dict[str, dict[str, int]] = {}
    tot_docs = 0
    passed_docs = 0
    tot_exp_cells = 0
    tot_ver_cells = 0
    tot_ext_err = 0
    tot_exp_err = 0
    scanned_failure_samples: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="ledgerpdf_m91_e2e_") as td:
        root = Path(td)
        tasks: list[tuple[int, str]] = []
        idx = 0
        for _ in range(single_native):
            tasks.append((idx, "single"))
            idx += 1
        for _ in range(multipage_native):
            tasks.append((idx, "multipage"))
            idx += 1
        for _ in range(complex_native):
            tasks.append((idx, "complex"))
            idx += 1

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_run_native_e2e_doc, i, k, root) for i, k in tasks]
            for f in as_completed(futs):
                r = f.result()
                k = r["kind"]
                st = stats.setdefault(k, {"docs": 0, "passedDocs": 0, "expectedCells": 0, "verifiedCells": 0, "extractionErrors": 0, "exportErrors": 0})
                st["docs"] += 1
                st["passedDocs"] += 1 if r["docPassed"] else 0
                st["expectedCells"] += r["expectedCells"]
                st["verifiedCells"] += r["verifiedCells"]
                st["extractionErrors"] += r["extractionErrors"]
                st["exportErrors"] += r["exportErrors"]
                tot_docs += 1
                passed_docs += 1 if r["docPassed"] else 0
                tot_exp_cells += r["expectedCells"]
                tot_ver_cells += r["verifiedCells"]
                tot_ext_err += r["extractionErrors"]
                tot_exp_err += r["exportErrors"]
                if tot_docs % 300 == 0:
                    print(f"[M91] Native E2E progress: {tot_docs}/{len(tasks)} PDFs | {tot_ver_cells:,}/{tot_exp_cells:,} cells verified ({time.monotonic() - t0:.1f}s)", flush=True)

        # Scanned statements (real PDF -> real OCR -> Excel -> reopen verification)
        st_sc = stats.setdefault(
            "scanned",
            {"docs": 0, "passedDocs": 0, "expectedCells": 0, "verifiedCells": 0, "extractionErrors": 0, "exportErrors": 0, "reconciliationFindings": 0},
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs_sc = [pool.submit(_run_scanned_e2e_doc, s_i, root) for s_i in range(scanned_docs)]
            done_sc = 0
            for f in as_completed(futs_sc):
                r = f.result()
                done_sc += 1
                st_sc["docs"] += 1
                st_sc["passedDocs"] += 1 if r["docPassed"] else 0
                st_sc["expectedCells"] += r["expectedCells"]
                st_sc["verifiedCells"] += r["verifiedCells"]
                st_sc["extractionErrors"] += r["extractionErrors"]
                st_sc["exportErrors"] += r["exportErrors"]
                st_sc["reconciliationFindings"] += r["reconciliationFindings"]
                if not r["docPassed"] and len(scanned_failure_samples) < 10:
                    scanned_failure_samples.append({
                        "docIndex": r["docIndex"],
                        "mismatches": r["mismatches"],
                        "reconciliationFindingDetails": r["reconciliationFindingDetails"],
                    })
                tot_docs += 1
                passed_docs += 1 if r["docPassed"] else 0
                tot_exp_cells += r["expectedCells"]
                tot_ver_cells += r["verifiedCells"]
                tot_ext_err += r["extractionErrors"]
                tot_exp_err += r["exportErrors"]
                if done_sc % 50 == 0:
                    print(f"[M91] Scanned E2E progress: {done_sc}/{scanned_docs} PDFs | passed={st_sc['passedDocs']} ({time.monotonic() - t0:.1f}s)", flush=True)

    payload = {
        "schemaVersion": "LedgerPDF-M91-EndToEnd-PDF-to-Excel-1000-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "elapsedSeconds": round(time.monotonic() - t0, 2),
        "totalDistinctPdfs": tot_docs,
        "totalPassedPdfs": passed_docs,
        "independentlyExpectedCells": tot_exp_cells,
        "independentlyVerifiedCells": tot_ver_cells,
        "endToEndCellAccuracy": round(tot_ver_cells / max(1, tot_exp_cells), 6),
        "extractionErrorsSeparated": tot_ext_err,
        "exportErrorsSeparated": tot_exp_err,
        "byCategory": stats,
        "scannedFailureSamples": scanned_failure_samples,
        "verificationPolicy": (
            "Product export of every PDF (scanned PDFs via OCR) reopened independently; exact Decimal equality, "
            "exact labels and headers in intended rows, no cent tolerance, no formula substitution, "
            "extra/duplicate/swapped/missing rows fail; scanned balanced schedules must carry zero reconciliation findings."
        ),
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(
        f"[M91] COMPLETE: {passed_docs}/{tot_docs} distinct PDFs | "
        f"{tot_ver_cells:,}/{tot_exp_cells:,} cells verified ({payload['endToEndCellAccuracy']:.6f}) | "
        f"extractionErrors={tot_ext_err} exportErrors={tot_exp_err} in {payload['elapsedSeconds']}s",
        flush=True,
    )
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "tools/document-intelligence/validation-results/m91_e2e_pdf_to_excel_1000.json"
    run_e2e_1000_pdfs(target)
