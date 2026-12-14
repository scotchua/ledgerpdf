"""Milestone 23: Strict, Mutation-Verified Accuracy Evaluation Framework.

Completely replaces heuristic/bag-of-numbers fidelity scoring with exact
structural, positional, semantic, and provenance verification:
- Excel workbook fidelity checks exact worksheet, exact (row, col), accounting
  period, row label, column heading, exact Decimal value, sign, cell data type,
  currency format, decimal precision, formula correctness, blank-vs-zero
  distinction, merged-cell ranges, and Source_Provenance attribution.
- One-to-one bipartite table matching (penalizing both missing FN and extra FP tables).
- Complete reading-order evaluation (Kendall-tau + normalized edit similarity).
- Complete coordinate IoU & center-error evaluation across every expected box.
- Complete document structure role F1.
- Separate FP / FN reporting, Expected Calibration Error (ECE), incorrect
  high-confidence error tracking (`conf >= 0.85`), and explicit abstention
  tracking (abstentions NEVER counted as correct extractions).
"""

from __future__ import annotations

import ast
import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter


# ---------------------------------------------------------------------------
# 1. Expected Ground-Truth Specifications
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ExpectedExcelCell:
    sheet: str
    row: int  # 1-based Excel row
    col: int  # 1-based Excel column
    row_label: str  # expected label in col 1 of same row
    col_heading: str  # expected heading in header row of same col
    period: str | None = None  # accounting period e.g. "2024", "2025", "FY2025"
    expected_type: str = "number"  # "number" | "text" | "date" | "formula" | "blank"
    expected_value: str | None = None  # exact Decimal string for numbers, ISO date, exact text, or formula
    expected_sign: str | None = None  # "positive" | "negative" | "zero" | None
    expected_currency: str | None = None  # "USD" | "EUR" | "GBP" | "PERCENT" | None
    expected_precision: int | None = None  # required decimal places e.g. 2
    expected_formula: str | None = None  # exact formula string if formula cell
    expected_source_page: int | None = None  # 1-based PDF page in Source_Provenance
    expected_source_bbox: tuple[float, float, float, float] | None = None
    expected_file_sha256_prefix: str | None = None


@dataclass(frozen=True)
class ExpectedExcelSpec:
    sheet_names: tuple[str, ...]
    header_row_by_sheet: dict[str, int]
    cells: tuple[ExpectedExcelCell, ...]
    merged_ranges_by_sheet: dict[str, tuple[str, ...]] = field(default_factory=dict)
    require_provenance_sheet: bool = True
    provenance_sheet_name: str = "Source_Provenance"


@dataclass(frozen=True)
class ExpectedTableBox:
    table_id: str
    page_index: int
    box: tuple[float, float, float, float]
    headers: tuple[str, ...]
    matrix: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class ConfidencePrediction:
    item_id: str
    confidence: float  # 0.0..1.0
    is_correct: bool
    abstained: bool = False


# ---------------------------------------------------------------------------
# 2. Strict Excel Workbook Fidelity Evaluator
# ---------------------------------------------------------------------------

def _infer_currency_from_number_format(num_fmt: str | None) -> str | None:
    fmt = (num_fmt or "").strip()
    if "%" in fmt:
        return "PERCENT"
    if "$" in fmt or "USD" in fmt:
        return "USD"
    if "€" in fmt or "EUR" in fmt:
        return "EUR"
    if "£" in fmt or "GBP" in fmt:
        return "GBP"
    return None


def _infer_precision_from_format_and_value(num_fmt: str | None, val: Any) -> int:
    fmt = (num_fmt or "").split(";")[0]
    if "." in fmt:
        frac = fmt.split(".", 1)[1]
        zeros = 0
        for ch in frac:
            if ch in ("0", "#"):
                zeros += 1
            else:
                break
        if zeros > 0:
            return zeros
    s = str(val)
    if "." in s:
        return len(s.split(".", 1)[1].rstrip("0"))
    return 0


def _cell_actual_type(val: Any) -> str:
    if val is None or (isinstance(val, str) and val == ""):
        return "blank"
    if isinstance(val, str) and val.startswith("="):
        return "formula"
    if isinstance(val, (date, datetime)):
        return "date"
    if isinstance(val, bool):
        return "text"
    if isinstance(val, (int, float, Decimal)):
        return "number"
    return "text"


