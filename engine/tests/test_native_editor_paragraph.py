"""Phase 3 tests: paragraph detection, multi-column reflow, alignment, non-overlap, undo/redo, and financial schedules."""

from __future__ import annotations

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

from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.fonts import embed_type0_truetype, encode_text_to_pdf_hex, get_bundled_font_face
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.paragraph_editor import (
    delete_in_paragraph_bytes,
    insert_in_paragraph_bytes,
    join_paragraphs_bytes,
    replace_paragraph_bytes,
    split_paragraph_bytes,
)
from workpaper_engine.native_editor.session_manager import EditSession


def _make_standard_pdf(streams_ops: list[bytes], *, rotate: int = 0, crop: list[int] | None = None) -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    if rotate:
        page.Rotate = rotate
    if crop:
        page.CropBox = Array(crop)
    f_reg = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    f_bold = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica-Bold")))
    page.Resources = Dictionary(Font=Dictionary(F1=f_reg, F2=f_bold))
    if len(streams_ops) == 1:
        page.Contents = pdf.make_stream(streams_ops[0])
    else:
        page.Contents = Array([pdf.make_stream(s) for s in streams_ops])
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _pdftotext(pdf_bytes: bytes, tmp_path: Path, name: str = "out.pdf") -> str:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    p = tmp_path / name
    p.write_bytes(pdf_bytes)
    return subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(p), "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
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


@pytest.mark.parametrize("alignment", ["left", "center", "right", "justify"])
def test_paragraph_reflow_preserves_alignment_and_leading(alignment: str, tmp_path: Path):
    # Build a 3-line paragraph with known column width [72..312] (240pt)
    lines_text = [
        "Quarterly tax audit notes cover",
        "material variance items across",
        "all subsidiary ledgers today.",
    ]
    ops = [b"BT /F1 11 Tf"]
    y = 700.0
    for idx, txt in enumerate(lines_text):
        w_est = len(txt) * 5.2
        if alignment == "center":
            x = 72.0 + (240.0 - w_est) / 2.0
        elif alignment == "right":
            x = 312.0 - w_est
        else:
            x = 72.0
        if alignment == "justify" and idx < 2:
            words = txt.split(" ")
            gap_extra = round(((240.0 - w_est) / max(1, len(words) - 1)) * 1000.0 / 11.0, 1)
            arr_items = " ".join(
                f"({w} ) {-gap_extra}" if wi < len(words) - 1 else f"({w})"
                for wi, w in enumerate(words)
            )
            ops.append(f"1 0 0 1 {x:.2f} {y:.2f} Tm [{arr_items}] TJ".encode("ascii"))
        else:
            ops.append(f"1 0 0 1 {x:.2f} {y:.2f} Tm ({txt}) Tj".encode("ascii"))
        y -= 15.0
    ops.append(b"ET")
    src = _make_standard_pdf([b"\n".join(ops)])

    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    assert len(model.paragraphs) == 1
    para = model.paragraphs[0]
    assert para.leading_pt == pytest.approx(15.0, abs=0.2)

    new_text = "Updated review notes verify all material tax adjustments cleanly."
    out_bytes, meta = replace_paragraph_bytes(
        src,
        0,
        para.id,
        new_text,
        alignment=alignment,
        allow_expand_into_clear_space=True,
    )
    assert meta["alignment"] == alignment
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0
    assert "Updated review notes verify" in _pdftotext(out_bytes, tmp_path, f"align_{alignment}.pdf")

    # Verify Poppler render diff stays strictly inside authorized edit box
    arr_before = _pdftoppm_rgb(src, tmp_path, f"b_{alignment}")
    arr_after = _pdftoppm_rgb(out_bytes, tmp_path, f"a_{alignment}")
    assert arr_before.shape == arr_after.shape
    diff = np.abs(arr_after - arr_before).max(axis=2) > 8
    h_px, w_px = diff.shape
    sx, sy = w_px / 612.0, h_px / 792.0
    l, t, r, b = meta["afterRect"]
    bl, bt, br, bb = meta["beforeRect"]
    ul, ut, ur, ub = min(l, bl) - 6, min(t, bt) - 6, max(r, br) + 6, max(b, bb) + 6
    diff[max(0, int(ut * sy)) : min(h_px, int(ub * sy)), max(0, int(ul * sx)) : min(w_px, int(ur * sx))] = False
    assert int(diff.sum()) == 0


