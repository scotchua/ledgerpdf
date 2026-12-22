"""Tests for Stage 4 (visual/semantic diff) and Stage 5 (exact financial comparison)."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Dictionary, Name
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.revision.diff_engine import compare_aligned_pair
from workpaper_engine.revision.financial import compare_financial_schedules, parse_exact_amount


def test_exact_amount_parser_signs_parens_cr_dr_dash_blank_ocr():
    assert parse_exact_amount("$1,000.01").cents == 100001
    assert parse_exact_amount("(  250.00 )").cents == -25000
    assert parse_exact_amount("-  125.00").cents == -12500
    cr = parse_exact_amount("75.00 CR")
    assert cr.cents == 7500 and cr.dcMarker == "CR"
    dash = parse_exact_amount("—")
    assert dash.kind == "dash_unreported" and dash.cents is None
    blank = parse_exact_amount("")
    assert blank.kind == "blank" and blank.cents is None
    zero = parse_exact_amount("0.00")
    assert zero.kind == "zero" and zero.cents == 0
    ocr = parse_exact_amount("1O0.00")
    assert ocr.kind == "uncertain_ocr" and ocr.needsReview is True and ocr.cents is None


def test_financial_schedule_detects_one_cent_sign_flip_cr_dr_swapped_years_and_invalidates_waiver():
    before = [
        "Description              FY2025        FY2024",
        "Cash                     1,000.00      900.00",
        "Adjustment               -  125.00     0.00",
        "Suspense                 75.00 CR      75.00 DR",
        "Memo                     —             20.00",
        "Total                    1,200.00      1,395.00",
    ]
    after = [
        "Description              FY2024        FY2025",
        "New Preceding Row        0.00          0.00",
        "Cash                     1,000.01      900.00",
        "Adjustment               125.00        0.00",
        "Suspense                 75.00 DR      75.00 CR",
        "Memo                     0.00          20.00",
        "Total                    1,450.01      1,395.00",
    ]
    res = compare_financial_schedules(
        before, after,
        prior_waivers=[{"label": "Cash", "reason": "Prior FY2025 immateriality waiver"}],
    )
    assert res["swappedPeriodColumns"] is True
    kinds = {f["kind"] for f in res["findings"]}
    assert {"swapped_period_columns", "row_added", "one_cent_change", "sign_flip", "cr_dr_flip", "missing_vs_zero", "subtotal_changed"} <= kinds
    cash = next(f for f in res["findings"] if f.get("label") == "Cash")
    assert cash["deltaCents"] == 1
    assert cash["waiverStatus"] == "invalidated_by_new_diff"
    assert cash["humanDisposition"] is None


def test_diff_engine_detects_background_tint_invisible_text_and_js_without_executing(tmp_path: Path):
    b = tmp_path / "b.pdf"
    a = tmp_path / "a.pdf"
    cb = canvas.Canvas(str(b), pagesize=letter, invariant=1)
    cb.setFont("Helvetica", 12)
    cb.drawString(72, 700, "Same Visible Text")
    t = cb.beginText(72, 40)
    t.setTextRenderMode(3)
    t.textLine("HIDDEN_BEFORE")
    cb.drawText(t)
    cb.save()

    ca = canvas.Canvas(str(a), pagesize=letter, invariant=1)
    ca.setFillColorRGB(0.95, 0.95, 0.90)
    ca.rect(0, 0, 612, 792, fill=1, stroke=0)
    ca.setFillColorRGB(0, 0, 0)
    ca.setFont("Helvetica", 12)
    ca.drawString(72, 700, "Same Visible Text")
    t2 = ca.beginText(72, 40)
    t2.setTextRenderMode(3)
    t2.textLine("HIDDEN_AFTER")
    ca.drawText(t2)
    ca.save()

    with pikepdf.open(a, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS="app.alert('boom')")
        pdf.save(a)

    res = compare_aligned_pair(b, a, 0, 0)
    assert res["verdict"] == "changed"
    assert res["rawAppearanceChanged"] is True
    assert res["backgroundTintDetected"] is True
    assert "background_tint_compensation" in res["appliedFilters"]
    assert res["invisibleTextChanged"] is True
    assert len(res["embeddedActionsDetected"]["after"]) == 1


def test_rf9_uncommad_four_plus_digits_years_negatives_parens_and_descriptors():
    """RF-9: 1234.56 never splits into 123 + 4.56; bare years are ignored; exact cents."""
    from workpaper_engine.revision.descriptors import _AMOUNT_RE

    before = [
        "Balance Sheet 2024 2023",
        "Revenue        1234.56    1000",
        "Expense       -1234.56   (2500.00)",
        "Allowance      (1000)     $1500.50",
    ]
    after = [
        "Balance Sheet 2024 2023",
        "Revenue        2234.56    1000",
        "Expense       -2234.56   (3500.00)",
        "Allowance      (1000)     $1500.50",
    ]
    res = compare_financial_schedules(before, after)
    labels = {f.get("label") for f in res["findings"]}
    assert "Balance Sheet" not in labels, "Heading row with bare years must not produce amount findings"
    rev = next(f for f in res["findings"] if f.get("label") == "Revenue")
    assert rev["deltaCents"] == 100000, f"Expected $1,000.00 (100000 cents), got {rev['deltaCents']}"
    exp_col0 = next(f for f in res["findings"] if f.get("label") == "Expense" and f.get("columnIndex") == 0)
    exp_col1 = next(f for f in res["findings"] if f.get("label") == "Expense" and f.get("columnIndex") == 1)
    assert exp_col0["deltaCents"] == -100000
    assert exp_col1["deltaCents"] == -100000

    # Check descriptors._AMOUNT_RE does not split 1234.56
    assert _AMOUNT_RE.findall("Total 1234.56 10000") == ["1234.56", "10000"]


def test_rf10_financial_change_after_line_200_and_incomplete_flag(tmp_path: Path):
    """RF-10: diff_engine returns all extracted lines (>200) and flags truncation."""
    b = tmp_path / "long_b.pdf"
    a = tmp_path / "long_a.pdf"
    for path, tail_amt in [(b, "1000.00"), (a, "1000.01")]:
        c = canvas.Canvas(str(path), pagesize=(612, 3200), invariant=1)
        c.setFont("Helvetica", 8)
        y = 3150
        for i in range(230):
            txt = f"Row {i:03d} unchanged item"
            if i == 225:
                txt = f"Tail Cash {tail_amt}"
            c.drawString(40, y, txt)
            y -= 12
        c.showPage()
        c.save()

    diff = compare_aligned_pair(b, a, 0, 0)
    assert len(diff["beforeLines"]) >= 225
    assert len(diff["afterLines"]) >= 225
    fin = compare_financial_schedules(
        diff["beforeLines"], diff["afterLines"], text_truncated=bool(diff["textTruncated"])
    )
    assert fin["incomplete"] is False
    tail = next(f for f in fin["findings"] if f.get("label") == "Tail Cash")
    assert tail["deltaCents"] == 1

    # Explicit truncation flag propagates to financial result
    fin_inc = compare_financial_schedules([], [], text_truncated=True)
    assert fin_inc["incomplete"] is True
