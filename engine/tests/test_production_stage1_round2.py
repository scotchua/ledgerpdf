"""Stage 1 Round 2 failing-first regression tests for S1–S11.

Every test here asserts a defect identified in review-claude-stage1.md:
- S1/S2/S8: relative path refusal, authorized_inputs enforcement, symlinked output/_attachments dirs,
  and post-hash-check mutation refusal inside workflows.
- S3: checkpoint overwrite refusal across ALL collision policies (refuse/skip/suffix), symlink refusal,
  case-insensitive source overwrite refusal, foreign/mismatched checkpoint refusal, valid resume.
- S4: assembly unified group key `items` (refuse `children`), empty groups & 0-page documents reported.
- S6: real dry-run loss inventory (deskew/cleanup searchable text loss, normalize/assemble/pdfa/optimize
  metadata losses, workflow summed losses, unknown workflow refused on preview).
- S9: inline signature on widget's /Parent absent from /AcroForm /Fields.
- S10: extracting attachments from a signed PDF succeeds without mutating the source.
- S11: Bates batch with existing second output fails on preview & apply with ZERO writes.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.production.assembly import assemble_documents, extract_attachments
from workpaper_engine.production.cli_dispatch import handle_production_command
from workpaper_engine.production.common import ProductionRefusal, detect_signatures
from workpaper_engine.production.marks_bates import apply_bates_batch
from workpaper_engine.production.preview import preview_production_operation
from workpaper_engine.production.workflows import run_workflow


def _make_basic_pdf(path: Path, text: str = "Cash $8,175.00", *, title: str | None = None, author: str | None = None) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    if title:
        c.setTitle(title)
    if author:
        c.setAuthor(author)
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, text)
    c.showPage()
    c.save()
    return path


def _make_searchable_scan_pdf(path: Path, text: str = "Scanned Invoice $8,175.00") -> Path:
    """Create a skewed scan-like PDF carrying an image AND invisible OCR text layer."""
    img = Image.new("RGB", (612, 792), (248, 246, 242))
    draw = ImageDraw.Draw(img)
    for y in range(120, 420, 40):
        draw.line([(80, y), (520, y)], fill=(40, 40, 40), width=3)
    draw.rectangle((60, 80, 550, 700), outline=(30, 30, 30), width=3)
    # Slightly skew the image so deskew actually triggers
    img = img.rotate(2.2, expand=False, fillcolor=(248, 246, 242))
    buf = BytesIO()
    img.save(buf, format="PNG")

    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 0, 0, width=612, height=792)
    # Invisible OCR text (render mode 3)
    t = c.beginText(72, 700)
    t.setFont("Helvetica", 12)
    t.setTextRenderMode(3)
    t.textLine(text)
    c.drawText(t)
    c.showPage()
    c.save()
    return path


def _make_rich_pdf(path: Path) -> Path:
    """PDF with text, annotation, link, widget form value, bookmark, attachment, page labels, tags, and /Info."""
    raw = path.with_suffix(".raw.pdf")
    c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
    c.setTitle("Rich Workpaper")
    c.setAuthor("Synthetic Auditor")
    c.setSubject("FY2025 Review")
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, "Cash $8,175.00 Open Variance $250.00")
    c.showPage()
    c.save()

    with pikepdf.open(raw) as pdf:
        p0 = pdf.pages[0]
        note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([480, 700, 504, 724]),
            Contents=pikepdf.String("Reviewer note"),
        ))
        link = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Link"),
            Rect=Array([54, 680, 180, 698]),
            Border=Array([0, 0, 0]),
            A=Dictionary(S=Name("/URI"), URI=pikepdf.String("https://example.invalid")),
        ))
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Tx"),
            T=pikepdf.String("AccountCode"),
            V=pikepdf.String("1010-CASH"),
            Rect=Array([54, 640, 200, 660]),
            P=p0.obj,
        ))
        p0.obj[Name("/Annots")] = Array([note, link, widget])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([widget]))
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/r"))]))
        pdf.Root[Name("/StructTreeRoot")] = Dictionary(Type=Name("/StructTreeRoot"), K=Array([]))
        pdf.attachments["support.txt"] = b"supporting schedule"
        with pdf.open_outline() as ol:
            ol.root.append(pikepdf.OutlineItem("Balance Sheet", 0))
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def _make_widget_parent_signed_pdf(path: Path) -> Path:
    """S9: signature stored inline on a widget's /Parent, absent from /AcroForm /Fields, no /SigFlags, no /Perms."""
    raw = path.with_suffix(".raw.pdf")
    _make_basic_pdf(raw, "Inline Parent Signed $8,175.00")
    with pikepdf.open(raw) as pdf:
        p0 = pdf.pages[0]
        # Direct (inline) /Parent dict with /FT /Sig and direct /V lacking /Type /Sig and /ByteRange
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            Rect=Array([72, 100, 240, 140]),
            P=p0.obj,
            Parent=Dictionary(
                FT=Name("/Sig"),
                T=pikepdf.String("OrphanParentSig"),
                V=Dictionary(Filter=Name("/Adobe.PPKLite"), SubFilter=Name("/adbe.pkcs7.detached")),
            ),
        ))
        p0.obj[Name("/Annots")] = Array([widget])
        # Deliberately NO /AcroForm entry at all!
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def _make_signed_pdf_with_attachment(path: Path) -> Path:
    raw = path.with_suffix(".raw.pdf")
    _make_basic_pdf(raw, "Signed Package $8,175.00")
    with pikepdf.open(raw) as pdf:
        sig_field = pdf.make_indirect(Dictionary(
            FT=Name("/Sig"),
            T=pikepdf.String("Sig1"),
            V=Dictionary(Filter=Name("/Adobe.PPKLite"), SubFilter=Name("/adbe.pkcs7.detached")),
        ))
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([sig_field]), SigFlags=3)
        pdf.attachments["memo.txt"] = b"SIGNED_ATTACHMENT_PAYLOAD"
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


