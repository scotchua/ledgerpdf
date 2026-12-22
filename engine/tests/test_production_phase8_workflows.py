"""Phase 8 tests: all 20 predefined workflows, dry-run, pause/resume/cancel, templates, accounting binder."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw
import pytest
from reportlab.lib.pagesizes import legal, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import build_accounting_regression_binder
from workpaper_engine.production.workflows import (
    PREDEFINED_WORKFLOWS,
    export_workflow_template,
    import_workflow_template,
    list_workflows,
    run_workflow,
)


def _embedded_font_mixed_doc(path: Path) -> Path:
    candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
    ]
    fp = next((p for p in candidates if p.is_file()), None)
    if fp is None:
        pytest.skip("LiberationSans-Regular.ttf not present")
    if "WFTestSans" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("WFTestSans", str(fp)))

    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName="WFTestSans")
    c.setFont("WFTestSans", 11)
    c.drawString(54, 720, "Cash Balance  $8,175.00  Variance $250.00")
    c.showPage()
    # Mixed Legal page
    c.setPageSize(legal)
    c.setFont("WFTestSans", 11)
    c.drawString(54, 920, "Legal Schedule — (1,250.00)  475.25-  310.00 CR")
    c.showPage()
    # Blank separator page
    c.setPageSize(letter)
    c.showPage()
    # Scanned image page
    img = Image.new("RGB", (400, 300), (242, 240, 234))
    ImageDraw.Draw(img).text((20, 40), "RECEIPT $8,175.00", fill=(20, 20, 20))
    buf = BytesIO()
    img.save(buf, format="PNG")
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 54, 300, width=400, height=300)
    c.showPage()
    c.save()
    return path


def test_twenty_predefined_workflows_exist():
    wfs = list_workflows()
    assert len(wfs) == 20
    assert len(PREDEFINED_WORKFLOWS) == 20


@pytest.mark.parametrize("workflow_id", list(PREDEFINED_WORKFLOWS.keys()))
def test_every_predefined_workflow_executes_successfully(tmp_path: Path, workflow_id: str):
    src = _embedded_font_mixed_doc(tmp_path / "input.pdf")
    out_dir = tmp_path / f"out_{workflow_id}"
    res = run_workflow(workflow_id, [src], out_dir, section_title="FY2025 Review")
    assert res["status"] == "completed"
    assert res["cancelled"] is False
    assert res["paused"] is False
    assert res["logs"], f"No log emitted for {workflow_id}"
    for lg in res["logs"]:
        assert lg["status"] in ("completed", "skipped_condition"), f"Workflow {workflow_id} failed: {lg}"


def test_dry_run_pause_resume_cancel_and_template_roundtrip(tmp_path: Path):
    f1 = _embedded_font_mixed_doc(tmp_path / "a.pdf")
    f2 = _embedded_font_mixed_doc(tmp_path / "b.pdf")
    out_dir = tmp_path / "batch_out"

    # Dry run creates no output PDFs
    dry = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, dry_run=True)
    assert dry["dryRun"] is True
    assert len(dry["plan"]) == 2
    assert list(out_dir.glob("*.pdf")) == []

    # Pause after 1 file, then resume to process the 2nd
    ckpt = tmp_path / "ckpt.json"
    p1 = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, checkpoint_path=ckpt, max_files=1)
    assert p1["paused"] is True and p1["processedFiles"] == 1
    p2 = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, checkpoint_path=ckpt, resume=True)
    assert p2["paused"] is False and p2["processedFiles"] == 1
    assert any(lg["status"] == "resumed_skipped" for lg in p2["logs"])

    # Cancel flag
    cancel_flag = tmp_path / "cancel.flag"
    cancel_flag.write_text("stop", encoding="utf-8")
    canc = run_workflow("optimize-financial-statements-email", [f1], out_dir, cancel_flag_path=cancel_flag)
    assert canc["cancelled"] is True

    # Portable template export/import
    tpl = tmp_path / "wf.json"
    export_workflow_template({"name": "Custom QC", "steps": [{"type": "space_audit"}]}, tpl)
    loaded = import_workflow_template(tpl)
    assert loaded["name"] == "Custom QC"


def test_accounting_binder_runs_through_qc_workflow(tmp_path: Path):
    fx = build_accounting_regression_binder(tmp_path / "bfx")
    out_dir = tmp_path / "qc_out"
    res = run_workflow("produce-final-qc-report", [fx["binderPath"]], out_dir)
    assert res["status"] == "completed"
    assert res["processedFiles"] == 1