def test_insert_delete_mixed_inline_styles_split_and_join():
    # Paragraph with regular + bold inline style and a second short paragraph below it
    stream = (
        b"BT\n"
        b"/F1 11 Tf 1 0 0 1 72 700 Tm (General ledger ) Tj\n"
        b"/F2 11 Tf (variance) Tj\n"
        b"/F1 11 Tf ( review.) Tj\n"
        b"/F1 11 Tf 1 0 0 1 72 670 Tm (Follow up complete.) Tj\n"
        b"ET\n"
    )
    src = _make_standard_pdf([stream])
    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    assert len(model.paragraphs) == 2
    p0, p1 = model.paragraphs

    # Insert inside bold/regular paragraph while keeping inline styles intact
    b1, _ = insert_in_paragraph_bytes(src, 0, p0.id, 15, "item ", allow_expand_into_clear_space=True)
    with pikepdf.open(BytesIO(b1)) as pdf:
        m1 = inspect_page(pdf, 0)
    assert "General ledger item variance review." in m1.paragraphs[0].text.replace("\n", " ")
    assert any(r.font_base == "Helvetica-Bold" and "variance" in r.text for ln in m1.paragraphs[0].lines for r in ln.runs)

    # Delete substring
    b2, _ = delete_in_paragraph_bytes(b1, 0, m1.paragraphs[0].id, 15, 20)
    with pikepdf.open(BytesIO(b2)) as pdf:
        m2 = inspect_page(pdf, 0)
    assert "General ledger variance review." in m2.paragraphs[0].text.replace("\n", " ")

    # Join p0 and p1 in same column
    b3, meta_join = join_paragraphs_bytes(src, 0, p0.id, p1.id)
    assert meta_join["pixelReport"]["unauthorizedChangedPixels"] == 0
    with pikepdf.open(BytesIO(b3)) as pdf:
        m3 = inspect_page(pdf, 0)
    assert len(m3.paragraphs) == 1
    assert "Follow up complete." in m3.paragraphs[0].text

    # Split back into two paragraphs
    b4, _ = split_paragraph_bytes(b3, 0, m3.paragraphs[0].id, 31)
    with pikepdf.open(BytesIO(b4)) as pdf:
        m4 = inspect_page(pdf, 0)
    assert len(m4.paragraphs) == 2


def test_overflow_warning_collision_refusal_and_undo_redo(tmp_path: Path):
    stream = (
        b"BT\n"
        b"/F1 11 Tf 1 0 0 1 72 700 Tm (Top narrative line one.) Tj\n"
        b"1 0 0 1 72 686 Tm (Top narrative line two.) Tj\n"
        b"1 0 0 1 72 600 Tm (Protected schedule line below.) Tj\n"
        b"ET\n"
    )
    src = _make_standard_pdf([stream])
    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    p_top = model.paragraphs[0]

    # 1. Overflow without allow_expand_into_clear_space refuses cleanly (with clear space below)
    long_text = "Top narrative line one that wraps to three lines cleanly in clear space."
    with pytest.raises(NativeEditRefusal) as exc_ov:
        replace_paragraph_bytes(src, 0, p_top.id, long_text, allow_expand_into_clear_space=False)
    assert exc_ov.value.code == "PARAGRAPH_OVERFLOW"
    assert exc_ov.value.details["overflowWarning"]["canExpandIntoClearSpace"] is True

    # 2. Expanding far enough to collide with 'Protected schedule line below.' MUST refuse even with allow_expand=True!
    huge_text = " ".join(["Overflow"] * 35)
    with pytest.raises(NativeEditRefusal) as exc_col:
        replace_paragraph_bytes(src, 0, p_top.id, huge_text, allow_expand_into_clear_space=True)
    assert exc_col.value.code == "PARAGRAPH_COLLISION"

    # 3. Multi-level Undo/Redo via EditSession
    session = EditSession(src)
    session.apply(
        "replace_paragraph",
        0,
        "Shorten top note",
        {},
        lambda b: replace_paragraph_bytes(b, 0, p_top.id, "Edited top note one."),
    )
    assert session.can_undo and not session.can_redo
    session.undo()
    assert not session.can_undo and session.can_redo
    assert session.current_bytes == src
    session.redo()
    with pikepdf.open(BytesIO(session.current_bytes)) as pdf:
        assert "Edited top note one." in inspect_page(pdf, 0).paragraphs[0].text


