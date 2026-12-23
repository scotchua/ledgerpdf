"""Stage 2 failing-first acceptance tests (A1-A11, A13, A14, B4-B6, B17, B18, C4-C6)."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import zlib

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageDraw
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.production.assembly import assemble_documents
from workpaper_engine.production.cli_dispatch import handle_production_command
from workpaper_engine.production.common import ProductionRefusal, compute_image_similarity, render_page_rgb
from workpaper_engine.production.marks_bates import apply_production_marks, preview_production_marks
from workpaper_engine.production.optimizer import analyze_space_usage, optimize_pdf
from workpaper_engine.production.page_production import (
    crop_pages_batch,
    deskew_scanned_pages,
    detect_whitespace_bounds,
    edit_page_boxes,
    impose_booklet,
    impose_nup,
    normalize_page_sizes,
    tile_poster,
)
from workpaper_engine.production.standards import convert_pdfa
from workpaper_engine.production.workflows import run_workflow


def _make_geom_pdf(path: Path, *, rotate: int = 0, user_unit: float = 1.0, trim_inset: bool = True, with_stamp: bool = False) -> Path:
    """Create a page with shifted MediaBox, inset CropBox, smaller TrimBox, asymmetric marker, and text."""
    raw = path.with_suffix(".geom.raw.pdf")
    c = canvas.Canvas(str(raw), pagesize=(612, 792), invariant=1)
    # Paint distinctive asymmetric colored corner bar near top-left (inside CropBox, OUTSIDE TrimBox if inset!)
    c.setFillColorRGB(0.85, 0.1, 0.1)
    c.rect(20, 720, 120, 40, fill=1, stroke=0)
    # Paint body text inside TrimBox
    c.setFillColorRGB(0.05, 0.05, 0.05)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(120, 500, f"TOP-MARKER ROT-{rotate} $8,175.00")
    c.setFont("Helvetica", 11)
    c.drawString(120, 460, "TRIM-SAFE BODY LINE")
    c.showPage()
    c.save()

    with pikepdf.open(raw) as pdf:
        p = pdf.pages[0]
        # Shift content & boxes by (+36, +72) so MediaBox is non-zero
        orig_stream = bytes(p.obj["/Contents"].read_bytes())
        p.obj[Name("/Contents")] = pdf.make_stream(b"q 1 0 0 1 36 72 cm\n" + orig_stream + b"\nQ\n")
        p.obj[Name("/MediaBox")] = Array([36, 72, 648, 864])
        p.obj[Name("/CropBox")] = Array([46, 82, 638, 854])
        if trim_inset:
            # Smaller TrimBox that cuts off the red bar if Form XObject uses TrimBox!
            p.obj[Name("/TrimBox")] = Array([110, 160, 560, 740])
        if rotate:
            p.obj[Name("/Rotate")] = rotate
        if user_unit != 1.0:
            p.obj[Name("/UserUnit")] = user_unit
        if with_stamp:
            stamp = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/Stamp"),
                Name=Name("/LedgerPDFTick"),
                Rect=Array([400, 550, 440, 590]),
                Contents=pikepdf.String("Ev-A Tick Mark"),
                F=4,
            ))
            p.obj[Name("/Annots")] = Array([stamp])
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def _has_red_pixels(img: Image.Image) -> bool:
    arr = np.asarray(img.convert("RGB"), dtype=np.int16)
    red_mask = (arr[:, :, 0] > 170) & (arr[:, :, 1] < 80) & (arr[:, :, 2] < 80)
    return int(red_mask.sum()) > 15


# ---------------------------------------------------------------------------
# A1 / A2 / A4 / A7: Page rotations 0, 90, 180, 270 + shifted boxes + TrimBox + UserUnit 2 + Stamp
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_a1_a4_a7_normalize_matches_rendered_source_and_keeps_red_bar_and_stamp(tmp_path: Path, rot: int):
    src = _make_geom_pdf(tmp_path / f"geom_{rot}.pdf", rotate=rot, user_unit=2.0, trim_inset=True, with_stamp=True)
    out = tmp_path / f"norm_{rot}.pdf"
    normalize_page_sizes(src, out, target_size="letter", auto_orientation=True, scale_mode="fit")

    src_img = render_page_rgb(src.read_bytes(), 0, dpi=96)
    out_img = render_page_rgb(out.read_bytes(), 0, dpi=96)
    assert _has_red_pixels(src_img), "Fixture sanity: red bar should be visible in source"
    assert _has_red_pixels(out_img), f"A7: normalize rot={rot} clipped red bar (likely used TrimBox!)"

    sim = compute_image_similarity(src_img, out_img)
    assert sim["rmse"] < 28.0, f"A1: normalize rot={rot} visual mismatch (RMSE={sim['rmse']} — double rotation or UserUnit bug!)"

    with pikepdf.open(out) as pdf:
        annots = list(pdf.pages[0].obj.get("/Annots") or [])
        assert any(a.get("/Subtype") == Name("/Stamp") for a in annots), f"A4: normalize rot={rot} dropped LedgerPDF /Stamp!"


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_a2_a7_impose_nup_booklet_poster_honor_rotation_and_cropbox(tmp_path: Path, rot: int):
    src = _make_geom_pdf(tmp_path / f"imp_{rot}.pdf", rotate=rot, user_unit=2.0, trim_inset=True)
    out_nup = tmp_path / f"nup_{rot}.pdf"
    impose_nup(src, out_nup, cols=2, rows=1, sheet_size="letter", landscape=True)
    nup_img = render_page_rgb(out_nup.read_bytes(), 0, dpi=96)
    assert _has_red_pixels(nup_img), f"A2/A7: impose_nup rot={rot} clipped red bar!"

    out_bk = tmp_path / f"bk_{rot}.pdf"
    impose_booklet(src, out_bk, sheet_size="letter", binding_edge="left")
    bk_img = render_page_rgb(out_bk.read_bytes(), 0, dpi=96)
    assert _has_red_pixels(bk_img), f"A2/A7: impose_booklet rot={rot} clipped red bar!"

    out_tile = tmp_path / f"tile_{rot}.pdf"
    tile_poster(src, out_tile, cols=2, rows=2, overlap_pt=12.0)
    tile_imgs = [render_page_rgb(out_tile.read_bytes(), i, dpi=72) for i in range(4)]
    assert any(_has_red_pixels(im) for im in tile_imgs), f"A2/A7: tile_poster rot={rot} lost red bar!"


# ---------------------------------------------------------------------------
# A3 / A14: Crop maps rotated pixels accurately & never widens CropBox
# ---------------------------------------------------------------------------

def test_a3_a14_crop_respects_rotation_and_never_widens_cropbox(tmp_path: Path):
    src = _make_geom_pdf(tmp_path / "rot_crop.pdf", rotate=90, trim_inset=False)
    orig_cb = [46.0, 82.0, 638.0, 854.0]
    bounds = detect_whitespace_bounds(src.read_bytes(), 0, padding_pt=10.0)
    assert bounds[0] >= orig_cb[0] - 0.1 and bounds[1] >= orig_cb[1] - 0.1
    assert bounds[2] <= orig_cb[2] + 0.1 and bounds[3] <= orig_cb[3] + 0.1

    out = tmp_path / "cropped.pdf"
    res = crop_pages_batch(src, out, auto_whitespace=False, margins={"left": 10, "right": 10, "top": 10, "bottom": 10})
    assert res.get("geometryChanged") is True
    assert res.get("hiddenContentNotice"), "A14: crop must disclose hidden content remains"
    with pikepdf.open(out) as pdf:
        new_cb = [float(x) for x in pdf.pages[0].obj["/CropBox"]]
        assert new_cb[0] >= orig_cb[0] and new_cb[1] >= orig_cb[1]
        assert new_cb[2] <= orig_cb[2] and new_cb[3] <= orig_cb[3]


# ---------------------------------------------------------------------------
# A6: Deskew MUST NOT rasterize native-text or straight pages
# ---------------------------------------------------------------------------

def test_a6_deskew_preserves_native_text_pages_without_rasterizing(tmp_path: Path):
    src = _make_geom_pdf(tmp_path / "native.pdf", rotate=0, trim_inset=False)
    out = tmp_path / "deskewed.pdf"
    res = deskew_scanned_pages(src, out)
    assert res["pages"][0]["applied"] is False
    with pdfium.PdfDocument(out.read_bytes()) as doc:
        tp = doc[0].get_textpage()
        txt = tp.get_text_range(0, tp.count_chars()) if tp.count_chars() > 0 else ""
        tp.close()
    assert "TOP-MARKER" in txt, "A6: deskew MUST NOT rasterize native-text page!"


# ---------------------------------------------------------------------------
# A8: Named destinations (/Dests, /Names/Dests) and /A /GoTo bookmarks preserved
# ---------------------------------------------------------------------------

def test_a8_named_dest_and_goto_bookmarks_preserved(tmp_path: Path):
    raw = tmp_path / "bm.raw.pdf"
    c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
    c.drawString(54, 720, "Page 1")
    c.showPage()
    c.drawString(54, 720, "Page 2")
    c.showPage()
    c.save()
    src = tmp_path / "named_bm.pdf"
    with pikepdf.open(raw) as pdf:
        p1_obj = pdf.pages[1].obj
        pdf.Root[Name("/Names")] = Dictionary(
            Dests=Dictionary(Names=Array([pikepdf.String("sec2"), Array([p1_obj, Name("/Fit")])]))
        )
        bm_named = pdf.make_indirect(Dictionary(Title=pikepdf.String("NamedSec2"), Dest=pikepdf.String("sec2")))
        bm_goto = pdf.make_indirect(Dictionary(
            Title=pikepdf.String("GoToSec2"),
            A=Dictionary(S=Name("/GoTo"), D=Array([p1_obj, Name("/Fit")])),
        ))
        bm_named[Name("/Next")] = bm_goto
        bm_goto[Name("/Prev")] = bm_named
        pdf.Root[Name("/Outlines")] = pdf.make_indirect(Dictionary(
            Type=Name("/Outlines"), First=bm_named, Last=bm_goto, Count=2
        ))
        bm_named[Name("/Parent")] = pdf.Root["/Outlines"]
        bm_goto[Name("/Parent")] = pdf.Root["/Outlines"]
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/r"))]))
        pdf.save(src)
    raw.unlink(missing_ok=True)

    out_norm = tmp_path / "bm_norm.pdf"
    normalize_page_sizes(src, out_norm, target_size="a4")
    with pikepdf.open(out_norm) as pdf:
        with pdf.open_outline() as ol:
            titles = [str(it.title) for it in ol.root]
    assert "NamedSec2" in titles and "GoToSec2" in titles, f"A8: normalize dropped named/GoTo bookmarks: {titles}"

    out_asm = tmp_path / "bm_asm.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(src), "title": "Doc"}], out_asm, include_toc=True)
    with pikepdf.open(out_asm) as pdf:
        with pdf.open_outline() as ol:
            child_titles = [str(ch.title) for it in ol.root for ch in it.children]
    assert "NamedSec2" in child_titles and "GoToSec2" in child_titles, f"A8: assemble dropped named/GoTo bookmarks: {child_titles}"


# ---------------------------------------------------------------------------
# A9 / A10 / A13 / C4 / C6: Archive lossless, 16-bit gray, /OC, metadataRemoved/Kept, space keys
# ---------------------------------------------------------------------------

def test_a9_a10_a13_c6_archive_lossless_16bit_oc_metadata_and_space_keys(tmp_path: Path):
    raw = tmp_path / "img16.pdf"
    c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
    c.setTitle("Keep Title")
    c.setAuthor("Alice Auditor")
    c.drawString(54, 720, "Image test $8,175.00")
    c.showPage()
    c.save()

    src = tmp_path / "rich_img.pdf"
    with pikepdf.open(raw) as pdf:
        # 16-bit gray image (2x2 gradient)
        px16 = np.array([[0, 20000], [40000, 65535]], dtype=">u2").tobytes()
        s16 = Stream(pdf, zlib.compress(px16))
        s16[Name("/Type")] = Name("/XObject")
        s16[Name("/Subtype")] = Name("/Image")
        s16[Name("/Width")] = 2
        s16[Name("/Height")] = 2
        s16[Name("/ColorSpace")] = Name("/DeviceGray")
        s16[Name("/BitsPerComponent")] = 16
        s16[Name("/Filter")] = Name("/FlateDecode")
        s16[Name("/OC")] = pdf.make_indirect(Dictionary(Type=Name("/OCG"), Name=pikepdf.String("HiddenLayer")))
        res = pdf.pages[0].obj["/Resources"]
        xo = res.get("/XObject") or Dictionary()
        xo[Name("/Im16")] = pdf.make_indirect(s16)
        res[Name("/XObject")] = xo
        pdf.pages[0].obj[Name("/Contents")] = pdf.make_stream(
            bytes(pdf.pages[0].obj["/Contents"].read_bytes()) + b"\nq 200 0 0 200 54 400 cm /Im16 Do Q\n"
        )
        pdf.save(src)
    raw.unlink(missing_ok=True)

    # C6: space analyzer exposes duplicateImageGroups and signatures.present
    space = analyze_space_usage(src)
    assert "duplicateImageGroups" in space
    assert isinstance(space.get("signatures"), dict) and "present" in space["signatures"]

    # A9 / A10: Archive leaves every pixel identical and preserves 16-bit + /OC
    out_arch = tmp_path / "archive.pdf"
    optimize_pdf(src, out_arch, profile="archive", options={"deduplicateImages": True})
    sim = compute_image_similarity(render_page_rgb(src.read_bytes(), 0, dpi=96), render_page_rgb(out_arch.read_bytes(), 0, dpi=96))
    assert sim["rmse"] == 0.0, f"A9: Archive profile altered pixels (RMSE={sim['rmse']})"
    with pikepdf.open(out_arch) as pdf:
        im16 = pdf.pages[0].obj["/Resources"]["/XObject"]["/Im16"]
        assert int(im16["/BitsPerComponent"]) == 16, "A10: 16-bit gray image was down-converted!"
        assert "/OC" in im16, "A10: /OC optional content layer was dropped!"

    # A13: cleanMetadata reports metadataRemoved and metadataKept
    out_clean = tmp_path / "clean.pdf"
    clean_res = optimize_pdf(src, out_clean, profile="smallest", options={"cleanMetadata": True})
    assert "metadataRemoved" in clean_res and "metadataKept" in clean_res
    assert "Author" in clean_res["metadataRemoved"]
    assert "Title" in clean_res["metadataKept"]


# ---------------------------------------------------------------------------
# A11 / A14: PDF/A validates BEFORE publish, refuses unembedded fonts, preserves metadata, N-up 6/8/9
# ---------------------------------------------------------------------------

def test_a11_a14_pdfa_refuses_unembedded_and_empty_boxes_and_nup_mappings(tmp_path: Path):
    # Unembedded Helvetica PDF -> convert_pdfa MUST refuse BEFORE publishing!
    src = _make_geom_pdf(tmp_path / "unemb.pdf", rotate=0, trim_inset=False)
    out_pdfa = tmp_path / "never_pdfa.pdf"
    with pytest.raises(ProductionRefusal, match="UNEMBEDDED_FONT|PDFA_VALIDATION_FAILED"):
        convert_pdfa(src, out_pdfa, profile="pdfa-2b")
    assert not out_pdfa.exists(), "A11: Non-conformant PDF/A MUST NOT be published!"

    # A14: edit_page_boxes refuses empty {}
    with pytest.raises(ProductionRefusal, match="INVALID_BOX"):
        edit_page_boxes(src, tmp_path / "empty_box.pdf", boxes={})

    # A14: N-up per_sheet=6 -> 3x2, 8 -> 4x2, 9 -> 3x3
    for per, expected in ((6, "3x2"), (8, "4x2"), (9, "3x3")):
        out_n = tmp_path / f"nup_{per}.pdf"
        res = handle_production_command({
            "cmd": "production_impose_nup",
            "path": str(src.resolve()),
            "output": str(out_n.resolve()),
            "per_sheet": per,
            "authorized_inputs": {str(src.resolve()): sha256(src.read_bytes()).hexdigest()},
            "approved_output_roots": [str(tmp_path.resolve())],
        })
        assert res is not None and res["ok"] is True
        assert res["result"]["layout"] == expected, f"A14: per_sheet={per} gave {res['result']['layout']}"


# ---------------------------------------------------------------------------
# B4 / B5 / B6 / B17 / B18 / C5: Marks & Bates
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_b4_bates_prints_upright_in_bottom_right_on_rotated_pages(tmp_path: Path, rot: int):
    src = _make_geom_pdf(tmp_path / f"bates_{rot}.pdf", rotate=rot, trim_inset=False)
    out = tmp_path / f"bates_out_{rot}.pdf"
    apply_production_marks(src, out, bates={"prefix": "LP-", "start": 42, "digits": 6, "position": "bottom_right"})
    # Verify text extracts AND rendered Bates ink sits in the displayed bottom-right corner across all 4 rotations!
    with pdfium.PdfDocument(out.read_bytes()) as doc:
        pg = doc[0]
        tp = pg.get_textpage()
        full = tp.get_text_range(0, tp.count_chars())
        tp.close()
        pg.close()
    assert "LP-000042" in full, f"B4: Bates text missing on rot={rot}"
    src_arr = np.asarray(render_page_rgb(src.read_bytes(), 0, dpi=96), dtype=np.int16)
    out_arr = np.asarray(render_page_rgb(out.read_bytes(), 0, dpi=96), dtype=np.int16)
    diff = np.max(np.abs(out_arr - src_arr), axis=2) > 20
    ys, xs = np.where(diff)
    assert len(xs) > 10, f"B4: no visible Bates ink rendered on rot={rot}"
    h_px, w_px = diff.shape
    mean_x = float(xs.mean())
    mean_y = float(ys.mean())  # image y increases downward, so bottom is > 0.85 * h_px
    assert mean_x > w_px * 0.60 and mean_y > h_px * 0.85, (
        f"B4: rot={rot} Bates ink landed at ({mean_x:.1f},{mean_y:.1f}) on {w_px}x{h_px} instead of bottom-right!"
    )


def test_b5_collision_detection_catches_raster_scan_ink(tmp_path: Path):
    img = Image.new("RGB", (612, 792), (255, 255, 255))
    d = ImageDraw.Draw(img)
    # Paint dark ink right where header_left will print (top-left margin area)
    d.rectangle((20, 10, 260, 70), fill=(10, 10, 10))
    buf = BytesIO()
    img.save(buf, format="PNG")
    src = tmp_path / "scan_ink.pdf"
    c = canvas.Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 0, 0, width=612, height=792)
    c.showPage()
    c.save()

    prev = preview_production_marks(src, header_footer={"header": {"left": "COLLIDING HEADER"}})
    assert prev["collisionCount"] > 0, "B5: collision check MUST detect overlap on raster scan ink!"


def test_b6_bates_workflow_continues_numbering_after_resume(tmp_path: Path):
    f1 = _make_geom_pdf(tmp_path / "b1.pdf")
    f2 = _make_geom_pdf(tmp_path / "b2.pdf")
    out_dir = tmp_path / "bates_wf"
    out_dir.mkdir()
    ckpt = tmp_path / "bates.ckpt.json"

    r1 = run_workflow("apply-bates-production", [f1, f2], out_dir, checkpoint_path=ckpt, max_files=1)
    assert r1["paused"] is True
    r2 = run_workflow("apply-bates-production", [f1, f2], out_dir, checkpoint_path=ckpt, resume=True)
    assert r2["runStatus"] == "done"
    b1 = r1["logs"][0]["steps"][0]["batesEnd"]
    b2 = r2["logs"][1]["steps"][0]["batesStart"]
    assert b1 != b2, f"B6: Bates repeated after resume! {b1} == {b2}"


def test_b17_b18_c5_watermark_rotation_first_page_unicode_and_no_double_bates(tmp_path: Path):
    raw = tmp_path / "two.pdf"
    c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
    c.drawString(54, 720, "Page One")
    c.showPage()
    c.drawString(54, 720, "Page Two")
    c.showPage()
    c.save()

    out = tmp_path / "marks_ok.pdf"
    apply_production_marks(
        raw, out,
        header_footer={
            "firstPageDifferent": True,
            "header": {"left": "Résumé — München — €1,250.00"},
            "footer": {"right": "{bates}"},
        },
        watermark={"kind": "text", "text": "DRAFT", "rotation": 0},
        bates={"prefix": "AB-", "start": 1, "digits": 4, "position": "bottom_right"},
    )
    with pdfium.PdfDocument(out.read_bytes()) as doc:
        p1_txt = doc[0].get_textpage().get_text_range(0, 500)
        p2_txt = doc[1].get_textpage().get_text_range(0, 500)
    # B17: firstPageDifferent suppresses default header on page 1
    assert "München" not in p1_txt, f"B17: firstPageDifferent leaked header onto page 1: {p1_txt!r}"
    # B18: Unicode extracted cleanly (no tofu boxes!)
    assert "Résumé" in p2_txt and "München" in p2_txt and "€1,250.00" in p2_txt, f"B18: Unicode mangled: {p2_txt!r}"
    # C5: Bates printed ONCE (not duplicated!)
    assert p2_txt.count("AB-0002") == 1, f"C5: Bates duplicated on page 2: {p2_txt!r}"


def test_a5_filled_form_values_preserved_in_normalize_deskew_and_poster(tmp_path: Path):
    raw = tmp_path / "form_a5.raw.pdf"
    c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
    c.drawString(54, 720, "Schedule A")
    c.showPage()
    c.save()
    src = tmp_path / "form_a5.pdf"
    with pikepdf.open(raw) as pdf:
        p0 = pdf.pages[0]
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Tx"),
            T=pikepdf.String("AccountTotal"),
            V=pikepdf.String("$8,175.00"),
            Rect=Array([72, 620, 260, 648]),
            P=p0.obj,
        ))
        p0.obj[Name("/Annots")] = Array([widget])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([widget]))
        pdf.save(src)
    raw.unlink(missing_ok=True)

    out_norm = tmp_path / "form_norm.pdf"
    normalize_page_sizes(src, out_norm, target_size="a4")
    # P3: Normalize keeps form fields LIVE (never double-drawn into content stream!)
    with pikepdf.open(out_norm) as pdf:
        assert "/AcroForm" in pdf.Root, "A5: /AcroForm dropped in normalize"
        assert str(pdf.Root["/AcroForm"]["/Fields"][0].get("/V")) == "$8,175.00"
        c_obj = pdf.pages[0].obj["/Contents"]
        raw_c = b"".join(bytes(s.read_bytes()) for s in c_obj) if isinstance(c_obj, Array) else bytes(c_obj.read_bytes())
        assert b"$8,175.00" not in raw_c

    out_deskew = tmp_path / "form_deskew.pdf"
    deskew_scanned_pages(src, out_deskew)
    with pikepdf.open(out_deskew) as pdf:
        assert len(list(pdf.pages[0].obj.get("/Annots") or [])) == 1, "A5: native widget dropped in deskew"

    # Give the widget a real appearance stream so PDFium FPDFPage_Flatten bakes it cleanly (P1/P3/P7)
    src_ap = tmp_path / "form_a5_ap.pdf"
    with pikepdf.open(src) as pdf:
        ap = pdf.make_stream(b"BT /F1 10 Tf 2 8 Td ($8,175.00) Tj ET\n")
        ap[Name("/Type")] = Name("/XObject")
        ap[Name("/Subtype")] = Name("/Form")
        ap[Name("/BBox")] = Array([0, 0, 188, 28])
        ap[Name("/Resources")] = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"))))
        pdf.pages[0].obj["/Annots"][0][Name("/AP")] = Dictionary(N=ap)
        pdf.save(src_ap)
    out_poster = tmp_path / "form_poster.pdf"
    tile_poster(src_ap, out_poster, cols=2, rows=2, overlap_pt=18.0)
    all_tile_txt = ""
    with pdfium.PdfDocument(out_poster.read_bytes()) as doc:
        for i in range(len(doc)):
            all_tile_txt += doc[i].get_textpage().get_text_range(0, 500)
    assert "$8,175.00" in all_tile_txt, f"A5: filled form value vanished in tile_poster: {all_tile_txt!r}"


def test_a11_a14_embedded_pdfa_preserves_metadata_refuses_dup_3b_and_maps_verapdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from workpaper_engine.production import standards as std_mod

    import reportlab
    ttf_candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
    ]
    ttf = next((p for p in ttf_candidates if p.is_file()), None)
    if ttf is None:
        pytest.skip("No embedded TTF test font present")
    if "LPLibSansTest" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("LPLibSansTest", str(ttf)))

    src = tmp_path / "emb_meta.pdf"
    c = canvas.Canvas(str(src), pagesize=letter, invariant=1, initialFontName="LPLibSansTest")
    c.setTitle("FY25 Report")
    c.setAuthor("Jane CPA")
    c.setSubject("Annual Audit")
    c.setKeywords("FY25,audit")
    c.setFont("LPLibSansTest", 12)
    c.drawString(54, 720, "Embedded Font PDF/A Test $8,175.00")
    c.showPage()
    c.save()

    monkeypatch.setattr(std_mod, "run_verapdf", lambda p, flavour="2b": {"validator": "veraPDF", "flavour": flavour, "status": "RAN", "passed": True})
    out = tmp_path / "out_pdfa2b.pdf"
    res = convert_pdfa(src, out, profile="pdfa-2b")
    assert res["independentlyValidatedCompliant"] is True, f"A14: passing veraPDF RAN+passed=True mapped falsely: {res}"
    with pikepdf.open(out) as pdf:
        info = pdf.trailer["/Info"]
        assert str(info.get("/Author")) == "Jane CPA", "A11: Author overwritten!"
        assert str(info.get("/Subject")) == "Annual Audit", "A11: Subject dropped!"
        assert str(info.get("/Keywords")) == "FY25,audit", "A11: Keywords dropped!"

    # A11: 3b duplicate attachment refused
    src3 = tmp_path / "with_dup.pdf"
    with pikepdf.open(src) as pdf:
        pdf.attachments["dup.txt"] = b"ORIGINAL"
        pdf.save(src3)
    dup_file = tmp_path / "dup.txt"
    dup_file.write_bytes(b"REPLACEMENT")
    # P6: PDF/A-3b is removed and refused explicitly by name
    with pytest.raises(ProductionRefusal, match="UNSUPPORTED_PDFA_PROFILE"):
        convert_pdfa(src3, tmp_path / "never3b.pdf", profile="pdfa-3b", embedded_files=[{"path": str(dup_file)}])
