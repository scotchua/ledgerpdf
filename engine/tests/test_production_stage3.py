"""Stage 3 failing-first tests: B1, B2, B3, B7, B8, B9, B11, B19, B21, C8, E5."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image, ImageDraw, ImageFont
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.production.accessibility import audit_accessibility, repair_accessibility
from workpaper_engine.production.assembly import assemble_documents, inspect_attachments, regenerate_toc
from workpaper_engine.production.cleanup import (
    _restore_page_image,
    apply_scan_cleanup,
    cleanup_and_ocr_with_provenance,
    preview_scan_cleanup,
)
from workpaper_engine.production.common import (
    ProductionRefusal,
    extract_all_text,
    has_embedded_session,
    render_page_rgb,
)
from workpaper_engine.production.marks_bates import apply_production_marks, remove_production_marks
from workpaper_engine.production.preview import preview_production_operation


def _find_sans_font() -> Path:
    import reportlab
    candidates = [
        Path(__file__).resolve().parents[2] / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(__file__).resolve().parents[2] / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf",
        Path(reportlab.__file__).parent / "fonts" / "Vera.ttf",
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/Library/Fonts/Arial.ttf"),
    ]
    fp = next((p for p in candidates if p.is_file()), None)
    if fp is None:
        pytest.skip("No TTF sans font found for synthetic Stage 3 tests")
    return fp


def _ensure_rl_font() -> str:
    name = "Stage3Sans"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(_find_sans_font())))
    return name


def _make_rich_mixed_scan_pdf(path: Path) -> Path:
    """Page 1: mixed (text+logo+link+comment+form field). Page 2: searchable scan (img+OCR text). Page 3: pure 200dpi scan."""
    font_name = _ensure_rl_font()
    logo = Image.new("RGB", (60, 30), (20, 60, 120))
    lbuf = BytesIO()
    logo.save(lbuf, format="PNG")

    # 200 dpi full-page scan image for Page 2 & Page 3 (1700 x 2200 px on 8.5x11" = exact 200 dpi)
    scan_w, scan_h = 1700, 2200
    scan_img = Image.new("RGB", (scan_w, scan_h), (242, 240, 234))
    sd = ImageDraw.Draw(scan_img)
    pil_font = ImageFont.truetype(str(_find_sans_font()), 36)
    sd.text((160, 240), "Scanned Receipt $8,175.00  -250.00", fill=(20, 20, 20), font=pil_font)
    sbuf = BytesIO()
    scan_img.save(sbuf, format="PNG")

    c = canvas.Canvas(str(path), pagesize=letter, invariant=1, initialFontName=font_name)
    # Page 1: mixed native text + logo
    c.setFont(font_name, 12)
    c.drawString(54, 720, "Mixed Statement Page — Total $42,500.00")
    c.drawImage(ImageReader(BytesIO(lbuf.getvalue())), 54, 650, width=60, height=30)
    c.showPage()

    # Page 2: searchable scan (full-page image + invisible OCR text layer)
    c.drawImage(ImageReader(BytesIO(sbuf.getvalue())), 0, 0, width=612, height=792)
    to = c.beginText(54, 700)
    to.setTextRenderMode(3)  # invisible OCR text
    to.setFont(font_name, 12)
    to.textLine("Searchable OCR Layer Receipt $8,175.00 -250.00")
    c.drawText(to)
    c.showPage()

    # Page 3: pure image-only scan at 200 dpi (0 text chars)
    c.drawImage(ImageReader(BytesIO(sbuf.getvalue())), 0, 0, width=612, height=792)
    c.showPage()
    c.save()

    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        # Page 1: link, comment, form widget
        link = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([54, 610, 200, 630]),
            Contents=pikepdf.String("Go to page 2"),
            A=Dictionary(S=Name("/GoTo"), D=Array([pdf.pages[1].obj, Name("/Fit")])),
        ))
        comment = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([220, 610, 240, 630]),
            Contents=pikepdf.String("Check variance $250.00"),
            T=pikepdf.String("Reviewer"),
        ))
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
            T=pikepdf.String("TotalAmount"), V=pikepdf.String("42,500.00"),
            TU=pikepdf.String("Total Amount"),
            Rect=Array([54, 560, 200, 580]),
            P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([link, comment, widget])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([widget]))
        # Document-level PageLabels
        pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name("/r")), 1, Dictionary(S=Name("/D"), St=1)]))
        # Bookmarks
        with pdf.open_outline() as ol:
            ol.root.append(pikepdf.OutlineItem("Mixed Cover", 0))
            ol.root.append(pikepdf.OutlineItem("Searchable Scan", 1))
            ol.root.append(pikepdf.OutlineItem("Image Only Scan", 2))
        # Attachment + genuine LedgerPDF session
        pdf.attachments["notes.txt"] = b"Audit supporting note"
        from workpaper_engine import session_store
        session_store.embed_session(pdf, {
            "formatVersion": 1,
            "pages": [{"id": "pg_0"}, {"id": "pg_1"}, {"id": "pg_2"}],
            "marks": [],
            "tapes": [],
            "footingExceptions": [],
            "statuses": {},
        })
        pdf.save(str(path))
    return path


def test_cleanup_preserves_mixed_searchable_and_doc_features(tmp_path: Path):
    """B1 & C8: Only image-only pages are rasterized; mixed/OCR/annots/forms/bookmarks/labels/attachments/session survive; native DPI kept."""
    src = _make_rich_mixed_scan_pdf(tmp_path / "rich.pdf")
    out = tmp_path / "rich_cleaned.pdf"
    res = apply_scan_cleanup(src, out)

    assert res["pages"][0]["action"] == "preserved_native_vector"
    assert res["pages"][1]["action"] == "preserved_native_vector"
    assert res["pages"][2]["action"] == "restored_scan"

    texts = extract_all_text(out.read_bytes())
    assert "42,500.00" in texts[0]
    assert "Searchable OCR Layer" in texts[1]

    with pikepdf.open(str(out)) as pdf:
        # Page 1 link, comment, widget preserved
        annots = pdf.pages[0].obj.get("/Annots") or []
        subtypes = {str(a.get("/Subtype")) for a in annots}
        assert "/Link" in subtypes
        assert "/Text" in subtypes
        assert "/Widget" in subtypes
        assert "/AcroForm" in pdf.Root
        fld = pdf.Root["/AcroForm"]["/Fields"][0]
        assert str(fld.get("/V")) == "42,500.00"
        # Document-level features preserved
        assert "/PageLabels" in pdf.Root
        with pdf.open_outline() as ol:
            assert len(list(ol.root)) == 3
        assert "notes.txt" in pdf.attachments
        assert has_embedded_session(pdf) is True

        # C8: Page 3 (pure 200 dpi scan) kept its native ~200 dpi resolution (NOT downsampled to 150 dpi = 1275x1650!)
        xo = pdf.pages[2].obj["/Resources"]["/XObject"]
        img_objs = [o for _, o in xo.items() if o.get("/Subtype") == Name("/Image")]
        assert len(img_objs) == 1
        assert int(img_objs[0]["/Width"]) >= 1680, f"Scan downsampled from 1700px to {img_objs[0]['/Width']}px"
        assert int(img_objs[0]["/Height"]) >= 2180, f"Scan downsampled from 2200px to {img_objs[0]['/Height']}px"


def test_curvature_fix_removed(tmp_path: Path):
    """B2: Mild curvature strip-shifting is removed and never shifts digits across strips."""
    src = _make_rich_mixed_scan_pdf(tmp_path / "curv.pdf")
    with pytest.raises(ProductionRefusal) as exc:
        preview_scan_cleanup(src, page_index=2, options={"curvatureCorrect": True})
    assert exc.value.code == "UNSUPPORTED_OPTION"


def test_default_cleanup_preserves_punctuation_matrix_and_border_only_touches_outer_edge(tmp_path: Path):
    """B3 & B19: 5-12 pt black & gray at 100-300 dpi preserve every decimal/minus/comma; border removal stops at first white row."""
    font_path = _find_sans_font()

    # Check default options in apply_scan_cleanup have removeBorder=False and reduceSpeckle=False
    # Build synthetic pages across DPI matrix (100, 150, 200, 300) containing 5,6,7,8,10,12 pt in black & gray
    dpis = (100, 150, 200, 300)
    pts = (5, 6, 7, 8, 10, 12)
    colors = (("black", (0, 0, 0)), ("gray", (102, 102, 102)))

    for dpi in dpis:
        w = int(round(8.5 * dpi))
        h = int(round(11.0 * dpi))
        img = Image.new("RGB", (w, h), (255, 255, 255))
        d = ImageDraw.Draw(img)
        mark_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        y = int(0.4 * dpi)
        for pt in pts:
            px_size = max(5, int(round(pt * dpi / 72.0)))
            fnt = ImageFont.truetype(str(font_path), px_size)
            for cname, rgb in colors:
                sample = "123.45  -8,175.00  1,234.56"
                x = int(0.5 * dpi)
                d.text((x, y), sample, fill=rgb, font=fnt)
                # Track exact bounding box of each punctuation char (., -, ,)
                for ci, ch in enumerate(sample):
                    if ch in ".-,":
                        prefix_w = d.textlength(sample[:ci], font=fnt)
                        ch_w = max(2, d.textlength(ch, font=fnt))
                        bx0 = max(0, int(x + prefix_w) - 1)
                        bx1 = min(w, int(x + prefix_w + ch_w) + 2)
                        by0 = max(0, y)
                        by1 = min(h, y + px_size + max(4, px_size // 2))
                        mark_boxes.append((f"{dpi}dpi_{pt}pt_{cname}_{ch}", (bx0, by0, bx1, by1)))
                y += max(12, int(px_size * 1.8))

        # Place an isolated 1px dust speck in open whitespace far from text
        speck_x, speck_y = w - 60, h - 60
        img.putpixel((speck_x, speck_y), (15, 15, 15))

        before_arr = np.asarray(img.convert("L"), dtype=np.uint8)
        # Verify default cleanup (reduce_speckle=False, remove_border=False, normalize_background=True)
        after_def, meta_def = _restore_page_image(img, normalize_background=True)
        assert "border_removal" not in meta_def["actionsApplied"]
        assert "conservative_speckle_reduction" not in meta_def["actionsApplied"]
        after_arr = np.asarray(after_def.convert("L"), dtype=np.uint8)

        for label, (x0, y0, x1, y1) in mark_boxes:
            b_dark = int(np.sum(before_arr[y0:y1, x0:x1] < 200))
            a_dark = int(np.sum(after_arr[y0:y1, x0:x1] < 200))
            if b_dark > 0:
                assert a_dark == b_dark, f"Default cleanup altered mark {label}: {b_dark} -> {a_dark}"

        # Also test explicit reduce_speckle=True: punctuation near digits MUST survive, isolated speck IS removed
        after_sp, _ = _restore_page_image(img, reduce_speckle=True)
        after_sp_arr = np.asarray(after_sp.convert("L"), dtype=np.uint8)
        for label, (x0, y0, x1, y1) in mark_boxes:
            b_dark = int(np.sum(before_arr[y0:y1, x0:x1] < 200))
            a_dark = int(np.sum(after_sp_arr[y0:y1, x0:x1] < 200))
            if b_dark > 0:
                assert a_dark >= b_dark, f"reduceSpeckle=True erased mark {label}: {b_dark} -> {a_dark}"
        assert after_sp_arr[speck_y, speck_x] >= 240, f"Isolated dust speck at {dpi} dpi was not removed"

    # B19: Border removal ONLY removes dark band connected to page edge; interior rule 0.35" from top survives!
    dpi = 150
    w, h = int(8.5 * dpi), int(11.0 * dpi)
    bimg = Image.new("RGB", (w, h), (255, 255, 255))
    bd = ImageDraw.Draw(bimg)
    # Contiguous outer black scanner edge band touching y=0..11
    bd.rectangle((0, 0, w - 1, 11), fill=(10, 10, 10))
    # Interior full-width rule 0.35" from top (y = 52..54) separated by white margin (y=12..51)
    rule_y = int(round(0.35 * dpi))
    bd.rectangle((0, rule_y, w - 1, rule_y + 2), fill=(15, 15, 15))
    cleaned_b, _ = _restore_page_image(bimg, remove_border=True)
    barr = np.asarray(cleaned_b.convert("L"), dtype=np.uint8)
    assert np.mean(barr[0:12, :] > 240) > 0.99, "Outer scanner edge band was not removed"
    assert np.mean(barr[rule_y : rule_y + 3, :] < 50) > 0.99, "Interior rule 0.35in from top was wrongly erased!"


def test_accessibility_repair_preserves_existing_tags_and_never_fabricates_alt(tmp_path: Path):
    """B7 & E5: Existing tags/lang/title/alt preserved with zero preview loss; missing alt stays an error until caller supplies it."""
    font_name = _ensure_rl_font()
    # 1. Properly tagged PDF with French lang, title, and Figure with /Alt
    tagged = tmp_path / "already_tagged.pdf"
    img = Image.new("RGB", (100, 60), (40, 90, 140))
    ibuf = BytesIO()
    img.save(ibuf, format="PNG")
    c = canvas.Canvas(str(tagged), pagesize=letter, invariant=1, initialFontName=font_name)
    c.setFont(font_name, 14)
    c.drawString(54, 720, "Rapport Financier 2025")
    c.drawImage(ImageReader(BytesIO(ibuf.getvalue())), 54, 600, width=100, height=60)
    c.showPage()
    c.save()

    with pikepdf.open(str(tagged), allow_overwriting_input=True) as pdf:
        pdf.trailer[Name("/Info")] = pdf.make_indirect(Dictionary(Title=pikepdf.String("Rapport Financier 2025")))
        pdf.Root[Name("/Lang")] = pikepdf.String("fr-FR")
        pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
        pdf.Root[Name("/ViewerPreferences")] = Dictionary(DisplayDocTitle=True)
        sr = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
        doc_el = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=sr))
        h1_el = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_el, Pg=pdf.pages[0].obj, K=0, ActualText=pikepdf.String("Rapport Financier 2025")))
        fig_el = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Figure"), P=doc_el, Pg=pdf.pages[0].obj, K=1, Alt=pikepdf.String("Quarterly Revenue Chart")))
        doc_el[Name("/K")] = Array([h1_el, fig_el])
        sr[Name("/K")] = doc_el
        sr[Name("/ParentTree")] = Dictionary(Nums=Array([0, Array([h1_el, fig_el])]))
        pdf.Root[Name("/StructTreeRoot")] = sr
        pdf.pages[0].obj[Name("/StructParents")] = 0
        pdf.save(str(tagged))

    # E5: Preview of repair on already-tagged file reports ZERO losses!
    prev = preview_production_operation("production_a11y_repair", {"path": str(tagged), "output": str(tmp_path / "t_out.pdf")})
    assert prev["potentialLosses"] == [], f"Unexpected losses on already-tagged file: {prev['potentialLosses']}"

    t_out = tmp_path / "already_tagged_repaired.pdf"
    repair_accessibility(tagged, t_out)
    with pikepdf.open(str(t_out)) as pdf:
        assert str(pdf.Root["/Lang"]) == "fr-FR"
        assert str(pdf.trailer["/Info"]["/Title"]) == "Rapport Financier 2025"
        insp = audit_accessibility(t_out)
        alts = [n["alt"] for n in insp["readingOrder"] if n.get("alt")]
        assert "Quarterly Revenue Chart" in alts
        assert insp["errorCount"] == 0

    # 2. Image-only untagged scan WITHOUT figure_alts: missing alt MUST stay an error, no fabricated alt text, no bogus /P blocks!
    scan_only = tmp_path / "scan_only.pdf"
    c2 = canvas.Canvas(str(scan_only), pagesize=letter, invariant=1, initialFontName=font_name)
    c2.drawImage(ImageReader(BytesIO(ibuf.getvalue())), 54, 600, width=200, height=120)
    c2.showPage()
    c2.save()
    scan_out = tmp_path / "scan_only_repaired.pdf"
    res = repair_accessibility(scan_only, scan_out)
    assert res["afterErrors"] >= 1, "Missing alt text MUST remain an error until caller supplies it"
    after = audit_accessibility(scan_out)
    codes = {f["code"] for f in after["findings"]}
    assert ("IMAGE_MISSING_ALT" in codes) or ("FIGURE_MISSING_ALT" in codes)
    for item in after["readingOrder"]:
        alt_val = (item.get("alt") or "").lower()
        assert "embedded image" not in alt_val
        assert "decorative or informative" not in alt_val
        assert item["role"] != "P"  # No fake /P block on image-only page with 0 text

    # Supplying real alt text resolves the error
    scan_out_alt = tmp_path / "scan_only_with_alt.pdf"
    res_alt = repair_accessibility(scan_only, scan_out_alt, figure_alts={"page:1": "Signed bank confirmation"})
    assert res_alt["afterErrors"] == 0


def test_cleanup_ocr_wires_searchable_copy_and_refuses_silent_fallback(tmp_path: Path):
    """B8: Exact searchable_copy_batch arguments + refusal instead of silent picture-only fallback when OCR fails."""
    src = _make_rich_mixed_scan_pdf(tmp_path / "ocr_src.pdf")
    out_fail = tmp_path / "ocr_should_not_exist.pdf"

    captured: dict = {}

    def _fake_batch_fail(cmd):
        captured.update(cmd)
        raise RuntimeError("OCR engine unavailable")

    with patch("workpaper_engine.searchable_copy.searchable_copy_batch", side_effect=_fake_batch_fail):
        with pytest.raises(ProductionRefusal) as exc:
            cleanup_and_ocr_with_provenance(src, out_fail, run_ocr=True, backend="auto")
    assert exc.value.code == "OCR_FAILED"
    assert not out_fail.exists(), "Must NOT silently publish a picture-only PDF when OCR fails"
    # Verify exact expected parameter names for searchable_copy_batch
    assert "path" in captured
    assert "output_path" in captured
    assert "output" not in captured
    assert "expectedSha256" not in captured
    assert captured.get("backend") is None  # "auto" maps to None

    # Verify backend="vision" maps to "macos-vision"
    captured.clear()
    with patch("workpaper_engine.searchable_copy.searchable_copy_batch", side_effect=_fake_batch_fail):
        with pytest.raises(ProductionRefusal):
            cleanup_and_ocr_with_provenance(src, out_fail, run_ocr=True, backend="vision")
    assert captured.get("backend") == "macos-vision"


def test_assembly_preserves_attachments_labels_forms_nested_bookmarks_and_safe_toc_and_mark_count(tmp_path: Path):
    """B9, B11, B21: Attachments (disambiguated), PageLabels, AcroForm values, nested group bookmarks, TOC marker check, exact mark removedCount."""
    font_name = _ensure_rl_font()

    def _make_rich_doc(p: Path, label_text: str, field_val: str, att_body: bytes, label_style: str) -> Path:
        c = canvas.Canvas(str(p), pagesize=letter, invariant=1, initialFontName=font_name)
        c.setFont(font_name, 11)
        c.drawString(54, 720, label_text)
        c.showPage()
        c.save()
        with pikepdf.open(str(p), allow_overwriting_input=True) as pdf:
            w = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
                T=pikepdf.String("Total"), V=pikepdf.String(field_val),
                Rect=Array([54, 660, 180, 680]), P=pdf.pages[0].obj,
            ))
            pdf.pages[0].obj[Name("/Annots")] = Array([w])
            pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([w]))
            pdf.Root[Name("/PageLabels")] = Dictionary(Nums=Array([0, Dictionary(S=Name(label_style))]))
            pdf.attachments["support.csv"] = att_body
            pdf.save(str(p))
        return p

    d1 = _make_rich_doc(tmp_path / "d1.pdf", "Doc A", "100.00", b"a,1\n", "/r")
    d2 = _make_rich_doc(tmp_path / "d2.pdf", "Doc B", "250.00", b"b,2\n", "/A")

    assembled = tmp_path / "assembled_rich.pdf"
    res = assemble_documents(
        [
            {
                "kind": "group",
                "title": "Section A",
                "items": [
                    {
                        "kind": "group",
                        "title": "Sub 1",
                        "items": [
                            {"kind": "document", "sourcePath": str(d1), "title": "Doc A"},
                        ],
                    },
                    {"kind": "document", "sourcePath": str(d2), "title": "Doc B"},
                ],
            }
        ],
        assembled,
        include_toc=True,
    )
    assert res["documentsAssembled"] == 2

    # B9: Attachments preserved & disambiguated, PageLabels remapped, AcroForm fields preserved & disambiguated
    att_info = inspect_attachments(assembled)
    assert att_info["count"] == 2, f"Expected 2 attachments, got {att_info}"

    with pikepdf.open(str(assembled)) as pdf:
        assert "/PageLabels" in pdf.Root
        assert "/AcroForm" in pdf.Root
        fields = list(pdf.Root["/AcroForm"].get("/Fields") or [])
        assert len(fields) == 2, f"Expected 2 disambiguated form fields, got {len(fields)}"
        vals = sorted(str(f.get("/V", "")) for f in fields)
        assert vals == ["100.00", "250.00"]

        # B21: Nested group bookmark hierarchy preserved (Section A -> Sub 1 -> Doc A)
        with pdf.open_outline() as ol:
            roots = {str(it.title): it for it in ol.root}
            assert "Section A" in roots
            sec_children = {str(it.title): it for it in roots["Section A"].children}
            assert "Sub 1" in sec_children, f"Sub 1 was flattened to root: {list(roots.keys())}"
            sub_children = [str(it.title) for it in sec_children["Sub 1"].children]
            assert "Doc A" in sub_children
            assert "Doc B" in sec_children

    # B11: Legitimate regenerate_toc works
    regen_ok = tmp_path / "regen_ok.pdf"
    r_ok = regenerate_toc(assembled, regen_ok)
    assert r_ok["entries"] >= 2

    # B11: Tampered /LPAssemblyTOC /Pages MUST refuse instead of deleting unmarked real content pages!
    tampered = tmp_path / "tampered_toc.pdf"
    with pikepdf.open(str(assembled)) as pdf:
        pdf.Root["/LPAssemblyTOC"][Name("/Pages")] = 3
        pdf.save(str(tampered))
    with pytest.raises(ProductionRefusal) as exc_toc:
        regenerate_toc(tampered, tmp_path / "tampered_out.pdf")
    assert exc_toc.value.code == "TOC_MARKER_MISMATCH"

    # B21: remove_production_marks counts logical mark removals once per page, not twice!
    two_pg = tmp_path / "two_pg.pdf"
    c = canvas.Canvas(str(two_pg), pagesize=letter, invariant=1, initialFontName=font_name)
    for i in range(2):
        c.setFont(font_name, 11)
        c.drawString(54, 720, f"Page {i + 1}")
        c.showPage()
    c.save()
    marked = tmp_path / "two_pg_marked.pdf"
    apply_production_marks(two_pg, marked, mark_id="mk1", header_footer={"header": {"left": "HDR"}})
    unmarked = tmp_path / "two_pg_unmarked.pdf"
    rm = remove_production_marks(marked, unmarked, mark_id="mk1")
    assert rm["removedCount"] == 2, f"Expected removedCount=2 (1 per page), got {rm['removedCount']}"
