"""Phase 1 RC2 Tests (Milestones 76-81): Platform-Independent Fonts, Mac OCR Failure Resolution,
Multi-Engine Arbitration, 7-State Consensus, Financial Character Reconstruction & Calibration.
"""

from __future__ import annotations

from decimal import Decimal
import tempfile
from pathlib import Path
from unittest.mock import patch

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.financial_consensus import (
    VALID_CONSENSUS_STATES,
    EngineObservation,
    apply_human_correction,
    compute_financial_consensus,
)
from workpaper_engine.document_intelligence.financial_reconstructor import (
    diagnose_and_reconstruct_financial_token,
    merge_fragmented_financial_tokens,
    parse_international_decimal,
)
from workpaper_engine.document_intelligence.font_assets import (
    load_verified_font,
    render_frozen_scanned_pdf,
    verify_all_required_fonts,
)
from workpaper_engine.document_intelligence.ocr_calibration import (
    CalibrationSample,
    FinancialConfidenceCalibrator,
    wilson_confidence_interval,
)
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf


def test_m76_platform_independent_fonts_and_deterministic_frozen_pdf_hashes() -> None:
    """M76: All 6 accounting font roles load with SHA-256 & measured pixel height; identical seeds produce identical PDFs."""
    verified = verify_all_required_fonts()
    assert set(verified.keys()) >= {"proportional", "proportional_bold", "monospace", "serif", "condensed"}
    for role, meta in verified.items():
        assert len(meta["sha256"]) == 64
        assert meta["measuredSampleHeightPx"] >= 16, f"Font {role} fell back to tiny bitmap!"

    # Missing role MUST raise, never silently substitute default bitmap font
    try:
        load_verified_font("nonexistent_role")
        raise AssertionError("Expected UNKNOWN_FONT_ROLE")
    except DocumentIntelligenceError as exc:
        assert exc.code == "UNKNOWN_FONT_ROLE"

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rows = [("Repairs", "$8,175.00"), ("Total", "$8,175.00")]
        m1 = render_frozen_scanned_pdf(title="FROZEN TEST", rows=rows, out_pdf=root / "a.pdf", out_png=root / "a.png", seed=76001)
        m2 = render_frozen_scanned_pdf(title="FROZEN TEST", rows=rows, out_pdf=root / "b.pdf", out_png=root / "b.png", seed=76001)
        assert m1["goldenPngSha256"] == m2["goldenPngSha256"]
        assert m1["pdfSha256"] == m2["pdfSha256"]


