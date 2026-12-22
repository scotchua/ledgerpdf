"""Failing-first tests for repairs-stages3-4-final-brief.md Commit 2 (Commit 4 overall): W1-W5."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from unittest.mock import patch

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import extract_all_text
from workpaper_engine.production.workflows import PREDEFINED_WORKFLOWS, run_workflow

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "production_validation"))


def _font() -> str:
    fn = "S34C2Vera"
    if fn not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(fn, str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    return fn


def _make_pdf(path: Path, text: str = "Cash $8,175.00", pages: int = 1) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 12)
        c.drawString(54, 720, f"{text} p{i + 1}")
        c.showPage()
    c.save()
    return path


def test_w1_nothing_to_do_status_and_dry_run_conditions(tmp_path: Path):
    """W1: Workflow skipping every file with 0 written files says 'nothing to do', not 'done'."""
    doc = _make_pdf(tmp_path / "no_att.pdf", "Plain native doc")
    out_dir = tmp_path / "w1_out"
    dry = run_workflow("extract-attachments-organized", [doc], out_dir, dry_run=True)
    assert dry["plan"][0]["conditionMet"] is False

    res = run_workflow("extract-attachments-organized", [doc], out_dir)
    assert res["runStatus"] == "nothing to do", f"W1: expected 'nothing to do', got {res['runStatus']!r}"
    assert res["writtenFiles"] == []


def test_w2_skip_policy_middle_step_collision_fails_file_and_rolls_back(tmp_path: Path):
    """W2: Under collision_policy='skip', skipping a middle step fails the file rather than claiming complete."""
    doc = _make_pdf(tmp_path / "w2_src.pdf", "Doc needing both steps")
    out_dir = tmp_path / "w2_out"
    out_dir.mkdir()
    # Pre-create the middle step output file (_s0.pdf) so step 0 collides and is skipped
    (out_dir / "w2_src_prod_s0.pdf").write_bytes(b"%PDF-1.4 EXISTING MIDDLE STEP\n")

    wf = {
        "id": "w2-two-step",
        "name": "Two step test",
        "steps": [
            {"type": "normalize", "targetSize": "letter"},
            {"type": "marks", "headerFooter": {"footer": {"center": "Page {page}"}}},
        ],
    }
    res = run_workflow(wf, [doc], out_dir, collision_policy="skip")
    assert res["failedCount"] == 1, f"W2: skipped middle step must fail file, got {res}"
    assert "w2_src.pdf" in res["failedFiles"]
    # Step 1 output must NOT have been left behind
    assert not (out_dir / "w2_src_prod_s1.pdf").exists()


def test_w3_paused_status_checkpoint_saved_flag_resume_totals_and_sigterm_rollback(tmp_path: Path):
    """W3."""
    f1 = _make_pdf(tmp_path / "w3_1.pdf", "Doc 1")
    f2 = _make_pdf(tmp_path / "w3_2.pdf", "Doc 2")
    out_dir = tmp_path / "w3_out"
    ckpt = tmp_path / "w3.ckpt.json"

    # Pausing with max_files=0 writes NO progress -> checkpointSaved must be False, runStatus == 'paused'!
    p0 = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, checkpoint_path=ckpt, max_files=0)
    assert p0["paused"] is True
    assert p0["runStatus"] == "paused", f"W3: paused run must say 'paused', got {p0['runStatus']!r}"
    assert p0["checkpointSaved"] is False, f"W3: no file finished so checkpointSaved must be False! {p0}"

    # Pausing after 1 file saves progress
    p1 = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, checkpoint_path=ckpt, max_files=1)
    assert p1["runStatus"] == "paused"
    assert p1["checkpointSaved"] is True
    assert p1["totalJobFiles"] == 2
    assert p1["totalCompletedFiles"] == 1

    # Resume reports total across entire job (2 of 2), not just the 1 file processed in run #2!
    p2 = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, checkpoint_path=ckpt, resume=True)
    assert p2["runStatus"] == "done"
    assert p2["totalJobFiles"] == 2
    assert p2["totalCompletedFiles"] == 2

    # Simulated SIGTERM (SystemExit(143)) mid-file rolls back unfinished output!
    out_sig = tmp_path / "w3_sig"
    def _boom_marks(*args, **kwargs):
        Path(args[1]).write_bytes(b"%PDF-1.4 PARTIAL")
        raise SystemExit(143)
    with patch("workpaper_engine.production.workflows.apply_production_marks", side_effect=_boom_marks):
        with pytest.raises(SystemExit):
            wf_sig = {
                "id": "w3-sig-wf",
                "name": "Sigterm rollback",
                "steps": [
                    {"type": "normalize", "targetSize": "letter"},
                    {"type": "marks", "headerFooter": {"footer": {"left": "X"}}},
                ],
            }
            run_workflow(wf_sig, [f1], out_sig)
    assert not any(out_sig.glob("*_s0.pdf")), "W3: SIGTERM must roll back step 0 output!"


def test_w4_engagement_headers_bates_manifest_and_board_packet_dividers(tmp_path: Path):
    """W4."""
    f1 = _make_pdf(tmp_path / "stmt_a.pdf", "Statement A")
    f2 = _make_pdf(tmp_path / "stmt_b.pdf", "Statement B")

    # 1. add-engagement-headers includes {date} and custom engagement name
    hdr_cfg = PREDEFINED_WORKFLOWS["add-engagement-headers"]["steps"][0]["headerFooter"]
    hdr_json = json.dumps(hdr_cfg)
    assert "{date}" in hdr_json, f"W4: add-engagement-headers must include {{date}}, got {hdr_cfg}"
    out_hdr = tmp_path / "w4_hdr"
    r_hdr = run_workflow("add-engagement-headers", [f1], out_hdr, section_title="Acme FY2026 Audit")
    hdr_pdf = Path(r_hdr["writtenFiles"][0])
    hdr_txt = "\n".join(extract_all_text(hdr_pdf.read_bytes()))
    assert "Acme FY2026 Audit" in hdr_txt
    assert "Engagement" not in hdr_txt

    # 2. apply-bates-production writes bates_manifest.json range manifest
    out_bates = tmp_path / "w4_bates"
    r_bates = run_workflow("apply-bates-production", [f1, f2], out_bates)
    manifest_p = out_bates / "bates_manifest.json"
    assert manifest_p.is_file(), "W4: apply-bates-production must write bates_manifest.json!"
    m_data = json.loads(manifest_p.read_text(encoding="utf-8"))
    assert len(m_data["documents"]) == 2
    assert r_bates.get("batesManifestPath") == str(manifest_p)

    # 3. prepare-board-meeting-packets creates section divider pages (TOC + 2 dividers + 2 docs + Index = 6 pages)
    out_brd = tmp_path / "w4_board"
    r_brd = run_workflow("prepare-board-meeting-packets", [f1, f2], out_brd)
    brd_pdf = Path(next(p for p in r_brd["writtenFiles"] if p.endswith(".pdf")))
    with pikepdf.open(str(brd_pdf)) as pdf:
        assert len(pdf.pages) >= 6, f"W4: board meeting packet missing section dividers (pages={len(pdf.pages)})!"


def test_w5_validation_runner_checks_every_page_page_count_and_annotations(tmp_path: Path):
    """W5."""
    from run_validation import verify_output_not_blank_and_matches

    two_pg = _make_pdf(tmp_path / "two_pg.pdf", "Financial Schedule", pages=2)
    with pikepdf.open(str(two_pg), allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj[Name("/Annots")] = Array([
            pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([10, 10, 30, 30]), Contents=pikepdf.String("Note")))
        ])
        pdf.save(str(two_pg))
    src_bytes = two_pg.read_bytes()

    # 1. Blanked page 2 MUST be caught!
    blank_p2 = tmp_path / "blank_p2.pdf"
    with pikepdf.open(str(two_pg)) as pdf:
        pdf.pages[1].obj[Name("/Contents")] = pdf.make_stream(b"")
        pdf.save(str(blank_p2))
    ok1, why1 = verify_output_not_blank_and_matches(src_bytes, blank_p2.read_bytes(), label="blank_p2")
    assert not ok1, f"W5: blanked page 2 was NOT caught! ({why1})"

    # 2. Dropped last page MUST be caught!
    drop_p2 = tmp_path / "drop_p2.pdf"
    with pikepdf.open(str(two_pg)) as pdf:
        del pdf.pages[1]
        pdf.save(str(drop_p2))
    ok2, why2 = verify_output_not_blank_and_matches(src_bytes, drop_p2.read_bytes(), label="drop_p2")
    assert not ok2 and "page_count" in why2, f"W5: dropped last page was NOT caught! ({ok2}, {why2})"

    # 3. Dropped annotation/mark MUST be caught!
    drop_ann = tmp_path / "drop_ann.pdf"
    with pikepdf.open(str(two_pg)) as pdf:
        del pdf.pages[0].obj["/Annots"]
        pdf.save(str(drop_ann))
    ok3, why3 = verify_output_not_blank_and_matches(src_bytes, drop_ann.read_bytes(), label="drop_ann")
    assert not ok3 and "annot" in why3, f"W5: dropped annotation was NOT caught! ({ok3}, {why3})"
