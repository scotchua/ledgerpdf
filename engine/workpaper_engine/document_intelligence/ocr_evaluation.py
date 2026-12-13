"""Milestone 54 (DI-008): Independent Financial-Amount-Level OCR Evaluation Framework.

Replaces inadequate keyword-substring OCR checks ('Audit', 'Balance', '$') with
strict ground-truth financial recognition scoring across all 20 required metrics:
  - Exact amount recognition & explicitly permitted normalized amount recognition
  - Character Error Rate (CER), Word Error Rate (WER), Digit Error Rate (DER)
  - Sign accuracy, decimal placement, thousands separators, currency, parentheses
  - Row/column/page/bounding-box IoU association
  - False-positive amounts, missing amounts, duplicate amounts
  - Confidence calibration (ECE), incorrect high-confidence recognitions, abstentions
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .ir import BBox

_AMOUNT_EXTRACT_RE = re.compile(
    r"(?:\(\s*[$€£]?\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?\s*\)"
    r"|[$€£]?\s*[-−]?\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?\s*-?"
    r"|[$€£]?\s*[-−]?\s*\d+\.\d+)"
)


def _levenshtein(a: str | list[str], b: str | list[str]) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def normalize_financial_token(raw: str) -> dict[str, Any]:
    """Explicitly permitted formatting normalization for financial OCR comparison.

    Normalizes only whitespace, Unicode minus (\u2212 -> -), accounting parentheses
    and trailing minus into an exact signed Decimal while recording raw formatting
    traits (currency, thousands separators, parentheses, decimal places) separately.
    """
    s = (raw or "").strip()
    has_parens = s.startswith("(") and s.endswith(")")
    has_trailing_minus = s.endswith("-") and not has_parens
    has_leading_minus = bool(re.match(r"^[$€£]?\s*[-−]", s))
    currency = ""
    for sym in ("$", "€", "£"):
        if sym in s:
            currency = sym
            break
    has_thousands = "," in s
    has_decimal = "." in s

    work = s.replace("\u2212", "-").replace(" ", "")
    negative = False
    if work.startswith("(") and work.endswith(")"):
        negative = True
        work = work[1:-1]
    if work.startswith(("$", "€", "£")):
        work = work[1:]
    if work.startswith("-"):
        negative = True
        work = work[1:]
    elif work.endswith("-"):
        negative = True
        work = work[:-1]
    if work.startswith(("$", "€", "£")):
        work = work[1:]
    digits_clean = work.replace(",", "")
    dec: Decimal | None = None
    decimal_places = 0
    try:
        dec = Decimal(digits_clean)
        if negative and dec != 0:
            dec = -dec
        if "." in digits_clean:
            decimal_places = len(digits_clean.split(".", 1)[1])
    except InvalidOperation:
        dec = None

    return {
        "raw": s,
        "decimal": dec,
        "negative": bool(dec is not None and dec < 0),
        "currency": currency,
        "hasThousands": has_thousands,
        "hasDecimal": has_decimal,
        "decimalPlaces": decimal_places,
        "hasParens": has_parens,
        "hasLeadingMinus": has_leading_minus,
        "hasTrailingMinus": has_trailing_minus,
        "digitsOnly": re.sub(r"\D", "", s),
    }


@dataclass(frozen=True)
class ExpectedOcrAmount:
    raw: str
    value: Decimal
    page_index: int = 0
    row_index: int | None = None
    col_index: int | None = None
    box: BBox | None = None
    currency: str = "$"
    expect_parens: bool = False
    expect_thousands: bool = False
    expect_decimal_places: int = 2


@dataclass(frozen=True)
class RecognizedOcrAmount:
    raw: str
    confidence: float  # 0..100
    page_index: int = 0
    row_index: int | None = None
    col_index: int | None = None
    box: BBox | None = None
    abstained: bool = False


def extract_recognized_amounts_from_ocr_page(page_result: Any) -> list[RecognizedOcrAmount]:
    """Extract recognized financial amount tokens directly from OcrPageResult words."""
    out: list[RecognizedOcrAmount] = []
    words = getattr(page_result, "words", []) or []
    p_idx = int(getattr(page_result, "page_index", 0))
    for w in words:
        txt = (getattr(w, "text", "") or "").strip()
        if not any(ch.isdigit() for ch in txt):
            continue
        # Only treat tokens that look like financial amounts (currency, decimal, comma, parens, or >=3 digits)
        if not (
            any(ch in txt for ch in ("$", "€", "£", ".", ",", "(", ")"))
            or re.fullmatch(r"[-−]?\d{3,}-?", txt)
        ):
            continue
        # Skip obvious '#123' confirmation IDs or 4-digit bare years like 2025 unless currency/decimal present
        if txt.startswith("#"):
            continue
        if re.fullmatch(r"(19|20)\d{2}", txt):
            continue
        norm = normalize_financial_token(txt)
        if norm["decimal"] is None:
            continue
        conf = float(getattr(w, "confidence", 0.0))
        susp = bool(getattr(w, "suspicious", False))
        out.append(
            RecognizedOcrAmount(
                raw=txt,
                confidence=conf,
                page_index=p_idx,
                row_index=getattr(w, "line_num", None),
                box=getattr(w, "box", None),
                abstained=susp or conf < 72.0,
            )
        )
    return out


def _bbox_iou(a: BBox | None, b: BBox | None) -> float | None:
    if a is None or b is None:
        return None
    ix0, iy0 = max(a.x0, b.x0), max(a.y0, b.y0)
    ix1, iy1 = min(a.x1, b.x1), min(a.y1, b.y1)
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    union = max(1e-9, a.width * a.height + b.width * b.height - inter)
    return inter / union


@dataclass
class FinancialOcrEvaluationReport:
    total_expected_amounts: int = 0
    total_recognized_amounts: int = 0
    exact_amount_matches: int = 0
    normalized_amount_matches: int = 0
    sign_matches: int = 0
    decimal_placement_matches: int = 0
    thousands_separator_matches: int = 0
    currency_matches: int = 0
    parens_expected_count: int = 0
    parens_matches: int = 0
    page_matches: int = 0
    row_expected_count: int = 0
    row_matches: int = 0
    col_expected_count: int = 0
    col_matches: int = 0
    bbox_expected_count: int = 0
    bbox_iou_sum: float = 0.0
    missing_amounts: int = 0
    false_positive_amounts: int = 0
    duplicate_amounts: int = 0
    accepted_count: int = 0
    accepted_correct_count: int = 0
    abstained_count: int = 0
    high_conf_count: int = 0
    high_conf_incorrect_count: int = 0
    char_edits: int = 0
    char_total: int = 0
    word_edits: int = 0
    word_total: int = 0
    digit_edits: int = 0
    digit_total: int = 0
    calibration_pairs: list[tuple[float, int]] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)

    def _ece(self, bins: int = 10) -> float:
        if not self.calibration_pairs:
            return 0.0
        n = len(self.calibration_pairs)
        ece = 0.0
        for b in range(bins):
            lo, hi = b / bins, (b + 1) / bins
            bucket = [p for p in self.calibration_pairs if (lo <= p[0] < hi) or (b == bins - 1 and p[0] == 1.0)]
            if not bucket:
                continue
            avg_c = sum(p[0] for p in bucket) / len(bucket)
            avg_acc = sum(p[1] for p in bucket) / len(bucket)
            ece += (len(bucket) / n) * abs(avg_c - avg_acc)
        return round(ece, 5)

    def to_dict(self) -> dict[str, Any]:
        exp_n = max(1, self.total_expected_amounts)
        rec_n = max(1, self.total_recognized_amounts)
        acc_n = max(1, self.accepted_count)
        precision = self.normalized_amount_matches / rec_n if self.total_recognized_amounts else 0.0
        recall = self.normalized_amount_matches / exp_n if self.total_expected_amounts else 0.0
        return {
            "totalExpectedAmounts": self.total_expected_amounts,
            "totalRecognizedAmounts": self.total_recognized_amounts,
            "exactAmountMatches": self.exact_amount_matches,
            "exactAmountAccuracy": round(self.exact_amount_matches / exp_n, 5),
            "normalizedAmountMatches": self.normalized_amount_matches,
            "normalizedAmountAccuracy": round(self.normalized_amount_matches / exp_n, 5),
            "precision": round(precision, 5),
            "recall": round(recall, 5),
            "coverage": round(self.accepted_count / exp_n, 5),
            "acceptedPrecision": round(self.accepted_correct_count / acc_n, 5) if self.accepted_count else 1.0,
            "abstentionCount": self.abstained_count,
            "abstentionRate": round(self.abstained_count / exp_n, 5),
            "cer": round(self.char_edits / max(1, self.char_total), 5),
            "wer": round(self.word_edits / max(1, self.word_total), 5),
            "der": round(self.digit_edits / max(1, self.digit_total), 5),
            "signAccuracy": round(self.sign_matches / exp_n, 5),
            "decimalPlacementAccuracy": round(self.decimal_placement_matches / exp_n, 5),
            "thousandsSeparatorAccuracy": round(self.thousands_separator_matches / exp_n, 5),
            "currencyAccuracy": round(self.currency_matches / exp_n, 5),
            "accountingParensAccuracy": round(self.parens_matches / max(1, self.parens_expected_count), 5) if self.parens_expected_count else 1.0,
            "pageAssociationAccuracy": round(self.page_matches / exp_n, 5),
            "rowAssociationAccuracy": round(self.row_matches / max(1, self.row_expected_count), 5) if self.row_expected_count else None,
            "colAssociationAccuracy": round(self.col_matches / max(1, self.col_expected_count), 5) if self.col_expected_count else None,
            "meanBboxIoU": round(self.bbox_iou_sum / max(1, self.bbox_expected_count), 5) if self.bbox_expected_count else None,
            "missingAmounts": self.missing_amounts,
            "falsePositiveAmounts": self.false_positive_amounts,
            "duplicateAmounts": self.duplicate_amounts,
            "highConfidenceCount": self.high_conf_count,
            "highConfidenceIncorrectCount": self.high_conf_incorrect_count,
            "highConfidenceErrorRate": round(self.high_conf_incorrect_count / max(1, self.high_conf_count), 5) if self.high_conf_count else 0.0,
            "ece": self._ece(),
            "failureCount": len(self.failures),
            "sampleFailures": self.failures[:25],
        }


def evaluate_financial_ocr_document(
    report: FinancialOcrEvaluationReport,
    *,
    doc_id: str,
    expected_text: str,
    recognized_text: str,
    expected_amounts: list[ExpectedOcrAmount],
    recognized_amounts: list[RecognizedOcrAmount],
    high_conf_threshold: float = 85.0,
) -> None:
    """Strictly evaluate one document's OCR output against independent financial ground truth."""
    exp_clean = " ".join(expected_text.split())
    rec_clean = " ".join(recognized_text.split())
    report.char_edits += _levenshtein(exp_clean, rec_clean)
    report.char_total += max(1, len(exp_clean))
    report.word_edits += _levenshtein(exp_clean.split(), rec_clean.split())
    report.word_total += max(1, len(exp_clean.split()))

    report.total_expected_amounts += len(expected_amounts)
    report.total_recognized_amounts += len(recognized_amounts)

    used_rec: set[int] = set()
    rec_norms = [normalize_financial_token(r.raw) for r in recognized_amounts]

    for exp in expected_amounts:
        exp_norm = normalize_financial_token(exp.raw)
        if exp.expect_parens:
            report.parens_expected_count += 1
        if exp.row_index is not None:
            report.row_expected_count += 1
        if exp.col_index is not None:
            report.col_expected_count += 1
        if exp.box is not None:
            report.bbox_expected_count += 1

        # Find best matching unused recognized amount (prefer exact value on same page, else closest digits)
        best_idx: int | None = None
        best_rank: tuple[int, int, int] = (999, 999, 999)
        for ri, (r, rn) in enumerate(zip(recognized_amounts, rec_norms)):
            if ri in used_rec:
                continue
            same_page = 0 if r.page_index == exp.page_index else 1
            exact_val = 0 if (rn["decimal"] is not None and rn["decimal"] == exp.value) else 1
            d_dist = _levenshtein(exp_norm["digitsOnly"], rn["digitsOnly"])
            rank = (same_page, exact_val, d_dist)
            if rank < best_rank:
                best_rank = rank
                best_idx = ri

        if best_idx is None:
            report.missing_amounts += 1
            report.digit_edits += len(exp_norm["digitsOnly"])
            report.digit_total += max(1, len(exp_norm["digitsOnly"]))
            report.failures.append({"docId": doc_id, "expected": exp.raw, "recognized": None, "reason": "missing_amount"})
            continue

        used_rec.add(best_idx)
        rec = recognized_amounts[best_idx]
        rn = rec_norms[best_idx]

        d_err = _levenshtein(exp_norm["digitsOnly"], rn["digitsOnly"])
        report.digit_edits += d_err
        report.digit_total += max(1, len(exp_norm["digitsOnly"]))

        exact_ok = rec.raw.strip() == exp.raw.strip()
        norm_ok = rn["decimal"] is not None and rn["decimal"] == exp.value
        if exact_ok:
            report.exact_amount_matches += 1
        if norm_ok:
            report.normalized_amount_matches += 1
        else:
            report.failures.append({
                "docId": doc_id,
                "expected": exp.raw,
                "recognized": rec.raw,
                "confidence": rec.confidence,
                "abstained": rec.abstained,
                "reason": "value_mismatch",
            })

        if rn["negative"] == (exp.value < 0):
            report.sign_matches += 1
        if rn["decimalPlaces"] == exp.expect_decimal_places and (rn["hasDecimal"] == (exp.expect_decimal_places > 0)):
            report.decimal_placement_matches += 1
        if (not exp.expect_thousands) or rn["hasThousands"]:
            report.thousands_separator_matches += 1
        if (not exp.currency) or (rn["currency"] == exp.currency):
            report.currency_matches += 1
        if exp.expect_parens and rn["hasParens"]:
            report.parens_matches += 1
        if rec.page_index == exp.page_index:
            report.page_matches += 1
        if exp.row_index is not None and rec.row_index == exp.row_index:
            report.row_matches += 1
        if exp.col_index is not None and rec.col_index == exp.col_index:
            report.col_matches += 1
        iou = _bbox_iou(exp.box, rec.box)
        if iou is not None:
            report.bbox_iou_sum += iou

        conf01 = max(0.0, min(1.0, rec.confidence / 100.0))
        report.calibration_pairs.append((conf01, 1 if norm_ok else 0))

        if rec.abstained:
            report.abstained_count += 1
        else:
            report.accepted_count += 1
            if norm_ok:
                report.accepted_correct_count += 1

        if rec.confidence >= high_conf_threshold and not rec.abstained:
            report.high_conf_count += 1
            if not norm_ok:
                report.high_conf_incorrect_count += 1

    # Remaining unmatched recognized amounts are false positives or duplicates
    expected_vals = {e.value for e in expected_amounts}
    for ri, (r, rn) in enumerate(zip(recognized_amounts, rec_norms)):
        if ri in used_rec:
            continue
        if rn["decimal"] is not None and rn["decimal"] in expected_vals:
            report.duplicate_amounts += 1
        else:
            report.false_positive_amounts += 1