def test_m80_financial_character_reconstruction_18_modes_and_exact_decimal() -> None:
    """M80: Catch Codex's exact malformed tokens, international formats, footnotes, borders, split tokens, exact sub-cent Decimal, never 0 for unreadable."""
    # 1. Multiple decimal points: $8.175.00 -> invalid strict, candidate $8,175.00
    d_multi = diagnose_and_reconstruct_financial_token("$8.175.00")
    assert d_multi.is_valid_strict is False
    assert "multiple_decimal_points" in d_multi.anomalies
    assert d_multi.requires_second_pass is True
    assert any(c.value == Decimal("8175.00") for c in d_multi.candidates)

    # 2. Space fragmentation: $304, 102.75 -> invalid strict, requires second pass!
    d_frag = diagnose_and_reconstruct_financial_token("$304, 102.75")
    assert d_frag.is_valid_strict is False
    assert d_frag.requires_second_pass is True

    # 3. Slash/decimal corruption: $627,130. /5 -> invalid strict, requires second pass!
    d_slash = diagnose_and_reconstruct_financial_token("$627,130. /5")
    assert d_slash.is_valid_strict is False
    assert d_slash.requires_second_pass is True

    # 4. International formats (European, Swiss, space-grouped) with exact sub-cent Decimal (NO silent rounding!)
    v_eu, loc_eu, an_eu = parse_international_decimal("1.234,56 €")
    assert v_eu == Decimal("1234.56") and loc_eu == "european" and not an_eu
    v_ch, loc_ch, an_ch = parse_international_decimal("1'234.5678 CHF")
    assert v_ch == Decimal("1234.5678") and loc_ch == "swiss" and not an_ch
    v_sp, loc_sp, an_sp = parse_international_decimal("1 234,50 EUR")
    assert v_sp == Decimal("1234.50") and loc_sp == "space_grouped" and not an_sp

    # 5. Footnotes, table-border fragments, trailing minus, separated CR/DR
    v_fn, _, an_fn = parse_international_decimal("$12,500.00*")
    assert v_fn == Decimal("12500.00") and "footnote_marker_attached" in an_fn
    v_br, _, an_br = parse_international_decimal("|$1,250.00|")
    assert v_br == Decimal("1250.00") and "table_border_fragment" in an_br
    v_tm, _, _ = parse_international_decimal("4,250.00-")
    assert v_tm == Decimal("-4250.00")
    v_cr, _, _ = parse_international_decimal("1,250.00 CR")
    assert v_cr == Decimal("-1250.00")

    # 6. Unreadable token MUST NEVER coerce to Decimal("0")!
    d_unr = diagnose_and_reconstruct_financial_token("$##@@??")
    assert d_unr.parsed_decimal is None and d_unr.unreadable is True

    # 7. Fragment merging joins "$304," + "102.75", "(" + "$4,250.00" + ")", "$" + "9,100.00"
    merged, evs = merge_fragmented_financial_tokens([
        {"text": "$304,", "conf": 95.0, "box": [0.70, 0.20, 0.78, 0.23], "block_num": 1, "line_num": 1},
        {"text": "102.75", "conf": 95.0, "box": [0.79, 0.20, 0.88, 0.23], "block_num": 1, "line_num": 1},
        {"text": "(", "conf": 95.0, "box": [0.70, 0.30, 0.71, 0.33], "block_num": 1, "line_num": 2},
        {"text": "$4,250.00", "conf": 95.0, "box": [0.72, 0.30, 0.85, 0.33], "block_num": 1, "line_num": 2},
        {"text": ")", "conf": 95.0, "box": [0.86, 0.30, 0.87, 0.33], "block_num": 1, "line_num": 2},
    ])
    assert len(evs) == 3
    assert any(w["text"] == "$304, 102.75" for w in merged)
    assert any(w["text"] == "($4,250.00)" for w in merged)


