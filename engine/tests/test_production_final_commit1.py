"""Failing-first tests for repairs-final-blockers-brief.md Commit 1: X1/Y10, X2-X10, X12, X14."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageDraw, ImageFont
import pytest
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.assembly import assemble_documents
from workpaper_engine.production.cleanup import cleanup_and_ocr_with_provenance
from workpaper_engine.production.common import ProductionRefusal, extract_all_text, render_page_rgb
from workpaper_engine.production.marks_bates import apply_production_marks
from workpaper_engine.production.page_production import (
    deskew_scanned_pages,
    impose_nup,
    normalize_page_sizes,
    tile_poster,
)
from workpaper_engine.production.preview import preview_production_operation
from workpaper_engine.production.standards import convert_pdfa


def _font() -> str:
    fn = "FinalC1Vera"
    if fn not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(fn, str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    return fn


def _make_native_pdf(path: Path, text: str = "Cash $8,175.00", pages: int = 1, page_size=letter) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=page_size, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 12)
        c.drawString(54, 700, f"{text} p{i + 1}")
        c.showPage()
    c.save()
    return path


def _make_reportlab_form(path: Path) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 12)
    c.drawString(54, 720, "ReportLab Inline DR Form")
    c.acroForm.textfield(name="ClientName", x=54, y=670, width=200, height=22, value="Acme LLP")
    c.acroForm.checkbox(name="Reviewed", x=54, y=630, size=16, checked=True)
    c.showPage()
    c.save()
    return path


def _make_radio_and_nested_form(path: Path) -> Path:
    _make_native_pdf(path, "Radio and Nested Form")
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        pg = pdf.pages[0].obj
        # Radio group with selected option /OptB
        radio_parent = pdf.make_indirect(Dictionary(
            FT=Name("/Btn"), Ff=49152, T=pikepdf.String("TaxStatus"), V=Name("/OptB"),
        ))
        r1 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), Parent=radio_parent,
            Rect=Array([54, 620, 72, 638]), AS=Name("/Off"), P=pg,
        ))
        r2 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), Parent=radio_parent,
            Rect=Array([100, 620, 118, 638]), AS=Name("/OptB"), P=pg,
        ))
        radio_parent[Name("/Kids")] = Array([r1, r2])
        # Nested dotted field Parent.Child
        n_parent = pdf.make_indirect(Dictionary(T=pikepdf.String("Parent")))
        n_child = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
            Parent=n_parent, T=pikepdf.String("Child"), V=pikepdf.String("987.65"),
            Rect=Array([54, 580, 180, 600]), P=pg,
        ))
        n_parent[Name("/Kids")] = Array([n_child])
        pg[Name("/Annots")] = Array([r1, r2, n_child])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([radio_parent, n_parent]))
        pdf.save(str(path))
    return path


def _make_hidden_layer_pdf(path: Path, *, base_state_off: bool = False) -> Path:
    _make_native_pdf(path, "Base Visible Content")
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        ocg = pdf.make_indirect(Dictionary(Type=Name("/OCG"), Name=pikepdf.String("HiddenNotes")))
        d_cfg = Dictionary(Order=Array([ocg]))
        if base_state_off:
            d_cfg[Name("/BaseState")] = Name("/OFF")
        else:
            d_cfg[Name("/OFF")] = Array([ocg])
        pdf.Root[Name("/OCProperties")] = Dictionary(OCGs=Array([ocg]), D=d_cfg)
        pdf.save(str(path))
    return path


def test_x1_x3_x4_x12_normalize_in_place_preserves_reportlab_form_radio_nested_layers_and_links(tmp_path: Path):
    """X1/Y10, X3, X4, X12."""
    # X1/Y10: ReportLab form with inline /DR normalizes cleanly (no ForeignObjectError!)
    rl_src = _make_reportlab_form(tmp_path / "rl_form.pdf")
    rl_out = tmp_path / "rl_norm.pdf"
    normalize_page_sizes(rl_src, rl_out, target_size="a4")
    with pikepdf.open(str(rl_out)) as pdf:
        fields = list(pdf.Root["/AcroForm"]["/Fields"])
        assert len(fields) == 2

    # X4: Radio group selection/name and nested dotted field name stay intact!
    rad_src = _make_radio_and_nested_form(tmp_path / "radio_nested.pdf")
    rad_out = tmp_path / "radio_norm.pdf"
    normalize_page_sizes(rad_src, rad_out, target_size="a4")
    with pikepdf.open(str(rad_out)) as pdf:
        roots = list(pdf.Root["/AcroForm"]["/Fields"])
        by_name = {str(f.get("/T", "")): f for f in roots}
        assert "TaxStatus" in by_name, f"X4: Radio group name lost! Found: {list(by_name)}"
        assert str(by_name["TaxStatus"].get("/V", "")) == "/OptB", f"X4: Radio selection lost! {by_name['TaxStatus']}"
        assert "Parent" in by_name, f"X4: Nested parent lost! Found: {list(by_name)}"
        child = by_name["Parent"]["/Kids"][0]
        assert str(child.get("/T")) == "Child" and str(child.get("/V")) == "987.65"

    # X3: Hidden layer stays hidden after normalize!
    ly_src = _make_hidden_layer_pdf(tmp_path / "layer.pdf")
    ly_out = tmp_path / "layer_norm.pdf"
    normalize_page_sizes(ly_src, ly_out, target_size="a4")
    with pikepdf.open(str(ly_out)) as pdf:
        ocp = pdf.Root.get("/OCProperties")
        assert isinstance(ocp, Dictionary), "X3: /OCProperties lost in normalize!"
        assert len(ocp.get("/D", Dictionary()).get("/OFF", Array())) == 1, "X3: Hidden layer not kept /OFF!"

    # X12: Normalize page_range="1" keeps link from page 2 -> page 1 valid!
    lk_src = _make_native_pdf(tmp_path / "lk_p2_to_p1.pdf", "Linked Doc", pages=2)
    with pikepdf.open(str(lk_src), allow_overwriting_input=True) as pdf:
        lk = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([54, 600, 180, 620]),
            A=Dictionary(S=Name("/GoTo"), D=Array([pdf.pages[0].obj, Name("/Fit")])),
        ))
        pdf.pages[1].obj[Name("/Annots")] = Array([lk])
        pdf.save(str(lk_src))
    lk_out = tmp_path / "lk_norm.pdf"
    normalize_page_sizes(lk_src, lk_out, target_size="a4", page_range="1")
    with pikepdf.open(str(lk_out)) as pdf:
        dest = pdf.pages[1].obj["/Annots"][0]["/A"]["/D"]
        assert dest[0].objgen == pdf.pages[0].obj.objgen, f"X12: Link from p2->p1 broke! {dest}"


def test_x2_x3_x14_impose_refuses_hidden_layers_and_missing_ap_and_omits_noview_stamp(tmp_path: Path):
    """X2, X3, X14."""
    # X3: Hidden layer refused on N-up, booklet, and poster!
    ly = _make_hidden_layer_pdf(tmp_path / "ly_imp.pdf")
    for fn in (impose_nup, tile_poster):
        with pytest.raises(ProductionRefusal) as exc:
            fn(ly, tmp_path / f"out_{fn.__name__}.pdf")
        assert exc.value.code == "HIDDEN_LAYERS_UNSUPPORTED"

    # X3: BaseState /OFF also refused!
    ly_base = _make_hidden_layer_pdf(tmp_path / "ly_base.pdf", base_state_off=True)
    with pytest.raises(ProductionRefusal) as exc2:
        impose_nup(ly_base, tmp_path / "out_ly_base.pdf")
    assert exc2.value.code == "HIDDEN_LAYERS_UNSUPPORTED"

    # X2: Visible comment WITHOUT /AP /N MUST be refused naming subtype and page!
    no_ap = _make_native_pdf(tmp_path / "no_ap.pdf", "Missing AP")
    with pikepdf.open(str(no_ap), allow_overwriting_input=True) as pdf:
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Stamp"), Rect=Array([72, 600, 180, 640]),
            Contents=pikepdf.String("No appearance stamp"),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        pdf.save(str(no_ap))
    with pytest.raises(ProductionRefusal) as exc_ap:
        impose_nup(no_ap, tmp_path / "out_no_ap.pdf")
    assert exc_ap.value.code == "MISSING_ANNOTATION_APPEARANCE"
    assert "Stamp" in str(exc_ap.value) and "1" in str(exc_ap.value)

    # X14: NoView stamp (/F 32) MUST be omitted in poster tiling (never painted visibly!)
    nv = _make_native_pdf(tmp_path / "noview.pdf", "Clean background")
    with pikepdf.open(str(nv), allow_overwriting_input=True) as pdf:
        ap_s = pdf.make_stream(b"0 0 0 rg 0 0 100 40 re f\n")
        ap_s[Name("/Type")] = Name("/XObject")
        ap_s[Name("/Subtype")] = Name("/Form")
        ap_s[Name("/BBox")] = Array([0, 0, 100, 40])
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Stamp"), Rect=Array([100, 400, 200, 440]),
            F=32, AP=Dictionary(N=ap_s),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        pdf.save(str(nv))
    nv_out = tmp_path / "noview_poster.pdf"
    tile_poster(nv, nv_out, cols=1, rows=1, overlap_pt=0.0)
    arr = np.asarray(render_page_rgb(nv_out.read_bytes(), 0, dpi=72).convert("L"), dtype=np.uint8)
    # Region y=352..392 (top-down for PDF y=400..440 on 792pt page), x=100..200 must stay WHITE (>240)!
    assert float(np.mean(arr[355:389, 105:195])) > 240.0, "X14: NoView stamp became visible on poster!"


def test_x5_marks_separate_kinds_and_refuse_untyped_selective_replace(tmp_path: Path):
    """X5."""
    src = _make_native_pdf(tmp_path / "mk_src.pdf", "Base text")
    combined = tmp_path / "mk_combined.pdf"
    apply_production_marks(
        src, combined, mark_id="all1",
        header_footer={"header": {"left": "OLD_HDR"}, "footer": {"left": "KEEP_FTR"}},
        bates={"prefix": "BATES-", "start": 1, "digits": 4, "position": "bottom_right"},
    )
    replaced_hdr = tmp_path / "mk_hdr_only.pdf"
    apply_production_marks(
        combined, replaced_hdr, mark_id="hdr2",
        header_footer={"header": {"left": "NEW_HDR"}},
        replace_existing_mark_id="*",
    )
    txt = "\n".join(extract_all_text(replaced_hdr.read_bytes()))
    assert "NEW_HDR" in txt
    assert "OLD_HDR" not in txt
    assert "KEEP_FTR" in txt, f"X5: Footer deleted when replacing header! text={txt!r}"
    assert "BATES-0001" in txt, f"X5: Bates deleted when replacing header! text={txt!r}"

    # Older untyped mark (no /LPProdMarkKind) -> selective replace with '*' MUST refuse!
    legacy = tmp_path / "mk_legacy.pdf"
    with pikepdf.open(str(combined)) as pdf:
        for s in pdf.pages[0].obj["/Contents"]:
            if isinstance(s, Stream) and "/LPProdMarkKind" in s.stream_dict:
                del s.stream_dict["/LPProdMarkKind"]
        for k, xo in pdf.pages[0].obj["/Resources"]["/XObject"].items():
            if "/LPProdMarkKind" in xo:
                del xo["/LPProdMarkKind"]
        pdf.save(str(legacy))
    with pytest.raises(ProductionRefusal) as exc_u:
        apply_production_marks(
            legacy, tmp_path / "mk_legacy_out.pdf",
            watermark={"kind": "text", "text": "DRAFT"},
            replace_existing_mark_id="*",
        )
    assert exc_u.value.code == "UNTYPED_EXISTING_MARK"


def test_x6_pdfa_refuses_cmyk_in_form_logo_stamp_ap_shading_and_spot_colors(tmp_path: Path):
    """X6."""
    # 1. CMYK inside placed Form XObject logo
    f_logo = _make_native_pdf(tmp_path / "cmyk_logo.pdf", "CMYK Logo")
    with pikepdf.open(str(f_logo), allow_overwriting_input=True) as pdf:
        fx = pdf.make_stream(b"0 1 1 0 k 0 0 20 20 re f\n")
        fx[Name("/Type")] = Name("/XObject")
        fx[Name("/Subtype")] = Name("/Form")
        fx[Name("/BBox")] = Array([0, 0, 20, 20])
        res = pdf.pages[0].obj.get("/Resources", Dictionary())
        xo = res.get("/XObject", Dictionary())
        xo[Name("/Logo")] = fx
        res[Name("/XObject")] = xo
        pdf.pages[0].obj[Name("/Resources")] = res
        pdf.save(str(f_logo))
    with pytest.raises(ProductionRefusal) as exc1:
        convert_pdfa(f_logo, tmp_path / "out_logo.pdf", profile="pdfa-2b")
    assert exc1.value.code == "PDFA_UNSUPPORTED_COLORSPACE"

    # 2. CMYK inside annotation /AP stamp stream
    f_stamp = _make_native_pdf(tmp_path / "cmyk_stamp.pdf", "CMYK Stamp")
    with pikepdf.open(str(f_stamp), allow_overwriting_input=True) as pdf:
        ap = pdf.make_stream(b"1 0 0 0 K 0 0 50 20 re S\n")
        ap[Name("/Type")] = Name("/XObject")
        ap[Name("/Subtype")] = Name("/Form")
        ap[Name("/BBox")] = Array([0, 0, 50, 20])
        st = pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Stamp"), Rect=Array([50, 50, 100, 70]), AP=Dictionary(N=ap)))
        pdf.pages[0].obj[Name("/Annots")] = Array([st])
        pdf.save(str(f_stamp))
    with pytest.raises(ProductionRefusal) as exc2:
        convert_pdfa(f_stamp, tmp_path / "out_stamp.pdf", profile="pdfa-2b")
    assert exc2.value.code == "PDFA_UNSUPPORTED_COLORSPACE"

    # 3. Separation spot color space
    f_spot = _make_native_pdf(tmp_path / "spot.pdf", "Spot Color")
    with pikepdf.open(str(f_spot), allow_overwriting_input=True) as pdf:
        sep = Array([
            Name("/Separation"), Name("/PANTONE185"), Name("/DeviceRGB"),
            Dictionary(FunctionType=2, Domain=Array([0, 1]), C0=Array([1, 1, 1]), C1=Array([1, 0, 0]), N=1),
        ])
        res = pdf.pages[0].obj.get("/Resources", Dictionary())
        res[Name("/ColorSpace")] = Dictionary({"/CS1": sep})
        pdf.pages[0].obj[Name("/Resources")] = res
        pdf.save(str(f_spot))
    with pytest.raises(ProductionRefusal) as exc3:
        convert_pdfa(f_spot, tmp_path / "out_spot.pdf", profile="pdfa-2b")
    assert exc3.value.code == "PDFA_UNSUPPORTED_COLORSPACE"


def test_x7_x8_real_macos_vision_ocr_skipped_pages_and_lone_hyphen(tmp_path: Path):
    """X7, X8: Real macOS Vision OCR run (no mocks!)."""
    from workpaper_engine import ocr
    if not any(n == "macos-vision" and av() for n, av, _ in ocr._BACKENDS):
        pytest.skip("macos-vision OCR backend not available")

    # Build a 2-page PDF: page 1 has native text (so Vision skips it), page 2 is a clean high-DPI scan with text + lone '-'
    p1 = _make_native_pdf(tmp_path / "p1_native.pdf", "Native Page Already Searchable")
    scan_img = Image.new("RGB", (1700, 2200), (255, 255, 255))
    draw = ImageDraw.Draw(scan_img)
    vera_path = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    fnt = ImageFont.truetype(str(vera_path), 72)
    draw.text((160, 420), "Cash $8,175.00", fill=(0, 0, 0), font=fnt)
    draw.text((160, 560), "-", fill=(0, 0, 0), font=fnt)
    draw.text((160, 700), "Variance $250.00", fill=(0, 0, 0), font=fnt)
    jbuf = BytesIO()
    scan_img.save(jbuf, format="JPEG", quality=95)

    combo = tmp_path / "ocr_combo.pdf"
    with pikepdf.open(str(p1)) as pdf:
        pw, ph = letter
        pg2 = pdf.add_blank_page(page_size=(pw, ph))
        im_s = pdf.make_stream(jbuf.getvalue())
        im_s[Name("/Type")] = Name("/XObject")
        im_s[Name("/Subtype")] = Name("/Image")
        im_s[Name("/Width")] = scan_img.width
        im_s[Name("/Height")] = scan_img.height
        im_s[Name("/ColorSpace")] = Name("/DeviceRGB")
        im_s[Name("/BitsPerComponent")] = 8
        im_s[Name("/Filter")] = Name("/DCTDecode")
        pg2.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im_s}))
        pg2.obj[Name("/Contents")] = pdf.make_stream(f"q {pw:.2f} 0 0 {ph:.2f} 0 0 cm /Im0 Do Q\n".encode("ascii"))
        pdf.save(str(combo))

    out = tmp_path / "ocr_combo_out.pdf"
    res = cleanup_and_ocr_with_provenance(combo, out, run_ocr=True, backend="macos-vision")
    prov = res["provenance"]
    assert prov["ocrApplied"] is True
    assert any(sp.get("page") == 1 for sp in (prov.get("ocrSkippedPages") or [])), f"X7: Page 1 skipped by batch must appear in ocrSkippedPages! {prov}"
    txt_p2 = extract_all_text(out.read_bytes())[1]
    assert "8,175.00" in txt_p2, f"X7/X8: OCR dropped text on page 2: {txt_p2!r}"


def test_x9_x10_toc_preview_lists_deleted_comments_and_deskew_moves_tick_mark(tmp_path: Path):
    """X9, X10."""
    # X9: preview_production_operation('production_regenerate_toc') lists comment on old TOC page BEFORE saving!
    d1 = _make_native_pdf(tmp_path / "toc_d1.pdf", "Body Page", pages=2)
    asm = tmp_path / "asm_x9.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(d1), "title": "Doc 1"}], asm, include_toc=True)
    with pikepdf.open(str(asm), allow_overwriting_input=True) as pdf:
        ann = pdf.pages[0].obj.get("/Annots", Array())
        ann.append(pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([20, 20, 44, 44]),
            Contents=pikepdf.String("Important TOC note"),
        )))
        pdf.pages[0].obj[Name("/Annots")] = ann
        pdf.save(str(asm))
    prev = preview_production_operation("production_regenerate_toc", {"path": str(asm), "output": str(tmp_path / "regen.pdf")})
    combined_prev = " | ".join((prev.get("potentialLosses") or []) + (prev.get("warnings") or [])).lower()
    assert "comment" in combined_prev or "toc" in combined_prev, f"X9: Preview must disclose deleted TOC comment! {prev}"

    # X10: Deskewing a 2.5°-skewed scan moves its tick annotation with the rotated image!
    skew_img = Image.new("RGB", (1700, 2200), (255, 255, 255))
    sd = ImageDraw.Draw(skew_img)
    for yy in range(300, 1800, 80):
        sd.rectangle([200, yy, 1500, yy + 10], fill=(20, 20, 20))
    skew_img = skew_img.rotate(2.5, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    jbuf = BytesIO()
    skew_img.save(jbuf, format="JPEG", quality=92)
    sk_pdf = tmp_path / "skew_tick.pdf"
    pw, ph = letter
    with pikepdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(pw, ph))
        im_s = pdf.make_stream(jbuf.getvalue())
        im_s[Name("/Type")] = Name("/XObject")
        im_s[Name("/Subtype")] = Name("/Image")
        im_s[Name("/Width")] = skew_img.width
        im_s[Name("/Height")] = skew_img.height
        im_s[Name("/ColorSpace")] = Name("/DeviceRGB")
        im_s[Name("/BitsPerComponent")] = 8
        im_s[Name("/Filter")] = Name("/DCTDecode")
        pg.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im_s}))
        pg.obj[Name("/Contents")] = pdf.make_stream(f"q {pw:.2f} 0 0 {ph:.2f} 0 0 cm /Im0 Do Q\n".encode("ascii"))
        # Place tick mark at right side (500, 600) -> 2.5° rotation shifts y by ~10pt+!
        tick = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Stamp"), Name=Name("/Tick"),
            Rect=Array([490, 590, 510, 610]),
        ))
        pg.obj[Name("/Annots")] = Array([tick])
        pdf.save(str(sk_pdf))
    sk_out = tmp_path / "skew_tick_out.pdf"
    res = deskew_scanned_pages(sk_pdf, sk_out)
    assert res["pages"][0]["applied"] is True
    with pikepdf.open(str(sk_out)) as pdf:
        rect = [float(x) for x in pdf.pages[0].obj["/Annots"][0]["/Rect"]]
    cx_after = (rect[0] + rect[2]) / 2.0
    cy_after = (rect[1] + rect[3]) / 2.0
    # Must have actually moved from (500, 600) toward the deskewed target spot!
    assert abs(cx_after - 500.0) > 2.0 or abs(cy_after - 600.0) > 2.0, f"X10: Tick annotation did not move on deskew! rect={rect}"
    assert res["pages"][0].get("movedAnnotations", 0) == 1
