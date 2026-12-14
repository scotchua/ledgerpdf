"""Phase 2 Regression Tests (Milestones 54-57): DI-003, DI-005, DI-008, Financial Specialist."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.financial_ocr import (
    classify_and_assess_financial_token,
    rank_candidates_by_arithmetic_reconciliation,
)
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.ocr_evaluation import (
    ExpectedOcrAmount,
    FinancialOcrEvaluationReport,
    RecognizedOcrAmount,
    evaluate_financial_ocr_document,
    extract_recognized_amounts_from_ocr_page,
)


def _make_scanned_8175_pdf(tmp_path: Path, amount_text: str = "$8,175.00") -> Path:
    """Create a genuine image-only scanned PDF containing an accounting line with $8,175.00."""
    vec_pdf = tmp_path / "vec_8175.pdf"
    c = canvas.Canvas(str(vec_pdf), pagesize=letter)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, 700, "Audit Confirmation Schedule")
    c.setFont("Helvetica", 14)
    c.drawString(72, 660, f"Accounts Receivable Balance: {amount_text}")
    c.drawString(72, 630, "Prior Period Adjustment: ($1,250.50)")
    c.showPage()
    c.save()

    scan_pdf = tmp_path / "scanned_8175.pdf"
    with pdfium.PdfDocument(str(vec_pdf)) as doc:
        pil_img = doc[0].render(scale=200.0 / 72.0).to_pil().convert("RGB")
        pil_img.save(str(scan_pdf), "PDF", resolution=200.0)
    return scan_pdf


def test_di005_auto_backend_recovers_when_macos_vision_returns_empty_on_8175_fixture(tmp_path: Path) -> None:
    """DI-005: When backend='auto' and macos-vision returns empty text on an $8,175.00 scan,
    engine MUST automatically retry Tesseract, recover '$8,175.00', and record full provenance!
    Explicit backend='macos-vision' on non-macOS must still raise OCR_BACKEND_UNAVAILABLE.
    """
    scan_pdf = _make_scanned_8175_pdf(tmp_path, "$8,175.00")

    def fake_available_backends(*, onnx_model_path=None):
        return [
            {"name": "macos-vision", "available": True, "note": "simulated"},
            {"name": "tesseract", "available": True, "note": "local"},
            {"name": "onnxruntime", "available": False, "note": "no model"},
            {"name": "windows-ocr", "available": False, "note": "not windows"},
        ]

    def fake_vision_read(_png_path: str):
        # Reproduce exact Codex macOS finding: Vision returns empty list on $8,175.00 fixture
        return [], None

    with (
        patch("workpaper_engine.document_intelligence.ocr_engine.available_ocr_backends", side_effect=fake_available_backends),
        patch("workpaper_engine.ocr_vision.read", side_effect=fake_vision_read),
    ):
        res = ocr_pdf(str(scan_pdf), options=OcrOptions(backend="auto", preserve_native_text=False))
        pg = res["pages"][0]
        d = pg.to_dict()
        assert "$8,175.00" in pg.text, f"Expected $8,175.00 recovered, got: {pg.text!r}"
        assert d["requestedBackend"] == "auto"
        assert d["attemptedBackends"] == ["macos-vision", "tesseract"]
        assert d["selectedBackend"] == "tesseract"
        assert d["retryReason"] == "macos-vision_returned_empty_text_on_inked_page"
        assert len(d["alternativeResults"]) == 2
        assert d["alternativeResults"][0]["backend"] == "macos-vision"
        assert d["alternativeResults"][0]["wordCount"] == 0
        assert d["alternativeResults"][1]["backend"] == "tesseract"
        assert d["alternativeResults"][1]["wordCount"] >= 4

    # Explicit unavailable backend request MUST still strictly refuse silent fallback
    try:
        ocr_pdf(str(scan_pdf), options=OcrOptions(backend="windows-ocr", preserve_native_text=False))
        raise AssertionError("Expected OCR_BACKEND_UNAVAILABLE for explicit unavailable backend")
    except DocumentIntelligenceError as exc:
        assert exc.code == "OCR_BACKEND_UNAVAILABLE"


def test_di008_strict_financial_ocr_evaluator_rejects_4420_vs_4490_despite_matching_headings() -> None:
    """DI-008: A recognized heading ('Audit', 'Balance', '$') MUST NEVER hide a wrong amount ($4,420.75 vs $4,490.75)."""
    rep = FinancialOcrEvaluationReport()
    evaluate_financial_ocr_document(
        rep,
        doc_id="codex_4420_vs_4490",
        expected_text="Audit Confirmation #1 Balance $4,420.75",
        recognized_text="Audit Confirmation #1 Balance $4,490.75",
        expected_amounts=[ExpectedOcrAmount(raw="$4,420.75", value=Decimal("4420.75"), expect_thousands=True)],
        recognized_amounts=[RecognizedOcrAmount(raw="$4,490.75", confidence=91.0, abstained=False)],
    )
    d = rep.to_dict()
    assert d["exactAmountMatches"] == 0
    assert d["normalizedAmountMatches"] == 0
    assert d["highConfidenceIncorrectCount"] == 1
    assert d["der"] > 0.0
    assert d["failureCount"] == 1
    assert d["sampleFailures"][0]["expected"] == "$4,420.75"
    assert d["sampleFailures"][0]["recognized"] == "$4,490.75"


def test_milestone56_financial_specialist_confusables_and_non_mutating_reconciliation() -> None:
    """M56: Detects confusable digits/letters & ranks arithmetic candidates WITHOUT ever silently mutating numbers."""
    a_conf = classify_and_assess_financial_token("$4,42O.75", confidence=84.0)
    assert a_conf.suspicious is True
    assert a_conf.silent_mutation_applied is False
    assert a_conf.original_text == "$4,42O.75"
    assert any(c.text == "$4,420.75" and c.parsed_decimal == Decimal("4420.75") for c in a_conf.proposed_candidates)

    a_comma = classify_and_assess_financial_token("$1,250,50", confidence=80.0)
    assert "comma_instead_of_decimal" in a_comma.confusable_flags
    assert any(c.parsed_decimal == Decimal("1250.50") for c in a_comma.proposed_candidates)

    # Arithmetic reconciliation ranks $4,490.75 -> $4,420.75 candidate without mutating original
    line1 = classify_and_assess_financial_token("$1,000.00", confidence=96.0)
    line2 = classify_and_assess_financial_token("$4,490.75", confidence=74.0)  # misread 2->9
    stated = classify_and_assess_financial_token("$5,420.75", confidence=97.0)
    rec = rank_candidates_by_arithmetic_reconciliation([line1, line2], stated)
    assert rec["balanced"] is False
    assert rec["silentMutationApplied"] is False
    assert line2.original_text == "$4,490.75"  # NEVER silently mutated!
    assert line2.parsed_decimal == Decimal("4490.75")
    assert any(p["proposedText"] == "$4,420.75" and p["requiresHumanReview"] is True for p in rec["proposals"])


def test_di003_clean_scanned_financial_amounts_accuracy(tmp_path: Path) -> None:
    """DI-003: Clean scanned accounting PDF recovers positive and parenthesized negative amounts with 100% precision."""
    scan_pdf = _make_scanned_8175_pdf(tmp_path, "$8,175.00")
    res = ocr_pdf(str(scan_pdf), options=OcrOptions(preserve_native_text=False))
    pg = res["pages"][0]
    rec_amts = extract_recognized_amounts_from_ocr_page(pg)

    rep = FinancialOcrEvaluationReport()
    evaluate_financial_ocr_document(
        rep,
        doc_id="clean_scan_8175",
        expected_text="Audit Confirmation Schedule Accounts Receivable Balance: $8,175.00 Prior Period Adjustment: ($1,250.50)",
        recognized_text=pg.text,
        expected_amounts=[
            ExpectedOcrAmount(raw="$8,175.00", value=Decimal("8175.00"), expect_thousands=True),
            ExpectedOcrAmount(raw="($1,250.50)", value=Decimal("-1250.50"), expect_thousands=True, expect_parens=True),
        ],
        recognized_amounts=rec_amts,
    )
    d = rep.to_dict()
    assert d["normalizedAmountMatches"] == 2, f"Expected 2/2 amounts, got {d}"
    assert d["signAccuracy"] == 1.0
    assert d["accountingParensAccuracy"] == 1.0
    assert d["highConfidenceIncorrectCount"] == 0