def test_m79_seven_state_financial_consensus_and_never_trust_highest_raw_conf() -> None:
    """M79: Verify all 7 states (VERIFIED, HIGH_CONFIDENCE, REVIEW_RECOMMENDED, AMBIGUOUS, UNREADABLE, CONFLICTING, USER_CORRECTED)."""
    assert len(VALID_CONSENSUS_STATES) == 7

    # 1. VERIFIED (native text or 2 agreeing engines)
    r_ver = compute_financial_consensus(
        field_id="f1",
        observations=[
            EngineObservation("macos-vision", "$8,175.00", 96.0, "gray", 0),
            EngineObservation("tesseract", "$8,175.00", 95.0, "gray", 0),
        ],
    )
    assert r_ver.review_status == "VERIFIED" and r_ver.exact_decimal == Decimal("8175.00")

    # 2. HIGH_CONFIDENCE (clean single engine)
    r_hc = compute_financial_consensus(
        field_id="f2",
        observations=[EngineObservation("tesseract", "$4,420.75", 96.0, "gray", 0)],
    )
    assert r_hc.review_status == "HIGH_CONFIDENCE"

    # 3. REVIEW_RECOMMENDED (total contradiction downgrades even high-conf observation!)
    r_rev = compute_financial_consensus(
        field_id="f3",
        observations=[EngineObservation("tesseract", "$4,420.75", 96.0, "gray", 0)],
        arithmetic_contradiction=True,
    )
    assert r_rev.review_status == "REVIEW_RECOMMENDED" and r_rev.requires_human_review is True

    # 4. CONFLICTING (two valid engines disagree -> NEVER silently trust higher raw conf 99%!)
    r_conf = compute_financial_consensus(
        field_id="f4",
        observations=[
            EngineObservation("macos-vision", "$33,108.75", 99.0, "gray", 0),
            EngineObservation("tesseract", "$33,102.75", 92.0, "gray", 0),
        ],
    )
    assert r_conf.review_status == "CONFLICTING"
    assert r_conf.requires_human_review is True
    assert r_conf.calibrated_confidence < 75.0

    # 5. AMBIGUOUS (malformed with plausible candidates)
    r_amb = compute_financial_consensus(
        field_id="f5",
        observations=[EngineObservation("macos-vision", "$8.175.00", 95.0, "gray", 0)],
    )
    assert r_amb.review_status == "AMBIGUOUS" and r_amb.exact_decimal is None

    # 6. UNREADABLE (garbage -> NEVER 0!)
    r_unr = compute_financial_consensus(
        field_id="f6",
        observations=[EngineObservation("tesseract", "$###??", 40.0, "gray", 0)],
    )
    assert r_unr.review_status == "UNREADABLE" and r_unr.exact_decimal is None

    # 7. USER_CORRECTED (preserves original raw observations!)
    apply_human_correction(r_conf, reviewer_id="CPA_SE", corrected_text="$33,102.75")
    assert r_conf.review_status == "USER_CORRECTED"
    assert r_conf.exact_decimal == Decimal("33102.75")
    assert len(r_conf.observations) == 2


def test_m77_m78_multi_engine_arbitration_recovers_all_mac_ocr_failures() -> None:
    """M77 & M78: When macos-vision returns Codex's exact malformed/wrong amounts, auto arbitration retries Tesseract and recovers 100%."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/document-intelligence"))
    import reproduce_mac_ocr_failures as m77

    with tempfile.TemporaryDirectory() as td:
        rep = m77.run_reproduction(Path(td) / "m77.json")
    assert rep["allTargetedFailuresRecovered"] is True
    for c in rep["targetedMacFailures"]:
        assert c["recoveredExactMatch"] is True, c
        assert "tesseract" in c["attemptedBackends"]
    ho = rep["heldOutDocs150To173"]
    assert ho["exactAmountAccuracy"] >= 0.98, ho
    assert ho["highConfidenceIncorrectCount"] == 0, ho


def test_m81_confidence_calibration_isotonic_and_wilson_ci() -> None:
    """M81: Fit calibrator on dev+val only, verify monotonicity, syntax penalty, ECE, and Wilson CI."""
    dev_val = [
        CalibrationSample(98.0, True, True, True, True, True, "bank_statement", "tesseract") for _ in range(40)
    ] + [
        CalibrationSample(92.0, True, True, True, True, True, "invoice", "tesseract") for _ in range(18)
    ] + [
        CalibrationSample(92.0, False, False, True, True, True, "invoice", "macos-vision") for _ in range(2)
    ] + [
        CalibrationSample(62.0, False, False, True, False, False, "receipt", "tesseract") for _ in range(10)
    ] + [
        CalibrationSample(62.0, True, True, True, True, False, "receipt", "tesseract") for _ in range(5)
    ]
    cal = FinancialConfidenceCalibrator()
    fit_info = cal.fit(dev_val)
    assert fit_info["fittedOnSamples"] == len(dev_val)
    assert cal.calibrate(98.0) > cal.calibrate(62.0)
    assert cal.calibrate(98.0, has_syntax_anomaly=True) <= 68.0

    ev = cal.evaluate(dev_val)
    assert 0.0 <= ev["expectedCalibrationError"] <= 0.25
    assert ev["correctAbstentions"] == 10
    lo, hi = wilson_confidence_interval(99, 100)
    assert 0.94 <= lo <= 0.99 <= hi <= 1.0
