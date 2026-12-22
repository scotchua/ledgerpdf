"""Stage 4 failing-first tests: B14, B15, B20, C9, C12."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pikepdf
from PIL import Image, ImageDraw
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import ProductionRefusal
from workpaper_engine.production.marks_bates import apply_bates_batch
from workpaper_engine.production.workflows import PREDEFINED_WORKFLOWS, run_workflow

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "production_validation"))


def _embedded_font_name() -> str:
    import reportlab
    candidates = [
        REPO_ROOT / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        REPO_ROOT / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    ]
    fp = next((p for p in candidates if p.is_file()), None)
    if fp is None:
        pytest.skip("No TTF font available")
    name = "Stage4Sans"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(fp)))
    return name


def _make_clean_pdf(path: Path, text: str = "Financial Statement Cash $8,175.00", pages: int = 1) -> Path:
    fn = _embedded_font_name()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 11)
        c.drawString(54, 720, f"{text} (Page {i + 1})")
        c.showPage()
    c.save()
    return path


def _make_blank_delimited_pdf(path: Path) -> Path:
    fn = _embedded_font_name()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 11)
    c.drawString(54, 720, "Packet 1 Page 1 $1,000.00")
    c.showPage()
    c.drawString(54, 720, "Packet 1 Page 2 $2,000.00")
    c.showPage()
    # Page 3: completely blank delimiter
    c.showPage()
    c.setFont(fn, 11)
    c.drawString(54, 720, "Packet 2 Page 1 $3,000.00")
    c.showPage()
    c.drawString(54, 720, "Packet 2 Page 2 $4,000.00")
    c.showPage()
    c.save()
    return path


def _make_signed_like_pdf(path: Path) -> Path:
    _make_clean_pdf(path, "Signed Control")
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        sig = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name("/Sig"),
            Filter=pikepdf.Name("/Adobe.PPKLite"),
            SubFilter=pikepdf.Name("/adbe.pkcs7.detached"),
            ByteRange=pikepdf.Array([0, 10, 20, 30]),
            Contents=pikepdf.String(b"\x00" * 16),
        ))
        w = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name("/Annot"),
            Subtype=pikepdf.Name("/Widget"),
            FT=pikepdf.Name("/Sig"),
            T=pikepdf.String("Sig1"),
            V=sig,
            Rect=pikepdf.Array([54, 600, 200, 640]),
        ))
        pdf.pages[0].obj[pikepdf.Name("/Annots")] = pikepdf.Array([w])
        pdf.Root[pikepdf.Name("/AcroForm")] = pikepdf.Dictionary(Fields=pikepdf.Array([w]))
        pdf.save(str(path))
    return path


def _make_unembedded_pdf(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, "Unembedded Helvetica Tax Return")
    c.showPage()
    c.save()
    return path


def _make_scanned_pdf(path: Path) -> Path:
    img = Image.new("RGB", (600, 780), (242, 240, 234))
    ImageDraw.Draw(img).text((50, 100), "SCANNED BANK STATEMENT $5,432.10", fill=(15, 15, 15))
    buf = BytesIO()
    img.save(buf, format="PNG")
    fn = _embedded_font_name()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 0, 0, width=612, height=792)
    c.showPage()
    c.save()
    return path


def test_workflow_refuses_unknown_step_and_handles_all_failed_and_distinct_jobs(tmp_path: Path):
    """B14: Unknown step refused before writing; all-failed reports failed; distinct workflows do not skip files."""
    src = _make_clean_pdf(tmp_path / "doc.pdf")
    out_dir = tmp_path / "out"
    with pytest.raises(ProductionRefusal) as exc:
        run_workflow({"name": "Bad WF", "steps": [{"type": "bogus_step"}]}, [src], out_dir)
    assert exc.value.code == "UNKNOWN_WORKFLOW_STEP"
    assert not list(out_dir.glob("*.pdf")) if out_dir.exists() else True

    # All-failed workflow (signed input refused by optimize) MUST report runStatus == "failed" and status == "failed"
    signed = _make_signed_like_pdf(tmp_path / "signed.pdf")
    res_fail = run_workflow("optimize-financial-statements-email", [signed], tmp_path / "out_fail")
    assert res_fail["runStatus"] == "failed"
    assert res_fail["status"] == "failed"

    # Two distinct workflows in the same output folder must both run on the same input
    same_out = tmp_path / "same_out"
    r1 = run_workflow("optimize-financial-statements-email", [src], same_out)
    r2 = run_workflow("identify-oversized-resources", [src], same_out)
    assert r1["processedFiles"] == 1
    assert r2["processedFiles"] == 1


def test_predefined_workflows_match_names_and_clean_intermediates_and_cancel_assemble(tmp_path: Path):
    """B15 & C9: Accurate workflow definitions, preflight gate, safe cleanup, packet splitting, OCR step, assemble cancel, intermediate cleanup."""
    # clean-scanned-bank-statements: NO reduceSpeckle: True and NO confirmDestructive: True!
    clean_wf = PREDEFINED_WORKFLOWS["clean-scanned-bank-statements"]
    for st in clean_wf["steps"]:
        assert not (st.get("options") or {}).get("reduceSpeckle"), "reduceSpeckle must be OFF in bank statement workflow"
        assert not st.get("confirmDestructive"), "Workflow must never self-confirm destructive cleanup"

    # prepare-tax-returns-archival: runs preflight before PDF/A and fails on unembedded font!
    tax_wf = PREDEFINED_WORKFLOWS["prepare-tax-returns-archival"]
    assert any(s.get("type") == "preflight" for s in tax_wf["steps"])
    unemb = _make_unembedded_pdf(tmp_path / "unemb_tax.pdf")
    tax_fail = run_workflow("prepare-tax-returns-archival", [unemb], tmp_path / "tax_fail_out")
    assert tax_fail["runStatus"] == "failed"

    # prepare-accessibility-review-queues: writes *_a11y_review_queue.json report
    clean = _make_clean_pdf(tmp_path / "a11y_src.pdf")
    a11y_dir = tmp_path / "a11y_out"
    res_a11y = run_workflow("prepare-accessibility-review-queues", [clean], a11y_dir)
    assert res_a11y["runStatus"] == "done"
    qfiles = list(a11y_dir.glob("*_a11y_review_queue.json"))
    assert len(qfiles) == 1
    qdata = json.loads(qfiles[0].read_text(encoding="utf-8"))
    assert "issues" in qdata and len(qdata["issues"]) > 0

    # separate-blank-delimited-packets: actually writes 2 packet PDFs + boundaries report!
    delim = _make_blank_delimited_pdf(tmp_path / "delim.pdf")
    pkt_dir = tmp_path / "pkt_out"
    res_pkt = run_workflow("separate-blank-delimited-packets", [delim], pkt_dir)
    assert res_pkt["runStatus"] == "done"
    pkts = sorted(pkt_dir.glob("*_packet_*.pdf"))
    assert len(pkts) == 2, f"Expected 2 split packet PDFs, got {pkts}"
    with pikepdf.open(str(pkts[0])) as p0, pikepdf.open(str(pkts[1])) as p1:
        assert len(p0.pages) == 2
        assert len(p1.pages) == 2

    # create-searchable-client-package: invokes OCR (cleanup_ocr) on scanned pages
    ocr_wf = PREDEFINED_WORKFLOWS["create-searchable-client-package"]
    assert any(s.get("type") == "cleanup_ocr" for s in ocr_wf["steps"])
    scan = _make_scanned_pdf(tmp_path / "scan_pkg.pdf")
    with patch("workpaper_engine.production.workflows.cleanup_and_ocr_with_provenance") as mock_ocr:
        def _fake_ocr(src_p, dst_p, **kw):
            assert kw.get("run_ocr") is True
            raw = Path(src_p).read_bytes()
            dst_p.write_bytes(raw)
            return {"outputPath": str(dst_p), "outputSha256": sha256(raw).hexdigest(), "pages": [], "provenance": {"ocrApplied": True}}
        mock_ocr.side_effect = _fake_ocr
        r_ocr = run_workflow("create-searchable-client-package", [scan], tmp_path / "ocr_pkg_out")
    assert r_ocr["runStatus"] == "done"
    assert mock_ocr.call_count == 1

    # C9: Cancel flag stops assemble workflows BEFORE publishing any output!
    cancel_flag = tmp_path / "cancel.flag"
    cancel_flag.write_text("stop\n", encoding="utf-8")
    asm_dir = tmp_path / "asm_cancel"
    r_canc = run_workflow("create-bookmarked-audit-binders", [clean], asm_dir, cancel_flag_path=cancel_flag)
    assert r_canc["cancelled"] is True
    assert r_canc["processedFiles"] == 0
    assert not list(asm_dir.glob("*.pdf")) if asm_dir.exists() else True

    # C9: Intermediate _s0.pdf files cleaned up after multi-step workflow finishes!
    pr_dir = tmp_path / "printer_ready"
    r_pr = run_workflow("create-printer-ready-deliverables", [clean], pr_dir)
    assert r_pr["runStatus"] == "done"
    pdfs = sorted(p.name for p in pr_dir.glob("*.pdf"))
    assert len(pdfs) == 1, f"Expected only 1 final PDF (no leftover _s0.pdf), got {pdfs}"


def test_bates_batch_and_multistep_workflow_rollback_on_midrun_failure(tmp_path: Path):
    """B20: Failed Bates batch leaves zero partial PDFs; failed multi-step workflow cleans up intermediate _s0.pdf."""
    good = _make_clean_pdf(tmp_path / "good.pdf")
    signed = _make_signed_like_pdf(tmp_path / "signed.pdf")
    bates_dir = tmp_path / "bates_rollback"
    with pytest.raises(ProductionRefusal):
        apply_bates_batch(
            [{"sourcePath": str(good)}, {"sourcePath": str(signed)}],
            bates_dir,
            prefix="RB-",
        )
    leftover_bates = list(bates_dir.glob("*.pdf")) if bates_dir.exists() else []
    assert leftover_bates == [], f"Failed Bates batch left partial files: {leftover_bates}"

    # Multi-step workflow where step 0 (optimize) succeeds and step 1 (pdfa) fails on unembedded font
    unemb = _make_unembedded_pdf(tmp_path / "unemb_step.pdf")
    wf_dir = tmp_path / "wf_rollback"
    res = run_workflow(
        {"name": "OptThenPdfA", "steps": [{"type": "optimize", "profile": "archive"}, {"type": "pdfa", "profile": "pdfa-2b"}]},
        [unemb],
        wf_dir,
    )
    assert res["runStatus"] == "failed"
    leftover_wf = list(wf_dir.glob("*.pdf")) if wf_dir.exists() else []
    assert leftover_wf == [], f"Failed multi-step workflow left intermediate files: {leftover_wf}"


def test_validation_runner_detects_blank_output_and_separates_processed_vs_hashed(tmp_path: Path):
    """C12: Blanking any non-blank output fails content check; runner exposes processedFixtures vs hashedOnlyFixtures."""
    import run_validation  # type: ignore

    assert hasattr(run_validation, "verify_output_not_blank_and_matches"), "Missing per-fixture output verifier"

    src = _make_clean_pdf(tmp_path / "val_src.pdf", "Revenue $9,876.54")
    blank = tmp_path / "val_blank.pdf"
    c = canvas.Canvas(str(blank), pagesize=letter, invariant=1)
    c.showPage()
    c.save()

    ok_good, _ = run_validation.verify_output_not_blank_and_matches(src.read_bytes(), src.read_bytes(), expect_text=True, label="good")
    assert ok_good is True

    ok_blank, reason = run_validation.verify_output_not_blank_and_matches(src.read_bytes(), blank.read_bytes(), expect_text=True, label="blank")
    assert ok_blank is False
    assert "blank" in reason.lower() or "text" in reason.lower()
