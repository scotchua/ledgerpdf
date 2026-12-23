"""Failing-first tests for repairs-stages1-2-final-brief.md Commit 1: P1-P13, T8."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image
import pytest
import reportlab
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.cli_dispatch import _dispatch
from workpaper_engine.production.common import ProductionRefusal, extract_all_text, render_page_rgb
from workpaper_engine.production.marks_bates import apply_production_marks
from workpaper_engine.production.optimizer import _deduplicate_images, optimize_pdf
from workpaper_engine.production.page_production import (
    impose_booklet,
    impose_nup,
    normalize_page_sizes,
    tile_poster,
)
from workpaper_engine.production.preview import preview_production_operation
from workpaper_engine.production.standards import convert_pdfa, run_preflight_profile


def _bundled_font() -> str:
    fn = "S12C1Vera"
    if fn not in pdfmetrics.getRegisteredFontNames():
        fp = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
        pdfmetrics.registerFont(TTFont(fn, str(fp)))
    return fn


def _make_rotated_rich_page_pdf(path: Path, rot: int = 90) -> Path:
    """2-page PDF with tick(/AP), stamp(/AP), note, link, filled text, checked/unchecked box, hidden field."""
    fn = _bundled_font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    for i in range(2):
        c.setFont(fn, 14)
        c.drawString(60, 700, f"PAGE {i + 1} CASH $8,175.00")
        c.showPage()
    c.save()

    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        fields: list[Any] = []
        for i, p in enumerate(pdf.pages):
            p.obj[Name("/Rotate")] = rot
            # Tick mark with bright green /AP
            tick_ap = pdf.make_stream(b"q 0 0.7 0 RG 3 w 4 12 m 10 4 l 22 22 l S Q\n")
            tick_ap[Name("/Type")] = Name("/XObject")
            tick_ap[Name("/Subtype")] = Name("/Form")
            tick_ap[Name("/BBox")] = Array([0, 0, 26, 26])
            tick = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Stamp"),
                Rect=Array([60, 620, 86, 646]),
                T=pikepdf.String("LedgerPDF"),
                Contents=pikepdf.String("Tick"),
                AP=Dictionary(N=tick_ap),
                P=p.obj,
            ))
            # Text stamp with red box /AP
            st_ap = pdf.make_stream(b"q 0.85 0.1 0.1 rg 0 0 90 24 re f Q\n")
            st_ap[Name("/Type")] = Name("/XObject")
            st_ap[Name("/Subtype")] = Name("/Form")
            st_ap[Name("/BBox")] = Array([0, 0, 90, 24])
            stamp = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Stamp"),
                Rect=Array([120, 620, 210, 644]),
                Contents=pikepdf.String("APPROVED"),
                AP=Dictionary(N=st_ap),
                P=p.obj,
            ))
            # Text note (with appearance stream required by X2)
            nt_ap = pdf.make_stream(b"q 0.9 0.8 0.1 rg 0 0 20 20 re f 0 0 0 RG 1 w 0 0 20 20 re S Q\n")
            nt_ap[Name("/Type")] = Name("/XObject")
            nt_ap[Name("/Subtype")] = Name("/Form")
            nt_ap[Name("/BBox")] = Array([0, 0, 20, 20])
            note = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Text"),
                Rect=Array([240, 620, 260, 640]),
                Contents=pikepdf.String("Review variance $250"),
                AP=Dictionary(N=nt_ap),
                P=p.obj,
            ))
            # Internal link from page 1 -> page 2, page 2 -> page 1
            tgt = pdf.pages[1 - i].obj
            link = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Link"),
                Rect=Array([60, 580, 180, 600]),
                Contents=pikepdf.String(f"Go to page {2 - i}"),
                A=Dictionary(S=Name("/GoTo"), D=Array([tgt, Name("/Fit")])),
                P=p.obj,
            ))
            # Filled text field
            tx_ap = pdf.make_stream(b"BT /F1 10 Tf 2 6 Td (99123.45) Tj ET\n")
            tx_ap[Name("/Type")] = Name("/XObject")
            tx_ap[Name("/Subtype")] = Name("/Form")
            tx_ap[Name("/BBox")] = Array([0, 0, 110, 20])
            tx_ap[Name("/Resources")] = Dictionary(Font=Dictionary(F1=Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"))))
            tx = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
                T=pikepdf.String(f"Amount_{i + 1}"), V=pikepdf.String("99123.45"),
                Rect=Array([60, 520, 170, 540]),
                AP=Dictionary(N=tx_ap),
                P=p.obj,
            ))
            # Checked checkbox
            cb_on_ap = pdf.make_stream(b"q 0 0 0 RG 1.5 w 0 0 16 16 re S 2 8 m 7 2 l 14 14 l S Q\n")
            cb_on_ap[Name("/Type")] = Name("/XObject")
            cb_on_ap[Name("/Subtype")] = Name("/Form")
            cb_on_ap[Name("/BBox")] = Array([0, 0, 16, 16])
            cb_off_ap = pdf.make_stream(b"q 0 0 0 RG 1.5 w 0 0 16 16 re S Q\n")
            cb_off_ap[Name("/Type")] = Name("/XObject")
            cb_off_ap[Name("/Subtype")] = Name("/Form")
            cb_off_ap[Name("/BBox")] = Array([0, 0, 16, 16])
            cb_on = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Btn"),
                T=pikepdf.String(f"ChkOn_{i + 1}"), V=Name("/Yes"), AS=Name("/Yes"),
                Rect=Array([200, 520, 216, 536]),
                AP=Dictionary(N=Dictionary(Yes=cb_on_ap, Off=cb_off_ap)),
                P=p.obj,
            ))
            # Unchecked checkbox
            cb_off = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Btn"),
                T=pikepdf.String(f"ChkOff_{i + 1}"), V=Name("/Off"), AS=Name("/Off"),
                Rect=Array([230, 520, 246, 536]),
                AP=Dictionary(N=Dictionary(Yes=cb_on_ap, Off=cb_off_ap)),
                P=p.obj,
            ))
            # Hidden field (/F = 2)
            hid_ap = pdf.make_stream(b"q 0 0 1 rg 0 0 80 20 re f Q\n")
            hid_ap[Name("/Type")] = Name("/XObject")
            hid_ap[Name("/Subtype")] = Name("/Form")
            hid_ap[Name("/BBox")] = Array([0, 0, 80, 20])
            hid = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
                T=pikepdf.String(f"Hidden_{i + 1}"), V=pikepdf.String("SECRET_HIDDEN"),
                F=2,
                Rect=Array([300, 520, 380, 540]),
                AP=Dictionary(N=hid_ap),
                P=p.obj,
            ))
            p.obj[Name("/Annots")] = Array([tick, stamp, note, link, tx, cb_on, cb_off, hid])
            fields.extend([tx, cb_on, cb_off, hid])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array(fields))
        with pdf.open_outline() as ol:
            ol.root.append(pikepdf.OutlineItem("Page 1", 0))
            ol.root.append(pikepdf.OutlineItem("Page 2", 1))
        pdf.save(str(path))
    return path


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_nup_booklet_poster_flatten_rotated_marks_and_forms_without_refusal(tmp_path: Path, rot: int):
    """P1, P2, P3, P7: Print layouts flatten via PDFium without refusing forms and report loss."""
    src = _make_rotated_rich_page_pdf(tmp_path / f"rot_{rot}.pdf", rot=rot)
    # Preview must disclose flattening
    prev = preview_production_operation("production_impose_nup", {"path": str(src), "output": str(tmp_path / "p_nup.pdf"), "cols": 2, "rows": 1})
    assert any("comments and form fields become part of the page" in l.lower() for l in prev["potentialLosses"]), prev["potentialLosses"]

    # Must succeed WITHOUT allow_drop_widgets!
    nup_out = tmp_path / f"nup_{rot}.pdf"
    impose_nup(src, nup_out, cols=2, rows=1)
    txt = "\n".join(extract_all_text(nup_out.read_bytes()))
    assert "/Off" not in txt and "/Yes" not in txt
    assert "SECRET_HIDDEN" not in txt
    arr = np.asarray(render_page_rgb(nup_out.read_bytes(), 0, dpi=96), dtype=np.uint8)
    # Check red stamp ink is visibly rendered (not lost or clipped)
    red_px = int(np.sum((arr[:, :, 0] > 180) & (arr[:, :, 1] < 80) & (arr[:, :, 2] < 80)))
    assert red_px > 20, f"Red stamp disappeared in N-up at rot={rot}: {red_px}"

    bk_out = tmp_path / f"bk_{rot}.pdf"
    impose_booklet(src, bk_out, binding_edge="left")
    post_out = tmp_path / f"post_{rot}.pdf"
    tile_poster(src, post_out, cols=2, rows=2, overlap_pt=18.0, page_range="1")
    # P2: At least one poster tile must show the red stamp ink (not lost by double-transform)
    tile_reds = []
    for ti in range(4):
        ta = np.asarray(render_page_rgb(post_out.read_bytes(), ti, dpi=96), dtype=np.uint8)
        tile_reds.append(int(np.sum((ta[:, :, 0] > 180) & (ta[:, :, 1] < 80) & (ta[:, :, 2] < 80))))
    assert max(tile_reds) > 20, f"Poster lost red stamp at rot={rot}: {tile_reds}"


def test_normalize_keeps_rotate_live_fields_landscape_and_all_pages_registered(tmp_path: Path):
    """P1, P3, P13: Normalize preserves /Rotate, keeps fields live (not double-drawn), preserves fields on unchanged pages, and keeps landscape."""
    fn = _bundled_font()
    src = tmp_path / "norm_src.pdf"
    c = canvas.Canvas(str(src), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 12)
    c.drawString(54, 720, "Page 1 Portrait")
    c.showPage()
    c.setPageSize(landscape(letter))
    c.setFont(fn, 12)
    c.drawString(54, 520, "Page 2 Landscape")
    c.showPage()
    c.setPageSize(letter)
    c.setFont(fn, 12)
    c.drawString(54, 720, "Page 3 Rotated 90")
    c.showPage()
    c.save()

    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        fields = []
        pdf.pages[2].obj[Name("/Rotate")] = 90
        for i, p in enumerate(pdf.pages):
            w = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
                T=pikepdf.String(f"F{i + 1}"), V=pikepdf.String(f"Val{i + 1}"),
                Rect=Array([54, 400, 180, 420]), P=p.obj,
            ))
            p.obj[Name("/Annots")] = Array([w])
            fields.append(w)
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array(fields))
        pdf.save(str(src))

    # P13: cli_dispatch normalize defaults auto_orientation=True so landscape stays landscape
    out_all = tmp_path / "norm_all.pdf"
    _dispatch("production_normalize", {"path": str(src), "output": str(out_all), "target_size": "letter"})
    with pikepdf.open(str(out_all)) as pdf:
        # Page 2 landscape stays wider than tall
        mb2 = [float(x) for x in pdf.pages[1].obj["/MediaBox"]]
        assert (mb2[2] - mb2[0]) > (mb2[3] - mb2[1]), f"Landscape page shrunk to portrait: {mb2}"
        # P1: Page 3 keeps /Rotate 90
        assert int(pdf.pages[2].obj.get("/Rotate", 0)) == 90
        # P3: Values must NOT be baked into page content stream
        c_obj = pdf.pages[0].obj["/Contents"]
        raw_c = b"".join(bytes(s.read_bytes()) for s in c_obj) if isinstance(c_obj, Array) else bytes(c_obj.read_bytes())
        assert b"Val1" not in raw_c

    # P3: Normalizing page 1 only keeps all 3 fields registered
    out_p1 = tmp_path / "norm_p1.pdf"
    normalize_page_sizes(src, out_p1, target_size="a4", page_range="1")
    with pikepdf.open(str(out_p1)) as pdf:
        f_list = list(pdf.Root["/AcroForm"]["/Fields"])
        assert len(f_list) == 3, f"Expected all 3 fields registered, got {len(f_list)}"


def test_internal_links_and_bookmarks_remapped_across_page_ops(tmp_path: Path):
    """P5: Internal links and bookmarks point to the matching output sheet/page."""
    src = _make_rotated_rich_page_pdf(tmp_path / "links_src.pdf", rot=0)
    out_n = tmp_path / "links_norm.pdf"
    normalize_page_sizes(src, out_n, target_size="a4")
    with pikepdf.open(str(out_n)) as pdf:
        p0_link = [a for a in pdf.pages[0].obj["/Annots"] if a.get("/Subtype") == Name("/Link")][0]
        dest_og = p0_link["/A"]["/D"][0].objgen
        assert dest_og == pdf.pages[1].obj.objgen, "Normalized link lost target page 2!"

    out_nup = tmp_path / "links_nup.pdf"
    impose_nup(src, out_nup, cols=2, rows=1)
    with pikepdf.open(str(out_nup)) as pdf:
        p0_links = [a for a in (pdf.pages[0].obj.get("/Annots") or []) if a.get("/Subtype") == Name("/Link")]
        assert len(p0_links) >= 1, "Internal links disappeared in N-up!"
        assert p0_links[0]["/A"]["/D"][0].objgen == pdf.pages[0].obj.objgen


def test_optimizer_preserves_decode_oc_masks_skips_nulls_and_reports_not_smaller(tmp_path: Path):
    """P4, P8, P11, T8: /Decode [1 0] never inverted, /OC never merged, null objs skipped, notSmaller reported."""
    import zlib

    src = tmp_path / "opt_decode.pdf"
    with pikepdf.new() as pdf:
        # 1-bit /Decode [1 0] image (black/white inverted)
        raw_1 = bytes([0xFF] * 100)  # with Decode [1 0], 1s render BLACK!
        im1 = pdf.make_stream(zlib.compress(raw_1))
        im1[Name("/Type")] = Name("/XObject")
        im1[Name("/Subtype")] = Name("/Image")
        im1[Name("/Width")] = 40
        im1[Name("/Height")] = 20
        im1[Name("/ColorSpace")] = Name("/DeviceGray")
        im1[Name("/BitsPerComponent")] = 1
        im1[Name("/Decode")] = Array([1, 0])
        im1[Name("/Filter")] = Name("/FlateDecode")

        # Two identical 8-bit images where second has /OC (hidden layer)
        raw_8 = bytes([128] * (20 * 20))
        im_vis = pdf.make_stream(zlib.compress(raw_8))
        im_vis[Name("/Type")] = Name("/XObject")
        im_vis[Name("/Subtype")] = Name("/Image")
        im_vis[Name("/Width")] = 20
        im_vis[Name("/Height")] = 20
        im_vis[Name("/ColorSpace")] = Name("/DeviceGray")
        im_vis[Name("/BitsPerComponent")] = 8
        im_vis[Name("/Filter")] = Name("/FlateDecode")
        im_vis_ref = pdf.make_indirect(im_vis)

        im_hid = pdf.make_stream(zlib.compress(raw_8))
        im_hid[Name("/Type")] = Name("/XObject")
        im_hid[Name("/Subtype")] = Name("/Image")
        im_hid[Name("/Width")] = 20
        im_hid[Name("/Height")] = 20
        im_hid[Name("/ColorSpace")] = Name("/DeviceGray")
        im_hid[Name("/BitsPerComponent")] = 8
        im_hid[Name("/Filter")] = Name("/FlateDecode")
        im_hid[Name("/OC")] = pdf.make_indirect(Dictionary(Type=Name("/OCG"), Name=pikepdf.String("Hidden")))
        im_hid_ref = pdf.make_indirect(im_hid)

        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(ImDec=im1, ImVis=im_vis_ref, ImHid=im_hid_ref))
        pg.obj[Name("/Contents")] = pdf.make_stream(b"q 200 0 0 100 50 600 cm /ImDec Do Q q 40 0 0 40 50 500 cm /ImVis Do Q q 40 0 0 40 120 500 cm /ImHid Do Q\n")
        pdf.save(str(src))

    # P4: Check /Decode [1 0] stays untouched in every profile!
    for prof in ("smallest", "email", "screen", "office", "print", "archive"):
        out = tmp_path / f"opt_{prof}.pdf"
        optimize_pdf(src, out, profile=prof)
        with pikepdf.open(str(out)) as opdf:
            xo = opdf.pages[0].obj["/Resources"]["/XObject"]
            d_im = xo["/ImDec"]
            assert list(float(x) for x in d_im.get("/Decode", [])) == [1.0, 0.0], f"/Decode lost in {prof}"
            assert bytes(d_im.read_raw_bytes()) == zlib.compress(bytes([0xFF] * 100)), f"/Decode image altered in {prof}"
            # P8: /ImVis and /ImHid MUST NOT be merged!
            assert xo["/ImVis"].objgen != xo["/ImHid"].objgen, f"/OC image wrongly merged in {prof}"

    # T8: Optimize normalized PDF with internal links (no crash on null objects!)
    norm_in = _make_rotated_rich_page_pdf(tmp_path / "t8_in.pdf", rot=0)
    norm_mid = tmp_path / "t8_norm.pdf"
    normalize_page_sizes(norm_in, norm_mid, target_size="a4")
    t8_out = tmp_path / "t8_opt.pdf"
    optimize_pdf(norm_mid, t8_out, profile="office")
    assert t8_out.exists()

    # P11: tiny already-compressed PDF reports notSmaller
    tiny = tmp_path / "tiny.pdf"
    fn = _bundled_font()
    c = canvas.Canvas(str(tiny), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 10)
    c.drawString(54, 720, "x")
    c.showPage()
    c.save()
    res_tiny = optimize_pdf(tiny, tmp_path / "tiny_opt.pdf", profile="archive")
    if res_tiny["afterBytes"] >= res_tiny["beforeBytes"]:
        assert res_tiny.get("notSmaller") is True
        assert res_tiny.get("recommendedOriginal") is True


def test_pdfa_2b_only_refuses_1b_3b_cmyk_names_unembedded_fonts_and_accepts_bates(tmp_path: Path):
    """P6 & P12: PDF/A-2b only; refuse 1b/3b by name; refuse DeviceCMYK; name unembedded fonts; Bates stamp passes PDF/A-2b."""
    fn = _bundled_font()
    emb = tmp_path / "emb.pdf"
    c = canvas.Canvas(str(emb), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 11)
    c.drawString(54, 720, "Embedded Cash $8,175.00")
    c.showPage()
    c.save()

    for bad_prof in ("pdfa-1b", "pdfa-3b"):
        with pytest.raises(ProductionRefusal) as exc:
            convert_pdfa(emb, tmp_path / f"bad_{bad_prof}.pdf", profile=bad_prof)
        assert exc.value.code == "UNSUPPORTED_PDFA_PROFILE"
        assert bad_prof.upper().replace("PDFA-", "PDF/A-") in str(exc.value).upper()

    # DeviceCMYK refused
    cmyk = tmp_path / "cmyk.pdf"
    c2 = canvas.Canvas(str(cmyk), pagesize=letter, invariant=1, initialFontName=fn)
    c2.setFillColorCMYK(0.1, 0.2, 0.3, 0.4)
    c2.rect(54, 600, 100, 50, fill=1, stroke=0)
    c2.showPage()
    c2.save()
    with pytest.raises(ProductionRefusal) as exc_cmyk:
        convert_pdfa(cmyk, tmp_path / "cmyk_out.pdf", profile="pdfa-2b")
    assert exc_cmyk.value.code == "PDFA_UNSUPPORTED_COLORSPACE"

    # Unembedded fonts named explicitly
    unemb = tmp_path / "unemb.pdf"
    c3 = canvas.Canvas(str(unemb), pagesize=letter, invariant=1)
    c3.setFont("Helvetica", 11)
    c3.drawString(54, 720, "Helv")
    c3.setFont("Times-Roman", 11)
    c3.drawString(54, 700, "Times")
    c3.showPage()
    c3.save()
    with pytest.raises(ProductionRefusal) as exc_f:
        convert_pdfa(unemb, tmp_path / "unemb_out.pdf", profile="pdfa-2b")
    assert exc_f.value.code == "UNEMBEDDED_FONT"
    assert "Helvetica" in str(exc_f.value)

    # P12: LedgerPDF header + Bates stamp uses embedded font, so PDF/A-2b succeeds!
    bates_pdf = tmp_path / "emb_bates.pdf"
    apply_production_marks(
        emb,
        bates_pdf,
        header_footer={"header": {"left": "FY2025 Review"}},
        bates={"prefix": "ACCT-", "start": 1, "digits": 6},
    )
    res = convert_pdfa(bates_pdf, tmp_path / "emb_bates_pdfa.pdf", profile="pdfa-2b")
    assert res["structuralChecksPassed"] is True


def test_marks_bundled_font_refuses_unprintable_and_scoped_replace_without_self_collision(tmp_path: Path):
    """P9 & P10: Refuse unprintable chars; replacing watermark keeps Bates; replacing header has no self-collision."""
    fn = _bundled_font()
    src = tmp_path / "mk_src.pdf"
    c = canvas.Canvas(str(src), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 11)
    c.drawString(54, 720, "Statement Body $1,000.00")
    c.showPage()
    c.save()

    # P9: Refuse unprintable CJK characters instead of black boxes
    with pytest.raises(ProductionRefusal) as exc_u:
        apply_production_marks(src, tmp_path / "mk_bad.pdf", header_footer={"header": {"left": "財務報告"}})
    assert exc_u.value.code == "UNPRINTABLE_TEXT"

    # P10: Bates then watermark with replace_existing_mark_id="*" keeps Bates!
    with_bates = tmp_path / "with_bates.pdf"
    apply_production_marks(src, with_bates, mark_id="b1", bates={"prefix": "KEEP-", "start": 1, "digits": 4})
    with_wm = tmp_path / "with_wm.pdf"
    apply_production_marks(with_bates, with_wm, mark_id="w1", watermark={"kind": "text", "text": "DRAFT"}, replace_existing_mark_id="*")
    txt = "\n".join(extract_all_text(with_wm.read_bytes()))
    assert "KEEP-0001" in txt, "Replacing watermark wrongly removed Bates stamp!"
    assert "DRAFT" in txt

    # P10: Replacing header in same spot reports zero self-collision!
    h1 = tmp_path / "h1.pdf"
    apply_production_marks(src, h1, mark_id="h1", header_footer={"header": {"left": "TOP HEADER"}})
    h2 = tmp_path / "h2.pdf"
    r2 = apply_production_marks(h1, h2, mark_id="h2", header_footer={"header": {"left": "TOP HEADER"}}, replace_existing_mark_id="*")
    assert r2["collisionCount"] == 0, f"Replaced header collided with itself: {r2['collisions']}"
