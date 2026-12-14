"""Milestone 56: Financial OCR Recognition Specialist.

Handles difficult accounting and financial OCR tokens:
  - Dollar/currency amounts, credits/debits (DR/CR), parentheses, trailing negative
    signs, Unicode minus signs, accounting dashes, percentages, interest rates,
    share quantities, fractional shares, sub-cent precision, dates, account IDs,
    currency codes, tax box values, and comparative periods.
  - Detects confusable OCR substitutions: 0/O, 1/I/l, 2/Z, 5/S, 6/G, 8/B, 9/g,
    3/8, 4/9, 7/1, and decimal-point vs comma confusions.
  - Uses arithmetic reconciliation ONLY to flag suspicious tokens and rank
    candidate alternatives for human review — NEVER silently mutates a recognized
    number to make financial statements balance!
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .ir import SourceRef

LETTER_TO_DIGIT_CONFUSABLES: dict[str, str] = {
    "O": "0",
    "o": "0",
    "I": "1",
    "l": "1",
    "|": "1",
    "Z": "2",
    "z": "2",
    "S": "5",
    "s": "5",
    "G": "6",
    "B": "8",
    "g": "9",
    "q": "9",
}

DIGIT_CONFUSABLE_NEIGHBORS: dict[str, tuple[str, ...]] = {
    "0": ("8", "6", "9"),
    "1": ("7", "4"),
    "2": ("9", "7", "3"),
    "3": ("8", "5", "2"),
    "4": ("9", "1"),
    "5": ("6", "8", "3"),
    "6": ("5", "8", "0"),
    "7": ("1", "2"),
    "8": ("3", "6", "0", "9"),
    "9": ("4", "2", "8", "0"),
}

_CURRENCY_CODES = ("USD", "CAD", "EUR", "GBP", "JPY", "CHF", "AUD")
_DATE_RE = re.compile(r"^(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})$")
_ACCOUNT_ID_RE = re.compile(r"^(?:[A-Z]{1,4}-)?\d{4,12}(?:-\d{2,6})?$")
_TAX_BOX_RE = re.compile(r"^(?:Box|Line)\s*\d+[a-z]?$", re.IGNORECASE)
_PERIOD_RE = re.compile(r"^(?:FY\s*)?(?:20\d{2}|Q[1-4]\s*20\d{2}|YTD)$", re.IGNORECASE)
_DASH_RE = re.compile(r"^[\-–—]+$")


@dataclass(frozen=True)
class FinancialOcrCandidate:
    text: str
    parsed_decimal: Decimal | None
    confidence: float
    rationale: str


@dataclass
class FinancialOcrAssessment:
    original_text: str
    field_kind: str  # amount | percentage | shares | dash | date | account_id | currency_code | tax_box | period | unknown
    parsed_decimal: Decimal | None
    confidence: float
    suspicious: bool
    requires_human_review: bool
    silent_mutation_applied: bool = False  # ALWAYS False — invariant!
    confusable_flags: list[str] = field(default_factory=list)
    proposed_candidates: list[FinancialOcrCandidate] = field(default_factory=list)
    source_ref: SourceRef | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "originalText": self.original_text,
            "fieldKind": self.field_kind,
            "parsedDecimal": str(self.parsed_decimal) if self.parsed_decimal is not None else None,
            "confidence": round(self.confidence, 2),
            "suspicious": self.suspicious,
            "requiresHumanReview": self.requires_human_review,
            "silentMutationApplied": self.silent_mutation_applied,
            "confusableFlags": list(self.confusable_flags),
            "proposedCandidates": [
                {
                    "text": c.text,
                    "parsedDecimal": str(c.parsed_decimal) if c.parsed_decimal is not None else None,
                    "confidence": round(c.confidence, 2),
                    "rationale": c.rationale,
                }
                for c in self.proposed_candidates
            ],
            "sourceRef": self.source_ref.to_dict() if self.source_ref else None,
        }


def _try_decimal(raw: str) -> Decimal | None:
    s = raw.strip().replace("\u2212", "-")
    if not s or _DASH_RE.fullmatch(s):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    if s.upper().endswith((" CR", "CR")):
        s = re.sub(r"\s*CR$", "", s, flags=re.IGNORECASE).strip()
    elif s.upper().endswith((" DR", "DR")):
        s = re.sub(r"\s*DR$", "", s, flags=re.IGNORECASE).strip()
    for code in _CURRENCY_CODES:
        if s.upper().startswith(code + " "):
            s = s[len(code) :].strip()
    s = s.lstrip("$€£").rstrip("%").strip()
    if s.startswith("-"):
        neg = True
        s = s[1:].strip()
    elif s.endswith("-"):
        neg = True
        s = s[:-1].strip()
    s = s.lstrip("$€£").replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d{1,8})?", s):
        return None
    try:
        val = Decimal(s)
        return -val if (neg and val != 0) else val
    except InvalidOperation:
        return None


def classify_and_assess_financial_token(
    raw_text: str,
    *,
    confidence: float = 90.0,
    source_ref: SourceRef | None = None,
) -> FinancialOcrAssessment:
    """Classify a recognized financial token and generate non-mutating confusable review candidates."""
    s = (raw_text or "").strip()
    if not s:
        return FinancialOcrAssessment(
            original_text=s,
            field_kind="unknown",
            parsed_decimal=None,
            confidence=confidence,
            suspicious=True,
            requires_human_review=True,
            source_ref=source_ref,
        )

    if _DASH_RE.fullmatch(s):
        return FinancialOcrAssessment(
            original_text=s,
            field_kind="dash",
            parsed_decimal=None,
            confidence=confidence,
            suspicious=False,
            requires_human_review=False,
            source_ref=source_ref,
        )
    if s.upper() in _CURRENCY_CODES:
        return FinancialOcrAssessment(
            original_text=s,
            field_kind="currency_code",
            parsed_decimal=None,
            confidence=confidence,
            suspicious=False,
            requires_human_review=False,
            source_ref=source_ref,
        )
    if _DATE_RE.fullmatch(s):
        return FinancialOcrAssessment(
            original_text=s,
            field_kind="date",
            parsed_decimal=None,
            confidence=confidence,
            suspicious=confidence < 75.0,
            requires_human_review=confidence < 75.0,
            source_ref=source_ref,
        )
    if _TAX_BOX_RE.fullmatch(s):
        return FinancialOcrAssessment(
            original_text=s,
            field_kind="tax_box",
            parsed_decimal=None,
            confidence=confidence,
            suspicious=confidence < 75.0,
            requires_human_review=confidence < 75.0,
            source_ref=source_ref,
        )
    if _PERIOD_RE.fullmatch(s):
        return FinancialOcrAssessment(
            original_text=s,
            field_kind="period",
            parsed_decimal=None,
            confidence=confidence,
            suspicious=False,
            requires_human_review=False,
            source_ref=source_ref,
        )

    flags: list[str] = []
    candidates: list[FinancialOcrCandidate] = []

    # Check letter-in-number substitutions (0/O, 1/I/l, 2/Z, 5/S, 6/G, 8/B, 9/g)
    has_digit = any(ch.isdigit() for ch in s)
    has_confusable_letter = any(ch in LETTER_TO_DIGIT_CONFUSABLES for ch in s)
    if has_digit and has_confusable_letter and not s.upper().endswith(("DR", "CR")):
        flags.append("confusable_letter_in_number")
        repaired = "".join(LETTER_TO_DIGIT_CONFUSABLES.get(ch, ch) for ch in s)
        rep_dec = _try_decimal(repaired)
        if rep_dec is not None:
            candidates.append(
                FinancialOcrCandidate(
                    text=repaired,
                    parsed_decimal=rep_dec,
                    confidence=max(50.0, confidence - 5.0),
                    rationale="Mapped visually confusable letter(s) (O/I/l/Z/S/G/B/g) to digits; requires human approval",
                )
            )

    # Check decimal-point vs comma confusion (e.g. "$4,420,75" -> "$4,420.75")
    if re.search(r",\d{2}$", s) and "." not in s:
        flags.append("comma_instead_of_decimal")
        repaired_dec_str = re.sub(r",(\d{2})$", r".\1", s)
        candidates.append(
            FinancialOcrCandidate(
                text=repaired_dec_str,
                parsed_decimal=_try_decimal(repaired_dec_str),
                confidence=max(55.0, confidence - 4.0),
                rationale="Trailing comma followed by 2 digits suggests decimal point confusion",
            )
        )

    dec = _try_decimal(s)
    if s.endswith("%"):
        kind = "percentage"
    elif dec is not None and any(ch in s for ch in ("$", "€", "£", "(", ")")):
        kind = "amount"
    elif dec is not None and "." in s and len(s.split(".", 1)[1]) > 2:
        kind = "shares"
    elif dec is not None:
        kind = "amount"
    elif _ACCOUNT_ID_RE.fullmatch(s):
        kind = "account_id"
    else:
        kind = "unknown"

    if confidence < 78.0:
        flags.append(f"low_ocr_confidence:{confidence:.1f}")

    suspicious = bool(flags) or (kind == "amount" and dec is None)
    return FinancialOcrAssessment(
        original_text=s,
        field_kind=kind,
        parsed_decimal=dec,
        confidence=confidence,
        suspicious=suspicious,
        requires_human_review=suspicious,
        silent_mutation_applied=False,
        confusable_flags=flags,
        proposed_candidates=candidates,
        source_ref=source_ref,
    )


def rank_candidates_by_arithmetic_reconciliation(
    line_assessments: list[FinancialOcrAssessment],
    stated_total: FinancialOcrAssessment,
) -> dict[str, Any]:
    """Use arithmetic footing ONLY to identify suspicious items and propose ranked alternatives.

    INVARIANT: Never mutates `original_text` or `parsed_decimal` of any assessment.
    Every proposal has `requiresHumanReview=True` and `silentMutationApplied=False`.
    """
    valid_vals = [a.parsed_decimal for a in line_assessments if a.parsed_decimal is not None]
    computed = sum(valid_vals, Decimal("0"))
    stated = stated_total.parsed_decimal
    if stated is None:
        return {
            "balanced": False,
            "computedTotal": str(computed),
            "statedTotal": None,
            "variance": None,
            "silentMutationApplied": False,
            "proposals": [],
        }

    variance = stated - computed
    if variance == 0:
        return {
            "balanced": True,
            "computedTotal": str(computed),
            "statedTotal": str(stated),
            "variance": "0",
            "silentMutationApplied": False,
            "proposals": [],
        }

    proposals: list[dict[str, Any]] = []
    # Check single-digit confusable substitutions on each line to explain the exact variance
    for idx, item in enumerate(line_assessments):
        if item.parsed_decimal is None:
            continue
        raw = item.original_text
        for pos, ch in enumerate(raw):
            if ch not in DIGIT_CONFUSABLE_NEIGHBORS:
                continue
            for alt_digit in DIGIT_CONFUSABLE_NEIGHBORS[ch]:
                alt_raw = raw[:pos] + alt_digit + raw[pos + 1 :]
                alt_dec = _try_decimal(alt_raw)
                if alt_dec is None:
                    continue
                if (computed - item.parsed_decimal + alt_dec) == stated:
                    proposals.append({
                        "lineIndex": idx,
                        "originalText": raw,
                        "proposedText": alt_raw,
                        "originalDecimal": str(item.parsed_decimal),
                        "proposedDecimal": str(alt_dec),
                        "substitutedDigit": f"{ch}->{alt_digit}",
                        "originalConfidence": item.confidence,
                        "explainsVariance": str(variance),
                        "requiresHumanReview": True,
                        "silentMutationApplied": False,
                        "sourceRef": item.source_ref.to_dict() if item.source_ref else None,
                    })

    # Rank lowest-confidence original OCR tokens first (most likely misread)
    proposals.sort(key=lambda p: float(p["originalConfidence"]))
    return {
        "balanced": False,
        "computedTotal": str(computed),
        "statedTotal": str(stated),
        "variance": str(variance),
        "silentMutationApplied": False,
        "requiresHumanReview": True,
        "proposals": proposals,
    }
