"""Milestone 61 (DI-004): True Cell-Level Table Reconstruction Evaluation Framework.

Replaces dimension-only table checks with rigorous cell-by-cell verification across:
  - Table detection precision & recall
  - Cell precision & recall (exact row, col, header, data type, exact Decimal value, sign)
  - Row reconstruction accuracy & Column reconstruction accuracy
  - Merged-cell (rowSpan/colSpan) accuracy
  - Subtotal / grand-total row-role relationship accuracy
  - Source page & SourceRef evidence attribution accuracy
  - Explicit detection of tables with matching dimensions yet wrong cell contents!
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .tables import ExtractedTable


def _parse_dec_or_none(raw: str) -> Decimal | None:
    s = (raw or "").strip().replace("\u2212", "-")
    if not s or re.fullmatch(r"[\-–—]+", s):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    s = s.lstrip("$€£").rstrip("%").strip()
    if s.startswith("-"):
        neg = True
        s = s[1:].strip()
    elif s.endswith("-"):
        neg = True
        s = s[:-1].strip()
    s = s.lstrip("$€£").replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        return None
    try:
        v = Decimal(s)
        return -v if (neg and v != 0) else v
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class ExpectedTableCell:
    row: int
    col: int
    text: str
    is_header: bool = False
    expected_data_type: str | None = None
    expected_decimal: Decimal | None = None
    expected_page_index: int = 0
    row_span: int = 1
    col_span: int = 1
    expected_row_role: str | None = None
    expected_period: str | None = None


@dataclass(frozen=True)
class ExpectedTableSpec:
    doc_id: str
    table_index: int
    expected_rows: int
    expected_cols: int
    cells: tuple[ExpectedTableCell, ...]
    expected_page_index: int = 0


@dataclass
class CellLevelTableEvaluationReport:
    expected_tables: int = 0
    detected_tables: int = 0
    matched_tables: int = 0
    dimension_only_matches_with_wrong_content: int = 0
    total_expected_cells: int = 0
    total_extracted_cells: int = 0
    exact_cell_matches: int = 0
    monetary_expected: int = 0
    monetary_exact_matches: int = 0
    monetary_sign_matches: int = 0
    header_expected: int = 0
    header_matches: int = 0
    merge_expected: int = 0
    merge_matches: int = 0
    subtotal_expected: int = 0
    subtotal_matches: int = 0
    evidence_expected: int = 0
    evidence_matches: int = 0
    rows_expected: int = 0
    rows_exact_matches: int = 0
    cols_expected: int = 0
    cols_exact_matches: int = 0
    failures: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        t_exp = max(1, self.expected_tables)
        t_det = max(1, self.detected_tables)
        c_exp = max(1, self.total_expected_cells)
        c_ext = max(1, self.total_extracted_cells)
        return {
            "expectedTables": self.expected_tables,
            "detectedTables": self.detected_tables,
            "matchedTables": self.matched_tables,
            "tablePrecision": round(self.matched_tables / t_det, 5) if self.detected_tables else 0.0,
            "tableRecall": round(self.matched_tables / t_exp, 5) if self.expected_tables else 0.0,
            "dimensionOnlyMatchesWithWrongContent": self.dimension_only_matches_with_wrong_content,
            "totalExpectedCells": self.total_expected_cells,
            "totalExtractedCells": self.total_extracted_cells,
            "exactCellMatches": self.exact_cell_matches,
            "cellPrecision": round(self.exact_cell_matches / c_ext, 5) if self.total_extracted_cells else 0.0,
            "cellRecall": round(self.exact_cell_matches / c_exp, 5) if self.total_expected_cells else 0.0,
            "rowReconstructionAccuracy": round(self.rows_exact_matches / max(1, self.rows_expected), 5),
            "colReconstructionAccuracy": round(self.cols_exact_matches / max(1, self.cols_expected), 5),
            "monetaryExpected": self.monetary_expected,
            "monetaryAmountAccuracy": round(self.monetary_exact_matches / max(1, self.monetary_expected), 5) if self.monetary_expected else 1.0,
            "monetarySignAccuracy": round(self.monetary_sign_matches / max(1, self.monetary_expected), 5) if self.monetary_expected else 1.0,
            "headerAccuracy": round(self.header_matches / max(1, self.header_expected), 5) if self.header_expected else 1.0,
            "mergedCellAccuracy": round(self.merge_matches / max(1, self.merge_expected), 5) if self.merge_expected else 1.0,
            "subtotalRoleAccuracy": round(self.subtotal_matches / max(1, self.subtotal_expected), 5) if self.subtotal_expected else 1.0,
            "evidenceAttributionAccuracy": round(self.evidence_matches / max(1, self.evidence_expected), 5) if self.evidence_expected else 1.0,
            "failureCount": len(self.failures),
            "sampleFailures": self.failures[:25],
        }


def evaluate_extracted_table_strict(
    report: CellLevelTableEvaluationReport,
    spec: ExpectedTableSpec,
    extracted_tables: list[ExtractedTable],
) -> bool:
    """Strictly evaluate an extracted table at the cell, value, sign, merge, role, and SourceRef level."""
    report.expected_tables += 1
    report.detected_tables += len(extracted_tables)
    report.total_expected_cells += len(spec.cells)
    report.rows_expected += spec.expected_rows
    report.cols_expected += spec.expected_cols

    if spec.table_index >= len(extracted_tables):
        report.failures.append({
            "docId": spec.doc_id,
            "reason": "missing_table",
            "expectedDims": f"{spec.expected_rows}x{spec.expected_cols}",
        })
        return False

    tbl = extracted_tables[spec.table_index]
    report.total_extracted_cells += len(tbl.cells)
    dims_ok = (tbl.row_count == spec.expected_rows) and (tbl.col_count == spec.expected_cols)

    all_cells_ok = True
    row_ok_map: dict[int, bool] = {r: True for r in range(spec.expected_rows)}
    col_ok_map: dict[int, bool] = {c: True for c in range(spec.expected_cols)}

    for exp in spec.cells:
        got = tbl.cell_at(exp.row, exp.col)
        if exp.is_header:
            report.header_expected += 1
        if exp.row_span > 1 or exp.col_span > 1:
            report.merge_expected += 1
        if exp.expected_row_role in ("subtotal", "grand_total"):
            report.subtotal_expected += 1
        if exp.expected_decimal is not None:
            report.monetary_expected += 1
        if exp.text.strip():
            report.evidence_expected += 1

        if got is None:
            all_cells_ok = False
            row_ok_map[exp.row] = False
            col_ok_map[exp.col] = False
            report.failures.append({
                "docId": spec.doc_id,
                "cell": f"R{exp.row}C{exp.col}",
                "expected": exp.text,
                "got": None,
                "reason": "missing_cell",
            })
            continue

        # Check SourceRef evidence attribution
        if exp.text.strip():
            sr = got.source_ref
            if (
                sr is not None
                and sr.page_index == exp.expected_page_index
                and sr.box.width > 0
                and sr.box.height > 0
                and bool(sr.file_sha256)
            ):
                report.evidence_matches += 1

        if exp.is_header and got.is_header:
            report.header_matches += 1
        if (exp.row_span > 1 or exp.col_span > 1) and got.row_span == exp.row_span and got.col_span == exp.col_span:
            report.merge_matches += 1
        if exp.expected_row_role in ("subtotal", "grand_total") and got.row_role == exp.expected_row_role:
            report.subtotal_matches += 1

        # Exact text or exact Decimal value verification
        cell_val_ok = False
        if exp.expected_decimal is not None:
            got_dec = _parse_dec_or_none(got.text)
            if got_dec is not None and got_dec == exp.expected_decimal:
                report.monetary_exact_matches += 1
                report.monetary_sign_matches += 1
                cell_val_ok = True
            elif got_dec is not None and ((got_dec < 0) == (exp.expected_decimal < 0)):
                report.monetary_sign_matches += 1
        else:
            exp_clean = " ".join(exp.text.split())
            got_clean = " ".join(got.text.split())
            # Allow accounting dash equivalence (—, –, -, ?)
            if re.fullmatch(r"[—–\-?]+", exp_clean) and re.fullmatch(r"[—–\-?]*", got_clean):
                cell_val_ok = True
            else:
                cell_val_ok = (got_clean == exp_clean)

        dtype_ok = (exp.expected_data_type is None) or (got.data_type == exp.expected_data_type)
        if cell_val_ok and dtype_ok:
            report.exact_cell_matches += 1
        else:
            all_cells_ok = False
            row_ok_map[exp.row] = False
            col_ok_map[exp.col] = False
            report.failures.append({
                "docId": spec.doc_id,
                "cell": f"R{exp.row}C{exp.col}",
                "expected": exp.text,
                "got": got.text,
                "expectedType": exp.expected_data_type,
                "gotType": got.data_type,
                "reason": "cell_content_mismatch",
            })

    report.rows_exact_matches += sum(1 for v in row_ok_map.values() if v)
    report.cols_exact_matches += sum(1 for v in col_ok_map.values() if v)

    if dims_ok and all_cells_ok:
        report.matched_tables += 1
        return True
    if dims_ok and not all_cells_ok:
        report.dimension_only_matches_with_wrong_content += 1
    return False