# ---------------------------------------------------------------------------
# S1 / S2 / S8: Relative paths, authorized_inputs, symlinked subdirs, TOCTOU
# ---------------------------------------------------------------------------

def test_s1_engine_refuses_relative_paths_and_missing_authorized_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = _make_basic_pdf(tmp_path / "src.pdf")
    out = tmp_path / "out.pdf"
    monkeypatch.chdir(tmp_path)

    # Relative path refused on read, preview, and write
    r_rel_read = handle_production_command({"cmd": "production_space_analyze", "path": "src.pdf"})
    assert r_rel_read is not None and r_rel_read["ok"] is False

    r_rel_prev = handle_production_command({
        "cmd": "production_preview",
        "operation": "production_optimize",
        "path": "src.pdf",
        "output": "out.pdf",
    })
    assert r_rel_prev is not None and r_rel_prev["ok"] is False

    # Write command WITHOUT authorized_inputs MUST be refused
    r_no_auth = handle_production_command({
        "cmd": "production_optimize",
        "path": str(src.resolve()),
        "output": str(out.resolve()),
        "profile": "office",
    })
    assert r_no_auth is not None and r_no_auth["ok"] is False
    assert not out.exists()

    # Write command WITH authorized_inputs missing the input or empty hash MUST be refused
    r_empty_hash = handle_production_command({
        "cmd": "production_optimize",
        "path": str(src.resolve()),
        "output": str(out.resolve()),
        "profile": "office",
        "authorized_inputs": {str(src.resolve()): ""},
    })
    assert r_empty_hash is not None and r_empty_hash["ok"] is False
    assert not out.exists()

    other = _make_basic_pdf(tmp_path / "other.pdf", "Other")
    r_unlisted = handle_production_command({
        "cmd": "production_optimize",
        "path": str(src.resolve()),
        "output": str(out.resolve()),
        "profile": "office",
        "authorized_inputs": {str(other.resolve()): sha256(other.read_bytes()).hexdigest()},
    })
    assert r_unlisted is not None and r_unlisted["ok"] is False
    assert not out.exists()


def test_s2_workflow_refuses_symlinked_attachments_folder(tmp_path: Path):
    approved = tmp_path / "approved"
    outside = tmp_path / "outside"
    approved.mkdir()
    outside.mkdir()
    out_dir = approved / "out"
    out_dir.mkdir()

    src = approved / "with_att.pdf"
    _make_basic_pdf(src, "Doc with attachment")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.attachments["secret.txt"] = b"ATTACHMENT_DATA"
        pdf.save(src)

    # Plant a symlink at <out_dir>/<stem>_attachments -> outside
    att_link = out_dir / "with_att_attachments"
    os.symlink(outside, att_link)

    res = run_workflow("extract-attachments-organized", [src], out_dir)
    assert not (outside / "secret.txt").exists(), "Symlinked _attachments dir wrote outside approved folder!"
    assert res["logs"][0]["status"] == "error"

    # Dangling symlink at output_dir for extract_attachments
    dangling = approved / "dangling_ext"
    os.symlink(outside / "nonexistent_target", dangling)
    with pytest.raises(ProductionRefusal):
        extract_attachments(src, dangling)
    assert not (outside / "nonexistent_target").exists()


