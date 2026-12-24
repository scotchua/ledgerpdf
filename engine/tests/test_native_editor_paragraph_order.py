"""Regression tests for EDIT-ORDER: preserving logical extraction and paint order on paragraph edits."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.native_editor.api import native_edit_apply, native_edit_preview
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.paragraph_editor import replace_paragraph_bytes


def _make_standard_pdf(streams_ops: list[bytes]) -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    f_reg = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    page.Resources = Dictionary(Font=Dictionary(F1=f_reg))
    if len(streams_ops) == 1:
        page.Contents = pdf.make_stream(streams_ops[0])
    else:
        page.Contents = Array([pdf.make_stream(s) for s in streams_ops])
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _pdfium_text_bounded(pdf_bytes: bytes, page_index: int = 0) -> str:
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        tp = doc[page_index].get_textpage()
        try:
            return tp.get_text_bounded()
        finally:
            tp.close()
    finally:
        doc.close()


def _pdftotext_raw(pdf_bytes: bytes, tmp_path: Path, name: str) -> str:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    p = tmp_path / name
    p.write_bytes(pdf_bytes)
    return subprocess.run(
        ["pdftotext", "-raw", "-enc", "UTF-8", str(p), "-"],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout


def _pdftoppm_rgb(pdf_bytes: bytes, tmp_path: Path, stem: str) -> np.ndarray:
    if not shutil.which("pdftoppm"):
        pytest.skip("pdftoppm not installed")
    p = tmp_path / f"{stem}.pdf"
    p.write_bytes(pdf_bytes)
    out_prefix = tmp_path / stem
    subprocess.run(["pdftoppm", "-png", "-r", "150", "-singlefile", str(p), str(out_prefix)], check=True)
    with Image.open(tmp_path / f"{stem}.png") as im:
        return np.asarray(im.convert("RGB"), dtype=np.int16)


def _assert_poppler_pixels_unchanged_outside(
    before_bytes: bytes,
    after_bytes: bytes,
    meta: dict,
    tmp_path: Path,
    stem: str,
) -> None:
    arr_b = _pdftoppm_rgb(before_bytes, tmp_path, f"{stem}_before")
    arr_a = _pdftoppm_rgb(after_bytes, tmp_path, f"{stem}_after")
    assert arr_b.shape == arr_a.shape
    diff = np.abs(arr_a - arr_b).max(axis=2) > 8
    h_px, w_px = diff.shape
    sx, sy = w_px / 612.0, h_px / 792.0
    l, t, r, b = meta["afterRect"]
    bl, bt, br, bb = meta["beforeRect"]
    ul, ut, ur, ub = min(l, bl) - 6, min(t, bt) - 6, max(r, br) + 6, max(b, bb) + 6
    diff[max(0, int(ut * sy)) : min(h_px, int(ub * sy)), max(0, int(ul * sx)) : min(w_px, int(ur * sx))] = False
    assert int(diff.sum()) == 0


def _build_reportlab_two_line_pdf(first_text: str, second_text: str) -> bytes:
    font_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    font_name = "EditOrderLiberationSans"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont(font_name, 14)
    c.drawString(72, 700, first_text)
    c.drawString(72, 400, second_text)
    c.save()
    return buf.getvalue()


@pytest.mark.parametrize(
    "replacement",
    [
        "Café €1,250.00",
        "Adjusted balance $4,320.50",
        "Résumé — total £980.00",
    ],
)
def test_reportlab_first_line_replace_preserves_extraction_order_pdfium_and_raw_poppler(
    replacement: str, tmp_path: Path
):
    first_orig = "Amount from the listed account on this date"
    second_orig = "Do not change $8,175.00"
    src_bytes = _build_reportlab_two_line_pdf(first_orig, second_orig)
    expected_bytes = _build_reportlab_two_line_pdf(replacement, second_orig)

    src_path = tmp_path / "source.pdf"
    src_path.write_bytes(src_bytes)
    out_path = tmp_path / "edited.pdf"

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model_before = inspect_page(pdf, 0)
    first_para = next(p for p in model_before.paragraphs if p.text == first_orig)
    second_run_before = next(r for r in model_before.runs if r.text == second_orig)

    ops = [{"kind": "replace_paragraph", "paragraphId": first_para.id, "text": replacement}]
    preview = native_edit_preview({
        "path": str(src_path),
        "expectedSha256": sha256(src_bytes).hexdigest(),
        "pageIndex": 0,
        "operations": ops,
        "includePageImage": False,
    })
    assert preview["results"][0]["pixelReport"]["unauthorizedChangedPixels"] == 0

    native_edit_apply({
        "path": str(src_path),
        "output": str(out_path),
        "expectedSha256": preview["sha256"],
        "expectedEditedSha256": preview["editedSha256"],
        "pageIndex": 0,
        "previewId": preview["previewId"],
        "operations": ops,
    })
    edited_bytes = out_path.read_bytes()

    # PDFium get_text_bounded order must match the separately authored expected PDF (top before bottom).
    pdfium_expected = _pdfium_text_bounded(expected_bytes)
    pdfium_edited = _pdfium_text_bounded(edited_bytes)
    assert pdfium_expected.index(replacement) < pdfium_expected.index(second_orig)
    assert pdfium_edited.index(replacement) < pdfium_edited.index(second_orig)
    assert pdfium_edited.count(replacement) == 1
    assert pdfium_edited.count(second_orig) == 1

    # Poppler pdftotext -raw order must also read replacement BEFORE untouched second line.
    raw_expected = _pdftotext_raw(expected_bytes, tmp_path, "expected.pdf")
    raw_edited = _pdftotext_raw(edited_bytes, tmp_path, "edited.pdf")
    assert raw_expected.index(replacement) < raw_expected.index(second_orig)
    assert raw_edited.index(replacement) < raw_edited.index(second_orig)
    assert raw_edited.count(replacement) == 1
    assert raw_edited.count(second_orig) == 1

    # Untouched second line must keep identical font, glyphs, advances, and placement.
    with pikepdf.open(BytesIO(edited_bytes)) as pdf_after:
        model_after = inspect_page(pdf_after, 0)
    second_run_after = next(r for r in model_after.runs if r.text == second_orig)
    assert second_run_after.font_resource == second_run_before.font_resource
    assert second_run_after.glyphs == second_run_before.glyphs
    assert second_run_after.bbox_visual.to_list() == second_run_before.bbox_visual.to_list()
    assert second_run_after.baseline_visual == pytest.approx(second_run_before.baseline_visual, abs=0.001)

    _assert_poppler_pixels_unchanged_outside(src_bytes, edited_bytes, preview["results"][0], tmp_path, "rl")


def test_middle_and_multiline_paragraph_replace_preserves_order_and_surrounding_runs(tmp_path: Path):
    stream = (
        b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (Top header line stays first.) Tj ET\n"
        b"BT /F1 11 Tf 1 0 0 1 72 660 Tm (Middle paragraph original line one) Tj ET\n"
        b"BT /F1 11 Tf 1 0 0 1 72 645 Tm (and original line two here.) Tj ET\n"
        b"BT /F1 12 Tf 1 0 0 1 72 520 Tm (Bottom footer line stays last.) Tj ET\n"
    )
    src = _make_standard_pdf([stream])
    with pikepdf.open(BytesIO(src)) as pdf:
        m_before = inspect_page(pdf, 0)
    assert len(m_before.paragraphs) == 3
    top_before = m_before.paragraphs[0].lines[0].runs[0]
    mid_para = m_before.paragraphs[1]
    bot_before = m_before.paragraphs[2].lines[0].runs[0]

    replacement = "Middle paragraph rewritten cleanly across multiple wrapped lines in place."
    edited, meta = replace_paragraph_bytes(
        src,
        0,
        mid_para.id,
        replacement,
        allow_expand_into_clear_space=True,
    )
    assert meta["lineCountAfter"] >= 2
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0

    pdfium_txt = _pdfium_text_bounded(edited)
    raw_txt = _pdftotext_raw(edited, tmp_path, "mid_multi.pdf")
    for txt in (pdfium_txt, raw_txt):
        i_top = txt.index("Top header line stays first.")
        i_mid = txt.index("Middle paragraph rewritten")
        i_bot = txt.index("Bottom footer line stays last.")
        assert i_top < i_mid < i_bot

    with pikepdf.open(BytesIO(edited)) as pdf_after:
        m_after = inspect_page(pdf_after, 0)
    top_after = next(r for r in m_after.runs if r.text == top_before.text)
    bot_after = next(r for r in m_after.runs if r.text == bot_before.text)
    assert top_after.glyphs == top_before.glyphs
    assert bot_after.glyphs == bot_before.glyphs
    assert top_after.bbox_visual.to_list() == top_before.bbox_visual.to_list()
    assert bot_after.bbox_visual.to_list() == bot_before.bbox_visual.to_list()
    _assert_poppler_pixels_unchanged_outside(src, edited, meta, tmp_path, "mid_multi")


def test_shared_text_object_control_preserves_order_for_tm_and_relative_td(tmp_path: Path):
    # Control A: Shared BT..ET using absolute Tm for 3 paragraphs.
    stream_tm = (
        b"BT /F1 11 Tf\n"
        b"1 0 0 1 72 700 Tm (Shared BT first paragraph.) Tj\n"
        b"1 0 0 1 72 620 Tm (Shared BT middle paragraph.) Tj\n"
        b"1 0 0 1 72 540 Tm (Shared BT bottom paragraph.) Tj\n"
        b"ET\n"
    )
    src_tm = _make_standard_pdf([stream_tm])
    with pikepdf.open(BytesIO(src_tm)) as pdf:
        m_tm = inspect_page(pdf, 0)
    edited_tm, meta_tm = replace_paragraph_bytes(src_tm, 0, m_tm.paragraphs[1].id, "Updated shared middle.")
    assert meta_tm["pixelReport"]["unauthorizedChangedPixels"] == 0
    for txt in (_pdfium_text_bounded(edited_tm), _pdftotext_raw(edited_tm, tmp_path, "shared_tm.pdf")):
        assert txt.index("Shared BT first paragraph.") < txt.index("Updated shared middle.") < txt.index("Shared BT bottom paragraph.")

    # Control B: Shared BT..ET using relative Td positioning.
    stream_td = (
        b"BT /F1 11 Tf 14 TL\n"
        b"72 700 Td (Relative first paragraph.) Tj\n"
        b"0 -80 Td (Relative middle paragraph.) Tj\n"
        b"0 -80 Td (Relative bottom paragraph.) Tj\n"
        b"ET\n"
    )
    src_td = _make_standard_pdf([stream_td])
    with pikepdf.open(BytesIO(src_td)) as pdf:
        m_td = inspect_page(pdf, 0)
    bot_before = next(r for r in m_td.runs if r.text == "Relative bottom paragraph.")
    edited_td, meta_td = replace_paragraph_bytes(src_td, 0, m_td.paragraphs[1].id, "Updated relative middle.")
    assert meta_td["pixelReport"]["unauthorizedChangedPixels"] == 0
    for txt in (_pdfium_text_bounded(edited_td), _pdftotext_raw(edited_td, tmp_path, "shared_td.pdf")):
        assert txt.index("Relative first paragraph.") < txt.index("Updated relative middle.") < txt.index("Relative bottom paragraph.")
    with pikepdf.open(BytesIO(edited_td)) as pdf_after:
        bot_after = next(r for r in inspect_page(pdf_after, 0).runs if r.text == "Relative bottom paragraph.")
    assert bot_after.bbox_visual.to_list() == bot_before.bbox_visual.to_list()
    assert bot_after.baseline_visual == pytest.approx(bot_before.baseline_visual, abs=0.001)
    _assert_poppler_pixels_unchanged_outside(src_td, edited_td, meta_td, tmp_path, "shared_td")


def test_q_transform_and_page_clip_respect_boundaries_and_preserve_order(tmp_path: Path):
    # Case 1: Non-identity cm inside q..Q followed by another paragraph.
    stream_cm = (
        b"q 1.25 0 0 1.25 72 700 cm BT /F1 10 Tf 1 0 0 1 0 0 Tm (Scaled top line.) Tj ET Q\n"
        b"BT /F1 11 Tf 1 0 0 1 72 520 Tm (Untouched bottom line.) Tj ET\n"
    )
    src_cm = _make_standard_pdf([stream_cm])
    with pikepdf.open(BytesIO(src_cm)) as pdf:
        m_cm = inspect_page(pdf, 0)
    edited_cm, meta_cm = replace_paragraph_bytes(src_cm, 0, m_cm.paragraphs[0].id, "Edited top line.")
    assert meta_cm["pixelReport"]["unauthorizedChangedPixels"] == 0
    for txt in (_pdfium_text_bounded(edited_cm), _pdftotext_raw(edited_cm, tmp_path, "q_cm.pdf")):
        assert txt.index("Edited top line.") < txt.index("Untouched bottom line.")
    _assert_poppler_pixels_unchanged_outside(src_cm, edited_cm, meta_cm, tmp_path, "q_cm")

    # Case 2: Page-wide rectangular clip enclosing both paragraphs.
    stream_clip = (
        b"q 0 0 612 792 re W n\n"
        b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Clipped first paragraph.) Tj ET\n"
        b"BT /F1 11 Tf 1 0 0 1 72 520 Tm (Clipped second paragraph.) Tj ET\n"
        b"Q\n"
    )
    src_clip = _make_standard_pdf([stream_clip])
    with pikepdf.open(BytesIO(src_clip)) as pdf:
        m_clip = inspect_page(pdf, 0)
    edited_clip, meta_clip = replace_paragraph_bytes(src_clip, 0, m_clip.paragraphs[0].id, "Edited clipped first.")
    assert meta_clip["pixelReport"]["unauthorizedChangedPixels"] == 0
    for txt in (_pdfium_text_bounded(edited_clip), _pdftotext_raw(edited_clip, tmp_path, "q_clip.pdf")):
        assert txt.index("Edited clipped first.") < txt.index("Clipped second paragraph.")
