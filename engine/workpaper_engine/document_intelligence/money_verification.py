"""Exact money verification for reopened Excel workbooks (independent of the exporter).

Used by end-to-end evaluations to check a product-exported, independently reopened workbook
against independently established source records.

Rules:
- Exact `Decimal` equality only. No cent tolerance, no rounding, no `f"{x:.2f}"` coercion:
  a value one cent off fails, and legitimate sub-cent precision (e.g. `0.0025`) is preserved.
- Positional: every expected row must appear in its intended worksheet row with the exact
  label and every expected value. Extra, duplicated, swapped or missing rows fail.
- Text in a value cell is never accepted as a number.
- Labels are compared exactly by default. Callers verifying OCR output from a scanned source
  may opt in to `scanned_labels=True`, which additionally accepts a row label that differs from
  the expected label by letter case alone, but only when no other expected label is a case-only
  variant of it (rows distinguished by case alone stay strict). Every case-only acceptance is
  counted separately and recorded for audit. Headers and amounts are always exact.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import math
from typing import Any, Sequence

from .export_excel import sanitize_excel_text

LABEL_COMPARISON_STRICT = "strict"
LABEL_COMPARISON_SCANNED_CASE = "scanned_case_only"


def exact_cell_decimal(value: Any) -> Decimal | None:
    """Return the exact Decimal stored in a numeric Excel cell, or None for non-numeric cells.

    Floats are converted through `repr` (the shortest string that round-trips to the same
    binary value), so `15663.23` stays `15663.23` and `0.0025` stays `0.0025`, with no rounding.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return Decimal(repr(value))
    return None


