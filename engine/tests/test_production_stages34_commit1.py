"""Failing-first tests for repairs-stages3-4-final-brief.md Commit 1 (Commit 3 overall): U1-U14, A6, W7."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw
import pytest
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.accessibility import audit_accessibility, repair_accessibility
from workpaper_engine.production.assembly import assemble_documents, regenerate_toc
from workpaper_engine.production.cleanup import apply_scan_cleanup, cleanup_and_ocr_with_provenance, _restore_page_image
from workpaper_engine.production.common import ProductionRefusal
from workpaper_engine.production.marks_bates import apply_production_marks, remove_production_marks
from workpaper_engine.production.page_production import deskew_scanned_pages
from workpaper_engine.production.preview import preview_production_operation


def _font() -> str:
    fn = "S34C1Vera"
    if fn not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(fn, str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")))
    return fn


def _make_native_pdf(path: Path, text: str = "Cash $8,175.00", pages: int = 1) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    for i in range(pages):
        c.setFont(fn, 12)
        c.drawString(54, 720, f"{text} p{i + 1}")
        c.showPage()
    c.save()
    return path


def _make_scan_pdf(
    path: Path,
    img: Image.Image,
    *,
    rotate: int = 0,
    with_stamp_annot: bool = False,
    with_form: bool = False,
    with_attachment: bool = False,
    page_size: tuple[float, float] = letter,
) -> Path:
    buf = BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=92)
    jbytes = buf.getvalue()
    pdf = pikepdf.new()
    pw, ph = page_size
    pg = pdf.add_blank_page(page_size=(pw, ph))
    if rotate:
        pg.obj[Name("/Rotate")] = rotate
    im_s = pdf.make_stream(jbytes)
    im_s[Name("/Type")] = Name("/XObject")
    im_s[Name("/Subtype")] = Name("/Image")
    im_s[Name("/Width")] = img.width
    im_s[Name("/Height")] = img.height
    im_s[Name("/ColorSpace")] = Name("/DeviceRGB")
    im_s[Name("/BitsPerComponent")] = 8
    im_s[Name("/Filter")] = Name("/DCTDecode")
    pg.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im_s}))
    pg.obj[Name("/Contents")] = pdf.make_stream(f"q {pw:.2f} 0 0 {ph:.2f} 0 0 cm /Im0 Do Q\n".encode("ascii"))
    annots = Array()
    if with_stamp_annot:
        st = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Stamp"), Name=Name("/Approved"),
            Rect=Array([72, 650, 180, 690]), Contents=pikepdf.String("Stamp note"),
        ))
        annots.append(st)
    if with_form:
        w = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
            T=pikepdf.String("AcctNo"), V=pikepdf.String("4010"),
            Rect=Array([72, 560, 200, 582]), P=pg.obj,
        ))
        annots.append(w)
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([w]))
    if len(annots) > 0:
        pg.obj[Name("/Annots")] = annots
    if with_attachment:
        pdf.attachments["receipt_meta.txt"] = b"RAW_RECEIPT_META"
    pdf.save(str(path))
    return path


def _make_reportlab_form_pdf(path: Path) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 12)
    c.drawString(54, 720, "ReportLab Form")
    c.acroForm.textfield(name="ClientName", x=54, y=670, width=180, height=22, value="Acme LLP")
    c.showPage()
    c.save()
    return path


def _make_four_receipts_page(path: Path) -> Path:
    """Four 300-dpi receipt images placed in 4 quadrants on one Letter page."""
    pdf = pikepdf.new()
    pw, ph = letter
    pg = pdf.add_blank_page(page_size=(pw, ph))
    xo = Dictionary()
    cmds = []
    # Each quadrant is ~280x360pt (~3.9x5.0 in); at 300dpi -> 1170x1500 px
    for i, (x0, y0) in enumerate([(20, 410), (316, 410), (20, 20), (316, 20)]):
        im = Image.new("RGB", (600, 750), (242, 242, 240))
        d = ImageDraw.Draw(im)
        d.rectangle([30, 30, 570, 720], outline=(40, 40, 40), width=4)
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=90)
        s = pdf.make_stream(buf.getvalue())
        s[Name("/Type")] = Name("/XObject")
        s[Name("/Subtype")] = Name("/Image")
        s[Name("/Width")] = 600
        s[Name("/Height")] = 750
        s[Name("/ColorSpace")] = Name("/DeviceRGB")
        s[Name("/BitsPerComponent")] = 8
        s[Name("/Filter")] = Name("/DCTDecode")
        xo[Name(f"/R{i}")] = s
        cmds.append(f"q 270 0 0 340 {x0} {y0} cm /R{i} Do Q")
    pg.obj[Name("/Resources")] = Dictionary(XObject=xo)
    pg.obj[Name("/Contents")] = pdf.make_stream(("\n".join(cmds) + "\n").encode("ascii"))
    pdf.save(str(path))
    return path


def _make_drawn_page_with_logo(path: Path) -> Path:
    fn = _font()
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=fn)
    c.setStrokeColorRGB(0.1, 0.2, 0.4)
    c.setLineWidth(2)
    c.rect(54, 400, 500, 250)
    logo = Image.new("RGB", (120, 60), (20, 60, 140))
    c.drawImage(ImageReader(logo), 72, 660, width=60, height=30)
    c.showPage()
    c.save()
    return path


def test_u1_u6_a6_cleanup_and_deskew_in_place_preserve_rotate_annots_forms_attachments_and_skip_partial(tmp_path: Path):
    """U1, U6, A6."""
    # Rotated 90° full-page scan with stamp annot, form field, and attachment
    scan_img = Image.new("RGB", (1200, 1500), (235, 232, 224))
    d = ImageDraw.Draw(scan_img)
    d.rectangle([120, 200, 1080, 212], fill=(20, 20, 20))
    src = _make_scan_pdf(
        tmp_path / "rot_scan.pdf", scan_img, rotate=90,
        with_stamp_annot=True, with_form=True, with_attachment=True,
    )
    out = tmp_path / "rot_scan_clean.pdf"
    res = apply_scan_cleanup(src, out, options={"normalizeBackground": True})
    assert res["pages"][0]["action"] == "restored_scan"
    with pikepdf.open(str(out)) as pdf:
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == 90, "U1: /Rotate must be preserved!"
        assert len(pdf.pages[0].obj.get("/Annots", [])) == 2, "U1: Stamp and widget annotations must stay intact!"
        assert "/AcroForm" in pdf.Root, "U1: /AcroForm must stay intact!"
        assert "receipt_meta.txt" in pdf.attachments, "U1: Attachments must stay intact!"
        im_obj = pdf.pages[0].obj["/Resources"]["/XObject"]["/Im0"]
        assert int(im_obj["/Width"]) == 1200 and int(im_obj["/Height"]) == 1500, "U1: Image must keep its own pixel size!"

    # Four receipts on one page -> partial coverage -> skipped cleanly, NOT rasterized into one picture!
    four = _make_four_receipts_page(tmp_path / "four_receipts.pdf")
    four_out = tmp_path / "four_clean.pdf"
    r4 = apply_scan_cleanup(four, four_out, options={"normalizeBackground": True})
    assert r4["pages"][0]["action"] != "restored_scan", f"U6: Four receipts page should be skipped, got {r4['pages'][0]}"
    assert "skipped" in r4["pages"][0]["action"]

    # Drawn page with small logo -> drawn content present -> skipped cleanly!
    drawn = _make_drawn_page_with_logo(tmp_path / "drawn_logo.pdf")
    drawn_out = tmp_path / "drawn_clean.pdf"
    rd = apply_scan_cleanup(drawn, drawn_out, options={"normalizeBackground": True})
    assert rd["pages"][0]["action"] != "restored_scan", f"U6: Drawn page with logo should be skipped, got {rd['pages'][0]}"

    # A6: Skewed full-page 300-dpi-like scan with form + attachment keeps form, attachment, /Rotate, and native resolution!
    skew_img = Image.new("RGB", (1700, 2200), (255, 255, 255))
    sd = ImageDraw.Draw(skew_img)
    for yy in range(300, 1800, 80):
        sd.rectangle([200, yy, 1500, yy + 10], fill=(20, 20, 20))
    skew_img = skew_img.rotate(4.0, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    sk_src = _make_scan_pdf(tmp_path / "skew.pdf", skew_img, with_form=True, with_attachment=True, with_stamp_annot=True)
    sk_out = tmp_path / "skew_out.pdf"
    r_sk = deskew_scanned_pages(sk_src, sk_out)
    assert r_sk["pages"][0]["applied"] is True
    with pikepdf.open(str(sk_out)) as pdf:
        assert "/AcroForm" in pdf.Root, "A6: Deskew must preserve /AcroForm!"
        assert "receipt_meta.txt" in pdf.attachments, "A6: Deskew must preserve attachments!"
        im_obj = pdf.pages[0].obj["/Resources"]["/XObject"]["/Im0"]
        assert int(im_obj["/Width"]) == 1700 and int(im_obj["/Height"]) == 2200, "A6: Deskew must keep original image pixel size!"


def test_u8_border_removal_preserves_white_text_in_dark_band_and_thin_frames():
    """U8."""
    # Dark top banner containing bright white text pixels -> MUST NOT be erased!
    img1 = Image.new("RGB", (600, 800), (255, 255, 255))
    d1 = ImageDraw.Draw(img1)
    d1.rectangle([0, 0, 599, 24], fill=(15, 15, 15))
    # Simulate white letters inside the dark banner
    for xx in range(60, 540, 24):
        d1.rectangle([xx, 6, xx + 10, 18], fill=(250, 250, 250))
    out1, _ = _restore_page_image(img1, remove_border=True)
    arr1 = np.asarray(out1)
    # Dark banner must still be dark (not whitened to 255)
    assert float(np.mean(arr1[2:4, 10:50])) < 80.0, "U8: White text in dark edge band caused banner erasure!"

    # Thin 2px ruled form frame touching the edge -> MUST NOT be erased!
    img2 = Image.new("RGB", (600, 800), (255, 255, 255))
    d2 = ImageDraw.Draw(img2)
    d2.rectangle([0, 0, 599, 799], outline=(20, 20, 20), width=2)
    out2, _ = _restore_page_image(img2, remove_border=True)
    arr2 = np.asarray(out2)
    assert float(np.mean(arr2[0:2, 100:500])) < 80.0, "U8: Thin ruled frame at edge was erased!"

    # Solid wide dark scanner border (18px, no lighter marks) -> SHOULD be cleared!
    img3 = Image.new("RGB", (600, 800), (255, 255, 255))
    d3 = ImageDraw.Draw(img3)
    d3.rectangle([0, 0, 599, 17], fill=(15, 15, 15))
    out3, _ = _restore_page_image(img3, remove_border=True)
    arr3 = np.asarray(out3)
    assert float(np.mean(arr3[0:10, 100:500])) > 230.0, "U8: Solid wide dark edge band should be cleared!"


def test_u7_u11_ocr_reports_skipped_pages_preview_notice_and_lone_hyphen(tmp_path: Path):
    """U7, U11."""
    img = Image.new("RGB", (400, 500), (255, 255, 255))
    scan = _make_scan_pdf(tmp_path / "ocr_u7.pdf", img)
    prev = preview_production_operation("production_cleanup_ocr", {"path": str(scan), "output": str(tmp_path / "p.pdf")})
    joined_warn = " ".join(prev.get("warnings") or []).lower()
    assert "ocr has not run" in joined_warn, f"U7: preview must state OCR has not run yet, got {prev.get('warnings')}"

    # Mock searchable_copy_batch returning 0 words for page 1 -> ocrApplied must be False, skipped page listed!
    def _fake_ocr(cmd: dict):
        import shutil
        shutil.copyfile(cmd["path"], cmd["output_path"])
        return {"backend": "mock", "pages": [{"page_index": 0, "words": [], "skipped": True, "reason": "no_text"}]}

    with patch("workpaper_engine.searchable_copy.searchable_copy_batch", side_effect=_fake_ocr):
        res = cleanup_and_ocr_with_provenance(scan, tmp_path / "ocr_out.pdf", run_ocr=True)
    prov = res["provenance"]
    assert prov["ocrApplied"] is False, f"U7: ocrApplied should be False when no page received text! {prov}"
    assert any(sp.get("page") == 1 for sp in (prov.get("ocrSkippedPages") or [])), prov

    # U11: lone "-" in searchable_copy._content must not crash/refuse!
    from workpaper_engine.searchable_copy import _content
    from workpaper_engine.geometry import page_geom
    with pikepdf.open(str(scan)) as pdf:
        geom = page_geom(pdf.pages[0].obj)
    stream_bytes = _content(geom, [{"text": "-", "confidence": 90.0, "rect": [0.1, 0.2, 0.1005, 0.23]}])
    assert b"Tj" in stream_bytes


def test_u2_u10_w7_accessibility_real_content_tags_empty_tree_radio_parent_unused_meta_and_artifacts(tmp_path: Path):
    """U2, U10, W7."""
    # Empty StructTreeRoot MUST be reported as an error in audit_accessibility!
    empty_t = _make_native_pdf(tmp_path / "empty_tag.pdf", "Hello World")
    with pikepdf.open(str(empty_t), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
        pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
        pdf.save(str(empty_t))
    aud = audit_accessibility(empty_t)
    assert any(f["code"] == "EMPTY_TAG_TREE" and f["severity"] == "error" for f in aud["findings"]), aud["findings"]

    # U2: Untagged repair must wrap real text runs in /MCID BDC...EMC (not just wrap whole stream in MCID 0)
    untagged = _make_native_pdf(tmp_path / "ut.pdf", "Line One")
    fn = _font()
    c = canvas.Canvas(str(untagged), pagesize=letter, invariant=1, initialFontName=fn)
    c.setFont(fn, 16)
    c.drawString(54, 720, "Heading Text")
    c.setFont(fn, 11)
    c.drawString(54, 680, "Body paragraph text $250.00")
    c.showPage()
    c.save()
    rep_out = tmp_path / "ut_tagged.pdf"
    rep = repair_accessibility(untagged, rep_out, title="My Title", language="en-US")
    with pikepdf.open(str(rep_out)) as pdf:
        raw_c = pdf.pages[0].read_contents().decode("latin-1", errors="replace") if hasattr(pdf.pages[0], "read_contents") else b"".join(bytes(s.read_bytes()) for s in (pdf.pages[0].obj["/Contents"] if isinstance(pdf.pages[0].obj["/Contents"], Array) else [pdf.pages[0].obj["/Contents"]])).decode("latin-1", errors="replace")
        assert "/MCID 0" in raw_c and "/MCID 1" in raw_c, f"U2: Expected per-run MCIDs in content stream, got: {raw_c}"

    # U10: Radio button group uses parent /T name, not "Field 1" / "Field 2"
    rad = _make_native_pdf(tmp_path / "radio.pdf", "Choice")
    with pikepdf.open(str(rad), allow_overwriting_input=True) as pdf:
        parent = pdf.make_indirect(Dictionary(FT=Name("/Btn"), Ff=49152, T=pikepdf.String("FilingStatus")))
        k1 = pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Widget"), Parent=parent, Rect=Array([54, 600, 70, 616]), P=pdf.pages[0].obj))
        k2 = pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Widget"), Parent=parent, Rect=Array([54, 570, 70, 586]), P=pdf.pages[0].obj))
        parent[Name("/Kids")] = Array([k1, k2])
        pdf.pages[0].obj[Name("/Annots")] = Array([k1, k2])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent]))
        pdf.save(str(rad))
    rad_out = tmp_path / "radio_out.pdf"
    repair_accessibility(rad, rad_out, title="OverrideTitle", language="fr-FR")
    with pikepdf.open(str(rad_out)) as pdf:
        tus = [str(a.get("/TU", "")) for a in pdf.pages[0].obj["/Annots"]]
        assert all("FilingStatus" in tu for tu in tus), f"U10: Expected parent name FilingStatus in /TU, got {tus}"

    # U10: Typed title/language ignored when already present MUST be disclosed!
    meta_doc = _make_native_pdf(tmp_path / "meta.pdf", "Meta")
    with pikepdf.open(str(meta_doc), allow_overwriting_input=True) as pdf:
        pdf.trailer[Name("/Info")] = Dictionary(Title=pikepdf.String("Existing Title"))
        pdf.Root[Name("/Lang")] = pikepdf.String("es-MX")
        pdf.save(str(meta_doc))
    meta_rep = repair_accessibility(meta_doc, tmp_path / "meta_out.pdf", title="Ignored Title", language="en-US")
    notices = " ".join(meta_rep.get("notices") or []).lower()
    assert "title" in notices and "language" in notices, f"U10: Unused title/language must be disclosed, got {meta_rep.get('notices')}"

    # W7: mark_artifacts on already-tagged file reports artifactsMarked or discloses unavailability!
    w7_rep = repair_accessibility(rep_out, tmp_path / "w7_out.pdf", mark_artifacts=[1])
    w7_notices = " ".join(w7_rep.get("notices") or []).lower()
    assert w7_rep.get("artifactsMarked") is True or "artifact" in w7_notices, f"W7: Must mark artifacts or disclose unavailability! {w7_rep}"


def test_u3_u4_u5_u14_assembly_reportlab_form_named_links_hidden_layers_and_page_labels(tmp_path: Path):
    """U3, U4, U5, U14."""
    # U3: ReportLab form with direct /DR must assemble without error!
    rl_form = _make_reportlab_form_pdf(tmp_path / "rl_form.pdf")
    asm_rl = tmp_path / "asm_rl.pdf"
    res_rl = assemble_documents([{"kind": "document", "sourcePath": str(rl_form), "title": "RL Form"}], asm_rl, include_toc=True)
    assert res_rl["documentsAssembled"] == 1
    with pikepdf.open(str(asm_rl)) as pdf:
        assert "/AcroForm" in pdf.Root

    # U4: Named link (/GoTo /D as String via /Names /Dests) becomes explicit page link pointing at assembled page!
    named = _make_native_pdf(tmp_path / "named_links.pdf", "Named Dest", pages=2)
    with pikepdf.open(str(named), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/Names")] = Dictionary(
            Dests=Dictionary(Names=Array([pikepdf.String("sec2"), Dictionary(D=Array([pdf.pages[1].obj, Name("/Fit")]))]))
        )
        lk = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([54, 600, 180, 620]),
            A=Dictionary(S=Name("/GoTo"), D=pikepdf.String("sec2")),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([lk])
        pdf.save(str(named))
    asm_nm = tmp_path / "asm_nm.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(named), "title": "Named"}], asm_nm, include_toc=True)
    with pikepdf.open(str(asm_nm)) as pdf:
        # Page 0 is TOC, page 1 is doc p1, page 2 is doc p2
        lk_out = pdf.pages[1].obj["/Annots"][0]
        dest = lk_out["/A"]["/D"]
        assert isinstance(dest, Array) and dest[0].objgen == pdf.pages[2].obj.objgen, f"U4: Named link did not resolve to assembled p.3! {dest}"

    # U5: Hidden layers (/OCProperties /OFF) remain hidden after assembly!
    layered = _make_native_pdf(tmp_path / "layered.pdf", "Layered")
    with pikepdf.open(str(layered), allow_overwriting_input=True) as pdf:
        ocg = pdf.make_indirect(Dictionary(Type=Name("/OCG"), Name=pikepdf.String("SecretNotes")))
        pdf.Root[Name("/OCProperties")] = Dictionary(
            OCGs=Array([ocg]),
            D=Dictionary(OFF=Array([ocg]), Order=Array([ocg])),
        )
        pdf.save(str(layered))
    asm_ly = tmp_path / "asm_ly.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(layered), "title": "Layered"}], asm_ly, include_toc=True)
    with pikepdf.open(str(asm_ly)) as pdf:
        ocp = pdf.Root.get("/OCProperties")
        assert isinstance(ocp, Dictionary), "U5: /OCProperties must be preserved!"
        off_arr = ocp.get("/D", Dictionary()).get("/OFF", Array())
        assert len(off_arr) == 1, f"U5: Hidden layer must remain in /OFF! {ocp}"

    # U14: Document WITHOUT /PageLabels after one WITH /PageLabels starts at 1!
    lbl_doc = _make_native_pdf(tmp_path / "lbl.pdf", "Labeled", pages=2)
    with pikepdf.open(str(lbl_doc), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/D"), St=10)]))
        pdf.save(str(lbl_doc))
    plain_doc = _make_native_pdf(tmp_path / "plain.pdf", "Plain", pages=2)
    asm_lbl = tmp_path / "asm_lbl.pdf"
    assemble_documents([
        {"kind": "document", "sourcePath": str(lbl_doc), "title": "Labeled"},
        {"kind": "document", "sourcePath": str(plain_doc), "title": "Plain"},
    ], asm_lbl, include_toc=True)
    with pikepdf.open(str(asm_lbl)) as pdf:
        nums = list(pdf.Root["/PageLabels"]["/Nums"])
        # Page 0=TOC, 1..2=lbl (10,11), 3..4=plain (MUST start at 1!)
        pairs = {int(nums[i]): dict(nums[i + 1]) for i in range(0, len(nums), 2)}
        assert 3 in pairs and int(pairs[3].get("/St", 1)) == 1, f"U14: Plain doc after labeled doc must restart at 1! {pairs}"


def test_u9_u12_u13_regenerate_toc_exclude_blank_and_exact_mark_id(tmp_path: Path):
    """U9, U12, U13."""
    # U9: regenerate_toc keeps TOC bookmark, keeps page labels, keeps /GoTo bookmarks, reports comment on old TOC page
    d1 = _make_native_pdf(tmp_path / "t1.pdf", "Chapter 1", pages=2)
    with pikepdf.open(str(d1), allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/D"), St=5)]))
        with pdf.open_outline() as ol:
            bm = pikepdf.OutlineItem("GoTo Section", 1)
            ol.root.append(bm)
        pdf.save(str(d1))
    asm = tmp_path / "asm_u9.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(d1), "title": "Chap"}], asm, include_toc=True)
    # Plant a comment on old TOC page 0
    with pikepdf.open(str(asm), allow_overwriting_input=True) as pdf:
        ann = pdf.pages[0].obj.get("/Annots", Array())
        ann.append(pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([10, 10, 30, 30]), Contents=pikepdf.String("Old TOC note"))))
        pdf.pages[0].obj[Name("/Annots")] = ann
        pdf.save(str(asm))
    regen = tmp_path / "regen_u9.pdf"
    r_toc = regenerate_toc(asm, regen)
    assert len(r_toc.get("droppedTocComments") or []) == 1, f"U9: Comment on old TOC page must be reported! {r_toc}"
    with pikepdf.open(str(regen)) as pdf:
        # Check TOC bookmark still points to page 0
        with pdf.open_outline() as ol:
            titles = [str(it.title) for it in ol.root]
            assert "Table of Contents" in titles, f"U9: TOC bookmark lost! {titles}"
        assert "/PageLabels" in pdf.Root, "U9: /PageLabels must survive TOC regen!"

    # U12: exclude_blank_pages refuses non-blank page!
    nb = _make_native_pdf(tmp_path / "nonblank.pdf", "Important $8,175.00", pages=2)
    with pytest.raises(ProductionRefusal) as exc_nb:
        apply_scan_cleanup(nb, tmp_path / "nb_out.pdf", exclude_blank_pages=[1], confirm_destructive=True)
    assert exc_nb.value.code == "PAGE_NOT_BLANK"

    # U13: Removing mark_id="hdr" leaves "hdr_2" intact!
    m1 = tmp_path / "m1.pdf"
    m2 = tmp_path / "m2.pdf"
    m3 = tmp_path / "m3.pdf"
    apply_production_marks(d1, m1, mark_id="hdr", header_footer={"header": {"left": "FIRST_HDR"}})
    apply_production_marks(m1, m2, mark_id="hdr_2", header_footer={"header": {"right": "SECOND_HDR"}})
    remove_production_marks(m2, m3, mark_id="hdr")
    from workpaper_engine.production.common import extract_all_text
    txt = "\n".join(extract_all_text(m3.read_bytes()))
    assert "FIRST_HDR" not in txt, "U13: hdr should be removed"
    assert "SECOND_HDR" in txt, "U13: hdr_2 MUST NOT be removed when removing hdr!"
