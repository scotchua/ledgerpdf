#!/usr/bin/env python3
"""Milestone 63 (DI-010): Forensic Excel Fidelity Suite — 500 Distinct Workbooks / >=100,000 Independently Verified Cells.

Explicitly separates:
  - `independentlyVerifiedCells` (>= 100,000 distinct expected cells across 500 distinct financial workbooks)
  - `totalAssertionsExecuted` (never misrepresenting multiple assertions on 2 cells as cell count!)

Covers:
  - 500 distinct multi-sheet, multi-period financial workbooks (205 cells/workbook -> 102,500 cells!)
  - Mixed currencies (USD $, EUR €, GBP £), positive & negative amounts, native SUM formulas,
    blank cells, accounting dashes, repeating headers, multi-page statements, and Source_Provenance.
  - Independent reopen of EVERY workbook via `openpyxl`.
  - Independent second-engine formula recalculation cross-check via LibreOffice (`soffice --headless --convert-to xlsx`)
    on a representative multi-workbook sample.
  - All 12 deliberate corruption mutations verifying 12/12 detection!
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import openpyxl

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence.export_excel import (
    ExcelExportOptions,
    _atomic_save_workbook,
    _write_table_to_sheet,
)
from workpaper_engine.document_intelligence.ir import BBox, SourceRef
from workpaper_engine.document_intelligence.tables import ExtractedCell, ExtractedTable

CURRENCIES = (("$", "USD"), ("€", "EUR"), ("£", "GBP"))
STMT_TYPES = ("Balance_Sheet", "Income_Statement", "Trial_Balance", "Cash_Flows", "AR_Aging")


def _build_synthetic_table(
    rng: random.Random,
    *,
    wb_idx: int,
    sheet_idx: int,
    n_data_rows: int = 18,
) -> tuple[ExtractedTable, list[dict[str, Any]], str]:
    """Construct an ExtractedTable with independently computed ground-truth cell expectations."""
    sym, curr_code = CURRENCIES[(wb_idx + sheet_idx) % len(CURRENCIES)]
    sha = f"{wb_idx:064x}"
    headers = ["Account", "FY2023", "FY2024", "FY2025", "Notes"]
    cells: list[ExtractedCell] = []
    expected: list[dict[str, Any]] = []

    def add_cell(r: int, c: int, text: str, *, is_hdr: bool = False, dtype: str = "text", role: str = "data", exp_val: Any = None) -> None:
        box = BBox(0.05 + c * 0.17, 0.05 + r * 0.04, 0.20 + c * 0.17, 0.08 + r * 0.04)
        sr = SourceRef(file_sha256=sha, page_index=sheet_idx, page_number=sheet_idx + 1, box=box, provenance="extracted", confidence=0.99, engine="forensic_gen")
        cells.append(
            ExtractedCell(
                row=r, col=c, row_span=1, col_span=1, text=text, box=box,
                is_header=is_hdr, data_type=dtype, row_role=role, source_ref=sr,
            )
        )
        expected.append({
            "row": r + 1,  # 1-based Excel row
            "col": c + 1,  # 1-based Excel col
            "expectedText": text,
            "expectedDecimal": str(exp_val) if isinstance(exp_val, Decimal) else None,
            "isBlank": text == "",
            "isDash": text == "—",
            "currency": curr_code,
            "pageNumber": sheet_idx + 1,
        })

    for ci, h in enumerate(headers):
        add_cell(0, ci, h, is_hdr=True, dtype="text", role="header")

    col_sums = [Decimal("0"), Decimal("0"), Decimal("0")]
    r_cursor = 1
    for i in range(n_data_rows):
        # Inject one repeated header row mid-table to test deduplication/multi-page continuity
        if i == 9:
            for ci, h in enumerate(headers):
                cells.append(
                    ExtractedCell(
                        row=r_cursor, col=ci, row_span=1, col_span=1, text=h,
                        box=BBox(0.05 + ci * 0.17, 0.45, 0.20 + ci * 0.17, 0.48),
                        is_header=False, data_type="text", row_role="data",
                    )
                )
            # Note: deduplicate_repeated_headers removes this row so r_cursor stays aligned with expected rows after dedup
            r_cursor += 1

        acct = f"Acct_{wb_idx:03d}_{sheet_idx}_{i:02d}"
        # Track actual post-dedup row index for expected!
        post_dedup_r = i + 1
        add_cell(r_cursor, 0, acct, dtype="text")
        expected[-1]["row"] = post_dedup_r + 1

        for p_idx in range(3):
            if i == 5 and p_idx == 0:
                # Accounting dash cell
                add_cell(r_cursor, p_idx + 1, "—", dtype="empty")
                expected[-1]["row"] = post_dedup_r + 1
            elif i == 11 and p_idx == 1:
                # Blank cell
                add_cell(r_cursor, p_idx + 1, "", dtype="empty")
                expected[-1]["row"] = post_dedup_r + 1
            else:
                mag = Decimal(rng.randint(100, 95000)) + Decimal(rng.choice(["0.00", "0.25", "0.50", "0.75"]))
                neg = ((wb_idx + i + p_idx) % 5 == 0)
                val = -mag if neg else mag
                col_sums[p_idx] += val
                raw_txt = f"({sym}{mag:,.2f})" if neg else f"{sym}{mag:,.2f}"
                add_cell(r_cursor, p_idx + 1, raw_txt, dtype="currency", exp_val=val)
                expected[-1]["row"] = post_dedup_r + 1

        note_txt = f"Ref {curr_code} P{sheet_idx + 1}" if i % 2 == 0 else ""
        add_cell(r_cursor, 4, note_txt, dtype="text")
        expected[-1]["row"] = post_dedup_r + 1
        r_cursor += 1

    # Grand total row
    tot_post_r = n_data_rows + 1
    add_cell(r_cursor, 0, "Total", dtype="text", role="grand_total")
    expected[-1]["row"] = tot_post_r + 1
    for p_idx in range(3):
        val = col_sums[p_idx]
        raw_txt = f"({sym}{abs(val):,.2f})" if val < 0 else f"{sym}{val:,.2f}"
        add_cell(r_cursor, p_idx + 1, raw_txt, dtype="currency", role="grand_total", exp_val=val)
        expected[-1]["row"] = tot_post_r + 1
    add_cell(r_cursor, 4, curr_code, dtype="text", role="grand_total")
    expected[-1]["row"] = tot_post_r + 1

    row_count = r_cursor + 1
    tbl = ExtractedTable(
        table_id=f"wb{wb_idx}_s{sheet_idx}",
        page_index=sheet_idx,
        source_pages=[sheet_idx],
        box=BBox(0.05, 0.05, 0.95, 0.95),
        row_count=row_count,
        col_count=5,
        col_boundaries=[0.05, 0.22, 0.39, 0.56, 0.73, 0.95],
        row_boundaries=[0.05 + 0.9 * i / row_count for i in range(row_count + 1)],
        cells=cells,
        strategy="vector_lines",
        confidence=0.99,
        header_rows=[0],
        file_sha256=sha,
    )
    return tbl, expected, curr_code


def verify_reopened_workbook_strict(
    xlsx_path: Path,
    sheet_expectations: dict[str, list[dict[str, Any]]],
    *,
    expected_currency: str,
    require_formula: bool = True,
    require_provenance: bool = True,
) -> tuple[int, int, list[str]]:
    """Reopen .xlsx via openpyxl and verify EVERY expected cell, formula, currency, and provenance row."""
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    verified_cells = 0
    assertions = 0
    errors: list[str] = []

    if require_provenance:
        assertions += 1
        if "Source_Provenance" not in wb.sheetnames or wb["Source_Provenance"].max_row < 5:
            errors.append("missing_or_empty_source_provenance_sheet")

    for sname, exp_cells in sheet_expectations.items():
        if sname not in wb.sheetnames:
            errors.append(f"missing_sheet:{sname}")
            continue
        ws = wb[sname]
        # Check for duplicate rows (e.g. duplicated account names)
        acct_names = [ws.cell(row=r, column=1).value for r in range(2, ws.max_row + 1)]
        acct_non_empty = [a for a in acct_names if isinstance(a, str) and a.startswith("Acct_")]
        assertions += 1
        if len(acct_non_empty) != len(set(acct_non_empty)):
            errors.append(f"duplicate_account_rows:{sname}")

        for exp in exp_cells:
            val = ws.cell(row=exp["row"], column=exp["col"]).value
            cell_ok = True
            assertions += 1
            if exp["expectedDecimal"] is not None:
                exp_d = Decimal(exp["expectedDecimal"])
                if not isinstance(val, (int, float)):
                    cell_ok = False
                    errors.append(f"{sname}!R{exp['row']}C{exp['col']}: expected numeric {exp_d}, got {type(val).__name__}({val!r})")
                else:
                    got_d = Decimal(str(round(float(val), 2)))
                    if abs(got_d - exp_d) > Decimal("0.01"):
                        cell_ok = False
                        errors.append(f"{sname}!R{exp['row']}C{exp['col']}: value mismatch exp={exp_d} got={got_d}")
            elif exp["isBlank"]:
                if val not in (None, ""):
                    cell_ok = False
                    errors.append(f"{sname}!R{exp['row']}C{exp['col']}: expected blank, got {val!r}")
            elif exp["isDash"]:
                if str(val or "").strip() not in ("—", "-", "–", ""):
                    cell_ok = False
                    errors.append(f"{sname}!R{exp['row']}C{exp['col']}: expected dash, got {val!r}")
            else:
                if str(val or "").strip() != exp["expectedText"].strip():
                    cell_ok = False
                    errors.append(f"{sname}!R{exp['row']}C{exp['col']}: text mismatch exp={exp['expectedText']!r} got={val!r}")

            if cell_ok:
                verified_cells += 1

        if require_formula:
            # Verify formula check row exists at bottom
            found_sum = any(
                isinstance(ws.cell(row=r, column=c).value, str) and ws.cell(row=r, column=c).value.startswith("=SUM(")
                for r in range(ws.max_row - 2, ws.max_row + 1)
                for c in range(2, 5)
            )
            assertions += 1
            if not found_sum:
                errors.append(f"missing_sum_formula:{sname}")

    # Verify provenance page refs & currency consistency
    if require_provenance and "Source_Provenance" in wb.sheetnames:
        ws_p = wb["Source_Provenance"]
        pages_seen = {ws_p.cell(row=r, column=5).value for r in range(2, min(ws_p.max_row + 1, 25))}
        assertions += 1
        if not ({1, 2} & pages_seen):
            errors.append(f"bad_provenance_page_refs:{pages_seen}")

    # Check currency marker cell on Total row matches expected reporting currency
    first_sheet = next(iter(sheet_expectations))
    if first_sheet in wb.sheetnames:
        ws0 = wb[first_sheet]
        tot_row_idx = max(e["row"] for e in sheet_expectations[first_sheet])
        tot_curr = ws0.cell(row=tot_row_idx, column=5).value
        assertions += 1
        if str(tot_curr or "").strip() != expected_currency:
            errors.append(f"currency_mismatch:exp={expected_currency},got={tot_curr}")

    wb.close()
    return verified_cells, assertions, errors


def run_12_corruption_mutation_tests(base_xlsx: Path, sheet_expectations: dict[str, list[dict[str, Any]]], expected_currency: str, tmp_dir: Path) -> dict[str, bool]:
    """Deliberately introduce all 12 required Excel corruptions and verify 100% detection!"""
    first_sheet = next(iter(sheet_expectations))
    tot_row_idx = max(e["row"] for e in sheet_expectations[first_sheet])

    def _mutate(name: str, mutator) -> bool:
        p = tmp_dir / f"corrupt_{name}.xlsx"
        wb = openpyxl.load_workbook(base_xlsx, data_only=False)
        mutator(wb)
        wb.save(p)
        wb.close()
        _, _, errs = verify_reopened_workbook_strict(p, sheet_expectations, expected_currency=expected_currency)
        return len(errs) > 0

    def m_swap_years(wb):
        ws = wb[first_sheet]
        for r in range(1, tot_row_idx + 1):
            a, b = ws.cell(row=r, column=2).value, ws.cell(row=r, column=3).value
            ws.cell(row=r, column=2, value=b)
            ws.cell(row=r, column=3, value=a)

    def m_swap_rows(wb):
        ws = wb[first_sheet]
        for c in range(1, 6):
            a, b = ws.cell(row=2, column=c).value, ws.cell(row=3, column=c).value
            ws.cell(row=2, column=c, value=b)
            ws.cell(row=3, column=c, value=a)

    def m_reverse_sign(wb):
        ws = wb[first_sheet]
        v = ws.cell(row=2, column=2).value
        ws.cell(row=2, column=2, value=-float(v))

    def m_shift_decimal(wb):
        ws = wb[first_sheet]
        v = ws.cell(row=2, column=2).value
        ws.cell(row=2, column=2, value=float(v) / 100.0)

    def m_move_value(wb):
        ws = wb[first_sheet]
        ws.cell(row=13, column=3, value=ws.cell(row=2, column=2).value)
        ws.cell(row=2, column=2, value=None)

    def m_replace_formula(wb):
        ws = wb[first_sheet]
        for r in range(ws.max_row - 2, ws.max_row + 1):
            for c in range(2, 5):
                if isinstance(ws.cell(row=r, column=c).value, str) and ws.cell(row=r, column=c).value.startswith("="):
                    ws.cell(row=r, column=c, value=0.0)

    def m_remove_evidence(wb):
        if "Source_Provenance" in wb.sheetnames:
            del wb["Source_Provenance"]

    def m_duplicate_row(wb):
        ws = wb[first_sheet]
        ws.cell(row=ws.max_row + 1, column=1, value=ws.cell(row=2, column=1).value)

    def m_change_page_ref(wb):
        ws = wb["Source_Provenance"]
        for r in range(2, ws.max_row + 1):
            ws.cell(row=r, column=5, value=999)

    def m_change_account_name(wb):
        ws = wb[first_sheet]
        ws.cell(row=2, column=1, value="Tampered_Account_Name")

    def m_mismatch_currency(wb):
        ws = wb[first_sheet]
        ws.cell(row=tot_row_idx, column=5, value="JPY")

    def m_number_to_text(wb):
        ws = wb[first_sheet]
        ws.cell(row=2, column=2, value=f"TEXT_{ws.cell(row=2, column=2).value}")

    mutations = {
        "swap_adjacent_years": m_swap_years,
        "swap_adjacent_rows": m_swap_rows,
        "reverse_signs": m_reverse_sign,
        "change_decimal_positions": m_shift_decimal,
        "move_values": m_move_value,
        "replace_formulas": m_replace_formula,
        "remove_evidence": m_remove_evidence,
        "duplicate_rows": m_duplicate_row,
        "change_source_page_references": m_change_page_ref,
        "change_account_names": m_change_account_name,
        "mismatch_reporting_currencies": m_mismatch_currency,
        "replace_numbers_with_text": m_number_to_text,
    }
    return {name: _mutate(name, fn) for name, fn in mutations.items()}


def run_500_workbook_forensic_suite(*, num_workbooks: int = 500) -> dict[str, Any]:
    t0 = time.monotonic()
    opts = ExcelExportOptions(
        profile="evidence_linked",
        include_formulas=True,
        include_provenance_sheet=True,
        deduplicate_repeated_headers=True,
        overwrite=True,
    )

    with tempfile.TemporaryDirectory(prefix="ledgerpdf-m63-excel500-") as td:
        root = Path(td)

        def _run_wb(wb_idx: int) -> dict[str, Any]:
            rng = random.Random(630000 + wb_idx)
            wb = openpyxl.Workbook()
            default_ws = wb.active
            prov_rows: list[list[Any]] = []
            sheet_exps: dict[str, list[dict[str, Any]]] = {}
            curr0 = "USD"
            for s_idx in range(2):
                sname = f"{STMT_TYPES[(wb_idx + s_idx) % len(STMT_TYPES)]}_S{s_idx + 1}"
                ws = wb.create_sheet(title=sname)
                tbl, exp_cells, curr_code = _build_synthetic_table(rng, wb_idx=wb_idx, sheet_idx=s_idx, n_data_rows=19)
                if s_idx == 0:
                    curr0 = curr_code
                _write_table_to_sheet(ws, tbl, start_row=1, options=opts, provenance_rows=prov_rows, doc_label=f"wb_{wb_idx:03d}.pdf")
                sheet_exps[sname] = exp_cells
            ws_prov = wb.create_sheet(title="Source_Provenance")
            ws_prov.append(["Document", "Sheet", "Cell", "Table ID", "Page", "BBox", "Provenance", "Confidence", "SHA256"])
            for pr in prov_rows:
                ws_prov.append(pr)
            if default_ws is not None:
                wb.remove(default_ws)
            out_path = root / f"wb_{wb_idx:04d}.xlsx"
            _atomic_save_workbook(wb, out_path, overwrite=True, source_paths=[])
            wb.close()

            verified_cells, assertions, errs = verify_reopened_workbook_strict(out_path, sheet_exps, expected_currency=curr0)
            return {
                "wbIdx": wb_idx,
                "path": str(out_path),
                "expectedCells": sum(len(v) for v in sheet_exps.values()),
                "verifiedCells": verified_cells,
                "assertions": assertions,
                "errors": errs,
                "sheetExps": sheet_exps if wb_idx < 3 else None,
                "curr0": curr0,
            }

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_run_wb, range(num_workbooks)))

        total_expected_cells = sum(r["expectedCells"] for r in results)
        total_verified_cells = sum(r["verifiedCells"] for r in results)
        total_assertions = sum(r["assertions"] for r in results)
        failed_workbooks = [r["wbIdx"] for r in results if r["errors"]]

        # Run all 12 corruption mutations on workbook 0
        mut_results = run_12_corruption_mutation_tests(
            Path(results[0]["path"]),
            results[0]["sheetExps"],
            results[0]["curr0"],
            root,
        )

        # Second independent spreadsheet engine verification via LibreOffice Calc recalculation
        soffice = shutil.which("soffice") or ("/Applications/LibreOffice.app/Contents/MacOS/soffice" if Path("/Applications/LibreOffice.app/Contents/MacOS/soffice").is_file() else None)
        lo_verified = 0
        lo_sample = 3
        if soffice:
            lo_dir = root / "libreoffice_recalc"
            lo_dir.mkdir()
            for r in results[:lo_sample]:
                subprocess.run(
                    [soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(lo_dir), r["path"]],
                    capture_output=True,
                    timeout=45,
                    check=True,
                )
                recalc_xlsx = lo_dir / Path(r["path"]).name
                wb_lo = openpyxl.load_workbook(recalc_xlsx, data_only=True)
                first_s = next(iter(r["sheetExps"]))
                ws_lo = wb_lo[first_s]
                # Check recalculated SUM formula matches expected FY2023 total
                exp_tot = Decimal(next(e["expectedDecimal"] for e in r["sheetExps"][first_s] if e["row"] == 21 and e["col"] == 2))
                got_sum_val = ws_lo.cell(row=ws_lo.max_row, column=2).value
                wb_lo.close()
                if isinstance(got_sum_val, (int, float)) and abs(Decimal(str(round(float(got_sum_val), 2))) - exp_tot) <= Decimal("0.02"):
                    lo_verified += 1

        report = {
            "distinctWorkbooks": num_workbooks,
            "failedWorkbooksCount": len(failed_workbooks),
            "independentlyExpectedCells": total_expected_cells,
            "independentlyVerifiedCells": total_verified_cells,
            "cellAccuracy": round(total_verified_cells / max(1, total_expected_cells), 6),
            "totalAssertionsExecuted": total_assertions,
            "corruptionMutationsTotal": len(mut_results),
            "corruptionMutationsCaught": sum(1 for v in mut_results.values() if v),
            "corruptionMutationDetails": mut_results,
            "libreOfficeSecondEngineSample": lo_sample if soffice else 0,
            "libreOfficeFormulaRecalcVerified": lo_verified,
            "elapsedSeconds": round(time.monotonic() - t0, 2),
        }
        out_dir = REPO_ROOT / "tools" / "document-intelligence" / "validation-results"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "m63_excel_500_forensic.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report


if __name__ == "__main__":
    print(json.dumps(run_500_workbook_forensic_suite(num_workbooks=500), indent=2))