def _to_exact_decimal(val: Any) -> Decimal | None:
    if isinstance(val, Decimal):
        return val
    if isinstance(val, int) and not isinstance(val, bool):
        return Decimal(val)
    if isinstance(val, float):
        # Convert via repr/string quantization to avoid binary float tail noise
        return Decimal(f"{val:.6f}").normalize()
    try:
        return Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None


def _parse_bbox_str(raw: Any) -> tuple[float, float, float, float] | None:
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        return (float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3]))
    if isinstance(raw, str) and raw.strip().startswith("["):
        try:
            vals = ast.literal_eval(raw.strip())
            if isinstance(vals, (list, tuple)) and len(vals) == 4:
                return (float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]))
        except Exception:
            return None
    return None


def _bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return (inter / union) if union > 1e-9 else 0.0


def evaluate_excel_workbook_strict(
    workbook_path: str | Path,
    spec: ExpectedExcelSpec,
    *,
    bbox_tol: float = 0.03,
) -> dict[str, Any]:
    """Strictly verify an Excel workbook against every cell, merge, header, period, and provenance attribute."""
    wb = openpyxl.load_workbook(str(workbook_path), data_only=False)
    failures: list[dict[str, Any]] = []
    checks_total = 0
    checks_passed = 0

    def record(ok: bool, category: str, detail: str, location: str = "") -> None:
        nonlocal checks_total, checks_passed
        checks_total += 1
        if ok:
            checks_passed += 1
        else:
            failures.append({"category": category, "location": location, "detail": detail})

    # 1. Exact required worksheet presence
    for sname in spec.sheet_names:
        record(sname in wb.sheetnames, "worksheet", f"Missing required worksheet '{sname}' (found {wb.sheetnames})", sname)

    # 2. Load Source_Provenance index if required
    prov_index: dict[tuple[str, str], dict[str, Any]] = {}
    if spec.require_provenance_sheet:
        has_prov = spec.provenance_sheet_name in wb.sheetnames
        record(has_prov, "provenance_sheet", f"Missing provenance worksheet '{spec.provenance_sheet_name}'", spec.provenance_sheet_name)
        if has_prov:
            pws = wb[spec.provenance_sheet_name]
            hdrs = [str(pws.cell(row=1, column=c).value or "").strip() for c in range(1, pws.max_column + 1)]
            col_map = {h: idx + 1 for idx, h in enumerate(hdrs)}
            for r in range(2, pws.max_row + 1):
                sh = str(pws.cell(row=r, column=col_map.get("Sheet", 2)).value or "").strip()
                cref = str(pws.cell(row=r, column=col_map.get("Cell", 3)).value or "").strip().upper()
                if sh and cref:
                    prov_index[(sh, cref)] = {
                        "page": pws.cell(row=r, column=col_map.get("Page", 5)).value,
                        "bbox": _parse_bbox_str(pws.cell(row=r, column=col_map.get("Normalized BBox", 6)).value),
                        "provenance": str(pws.cell(row=r, column=col_map.get("Provenance", 7)).value or ""),
                        "sha": str(pws.cell(row=r, column=col_map.get("Source SHA-256", 9)).value or ""),
                    }

    # 3. Exact merged-cell range comparison per sheet
    for sname, expected_merges in spec.merged_ranges_by_sheet.items():
        if sname not in wb.sheetnames:
            record(False, "merged_cells", f"Sheet '{sname}' absent for merge check", sname)
            continue
        ws = wb[sname]
        actual_merges = {str(rng) for rng in ws.merged_cells.ranges}
        exp_set = set(expected_merges)
        record(
            actual_merges == exp_set,
            "merged_cells",
            f"Merged ranges mismatch on '{sname}': expected {sorted(exp_set)}, got {sorted(actual_merges)}",
            sname,
        )

    # 4. Exact per-cell comparison (all 14 criteria!)
    cells_exact = 0
    for ec in spec.cells:
        cell_ref = f"{get_column_letter(ec.col)}{ec.row}"
        loc = f"{ec.sheet}!{cell_ref}"
        if ec.sheet not in wb.sheetnames:
            record(False, "worksheet_missing_for_cell", f"Worksheet '{ec.sheet}' missing", loc)
            continue

        ws = wb[ec.sheet]
        ws_cell = ws.cell(row=ec.row, column=ec.col)
        val = ws_cell.value
        actual_type = _cell_actual_type(val)
        cell_ok = True

        # (a) Exact row label in column 1
        actual_row_lbl = str(ws.cell(row=ec.row, column=1).value or "").strip()
        lbl_ok = actual_row_lbl == ec.row_label.strip()
        record(lbl_ok, "row_label", f"Row label mismatch: expected {ec.row_label!r}, got {actual_row_lbl!r}", loc)
        cell_ok = cell_ok and lbl_ok

        # (b) Exact column heading & accounting period in header row
        hrow = spec.header_row_by_sheet.get(ec.sheet, 1)
        actual_col_hdr = str(ws.cell(row=hrow, column=ec.col).value or "").strip()
        hdr_ok = actual_col_hdr == ec.col_heading.strip()
        record(hdr_ok, "col_heading", f"Column heading mismatch: expected {ec.col_heading!r}, got {actual_col_hdr!r}", loc)
        cell_ok = cell_ok and hdr_ok

        if ec.period is not None:
            per_ok = ec.period.lower() in actual_col_hdr.lower()
            record(per_ok, "accounting_period", f"Accounting period {ec.period!r} not in column heading {actual_col_hdr!r}", loc)
            cell_ok = cell_ok and per_ok

        # (c) Exact cell data type (explicitly distinguishes blank vs zero and number vs text!)
        type_ok = actual_type == ec.expected_type
        record(type_ok, "data_type", f"Cell type mismatch: expected {ec.expected_type!r}, got {actual_type!r} (value={val!r})", loc)
        cell_ok = cell_ok and type_ok

        # (d) Exact value, sign, precision, currency, blank-vs-zero, formula
        if ec.expected_type == "blank":
            blank_ok = val is None or (isinstance(val, str) and val == "")
            record(blank_ok, "blank_vs_zero", f"Expected blank cell, got {val!r}", loc)
            cell_ok = cell_ok and blank_ok
        elif ec.expected_type == "number":
            exp_dec = Decimal(ec.expected_value) if ec.expected_value is not None else None
            act_dec = _to_exact_decimal(val) if actual_type == "number" else None
            val_ok = (exp_dec is not None and act_dec is not None and act_dec == exp_dec)
            record(val_ok, "numerical_value", f"Value mismatch: expected {exp_dec}, got {act_dec} (raw={val!r})", loc)
            cell_ok = cell_ok and val_ok

            if ec.expected_sign is not None:
                if act_dec is None:
                    sign_ok = False
                elif ec.expected_sign == "positive":
                    sign_ok = act_dec > 0
                elif ec.expected_sign == "negative":
                    sign_ok = act_dec < 0
                else:
                    sign_ok = act_dec == 0
                record(sign_ok, "sign", f"Sign mismatch: expected {ec.expected_sign}, got value {act_dec}", loc)
                cell_ok = cell_ok and sign_ok

            if ec.expected_currency is not None:
                act_curr = _infer_currency_from_number_format(ws_cell.number_format)
                curr_ok = act_curr == ec.expected_currency
                record(curr_ok, "currency", f"Currency mismatch: expected {ec.expected_currency}, got {act_curr} (fmt={ws_cell.number_format!r})", loc)
                cell_ok = cell_ok and curr_ok

            if ec.expected_precision is not None:
                act_prec = _infer_precision_from_format_and_value(ws_cell.number_format, val)
                prec_ok = act_prec == ec.expected_precision
                record(prec_ok, "precision", f"Precision mismatch: expected {ec.expected_precision} dp, got {act_prec} (fmt={ws_cell.number_format!r})", loc)
                cell_ok = cell_ok and prec_ok
        elif ec.expected_type == "formula":
            exp_f = (ec.expected_formula or ec.expected_value or "").strip().upper()
            act_f = str(val or "").strip().upper()
            f_ok = act_f == exp_f
            record(f_ok, "formula", f"Formula mismatch: expected {exp_f!r}, got {act_f!r}", loc)
            cell_ok = cell_ok and f_ok
        elif ec.expected_type == "date":
            act_iso = val.strftime("%Y-%m-%d") if isinstance(val, (date, datetime)) else str(val or "")
            d_ok = act_iso == (ec.expected_value or "")
            record(d_ok, "date_value", f"Date mismatch: expected {ec.expected_value!r}, got {act_iso!r}", loc)
            cell_ok = cell_ok and d_ok
        else:
            t_ok = str(val or "").strip() == (ec.expected_value or "").strip()
            record(t_ok, "text_value", f"Text mismatch: expected {ec.expected_value!r}, got {val!r}", loc)
            cell_ok = cell_ok and t_ok

        # (e) Exact source evidence attribution in Source_Provenance
        if ec.expected_source_page is not None or ec.expected_source_bbox is not None or ec.expected_file_sha256_prefix is not None:
            pentry = prov_index.get((ec.sheet, cell_ref.upper()))
            has_entry = pentry is not None
            record(has_entry, "provenance_missing", f"No Source_Provenance entry for {loc}", loc)
            cell_ok = cell_ok and has_entry
            if pentry is not None:
                if ec.expected_source_page is not None:
                    pg_ok = pentry["page"] == ec.expected_source_page
                    record(pg_ok, "provenance_page", f"Provenance page mismatch: expected {ec.expected_source_page}, got {pentry['page']}", loc)
                    cell_ok = cell_ok and pg_ok
                if ec.expected_source_bbox is not None:
                    ab = pentry["bbox"]
                    eb = ec.expected_source_bbox
                    b_ok = ab is not None and all(abs(ab[i] - eb[i]) <= bbox_tol for i in range(4))
                    record(b_ok, "provenance_bbox", f"Provenance bbox mismatch: expected {eb}, got {ab}", loc)
                    cell_ok = cell_ok and b_ok
                if ec.expected_file_sha256_prefix is not None:
                    s_ok = pentry["sha"].startswith(ec.expected_file_sha256_prefix)
                    record(s_ok, "provenance_sha", f"Provenance SHA mismatch: expected prefix {ec.expected_file_sha256_prefix}, got {pentry['sha']}", loc)
                    cell_ok = cell_ok and s_ok

        if cell_ok:
            cells_exact += 1

    wb.close()
    total_cells = max(1, len(spec.cells))
    return {
        "strictFidelityScore": round(checks_passed / max(1, checks_total), 6),
        "exactCellMatchRate": round(cells_exact / total_cells, 6),
        "checksPassed": checks_passed,
        "checksTotal": checks_total,
        "failureCount": len(failures),
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# 3. One-to-One Table, Complete Reading-Order, Coordinate & Structure Evaluators
# ---------------------------------------------------------------------------

def evaluate_tables_one_to_one(
    expected: list[ExpectedTableBox],
    predicted: list[ExpectedTableBox],
    *,
    iou_threshold: float = 0.50,
) -> dict[str, Any]:
    """One-to-one spatial + semantic table matching penalizing both missing (FN) and extra (FP) tables and omitted/extra cells."""
    pairs: list[tuple[float, int, int]] = []
    for ei, et in enumerate(expected):
        for pi, pt in enumerate(predicted):
            if et.page_index != pt.page_index:
                continue
            iou = _bbox_iou(et.box, pt.box)
            eh = {h.strip().lower() for h in et.headers if h.strip()}
            ph = {h.strip().lower() for h in pt.headers if h.strip()}
            hdr_jacc = len(eh & ph) / max(1, len(eh | ph)) if (eh or ph) else 1.0
            score = 0.65 * iou + 0.35 * hdr_jacc
            if iou >= iou_threshold:
                pairs.append((score, ei, pi))

    pairs.sort(key=lambda x: x[0], reverse=True)
    used_e: set[int] = set()
    used_p: set[int] = set()
    matched: list[tuple[int, int, float]] = []
    for sc, ei, pi in pairs:
        if ei not in used_e and pi not in used_p:
            used_e.add(ei)
            used_p.add(pi)
            matched.append((ei, pi, sc))

    tp = len(matched)
    fn = len(expected) - tp
    fp = len(predicted) - tp
    precision = tp / max(1, tp + fp) if (tp + fp) > 0 else (1.0 if fn == 0 else 0.0)
    recall = tp / max(1, tp + fn) if (tp + fn) > 0 else (1.0 if fp == 0 else 0.0)
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    # Strict cell-level scoring across ALL expected & predicted cells (penalizing omitted & extra cells!)
    cell_tp = 0
    cell_fn = 0
    cell_fp = 0
    for ei, pi, _ in matched:
        em = expected[ei].matrix
        pm = predicted[pi].matrix
        max_r = max(len(em), len(pm))
        for r in range(max_r):
            er = em[r] if r < len(em) else ()
            pr = pm[r] if r < len(pm) else ()
            max_c = max(len(er), len(pr))
            for c in range(max_c):
                ev = er[c].strip() if c < len(er) else None
                pv = pr[c].strip() if c < len(pr) else None
                if ev is not None and pv is not None:
                    if ev == pv:
                        cell_tp += 1
                    else:
                        cell_fn += 1
                        cell_fp += 1
                elif ev is not None:
                    cell_fn += 1
                elif pv is not None:
                    cell_fp += 1

    # Unmatched expected tables contribute ALL their cells as FN; extra predicted tables as FP!
    for ei, et in enumerate(expected):
        if ei not in used_e:
            cell_fn += sum(len(row) for row in et.matrix)
    for pi, pt in enumerate(predicted):
        if pi not in used_p:
            cell_fp += sum(len(row) for row in pt.matrix)

    cell_prec = cell_tp / max(1, cell_tp + cell_fp) if (cell_tp + cell_fp) > 0 else (1.0 if cell_fn == 0 else 0.0)
    cell_rec = cell_tp / max(1, cell_tp + cell_fn) if (cell_tp + cell_fn) > 0 else (1.0 if cell_fp == 0 else 0.0)
    cell_f1 = (2 * cell_prec * cell_rec / (cell_prec + cell_rec)) if (cell_prec + cell_rec) > 0 else 0.0

    return {
        "tableTp": tp,
        "tableFp": fp,
        "tableFn": fn,
        "tablePrecision": round(precision, 6),
        "tableRecall": round(recall, 6),
        "tableF1": round(f1, 6),
        "cellTp": cell_tp,
        "cellFp": cell_fp,
        "cellFn": cell_fn,
        "cellPrecision": round(cell_prec, 6),
        "cellRecall": round(cell_rec, 6),
        "cellF1": round(cell_f1, 6),
    }


def evaluate_complete_reading_order(expected_blocks: list[str], predicted_blocks: list[str]) -> dict[str, Any]:
    """Evaluate complete reading order using normalized Levenshtein + pairwise Kendall order agreement."""
    exp = [" ".join(b.split()).lower() for b in expected_blocks if b.strip()]
    pred = [" ".join(b.split()).lower() for b in predicted_blocks if b.strip()]
    if not exp and not pred:
        return {"sequenceAccuracy": 1.0, "kendallAgreement": 1.0, "missingBlocks": 0, "extraBlocks": 0}

    # Edit distance over complete block sequence
    n, m = len(exp), len(pred)
    prev = list(range(m + 1))
    for i in range(1, n + 1):
        curr = [i] + [0] * m
        for j in range(1, m + 1):
            cost = 0 if exp[i - 1] == pred[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    edit_dist = prev[m]
    seq_acc = max(0.0, 1.0 - edit_dist / max(n, m, 1))

    # Pairwise order agreement across shared blocks
    pred_pos = {}
    for idx, val in enumerate(pred):
        pred_pos.setdefault(val, []).append(idx)
    matched_positions: list[int] = []
    used_counts: dict[str, int] = {}
    for val in exp:
        c = used_counts.get(val, 0)
        if val in pred_pos and c < len(pred_pos[val]):
            matched_positions.append(pred_pos[val][c])
            used_counts[val] = c + 1

    concordant = 0
    total_pairs = 0
    for i in range(len(matched_positions)):
        for j in range(i + 1, len(matched_positions)):
            total_pairs += 1
            if matched_positions[i] < matched_positions[j]:
                concordant += 1

    exp_total_pairs = n * (n - 1) // 2
    kendall = (concordant / exp_total_pairs) if exp_total_pairs > 0 else (1.0 if len(matched_positions) == n else 0.0)
    missing = max(0, n - len(matched_positions))
    extra = max(0, m - len(matched_positions))
    return {
        "sequenceAccuracy": round(seq_acc, 6),
        "kendallAgreement": round(kendall, 6),
        "missingBlocks": missing,
        "extraBlocks": extra,
    }


def evaluate_all_coordinates(
    expected_boxes: list[tuple[str, tuple[float, float, float, float]]],
    predicted_boxes: list[tuple[str, tuple[float, float, float, float]]],
    *,
    iou_threshold: float = 0.50,
) -> dict[str, Any]:
    """Evaluate every expected coordinate box with IoU, center L1 error, FP, and FN."""
    pred_by_label: dict[str, list[tuple[float, float, float, float]]] = {}
    for lbl, b in predicted_boxes:
        pred_by_label.setdefault(lbl.strip().lower(), []).append(b)

    tp = 0
    fn = 0
    ious: list[float] = []
    center_errs: list[float] = []
    used_pred = 0

    for lbl, eb in expected_boxes:
        cands = pred_by_label.get(lbl.strip().lower(), [])
        best_idx = None
        best_iou = -1.0
        for idx, pb in enumerate(cands):
            sc = _bbox_iou(eb, pb)
            if sc > best_iou:
                best_iou = sc
                best_idx = idx
        if best_idx is not None and best_iou >= iou_threshold:
            pb = cands.pop(best_idx)
            tp += 1
            used_pred += 1
            ious.append(best_iou)
            ecx, ecy = (eb[0] + eb[2]) * 0.5, (eb[1] + eb[3]) * 0.5
            pcx, pcy = (pb[0] + pb[2]) * 0.5, (pb[1] + pb[3]) * 0.5
            center_errs.append(abs(ecx - pcx) + abs(ecy - pcy))
        else:
            fn += 1
            ious.append(0.0)
            center_errs.append(1.0)

    fp = len(predicted_boxes) - used_pred
    prec = tp / max(1, tp + fp) if (tp + fp) > 0 else 1.0
    rec = tp / max(1, tp + fn) if (tp + fn) > 0 else 1.0
    return {
        "coordTp": tp,
        "coordFp": fp,
        "coordFn": fn,
        "coordPrecision": round(prec, 6),
        "coordRecall": round(rec, 6),
        "meanIou": round(sum(ious) / max(1, len(ious)), 6),
        "meanCenterError": round(sum(center_errs) / max(1, len(center_errs)), 6),
    }


def evaluate_document_structure(
    expected_elements: list[tuple[str, str]],  # (element_type, normalized_text)
    predicted_elements: list[tuple[str, str]],
) -> dict[str, Any]:
    """Score complete document structure (element_type + text exact pairs) with separate FP/FN."""
    rem = [(et.lower(), " ".join(tx.split()).lower()) for et, tx in predicted_elements]
    tp = 0
    fn = 0
    for et, tx in expected_elements:
        key = (et.lower(), " ".join(tx.split()).lower())
        if key in rem:
            rem.remove(key)
            tp += 1
        else:
            fn += 1
    fp = len(rem)
    prec = tp / max(1, tp + fp) if (tp + fp) > 0 else (1.0 if fn == 0 else 0.0)
    rec = tp / max(1, tp + fn) if (tp + fn) > 0 else (1.0 if fp == 0 else 0.0)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "structureTp": tp,
        "structureFp": fp,
        "structureFn": fn,
        "structurePrecision": round(prec, 6),
        "structureRecall": round(rec, 6),
        "structureF1": round(f1, 6),
    }


# ---------------------------------------------------------------------------
# 4. Confidence Calibration (ECE), High-Confidence Errors & Abstention Scoring
# ---------------------------------------------------------------------------

def evaluate_confidence_and_abstentions(
    predictions: list[ConfidencePrediction],
    *,
    high_conf_threshold: float = 0.85,
    num_bins: int = 10,
) -> dict[str, Any]:
    """Measure Expected Calibration Error (ECE), incorrect high-confidence results, and abstentions separately.

    Abstentions are NEVER counted as correct extractions!
    """
    total = len(predictions)
    abstained = [p for p in predictions if p.abstained]
    answered = [p for p in predictions if not p.abstained]
    correct = [p for p in answered if p.is_correct]
    wrong = [p for p in answered if not p.is_correct]
    high_conf_errors = [p for p in wrong if p.confidence >= high_conf_threshold]

    # Expected Calibration Error (ECE) over non-abstained predictions
    ece = 0.0
    if answered:
        bins: list[list[ConfidencePrediction]] = [[] for _ in range(num_bins)]
        for p in answered:
            c = max(0.0, min(1.0, p.confidence))
            b_idx = min(num_bins - 1, int(c * num_bins))
            bins[b_idx].append(p)
        for b in bins:
            if not b:
                continue
            avg_conf = sum(x.confidence for x in b) / len(b)
            avg_acc = sum(1.0 for x in b if x.is_correct) / len(b)
            ece += (len(b) / len(answered)) * abs(avg_conf - avg_acc)

    return {
        "totalItems": total,
        "answeredCount": len(answered),
        "correctCount": len(correct),
        "wrongCount": len(wrong),
        "abstentionCount": len(abstained),
        "abstentionRate": round(len(abstained) / max(1, total), 6),
        "overallAccuracy": round(len(correct) / max(1, total), 6),  # Abstentions NOT counted as correct!
        "selectiveAccuracy": round(len(correct) / max(1, len(answered)), 6) if answered else 0.0,
        "highConfidenceErrorCount": len(high_conf_errors),
        "highConfidenceErrorRate": round(len(high_conf_errors) / max(1, len(answered)), 6) if answered else 0.0,
        "expectedCalibrationError": round(ece, 6),
    }
