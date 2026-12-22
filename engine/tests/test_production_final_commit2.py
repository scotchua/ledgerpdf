"""Commit 2 tests: Y2, Y5, Y6, Y11, shared acceptance corpus, and 7 deliberate-break checks."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageDraw
import pytest
from reportlab.lib.colors import CMYKColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "production_validation"))

from run_validation import verify_output_not_blank_and_matches  # noqa: E402
from workpaper_engine.production.accessibility import repair_accessibility  # noqa: E402
from workpaper_engine.production.assembly import (  # noqa: E402
    assemble_documents,
    extract_attachments,
    regenerate_toc,
)
from workpaper_engine.production.cleanup import apply_scan_cleanup  # noqa: E402
from workpaper_engine.production.common import (  # noqa: E402
    ProductionRefusal,
    extract_all_text,
    render_page_rgb,
)
from workpaper_engine.production.marks_bates import (  # noqa: E402
    apply_bates_batch,
    apply_production_marks,
    remove_production_marks,
)
from workpaper_engine.production.optimizer import optimize_pdf  # noqa: E402
from workpaper_engine.production.page_production import (  # noqa: E402
    crop_pages_batch,
    deskew_scanned_pages,
    detect_skew_angle,
    impose_booklet,
    impose_nup,
    normalize_page_sizes,
    tile_poster,
)
from workpaper_engine.production.standards import convert_pdfa  # noqa: E402
from workpaper_engine.production.workflows import run_workflow  # noqa: E402


def _bundled_font() -> str:
    if "FinalC2Vera" not in pdfmetrics.getRegisteredFontNames():
        import reportlab
        fp = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
        pdfmetrics.registerFont(TTFont("FinalC2Vera", str(fp)))
    return "FinalC2Vera"


def _make_pdf(path: Path, text: str, pages: int = 1) -> Path:
    fn = _bundled_font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 12)
        c.drawString(54, 720, f"{text} p{i + 1}")
        c.showPage()
    c.save()
    return path


def _make_scanned_pdf(path: Path, *, angle: float = 0.0, with_tick: bool = False) -> Path:
    img = Image.new("RGB", (850, 1100), (255, 255, 255))
    d = ImageDraw.Draw(img)
    for y in range(160, 760, 48):
        d.line([(120, y), (720, y)], fill=(30, 30, 30), width=3)
        d.rectangle([140, y - 14, 340, y - 4], fill=(40, 40, 40))
    if with_tick:
        # Clear blue/dark check mark at known location
        d.line([(660, 220), (675, 238), (705, 200)], fill=(0, 70, 160), width=5)
    if angle:
        img = img.rotate(angle, expand=False, fillcolor=(255, 255, 255))
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawImage(ImageReader(img), 0, 0, width=letter[0], height=letter[1])
    c.showPage()
    c.save()
    return path


def _build_shared_acceptance_corpus(root: Path) -> dict[str, Path]:
    """The 8 ordinary files required by repairs-final-blockers-brief.md."""
    root.mkdir(parents=True, exist_ok=True)
    fn = _bundled_font()
    out: dict[str, Path] = {}

    # 1. ReportLab form
    p_rl = root / "1_reportlab_form.pdf"
    c = canvas.Canvas(str(p_rl), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 12)
    c.drawString(54, 720, "ReportLab Form Total $8,175.00")
    c.acroForm.textfield(name="TotalAmt", x=54, y=660, width=180, height=24, value="$8,175.00")
    c.showPage()
    c.save()
    out["reportlab_form"] = p_rl

    # 2. Form with radio buttons and nested names
    p_radio = root / "2_radio_nested_form.pdf"
    _make_pdf(p_radio, "Radio & Nested Form")
    with pikepdf.open(p_radio, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        radio_parent = pdf.make_indirect(Dictionary(
            FT=Name("/Btn"), Ff=49152, T=pikepdf.String("ChoiceGroup"), V=Name("/Yes"),
        ))
        r_yes = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), Rect=Array([54, 650, 74, 670]),
            Parent=radio_parent, P=p0.obj, AS=Name("/Yes"),
            AP=Dictionary(N=Dictionary(
                Yes=pdf.make_stream(b"q 0 0 1 rg 2 2 16 16 re f Q"),
                Off=pdf.make_stream(b"q 0.9 g 1 1 18 18 re S Q"),
            )),
        ))
        r_no = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), Rect=Array([94, 650, 114, 670]),
            Parent=radio_parent, P=p0.obj, AS=Name("/Off"),
            AP=Dictionary(N=Dictionary(
                No=pdf.make_stream(b"q 0 0 1 rg 2 2 16 16 re f Q"),
                Off=pdf.make_stream(b"q 0.9 g 1 1 18 18 re S Q"),
            )),
        ))
        radio_parent[Name("/Kids")] = Array([r_yes, r_no])
        nested_parent = pdf.make_indirect(Dictionary(T=pikepdf.String("Tax")))
        nested_child = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
            T=pikepdf.String("Amount"), V=pikepdf.String("250.00"),
            Parent=nested_parent, Rect=Array([54, 600, 200, 624]), P=p0.obj,
        ))
        nested_parent[Name("/Kids")] = Array([nested_child])
        p0.obj[Name("/Annots")] = Array([r_yes, r_no, nested_child])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([radio_parent, nested_parent]))
        pdf.save(p_radio)
    out["radio_nested"] = p_radio

    # 3a. Comments with appearance (/Stamp, /Text, /FreeText, /Square) & 3b. without appearance
    p_cm_ap = root / "3a_comments_with_ap.pdf"
    _make_pdf(p_cm_ap, "Comments With AP")
    with pikepdf.open(p_cm_ap, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        ap_s = pdf.make_stream(b"q 1 0.8 0 rg 0 0 24 24 re f Q")
        ap_s[Name("/Type")] = Name("/XObject")
        ap_s[Name("/Subtype")] = Name("/Form")
        ap_s[Name("/BBox")] = Array([0, 0, 24, 24])
        ann_list = []
        for idx, (sub, extra) in enumerate([
            ("/Stamp", {"Name": Name("/Approved")}),
            ("/Text", {}),
            ("/FreeText", {"DA": pikepdf.String("/Helv 10 Tf 0 g")}),
            ("/Square", {}),
        ]):
            y0 = 600 - idx * 36
            d_obj = Dictionary(
                Type=Name("/Annot"), Subtype=Name(sub),
                Rect=Array([200, y0, 224, y0 + 24]), Contents=pikepdf.String(f"Reviewer {sub}"),
                P=p0.obj, F=4, AP=Dictionary(N=ap_s), **extra,
            )
            ann_list.append(pdf.make_indirect(d_obj))
        p0.obj[Name("/Annots")] = Array(ann_list)
        pdf.save(p_cm_ap)
    out["comments_with_ap"] = p_cm_ap

    p_cm_noap = root / "3b_comments_without_ap.pdf"
    _make_pdf(p_cm_noap, "Comments Without AP")
    with pikepdf.open(p_cm_noap, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        ann_noap = []
        for idx, (sub, extra) in enumerate([
            ("/Stamp", {"Name": Name("/Approved")}),
            ("/Text", {}),
            ("/FreeText", {"DA": pikepdf.String("/Helv 10 Tf 0 g")}),
            ("/Square", {}),
        ]):
            y0 = 600 - idx * 36
            ann_noap.append(pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name(sub),
                Rect=Array([200, y0, 224, y0 + 24]), Contents=pikepdf.String(f"Missing AP {sub}"),
                P=p0.obj, F=4, **extra,
            )))
        p0.obj[Name("/Annots")] = Array(ann_noap)
        pdf.save(p_cm_noap)
    out["comments_without_ap"] = p_cm_noap

    # 4. Hidden layer
    p_ocg = root / "4_hidden_layer.pdf"
    _make_pdf(p_ocg, "Hidden Layer Document")
    with pikepdf.open(p_ocg, allow_overwriting_input=True) as pdf:
        ocg = pdf.make_indirect(Dictionary(Type=Name("/OCG"), Name=pikepdf.String("PrivateDraft")))
        pdf.Root[Name("/OCProperties")] = Dictionary(
            OCGs=Array([ocg]), D=Dictionary(OFF=Array([ocg]), ON=Array([])),
        )
        pdf.pages[0].obj[Name("/Resources")][Name("/Properties")] = Dictionary(OC1=ocg)
        pdf.save(p_ocg)
    out["hidden_layer"] = p_ocg

    # 5. CMYK logo
    p_cmyk = root / "5_cmyk_logo.pdf"
    c = canvas.Canvas(str(p_cmyk), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 12)
    c.drawString(54, 720, "Document with CMYK Logo")
    c.setFillColor(CMYKColor(1.0, 0.2, 0.0, 0.1))
    c.rect(54, 620, 120, 60, fill=1, stroke=0)
    c.showPage()
    c.save()
    out["cmyk_logo"] = p_cmyk

    # 6. Skewed scan with a tick
    p_scan = root / "6_skewed_scan_tick.pdf"
    _make_scanned_pdf(p_scan, angle=3.5, with_tick=True)
    out["skewed_scan_tick"] = p_scan

    # 7. Rotated page
    p_rot = root / "7_rotated_page.pdf"
    _make_pdf(p_rot, "Rotated 90 Schedule $8,175.00")
    with pikepdf.open(p_rot, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.save(p_rot)
    out["rotated_page"] = p_rot

    # 8. Contents page with a note
    p_toc_src = root / "8_toc_src.pdf"
    _make_pdf(p_toc_src, "Section Body", pages=2)
    with pikepdf.open(p_toc_src, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/D"), St=1)]))
        pdf.save(p_toc_src)
    p_toc = root / "8_contents_with_note.pdf"
    assemble_documents(
        [{"kind": "document", "sourcePath": str(p_toc_src)}],
        p_toc,
        title="Binder",
        include_toc=True,
    )
    with pikepdf.open(p_toc, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        ap_s = pdf.make_stream(b"q 1 1 0 rg 0 0 20 20 re f Q")
        ap_s[Name("/Type")] = Name("/XObject")
        ap_s[Name("/Subtype")] = Name("/Form")
        ap_s[Name("/BBox")] = Array([0, 0, 20, 20])
        note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([400, 700, 420, 720]), Contents=pikepdf.String("TOC Reviewer Note"),
            P=p0.obj, F=4, AP=Dictionary(N=ap_s),
        ))
        annots = p0.obj.get("/Annots") or Array()
        annots.append(note)
        p0.obj[Name("/Annots")] = annots
        pdf.save(p_toc)
    out["contents_with_note"] = p_toc
    return out


# ── Y2: Bates manifest on resume + refuse preflight ──────────────────────────
def test_y2_bates_manifest_covers_all_files_after_resume_and_preflights_refuse(tmp_path: Path):
    f1 = _make_pdf(tmp_path / "b1.pdf", "Doc One", pages=2)
    f2 = _make_pdf(tmp_path / "b2.pdf", "Doc Two", pages=1)
    out_dir = tmp_path / "b_out"
    ckpt = tmp_path / "b_ckpt.json"

    r1 = run_workflow("apply-bates-production", [f1, f2], out_dir, checkpoint_path=ckpt, max_files=1)
    assert r1["paused"] is True and r1["processedFiles"] == 1
    assert list(out_dir.glob("*bates_manifest*.json")) == [], "Y2: paused run must not write a partial bates_manifest.json"
    r2 = run_workflow("apply-bates-production", [f1, f2], out_dir, checkpoint_path=ckpt, resume=True)
    assert r2["runStatus"] == "done"
    assert "batesManifestPath" in r2
    manifests = list(out_dir.glob("*bates_manifest*.json"))
    assert len(manifests) == 1, f"Y2: expected exactly ONE bates_manifest*.json, got {manifests}"
    manifest = json.loads(Path(r2["batesManifestPath"]).read_text(encoding="utf-8"))
    files_in_manifest = [d["file"] for d in manifest["documents"]]
    assert files_in_manifest == ["b1.pdf", "b2.pdf"], f"Y2: resumed manifest missed file(s): {manifest}"

    # Refuse policy preflights bates_manifest.json before writing file 1
    out_ref = tmp_path / "b_refuse"
    out_ref.mkdir()
    (out_ref / "bates_manifest.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ProductionRefusal) as exc:
        run_workflow("apply-bates-production", [f1], out_ref, collision_policy="refuse")
    assert exc.value.code == "OUTPUT_EXISTS"
    assert list(out_ref.glob("*.pdf")) == [], "Y2: refused run must write zero PDFs"


# ── Y5: SystemExit(143) rollback in apply_bates_batch & extract_attachments ──
def test_y5_systemexit_rolls_back_bates_batch_and_extract_attachments(tmp_path: Path):
    f1 = _make_pdf(tmp_path / "s1.pdf", "First")
    f2 = _make_pdf(tmp_path / "s2.pdf", "Second")
    out_b = tmp_path / "bates_out"
    import workpaper_engine.production.marks_bates as mb

    orig_apply = mb.apply_production_marks
    calls = {"n": 0}

    def _boom_on_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise SystemExit(143)
        return orig_apply(*args, **kwargs)

    with patch.object(mb, "apply_production_marks", side_effect=_boom_on_second):
        with pytest.raises(SystemExit):
            apply_bates_batch([{"sourcePath": str(f1)}, {"sourcePath": str(f2)}], out_b)
    assert list(out_b.glob("*.pdf")) == [], "Y5: apply_bates_batch leaked files on SystemExit"

    # extract_attachments
    att_pdf = tmp_path / "with_atts.pdf"
    _make_pdf(att_pdf, "Has two attachments")
    with pikepdf.open(att_pdf, allow_overwriting_input=True) as pdf:
        pdf.attachments["a1.txt"] = b"one"
        pdf.attachments["a2.txt"] = b"two"
        pdf.save(att_pdf)
    ext_dir = tmp_path / "ext_out"
    import workpaper_engine.production.assembly as asm

    orig_pub = asm.publish_new_bytes
    ec = {"n": 0}

    def _boom_ext(*args, **kwargs):
        ec["n"] += 1
        if ec["n"] == 2:
            raise SystemExit(143)
        return orig_pub(*args, **kwargs)

    with patch.object(asm, "publish_new_bytes", side_effect=_boom_ext):
        with pytest.raises(SystemExit):
            extract_attachments(att_pdf, ext_dir)
    assert list(ext_dir.iterdir()) == [], "Y5: extract_attachments leaked files on SystemExit"


# ── Y11: skip policy cannot silently skip pdfa/cleanup/cleanup_ocr/a11y ──────
@pytest.mark.parametrize("step_type", ["pdfa", "cleanup", "cleanup_ocr", "accessibility_repair"])
def test_y11_skip_policy_fails_on_colliding_required_step(tmp_path: Path, step_type: str):
    src = _make_scanned_pdf(tmp_path / "y11.pdf") if step_type == "cleanup_ocr" else _make_pdf(tmp_path / "y11.pdf", "Y11 Test")
    out_dir = tmp_path / "y11_out"
    out_dir.mkdir()
    (out_dir / "y11_prod_s0.pdf").write_bytes(b"%PDF-1.4 EXISTING\n")
    wf = {"id": f"y11-{step_type}", "name": f"Y11 {step_type}", "steps": [{"type": step_type}]}
    res = run_workflow(wf, [src], out_dir, collision_policy="skip")
    assert res["failedCount"] == 1 and res["runStatus"] == "failed", (
        f"Y11: {step_type} skipped under collision_policy='skip' must fail, got {res}"
    )
    assert "STEP_SKIPPED_COLLISION" in json.dumps(res["logs"])


# ── Y6: verify_output_not_blank_and_matches catches 55% page cover ───────────
def test_y6_catches_55_percent_covered_page(tmp_path: Path):
    src = _make_pdf(tmp_path / "y6_src.pdf", "Balance Sheet $8,175.00 " * 5)
    covered = tmp_path / "y6_cov.pdf"
    with pikepdf.open(src) as pdf:
        # Cover ~55% of the page with a solid dark rectangle
        rect_s = pdf.make_stream(b"q 0.2 0.2 0.2 rg 0 0 612 440 re f Q\n")
        c_obj = pdf.pages[0].obj["/Contents"]
        pdf.pages[0].obj[Name("/Contents")] = Array([c_obj, rect_s]) if not isinstance(c_obj, Array) else Array([*c_obj, rect_s])
        pdf.save(covered)
    ok, why = verify_output_not_blank_and_matches(src.read_bytes(), covered.read_bytes(), label="y6_55pct")
    assert not ok, f"Y6: expected 55%-covered page to fail verification, got ({ok}, {why})"


# ── Shared acceptance corpus across core operations ──────────────────────────
def test_shared_acceptance_corpus_across_operations(tmp_path: Path):
    corpus = _build_shared_acceptance_corpus(tmp_path / "corpus")
    out_dir = tmp_path / "outs"
    out_dir.mkdir()

    for key, src in corpus.items():
        # Optimize
        opt_out = out_dir / f"{key}_opt.pdf"
        optimize_pdf(src, opt_out, profile="office")
        ok, why = verify_output_not_blank_and_matches(src.read_bytes(), opt_out.read_bytes(), expect_text=(key != "skewed_scan_tick"), label=f"opt:{key}")
        assert ok, f"Shared optimize {key} failed: {why}"

        # Normalize
        norm_out = out_dir / f"{key}_norm.pdf"
        normalize_page_sizes(src, norm_out, target_size="a4")
        with pikepdf.open(norm_out) as pdf:
            assert len(pdf.pages) >= 1
            if key == "reportlab_form":
                assert str(pdf.Root["/AcroForm"]["/Fields"][0].get("/V")) == "$8,175.00"
            elif key == "radio_nested":
                assert "/AcroForm" in pdf.Root and len(pdf.Root["/AcroForm"]["/Fields"]) == 2
            elif key == "hidden_layer":
                assert "/OCProperties" in pdf.Root
            elif key == "rotated_page":
                assert int(pdf.pages[0].obj.get("/Rotate", 0)) == 90

        # Crop
        crop_out = out_dir / f"{key}_crop.pdf"
        crop_pages_batch(src, crop_out, margins={"left": 12, "right": 12, "top": 12, "bottom": 12})
        assert crop_out.is_file()

        # N-up / Booklet / Poster impose: hidden_layer and comments_without_ap MUST refuse clearly
        nup_out = out_dir / f"{key}_nup.pdf"
        bk_out = out_dir / f"{key}_booklet.pdf"
        po_out = out_dir / f"{key}_poster.pdf"
        if key in ("hidden_layer", "comments_without_ap"):
            for fn_imp, imp_out, imp_kw in [
                (impose_nup, nup_out, {"cols": 2, "rows": 1}),
                (impose_booklet, bk_out, {"binding_edge": "left"}),
                (tile_poster, po_out, {"cols": 2, "rows": 2, "overlap_pt": 18}),
            ]:
                with pytest.raises(ProductionRefusal) as exc:
                    fn_imp(src, imp_out, **imp_kw)
                assert exc.value.code in ("HIDDEN_LAYERS_UNSUPPORTED", "MISSING_ANNOTATION_APPEARANCE")
        else:
            impose_nup(src, nup_out, cols=2, rows=1)
            impose_booklet(src, bk_out, binding_edge="left")
            tile_poster(src, po_out, cols=2, rows=2, overlap_pt=18)
            assert nup_out.is_file() and bk_out.is_file() and po_out.is_file()

        # Marks apply + remove
        mk_out = out_dir / f"{key}_mk.pdf"
        rm_out = out_dir / f"{key}_rm.pdf"
        apply_production_marks(src, mk_out, mark_id="acc_mk", header_footer={"header": {"right": "ACC DRAFT"}})
        remove_production_marks(mk_out, rm_out, mark_id="acc_mk")
        assert rm_out.is_file()

        # Accessibility repair
        a11y_out = out_dir / f"{key}_a11y.pdf"
        repair_accessibility(src, a11y_out, title=f"Shared {key}", language="en-US")
        assert a11y_out.is_file()

        # PDF/A-2b: cmyk_logo MUST refuse clearly; others succeed or give clear refusal
        pdfa_out = out_dir / f"{key}_pdfa.pdf"
        if key == "cmyk_logo":
            with pytest.raises(ProductionRefusal) as exc:
                convert_pdfa(src, pdfa_out, profile="pdfa-2b")
            assert exc.value.code == "PDFA_UNSUPPORTED_COLORSPACE"
        else:
            try:
                convert_pdfa(src, pdfa_out, profile="pdfa-2b")
                assert pdfa_out.is_file()
            except ProductionRefusal:
                assert not pdfa_out.exists()

        # Deskew & cleanup
        dk_out = out_dir / f"{key}_dk.pdf"
        deskew_scanned_pages(src, dk_out)
        cln_out = out_dir / f"{key}_cln.pdf"
        apply_scan_cleanup(src, cln_out, options={"normalizeBackground": True})
        assert dk_out.is_file() and cln_out.is_file()

        # Regenerate TOC (only contents_with_note has a generated TOC)
        if key == "contents_with_note":
            toc_out = out_dir / "8_toc_regen.pdf"
            res_toc = regenerate_toc(src, toc_out, toc_heading="Updated Contents")
            assert len(res_toc["droppedTocComments"]) >= 1

    # Workflows across shared acceptance corpus
    all_docs = list(corpus.values())
    for wf_id in ("optimize-financial-statements-email", "normalize-letter-legal", "produce-final-qc-report"):
        wf_out = out_dir / f"wf_{wf_id}"
        wf_res = run_workflow(wf_id, all_docs, wf_out)
        assert wf_res["failedCount"] == 0, f"Shared workflow {wf_id} failed: {wf_res.get('failedFiles')} / {wf_res.get('logs')}"


# ── 7 Deliberate-break checks ────────────────────────────────────────────────
def _check_comments_not_shifted(src: Path, out: Path) -> bool:
    with pikepdf.open(src) as s_pdf, pikepdf.open(out) as o_pdf:
        s_mb = [float(x) for x in s_pdf.pages[0].obj["/MediaBox"]]
        o_mb = [float(x) for x in o_pdf.pages[0].obj["/MediaBox"]]
        s_r = [float(x) for x in s_pdf.pages[0].obj["/Annots"][0]["/Rect"]]
        o_r = [float(x) for x in o_pdf.pages[0].obj["/Annots"][0]["/Rect"]]
        s_rel = ((s_r[0] - s_mb[0]) / (s_mb[2] - s_mb[0]), (s_r[1] - s_mb[1]) / (s_mb[3] - s_mb[1]))
        o_rel = ((o_r[0] - o_mb[0]) / (o_mb[2] - o_mb[0]), (o_r[1] - o_mb[1]) / (o_mb[3] - o_mb[1]))
        return abs(s_rel[0] - o_rel[0]) < 0.08 and abs(s_rel[1] - o_rel[1]) < 0.08


def _check_nup_links_valid(out: Path, expected_page_idx: int) -> bool:
    with pikepdf.open(out) as pdf:
        for p in pdf.pages:
            for a in (p.obj.get("/Annots") or []):
                if a.get("/Subtype") == Name("/Link"):
                    dest = a.get("/Dest")
                    if dest is None and isinstance(a.get("/A"), Dictionary) and a["/A"].get("/S") == Name("/GoTo"):
                        dest = a["/A"].get("/D")
                    if isinstance(dest, Array) and len(dest) > 0:
                        target_obj = dest[0].objgen
                        for idx, pg in enumerate(pdf.pages):
                            if pg.obj.objgen == target_obj:
                                return idx == expected_page_idx
    return False


def _check_stamp_has_ap(out: Path) -> bool:
    with pikepdf.open(out) as pdf:
        for a in (pdf.pages[0].obj.get("/Annots") or []):
            if a.get("/Subtype") == Name("/Stamp"):
                ap = a.get("/AP")
                return isinstance(ap, Dictionary) and "/N" in ap
    return False


def _check_toc_labels_and_links(out: Path) -> bool:
    with pikepdf.open(out) as pdf:
        if "/PageLabels" not in pdf.Root:
            return False
        links = [a for a in (pdf.pages[0].obj.get("/Annots") or []) if a.get("/Subtype") == Name("/Link")]
        if not links:
            return False
        for lnk in links:
            d = lnk.get("/Dest")
            if d is None and isinstance(lnk.get("/A"), Dictionary) and lnk["/A"].get("/S") == Name("/GoTo"):
                d = lnk["/A"].get("/D")
            if not isinstance(d, Array) or not any(pg.obj.objgen == d[0].objgen for pg in pdf.pages[1:]):
                return False
        return True


def test_seven_deliberate_breaks_are_caught(tmp_path: Path):
    # 1. Comments shifted
    cm_src = _build_shared_acceptance_corpus(tmp_path / "c")["comments_with_ap"]
    cm_bad = tmp_path / "b1_shifted.pdf"
    with pikepdf.open(cm_src) as pdf:
        pdf.pages[0].obj["/Annots"][0][Name("/Rect")] = Array([20, 20, 44, 44])
        pdf.save(cm_bad)
    assert _check_comments_not_shifted(cm_src, cm_src) is True
    assert _check_comments_not_shifted(cm_src, cm_bad) is False, "Break 1 (shifted comment) not caught"

    # 2. N-up links wrong
    l_src = _make_pdf(tmp_path / "l_src.pdf", "Linked doc", pages=4)
    with pikepdf.open(l_src, allow_overwriting_input=True) as pdf:
        lnk = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([50, 700, 150, 725]),
            Dest=Array([pdf.pages[2].obj, Name("/Fit")]), P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([lnk])
        pdf.save(l_src)
    l_nup = tmp_path / "l_nup.pdf"
    impose_nup(l_src, l_nup, cols=2, rows=1)
    assert _check_nup_links_valid(l_nup, expected_page_idx=1) is True
    l_bad = tmp_path / "b2_bad_nup_link.pdf"
    with pikepdf.open(l_nup) as pdf:
        lnk_obj = pdf.pages[0].obj["/Annots"][0]
        if "/Dest" in lnk_obj:
            lnk_obj[Name("/Dest")] = Array([pdf.pages[0].obj, Name("/Fit")])
        elif isinstance(lnk_obj.get("/A"), Dictionary):
            lnk_obj["/A"][Name("/D")] = Array([pdf.pages[0].obj, Name("/Fit")])
        pdf.save(l_bad)
    assert _check_nup_links_valid(l_bad, expected_page_idx=1) is False, "Break 2 (wrong N-up link) not caught"

    # 3. OCR text dropped (simulate searchable OCR layer dropped after cleanup)
    ocr_good = _make_pdf(tmp_path / "ocr_good.pdf", "Invoice Total $8,175.00 Approved Searchable Layer")
    ocr_bad = _make_scanned_pdf(tmp_path / "b3_ocr_drop.pdf", angle=0.0)
    ok3, _ = verify_output_not_blank_and_matches(ocr_good.read_bytes(), ocr_bad.read_bytes(), expect_text=True, max_page_mad=None, label="ocr_drop")
    assert not ok3, "Break 3 (dropped OCR text) not caught"

    # 4. Contents labels and links wrong (regenerate_toc writes /PageLabels + /A /GoTo /D links)
    toc_src = _build_shared_acceptance_corpus(tmp_path / "c2")["contents_with_note"]
    toc_good = tmp_path / "c2_toc_good.pdf"
    regenerate_toc(toc_src, toc_good, toc_heading="Contents")
    assert _check_toc_labels_and_links(toc_good) is True
    toc_bad = tmp_path / "b4_toc_bad.pdf"
    with pikepdf.open(toc_good) as pdf:
        del pdf.Root["/PageLabels"]
        pdf.save(toc_bad)
    assert _check_toc_labels_and_links(toc_bad) is False, "Break 4 (wrong TOC labels/links) not caught"

    # 5. Stamp appearance removed (both helper AND impose_nup refuse!)
    assert _check_stamp_has_ap(cm_src) is True
    ap_bad = tmp_path / "b5_no_ap.pdf"
    with pikepdf.open(cm_src) as pdf:
        del pdf.pages[0].obj["/Annots"][0]["/AP"]
        pdf.save(ap_bad)
    assert _check_stamp_has_ap(ap_bad) is False, "Break 5 (stamp AP removed) not caught"
    with pytest.raises(ProductionRefusal) as exc_ap:
        impose_nup(ap_bad, tmp_path / "b5_nup.pdf", cols=2, rows=1)
    assert exc_ap.value.code == "MISSING_ANNOTATION_APPEARANCE"

    # 6. Deskew reversed (actual estimated skew drops toward 0 for real deskew, worsens when reversed)
    sk_src = _make_scanned_pdf(tmp_path / "sk_src.pdf", angle=4.0)
    sk_before = abs(float(detect_skew_angle(render_page_rgb(sk_src.read_bytes(), 0, dpi=120))["angleDeg"]))
    sk_good = tmp_path / "sk_good.pdf"
    deskew_scanned_pages(sk_src, sk_good)
    sk_after = abs(float(detect_skew_angle(render_page_rgb(sk_good.read_bytes(), 0, dpi=120))["angleDeg"]))
    assert sk_after < sk_before, f"Real deskew did not reduce skew: before={sk_before}, after={sk_after}"
    sk_rev = tmp_path / "b6_deskew_rev.pdf"
    _make_scanned_pdf(sk_rev, angle=8.0)  # rotated wrong way (+4 -> +8)
    sk_after_rev = abs(float(detect_skew_angle(render_page_rgb(sk_rev.read_bytes(), 0, dpi=120))["angleDeg"]))
    assert sk_after_rev > sk_before, f"Break 6 (deskew reversed) not caught: before={sk_before}, rev={sk_after_rev}"

    # 7. Accessibility text dropped
    a_src = _make_pdf(tmp_path / "a_src.pdf", "Financial Schedule Balance $8,175.00 Unchanged")
    a_out = tmp_path / "a_out.pdf"
    repair_accessibility(a_src, a_out, title="Schedule", language="en-US")
    ok7_good, _ = verify_output_not_blank_and_matches(a_src.read_bytes(), a_out.read_bytes(), label="a11y_good")
    assert ok7_good
    a_bad = _make_pdf(tmp_path / "b7_a11y_drop.pdf", "X")
    ok7_bad, _ = verify_output_not_blank_and_matches(a_src.read_bytes(), a_bad.read_bytes(), label="a11y_drop")
    assert not ok7_bad, "Break 7 (accessibility text dropped) not caught"


def test_marks_bates_bundled_fonts_match_meipass_layout(tmp_path: Path):
    """Verify all 4 Vera*.ttf fonts bundled by app/scripts/build-engine.mjs resolve in normal & frozen _MEIPASS mode."""
    import shutil
    import reportlab
    import workpaper_engine.production.marks_bates as mb

    src_fonts = Path(reportlab.__file__).parent / "fonts"
    expected_files = ("Vera.ttf", "VeraBd.ttf", "VeraIt.ttf", "VeraBI.ttf")
    for fn in expected_files:
        assert (src_fonts / fn).is_file(), f"Missing ReportLab font: {fn}"

    # Every key in _BUNDLED_FONT_MAP must map to one of the 4 fonts copied by build-engine.mjs
    for font_key, (_reg, ttf_name) in mb._BUNDLED_FONT_MAP.items():
        assert ttf_name in expected_files, f"{font_key} maps to unbundled font {ttf_name}"

    # Simulate PyInstaller frozen sys._MEIPASS/reportlab/fonts
    fake_meipass = tmp_path / "meipass"
    fake_fonts = fake_meipass / "reportlab" / "fonts"
    fake_fonts.mkdir(parents=True)
    for fn in expected_files:
        shutil.copy2(src_fonts / fn, fake_fonts / fn)

    with patch.object(mb, "_BUNDLED_FONT_DIR", fake_fonts), patch.object(mb, "_REGISTERED_BUNDLED_FONTS", set()):
        for font_key in mb._BUNDLED_FONT_MAP:
            reg = mb._ensure_bundled_font(font_key)
            assert reg

