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
