"""Phase 8 tests: all 20 predefined workflows, dry-run, pause/resume/cancel, templates, accounting binder."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path

from unittest.mock import patch

import numpy as np
import pikepdf
from PIL import Image, ImageDraw
import pytest
from reportlab.lib.pagesizes import legal, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import build_accounting_regression_binder, extract_all_text, render_page_rgb
from workpaper_engine.production.workflows import (
    PREDEFINED_WORKFLOWS,
    export_workflow_template,
    import_workflow_template,
    list_workflows,
    run_workflow,
)


def _embedded_font_mixed_doc(path: Path) -> Path:
    import reportlab
    candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
    ]
    fp = next((p for p in candidates if p.is_file()), None)
    if fp is None:
        pytest.skip("No embedded TTF test font present")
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
    if workflow_id == "create-searchable-client-package":
        with patch("workpaper_engine.production.workflows.cleanup_and_ocr_with_provenance") as mock_ocr:
            def _fake_ocr(src_p, dst_p, **kw):
                raw = Path(src_p).read_bytes()
                dst_p.write_bytes(raw)
                return {"outputPath": str(dst_p), "outputSha256": sha256(raw).hexdigest(), "pages": [], "provenance": {"ocrApplied": True}}
            mock_ocr.side_effect = _fake_ocr
            res = run_workflow(workflow_id, [src], out_dir, section_title="FY2025 Review")
            assert mock_ocr.called, "Searchable package workflow must invoke OCR for image-only scan page"
    else:
        res = run_workflow(workflow_id, [src], out_dir, section_title="FY2025 Review")
    if workflow_id == "extract-attachments-organized":
        assert res["status"] == "nothing to do"
    else:
        assert res["status"] == "completed"
    assert res["cancelled"] is False
    assert res["paused"] is False
    assert res["logs"], f"No log emitted for {workflow_id}"
    for lg in res["logs"]:
        assert lg["status"] in ("completed", "skipped_condition"), f"Workflow {workflow_id} failed: {lg}"
    # B16: Verify actual produced outputs are real & non-blank (turning steps into no-ops fails!)
    pdfs = sorted(out_dir.glob("*.pdf"))
    jsons = sorted(out_dir.glob("*.json"))
    if workflow_id not in ("extract-attachments-organized",):
        assert pdfs or jsons, f"Workflow {workflow_id} produced no output files"
    for p in pdfs:
        raw = p.read_bytes()
        with pikepdf.open(str(p)) as chk:
            assert len(chk.pages) >= 1
        arr = np.asarray(render_page_rgb(raw, 0, dpi=72).convert("L"), dtype=np.uint8)
        assert float(np.mean(arr < 240)) > 0.0005, f"Workflow {workflow_id} output {p.name} rendered blank"
    if workflow_id == "apply-bates-production":
        assert "PROD-" in "\n".join(extract_all_text(pdfs[0].read_bytes()))
    elif workflow_id == "optimize-financial-statements-email":
        assert "$8,175.00" in "\n".join(extract_all_text(pdfs[0].read_bytes()))
    elif workflow_id == "separate-blank-delimited-packets":
        assert len(list(out_dir.glob("*_packet_*.pdf"))) >= 2
    elif workflow_id == "prepare-accessibility-review-queues":
        assert len(list(out_dir.glob("*_a11y_review_queue.json"))) == 1
    elif workflow_id == "convert-mixed-sizes-uniform":
        with pikepdf.open(str(pdfs[0])) as chk:
            mb = chk.pages[0].obj["/MediaBox"]
            assert abs(float(mb[2]) - 595.28) < 5.0 or abs(float(mb[3]) - 595.28) < 5.0
    elif workflow_id == "produce-archival-copies-with-reports":
        with pikepdf.open(str(pdfs[0])) as chk:
            assert "/OutputIntents" in chk.Root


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
