"""Failing-first tests for repairs-stages1-2-final-brief.md Commit 2: T2-T7, T10-T12."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.assembly import add_attachment, assemble_documents
from workpaper_engine.production.common import ProductionRefusal
from workpaper_engine.production.preview import (
    _is_pid_alive,
    cleanup_stale_preview_dirs,
    diff_inventories,
    inventory_pdf_bytes,
    preview_production_operation,
)
from workpaper_engine.production.workflows import default_checkpoint_path, inspect_job_checkpoint, run_workflow


def _font() -> str:
    fn = "S12C2Vera"
    if fn not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(fn, str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    return fn


def _make_pdf(path: Path, text: str = "Cash $8,175.00", pages: int = 1) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 11)
        c.drawString(54, 720, f"{text} p{i + 1}")
        c.showPage()
    c.save()
    return path


def _make_form_pdf(path: Path, field_name: str, field_val: str) -> Path:
    _make_pdf(path, f"Form {field_val}")
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        w = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
            T=pikepdf.String(field_name), V=pikepdf.String(field_val),
            Rect=Array([54, 660, 180, 680]), P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([w])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([w]))
        pdf.save(str(path))
    return path


def _make_tagged_pdf(path: Path, lang: str, roles: list[str]) -> Path:
    _make_pdf(path, "Tagged Doc")
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/Lang")] = pikepdf.String(lang)
        pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
        sr = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
        doc_el = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=sr))
        kids = Array()
        for idx, r in enumerate(roles):
            kids.append(pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name(f"/{r}"), P=doc_el, Pg=pdf.pages[0].obj, K=idx)))
        doc_el[Name("/K")] = kids
        sr[Name("/K")] = doc_el
        sr[Name("/ParentTree")] = Dictionary(Nums=Array([0, kids]))
        pdf.Root[Name("/StructTreeRoot")] = sr
        pdf.save(str(path))
    return path


def test_loss_checker_shared_forms_tag_types_language_missing_pages_and_toc_links(tmp_path: Path):
    """T2, T3, T4, T10."""
    # T2: Merged forms with shared field name 'Total' keep both values without false loss
    f1 = _make_form_pdf(tmp_path / "f1.pdf", "Total", "100.00")
    f2 = _make_form_pdf(tmp_path / "f2.pdf", "Total", "250.00")
    p_asm = preview_production_operation("production_assemble", {
        "items": [{"kind": "document", "sourcePath": str(f1)}, {"kind": "document", "sourcePath": str(f2)}],
        "output": str(tmp_path / "asm_forms.pdf"),
        "include_toc": True,
    })
    assert not any("form_values_lost" in l for l in p_asm["potentialLosses"]), p_asm["potentialLosses"]

    # T2: Real dropped value IS detected when comparing same-named fields
    b_inv = inventory_pdf_bytes(f1.read_bytes())
    a_inv_drop = inventory_pdf_bytes(_make_form_pdf(tmp_path / "f1_drop.pdf", "Total", "").read_bytes())
    d_drop = diff_inventories(b_inv, a_inv_drop)
    assert any("form_values_lost" in l and "100.00" in l for l in d_drop), d_drop

    # T3: Tag count same/larger but /Table replaced by /P and lang es-MX -> en-US MUST report both!
    t_before = _make_tagged_pdf(tmp_path / "t_before.pdf", "es-MX", ["Table", "TR", "TH", "TD"])
    t_after = _make_tagged_pdf(tmp_path / "t_after.pdf", "en-US", ["H1", "P", "P", "P", "P"])
    d_tag = diff_inventories(inventory_pdf_bytes(t_before.read_bytes()), inventory_pdf_bytes(t_after.read_bytes()))
    assert any("tags_by_type_lost" in l and "Table" in l for l in d_tag), d_tag
    assert any("language_changed" in l and "es-MX" in l and "en-US" in l for l in d_tag), d_tag

    # T4: Repeated page [1, 1] hides dropped page 2 -> MUST report source_pages_missing!
    two_pg = _make_pdf(tmp_path / "two.pdf", "Doc", pages=2)
    p_rep = preview_production_operation("production_assemble", {
        "items": [{"kind": "document", "sourcePath": str(two_pg), "pageOrder": [1, 1]}],
        "output": str(tmp_path / "rep_out.pdf"),
    })
    assert any("source_pages_missing" in l for l in p_rep["potentialLosses"]), p_rep["potentialLosses"]

    # T4: tile_poster with page_range="1" on a 2-page PDF MUST report source_pages_missing!
    p_post = preview_production_operation("production_tile_poster", {
        "path": str(two_pg),
        "output": str(tmp_path / "post_out.pdf"),
        "cols": 2, "rows": 2, "page_range": "1",
    })
    assert any("source_pages_missing" in l for l in p_post["potentialLosses"]), p_post["potentialLosses"]

    # T10: regenerate_toc preview reports ZERO false links_lost!
    lk_src = _make_pdf(tmp_path / "lk_src.pdf", "LinkSource", pages=2)
    with pikepdf.open(str(lk_src), allow_overwriting_input=True) as pdf:
        lk = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([54, 600, 180, 620]),
            A=Dictionary(S=Name("/GoTo"), D=Array([pdf.pages[1].obj, Name("/Fit")])),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([lk])
        pdf.save(str(lk_src))
    asm_lk = tmp_path / "asm_lk.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(lk_src), "title": "Doc"}], asm_lk, include_toc=True)
    p_toc = preview_production_operation("production_regenerate_toc", {"path": str(asm_lk), "output": str(tmp_path / "regen.pdf")})
    assert not any("links_lost" in l for l in p_toc["potentialLosses"]), p_toc["potentialLosses"]


def test_batch_workflow_corrupt_or_encrypted_file_is_per_file_error(tmp_path: Path):
    """T5: Corrupt and encrypted files become per-file errors naming the file, while good files succeed."""
    good = _make_pdf(tmp_path / "good.pdf")
    corrupt = tmp_path / "corrupt_bad.pdf"
    corrupt.write_bytes(b"%PDF-1.4 NOT A VALID PDF JUNK")
    enc = tmp_path / "locked_enc.pdf"
    with pikepdf.open(str(good)) as pdf:
        pdf.save(str(enc), encryption=pikepdf.Encryption(user="secret", owner="owner", R=6))

    out_dir = tmp_path / "wf_t5"
    res = run_workflow("optimize-financial-statements-email", [good, corrupt, enc], out_dir)
    assert res["runStatus"] == "partly done"
    assert "corrupt_bad.pdf" in res["failedFiles"]
    assert "locked_enc.pdf" in res["failedFiles"]
    assert res["succeededCount"] == 1

    prev = preview_production_operation("production_workflow_run", {
        "workflow_id": "optimize-financial-statements-email",
        "input_paths": [str(good), str(corrupt), str(enc)],
        "output_dir": str(tmp_path / "wf_t5_prev"),
    })
    joined = " | ".join(prev.get("stepErrors") or [])
    assert "corrupt_bad.pdf" in joined
    assert "locked_enc.pdf" in joined


def test_workflow_attachment_preflight_resume_hash_recheck_and_options_mismatch(tmp_path: Path):
    """T6 & T7."""
    # T6: extract_attachments under collision_policy='refuse' checks attachment names BEFORE writing any file
    base = _make_pdf(tmp_path / "att_doc.pdf")
    att1 = tmp_path / "a.txt"
    att1.write_text("ONE", encoding="utf-8")
    att2 = tmp_path / "b.txt"
    att2.write_text("TWO", encoding="utf-8")
    d_att = tmp_path / "with_atts.pdf"
    mid = tmp_path / "mid.pdf"
    add_attachment(base, mid, attachment_path=att1)
    add_attachment(mid, d_att, attachment_path=att2)

    out_att = tmp_path / "out_att"
    pre_dir = out_att / "with_atts_attachments"
    pre_dir.mkdir(parents=True)
    (pre_dir / "b.txt").write_text("EXISTING", encoding="utf-8")
    with pytest.raises(ProductionRefusal) as exc_col:
        run_workflow("extract-attachments-organized", [d_att], out_att, collision_policy="refuse")
    assert exc_col.value.code in ("OUTPUT_EXISTS", "ATTACHMENT_COLLISION")
    assert not (pre_dir / "a.txt").exists(), "a.txt was written before failing on colliding b.txt!"

    # T7: Deleted earlier output MUST be re-run on resume (not falsely skipped), and changed option MUST refuse!
    f1 = _make_pdf(tmp_path / "r1.pdf", "Doc 1")
    f2 = _make_pdf(tmp_path / "r2.pdf", "Doc 2")
    r_dir = tmp_path / "res_dir"
    ckpt = tmp_path / "r.ckpt.json"
    p1 = run_workflow("optimize-financial-statements-email", [f1, f2], r_dir, checkpoint_path=ckpt, max_files=1, filename_suffix="_v1")
    assert p1["paused"] is True
    # Changed option on resume refuses!
    with pytest.raises(ProductionRefusal) as exc_opt:
        run_workflow("optimize-financial-statements-email", [f1, f2], r_dir, checkpoint_path=ckpt, resume=True, filename_suffix="_v2")
    assert exc_opt.value.code == "CHECKPOINT_OPTIONS_CHANGED"
    # Delete f1's recorded output -> resume re-runs f1 instead of falsely skipping it!
    for w in p1["writtenFiles"]:
        Path(w).unlink(missing_ok=True)
    p2 = run_workflow("optimize-financial-statements-email", [f1, f2], r_dir, checkpoint_path=ckpt, resume=True, filename_suffix="_v1")
    assert p2["processedFiles"] == 2, f"Expected deleted output to be re-processed, got processedFiles={p2['processedFiles']}"

    # T6: Resume after pause under collision_policy='refuse' MUST skip already-finished file without refusing its own output!
    ref_dir = tmp_path / "ref_resume_dir"
    ref_ckpt = tmp_path / "ref.ckpt.json"
    rp1 = run_workflow("optimize-financial-statements-email", [f1, f2], ref_dir, checkpoint_path=ref_ckpt, collision_policy="refuse", max_files=1, filename_suffix="_rf")
    assert rp1["paused"] is True
    rp2 = run_workflow("optimize-financial-statements-email", [f1, f2], ref_dir, checkpoint_path=ref_ckpt, collision_policy="refuse", resume=True, filename_suffix="_rf")
    assert rp2["runStatus"] == "done"
    assert rp2["processedFiles"] == 1


def test_corrupt_default_checkpoint_offers_start_over_and_ambiguous_pid_leaves_preview_dir(tmp_path: Path):
    """T11 & T12."""
    f1 = _make_pdf(tmp_path / "c1.pdf")
    f_sha = sha256(f1.read_bytes()).hexdigest()
    st = f1.stat()
    fp = [{"sha256": f_sha, "dev": int(st.st_dev), "ino": int(st.st_ino)}]
    out_dir = tmp_path / "ckpt_corrupt_out"
    out_dir.mkdir()
    ckpt = default_checkpoint_path(out_dir, "optimize-financial-statements-email", fp)
    ckpt.write_text("{CORRUPT JSON", encoding="utf-8")

    info = inspect_job_checkpoint(out_dir, "optimize-financial-statements-email", fp)
    assert info is not None and info.get("corrupt") is True, f"Corrupt default checkpoint not detected: {info}"
    # start_over=True resets the corrupt default checkpoint cleanly!
    res = run_workflow("optimize-financial-statements-email", [f1], out_dir, start_over=True)
    assert res["runStatus"] == "done"

    # T12: Ambiguous PID liveness (None) leaves preview dir untouched!
    import tempfile
    fake_dir = Path(tempfile.gettempdir()) / "ledgerpdf-preview-t12-test"
    fake_dir.mkdir(exist_ok=True)
    marker = fake_dir / ".ledgerpdf-preview-owner.json"
    marker.write_text(json.dumps({"pid": 999999, "createdAt": 1.0}), encoding="utf-8")
    try:
        with patch("workpaper_engine.production.preview._is_pid_alive", return_value=None):
            cleanup_stale_preview_dirs(max_age_seconds=0.0)
        assert fake_dir.exists(), "Preview dir was deleted when PID liveness was ambiguous (None)!"
    finally:
        marker.unlink(missing_ok=True)
        if fake_dir.exists():
            fake_dir.rmdir()
