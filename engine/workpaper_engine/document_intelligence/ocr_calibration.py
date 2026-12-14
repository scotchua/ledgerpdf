"""Milestone 81: Empirically Calibrated Financial OCR Confidence System.

Fits monotonic binned / isotonic reliability calibration strictly on
`development` + `validation` observations (NEVER touching `sealed_final`!),
computes Expected Calibration Error (ECE), reliability diagram bins, accuracy
by confidence band, document class, and backend, plus Wilson confidence intervals.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


@dataclass(frozen=True)
class CalibrationSample:
    raw_confidence: float  # 0..100
    exact_correct: bool
    digit_correct: bool
    sign_correct: bool
    decimal_correct: bool
    accepted: bool
    document_class: str = "financial_schedule"
    backend: str = "tesseract"
    has_syntax_anomaly: bool = False
    multi_engine_agreed: bool = False


def wilson_confidence_interval(successes: int, total: int, z: float = 1.959964) -> tuple[float, float]:
    """95% Wilson score interval for binomial accuracy rates (honest even for small N)."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - margin), 5), round(min(1.0, center + margin), 5))


class FinancialConfidenceCalibrator:
    """Monotonic empirical confidence calibrator trained strictly on dev+validation splits."""

    BANDS: tuple[tuple[float, float], ...] = (
        (0.0, 50.0),
        (50.0, 65.0),
        (65.0, 75.0),
        (75.0, 85.0),
        (85.0, 90.0),
        (90.0, 95.0),
        (95.0, 98.0),
        (98.0, 100.01),
    )

    def __init__(self) -> None:
        self.fitted: bool = False
        self.band_empirical_acc: list[float] = []
        self.fit_sample_count: int = 0

    def fit(self, dev_and_val_samples: list[CalibrationSample]) -> dict[str, Any]:
        """Fit monotonic reliability mapping (PAVA isotonic) on dev+validation data ONLY."""
        self.fit_sample_count = len(dev_and_val_samples)
        raw_rates: list[float] = []
        weights: list[float] = []
        for idx, (lo, hi) in enumerate(self.BANDS):
            bucket = [s for s in dev_and_val_samples if lo <= s.raw_confidence < hi]
            # Laplace-smoothed empirical accuracy to avoid false 100.0% from tiny buckets
            n = len(bucket)
            k = sum(1 for s in bucket if s.exact_correct)
            prior = min(0.99, (lo + min(hi, 100.0)) / 200.0)
            rate = (k + 2.0 * prior) / (n + 2.0)
            raw_rates.append(rate)
            weights.append(float(n + 2))

        # Pool Adjacent Violators Algorithm (PAVA) for non-decreasing calibrated confidence
        blocks: list[list[float]] = [[r, w, 1.0] for r, w in zip(raw_rates, weights)]
        i = 0
        while i < len(blocks) - 1:
            if blocks[i][0] > blocks[i + 1][0]:
                tot_w = blocks[i][1] + blocks[i + 1][1]
                avg_r = (blocks[i][0] * blocks[i][1] + blocks[i + 1][0] * blocks[i + 1][1]) / tot_w
                blocks[i] = [avg_r, tot_w, blocks[i][2] + blocks[i + 1][2]]
                blocks.pop(i + 1)
                if i > 0:
                    i -= 1
            else:
                i += 1

        mono: list[float] = []
        for avg_r, _, count in blocks:
            mono.extend([round(avg_r * 100.0, 2)] * int(count))
        self.band_empirical_acc = mono
        self.fitted = True
        return {
            "fittedOnSamples": self.fit_sample_count,
            "bandCalibratedConfidence": [
                {"band": f"[{lo:.0f}, {min(hi, 100.0):.0f})", "calibratedConfidence": c}
                for (lo, hi), c in zip(self.BANDS, self.band_empirical_acc)
            ],
        }

    def calibrate(
        self,
        raw_confidence: float,
        *,
        has_syntax_anomaly: bool = False,
        multi_engine_agreed: bool = False,
    ) -> float:
        """Map raw OCR confidence to empirically calibrated confidence in [0.0, 99.5]."""
        val = max(0.0, min(100.0, float(raw_confidence)))
        if self.fitted and self.band_empirical_acc:
            cal = self.band_empirical_acc[-1]
            for (lo, hi), mapped in zip(self.BANDS, self.band_empirical_acc):
                if lo <= val < hi:
                    cal = mapped
                    break
        else:
            cal = val * 0.96
        if has_syntax_anomaly:
            cal = min(cal, 68.0)
        elif multi_engine_agreed:
            cal = min(99.5, cal + 1.5)
        return round(max(0.0, min(99.5, cal)), 2)

    def evaluate(self, samples: list[CalibrationSample], *, high_conf_threshold: float = 90.0) -> dict[str, Any]:
        """Compute full Milestone 81 calibration metrics, ECE, reliability diagram, and class/backend breakdowns."""
        n = len(samples)
        if n == 0:
            return {"sampleSize": 0}

        cal_scores = [
            self.calibrate(
                s.raw_confidence,
                has_syntax_anomaly=s.has_syntax_anomaly,
                multi_engine_agreed=s.multi_engine_agreed,
            )
            for s in samples
        ]

        exact_ok = sum(1 for s in samples if s.exact_correct)
        digit_ok = sum(1 for s in samples if s.digit_correct)
        sign_ok = sum(1 for s in samples if s.sign_correct)
        dec_ok = sum(1 for s in samples if s.decimal_correct)
        accepted_s = [(s, c) for s, c in zip(samples, cal_scores) if s.accepted]
        abstained_s = [(s, c) for s, c in zip(samples, cal_scores) if not s.accepted]
        accepted_correct = sum(1 for s, _ in accepted_s if s.exact_correct)
        hi_conf_s = [(s, c) for s, c in zip(samples, cal_scores) if c >= high_conf_threshold]
        hi_conf_wrong = sum(1 for s, _ in hi_conf_s if not s.exact_correct)
        correct_abstentions = sum(1 for s, _ in abstained_s if not s.exact_correct)
        incorrect_abstentions = sum(1 for s, _ in abstained_s if s.exact_correct)

        # Reliability diagram & Expected Calibration Error (ECE)
        reliability: list[dict[str, Any]] = []
        ece = 0.0
        for lo, hi in self.BANDS:
            b = [(s, c) for s, c in zip(samples, cal_scores) if lo <= c < hi]
            if not b:
                continue
            avg_conf = sum(c for _, c in b) / (len(b) * 100.0)
            emp_acc = sum(1 for s, _ in b if s.exact_correct) / len(b)
            ece += (len(b) / n) * abs(emp_acc - avg_conf)
            reliability.append({
                "band": f"[{lo:.0f}, {min(hi, 100.0):.0f})",
                "count": len(b),
                "meanCalibratedConfidence": round(avg_conf, 4),
                "empiricalAccuracy": round(emp_acc, 4),
                "gap": round(abs(emp_acc - avg_conf), 4),
            })

        def _group_acc(key_fn) -> dict[str, Any]:
            groups: dict[str, list[CalibrationSample]] = {}
            for s in samples:
                groups.setdefault(key_fn(s), []).append(s)
            return {
                k: {
                    "numerator": sum(1 for x in v if x.exact_correct),
                    "denominator": len(v),
                    "accuracy": round(sum(1 for x in v if x.exact_correct) / len(v), 5),
                    "ci95": list(wilson_confidence_interval(sum(1 for x in v if x.exact_correct), len(v))),
                }
                for k, v in sorted(groups.items())
            }

        return {
            "sampleSize": n,
            "exactMonetaryAccuracy": round(exact_ok / n, 5),
            "exactMonetaryCI95": list(wilson_confidence_interval(exact_ok, n)),
            "digitAccuracy": round(digit_ok / n, 5),
            "signAccuracy": round(sign_ok / n, 5),
            "decimalPlacementAccuracy": round(dec_ok / n, 5),
            "acceptedCoverage": round(len(accepted_s) / n, 5),
            "acceptedPrecision": round(accepted_correct / max(1, len(accepted_s)), 5),
            "acceptedRecall": round(accepted_correct / n, 5),
            "highConfidenceCount": len(hi_conf_s),
            "highConfidenceIncorrectCount": hi_conf_wrong,
            "highConfidenceIncorrectRate": round(hi_conf_wrong / max(1, len(hi_conf_s)), 5),
            "correctAbstentions": correct_abstentions,
            "incorrectAbstentions": incorrect_abstentions,
            "expectedCalibrationError": round(ece, 5),
            "reliabilityDiagram": reliability,
            "accuracyByDocumentClass": _group_acc(lambda s: s.document_class),
            "accuracyByBackend": _group_acc(lambda s: s.backend),
        }
