"""Round-3 regression tests for PDF editor (CLF-9, CLF-3)."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pikepdf
from pikepdf import Dictionary, Name
import pytest

from workpaper_engine.document_intelligence import platform_utils, scheduler
from workpaper_engine.document_intelligence.scheduler import (
    DocumentIntelligenceScheduler,
    SchedulerLimits,
)
from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.fonts import FontResolutionPlan
from workpaper_engine.native_editor.models import NativeEditRefusal, PageModel, Rect, TextRun
from workpaper_engine.native_editor.paragraph_editor import (
    _StyledSegment,
    _WrappedLine,
    _require_saved_styles,
    replace_paragraph_bytes,
)


def _dummy_plan(resource: str = "F1") -> FontResolutionPlan:
    return FontResolutionPlan(
        tier="exact-preservation",
        font_resource=resource,
        base_font="Helvetica",
        is_cid=False,
        char_to_code={chr(c): bytes([c]) for c in range(32, 127)},
        widths_1000={c: 500.0 for c in range(32, 127)},
        missing_width=500.0,
        code_lengths=(1,),
    )


def _make_run(
    run_id: str,
    text: str,
    left: float,
    right: float,
    baseline_y: float,
    font_size_pt: float = 12.0,
    color_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
    color_ops: tuple[tuple[str, tuple], ...] | None = None,
) -> TextRun:
    ops = color_ops if color_ops is not None else (("rg", color_rgb),)
    return TextRun(
        id=run_id,
        text=text,
        font_resource="F1",
        font_base="Helvetica",
        font_size_pt=font_size_pt,
        color_rgb=color_rgb,
        alpha=1.0,
        bbox_visual=Rect(left, baseline_y - 10.0, right, baseline_y + 2.0),
        bbox_user=(left, baseline_y - 10.0, right, baseline_y + 2.0),
        baseline_visual=(left, baseline_y),
        baseline_user=(left, baseline_y),
        angle_deg=0.0,
        stream_index=0,
        op_start=0,
        op_end=1,
        bt_op_start=0,
        et_op_end=1,
        form_chain=(),
        occurrence_path="s0",
        mcid=None,
        mcid_tag=None,
        clipped=False,
        char_space=0.0,
        word_space=0.0,
        horiz_scale=100.0,
        text_rise=0.0,
        color_ops=ops,
    )


def _make_page_model(runs: list[TextRun]) -> PageModel:
    return PageModel(
        schema_version=1,
        page_index=0,
        media_box=(0.0, 0.0, 612.0, 792.0),
        crop_box=(0.0, 0.0, 612.0, 792.0),
        rotation=0,
        user_unit=1.0,
        display_width_pt=612.0,
        display_height_pt=792.0,
        streams_count=1,
        tagged=False,
        fonts={},
        runs=runs,
        lines=[],
        paragraphs=[],
        columns=[],
        images=[],
        vectors=[],
        text_boxes=[],
        editable_objects=[],
    )


def test_clf9_scheduler_uses_current_rss_not_peak_and_accepts_after_spike_released(monkeypatch: pytest.MonkeyPatch):
    assert hasattr(platform_utils, "current_rss_mb"), "platform_utils.current_rss_mb() missing"
    cur_real = platform_utils.current_rss_mb()
    peak_real = platform_utils.peak_rss_mb()
    assert cur_real > 0.0, f"Expected live current RSS > 0 on {sys.platform}, got {cur_real}"
    assert cur_real <= peak_real + 1.0

    # Verify Windows reads WorkingSetSize (NOT PeakWorkingSetSize)
    if sys.platform != "win32":
        import types
        import ctypes as real_ctypes

        class FakeCounters:
            def __init__(self):
                self.cb = 0
                self.PeakWorkingSetSize = int(3000 * 1024 * 1024)
                self.WorkingSetSize = int(250 * 1024 * 1024)

        fake_kernel32 = MagicMock()
        fake_kernel32.GetCurrentProcess = MagicMock()
        fake_psapi = MagicMock()

        def fake_get_mem(_handle, ref, _cb):
            obj = ref._obj
            obj.PeakWorkingSetSize = int(3000 * 1024 * 1024)
            obj.WorkingSetSize = int(250 * 1024 * 1024)
            return 1

        fake_psapi.GetProcessMemoryInfo = fake_get_mem
        fake_windll = types.SimpleNamespace(kernel32=fake_kernel32, psapi=fake_psapi)
        monkeypatch.setattr(platform_utils.sys, "platform", "win32")
        monkeypatch.setattr(real_ctypes, "windll", fake_windll, raising=False)
        assert platform_utils.current_rss_mb() == 250.0
        assert platform_utils.peak_rss_mb() == 3000.0

    # Simulate a spike above limit that is subsequently released while peak stays high.
    monkeypatch.setattr(platform_utils.sys, "platform", sys.platform)
    state = {"current": 2500.0, "peak": 2500.0}
    monkeypatch.setattr(scheduler, "current_rss_mb", lambda: state["current"])
    monkeypatch.setattr(scheduler, "peak_rss_mb", lambda: state["peak"])

    with DocumentIntelligenceScheduler(SchedulerLimits(max_memory_mb=1024.0)) as sched:
        with pytest.raises(DocumentIntelligenceError) as exc_info:
            sched.submit_ocr(lambda: "blocked").result(timeout=5)
        assert exc_info.value.code == "MEMORY_CEILING_EXCEEDED"
        state["current"] = 300.0
        # Peak is STILL 2500.0, but current RSS is back under 1024.0 -> MUST accept!
        res = sched.submit_ocr(lambda: "accepted").result(timeout=5)
        assert res == "accepted"
        metrics = sched.metrics()
        assert metrics["currentRssMb"] == 300.0
        assert metrics["peakRssMb"] == 2500.0


def test_clf3_two_lines_0_4pt_apart_one_style_lost_refused():
    plan = _dummy_plan()
    red = (0.8, 0.0, 0.0)
    black = (0.0, 0.0, 0.0)
    line1 = _WrappedLine(
        segments=[_StyledSegment("Alpha", plan, 12.0, red, 1.0, (("rg", red),))],
        width_pt=40.0, height_pt=12.0, ascent_pt=9.0, descent_pt=3.0, left_x=72.0, baseline_y=100.0,
    )
    line2 = _WrappedLine(
        segments=[_StyledSegment("Alpha", plan, 12.0, red, 1.0, (("rg", red),))],
        width_pt=40.0, height_pt=12.0, ascent_pt=9.0, descent_pt=3.0, left_x=72.0, baseline_y=100.4,
    )
    # Saved line 1 kept red; saved line 2 (only 0.4 pt below) lost red and became black!
    check_model = _make_page_model([
        _make_run("r1", "Alpha", 72.0, 112.0, 100.0, 12.0, red, (("rg", red),)),
        _make_run("r2", "Alpha", 72.0, 112.0, 100.4, 12.0, black, (("rg", black),)),
    ])
    with pytest.raises(NativeEditRefusal) as exc_info:
        _require_saved_styles([line1, line2], check_model)
    assert exc_info.value.code == "TEXT_STYLE_CHANGED"


def test_clf3_short_segment_inside_longer_run_style_lost_refused():
    plan = _dummy_plan()
    red = (0.8, 0.0, 0.0)
    black = (0.0, 0.0, 0.0)
    line = _WrappedLine(
        segments=[
            _StyledSegment("catalog", plan, 12.0, red, 1.0, (("rg", red),)),
            _StyledSegment("cat", plan, 12.0, red, 1.0, (("rg", red),)),
        ],
        width_pt=100.0, height_pt=12.0, ascent_pt=9.0, descent_pt=3.0, left_x=72.0, baseline_y=100.0,
    )
    # "catalog" kept red, but the separate "cat" segment lost its red color!
    check_model = _make_page_model([
        _make_run("r1", "catalog", 72.0, 118.0, 100.0, 12.0, red, (("rg", red),)),
        _make_run("r2", "cat", 122.0, 144.0, 100.0, 12.0, black, (("rg", black),)),
    ])
    with pytest.raises(NativeEditRefusal) as exc_info:
        _require_saved_styles([line], check_model)
    assert exc_info.value.code == "TEXT_STYLE_CHANGED"


def test_clf3_large_user_unit_10000_valid_edit_not_refused():
    # Direct tolerance test: at /UserUnit 10000, rounding Tm to 4 decimals shifts visual pt by up to 0.5 pt
    # and rounding Tf to 3 decimals shifts font size by up to 5 pt.
    plan = _dummy_plan()
    red = (0.8, 0.0, 0.0)
    line = _WrappedLine(
        segments=[_StyledSegment("Alpha", plan, 120.0, red, 1.0, (("rg", red),))],
        width_pt=400.0, height_pt=120.0, ascent_pt=90.0, descent_pt=30.0, left_x=5000.0, baseline_y=10000.0,
    )
    check_model = _make_page_model([
        _make_run("r1", "Alpha", 5000.7, 5400.7, 10000.8, 124.0, red, (("rg", red),)),
    ])
    _require_saved_styles([line], check_model, user_unit=10000.0)

    # Also test a real end-to-end paragraph edit on a /UserUnit 10000 PDF
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(3, 4))
    pg.obj[Name("/UserUnit")] = 10000
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    pg.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg.Contents = pdf.make_stream(b"BT /F1 0.012 Tf 1 0 0 1 0.5 3.0 Tm (Original large unit line.) Tj ET")
    buf = BytesIO()
    pdf.save(buf)
    src_bytes = buf.getvalue()

    with pikepdf.open(BytesIO(src_bytes)) as opened:
        model = inspect_page(opened, 0)
    assert len(model.paragraphs) == 1
    para = model.paragraphs[0]

    out_bytes, meta = replace_paragraph_bytes(
        src_bytes,
        0,
        para.id,
        new_text="New large line.",
        verify_pixels=False,
    )
    assert "New large line." in meta["afterText"]
    with pikepdf.open(BytesIO(out_bytes)) as check:
        check_model = inspect_page(check, 0)
    assert "New large line." in " ".join(r.text for r in check_model.runs)