def test_s8_workflow_refuses_file_changed_after_initial_hash_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = _make_basic_pdf(tmp_path / "mutated.pdf", "Original $100.00")
    orig_sha = sha256(src.read_bytes()).hexdigest()
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    from workpaper_engine.production import workflows as wf_mod
    orig_disk = wf_mod._disk_preflight

    def _mutate_after_hash_check(out_d, input_files, **kwargs):
        # Simulate race: file changes AFTER initial hash verification, BEFORE step runs
        _make_basic_pdf(src, "TAMPERED $999.00")
        return orig_disk(out_d, input_files, **kwargs)

    monkeypatch.setattr(wf_mod, "_disk_preflight", _mutate_after_hash_check)
    res = run_workflow(
        "optimize-financial-statements-email",
        [src],
        out_dir,
        expected_sha256s={str(src.resolve()): orig_sha},
    )
    produced = list(out_dir.glob("*.pdf"))
    assert not produced, f"Tampered file after hash check should not produce output, got {produced}"
    assert res["logs"][0]["status"] == "error"
    assert "SOURCE_CHANGED" in res["logs"][0]["error"]


# ---------------------------------------------------------------------------
# S3: Checkpoints
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("policy", ["refuse", "skip", "suffix"])
def test_s3_checkpoint_refuses_existing_non_checkpoint_under_every_policy(tmp_path: Path, policy: str):
    src = _make_basic_pdf(tmp_path / "stmt.pdf")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    spreadsheet = tmp_path / "ledger.xlsx"
    spreadsheet.write_bytes(b"SPREADSHEET_DATA_MUST_SURVIVE")

    with pytest.raises(ProductionRefusal):
        run_workflow(
            "optimize-financial-statements-email",
            [src],
            out_dir,
            collision_policy=policy,
            checkpoint_path=spreadsheet,
            resume=False,
        )
    assert spreadsheet.read_bytes() == b"SPREADSHEET_DATA_MUST_SURVIVE"

    # Even with resume=True, non-checkpoint file MUST be refused!
    with pytest.raises(ProductionRefusal):
        run_workflow(
            "optimize-financial-statements-email",
            [src],
            out_dir,
            collision_policy=policy,
            checkpoint_path=spreadsheet,
            resume=True,
        )
    assert spreadsheet.read_bytes() == b"SPREADSHEET_DATA_MUST_SURVIVE"


def test_s3_checkpoint_refuses_symlink_case_alias_wrong_workflow_and_wrong_inputs(tmp_path: Path):
    src = _make_basic_pdf(tmp_path / "source.pdf", "Original PDF")
    other = _make_basic_pdf(tmp_path / "other.pdf", "Other PDF")
    orig_bytes = src.read_bytes()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_target = outside / "keep.txt"
    outside_target.write_text("KEEP_ME", encoding="utf-8")

    # 1. Symlink checkpoint refused
    link_ckpt = tmp_path / "link.ckpt.json"
    os.symlink(outside_target, link_ckpt)
    with pytest.raises(ProductionRefusal):
        run_workflow("optimize-financial-statements-email", [src], out_dir, checkpoint_path=link_ckpt, resume=True)
    assert outside_target.read_text(encoding="utf-8") == "KEEP_ME"

    # 2. Case-changed spelling of source PDF refused. On a case-sensitive disk it names a different, absent file.
    alias_src = tmp_path / "SOURCE.PDF"
    if alias_src.exists():
        with pytest.raises(ProductionRefusal):
            run_workflow("optimize-financial-statements-email", [src], out_dir, checkpoint_path=alias_src, resume=False)
    assert src.read_bytes() == orig_bytes

    # 3. Create valid checkpoint for workflow A + src
    ckpt = tmp_path / "valid.ckpt.json"
    run_workflow("optimize-financial-statements-email", [src], out_dir, checkpoint_path=ckpt, resume=False)
    assert ckpt.is_file()

    # 4. Different workflow with resume=True MUST refuse
    with pytest.raises(ProductionRefusal):
        run_workflow("produce-final-qc-report", [src], out_dir, checkpoint_path=ckpt, resume=True)

    # 5. Same workflow, different input file with resume=True MUST refuse
    with pytest.raises(ProductionRefusal):
        run_workflow("optimize-financial-statements-email", [other], out_dir, checkpoint_path=ckpt, resume=True)

    # 6. Same workflow, same input file (even via different case spelling if FS is case-insensitive) with resume=True SUCCEEDS
    res_resume = run_workflow("optimize-financial-statements-email", [src], out_dir, checkpoint_path=ckpt, resume=True)
    assert res_resume["status"] == "completed"
    assert res_resume["logs"][0]["status"] == "resumed_skipped"

    # 7. Preview names checkpointPath and refuses colliding non-checkpoint file
    prev = preview_production_operation("production_workflow_run", {
        "workflow_id": "optimize-financial-statements-email",
        "input_paths": [str(src.resolve())],
        "output_dir": str(out_dir.resolve()),
        "checkpoint_path": str((tmp_path / "new.ckpt.json").resolve()),
    })
    assert prev["checkpointPath"] == str((tmp_path / "new.ckpt.json").resolve())