@pytest.mark.parametrize("rotate", [90, 270])
def test_rotated_and_cropped_paragraph_reflow(rotate: int):
    # Upright text in rotated display coordinates inside CropBox [36, 36, 576, 756]
    if rotate == 90:
        stream = (
            b"BT\n"
            b"/F1 11 Tf 0 1 -1 0 140 120 Tm (Rotated page paragraph line one.) Tj\n"
            b"0 1 -1 0 155 120 Tm (Rotated page paragraph line two.) Tj\n"
            b"ET\n"
        )
    else:
        stream = (
            b"BT\n"
            b"/F1 11 Tf 0 -1 1 0 440 660 Tm (Rotated page paragraph line one.) Tj\n"
            b"0 -1 1 0 425 660 Tm (Rotated page paragraph line two.) Tj\n"
            b"ET\n"
        )
    src = _make_standard_pdf([stream], rotate=rotate, crop=[36, 36, 576, 756])
    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    para = model.paragraphs[0]
    out_bytes, meta = replace_paragraph_bytes(
        src,
        0,
        para.id,
        "Reflowed cleanly on rotated cropped page.",
        allow_expand_into_clear_space=True,
    )
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0
    doc = pdfium.PdfDocument(out_bytes)
    try:
        tp = doc[0].get_textpage()
        norm_txt = " ".join(tp.get_text_range().split())
        assert "Reflowed cleanly on rotated cropped page." in norm_txt
        tp.close()
    finally:
        doc.close()


def test_mandatory_financial_document_side_by_side_schedule_preservation(tmp_path: Path):
    """Mandatory test: edit narrative beside a financial schedule with repeated dollar amounts.

    Verify every amount, sign, source rectangle, and unrelated glyph/pixel stays identical
    across BOTH PDFium and Poppler.
    """
    face_reg = get_bundled_font_face("Liberation Sans")
    narrative_lines = [
        "Note 4: Cash and receivables",
        "reflect year-end deposits in",
        "transit per bank cutoff.",
    ]
    schedule_rows = [
        ("Cash - Operating", "$8,175.00"),
        ("Cash - Payroll", "$8,175.00"),
        ("Accounts Receivable", "$1,250.00"),
        ("Allowance for Doubtful", "(450.00)"),
    ]
    all_chars = set("".join(narrative_lines) + "".join(k + v for k, v in schedule_rows) + "é€—")

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    type0, c2g, _ = embed_type0_truetype(pdf, face_reg, all_chars)
    page.Resources = Dictionary(Font=Dictionary(F1=type0))

    # Draw left column narrative (x=54..250) and right column schedule (x=320..558) inside one shared BT..ET!
    ops: list[bytes] = [b"BT /F1 10 Tf"]
    y = 700.0
    for ln in narrative_lines:
        hx = encode_text_to_pdf_hex(ln, c2g).hex().upper().encode("ascii")
        ops.append(f"1 0 0 1 54 {y:.1f} Tm <".encode("ascii") + hx + b"> Tj")
        y -= 14.0
    y = 700.0
    for label, amt in schedule_rows:
        hl = encode_text_to_pdf_hex(label, c2g).hex().upper().encode("ascii")
        ha = encode_text_to_pdf_hex(amt, c2g).hex().upper().encode("ascii")
        ops.append(f"1 0 0 1 320 {y:.1f} Tm <".encode("ascii") + hl + b"> Tj")
        ops.append(f"1 0 0 1 490 {y:.1f} Tm <".encode("ascii") + ha + b"> Tj")
        y -= 16.0
    ops.append(b"ET")
    page.Contents = pdf.make_stream(b"\n".join(ops))
    buf = BytesIO()
    pdf.save(buf)
    src_bytes = buf.getvalue()

    with pikepdf.open(BytesIO(src_bytes)) as p:
        m_before = inspect_page(p, 0)

    # Locate narrative paragraph on left side and record all right-side schedule runs
    narrative_para = next(p for p in m_before.paragraphs if "Note 4:" in p.text)
    schedule_runs_before = [r for r in m_before.runs if r.bbox_visual.left >= 300.0]
    assert len(schedule_runs_before) == 8

    # Edit narrative to expand from 3 lines to 4 lines AND use accented/currency characters (é, €)
    new_narrative = "Note 4: Café deposit €8,175 verified and reconciled cleanly across both bank accounts."
    out_bytes, meta = replace_paragraph_bytes(
        src_bytes,
        0,
        narrative_para.id,
        new_narrative,
        allow_expand_into_clear_space=True,
    )
    assert meta["lineCountAfter"] >= 4
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0

    with pikepdf.open(BytesIO(out_bytes)) as p:
        m_after = inspect_page(p, 0)

    schedule_runs_after = [r for r in m_after.runs if r.bbox_visual.left >= 300.0]
    assert len(schedule_runs_after) == 8
    for rb, ra in zip(schedule_runs_before, schedule_runs_after):
        assert rb.text == ra.text
        assert rb.bbox_visual.to_list() == ra.bbox_visual.to_list()
        assert rb.baseline_visual == pytest.approx(ra.baseline_visual, abs=0.001)

    # Verify in PDFium text extraction + Poppler text extraction + Poppler pixel diff
    doc = pdfium.PdfDocument(out_bytes)
    try:
        tp = doc[0].get_textpage()
        txt = tp.get_text_range()
        tp.close()
        assert "Café deposit €8,175" in txt
        assert txt.count("$8,175.00") == 2
        assert "$1,250.00" in txt
        assert "(450.00)" in txt
    finally:
        doc.close()

    poppler_txt = _pdftotext(out_bytes, tmp_path, "fin.pdf")
    assert "Café deposit €8,175" in poppler_txt
    assert poppler_txt.count("$8,175.00") == 2
    assert "(450.00)" in poppler_txt

    arr_b = _pdftoppm_rgb(src_bytes, tmp_path, "fin_before")
    arr_a = _pdftoppm_rgb(out_bytes, tmp_path, "fin_after")
    diff = np.abs(arr_a - arr_b).max(axis=2) > 8
    h_px, w_px = diff.shape
    sx, sy = w_px / 612.0, h_px / 792.0
    l, t, r, b = meta["afterRect"]
    bl, bt, br, bb = meta["beforeRect"]
    ul, ut, ur, ub = min(l, bl) - 6, min(t, bt) - 6, max(r, br) + 6, max(b, bb) + 6
    diff[max(0, int(ut * sy)) : min(h_px, int(ub * sy)), max(0, int(ul * sx)) : min(w_px, int(ur * sx))] = False
    assert int(diff.sum()) == 0


