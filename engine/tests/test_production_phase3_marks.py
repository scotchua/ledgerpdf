"""Phase 3 tests: headers/footers, placeholders, watermarks, Bates batch, update/remove, collision detection."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.production.common import build_accounting_regression_binder, extract_all_text
from workpaper_engine.production.marks_bates import (
    apply_bates_batch,
    apply_production_marks,
    load_mark_template,
    preview_production_marks,
    remove_production_marks,
    save_mark_template,
)


def _make_doc(path: Path, pages: int = 3, *, top_text: bool = False) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for i in range(pages):
        c.setFont("Helvetica", 11)
        if top_text:
            c.drawString(48, 765, "HEADER COLLISION FIGURE $8,175.00")
        c.drawString(54, 680, f"Schedule Body Page {i + 1} — Balance $8,175.00")
        c.showPage()
    c.save()
    return path


def test_headers_footers_placeholders_first_page_and_odd_even(tmp_path: Path):
    src = _make_doc(tmp_path / "hf.pdf", pages=4)
    out = tmp_path / "hf_out.pdf"
    hf_cfg = {
        "firstPage": {"fontSize": 9, "header": {"center": "COVER ONLY"}, "footer": {"right": "Page {page} of {total}"}},
        "oddPages": {"fontSize": 9, "header": {"left": "ODD {section}"}, "footer": {"center": "{filename} | {date}"}},
        "evenPages": {"fontSize": 9, "header": {"right": "EVEN {section}"}, "footer": {"center": "{page}/{total}"}},
    }
    res = apply_production_marks(
        src, out, mark_id="hf1", header_footer=hf_cfg,
        section_title="Audit Binder", date_str="2026-12-22", exclude_pages="4",
    )
    assert res["pagesMarked"] == 3
    texts = extract_all_text(out.read_bytes())
    assert "COVER ONLY" in texts[0]
    assert "EVEN Audit Binder" in texts[1]
    assert "ODD Audit Binder" in texts[2]
    assert "EVEN Audit Binder" not in texts[3]


def test_watermarks_text_image_pdf_and_templates(tmp_path: Path):
    src = _make_doc(tmp_path / "wm.pdf", pages=2)
    logo = tmp_path / "logo.png"
    Image.new("RGBA", (120, 60), (20, 80, 180, 128)).save(logo)
    wm_pdf = _make_doc(tmp_path / "wm_overlay.pdf", pages=1)

    prev = preview_production_marks(src, watermark={"kind": "text", "text": "DRAFT {date}", "opacity": 0.2}, date_str="2026-12-22")
    assert len(prev["previewPngBase64"]) > 100

    out_txt = tmp_path / "wm_txt.pdf"
    apply_production_marks(src, out_txt, mark_id="wmt", watermark={"kind": "text", "text": "CONFIDENTIAL", "opacity": 0.25, "rotationDeg": 45})
    assert "CONFIDENTIAL" in extract_all_text(out_txt.read_bytes())[0]

    out_img = tmp_path / "wm_img.pdf"
    res_img = apply_production_marks(src, out_img, mark_id="wmi", watermark={"kind": "image", "imagePath": str(logo), "opacity": 0.3})
    assert res_img["pagesMarked"] == 2

    out_pdf = tmp_path / "wm_pdf.pdf"
    res_pdf = apply_production_marks(src, out_pdf, mark_id="wmp", watermark={"kind": "pdf", "pdfPath": str(wm_pdf), "opacity": 0.2})
    assert res_pdf["pagesMarked"] == 2

    tpl_path = tmp_path / "tpl.json"
    save_mark_template({"name": "Draft Stamp", "watermark": {"kind": "text", "text": "DRAFT"}}, tpl_path)
    loaded = load_mark_template(tpl_path)
    assert loaded["name"] == "Draft Stamp"


def test_bates_batch_sequential_and_update_remove_roundtrip(tmp_path: Path):
    d1 = _make_doc(tmp_path / "doc1.pdf", pages=2)
    d2 = _make_doc(tmp_path / "doc2.pdf", pages=3)
    bdir = tmp_path / "bates_out"
    res = apply_bates_batch([{"sourcePath": str(d1)}, {"sourcePath": str(d2)}], bdir, prefix="ACC-", start=10, digits=5)
    assert res["documentsProcessed"] == 2
    assert res["manifest"][0]["batesStart"] == "ACC-00010"
    assert res["manifest"][0]["batesEnd"] == "ACC-00011"
    assert res["manifest"][1]["batesStart"] == "ACC-00012"
    assert res["manifest"][1]["batesEnd"] == "ACC-00014"
    assert res["nextBatesNumber"] == 15

    # Update & remove without touching source text!
    marked = tmp_path / "marked.pdf"
    apply_production_marks(d1, marked, mark_id="m_upd", header_footer={"header": {"left": "OLD HEADER"}})
    assert "OLD HEADER" in extract_all_text(marked.read_bytes())[0]

    updated = tmp_path / "updated.pdf"
    apply_production_marks(marked, updated, mark_id="m_upd", replace_existing_mark_id="m_upd", header_footer={"header": {"left": "NEW HEADER"}})
    upd_txt = extract_all_text(updated.read_bytes())[0]
    assert "NEW HEADER" in upd_txt
    assert "OLD HEADER" not in upd_txt
    assert "$8,175.00" in upd_txt

    removed = tmp_path / "removed.pdf"
    rem_res = remove_production_marks(updated, removed, mark_id="m_upd")
    assert rem_res["removedCount"] >= 1
    rem_txt = extract_all_text(removed.read_bytes())[0]
    assert "NEW HEADER" not in rem_txt
    assert "$8,175.00" in rem_txt


def test_collision_detection_and_accounting_binder(tmp_path: Path):
    src = _make_doc(tmp_path / "collide.pdf", pages=1, top_text=True)
    prev = preview_production_marks(src, header_footer={"header": {"left": "COLLIDE"}, "marginY": 16})
    assert prev["collisionCount"] >= 1

    fx = build_accounting_regression_binder(tmp_path / "bfx")
    out = tmp_path / "binder_bates.pdf"
    res = apply_production_marks(fx["binderPath"], out, bates={"prefix": "WP-", "start": 1, "digits": 4})
    assert res["sessionPreserved"] is True
    assert "WP-0001" in extract_all_text(out.read_bytes())[0]
