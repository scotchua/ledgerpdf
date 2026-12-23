"""Phase 2 tests: cropping, odd/even, normalization, deskew, N-up, booklet, poster, page boxes."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageDraw
import pytest
from reportlab.lib.pagesizes import legal, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import ProductionRefusal, build_accounting_regression_binder, extract_all_text
from workpaper_engine.production.page_production import (
    crop_pages_batch,
    deskew_scanned_pages,
    edit_page_boxes,
    impose_booklet,
    impose_nup,
    inspect_page_boxes,
    normalize_page_sizes,
    tile_poster,
)


def _make_mixed_pdf(path: Path, count: int = 4) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for i in range(count):
        sz = legal if i == 1 else letter
        c.setPageSize(sz)
        c.setFont("Helvetica", 12)
        c.drawString(90, sz[1] - 100, f"Workpaper Page {i + 1} — Amount $8,175.00")
        c.showPage()
    c.save()
    return path


def _make_skewed_scan(path: Path, angle_deg: float = 3.0) -> Path:
    img = Image.new("RGB", (800, 1000), (255, 255, 255))
    d = ImageDraw.Draw(img)
    for y in range(120, 880, 38):
        d.line((100, y, 700, y), fill=(20, 20, 20), width=4)
    skewed = img.rotate(-angle_deg, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    buf = BytesIO()
    skewed.save(buf, format="PNG")
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 0, 0, width=612, height=792)
    c.showPage()
    c.save()
    return path


def test_inspect_and_edit_page_boxes(tmp_path: Path):
    src = _make_mixed_pdf(tmp_path / "boxes.pdf", count=2)
    insp = inspect_page_boxes(src)
    assert insp["pageCount"] == 2
    assert insp["pages"][0]["displaySizePt"] == [612.0, 792.0]
    assert insp["pages"][1]["displaySizePt"] == [612.0, 1008.0]

    out = tmp_path / "boxes_edited.pdf"
    res = edit_page_boxes(src, out, boxes={"TrimBox": [18, 18, 594, 774], "BleedBox": [9, 9, 603, 783], "ArtBox": [36, 36, 576, 756]}, page_range="1")
    assert res["pagesUpdated"] == 1
    insp2 = inspect_page_boxes(out)
    assert insp2["pages"][0]["boxes"]["TrimBox"] == [18.0, 18.0, 594.0, 774.0]
    assert insp2["pages"][0]["boxes"]["BleedBox"] == [9.0, 9.0, 603.0, 783.0]
    assert insp2["pages"][1]["boxes"]["TrimBox"] is None


def test_batch_crop_odd_even_and_auto_whitespace(tmp_path: Path):
    src = _make_mixed_pdf(tmp_path / "crop.pdf", count=4)
    out_oe = tmp_path / "crop_oe.pdf"
    res = crop_pages_batch(
        src, out_oe,
        odd_margins={"left": 36, "right": 18, "top": 20, "bottom": 20},
        even_margins={"left": 18, "right": 36, "top": 20, "bottom": 20},
    )
    assert res["pagesCropped"] == 4
    assert res["crops"][0]["cropBox"][0] == 36.0
    assert res["crops"][1]["cropBox"][0] == 18.0

    out_ws = tmp_path / "crop_ws.pdf"
    res_ws = crop_pages_batch(src, out_ws, auto_whitespace=True, padding_pt=10.0)
    assert res_ws["crops"][0]["cropBox"][0] > 50.0  # trimmed left whitespace


def test_normalize_page_sizes_letter_a4_and_margins(tmp_path: Path):
    src = _make_mixed_pdf(tmp_path / "norm.pdf", count=3)
    out_a4 = tmp_path / "norm_a4.pdf"
    res = normalize_page_sizes(src, out_a4, target_size="a4", printer_safe_margin_pt=18.0)
    assert res["pagesNormalized"] == 3
    insp = inspect_page_boxes(out_a4)
    for pg in insp["pages"]:
        assert pg["displaySizePt"] == [595.28, 841.89]
    texts = "\n".join(extract_all_text(out_a4.read_bytes()))
    assert "$8,175.00" in texts


def test_deskew_detects_and_corrects_skew(tmp_path: Path):
    src = _make_skewed_scan(tmp_path / "skew.pdf", angle_deg=3.0)
    out = tmp_path / "deskewed.pdf"
    res = deskew_scanned_pages(src, out, dpi=120)
    assert res["pages"][0]["applied"] is True
    assert abs(res["pages"][0]["angleDeg"] - 3.0) <= 1.0
    assert res["pages"][0]["confidence"] > 0.25


def test_nup_booklet_and_poster_tiling(tmp_path: Path):
    src = _make_mixed_pdf(tmp_path / "imp.pdf", count=4)
    out_2up = tmp_path / "imp_2up.pdf"
    r2 = impose_nup(src, out_2up, cols=2, rows=1)
    assert r2["outputSheets"] == 2
    assert "Workpaper Page 1" in extract_all_text(out_2up.read_bytes())[0]

    out_4up = tmp_path / "imp_4up.pdf"
    r4 = impose_nup(src, out_4up, cols=2, rows=2)
    assert r4["outputSheets"] == 1

    out_bk = tmp_path / "imp_booklet.pdf"
    rb = impose_booklet(src, out_bk, binding_edge="left")
    assert rb["paddedPages"] == 4
    assert rb["outputSides"] == 2
    assert rb["spreadOrder"] == [[4, 1], [2, 3]]

    out_post = tmp_path / "imp_poster.pdf"
    rp = tile_poster(src, out_post, cols=2, rows=2, page_range="1")
    assert rp["tilesWritten"] == 4


def test_nup_refuses_live_widgets_unless_explicit(tmp_path: Path):
    """P7: N-up no longer refuses PDFs with form fields; it flattens via PDFium and preview reports flattening."""
    from workpaper_engine.production.preview import preview_production_operation

    src = _make_mixed_pdf(tmp_path / "form.pdf", count=2)
    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        w = pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"), T=pikepdf.String("Total"), Rect=Array([50, 50, 200, 70])))
        pdf.pages[0].obj[Name("/Annots")] = Array([w])
        pdf.save(str(src))
    prev = preview_production_operation("production_impose_nup", {"path": str(src), "output": str(tmp_path / "out.pdf"), "cols": 2, "rows": 1})
    assert any("comments and form fields become part of the page" in l.lower() for l in prev["potentialLosses"])
    res = impose_nup(src, tmp_path / "out.pdf", cols=2, rows=1)
    assert res["outputSheets"] == 1


def test_accounting_binder_survives_crop(tmp_path: Path):
    from workpaper_engine.production.page_production import SESSION_DROPPED_MESSAGE

    fx = build_accounting_regression_binder(tmp_path / "bfx")
    out = tmp_path / "binder_cropped.pdf"
    res = crop_pages_batch(fx["binderPath"], out, margins={"left": 6, "right": 6, "top": 6, "bottom": 6})
    assert res["sessionPreserved"] is False
    assert res["sessionDropped"] is True
    assert res["sessionNotice"] == SESSION_DROPPED_MESSAGE
    assert "$8,175.00" in "\n".join(extract_all_text(out.read_bytes()))