def test_centered_and_right_aligned_unequal_line_paragraphs_group_cleanly():
    center_x = 306.0
    right_x = 520.0
    c0 = "Short centered header line"
    c1 = "Wider centered middle line with additional details"
    c2 = "Closing centered summary"
    r0 = "First right line"
    r1 = "Much wider second right-aligned line here"
    r2 = "Right end"
    w = lambda s: len(s) * 5.5
    stream = (
        b"BT /F1 11 Tf\n"
        + f"1 0 0 1 {center_x - w(c0) / 2:.2f} 720 Tm ({c0}) Tj\n".encode()
        + f"1 0 0 1 {center_x - w(c1) / 2:.2f} 705 Tm ({c1}) Tj\n".encode()
        + f"1 0 0 1 {center_x - w(c2) / 2:.2f} 690 Tm ({c2}) Tj\n".encode()
        + f"1 0 0 1 {right_x - w(r0):.2f} 520 Tm ({r0}) Tj\n".encode()
        + f"1 0 0 1 {right_x - w(r1):.2f} 505 Tm ({r1}) Tj\n".encode()
        + f"1 0 0 1 {right_x - w(r2):.2f} 490 Tm ({r2}) Tj\n".encode()
        + b"ET\n"
    )
    src = _make_standard_pdf([stream])
    with pikepdf.open(BytesIO(src)) as pdf:
        m = inspect_page(pdf, 0)
    assert len(m.paragraphs) == 2
    assert m.paragraphs[0].alignment == "center"
    assert m.paragraphs[1].alignment == "right"

    out1, meta1 = replace_paragraph_bytes(
        src, 0, m.paragraphs[0].id, "Reflowed centered paragraph across lines cleanly."
    )
    assert meta1["alignment"] == "center"
    with pikepdf.open(BytesIO(out1)) as pdf1:
        m1 = inspect_page(pdf1, 0)
    right_para = next(p for p in m1.paragraphs if p.alignment == "right")
    out2, meta2 = replace_paragraph_bytes(
        out1, 0, right_para.id, "Updated right aligned figure note."
    )
    assert meta2["alignment"] == "right"
