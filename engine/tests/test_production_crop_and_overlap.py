"""Failing-first & regression tests for crop-fix-and-landing-brief.md: N1-N6."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw
import pypdfium2 as pdfium
import pytest
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine import session_store
from workpaper_engine.production.assembly import assemble_documents, regenerate_toc
from workpaper_engine.production.cleanup import apply_scan_cleanup
from workpaper_engine.production.common import ProductionRefusal
from workpaper_engine.production.marks_bates import apply_production_marks
from workpaper_engine.production.page_production import (
    crop_pages_batch,
    edit_page_boxes,
)
from workpaper_engine.production.preview import preview_production_operation

SESSION_DROPPED_MESSAGE = (
    "This copy keeps your marks as comments but can no longer be edited as a "
    "LedgerPDF binder. Your original is unchanged."
)


def _vera_font() -> str:
    if "CropOverlapVera" not in pdfmetrics.getRegisteredFontNames():
        fp = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
        pdfmetrics.registerFont(TTFont("CropOverlapVera", str(fp)))
    return "CropOverlapVera"


def _make_pdf(path: Path, text: str, pages: int = 1, pagesize=letter) -> Path:
    fn = _vera_font()
    c = canvas.Canvas(str(path), pagesize=pagesize, invariant=1, initialFontName=fn)
    w, h = pagesize
    for i in range(pages):
        c.setFont(fn, 11)
        c.drawString(54, h - 72, f"{text} p{i + 1}")
        c.drawString(360, h - 140 - i * 24, f"$8,175.0{i}")
        c.showPage()
    c.save()
    return path


def _make_scanned_pdf(path: Path, *, blank_page2: bool = False) -> Path:
    img = Image.new("RGB", (850, 1100), (255, 255, 255))
    d = ImageDraw.Draw(img)
    for y in range(180, 720, 60):
        d.line([(100, y), (740, y)], fill=(30, 30, 30), width=3)
        d.rectangle([120, y - 16, 360, y - 4], fill=(40, 40, 40))
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawImage(ImageReader(img), 0, 0, width=letter[0], height=letter[1])
    c.showPage()
    if blank_page2:
        # Pure blank page 2
        c.showPage()
    c.save()
    return path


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
                if full[ci].isspace():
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


def _embed_binder_with_ticks(pdf_path: Path, page_ticks: list[tuple[int, float, float]]) -> Path:
    with pikepdf.open(str(pdf_path), allow_overwriting_input=True) as pdf:
        pages_meta = [
            {"id": f"pg_{i}", "sourcePath": str(pdf_path), "sourcePage": i, "rotation": 0}
            for i in range(len(pdf.pages))
        ]
        marks = []
        for mi, (pi, tx, ty) in enumerate(page_ticks):
            p = pdf.pages[pi]
            mb = [float(v) for v in (p.obj.get("/CropBox") or p.obj["/MediaBox"])]
            pw, ph = mb[2] - mb[0], mb[3] - mb[1]
            ap = pdf.make_stream(b"q 0 0.5 0 RG 2 w 2 10 m 7 4 l 16 16 l S Q")
            ap[Name("/Type")] = Name("/XObject")
            ap[Name("/Subtype")] = Name("/Form")
            ap[Name("/BBox")] = Array([0, 0, 18, 18])
            annot = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/Stamp"),
                Name=Name("/LedgerPDFTick"),
                Rect=Array([round(tx - 9, 2), round(ty - 9, 2), round(tx + 9, 2), round(ty + 9, 2)]),
                Contents=pikepdf.String(f"Tick {mi + 1}"),
                P=p.obj,
                F=4,
                AP=Dictionary(N=ap),
            ))
            annots = p.obj.get("/Annots") or Array()
            annots.append(annot)
            p.obj[Name("/Annots")] = annots
            marks.append({
                "id": f"mk_tick_{mi + 1}",
                "kind": "tick",
                "page": f"pg_{pi}",
                "nx": round((tx - mb[0]) / pw, 4),
                "ny": round(1.0 - (ty - mb[1]) / ph, 4),
                "text": "✓",
            })
        session = {"formatVersion": 1, "pages": pages_meta, "marks": marks, "tapes": []}
        session_store.embed_session(pdf, session)
        pdf.save(str(pdf_path))
    return pdf_path


# ── N1: crop_pages_batch strips session when box changes, keeps when unchanged ─
def test_n1_crop_strips_session_on_change_and_keeps_when_unchanged(tmp_path: Path):
    src = _make_pdf(tmp_path / "n1_src.pdf", "Crop Binder", pages=2)
    data = src.read_bytes()
    b0 = _phrase_bbox_pdfium(data, 0, "$8,175.00")
    b1 = _phrase_bbox_pdfium(data, 1, "$8,175.01")
    assert b0 is not None and b1 is not None
    _embed_binder_with_ticks(src, [
        (0, b0[2] + 18.0, (b0[1] + b0[3]) / 2.0),
        (1, b1[2] + 18.0, (b1[1] + b1[3]) / 2.0),
    ])
    orig_sha = sha256(src.read_bytes()).hexdigest()

    # Changed crop box -> preview discloses, session stripped, ticks stay aligned with figures
    out_chg = tmp_path / "n1_cropped.pdf"
    prev = preview_production_operation("production_crop_batch", {
        "path": str(src.resolve()),
        "output": str(out_chg.resolve()),
        "mode": "numeric",
        "margins": {"left": 18, "right": 18, "top": 18, "bottom": 18},
    })
    assert any(SESSION_DROPPED_MESSAGE in ln for ln in prev["potentialLosses"]), (
        f"N1 crop preview missing session-drop message: {prev['potentialLosses']}"
    )
    res = crop_pages_batch(src, out_chg, margins={"left": 18, "right": 18, "top": 18, "bottom": 18})
    assert res["sessionDropped"] is True
    assert res["sessionPreserved"] is False
    assert res["sessionNotice"] == SESSION_DROPPED_MESSAGE
    assert sha256(src.read_bytes()).hexdigest() == orig_sha
    with pikepdf.open(str(out_chg)) as pdf:
        assert session_store.read_session(pdf)["found"] is False
        for pi, needle in ((0, "$8,175.00"), (1, "$8,175.01")):
            annot = [a for a in pdf.pages[pi].obj["/Annots"] if a.get("/Subtype") == Name("/Stamp")][0]
            rect = [float(v) for v in annot["/Rect"]]
            tcx, tcy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
            fb = _phrase_bbox_pdfium(out_chg.read_bytes(), pi, needle)
            assert fb is not None
            assert abs((tcx - fb[2]) - 18.0) < 2.0 and abs(tcy - (fb[1] + fb[3]) / 2.0) < 2.0

    # Zero-margin crop (no box changes) -> session KEPT, no session-drop message
    out_same = tmp_path / "n1_same.pdf"
    prev_same = preview_production_operation("production_crop_batch", {
        "path": str(src.resolve()),
        "output": str(out_same.resolve()),
        "mode": "numeric",
        "margins": {"left": 0, "right": 0, "top": 0, "bottom": 0},
    })
    assert not any("no longer be edited" in ln for ln in prev_same["potentialLosses"])
    res_same = crop_pages_batch(src, out_same, margins={"left": 0, "right": 0, "top": 0, "bottom": 0})
    assert res_same["sessionPreserved"] is True
    assert res_same["sessionDropped"] is False
    with pikepdf.open(str(out_same)) as pdf:
        assert session_store.read_session(pdf)["found"] is True


# ── N4: edit_page_boxes strips session when visible box changes ──────────────
def test_n4_edit_page_boxes_strips_session_on_visible_box_change(tmp_path: Path):
    src = _make_pdf(tmp_path / "n4_src.pdf", "Box Edit Binder")
    _embed_binder_with_ticks(src, [(0, 420.0, 650.0)])

    out_chg = tmp_path / "n4_chg.pdf"
    prev = preview_production_operation("production_page_boxes_edit", {
        "path": str(src.resolve()),
        "output": str(out_chg.resolve()),
        "boxes": {"CropBox": [18, 18, 594, 774]},
    })
    assert any(SESSION_DROPPED_MESSAGE in ln for ln in prev["potentialLosses"]), (
        f"N4 preview missing session-drop message: {prev['potentialLosses']}"
    )
    res = edit_page_boxes(src, out_chg, boxes={"CropBox": [18, 18, 594, 774]})
    assert res["sessionDropped"] is True
    assert res["sessionPreserved"] is False
    assert res["sessionNotice"] == SESSION_DROPPED_MESSAGE
    with pikepdf.open(str(out_chg)) as pdf:
        assert session_store.read_session(pdf)["found"] is False

    # Identical CropBox or TrimBox-only change -> session KEPT
    out_trim = tmp_path / "n4_trim.pdf"
    prev_trim = preview_production_operation("production_page_boxes_edit", {
        "path": str(src.resolve()),
        "output": str(out_trim.resolve()),
        "boxes": {"TrimBox": [10, 10, 602, 782]},
    })
    assert not any("no longer be edited" in ln for ln in prev_trim["potentialLosses"])
    res_trim = edit_page_boxes(src, out_trim, boxes={"TrimBox": [10, 10, 602, 782]})
    assert res_trim["sessionPreserved"] is True
    assert res_trim["sessionDropped"] is False
    with pikepdf.open(str(out_trim)) as pdf:
        assert session_store.read_session(pdf)["found"] is True


# ── N6: Blank-page removal and TOC rebuild strip session on page count change ─
def test_n6_blank_removal_and_toc_rebuild_strip_session_when_page_count_changes(tmp_path: Path):
    # (a) Blank-page exclusion changes page count 2 -> 1
    sc = _make_scanned_pdf(tmp_path / "n6_scan.pdf", blank_page2=True)
    _embed_binder_with_ticks(sc, [(0, 420.0, 520.0)])
    out_cln = tmp_path / "n6_cln.pdf"
    prev_cln = preview_production_operation("production_cleanup_apply", {
        "path": str(sc.resolve()),
        "output": str(out_cln.resolve()),
        "exclude_blank_pages": [2],
        "confirm_destructive": True,
    })
    assert any(SESSION_DROPPED_MESSAGE in ln for ln in prev_cln["potentialLosses"]), (
        f"N6 cleanup preview missing session-drop message: {prev_cln['potentialLosses']}"
    )
    res_cln = apply_scan_cleanup(sc, out_cln, exclude_blank_pages=[2], confirm_destructive=True)
    assert res_cln["sessionDropped"] is True
    assert res_cln["sessionPreserved"] is False
    assert res_cln["sessionNotice"] == SESSION_DROPPED_MESSAGE
    with pikepdf.open(str(out_cln)) as pdf:
        assert len(pdf.pages) == 1
        assert session_store.read_session(pdf)["found"] is False

    # Without blank removal (same page count) -> session kept
    out_keep = tmp_path / "n6_cln_keep.pdf"
    res_keep = apply_scan_cleanup(sc, out_keep, options={"normalizeBackground": True})
    assert res_keep["sessionPreserved"] is True
    assert res_keep["sessionDropped"] is False
    with pikepdf.open(str(out_keep)) as pdf:
        assert session_store.read_session(pdf)["found"] is True

    # (b) regenerate_toc changes page count (1 old TOC -> 2 new TOC for 40 bookmarks)
    body = _make_pdf(tmp_path / "n6_body.pdf", "TOC Body", pages=40)
    with pikepdf.open(str(body), allow_overwriting_input=True) as pdf:
        with pdf.open_outline() as ol:
            for i in range(40):
                ol.root.append(pikepdf.OutlineItem(f"Section {i + 1:02d}", i))
        pdf.save(str(body))
    asm_pdf = tmp_path / "n6_asm.pdf"
    assemble_documents([{"kind": "document", "sourcePath": str(body)}], asm_pdf, title="Big Binder", include_toc=True)
    # Force old TOC to 1 page marker & attach session to simulate pre-existing binder with TOC
    with pikepdf.open(str(asm_pdf), allow_overwriting_input=True) as pdf:
        old_toc_n = int(pdf.Root["/LPAssemblyTOC"]["/Pages"])
        # Remove extra TOC pages down to 1 so regenerate_toc changes page count 1 -> 2
        while old_toc_n > 1:
            del pdf.pages[1]
            old_toc_n -= 1
        pdf.Root[Name("/LPAssemblyTOC")] = Dictionary(Pages=1, Heading=pikepdf.String("Table of Contents"))
        pdf.save(str(asm_pdf))
    _embed_binder_with_ticks(asm_pdf, [(2, 420.0, 650.0)])

    out_toc = tmp_path / "n6_toc_out.pdf"
    prev_toc = preview_production_operation("production_regenerate_toc", {
        "path": str(asm_pdf.resolve()),
        "output": str(out_toc.resolve()),
        "toc_heading": "Table of Contents",
    })
    assert any(SESSION_DROPPED_MESSAGE in ln for ln in prev_toc["potentialLosses"]), (
        f"N6 TOC preview missing session-drop message: {prev_toc['potentialLosses']}"
    )
    res_toc = regenerate_toc(asm_pdf, out_toc, toc_heading="Table of Contents")
    assert res_toc["sessionDropped"] is True
    assert res_toc["sessionPreserved"] is False
    assert res_toc["sessionNotice"] == SESSION_DROPPED_MESSAGE
    with pikepdf.open(str(out_toc)) as pdf:
        assert session_store.read_session(pdf)["found"] is False


# ── N5: perspectiveQuad refuses pages with comments, fields, or LP marks ─────
@pytest.mark.parametrize("kind", ["comment", "field", "mark"])
def test_n5_perspective_refuses_comments_fields_or_marks(tmp_path: Path, kind: str):
    quad = [[20, 20], [830, 10], [840, 1080], [10, 1090]]
    sc = _make_scanned_pdf(tmp_path / f"n5_{kind}.pdf")
    if kind == "comment":
        with pikepdf.open(str(sc), allow_overwriting_input=True) as pdf:
            annot = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Text"),
                Rect=Array([200, 600, 224, 624]), Contents=pikepdf.String("Note"), P=pdf.pages[0].obj,
            ))
            pdf.pages[0].obj[Name("/Annots")] = Array([annot])
            pdf.save(str(sc))
    elif kind == "field":
        with pikepdf.open(str(sc), allow_overwriting_input=True) as pdf:
            w = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
                T=pikepdf.String("Amt"), V=pikepdf.String("100"),
                Rect=Array([100, 500, 240, 524]), P=pdf.pages[0].obj,
            ))
            pdf.pages[0].obj[Name("/Annots")] = Array([w])
            pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([w]))
            pdf.save(str(sc))
    else:
        with pikepdf.open(str(sc), allow_overwriting_input=True) as pdf:
            session = {
                "formatVersion": 1,
                "pages": [{"id": "pg_0", "sourcePath": str(sc), "sourcePage": 0, "rotation": 0}],
                "marks": [{"id": "mk_1", "kind": "tick", "page": "pg_0", "nx": 0.5, "ny": 0.5, "text": "✓"}],
                "tapes": [],
            }
            session_store.embed_session(pdf, session)
            pdf.save(str(sc))

    out = tmp_path / f"n5_{kind}_out.pdf"
    with pytest.raises(ProductionRefusal) as exc:
        apply_scan_cleanup(sc, out, options={"perspectiveQuad": quad})
    assert exc.value.code == "PERSPECTIVE_UNSUPPORTED_ANNOTATIONS"
    assert "page 1" in str(exc.value).lower()
    assert not out.exists()


def test_n5_perspective_allows_clean_scanned_page(tmp_path: Path):
    quad = [[20, 20], [830, 10], [840, 1080], [10, 1090]]
    sc = _make_scanned_pdf(tmp_path / "n5_clean.pdf")
    out = tmp_path / "n5_clean_out.pdf"
    res = apply_scan_cleanup(sc, out, options={"perspectiveQuad": quad})
    assert out.is_file() and res["pages"][0]["action"] == "restored_scan"


# ── N2: Separate-run overlap warning requires confirmation in preview ────────
def test_n2_separate_run_bates_overlap_warns_and_requires_confirmation(tmp_path: Path):
    src = _make_pdf(tmp_path / "n2_src.pdf", "Separate Run Doc")
    with_footer = tmp_path / "n2_footer.pdf"
    apply_production_marks(src, with_footer, header_footer={"footer": {"right": "FY25 FOOTER"}})

    out_bates = tmp_path / "n2_bates.pdf"
    prev = preview_production_operation("production_marks_apply", {
        "path": str(with_footer.resolve()),
        "output": str(out_bates.resolve()),
        "bates": {"prefix": "EX-", "start": 1, "digits": 6, "position": "bottom_right"},
    })
    assert any("mark_text_overlap:" in w for w in (prev.get("warnings") or [])), (
        f"N2: expected mark_text_overlap warning in preview, got: {prev.get('warnings')}"
    )
    assert "confirm_overlap" in (prev.get("requiredConfirmations") or []), (
        f"N2: expected confirm_overlap in requiredConfirmations, got: {prev.get('requiredConfirmations')}"
    )


# ── N3: Blank lines inside multi-line header/footer counted when stacking ────
def test_n3_blank_line_inside_multiline_hf_counted_when_stacking_bates(tmp_path: Path):
    # Footer
    src_f = _make_pdf(tmp_path / "n3_footer.pdf", "Blank Line Footer")
    out_f = tmp_path / "n3_footer_out.pdf"
    apply_production_marks(
        src_f,
        out_f,
        header_footer={"footer": {"right": "Line A\n\nLine C"}, "fontSize": 9.0},
        bates={"prefix": "EX-", "start": 1, "digits": 6, "position": "bottom_right"},
    )
    df = out_f.read_bytes()
    b_a = _phrase_bbox_pdfium(df, 0, "Line A")
    b_c = _phrase_bbox_pdfium(df, 0, "Line C")
    b_bates = _phrase_bbox_pdfium(df, 0, "EX-000001")
    assert b_a is not None and b_c is not None and b_bates is not None
    assert not _boxes_overlap(b_a, b_bates), f"N3 footer: Line A {b_a} overlaps Bates {b_bates}"
    assert not _boxes_overlap(b_c, b_bates), f"N3 footer: Line C {b_c} overlaps Bates {b_bates}"

    # Header
    src_h = _make_pdf(tmp_path / "n3_header.pdf", "Blank Line Header")
    out_h = tmp_path / "n3_header_out.pdf"
    apply_production_marks(
        src_h,
        out_h,
        header_footer={"header": {"right": "Hdr A\n\nHdr C"}, "fontSize": 9.0},
        bates={"prefix": "EX-", "start": 2, "digits": 6, "position": "top_right"},
    )
    dh = out_h.read_bytes()
    bh_a = _phrase_bbox_pdfium(dh, 0, "Hdr A")
    bh_c = _phrase_bbox_pdfium(dh, 0, "Hdr C")
    bh_bates = _phrase_bbox_pdfium(dh, 0, "EX-000002")
    assert bh_a is not None and bh_c is not None and bh_bates is not None
    assert not _boxes_overlap(bh_a, bh_bates), f"N3 header: Hdr A {bh_a} overlaps Bates {bh_bates}"
    assert not _boxes_overlap(bh_c, bh_bates), f"N3 header: Hdr C {bh_c} overlaps Bates {bh_bates}"
