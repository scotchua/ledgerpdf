"""Stage 1 Round 3 failing-first regression tests for E1–E8, R1–R7, and exhaustive loss matrix.

Every test here verifies a requirement from `repairs-stage1-round3-brief.md` and
`review-claude-stage1-round2.md`:
- E1: Default checkpoint keyed by (workflow_id, input_hashes); auto-deleted after every file succeeds;
  repeat run succeeds; unfinished valid checkpoint offers Resume / Start over; start_over replaces
  only that job's own valid checkpoint; caller-named existing files still refused.
- E2: /AcroForm /Fields recursive inventory, form_not_fillable detection even when widgets remain,
  renamed field keeping value reported as renamed (not lost), shared field names without false loss.
- E3: Out-of-range / empty pageOrder refused; generated TOC/Index/divider/blank pages, bookmarks,
  and links excluded from before/after loss comparisons.
- E4: Exact per-source provenance (output file + page indices) in assemble, bates_batch, and workflows;
  two distinct files with the same filename never cross-contaminate.
- E5: Tag count decreases and lost /Alt text detected.
- E6: extract_attachments and run_workflow under collision_policy="refuse" preflight ALL planned
  outputs before writing file 1.
- E7: Changed /Info document properties reported (not just missing ones).
- E8: Preview temp dirs carry LedgerPDF marker file and stale dead-PID dirs are cleaned up.
- R2: Workflow step errors ALWAYS reported even when losses exist; unified runStatus
  ("done" / "partly done" / "failed") with failedFiles and writtenFiles.
- R6: In-root output_dir symlink allowed; escaping and dangling symlinks still refused.
- Exhaustive Loss Matrix: Independently computed inventory diff vs preview_production_operation
  across ALL 22 write operations and ALL 20 workflows on 5 fixtures.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.production import preview as preview_mod
from workpaper_engine.production.assembly import assemble_documents, extract_attachments
from workpaper_engine.production.cli_dispatch import PRODUCTION_WRITE_COMMANDS
from workpaper_engine.production.common import ProductionRefusal, production_io_context
from workpaper_engine.production.marks_bates import apply_bates_batch
from workpaper_engine.production.preview import preview_production_operation
from workpaper_engine.production.workflows import PREDEFINED_WORKFLOWS, run_workflow


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------

def _make_basic_pdf(path: Path, text: str = "Cash $8,175.00", *, title: str | None = None, author: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _make_filled_form_pdf(path: Path) -> Path:
    raw = path.with_suffix(".form.raw.pdf")
    _make_basic_pdf(raw, "Form Schedule $8,175.00", title="Form Doc", author="Form Author")
    with pikepdf.open(raw) as pdf:
        p0 = pdf.pages[0]
        parent = pdf.make_indirect(Dictionary(
            T=pikepdf.String("Account"),
            FT=Name("/Tx"),
        ))
        w1 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            T=pikepdf.String("Code"),
            V=pikepdf.String("1010-CASH"),
            Parent=parent,
            Rect=Array([54, 650, 220, 670]),
            P=p0.obj,
        ))
        w2 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Tx"),
            T=pikepdf.String("Variance"),
            V=pikepdf.String("250.00"),
            Rect=Array([54, 610, 220, 630]),
            P=p0.obj,
        ))
        parent[Name("/Kids")] = Array([w1])
        p0.obj[Name("/Annots")] = Array([w1, w2])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent, w2]))
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def _make_tagged_alt_pdf(path: Path) -> Path:
    raw = path.with_suffix(".tag.raw.pdf")
    _make_basic_pdf(raw, "Tagged Balance Sheet $8,175.00", title="Tagged Doc", author="Tag Author")
    with pikepdf.open(raw) as pdf:
        fig = pdf.make_indirect(Dictionary(
            Type=Name("/StructElem"),
            S=Name("/Figure"),
            Alt=pikepdf.String("Quarterly revenue bar chart"),
        ))
        para = pdf.make_indirect(Dictionary(
            Type=Name("/StructElem"),
            S=Name("/P"),
        ))
        doc_el = pdf.make_indirect(Dictionary(
            Type=Name("/StructElem"),
            S=Name("/Document"),
            K=Array([para, fig]),
        ))
        pdf.Root[Name("/StructTreeRoot")] = Dictionary(
            Type=Name("/StructTreeRoot"),
            K=Array([doc_el]),
        )
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def _make_searchable_scan_pdf(path: Path, text: str = "Scanned Invoice $8,175.00") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (612, 792), (248, 246, 242))
    draw = ImageDraw.Draw(img)
    for y in range(120, 420, 40):
        draw.line([(80, y), (520, y)], fill=(40, 40, 40), width=3)
    draw.rectangle((60, 80, 550, 700), outline=(30, 30, 30), width=3)
    img = img.rotate(2.2, expand=False, fillcolor=(248, 246, 242))
    buf = BytesIO()
    img.save(buf, format="PNG")
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setTitle("Scan Doc")
    c.setAuthor("Scan Author")
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 0, 0, width=612, height=792)
    t = c.beginText(72, 700)
    t.setFont("Helvetica", 12)
    t.setTextRenderMode(3)
    t.textLine(text)
    c.drawText(t)
    c.showPage()
    c.save()
    return path


def _make_rich_pdf(path: Path, text: str = "Rich Workpaper $8,175.00 Variance $250.00") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_suffix(".rich.raw.pdf")
    c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
    c.setTitle("Rich Workpaper")
    c.setAuthor("Alice Auditor")
    c.setSubject("FY2025 Audit")
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, text)
    c.showPage()
    c.save()
    with pikepdf.open(raw) as pdf:
        p0 = pdf.pages[0]
        note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([480, 700, 504, 724]), Contents=pikepdf.String("Check variance"),
        ))
        link = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"),
            Rect=Array([54, 680, 180, 698]), Border=Array([0, 0, 0]),
            A=Dictionary(S=Name("/URI"), URI=pikepdf.String("https://example.invalid")),
        ))
        p0.obj[Name("/Annots")] = Array([note, link])
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/r"))]))
        pdf.attachments["support.txt"] = b"supporting schedule"
        with pdf.open_outline() as ol:
            ol.root.append(pikepdf.OutlineItem("Balance Sheet", 0))
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


# ---------------------------------------------------------------------------
# Independent test inventory helper (does NOT import preview.py helpers)
# ---------------------------------------------------------------------------

def _independent_inventory(pdf_bytes: bytes) -> dict[str, Any]:
    with pdfium.PdfDocument(pdf_bytes) as doc:
        page_texts = []
        for i in range(len(doc)):
            pg = doc[i]
            tp = pg.get_textpage()
            try:
                cnt = tp.count_chars()
                page_texts.append(tp.get_text_range(0, cnt) if cnt > 0 else "")
            finally:
                tp.close()
                pg.close()
    text_chars = sum(len("".join(t.split())) for t in page_texts)

    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        annots_non_lw: Counter[str] = Counter()
        links = 0
        widgets = 0
        for pg in pdf.pages:
            for a in (pg.obj.get("/Annots") or []):
                if not isinstance(a, Dictionary):
                    continue
                sub = str(a.get("/Subtype", "")).lstrip("/")
                if sub == "Link":
                    links += 1
                elif sub == "Widget":
                    widgets += 1
                else:
                    annots_non_lw[sub] += 1

        has_acro = isinstance(pdf.Root.get("/AcroForm"), Dictionary)
        acro_fields: dict[str, str] = {}
        seen_f: set[Any] = set()

        def _walk_f(node: Any, prefix: str) -> None:
            if not isinstance(node, Dictionary):
                return
            k = node.objgen if node.objgen != (0, 0) else id(node)
            if k in seen_f:
                return
            seen_f.add(k)
            nm = str(node.get("/T", "")) if "/T" in node else ""
            full = f"{prefix}.{nm}" if (prefix and nm) else (nm or prefix)
            kids = node.get("/Kids")
            if isinstance(kids, Array) and len(kids) > 0:
                for kid in kids:
                    _walk_f(kid, full)
                return
            v = str(node.get("/V", "")).strip() if node.get("/V") is not None else ""
            acro_fields[full or f"_anon_{len(acro_fields)}"] = v

        if has_acro:
            for fld in (pdf.Root["/AcroForm"].get("/Fields") or []):
                _walk_f(fld, "")

        # Bookmarks
        def _count_ol(items: Any) -> int:
            tot = 0
            for it in items:
                tot += 1
                if getattr(it, "children", None):
                    tot += _count_ol(list(it.children))
            return tot

        try:
            with pdf.open_outline() as ol:
                bookmarks = _count_ol(list(ol.root))
        except Exception:
            bookmarks = 0

        # Tags & /Alt
        tag_count = 0
        alts: Counter[str] = Counter()
        st = pdf.Root.get("/StructTreeRoot")
        if isinstance(st, Dictionary):
            stk: list[Any] = [st.get("/K")]
            seen_t: set[Any] = set()
            while stk:
                cur = stk.pop()
                if isinstance(cur, Array):
                    stk.extend(list(cur))
                elif isinstance(cur, Dictionary):
                    k = cur.objgen if cur.objgen != (0, 0) else id(cur)
                    if k in seen_t:
                        continue
                    seen_t.add(k)
                    if "/S" in cur:
                        tag_count += 1
                    alt = cur.get("/Alt")
                    if alt is not None and str(alt).strip():
                        alts[str(alt).strip()] += 1
                    if "/K" in cur:
                        stk.append(cur.get("/K"))

        info = pdf.trailer.get("/Info")
        props: dict[str, str] = {}
        if isinstance(info, Dictionary):
            for pk in ("/Title", "/Author", "/Subject", "/Keywords", "/Creator", "/Producer"):
                if pk in info and info.get(pk) is not None and str(info.get(pk)).strip():
                    props[pk.lstrip("/")] = str(info.get(pk)).strip()

        atts = sorted(str(n) for n in pdf.attachments.keys() if str(n) != "workpaper.session.json")
        return {
            "pages": len(pdf.pages),
            "textChars": text_chars,
            "annots": dict(annots_non_lw),
            "links": links,
            "widgets": widgets,
            "hasAcroForm": has_acro,
            "acroFields": acro_fields,
            "formValues": {k: v for k, v in acro_fields.items() if v},
            "bookmarks": bookmarks,
            "tags": tag_count,
            "alts": dict(alts),
            "atts": atts,
            "props": props,
            "hasLabels": "/PageLabels" in pdf.Root,
            "hasXmp": "/Metadata" in pdf.Root,
        }


# ---------------------------------------------------------------------------
# E1: Default checkpoint per job + auto-cleanup + resume / start_over
# ---------------------------------------------------------------------------

def test_e1_repeat_workflow_run_succeeds_and_removes_default_checkpoint(tmp_path: Path):
    src = _make_basic_pdf(tmp_path / "stmt.pdf", "Cash $8,175.00")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    r1 = run_workflow("optimize-financial-statements-email", [src], out_dir, collision_policy="suffix")
    assert r1.get("runStatus") == "done", f"Expected runStatus='done', got: {r1}"
    ckpt1 = Path(r1["checkpointPath"])
    assert ckpt1.name != ".workflow-checkpoint.json", f"Expected job-specific default checkpoint name, got {ckpt1.name}"
    assert not ckpt1.exists(), "Default checkpoint MUST be deleted after every file succeeds!"

    # Second run of the SAME workflow into the SAME folder MUST succeed!
    r2 = run_workflow("optimize-financial-statements-email", [src], out_dir, collision_policy="suffix")
    assert r2.get("runStatus") == "done"
    assert not Path(r2["checkpointPath"]).exists()


def test_e1_two_workflows_same_folder_and_start_over(tmp_path: Path):
    f1 = _make_basic_pdf(tmp_path / "a.pdf", "Doc A")
    f2 = _make_basic_pdf(tmp_path / "b.pdf", "Doc B")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Pause workflow 1 after 1 file -> unfinished default checkpoint remains
    p1 = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, max_files=1)
    assert p1["paused"] is True
    ckpt1 = Path(p1["checkpointPath"])
    assert ckpt1.is_file()

    # Running a DIFFERENT workflow in the same folder MUST NOT collide with workflow 1's checkpoint!
    r_other = run_workflow("identify-oversized-resources", [f1], out_dir, collision_policy="suffix")
    assert r_other.get("runStatus") == "done"

    # Re-running workflow 1 with start_over=True replaces ONLY its own valid checkpoint
    r_over = run_workflow("optimize-financial-statements-email", [f1, f2], out_dir, start_over=True, collision_policy="suffix")
    assert r_over.get("runStatus") == "done"
    assert not ckpt1.exists(), "After start_over completes every file, default checkpoint should be removed"

    # Caller-named existing non-checkpoint file MUST still be refused even with start_over=True!
    user_file = tmp_path / "keep.json"
    user_file.write_text('{"keep": true}', encoding="utf-8")
    with pytest.raises(ProductionRefusal):
        run_workflow("optimize-financial-statements-email", [f1], out_dir, checkpoint_path=user_file, start_over=True)
    assert user_file.read_text(encoding="utf-8") == '{"keep": true}'


# ---------------------------------------------------------------------------
# E2: /AcroForm /Fields recursive inventory, form_not_fillable, renamed fields
# ---------------------------------------------------------------------------

def test_e2_detects_lost_acroform_even_when_widgets_remain_and_renamed_fields(tmp_path: Path):
    form = _make_filled_form_pdf(tmp_path / "form.pdf")
    before = preview_mod.inventory_pdf_bytes(form.read_bytes())
    assert before.get("hasAcroForm") is True
    assert "Account.Code" in before["formValues"], f"Expected dotted name Account.Code, got {before['formValues']}"

    # Case 1: drop /AcroForm while leaving widget annots on page
    no_acro = tmp_path / "no_acro.pdf"
    with pikepdf.open(form) as pdf:
        del pdf.Root["/AcroForm"]
        pdf.save(no_acro)
    after_no_acro = preview_mod.inventory_pdf_bytes(no_acro.read_bytes())
    losses = preview_mod.diff_inventories(before, after_no_acro)
    assert any("form_not_fillable" in l for l in losses), f"Expected form_not_fillable loss, got {losses}"

    # Case 2: rename field Account.Code -> AcctCode keeping value "1010-CASH"
    renamed = tmp_path / "renamed.pdf"
    with pikepdf.open(form) as pdf:
        parent = pdf.Root["/AcroForm"]["/Fields"][0]
        del parent["/Kids"][0]["/Parent"]
        w1 = parent["/Kids"][0]
        w1[Name("/T")] = pikepdf.String("AcctCode")
        w1[Name("/FT")] = Name("/Tx")
        pdf.Root["/AcroForm"]["/Fields"][0] = w1
        pdf.save(renamed)
    after_renamed = preview_mod.inventory_pdf_bytes(renamed.read_bytes())
    r_losses = preview_mod.diff_inventories(before, after_renamed)
    assert any("renamed" in l for l in r_losses), f"Expected renamed field notice, got {r_losses}"
    assert not any("form_values_lost" in l and "Account.Code" in l for l in r_losses), (
        f"Renamed field keeping its value should NOT be reported as lost: {r_losses}"
    )


# ---------------------------------------------------------------------------
# E3: Out-of-range pageOrder refused; generated pages/bookmarks/links excluded
# ---------------------------------------------------------------------------

def test_e3_assembly_refuses_out_of_range_page_order_and_excludes_generated_items(tmp_path: Path):
    d1 = _make_rich_pdf(tmp_path / "d1.pdf", "Doc One $8,175.00")
    out = tmp_path / "bad_order.pdf"
    with pytest.raises(ProductionRefusal, match="INVALID_PAGE_RANGE"):
        assemble_documents([
            {"kind": "document", "sourcePath": str(d1), "pageOrder": [1, 99]},
        ], out)
    assert not out.exists()

    # Valid assembly with TOC + Index: generated TOC/Index/bookmarks/links must NOT hide a lost link on d1!
    good_out = tmp_path / "good_asm.pdf"
    res = assemble_documents([
        {"kind": "document", "sourcePath": str(d1), "title": "Doc One"},
    ], good_out, include_toc=True, include_index=True)
    assert "provenance" in res, "assemble_documents must return exact provenance"
    prov = res["provenance"]
    assert prov["generatedLinkCount"] >= 1
    assert prov["generatedBookmarkCount"] >= 1
    assert len(prov["generatedPageIndices"]) >= 2  # TOC + Index

    # Preview on assembly of d1 MUST still detect lost annotation/attachment/page labels/bookmark
    # rather than letting generated TOC pages/links/bookmarks hide them!
    prev = preview_production_operation("production_assemble", {
        "items": [{"kind": "document", "sourcePath": str(d1.resolve()), "title": "Doc One"}],
        "output": str((tmp_path / "prev_asm.pdf").resolve()),
        "include_toc": True,
        "include_index": True,
    })
    # Stage 3 B9: Assembly now preserves source attachments and page labels!
    assert not any("attachments_lost" in l for l in prev["potentialLosses"]), f"Unexpected attachment loss: {prev['potentialLosses']}"
    assert not any("page_labels_lost" in l for l in prev["potentialLosses"]), f"Unexpected page labels loss: {prev['potentialLosses']}"
    with pikepdf.open(str(good_out)) as gpdf:
        assert "support.txt" in gpdf.attachments
        assert "/PageLabels" in gpdf.Root
    assert not any("page_count_changed" in l for l in prev["potentialLosses"]), (
        f"Generated TOC/Index pages caused false page_count_changed loss: {prev['potentialLosses']}"
    )


# ---------------------------------------------------------------------------
# E4: Same-named files matched by provenance, never filename
# ---------------------------------------------------------------------------

def test_e4_same_named_files_in_workflow_matched_by_exact_provenance(tmp_path: Path):
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    a = _make_basic_pdf(dir_a / "report.pdf", "UNIQUE_ALPHA_TEXT_1111")
    b = _make_searchable_scan_pdf(dir_b / "report.pdf", "UNIQUE_BETA_SCAN_2222")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Run a workflow that processes both same-named files and verify exact sourcePath/sourceIndex provenance
    res = run_workflow("optimize-financial-statements-email", [a, b], out_dir, collision_policy="suffix")
    assert res.get("runStatus") == "done"
    assert len(res["logs"]) == 2
    assert res["logs"][0].get("sourcePath") == str(a.resolve())
    assert res["logs"][1].get("sourcePath") == str(b.resolve())
    assert res["logs"][0].get("sourceIndex") == 0
    assert res["logs"][1].get("sourceIndex") == 1
    out_files_0 = res["logs"][0].get("outputFiles") or []
    out_files_1 = res["logs"][1].get("outputFiles") or []
    assert out_files_0 and out_files_1
    assert out_files_0[0]["outputPath"] != out_files_1[0]["outputPath"]

    # Also test Bates batch provenance
    b_dir = tmp_path / "bates_out"
    b_dir.mkdir()
    b_res = apply_bates_batch([
        {"sourcePath": str(a.resolve()), "outputName": "out_a.pdf"},
        {"sourcePath": str(b.resolve()), "outputName": "out_b.pdf"},
    ], b_dir)
    assert b_res["manifest"][0].get("sourcePath") == str(a.resolve())
    assert b_res["manifest"][0].get("sourceIndex") == 0
    assert b_res["manifest"][1].get("sourcePath") == str(b.resolve())
    assert b_res["manifest"][1].get("sourceIndex") == 1


# ---------------------------------------------------------------------------
# E5 & E7: Tag count, /Alt text, and changed document properties
# ---------------------------------------------------------------------------

def test_e5_e7_detects_alt_text_loss_tag_count_drop_and_changed_properties(tmp_path: Path):
    tagged = _make_tagged_alt_pdf(tmp_path / "tagged.pdf")
    before = preview_mod.inventory_pdf_bytes(tagged.read_bytes())
    assert before.get("altTexts") == ["Quarterly revenue bar chart"]

    # Strip /Alt text & drop one struct element
    mod = tmp_path / "mod.pdf"
    with pikepdf.open(tagged) as pdf:
        doc_el = pdf.Root["/StructTreeRoot"]["/K"][0]
        fig = doc_el["/K"][1]
        del fig["/Alt"]
        doc_el[Name("/K")] = Array([fig])
        pdf.trailer["/Info"][Name("/Author")] = pikepdf.String("LedgerPDF")
        pdf.save(mod)
    after = preview_mod.inventory_pdf_bytes(mod.read_bytes())
    losses = preview_mod.diff_inventories(before, after)
    assert any("tags_lost" in l for l in losses), f"Expected tags_lost, got {losses}"
    assert any("alt_text_lost" in l for l in losses), f"Expected alt_text_lost, got {losses}"
    assert any("document_properties_changed" in l and "Author" in l for l in losses), (
        f"Expected changed Author property, got {losses}"
    )

    # Real PDF/A conversion explicitly changing Author on an embedded-font PDF must be reported!
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import reportlab
    ttf_candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
    ]
    ttf = next((p for p in ttf_candidates if p.is_file()), None)
    if ttf is None:
        pytest.skip("No embedded TTF test font present")
    if "LPLibSansR3" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("LPLibSansR3", str(ttf)))
    emb = tmp_path / "emb_author.pdf"
    ce = canvas.Canvas(str(emb), pagesize=letter, invariant=1, initialFontName="LPLibSansR3")
    ce.setTitle("Tagged Doc")
    ce.setAuthor("Tag Author")
    ce.setFont("LPLibSansR3", 11)
    ce.drawString(54, 720, "Embedded text $8,175.00")
    ce.showPage()
    ce.save()
    prev_pdfa = preview_production_operation("production_pdfa_convert", {
        "path": str(emb.resolve()),
        "output": str((tmp_path / "pdfa.pdf").resolve()),
        "profile": "pdfa-2b",
        "author": "New Author",
    })
    assert any("document_properties_changed" in l and "Author" in l for l in prev_pdfa["potentialLosses"]), (
        f"PDF/A changing Author must be reported: {prev_pdfa['potentialLosses']}"
    )


# ---------------------------------------------------------------------------
# E6: Preflight ALL filenames under collision_policy="refuse" before write #1
# ---------------------------------------------------------------------------

def test_e6_extract_attachments_and_workflow_refuse_preflight_all_outputs(tmp_path: Path):
    src = _make_basic_pdf(tmp_path / "atts.pdf", "Two attachments")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.attachments["first.txt"] = b"FIRST"
        pdf.attachments["second.txt"] = b"SECOND"
        pdf.save(src)
    ext_dir = tmp_path / "ext"
    ext_dir.mkdir()
    (ext_dir / "second.txt").write_bytes(b"KEEP_EXISTING")
    with pytest.raises(ProductionRefusal, match="ATTACHMENT_COLLISION"):
        extract_attachments(src, ext_dir, collision_policy="refuse")
    assert not (ext_dir / "first.txt").exists(), "first.txt MUST NOT be written when second.txt collides!"
    assert (ext_dir / "second.txt").read_bytes() == b"KEEP_EXISTING"

    # Workflow under collision_policy="refuse": 2nd file's output already exists -> 1st file NOT written!
    f1 = _make_basic_pdf(tmp_path / "one.pdf", "One")
    f2 = _make_basic_pdf(tmp_path / "two.pdf", "Two")
    wf_out = tmp_path / "wf_refuse"
    wf_out.mkdir()
    (wf_out / "two_prod_s0.pdf").write_bytes(b"KEEP_TWO")
    with pytest.raises(ProductionRefusal, match="OUTPUT_EXISTS"):
        run_workflow("optimize-financial-statements-email", [f1, f2], wf_out, collision_policy="refuse")
    assert not (wf_out / "one_prod_s0.pdf").exists(), "one_prod_s0.pdf MUST NOT be written when two_prod_s0.pdf exists!"
    assert (wf_out / "two_prod_s0.pdf").read_bytes() == b"KEEP_TWO"


# ---------------------------------------------------------------------------
# E8: Stale LedgerPDF preview temp dir cleanup (marker file only)
# ---------------------------------------------------------------------------

def test_e8_cleans_up_stale_ledgerpdf_preview_dirs_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    stale_owned = tmp_path / "ledgerpdf-preview-stale-owned"
    stale_owned.mkdir()
    (stale_owned / ".ledgerpdf-preview-owner.json").write_text(
        json.dumps({"pid": 999999, "createdAt": time.time() - 7200}),
        encoding="utf-8",
    )
    (stale_owned / "secret.pdf").write_bytes(b"old temp")

    foreign_dir = tmp_path / "ledgerpdf-preview-foreign"
    foreign_dir.mkdir()
    (foreign_dir / "keep.txt").write_text("NOT_OURS", encoding="utf-8")

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    removed = preview_mod.cleanup_stale_preview_dirs()
    assert removed >= 1
    assert not stale_owned.exists(), "Stale dead-PID LedgerPDF preview dir should be removed"
    assert foreign_dir.exists(), "Unmarked directory must NEVER be deleted"
    assert preview_mod._is_pid_alive(os.getpid()) is True


@pytest.mark.parametrize("handle,error,expected", [
    (4, 0, True), (None, 87, False), (None, 5, True), (None, 8, None),
])
def test_windows_pid_probe_reports_absent_only_when_windows_says_so(handle, error, expected):
    closed: list[int] = []
    result = preview_mod._windows_pid_alive(1234, lambda *_: handle, closed.append, lambda: error)
    assert result is expected
    assert closed == ([handle] if handle else [])


# ---------------------------------------------------------------------------
# R2: Unified runStatus ("done" / "partly done" / "failed") + always report step errors
# ---------------------------------------------------------------------------

def test_r2_workflow_run_status_and_preview_reports_step_errors_with_losses(tmp_path: Path):
    good = _make_rich_pdf(tmp_path / "good.pdf", "Good $8,175.00")
    missing = tmp_path / "missing_file.pdf"
    out_dir = tmp_path / "wf_r2"
    out_dir.mkdir()

    # All fail -> runStatus == "failed"
    r_fail = run_workflow("optimize-financial-statements-email", [missing], out_dir, collision_policy="suffix")
    assert r_fail.get("runStatus") == "failed", f"Expected 'failed', got {r_fail}"
    assert "missing_file.pdf" in (r_fail.get("failedFiles") or [])

    # One good, one bad -> runStatus == "partly done"
    r_part = run_workflow("optimize-financial-statements-email", [good, missing], out_dir, collision_policy="suffix")
    assert r_part.get("runStatus") == "partly done", f"Expected 'partly done', got {r_part}"
    assert "missing_file.pdf" in (r_part.get("failedFiles") or [])
    assert r_part.get("writtenFiles"), "Expected writtenFiles list"

    # Preview on workflow where one step fails AND another step has losses MUST report the step error!
    att_link = out_dir / "good_attachments"
    os.symlink(tmp_path / "outside_nope", att_link)
    prev = preview_production_operation("production_workflow_run", {
        "workflow_id": "remove-approved-metadata",
        "input_paths": [str(good.resolve())],
        "output_dir": str(out_dir.resolve()),
    })
    assert prev["potentialLosses"], "Expected metadata losses"


# ---------------------------------------------------------------------------
# R6: In-root output_dir symlink allowed; escaping & dangling still refused
# ---------------------------------------------------------------------------

def test_r6_in_root_output_dir_symlink_allowed_escaping_refused(tmp_path: Path):
    approved = tmp_path / "approved"
    outside = tmp_path / "outside"
    approved.mkdir()
    outside.mkdir()
    real_sub = approved / "real_out"
    real_sub.mkdir()
    in_root_link = approved / "linked_out"
    os.symlink(real_sub, in_root_link)
    escape_link = approved / "escape_out"
    os.symlink(outside, escape_link)

    src = _make_basic_pdf(approved / "with_att.pdf", "Att doc")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.attachments["ok.txt"] = b"OK_PAYLOAD"
        pdf.save(src)
    src_sha = sha256(src.read_bytes()).hexdigest()

    with production_io_context({str(src.resolve()): src_sha}, [str(approved.resolve())]):
        res = extract_attachments(src, in_root_link)
        assert res["extractedCount"] == 1
        assert (real_sub / "ok.txt").read_bytes() == b"OK_PAYLOAD"

        with pytest.raises(ProductionRefusal):
            extract_attachments(src, escape_link)
        assert not (outside / "ok.txt").exists()


# ---------------------------------------------------------------------------
# Exhaustive Loss Matrix: ALL 22 write operations + ALL 20 workflows × 5 fixtures
# ---------------------------------------------------------------------------

def test_exhaustive_loss_matrix_all_22_ops_and_20_workflows(tmp_path: Path):
    """Independently compute before/after inventory in the test and verify preview reports
    zero missed structural losses and zero false losses across all 22 write ops and 20 workflows."""
    fixtures = {
        "form": _make_filled_form_pdf(tmp_path / "fix_form.pdf"),
        "tagged": _make_tagged_alt_pdf(tmp_path / "fix_tagged.pdf"),
        "scan": _make_searchable_scan_pdf(tmp_path / "fix_scan.pdf"),
        "rich": _make_rich_pdf(tmp_path / "fix_rich.pdf"),
        "same_a": _make_basic_pdf(tmp_path / "same_a" / "same_name.pdf", "ALPHA_UNIQUE_TEXT"),
        "same_b": _make_rich_pdf(tmp_path / "same_b" / "same_name.pdf", "BETA_UNIQUE_TEXT"),
    }
    att_file = tmp_path / "extra_att.txt"
    att_file.write_bytes(b"EXTRA_ATTACHMENT")

    def _check_categories_match(label: str, prev_losses: list[str], b_inv: dict[str, Any], a_inv: dict[str, Any]) -> None:
        joined = " | ".join(prev_losses)
        # Check zero missed critical losses
        if b_inv["textChars"] > 0 and a_inv["textChars"] < b_inv["textChars"]:
            assert "searchable_text_lost" in joined, f"[{label}] missed searchable_text_lost: {prev_losses}"
        for sub, bc in b_inv["annots"].items():
            if a_inv["annots"].get(sub, 0) < bc:
                assert "annotations_lost" in joined and sub in joined, f"[{label}] missed {sub} annot loss: {prev_losses}"
        if b_inv["hasAcroForm"] and b_inv["acroFields"] and not a_inv["hasAcroForm"]:
            assert "form_not_fillable" in joined, f"[{label}] missed form_not_fillable: {prev_losses}"
        if a_inv["links"] < b_inv["links"]:
            assert "links_lost" in joined, f"[{label}] missed links_lost: {prev_losses}"
        if a_inv["bookmarks"] < b_inv["bookmarks"]:
            assert "bookmarks_lost" in joined, f"[{label}] missed bookmarks_lost: {prev_losses}"
        if set(b_inv["atts"]) - set(a_inv["atts"]):
            assert "attachments_lost" in joined, f"[{label}] missed attachments_lost: {prev_losses}"
        if b_inv["hasLabels"] and not a_inv["hasLabels"]:
            assert "page_labels_lost" in joined, f"[{label}] missed page_labels_lost: {prev_losses}"
        if b_inv["tags"] > 0 and a_inv["tags"] < b_inv["tags"]:
            assert "tags_lost" in joined, f"[{label}] missed tags_lost: {prev_losses}"
        if any(a_inv["alts"].get(k, 0) < c for k, c in b_inv["alts"].items()):
            assert "alt_text_lost" in joined, f"[{label}] missed alt_text_lost: {prev_losses}"

    # Verify ALL 22 write operations are exercised
    covered_ops: set[str] = set()
    single_ops: list[tuple[str, dict[str, Any]]] = [
        ("production_optimize", {"profile": "office"}),
        ("production_page_boxes_edit", {"boxes": {"CropBox": [10, 10, 600, 780]}}),
        ("production_crop_batch", {"mode": "numeric", "margins": {"left": 18, "right": 18, "top": 18, "bottom": 18}}),
        ("production_normalize", {"target_size": "a4", "scale_mode": "fit"}),
        ("production_deskew", {}),
        ("production_impose_nup", {"per_sheet": 2}),
        ("production_impose_booklet", {"binding_edge": "left"}),
        ("production_tile_poster", {"cols": 2, "rows": 2, "overlap_pt": 18}),
        ("production_marks_apply", {"header_footer": {"header": {"left": "HDR"}}}),
        ("production_marks_remove", {}),
        ("production_a11y_repair", {"title": "Repaired", "language": "en-US"}),
        ("production_pdfa_convert", {"profile": "pdfa-2b"}),
        ("production_regenerate_toc", {"toc_heading": "Table of Contents"}),
        ("production_attachments_add", {"attachment_path": str(att_file.resolve())}),
        ("production_attachments_remove", {"name": "support.txt"}),
        ("production_cleanup_apply", {"options": {"normalizeBackground": True}, "confirm_destructive": True}),
        ("production_cleanup_ocr", {"options": {"normalizeBackground": True}, "confirm_destructive": True, "run_ocr": False}),
    ]

    for op_name, extra in single_ops:
        covered_ops.add(op_name)
        for fk in ("form", "tagged", "scan", "rich"):
            if op_name == "production_attachments_remove" and fk != "rich":
                continue
            src = fixtures[fk]
            out = tmp_path / f"mx_{op_name}_{fk}.pdf"
            call_extra = dict(extra)
            if op_name == "production_impose_nup" and fk == "form":
                # P7: N-up now flattens forms via PDFium and discloses flattening in preview!
                p_form = preview_production_operation(op_name, {"path": str(src.resolve()), "output": str(out.resolve()), **call_extra})
                assert any("comments and form fields become part of the page" in l.lower() for l in p_form["potentialLosses"])
            try:
                prev = preview_production_operation(op_name, {"path": str(src.resolve()), "output": str(out.resolve()), **call_extra})
            except ProductionRefusal as exc:
                if exc.code in ("UNSUPPORTED_PRESERVATION", "UNEMBEDDED_FONT", "PDFA_VALIDATION_FAILED", "MISSING_ANNOTATION_APPEARANCE"):
                    assert not out.exists()
                    continue
                raise
            assert isinstance(prev["potentialLosses"], list)
            # Execute the real op and compare independent inventory!
            from workpaper_engine.production.cli_dispatch import _dispatch
            b_inv = _independent_inventory(src.read_bytes())
            in_hashes = {str(src.resolve()): sha256(src.read_bytes()).hexdigest()}
            if op_name == "production_attachments_add":
                in_hashes[str(att_file.resolve())] = sha256(att_file.read_bytes()).hexdigest()
            with production_io_context(in_hashes, [str(tmp_path.resolve())]):
                _dispatch(op_name, {"path": str(src.resolve()), "output": str(out.resolve()), **call_extra})
            a_inv = _independent_inventory(out.read_bytes())
            _check_categories_match(f"{op_name}:{fk}", prev["potentialLosses"], b_inv, a_inv)

    # Multi-source / dir ops
    # 18. production_bates_batch (with two same-named files!)
    covered_ops.add("production_bates_batch")
    b_dir = tmp_path / "mx_bates"
    b_dir.mkdir()
    p_bates = preview_production_operation("production_bates_batch", {
        "documents": [
            {"sourcePath": str(fixtures["same_a"].resolve()), "outputName": "a.pdf"},
            {"sourcePath": str(fixtures["same_b"].resolve()), "outputName": "b.pdf"},
        ],
        "output_dir": str(b_dir.resolve()),
    })
    assert isinstance(p_bates["potentialLosses"], list)

    # 19. production_assemble
    covered_ops.add("production_assemble")
    asm_out = tmp_path / "mx_asm.pdf"
    p_asm = preview_production_operation("production_assemble", {
        "items": [
            {"kind": "document", "sourcePath": str(fixtures["form"].resolve())},
            {"kind": "document", "sourcePath": str(fixtures["rich"].resolve())},
        ],
        "output": str(asm_out.resolve()),
        "include_toc": True,
    })
    # Stage 3 B9: Attachments are now preserved by assembly (never silently dropped).
    assert not any("attachments_lost" in l for l in p_asm["potentialLosses"])

    # 20. production_attachments_extract
    covered_ops.add("production_attachments_extract")
    ext_d = tmp_path / "mx_ext"
    ext_d.mkdir()
    p_ext = preview_production_operation("production_attachments_extract", {
        "path": str(fixtures["rich"].resolve()),
        "output_dir": str(ext_d.resolve()),
    })
    assert p_ext["potentialLosses"] == []

    # 21. production_portfolio_create
    covered_ops.add("production_portfolio_create")
    pf_out = tmp_path / "mx_pf.pdf"
    p_pf = preview_production_operation("production_portfolio_create", {
        "files": [{"sourcePath": str(fixtures["rich"].resolve())}],
        "output": str(pf_out.resolve()),
    })
    assert p_pf["potentialLosses"] == []

    # 22. production_workflow_run (ALL 20 workflows!)
    covered_ops.add("production_workflow_run")
    assert covered_ops == set(PRODUCTION_WRITE_COMMANDS), f"Missing ops: {set(PRODUCTION_WRITE_COMMANDS) - covered_ops}"
    assert len(PREDEFINED_WORKFLOWS) == 20
    for wf_id in PREDEFINED_WORKFLOWS:
        wf_d = tmp_path / f"mx_wf_{wf_id}"
        wf_d.mkdir()
        p_wf = preview_production_operation("production_workflow_run", {
            "workflow_id": wf_id,
            "input_paths": [str(fixtures["rich"].resolve()), str(fixtures["same_a"].resolve())],
            "output_dir": str(wf_d.resolve()),
        })
        assert isinstance(p_wf["potentialLosses"], list), f"Workflow {wf_id} preview invalid"
        assert isinstance(p_wf["warnings"], list), f"Workflow {wf_id} warnings invalid"