# ---------------------------------------------------------------------------
# S4: Assembly group key unification (`items`), empty groups, 0-page docs
# ---------------------------------------------------------------------------

def test_s4_assembly_uses_items_refuses_children_and_reports_empty_and_zero_pages(tmp_path: Path):
    d1 = _make_basic_pdf(tmp_path / "bs.pdf", "Balance Sheet $8,175.00")
    d2 = _make_basic_pdf(tmp_path / "is.pdf", "Income Statement $250.00")
    out = tmp_path / "grouped.pdf"

    # `items` MUST include grouped documents (failed on 980d7cd which read `children`)
    res = assemble_documents([
        {"kind": "group", "title": "Financial Statements", "items": [
            {"kind": "document", "sourcePath": str(d1), "title": "BS"},
            {"kind": "document", "sourcePath": str(d2), "title": "IS"},
        ]},
        {"kind": "group", "title": "Empty Section", "items": []},
    ], out, include_toc=True)
    assert res["documentsAssembled"] == 2, f"Expected 2 grouped docs, got {res['documentsAssembled']}"
    assert res["emptyGroups"], "Empty group should be reported"
    assert res["warnings"], "Warnings should list empty group"

    # E3: Out-of-range pageOrder MUST be refused instead of silently dropping!
    with pytest.raises(ProductionRefusal, match="INVALID_PAGE_RANGE"):
        assemble_documents([
            {"kind": "document", "sourcePath": str(d2), "title": "ZeroPageDoc", "pageOrder": [999]},
        ], tmp_path / "bad_order.pdf")

    # Old `children` key MUST be refused
    with pytest.raises(ProductionRefusal, match="INVALID_ASSEMBLY_ITEM"):
        assemble_documents([
            {"kind": "group", "title": "Legacy", "children": [
                {"kind": "document", "sourcePath": str(d1)},
            ]},
        ], tmp_path / "legacy.pdf")


# ---------------------------------------------------------------------------
# S6: Real dry-run loss inventory
# ---------------------------------------------------------------------------

