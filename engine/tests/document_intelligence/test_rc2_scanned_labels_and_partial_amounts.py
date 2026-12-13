"""RC2 surgical corrections.

1. Opt-in scanned-label comparison in money verification: case-only label differences from OCR
   are accepted only when unambiguous, counted separately and audited; strict stays the default.
2. Partial / malformed AMBIGUOUS amount evidence (e.g. slash-damaged `$66,56/./5`) never emits a
   trusted exactDecimal; raw values and alternatives stay available for audit.
"""

from __future__ import annotations

import json
from decimal import Decimal

import openpyxl

from workpaper_engine.document_intelligence.financial_consensus import (
    EXACT_DECIMAL_WITHHELD_REASON,
    EngineObservation,
    compute_financial_consensus,
)
from workpaper_engine.document_intelligence.money_verification import (
    ExpectedScheduleRow,
    ScheduleVerification,
    _differs_by_case_only,
    verify_reopened_schedule,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sheet(rows: list[list[object]]):
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    return ws


A1 = Decimal("23456.78")
A2 = Decimal("9876.54")
TOT = A1 + A2

EXPECTED = [
    ExpectedScheduleRow("Advisory Services", (A1,)),
    ExpectedScheduleRow("Compliance Review", (A2,)),
    ExpectedScheduleRow("Total Fees", (TOT,)),
]


def _ocr_sheet(first_label: str = "Advisory services"):
    return _sheet([
        [first_label, float(A1)],
        ["Compliance Review", float(A2)],
        ["Total Fees", float(TOT)],
    ])


# ---------------------------------------------------------------------------
# Problem one: scanned-label comparison
# ---------------------------------------------------------------------------

def test_strict_default_still_rejects_case_only_label_and_output_is_unchanged() -> None:
    ver = verify_reopened_schedule(_ocr_sheet(), EXPECTED, first_row=1)
    assert ver.expected_cells == 6
    assert ver.verified_cells == 5
    assert not ver.passed
    assert ver.mismatches == [{
        "kind": "label_mismatch", "row": 1, "col": 1,
        "expected": "Advisory Services", "observed": "Advisory services",
    }]
    assert ver.case_only_label_cells == 0
    assert set(ver.to_dict()) == {"expectedCells", "verifiedCells", "passed", "mismatches"}


def test_scanned_labels_accept_unambiguous_case_only_difference_with_audit() -> None:
    ver = verify_reopened_schedule(_ocr_sheet(), EXPECTED, first_row=1, scanned_labels=True)
    assert ver.passed
    assert ver.expected_cells == 6
    assert ver.verified_cells == 6
    assert ver.exact_verified_cells == 5
    assert ver.case_only_label_cells == 1
    assert ver.mismatches == []
    assert ver.case_only_label_differences == [{
        "kind": "label_case_only", "row": 1, "col": 1,
        "expected": "Advisory Services", "observed": "Advisory services",
    }]
    d = ver.to_dict()
    assert d["labelComparison"] == "scanned_case_only"
    assert d["exactVerifiedCells"] == 5
    assert d["caseOnlyLabelCells"] == 1
    assert d["caseOnlyLabelDifferences"][0]["observed"] == "Advisory services"
    json.dumps(d)


def test_scanned_labels_exact_match_is_not_counted_as_case_only() -> None:
    ver = verify_reopened_schedule(_ocr_sheet("Advisory Services"), EXPECTED, first_row=1, scanned_labels=True)
    assert ver.passed
    assert ver.case_only_label_cells == 0
    assert ver.exact_verified_cells == 6


def test_scanned_labels_keep_meaningful_label_differences() -> None:
    for bad in ("Advisory  Services", "Advisory Service", "Advisory-Services", "Advisory Servlces", "Advisory Services 2"):
        ver = verify_reopened_schedule(_ocr_sheet(bad), EXPECTED, first_row=1, scanned_labels=True)
        assert not ver.passed, bad
        assert ver.case_only_label_cells == 0, bad
        assert [m["kind"] for m in ver.mismatches] == ["label_mismatch"], bad
    # A non-text label cell is never accepted.
    ver = verify_reopened_schedule(_ocr_sheet(None), EXPECTED, first_row=1, scanned_labels=True)  # type: ignore[arg-type]
    assert [m["kind"] for m in ver.mismatches] == ["label_mismatch"]


def test_case_only_relation_is_character_level() -> None:
    assert _differs_by_case_only("Advisory services", "Advisory Services")
    assert not _differs_by_case_only("Advisory Services", "Advisory Services")
    assert not _differs_by_case_only("STRASSE", "Straße")
    assert not _differs_by_case_only("Fees 1", "Fees l")
    assert not _differs_by_case_only("Café", "CAFE")


def test_scanned_labels_keep_exact_amounts_headers_and_extra_rows() -> None:
    # One cent off and text-in-value still fail.
    ws = _sheet([
        ["advisory services", float(A1 + Decimal("0.01"))],
        ["Compliance Review", str(A2)],
        ["Total Fees", float(TOT)],
    ])
    ver = verify_reopened_schedule(ws, EXPECTED, first_row=1, scanned_labels=True)
    kinds = sorted(m["kind"] for m in ver.mismatches)
    assert kinds == ["non_numeric_value", "value_mismatch"]
    assert ver.case_only_label_cells == 1
    assert not ver.passed

    # Headers stay strict.
    ws_h = _sheet([
        ["account", "Amount"],
        ["Advisory services", float(A1)],
        ["Compliance Review", float(A2)],
        ["Total Fees", float(TOT)],
    ])
    ver_h = verify_reopened_schedule(ws_h, EXPECTED, first_row=2, expected_header=["Account", "Amount"], scanned_labels=True)
    assert [m["kind"] for m in ver_h.mismatches] == ["header_mismatch"]
    assert ver_h.case_only_label_cells == 1

    # Duplicated/extra rows still fail.
    ws_x = _sheet([
        ["Advisory services", float(A1)],
        ["Compliance Review", float(A2)],
        ["Total Fees", float(TOT)],
        ["Total Fees", float(TOT)],
    ])
    ver_x = verify_reopened_schedule(ws_x, EXPECTED, first_row=1, scanned_labels=True)
    assert [m["kind"] for m in ver_x.mismatches] == ["extra_row"]


def test_scanned_labels_do_not_hide_swapped_rows() -> None:
    ws = _sheet([
        ["compliance review", float(A2)],
        ["advisory services", float(A1)],
        ["Total Fees", float(TOT)],
    ])
    ver = verify_reopened_schedule(ws, EXPECTED, first_row=1, scanned_labels=True)
    assert ver.case_only_label_cells == 0
    assert sorted(m["kind"] for m in ver.mismatches) == ["label_mismatch", "label_mismatch", "value_mismatch", "value_mismatch"]


def test_scanned_labels_collision_rows_distinguished_by_case_stay_strict() -> None:
    expected = [
        ExpectedScheduleRow("Advisory Services", (A1,)),
        ExpectedScheduleRow("Advisory services", (A2,)),
        ExpectedScheduleRow("Total Fees", (TOT,)),
    ]
    # Exact placement passes.
    ok = _sheet([["Advisory Services", float(A1)], ["Advisory services", float(A2)], ["Total Fees", float(TOT)]])
    assert verify_reopened_schedule(ok, expected, first_row=1, scanned_labels=True).passed

    # Labels swapped (case alone distinguishes them): must not be accepted.
    swapped = _sheet([["Advisory services", float(A1)], ["Advisory Services", float(A2)], ["Total Fees", float(TOT)]])
    ver = verify_reopened_schedule(swapped, expected, first_row=1, scanned_labels=True)
    assert ver.case_only_label_cells == 0
    assert [m["kind"] for m in ver.mismatches] == ["label_mismatch", "label_mismatch"]

    # Any other case variant of a colliding label is ambiguous and rejected.
    upper = _sheet([["ADVISORY SERVICES", float(A1)], ["Advisory services", float(A2)], ["total fees", float(TOT)]])
    ver_u = verify_reopened_schedule(upper, expected, first_row=1, scanned_labels=True)
    assert [m["kind"] for m in ver_u.mismatches] == ["label_mismatch"]
    # The non-colliding row may still use the opt-in.
    assert ver_u.case_only_label_cells == 1
    assert ver_u.case_only_label_differences[0]["expected"] == "Total Fees"


def test_scanned_labels_honor_sanitized_formula_labels() -> None:
    expected = [ExpectedScheduleRow("=Fees", (A1,))]
    ws = _sheet([["'=FEES", float(A1)]])
    assert not verify_reopened_schedule(ws, expected, first_row=1).passed
    ver = verify_reopened_schedule(ws, expected, first_row=1, scanned_labels=True)
    assert ver.passed and ver.case_only_label_cells == 1


def test_schedule_verification_positional_construction_still_works() -> None:
    v = ScheduleVerification(2, 2, [])
    assert v.passed
    assert v.to_dict() == {"expectedCells": 2, "verifiedCells": 2, "passed": True, "mismatches": []}


# ---------------------------------------------------------------------------
# Problem two: partial / malformed ambiguous amounts never emit exactDecimal
# ---------------------------------------------------------------------------

SLASHED = "$66,56/./5"


def _assert_withheld(rec, *, raw_texts: list[str]) -> None:
    d = rec.to_dict()
    assert rec.review_status == "AMBIGUOUS"
    assert rec.requires_human_review is True
    assert rec.exact_decimal is None
    assert d["exactDecimal"] is None
    assert rec.sign == "unknown"
    assert rec.calibrated_confidence <= 35.0
    # Raw evidence and alternatives are preserved for audit.
    assert [o["rawText"] for o in d["observations"]] == raw_texts
    assert d["alternativeInterpretations"], d
    json.dumps(d)


def test_slash_damaged_fragment_alone_is_ambiguous_without_exact_amount() -> None:
    rec = compute_financial_consensus(
        field_id="slash_alone",
        observations=[EngineObservation("macos-vision", SLASHED, 96.0, "gray", 0)],
    )
    assert rec.review_status == "AMBIGUOUS"
    assert rec.exact_decimal is None
    d = rec.to_dict()
    assert d["exactDecimal"] is None
    assert d["observations"][0]["rawText"] == SLASHED
    assert d["alternativeInterpretations"]


def test_partial_valid_peer_of_slash_damaged_fragment_is_withheld() -> None:
    # A peer that read only the leading part ("$66.56") must not become the trusted amount.
    for peer_conf in (70.0, 95.0):
        rec = compute_financial_consensus(
            field_id=f"slash_partial_{int(peer_conf)}",
            observations=[
                EngineObservation("macos-vision", SLASHED, 96.0, "gray", 0),
                EngineObservation("tesseract_roi_3x", "$66.56", peer_conf, "3x", 0),
            ],
        )
        _assert_withheld(rec, raw_texts=[SLASHED, "$66.56"])
        assert EXACT_DECIMAL_WITHHELD_REASON in rec.reasons
        assert any(r.startswith("partial_reading_truncates_malformed_peer:") for r in rec.reasons)
        # The partial reading stays visible as an audit alternative, never as exactDecimal.
        assert any(a["value"] == "66.56" for a in rec.alternative_interpretations)


def test_lenient_partial_parse_next_to_slash_damaged_fragment_is_withheld() -> None:
    rec = compute_financial_consensus(
        field_id="slash_lenient",
        observations=[
            EngineObservation("macos-vision", SLASHED, 96.0, "gray", 0),
            EngineObservation("tesseract", "$66.56*", 91.0, "gray", 0),
        ],
    )
    _assert_withheld(rec, raw_texts=[SLASHED, "$66.56*"])
    assert EXACT_DECIMAL_WITHHELD_REASON in rec.reasons
    assert any(a["value"] == "66.56" for a in rec.alternative_interpretations)


def test_unbalanced_parenthesis_partial_amount_is_withheld() -> None:
    rec = compute_financial_consensus(
        field_id="half_paren",
        observations=[EngineObservation("tesseract", "(1,250.00", 94.0, "gray", 0)],
    )
    _assert_withheld(rec, raw_texts=["(1,250.00"])


def test_genuine_backed_values_are_unaffected() -> None:
    # Two agreeing engines.
    ver = compute_financial_consensus(
        field_id="g1",
        observations=[
            EngineObservation("macos-vision", "$66,567.75", 96.0, "gray", 0),
            EngineObservation("tesseract", "$66,567.75", 95.0, "gray", 0),
        ],
    )
    assert ver.review_status == "VERIFIED" and ver.exact_decimal == Decimal("66567.75")

    # Malformed peer whose own reconstruction supports the valid value (Mac `$8.175.00`).
    rec = compute_financial_consensus(
        field_id="g2",
        observations=[
            EngineObservation("macos-vision", "$8.175.00", 96.0, "gray", 0),
            EngineObservation("tesseract", "$8,175.00", 95.0, "gray", 0),
        ],
    )
    assert rec.review_status == "REVIEW_RECOMMENDED"
    assert rec.exact_decimal == Decimal("8175.00")
    assert rec.to_dict()["exactDecimal"] == "8175.00"
    assert EXACT_DECIMAL_WITHHELD_REASON not in rec.reasons

    # Non-fatal formatting anomaly with a single interpretation.
    fn = compute_financial_consensus(
        field_id="g3",
        observations=[EngineObservation("tesseract", "$12,500.00*", 95.0, "gray", 0)],
    )
    assert fn.review_status == "REVIEW_RECOMMENDED" and fn.exact_decimal == Decimal("12500.00")

    # Trustworthy native text wins regardless of a damaged OCR observation.
    nat = compute_financial_consensus(
        field_id="g4",
        observations=[EngineObservation("macos-vision", SLASHED, 96.0, "gray", 0)],
        native_text="$66,567.75",
    )
    assert nat.review_status == "VERIFIED" and nat.exact_decimal == Decimal("66567.75")

    # Sub-cent precision preserved exactly.
    sub = compute_financial_consensus(
        field_id="g5",
        observations=[
            EngineObservation("macos-vision", "$0.0025", 96.0, "gray", 0),
            EngineObservation("tesseract", "$0.0025", 95.0, "gray", 0),
        ],
    )
    assert sub.exact_decimal == Decimal("0.0025")
