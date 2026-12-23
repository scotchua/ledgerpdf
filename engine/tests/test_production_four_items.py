"""Failing-first & regression tests for repairs-four-items-brief.md: Z1, Z2, Z3, V1, V3, plus code-mutation break checks."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw
import pypdfium2 as pdfium
import pytest
import reportlab
from reportlab.lib.pagesizes import legal, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "production_validation"))

from run_validation import verify_output_not_blank_and_matches  # noqa: E402
from workpaper_engine import session_store  # noqa: E402
from workpaper_engine.production.assembly import assemble_documents, regenerate_toc  # noqa: E402
from workpaper_engine.production.common import (  # noqa: E402
    ProductionRefusal,
    extract_all_text,
    render_page_rgb,
)
from workpaper_engine.production.marks_bates import apply_production_marks  # noqa: E402
from workpaper_engine.production.optimizer import optimize_pdf  # noqa: E402
from workpaper_engine.production import page_production as pp_mod  # noqa: E402
from workpaper_engine.production.page_production import (  # noqa: E402
    deskew_scanned_pages,
    impose_nup,
    normalize_page_sizes,
)
from workpaper_engine.production.preview import preview_production_operation  # noqa: E402
from workpaper_engine.production.workflows import run_workflow  # noqa: E402


def _vera_font() -> str:
    if "FourItemsVera" not in pdfmetrics.getRegisteredFontNames():
        fp = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
        pdfmetrics.registerFont(TTFont("FourItemsVera", str(fp)))
    return "FourItemsVera"


def _make_pdf(path: Path, text: str, pagesize=letter, pages: int = 1) -> Path:
    fn = _vera_font()
    c = canvas.Canvas(str(path), pagesize=pagesize, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 11)
        w, h = pagesize
        c.drawString(54, h - 72, f"{text} p{i + 1}")
        c.drawString(360, h - 140, "$8,175.00")
        c.showPage()
    c.save()
    return path


def _make_skewed_scan_with_figure(path: Path, *, angle: float = 0.0) -> tuple[Path, tuple[float, float]]:
    """Create a letter-sized scan image with horizontal ledger lines and a figure on the right."""
    img = Image.new("RGB", (850, 1100), (255, 255, 255))
    d = ImageDraw.Draw(img)
    for y in range(180, 780, 56):
        d.line([(90, y), (740, y)], fill=(35, 35, 35), width=3)
        d.rectangle([110, y - 18, 340, y - 6], fill=(40, 40, 40))
    # Prominent dark block representing a figure at a known image spot (600, 348)
    fig_x, fig_y = 600, 348
    d.rectangle([fig_x - 30, fig_y - 14, fig_x + 30, fig_y + 2], fill=(20, 20, 20))
    if angle:
        # PIL rotates CCW for +angle around center (425, 550)
        import math
        img = img.rotate(angle, expand=False, fillcolor=(255, 255, 255))
        rad = math.radians(-angle)
        dx, dy = fig_x - 425.0, (fig_y - 6) - 550.0
        rx = 425.0 + dx * math.cos(rad) - dy * math.sin(rad)
        ry = 550.0 + dx * math.sin(rad) + dy * math.cos(rad)
        tick_pdf = (rx * letter[0] / 850.0, (1100.0 - ry) * letter[1] / 1100.0)
    else:
        tick_pdf = (fig_x * letter[0] / 850.0, (1100.0 - (fig_y - 6)) * letter[1] / 1100.0)
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawImage(ImageReader(img), 0, 0, width=letter[0], height=letter[1])
    c.showPage()
    c.save()
    return path, tick_pdf


def _embed_binder_with_tick(src_pdf: Path, tick_xy: tuple[float, float]) -> Path:
    """Attach a real LedgerPDF session and a real PDF tick annotation at tick_xy."""
    x, y = tick_xy
    session = {
        "formatVersion": 1,
        "pages": [{"id": "pg_0", "sourcePath": str(src_pdf), "sourcePage": 0, "rotation": 0}],
        "marks": [{"id": "mk_tick_1", "kind": "tick", "page": "pg_0", "nx": round(x / 612.0, 4), "ny": round(1.0 - y / 792.0, 4), "text": "✓"}],
        "tapes": [],
    }
    with pikepdf.open(str(src_pdf), allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        ap = pdf.make_stream(b"q 0 0.5 0 RG 2 w 2 10 m 7 4 l 16 16 l S Q")
        ap[Name("/Type")] = Name("/XObject")
        ap[Name("/Subtype")] = Name("/Form")
        ap[Name("/BBox")] = Array([0, 0, 18, 18])
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Stamp"),
            Name=Name("/LedgerPDFTick"),
            Rect=Array([round(x - 9, 2), round(y - 9, 2), round(x + 9, 2), round(y + 9, 2)]),
            Contents=pikepdf.String("Agreed to bank"),
            P=p0.obj,
            F=4,
            AP=Dictionary(N=ap),
        ))
        annots = p0.obj.get("/Annots") or Array()
        annots.append(annot)
        p0.obj[Name("/Annots")] = annots
        session_store.embed_session(pdf, session)
        pdf.save(str(src_pdf))
    return src_pdf


def _phrase_bbox_pdfium(pdf_bytes: bytes, page_index: int, needle: str) -> tuple[float, float, float, float] | None:
    with pdfium.PdfDocument(pdf_bytes) as doc:
        page = doc[page_index]
        tp = page.get_textpage()
        try:
            full = tp.get_text_range(0, tp.count_chars())
            idx = full.find(needle)
            if idx < 0:
                return None
            boxes = []
            for ci in range(idx, idx + len(needle)):
                ch = full[ci]
                if ch.isspace():
                    continue
                b = tp.get_charbox(ci)
                if b and (b[2] - b[0] > 0.05) and (b[3] - b[1] > 0.05):
                    boxes.append(b)
            if not boxes:
                return None
            return (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
        finally:
            tp.close()
            page.close()


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ── Z1: Blank boxes with Replace on must remove nothing ──────────────────────
def test_z1_blank_boxes_with_replace_preserve_header_footer_and_bates(tmp_path: Path):
    src = _make_pdf(tmp_path / "z1_src.pdf", "Financial Workpaper")
    marked = tmp_path / "z1_marked.pdf"
    apply_production_marks(
        src,
        marked,
        header_footer={
            "header": {"left": "AUDIT HEADER"},
            "footer": {"right": "AUDIT FOOTER"},
        },
        bates={"prefix": "B-", "start": 1, "digits": 4, "position": "bottom_left"},
    )

    # Apply watermark with blank/whitespace header & footer boxes and replace='*'
    wm_out = tmp_path / "z1_wm.pdf"
    apply_production_marks(
        marked,
        wm_out,
        header_footer={
            "header": {"left": "", "center": "   ", "right": ""},
            "footer": {"left": "", "center": "", "right": "  "},
        },
        watermark={"kind": "text", "text": "CONFIDENTIAL", "opacity": 0.25},
        replace_existing_mark_id="*",
    )
    txt = "\n".join(extract_all_text(wm_out.read_bytes()))
    assert "AUDIT HEADER" in txt, f"Z1: header was deleted by blank boxes! txt={txt!r}"
    assert "AUDIT FOOTER" in txt, f"Z1: footer was deleted by blank boxes! txt={txt!r}"
    assert "B-0001" in txt, f"Z1: Bates was deleted by blank boxes! txt={txt!r}"
    assert "CONFIDENTIAL" in txt, f"Z1: watermark missing! txt={txt!r}"

    # Blank boxes ONLY with replace='*' removes nothing
    noop_out = tmp_path / "z1_noop.pdf"
    res_noop = apply_production_marks(
        marked,
        noop_out,
        header_footer={"header": {"left": " "}, "footer": {"right": ""}},
        replace_existing_mark_id="*",
    )
    assert res_noop["removedPreviousMarks"] == 0, f"Z1: blank-only replace removed {res_noop['removedPreviousMarks']} mark(s)"
    txt2 = "\n".join(extract_all_text(noop_out.read_bytes()))
    assert "AUDIT HEADER" in txt2 and "AUDIT FOOTER" in txt2 and "B-0001" in txt2


# ── Z2: Header/Footer and Bates in one spot never overlap ────────────────────
@pytest.mark.parametrize("position", [
    "top_left", "top_center", "top_right",
    "bottom_left", "bottom_center", "bottom_right",
])
def test_z2_bates_and_hf_same_spot_no_overlap_all_six_positions(tmp_path: Path, position: str):
    src = _make_pdf(tmp_path / f"z2_{position}.pdf", "Corner Test")
    band, slot = position.split("_", 1)
    hf_band = "header" if band == "top" else "footer"
    label_txt = f"CORNER {position.upper()}"
    bates_txt = "EX-000042"
    out = tmp_path / f"z2_{position}_out.pdf"
    apply_production_marks(
        src,
        out,
        header_footer={hf_band: {slot: label_txt}, "fontSize": 9.0},
        bates={"prefix": "EX-", "start": 42, "digits": 6, "position": position},
    )
    data = out.read_bytes()
    b_label = _phrase_bbox_pdfium(data, 0, label_txt)
    b_bates = _phrase_bbox_pdfium(data, 0, bates_txt)
    assert b_label is not None, f"Z2 ({position}): missing label text {label_txt!r}"
    assert b_bates is not None, f"Z2 ({position}): missing Bates text {bates_txt!r}"
    assert not _boxes_overlap(b_label, b_bates), (
        f"Z2 ({position}): label box {b_label} overlaps Bates box {b_bates}"
    )
    pw, ph = letter
    for name, box in (("label", b_label), ("bates", b_bates)):
        assert box[0] >= 0 and box[1] >= 0 and box[2] <= pw and box[3] <= ph, (
            f"Z2 ({position}): {name} box {box} outside page {(pw, ph)}"
        )


def test_z2_refuses_when_bates_cannot_fit_corner(tmp_path: Path):
    tiny = _make_pdf(tmp_path / "z2_tiny.pdf", "Tiny", pagesize=(72, 40))
    out = tmp_path / "z2_tiny_out.pdf"
    with pytest.raises(ProductionRefusal) as exc:
        apply_production_marks(
            tiny,
            out,
            header_footer={"footer": {"right": "Line1\nLine2\nLine3"}, "fontSize": 9.0},
            bates={"prefix": "VERY-LONG-BATES-", "start": 1, "digits": 6, "position": "bottom_right"},
        )
    assert exc.value.code == "MARK_CORNER_NO_SPACE"
    assert "bottom_right" in str(exc.value)
    assert not out.exists()


# ── Z3: Binder session dropped on changing deskew/normalize, kept if unchanged ─
def test_z3_binder_session_dropped_on_change_and_kept_when_unchanged(tmp_path: Path):
    expected_msg = "This copy keeps your marks as comments but can no longer be edited as a LedgerPDF binder. Your original is unchanged."

    # (a) 2.5-degree skewed scanned binder
    dk_src, dk_tick_xy = _make_skewed_scan_with_figure(tmp_path / "z3_dk.pdf", angle=2.5)
    _embed_binder_with_tick(dk_src, dk_tick_xy)
    dk_sha = sha256(dk_src.read_bytes()).hexdigest()
    dk_out = tmp_path / "z3_dk_out.pdf"

    prev_dk = preview_production_operation("production_deskew", {"path": str(dk_src.resolve()), "output": str(dk_out.resolve())})
    assert any(expected_msg in ln for ln in prev_dk["potentialLosses"]), (
        f"Z3 deskew preview missing session-drop message: {prev_dk['potentialLosses']}"
    )

    res_dk = deskew_scanned_pages(dk_src, dk_out)
    assert res_dk["pages"][0]["applied"] is True
    assert res_dk["sessionDropped"] is True
    assert res_dk["sessionPreserved"] is False
    assert res_dk["sessionNotice"] == expected_msg
    assert sha256(dk_src.read_bytes()).hexdigest() == dk_sha
    with pikepdf.open(str(dk_out)) as pdf:
        assert session_store.read_session(pdf)["found"] is False, "Z3: deskewed copy still has stale session!"
        annots = [a for a in (pdf.pages[0].obj.get("/Annots") or []) if a.get("/Subtype") == Name("/Stamp")]
        assert len(annots) == 1, "Z3: tick comment missing after deskew"
        rect = [float(v) for v in annots[0]["/Rect"]]
        cx, cy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
        # Expected un-rotated figure position in PDF points (600, 342 in 850x1100 image)
        exp_x = 600.0 * letter[0] / 850.0
        exp_y = (1100.0 - 342.0) * letter[1] / 1100.0
        assert abs(cx - exp_x) < 10.0 and abs(cy - exp_y) < 10.0, (
            f"Z3: deskewed tick ({cx:.1f}, {cy:.1f}) far from straightened figure ({exp_x:.1f}, {exp_y:.1f})"
        )

    # (b) Legal -> Letter binder
    nm_src = _make_pdf(tmp_path / "z3_legal.pdf", "Legal Binder", pagesize=legal)
    src_fig_box = _phrase_bbox_pdfium(nm_src.read_bytes(), 0, "$8,175.00")
    assert src_fig_box is not None
    nm_tick_xy = (src_fig_box[2] + 18.0, (src_fig_box[1] + src_fig_box[3]) / 2.0)
    _embed_binder_with_tick(nm_src, nm_tick_xy)
    nm_sha = sha256(nm_src.read_bytes()).hexdigest()
    nm_out = tmp_path / "z3_letter_out.pdf"

    prev_nm = preview_production_operation("production_normalize", {
        "path": str(nm_src.resolve()),
        "output": str(nm_out.resolve()),
        "target_size": "letter",
    })
    assert any(expected_msg in ln for ln in prev_nm["potentialLosses"]), (
        f"Z3 normalize preview missing session-drop message: {prev_nm['potentialLosses']}"
    )

    res_nm = normalize_page_sizes(nm_src, nm_out, target_size="letter")
    assert res_nm["sessionDropped"] is True
    assert res_nm["sessionPreserved"] is False
    assert res_nm["sessionNotice"] == expected_msg
    assert sha256(nm_src.read_bytes()).hexdigest() == nm_sha
    with pikepdf.open(str(nm_out)) as pdf:
        assert session_store.read_session(pdf)["found"] is False, "Z3: normalized copy still has stale session!"
        annots = [a for a in (pdf.pages[0].obj.get("/Annots") or []) if a.get("/Subtype") == Name("/Stamp")]
        assert len(annots) == 1
        rect = [float(v) for v in annots[0]["/Rect"]]
        tick_cx, tick_cy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
    out_fig_box = _phrase_bbox_pdfium(nm_out.read_bytes(), 0, "$8,175.00")
    assert out_fig_box is not None
    scale = letter[1] / legal[1]
    exp_gap = 18.0 * scale
    got_gap = tick_cx - out_fig_box[2]
    got_dy = tick_cy - (out_fig_box[1] + out_fig_box[3]) / 2.0
    assert abs(got_gap - exp_gap) < 4.0 and abs(got_dy) < 4.0, (
        f"Z3: tick misaligned vs figure after legal->letter: gap={got_gap:.2f} (exp {exp_gap:.2f}), dy={got_dy:.2f}"
    )

    # (c) Unchanged straight scan & unchanged Letter binder MUST KEEP session!
    st_src, st_tick = _make_skewed_scan_with_figure(tmp_path / "z3_straight.pdf", angle=0.0)
    _embed_binder_with_tick(st_src, st_tick)
    st_out = tmp_path / "z3_straight_out.pdf"
    prev_st = preview_production_operation("production_deskew", {"path": str(st_src.resolve()), "output": str(st_out.resolve())})
    assert not any("no longer be edited" in ln for ln in prev_st["potentialLosses"])
    res_st = deskew_scanned_pages(st_src, st_out)
    assert res_st["sessionPreserved"] is True and res_st["sessionDropped"] is False
    with pikepdf.open(str(st_out)) as pdf:
        assert session_store.read_session(pdf)["found"] is True

    lt_src = _make_pdf(tmp_path / "z3_letter_same.pdf", "Already Letter", pagesize=letter)
    _embed_binder_with_tick(lt_src, (430.0, 652.0))
    lt_out = tmp_path / "z3_letter_same_out.pdf"
    prev_lt = preview_production_operation("production_normalize", {
        "path": str(lt_src.resolve()),
        "output": str(lt_out.resolve()),
        "target_size": "letter",
    })
    assert not any("no longer be edited" in ln for ln in prev_lt["potentialLosses"])
    res_lt = normalize_page_sizes(lt_src, lt_out, target_size="letter")
    assert res_lt["sessionPreserved"] is True and res_lt["sessionDropped"] is False
    with pikepdf.open(str(lt_out)) as pdf:
        assert session_store.read_session(pdf)["found"] is True


# ── V1: 4x4+ grid check catches WHITE boxes & erased figures ─────────────────
def test_v1_grid_check_catches_white_55pct_and_erased_figure(tmp_path: Path):
    src = _make_pdf(tmp_path / "v1_src.pdf", "Balance Sheet Row " * 2)
    # 1. Untouched optimize passes
    opt = tmp_path / "v1_opt.pdf"
    optimize_pdf(src, opt, profile="office")
    ok_opt, why_opt = verify_output_not_blank_and_matches(src.read_bytes(), opt.read_bytes(), label="v1_opt")
    assert ok_opt, f"V1: untouched optimize failed: {why_opt}"

    # 2. WHITE box covering right 55% of page MUST fail!
    w55 = tmp_path / "v1_white55.pdf"
    with pikepdf.open(src) as pdf:
        rect_s = pdf.make_stream(b"q 1 1 1 rg 275 0 337 792 re f Q\n")
        c_obj = pdf.pages[0].obj["/Contents"]
        pdf.pages[0].obj[Name("/Contents")] = Array([c_obj, rect_s]) if not isinstance(c_obj, Array) else Array([*c_obj, rect_s])
        pdf.save(w55)
    ok_w55, why_w55 = verify_output_not_blank_and_matches(src.read_bytes(), w55.read_bytes(), label="v1_w55")
    assert not ok_w55, f"V1: white box over right 55% was NOT caught! ({ok_w55}, {why_w55})"

    # 3. Single erased figure ($8,175.00) with WHITE box MUST fail!
    fig_box = _phrase_bbox_pdfium(src.read_bytes(), 0, "$8,175.00")
    assert fig_box is not None
    wfig = tmp_path / "v1_white_fig.pdf"
    with pikepdf.open(src) as pdf:
        x0, y0, x1, y1 = fig_box[0] - 2, fig_box[1] - 2, fig_box[2] + 2, fig_box[3] + 2
        rect_s = pdf.make_stream(f"q 1 1 1 rg {x0:.2f} {y0:.2f} {x1 - x0:.2f} {y1 - y0:.2f} re f Q\n".encode("ascii"))
        c_obj = pdf.pages[0].obj["/Contents"]
        pdf.pages[0].obj[Name("/Contents")] = Array([c_obj, rect_s]) if not isinstance(c_obj, Array) else Array([*c_obj, rect_s])
        pdf.save(wfig)
    ok_fig, why_fig = verify_output_not_blank_and_matches(src.read_bytes(), wfig.read_bytes(), label="v1_fig")
    assert not ok_fig, f"V1: white box erasing one figure ($8,175.00) was NOT caught! ({ok_fig}, {why_fig})"


# ── V3: Bates step under collision_policy='skip' fails with STEP_SKIPPED_COLLISION
def test_v3_bates_skip_policy_fails_file(tmp_path: Path):
    src = _make_pdf(tmp_path / "v3_src.pdf", "Bates Skip Doc")
    out_dir = tmp_path / "v3_out"
    out_dir.mkdir()
    (out_dir / "v3_src_prod_s0.pdf").write_bytes(b"%PDF-1.4 EXISTING\n")
    res = run_workflow("apply-bates-production", [src], out_dir, collision_policy="skip")
    assert res["failedCount"] == 1 and res["runStatus"] == "failed", (
        f"V3: skipped Bates step must fail file, got {res}"
    )
    assert "STEP_SKIPPED_COLLISION" in json.dumps(res["logs"])


# ── 3 Code-Mutation Deliberate-Break Tests (changing CODE, not output file!) ─
def test_code_mutation_breaks_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Shifted comments — mutate _transform_annot_in_place
    def _check_norm_comment_pos(src: Path, out: Path) -> None:
        with pikepdf.open(src) as s_pdf, pikepdf.open(out) as o_pdf:
            s_r = [float(v) for v in s_pdf.pages[0].obj["/Annots"][0]["/Rect"]]
            o_r = [float(v) for v in o_pdf.pages[0].obj["/Annots"][0]["/Rect"]]
            scale = letter[1] / legal[1]
            dx = (letter[0] - legal[0] * scale) / 2.0
            exp_x = s_r[0] * scale + dx
            exp_y = s_r[1] * scale
            assert abs(o_r[0] - exp_x) < 2.5 and abs(o_r[1] - exp_y) < 2.5, (
                f"Comment shifted: got {(o_r[0], o_r[1])}, expected {(exp_x, exp_y)}"
            )

    cm_src = _make_pdf(tmp_path / "cm_legal.pdf", "Comment Pos", pagesize=legal)
    with pikepdf.open(cm_src, allow_overwriting_input=True) as pdf:
        ap = pdf.make_stream(b"q 1 0 0 rg 0 0 24 24 re f Q")
        ap[Name("/Type")] = Name("/XObject")
        ap[Name("/Subtype")] = Name("/Form")
        ap[Name("/BBox")] = Array([0, 0, 24, 24])
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Stamp"), Name=Name("/Approved"),
            Rect=Array([200, 700, 224, 724]), P=pdf.pages[0].obj, F=4, AP=Dictionary(N=ap),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        pdf.save(cm_src)

    good_cm = tmp_path / "cm_good.pdf"
    normalize_page_sizes(cm_src, good_cm, target_size="letter")
    _check_norm_comment_pos(cm_src, good_cm)

    monkeypatch.setattr(pp_mod, "_transform_annot_in_place", lambda *a, **kw: True)
    bad_cm = tmp_path / "cm_bad.pdf"
    normalize_page_sizes(cm_src, bad_cm, target_size="letter")
    with pytest.raises(AssertionError, match="Comment shifted"):
        _check_norm_comment_pos(cm_src, bad_cm)
    monkeypatch.undo()

    # 2. Removed stamp appearance — mutate _transform_annot_in_place to drop /AP
    def _check_stamp_ap_and_ink(out: Path) -> None:
        with pikepdf.open(out) as pdf:
            st = pdf.pages[0].obj["/Annots"][0]
            assert isinstance(st.get("/AP"), Dictionary) and "/N" in st["/AP"], "Stamp /AP missing"

    _check_stamp_ap_and_ink(good_cm)
    orig_tx = pp_mod._transform_annot_in_place

    def _drop_ap(annot_obj, mat, preserve_size_rotate=False):
        if "/AP" in annot_obj:
            del annot_obj["/AP"]
        return orig_tx(annot_obj, mat, preserve_size_rotate=preserve_size_rotate)

    monkeypatch.setattr(pp_mod, "_transform_annot_in_place", _drop_ap)
    bad_ap = tmp_path / "cm_bad_ap.pdf"
    normalize_page_sizes(cm_src, bad_ap, target_size="letter")
    with pytest.raises(AssertionError, match="Stamp /AP missing"):
        _check_stamp_ap_and_ink(bad_ap)
    monkeypatch.undo()

    # 3. Wrong rebuilt contents labels — mutate pikepdf Name("/r") shift via assembly helper
    import workpaper_engine.production.assembly as asm_mod

    toc_in = _make_pdf(tmp_path / "toc_in.pdf", "Body Page", pages=2)
    with pikepdf.open(toc_in, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/D"), St=1)]))
        pdf.save(toc_in)
    asm_pdf = tmp_path / "asm_toc.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(toc_in)}], asm_pdf, title="Binder", include_toc=True)

    def _check_toc_labels(out: Path) -> None:
        with pikepdf.open(out) as pdf:
            nums = list(pdf.Root["/PageLabels"]["/Nums"])
            assert len(nums) >= 4, f"Missing shifted body label: {nums}"
            assert str(nums[1].get("/S")) == "/r", f"TOC page label must be /r, got {nums}"
            assert int(nums[2]) == 1 and str(nums[3].get("/S")) == "/D", f"Body label wrong: {nums}"

    good_toc = tmp_path / "toc_good.pdf"
    regenerate_toc(asm_pdf, good_toc, toc_heading="Contents")
    _check_toc_labels(good_toc)

    orig_save = asm_mod.save_pdf_bytes

    def _corrupt_labels_in_save(pdf_obj):
        pdf_obj.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/D"), St=99)]))
        return orig_save(pdf_obj)

    monkeypatch.setattr(asm_mod, "save_pdf_bytes", _corrupt_labels_in_save)
    bad_toc = tmp_path / "toc_bad.pdf"
    regenerate_toc(asm_pdf, bad_toc, toc_heading="Contents")
    with pytest.raises(AssertionError, match="Body label wrong|Missing shifted body label"):
        _check_toc_labels(bad_toc)
