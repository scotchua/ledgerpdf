"""Milestone 79: 7-State Financial Consensus & Disagreement Engine.

Preserves complete visual, textual, and multi-engine evidence for every recognized
financial amount and classifies it into one of seven explicit states:
    VERIFIED
    HIGH_CONFIDENCE
    REVIEW_RECOMMENDED
    AMBIGUOUS
    UNREADABLE
    CONFLICTING
    USER_CORRECTED

NONNEGOTIABLE RULES:
- Never assume the highest raw OCR confidence is automatically correct.
- Never automatically replace a number solely because another number makes a
  statement balance (arithmetic is supporting evidence ONLY).
- Never coerce an UNREADABLE token to Decimal("0").
- Never emit a trusted exact Decimal from partial or malformed AMBIGUOUS evidence: the value is
  withheld (exact_decimal=None) while raw observations and alternatives stay available for audit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .financial_reconstructor import FinancialSyntaxDiagnosis, diagnose_and_reconstruct_financial_token
from .ir import BBox

VALID_CONSENSUS_STATES: tuple[str, ...] = (
    "VERIFIED",
    "HIGH_CONFIDENCE",
    "REVIEW_RECOMMENDED",
    "AMBIGUOUS",
    "UNREADABLE",
    "CONFLICTING",
    "USER_CORRECTED",
)

# Objective policy definitions exposed for auditability & UI explanations
STATE_QUALIFICATION_RULES: dict[str, str] = {
    "VERIFIED": (
        "Trustworthy native PDF text OR >=2 independent OCR engines/passes agree on exact Decimal value "
        "and sign with strict valid syntax, calibrated confidence >= 95.0%, zero syntax anomalies, and no total contradiction."
    ),
    "HIGH_CONFIDENCE": (
        "Single-pass OCR with strict valid accounting syntax, calibrated confidence >= 90.0%, "
        "zero syntax/fragmentation anomalies, no cross-engine conflict, and no arithmetic contradiction."
    ),
    "REVIEW_RECOMMENDED": (
        "Parseable exact Decimal value, but calibrated confidence is in [72.0%, 90.0%), or minor formatting "
        "anomaly (footnote/border), or schedule arithmetic footing discrepancy warrants human confirmation."
    ),
    "AMBIGUOUS": (
        "Multiple plausible numeric interpretations exist (e.g., ambiguous comma/decimal separator or low-confidence "
        "confusable digit candidates) without decisive visual/engine confirmation."
    ),
    "CONFLICTING": (
        "Two or more recognition engines or ROI passes produced different Decimal values or signs for the same "
        "source bounding box. Raw highest confidence is NEVER blindly trusted."
    ),
    "UNREADABLE": (
        "Corrupt or syntactically invalid token that cannot be reliably parsed to an exact Decimal; NEVER coerced to zero."
    ),
    "USER_CORRECTED": (
        "Explicitly edited or confirmed by an authenticated human reviewer; original raw OCR evidence remains preserved."
    ),
}

# Reason attached whenever a parseable value exists in the evidence but is NOT emitted as exactDecimal.
EXACT_DECIMAL_WITHHELD_REASON = "exact_decimal_withheld:partial_or_malformed_ambiguous_evidence"
_WITHHELD_CONFIDENCE_CAP = 35.0


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def _value_digits(value: Decimal) -> str:
    return _digits(format(abs(value), "f"))


def _malformed_evidence_truncates(value: Decimal, diag: FinancialSyntaxDiagnosis) -> bool:
    """True when a malformed observation shows `value` is only a partial reading of a longer amount.

    The malformed observation must not itself support `value` (neither its lenient parse nor any
    reconstruction candidate equals it), and its raw or reconstructed digit sequence must strictly
    extend the digits of `value` on either side (e.g. `$66.56` read from `$66,56/./5`).
    Generic: no fixture values, no guessing of the "real" amount.
    """
    if diag.is_valid_strict:
        return False
    if diag.parsed_decimal is not None and diag.parsed_decimal == value:
        return False
    if any(c.value is not None and c.value == value for c in diag.candidates):
        return False
    vd = _value_digits(value)
    if not vd:
        return False
    for text in (diag.raw_text, *(c.text for c in diag.candidates)):
        td = _digits(text)
        if len(td) > len(vd) and (td.startswith(vd) or td.endswith(vd)):
            return True
    return False


@dataclass(frozen=True)
class EngineObservation:
    backend: str
    raw_text: str
    raw_confidence: float  # 0..100
    preprocess_config: str
    page_index: int
    box: BBox | None = None
    is_native_text: bool = False


@dataclass
class FinancialConsensusRecord:
    field_id: str
    page_index: int
    box: BBox | None
    native_text: str | None
    observations: list[EngineObservation]
    selected_text: str | None
    exact_decimal: Decimal | None
    sign: str
    currency: str
    calibrated_confidence: float
    review_status: str  # One of VALID_CONSENSUS_STATES
    requires_human_review: bool
    arithmetic_support: str = "not_evaluated"  # supports | contradicts | not_evaluated
    alternative_interpretations: list[dict[str, Any]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    human_reviewer: str | None = None
    human_override_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "fieldId": self.field_id,
            "pageIndex": self.page_index,
            "box": self.box.to_list() if self.box else None,
            "nativeText": self.native_text,
            "selectedText": self.selected_text,
            "exactDecimal": str(self.exact_decimal) if self.exact_decimal is not None else None,
            "sign": self.sign,
            "currency": self.currency,
            "calibratedConfidence": round(self.calibrated_confidence, 2),
            "reviewStatus": self.review_status,
            "requiresHumanReview": self.requires_human_review,
            "arithmeticSupport": self.arithmetic_support,
            "reasons": list(self.reasons),
            "observations": [
                {
                    "backend": o.backend,
                    "rawText": o.raw_text,
                    "rawConfidence": round(o.raw_confidence, 2),
                    "preprocessConfig": o.preprocess_config,
                    "isNativeText": o.is_native_text,
                }
                for o in self.observations
            ],
            "alternativeInterpretations": list(self.alternative_interpretations),
            "humanReviewer": self.human_reviewer,
            "humanOverrideText": self.human_override_text,
        }


def compute_financial_consensus(
    *,
    field_id: str,
    observations: list[EngineObservation],
    page_index: int = 0,
    box: BBox | None = None,
    native_text: str | None = None,
    locale_hint: str = "us",
    arithmetic_contradiction: bool = False,
    arithmetic_supported: bool = False,
) -> FinancialConsensusRecord:
    """Arbitrate one financial amount across native text and one or more OCR engine/pass observations."""
    reasons: list[str] = []
    if not observations and not native_text:
        return FinancialConsensusRecord(
            field_id=field_id,
            page_index=page_index,
            box=box,
            native_text=None,
            observations=[],
            selected_text=None,
            exact_decimal=None,
            sign="unknown",
            currency="",
            calibrated_confidence=0.0,
            review_status="UNREADABLE",
            requires_human_review=True,
            reasons=["no_observations"],
        )

    # 1. Trustworthy native PDF text takes precedence when strictly valid
    if native_text is not None and native_text.strip():
        nd = diagnose_and_reconstruct_financial_token(native_text, locale_hint=locale_hint)
        if nd.is_valid_strict and nd.parsed_decimal is not None:
            status = "REVIEW_RECOMMENDED" if arithmetic_contradiction else "VERIFIED"
            if arithmetic_contradiction:
                reasons.append("arithmetic_total_contradiction_on_native_text")
            return FinancialConsensusRecord(
                field_id=field_id,
                page_index=page_index,
                box=box,
                native_text=native_text,
                observations=list(observations),
                selected_text=native_text.strip(),
                exact_decimal=nd.parsed_decimal,
                sign=nd.sign,
                currency=nd.currency,
                calibrated_confidence=99.8 if not arithmetic_contradiction else 85.0,
                review_status=status,
                requires_human_review=arithmetic_contradiction,
                arithmetic_support="contradicts" if arithmetic_contradiction else ("supports" if arithmetic_supported else "not_evaluated"),
                reasons=reasons or ["trustworthy_native_pdf_text"],
            )

    # 2. Diagnose every OCR observation independently
    diagnosed: list[tuple[EngineObservation, FinancialSyntaxDiagnosis]] = [
        (obs, diagnose_and_reconstruct_financial_token(obs.raw_text, locale_hint=locale_hint))
        for obs in observations
    ]

    valid_pairs = [(o, d) for o, d in diagnosed if d.is_valid_strict and d.parsed_decimal is not None]
    distinct_valid_vals = sorted({d.parsed_decimal for _, d in valid_pairs}, key=lambda v: str(v))
    all_backends = {o.backend for o, _ in diagnosed}

    alternatives: list[dict[str, Any]] = []
    seen_alts: set[tuple[str, str | None]] = set()
    for o, d in diagnosed:
        for c in d.candidates:
            key = (c.text, str(c.value) if c.value is not None else None)
            if key not in seen_alts:
                seen_alts.add(key)
                alternatives.append({
                    "backend": o.backend,
                    "text": c.text,
                    "value": str(c.value) if c.value is not None else None,
                    "score": round(c.score, 4),
                    "rationale": c.rationale,
                })

    # Case A: Cross-engine / cross-pass CONFLICT on valid parsed values -> CONFLICTING (never blindly trust highest raw conf!)
    if len(distinct_valid_vals) >= 2:
        # Pick consensus leader by (count of agreeing distinct backends, valid syntax, not-raw-conf-alone)
        val_votes: dict[Decimal, list[tuple[EngineObservation, FinancialSyntaxDiagnosis]]] = {}
        for o, d in valid_pairs:
            assert d.parsed_decimal is not None
            val_votes.setdefault(d.parsed_decimal, []).append((o, d))
        leader_val, leader_group = max(
            val_votes.items(),
            key=lambda kv: (len({o.backend for o, _ in kv[1]}), len(kv[1]), sum(o.raw_confidence for o, _ in kv[1]) / len(kv[1])),
        )
        lead_obs, lead_diag = leader_group[0]
        reasons.append(f"engine_disagreement:{[str(v) for v in distinct_valid_vals]}")
        if arithmetic_contradiction:
            reasons.append("arithmetic_total_contradiction")
        # Cap calibrated confidence strictly below 75% on any conflict!
        cal_conf = min(72.0, round(sum(o.raw_confidence for o, _ in leader_group) / len(leader_group) * 0.75, 2))
        return FinancialConsensusRecord(
            field_id=field_id,
            page_index=page_index,
            box=box,
            native_text=native_text,
            observations=list(observations),
            selected_text=lead_obs.raw_text,
            exact_decimal=leader_val,
            sign=lead_diag.sign,
            currency=lead_diag.currency,
            calibrated_confidence=cal_conf,
            review_status="CONFLICTING",
            requires_human_review=True,
            arithmetic_support="contradicts" if arithmetic_contradiction else ("supports" if arithmetic_supported else "not_evaluated"),
            alternative_interpretations=alternatives,
            reasons=reasons,
        )

    # Case B: Zero strictly valid OCR observations -> check if AMBIGUOUS (candidates exist) or UNREADABLE
    if not valid_pairs:
        any_parsed = [(o, d) for o, d in diagnosed if d.parsed_decimal is not None]
        if any_parsed:
            o0, d0 = any_parsed[0]
            assert d0.parsed_decimal is not None
            cal_conf = min(78.0, round(o0.raw_confidence * 0.78, 2))
            truncated_by = sorted({o.backend for o, d in diagnosed if d is not d0 and _malformed_evidence_truncates(d0.parsed_decimal, d)})
            status = "AMBIGUOUS" if len(alternatives) >= 2 or d0.requires_second_pass or truncated_by else "REVIEW_RECOMMENDED"
            reasons.extend(d0.anomalies)
            if truncated_by:
                reasons.append(f"partial_reading_truncates_peer:{truncated_by}")
            if status == "AMBIGUOUS":
                # The only parseable value comes from a malformed, partial or contested observation.
                # Keep raw text and alternatives for audit, but never emit it as a trusted exact amount.
                reasons.append(EXACT_DECIMAL_WITHHELD_REASON)
                return FinancialConsensusRecord(
                    field_id=field_id,
                    page_index=page_index,
                    box=box,
                    native_text=native_text,
                    observations=list(observations),
                    selected_text=observations[0].raw_text,
                    exact_decimal=None,
                    sign="unknown",
                    currency=d0.currency,
                    calibrated_confidence=min(cal_conf, _WITHHELD_CONFIDENCE_CAP),
                    review_status=status,
                    requires_human_review=True,
                    arithmetic_support="contradicts" if arithmetic_contradiction else "not_evaluated",
                    alternative_interpretations=alternatives,
                    reasons=reasons,
                )
            return FinancialConsensusRecord(
                field_id=field_id,
                page_index=page_index,
                box=box,
                native_text=native_text,
                observations=list(observations),
                selected_text=o0.raw_text,
                exact_decimal=d0.parsed_decimal,
                sign=d0.sign,
                currency=d0.currency,
                calibrated_confidence=cal_conf,
                review_status=status,
                requires_human_review=True,
                arithmetic_support="contradicts" if arithmetic_contradiction else ("supports" if arithmetic_supported else "not_evaluated"),
                alternative_interpretations=alternatives,
                reasons=reasons or ["non_strict_financial_syntax"],
            )
        # No direct parseable decimal: AMBIGUOUS if plausible candidates exist, else UNREADABLE (never 0!)
        status = "AMBIGUOUS" if alternatives else "UNREADABLE"
        for _, d in diagnosed:
            reasons.extend(d.anomalies)
        return FinancialConsensusRecord(
            field_id=field_id,
            page_index=page_index,
            box=box,
            native_text=native_text,
            observations=list(observations),
            selected_text=observations[0].raw_text,
            exact_decimal=None,
            sign="unknown",
            currency=diagnosed[0][1].currency,
            calibrated_confidence=35.0 if alternatives else 10.0,
            review_status=status,
            requires_human_review=True,
            arithmetic_support="contradicts" if arithmetic_contradiction else "not_evaluated",
            alternative_interpretations=alternatives,
            reasons=sorted(set(reasons)) or ["unparseable_financial_token"],
        )

    # Case C: All strictly valid observations agree on ONE exact Decimal!
    agreed_val = distinct_valid_vals[0]
    lead_obs, lead_diag = valid_pairs[0]
    agreeing_backends = {o.backend for o, _ in valid_pairs}
    agreeing_passes = len(valid_pairs)
    had_malformed_peer = len(valid_pairs) < len(diagnosed)
    mean_raw = sum(o.raw_confidence for o, _ in valid_pairs) / len(valid_pairs)

    # Account for shared failure modes & malformed peer dissent
    if len(agreeing_backends) >= 2 and not had_malformed_peer:
        cal_conf = min(99.4, round(mean_raw * 0.99 + 3.0, 2))
        reasons.append(f"multi_engine_agreement:{sorted(agreeing_backends)}")
    elif agreeing_passes >= 2 and not had_malformed_peer:
        cal_conf = min(98.2, round(mean_raw * 0.97 + 1.5, 2))
        reasons.append(f"multi_pass_agreement:{agreeing_passes}_passes")
    elif had_malformed_peer:
        # Another engine returned malformed output (e.g. macos-vision `$8.175.00` vs tesseract `$8,175.00`)
        # Recovered cleanly by valid peer, but penalize confidence slightly if only 1 valid pass!
        cal_conf = min(94.5 if agreeing_passes >= 2 else 88.5, round(mean_raw * 0.95, 2))
        reasons.append("recovered_from_malformed_peer_via_valid_engine")
    else:
        # Single-engine single-pass — slightly conservative calibration
        cal_conf = min(96.0, round(mean_raw * 0.96, 2))
        reasons.append(f"single_engine_valid:{lead_obs.backend}")

    if arithmetic_supported:
        cal_conf = min(99.6, round(cal_conf + 1.0, 2))
        reasons.append("supported_by_arithmetic_footing")
    elif arithmetic_contradiction:
        cal_conf = min(cal_conf, 78.0)
        reasons.append("arithmetic_total_contradiction")

    if arithmetic_contradiction:
        status = "REVIEW_RECOMMENDED"
    elif (len(agreeing_backends) >= 2 or agreeing_passes >= 2) and cal_conf >= 95.0 and not had_malformed_peer:
        status = "VERIFIED"
    elif cal_conf >= 90.0 and not had_malformed_peer:
        status = "HIGH_CONFIDENCE"
    elif cal_conf >= 72.0:
        status = "REVIEW_RECOMMENDED"
    else:
        status = "AMBIGUOUS"

    # A strictly valid reading that a malformed peer shows to be partial (truncated) is not backed.
    truncated_by = sorted({o.backend for o, d in diagnosed if _malformed_evidence_truncates(agreed_val, d)})
    if truncated_by:
        reasons.append(f"partial_reading_truncates_malformed_peer:{truncated_by}")
        status = "AMBIGUOUS"
    if status == "AMBIGUOUS" and had_malformed_peer:
        # Malformed/partial ambiguous evidence: preserve raw observations and alternatives for audit,
        # but never emit a trusted exact amount and never guess a repaired one.
        reasons.append(EXACT_DECIMAL_WITHHELD_REASON)
        return FinancialConsensusRecord(
            field_id=field_id,
            page_index=page_index,
            box=box,
            native_text=native_text,
            observations=list(observations),
            selected_text=observations[0].raw_text,
            exact_decimal=None,
            sign="unknown",
            currency=lead_diag.currency,
            calibrated_confidence=min(cal_conf, _WITHHELD_CONFIDENCE_CAP),
            review_status=status,
            requires_human_review=True,
            arithmetic_support="contradicts" if arithmetic_contradiction else "not_evaluated",
            alternative_interpretations=alternatives,
            reasons=reasons,
        )

    return FinancialConsensusRecord(
        field_id=field_id,
        page_index=page_index,
        box=box,
        native_text=native_text,
        observations=list(observations),
        selected_text=lead_obs.raw_text,
        exact_decimal=agreed_val,
        sign=lead_diag.sign,
        currency=lead_diag.currency,
        calibrated_confidence=cal_conf,
        review_status=status,
        requires_human_review=status not in ("VERIFIED", "HIGH_CONFIDENCE"),
        arithmetic_support="contradicts" if arithmetic_contradiction else ("supports" if arithmetic_supported else "not_evaluated"),
        alternative_interpretations=alternatives,
        reasons=reasons,
    )


def apply_human_correction(
    record: FinancialConsensusRecord,
    *,
    reviewer_id: str,
    corrected_text: str,
    locale_hint: str = "us",
) -> FinancialConsensusRecord:
    """Transition a record to USER_CORRECTED while preserving all original OCR observations."""
    diag = diagnose_and_reconstruct_financial_token(corrected_text, locale_hint=locale_hint)
    record.human_reviewer = reviewer_id
    record.human_override_text = corrected_text
    record.selected_text = corrected_text
    record.exact_decimal = diag.parsed_decimal
    record.sign = diag.sign
    record.currency = diag.currency or record.currency
    record.calibrated_confidence = 100.0
    record.review_status = "USER_CORRECTED"
    record.requires_human_review = False
    record.reasons.append(f"human_corrected_by:{reviewer_id}")
    return record