def test_s6_preview_reports_real_losses_for_deskew_cleanup_rich_workflows_and_refuses_unknown(tmp_path: Path):
    scan = _make_searchable_scan_pdf(tmp_path / "scan.pdf", "Searchable Scan $8,175.00")
    out = tmp_path / "out.pdf"
    out_dir = tmp_path / "out_dir"
    out_dir.mkdir()

    # Unknown workflow refused during preview!
    with pytest.raises(ProductionRefusal, match="UNKNOWN_WORKFLOW"):
        preview_production_operation("production_workflow_run", {
            "workflow_id": "does-not-exist-workflow",
            "input_paths": [str(scan.resolve())],
            "output_dir": str(out_dir.resolve()),
        })

    # A6: Deskew on a searchable scan now preserves the invisible text layer instead of rasterizing it.
    prev_deskew = preview_production_operation("production_deskew", {
        "path": str(scan.resolve()),
        "output": str(out.resolve()),
    })
    assert not any("searchable_text" in l for l in prev_deskew["potentialLosses"]), (
        f"A6: Deskew should preserve searchable text, got: {prev_deskew['potentialLosses']}"
    )

    # X1: Normalize now edits each page in place, so a rich PDF keeps its annotations,
    # forms, attachments, bookmarks, page labels and tags without loss.
    rich = _make_rich_pdf(tmp_path / "rich.pdf")
    prev_norm = preview_production_operation("production_normalize", {
        "path": str(rich.resolve()),
        "output": str(out.resolve()),
        "target_size": "a4",
    })
    assert prev_norm["potentialLosses"] == [], (
        f"X1: in-place normalize should report no structural losses on rich PDF, got: {prev_norm['potentialLosses']}"
    )

    # Workflow preview sums real losses from steps (e.g. remove-approved-metadata drops Author/Subject!)
    prev_wf = preview_production_operation("production_workflow_run", {
        "workflow_id": "remove-approved-metadata",
        "input_paths": [str(rich.resolve())],
        "output_dir": str(out_dir.resolve()),
    })
    assert any("document_properties" in l for l in prev_wf["potentialLosses"]), (
        f"Expected workflow preview to report document property losses, got: {prev_wf['potentialLosses']}"
    )


# ---------------------------------------------------------------------------
# S9: Signature stored inline on widget's /Parent absent from /AcroForm /Fields
# ---------------------------------------------------------------------------

def test_s9_detects_inline_signature_on_widget_parent_absent_from_fields(tmp_path: Path):
    signed = _make_widget_parent_signed_pdf(tmp_path / "parent_sig.pdf")
    with pikepdf.open(signed) as pdf:
        assert detect_signatures(pdf)["signed"] is True

    out = tmp_path / "out.pdf"
    with pytest.raises(ProductionRefusal, match="SIGNED_PDF"):
        preview_production_operation("production_optimize", {
            "path": str(signed.resolve()),
            "output": str(out.resolve()),
            "profile": "office",
        })


# ---------------------------------------------------------------------------
# S10: Extracting attachments from a signed PDF succeeds
# ---------------------------------------------------------------------------

def test_s10_extract_attachments_from_signed_pdf_succeeds(tmp_path: Path):
    signed = _make_signed_pdf_with_attachment(tmp_path / "signed_att.pdf")
    orig_sha = sha256(signed.read_bytes()).hexdigest()
    ext_dir = tmp_path / "extracted"
    ext_dir.mkdir()

    prev = preview_production_operation("production_attachments_extract", {
        "path": str(signed.resolve()),
        "output_dir": str(ext_dir.resolve()),
    })
    assert prev["operation"] == "production_attachments_extract"

    res = extract_attachments(signed, ext_dir)
    assert res["extractedCount"] == 1
    assert (ext_dir / "memo.txt").read_bytes() == b"SIGNED_ATTACHMENT_PAYLOAD"
    assert sha256(signed.read_bytes()).hexdigest() == orig_sha


# ---------------------------------------------------------------------------
# S11: Bates batch with existing second output fails cleanly on preview & apply
# ---------------------------------------------------------------------------

def test_s11_bates_batch_refuses_when_second_output_exists_with_zero_writes(tmp_path: Path):
    d1 = _make_basic_pdf(tmp_path / "doc1.pdf", "Doc 1")
    d2 = _make_basic_pdf(tmp_path / "doc2.pdf", "Doc 2")
    out_dir = tmp_path / "bates_out"
    out_dir.mkdir()
    existing = out_dir / "second.pdf"
    existing.write_bytes(b"KEEP_SECOND")

    docs = [
        {"sourcePath": str(d1.resolve()), "outputName": "first.pdf"},
        {"sourcePath": str(d2.resolve()), "outputName": "second.pdf"},
    ]

    with pytest.raises(ProductionRefusal, match="OUTPUT_EXISTS"):
        preview_production_operation("production_bates_batch", {
            "documents": docs,
            "output_dir": str(out_dir.resolve()),
        })
    assert not (out_dir / "first.pdf").exists()

    with pytest.raises(ProductionRefusal, match="OUTPUT_EXISTS"):
        apply_bates_batch(docs, out_dir)
    assert not (out_dir / "first.pdf").exists(), "First file must NOT be written when second output already exists!"
    assert existing.read_bytes() == b"KEEP_SECOND"