def parse_exact_decimal_text(text: Any) -> Decimal | None:
    """Parse a plain Decimal string written by the exporter (e.g. Reconciliation sheet amounts)."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


@dataclass(frozen=True)
class ExpectedScheduleRow:
    label: str
    values: tuple[Decimal, ...]


@dataclass
class ScheduleVerification:
    expected_cells: int = 0
    verified_cells: int = 0
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    # Opt-in scanned-label audit trail. Stays at defaults under strict comparison.
    label_comparison: str = LABEL_COMPARISON_STRICT
    case_only_label_cells: int = 0
    case_only_label_differences: list[dict[str, Any]] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.mismatches and self.verified_cells == self.expected_cells

    @property
    def exact_verified_cells(self) -> int:
        """Verified cells that matched exactly (excludes labels accepted on case alone)."""
        return self.verified_cells - self.case_only_label_cells

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "expectedCells": self.expected_cells,
            "verifiedCells": self.verified_cells,
            "passed": self.passed,
            "mismatches": list(self.mismatches),
        }
        # Strict output is unchanged; the audit keys appear only when the caller opted in.
        if self.label_comparison != LABEL_COMPARISON_STRICT:
            out["labelComparison"] = self.label_comparison
            out["exactVerifiedCells"] = self.exact_verified_cells
            out["caseOnlyLabelCells"] = self.case_only_label_cells
            out["caseOnlyLabelDifferences"] = list(self.case_only_label_differences)
        return out


def _cell_is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _label_matches(observed: Any, expected: str) -> bool:
    if not isinstance(observed, str):
        return False
    obs = observed.strip()
    exp = expected.strip()
    return obs == exp or obs == sanitize_excel_text(exp)


def _differs_by_case_only(a: str, b: str) -> bool:
    """True when `a` and `b` are not identical but every character pair is equal or a pure case swap.

    Character-by-character and length-preserving: spacing, punctuation, digits, accents and
    multi-character folds (e.g. `ß` vs `SS`) are meaningful differences, not case.
    """
    if a == b or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x == y:
            continue
        if not (x.isalpha() and y.isalpha()):
            return False
        if x.lower() != y and x.upper() != y:
            return False
    return True


def _case_only_label_match(observed: Any, expected: str) -> bool:
    if not isinstance(observed, str):
        return False
    obs = observed.strip()
    exp = expected.strip()
    return _differs_by_case_only(obs, exp) or _differs_by_case_only(obs, sanitize_excel_text(exp))


def _case_ambiguous_rows(expected_rows: Sequence[ExpectedScheduleRow]) -> set[int]:
    """Indexes of expected rows whose label has a case-only twin among the other expected labels."""
    labels = [r.label.strip() for r in expected_rows]
    ambiguous: set[int] = set()
    for i, li in enumerate(labels):
        for j in range(i + 1, len(labels)):
            if _differs_by_case_only(li, labels[j]):
                ambiguous.add(i)
                ambiguous.add(j)
    return ambiguous


def verify_reopened_schedule(
    ws: Any,
    expected_rows: Sequence[ExpectedScheduleRow],
    *,
    first_row: int,
    label_col: int = 1,
    expected_header: Sequence[str] | None = None,
    header_row: int | None = None,
    scanned_labels: bool = False,
) -> ScheduleVerification:
    """Verify a reopened worksheet holds exactly `expected_rows` starting at `first_row`.

    - Each expected row must sit in worksheet row `first_row + i` (intended row) with the exact
      label in `label_col` and each expected value as an exact Decimal in the following columns.
    - Any non-empty cell to the right of the expected columns in those rows fails (`unexpected_cell`).
    - Any non-empty row after the last expected row fails (`extra_row`), which also catches
      duplicated rows. Rows above `first_row` (other than `header_row`) must be empty.
    - `expected_header`, when given, must match `header_row` exactly. When only `header_row` is
      given, that row is allowed but must not hold any numeric cell (a swallowed data row would).
    - `scanned_labels` (opt-in, default off): for OCR output of a scanned source, a row label that
      differs from its expected label by letter case alone is accepted, unless another expected
      label is a case-only variant of it. Each acceptance is counted in `case_only_label_cells`
      and recorded in `case_only_label_differences`. Headers and amounts remain exact.
    """
    result = ScheduleVerification()
    if scanned_labels:
        result.label_comparison = LABEL_COMPARISON_SCANNED_CASE
    case_ambiguous = _case_ambiguous_rows(expected_rows) if scanned_labels else set()
    width = 1 + max((len(r.values) for r in expected_rows), default=0)
    if expected_header is not None:
        width = max(width, len(expected_header))
    max_row = int(getattr(ws, "max_row", 0) or 0)
    max_col = int(getattr(ws, "max_column", 0) or 0)
    h_row: int | None = header_row
    if h_row is None and expected_header is not None:
        h_row = first_row - 1

    def _val(r: int, c: int) -> Any:
        return ws.cell(row=r, column=c).value

    if expected_header is not None and h_row is not None:
        for offset, exp_h in enumerate(expected_header):
            result.expected_cells += 1
            obs = _val(h_row, label_col + offset)
            if isinstance(obs, str) and obs.strip() == exp_h.strip():
                result.verified_cells += 1
            else:
                result.mismatches.append({"kind": "header_mismatch", "row": h_row, "col": label_col + offset, "expected": exp_h, "observed": obs})
    elif h_row is not None:
        for c in range(1, max(max_col, label_col + width - 1) + 1):
            hv = _val(h_row, c)
            if exact_cell_decimal(hv) is not None:
                result.mismatches.append({"kind": "numeric_in_header_row", "row": h_row, "col": c, "observed": hv})

    # Nothing may sit above the intended data rows except the declared header row.
    for r in range(1, first_row):
        if h_row is not None and r == h_row:
            continue
        for c in range(1, max(max_col, label_col + width - 1) + 1):
            if not _cell_is_empty(_val(r, c)):
                result.mismatches.append({"kind": "unexpected_leading_row", "row": r, "col": c, "observed": _val(r, c)})
                break

    for i, exp in enumerate(expected_rows):
        r = first_row + i
        result.expected_cells += 1 + len(exp.values)
        obs_lbl = _val(r, label_col)
        if _label_matches(obs_lbl, exp.label):
            result.verified_cells += 1
        elif scanned_labels and i not in case_ambiguous and _case_only_label_match(obs_lbl, exp.label):
            result.verified_cells += 1
            result.case_only_label_cells += 1
            result.case_only_label_differences.append({
                "kind": "label_case_only",
                "row": r,
                "col": label_col,
                "expected": exp.label,
                "observed": obs_lbl,
            })
        else:
            result.mismatches.append({"kind": "label_mismatch", "row": r, "col": label_col, "expected": exp.label, "observed": obs_lbl})
        for j, exp_v in enumerate(exp.values):
            c = label_col + 1 + j
            raw = _val(r, c)
            obs_d = exact_cell_decimal(raw)
            if obs_d is not None and obs_d == exp_v:
                result.verified_cells += 1
            else:
                result.mismatches.append({
                    "kind": "non_numeric_value" if obs_d is None else "value_mismatch",
                    "row": r,
                    "col": c,
                    "expected": str(exp_v),
                    "observed": raw if obs_d is None else str(obs_d),
                })
        for c in range(label_col + 1 + len(exp.values), max(max_col, label_col + width - 1) + 1):
            if not _cell_is_empty(_val(r, c)):
                result.mismatches.append({"kind": "unexpected_cell", "row": r, "col": c, "observed": _val(r, c)})

    last_expected = first_row + len(expected_rows) - 1
    for r in range(last_expected + 1, max_row + 1):
        row_vals = [_val(r, c) for c in range(1, max(max_col, label_col + width - 1) + 1)]
        if any(not _cell_is_empty(v) for v in row_vals):
            result.mismatches.append({"kind": "extra_row", "row": r, "observed": [v for v in row_vals if not _cell_is_empty(v)]})
    return result


def read_reconciliation_findings(wb: Any, sheet_name: str = "Reconciliation") -> list[dict[str, Any]] | None:
    """Read the exporter's Reconciliation sheet from a reopened workbook (None when absent).

    Expected/Observed/Difference are parsed as exact Decimals from the text the exporter wrote.
    """
    if sheet_name not in getattr(wb, "sheetnames", []):
        return None
    ws = wb[sheet_name]
    headers = [str(ws.cell(row=1, column=c).value or "").strip() for c in range(1, int(ws.max_column or 0) + 1)]
    col = {h: i + 1 for i, h in enumerate(headers) if h}
    findings: list[dict[str, Any]] = []
    for r in range(2, int(ws.max_row or 0) + 1):
        vals = {h: ws.cell(row=r, column=c).value for h, c in col.items()}
        if all(_cell_is_empty(v) for v in vals.values()):
            continue
        findings.append({
            "document": vals.get("Document"),
            "checkType": vals.get("Check Type"),
            "severity": vals.get("Severity"),
            "status": vals.get("Status"),
            "tableId": vals.get("Table ID"),
            "expected": parse_exact_decimal_text(vals.get("Expected")),
            "observed": parse_exact_decimal_text(vals.get("Observed")),
            "difference": parse_exact_decimal_text(vals.get("Difference")),
            "summary": vals.get("Summary"),
        })
    return findings
