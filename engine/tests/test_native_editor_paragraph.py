"""Phase 3 tests: paragraph detection, multi-column reflow, alignment, non-overlap, undo/redo, and financial schedules."""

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
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.native_editor.api import _canonical_preview_id, native_edit_apply, native_edit_inspect, native_edit_preview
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



@pytest.mark.parametrize(
    ("scope", "state", "matrix", "reason"),
    [
        ("q", "80 Tz", "1 0 0 1", "(Tz)"),
        ("q", "1 Tc", "1 0 0 1", "(Tc/Tw)"),
        ("q", "5 Tw", "1 0 0 1", "(Tc/Tw)"),
        ("q", "5 Ts", "1 0 0 1", "(Ts)"),
        ("q", "1 Tr", "1 0 0 1", "render mode Tr 1"),
        ("q", "2 Tr", "1 0 0 1", "render mode Tr 2"),
        ("q", "3 Tr", "1 0 0 1", "non-painted render mode Tr 3"),
        ("q", "4 Tr", "1 0 0 1", "render mode Tr 4"),
        ("q", "5 Tr", "1 0 0 1", "render mode Tr 5"),
        ("q", "6 Tr", "1 0 0 1", "render mode Tr 6"),
        ("q", "7 Tr", "1 0 0 1", "non-painted render mode Tr 7"),
        ("q", "", "1 0 .23 1", "glyph transform"),
        ("q", "", "1 .015 0 1", "glyph transform"),
        ("q", "", "1.12 0 0 1", "glyph transform"),
        ("q", "", "1 0 0 -1", "glyph transform"),
        ("q 1 0 .2 1 0 0 cm", "", "1 0 0 1", "glyph transform"),
    ],
)
def test_paragraph_refuses_styles_the_writer_cannot_preserve(tmp_path, scope, state, matrix, reason):
    src = _make_standard_pdf([
        f"{scope} BT /F1 11 Tf {state} {matrix} 72 700 Tm (Balance for 8,175.00) Tj ET Q "
        "q BT /F1 11 Tf 1 0 0 1 360 650 Tm (Other 8,175.00) Tj ET Q".encode()
    ])
    path = tmp_path / "source.pdf"
    path.write_bytes(src)
    digest = sha256(src).hexdigest()
    cmd = {"path": str(path), "expectedSha256": digest, "includePageImage": False}
    page = native_edit_inspect(cmd)["page"]
    run = next(run for run in page["runs"] if run["text"].startswith("Balance"))
    paragraph = next(para for para in page["paragraphs"] if para["text"].startswith("Balance"))
    assert run["editable"] is paragraph["editable"] is False
    assert reason in run["refusalReason"]
    assert reason in paragraph["refusalReason"]
    assert next(para for para in page["paragraphs"] if para["text"].startswith("Other"))["editable"]

    ops = [{"kind": "replace_paragraph", "paragraphId": paragraph["id"], "text": "Balance for 8,125.00"}]
    with pytest.raises(NativeEditRefusal) as rejected:
        native_edit_preview({**cmd, "operations": ops})
    assert rejected.value.code == "PARAGRAPH_UNEDITABLE"
    assert reason in str(rejected.value)
    output = tmp_path / "edited.pdf"
    with pytest.raises(NativeEditRefusal) as rejected:
        native_edit_apply({
            **cmd,
            "operations": ops,
            "previewId": _canonical_preview_id(digest, 0, ops),
            "output": str(output),
        })
    assert rejected.value.code == "PARAGRAPH_UNEDITABLE"
    assert reason in str(rejected.value)
    assert not output.exists()
    assert path.read_bytes() == src


def test_paragraph_refuses_when_only_one_run_has_custom_spacing():
    src = _make_standard_pdf([
        b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Balance for ) Tj 1 Tc (8,175.00) Tj ET "
        b"BT /F1 11 Tf 1 0 0 1 72 650 Tm (Inherited tracking) Tj ET "
        b"BT /F1 11 Tf 0 Tc 1 0 0 1 72 600 Tm (Default tracking) Tj ET"
    ])
    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    assert [run.editable for run in model.runs] == [True, False, False, True]
    paragraph = next(para for para in model.paragraphs if "Balance for 8,175.00" in para.text)
    assert not paragraph.editable
    assert "(Tc/Tw)" in paragraph.refusal_reason


def test_paragraph_refuses_when_appended_text_would_inherit_a_second_transform():
    src = _make_standard_pdf([b"1.25 0 0 1.25 0 0 cm BT /F1 11 Tf 1 0 0 1 72 540 Tm (Balance for 8,175.00) Tj ET"])
    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    run, = model.runs
    paragraph, = model.paragraphs
    assert not run.editable and not paragraph.editable
    assert "active page transform" in paragraph.refusal_reason
    with pytest.raises(NativeEditRefusal, match="active page transform"):
        replace_paragraph_bytes(src, 0, paragraph.id, "Balance for 8,125.00")


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("transform", ["ordinary", "scaled-text-matrix", "composed"])
def test_upright_paragraph_transform_preserves_untouched_glyphs(rotate, transform):
    a, b, c, d, x, y = {
        0: (1, 0, 0, 1, 72, 700),
        90: (0, 1, -1, 0, 92, 72),
        180: (-1, 0, 0, -1, 540, 92),
        270: (0, -1, 1, 0, 520, 720),
    }[rotate]
    factor = 1.0 if transform == "ordinary" else 1.25
    a, b, c, d = (component * factor for component in (a, b, c, d))
    if transform == "composed":
        # Opposite shear in cm and Tm cancels; check the effective glyph axes.
        graphics = f"{a} {b} {c + .25 * a} {d + .25 * b} {x} {y} cm"
        text_matrix = "1 0 -.25 1 0 0"
    else:
        graphics = ""
        text_matrix = f"{a} {b} {c} {d} {x} {y}"
    line = f"q {graphics} BT /F1 11 Tf 1 0 0 rg {text_matrix} Tm (Balance for 8,1{{digit}}5.00) Tj ET Q"
    src = _make_standard_pdf([line.format(digit="7").encode()], rotate=rotate)
    expected = _make_standard_pdf([line.format(digit="2").encode()], rotate=rotate)
    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
    paragraph, = model.paragraphs
    assert paragraph.editable
    assert paragraph.font_size_pt == pytest.approx(11 * factor)
    edited, _ = replace_paragraph_bytes(src, 0, paragraph.id, "Balance for 8,125.00")
    with pdfium.PdfDocument(edited) as actual_pdf, pdfium.PdfDocument(expected) as expected_pdf:
        actual_pixels = np.asarray(actual_pdf[0].render(scale=2).to_pil())
        expected_pixels = np.asarray(expected_pdf[0].render(scale=2).to_pil())
        np.testing.assert_array_equal(actual_pixels, expected_pixels)


def test_paragraph_reflow_does_not_reencode_untouched_reportlab_subset_text():
    font_path = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf"
    font_name = "NativeEditorReportLabSubset"
    pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
    buf = BytesIO()
    writer = canvas.Canvas(buf, pagesize=(612, 792))
    writer.setFont(font_name, 14)
    sibling_text = "Trial Balance Summary — Open Variance"
    writer.drawString(72, 700, sibling_text)
    writer.drawString(72, 610, "Facture ouverte")
    writer.save()
    source = buf.getvalue()

    with pikepdf.open(BytesIO(source)) as pdf:
        model = inspect_page(pdf, 0)
        target = next(p for p in model.paragraphs if p.text == "Facture ouverte")
        sibling = next(r for r in model.runs if r.text == sibling_text)
        assert target.primary_font_resource == sibling.font_resource
        font_key = Name("/" + sibling.font_resource)
        fonts = pdf.pages[0].Resources.Font
        resource_keys = set(fonts.keys())
        original_font = fonts[font_key]
        original_cmap = original_font.ToUnicode.read_bytes()
        original_program = original_font.FontDescriptor.FontFile2.read_bytes()

    edited, result = replace_paragraph_bytes(source, 0, target.id, "Facture payee")
    assert result["fontPlans"][sibling.font_resource]["tier"] == "exact-preservation"
    assert result["pixelReport"]["unauthorizedChangedPixels"] == 0
    with pikepdf.open(BytesIO(edited)) as pdf:
        model = inspect_page(pdf, 0)
        assert any(p.text == "Facture payee" for p in model.paragraphs)
        after_sibling = next(r for r in model.runs if r.text == sibling_text)
        assert after_sibling.glyphs == sibling.glyphs
        assert after_sibling.font_resource == sibling.font_resource
        fonts = pdf.pages[0].Resources.Font
        assert set(fonts.keys()) == resource_keys
        assert fonts[font_key].ToUnicode.read_bytes() == original_cmap
        assert fonts[font_key].FontDescriptor.FontFile2.read_bytes() == original_program

    # A missing glyph in the replacement still fails the font checks.
    with pytest.raises(NativeEditRefusal) as refusal:
        replace_paragraph_bytes(source, 0, target.id, "Facture 🦉")
    assert refusal.value.code == "FONT_GLYPH_UNAVAILABLE"
    assert refusal.value.details["missingChars"] == ["🦉"]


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
    from reportlab.pdfbase import pdfmetrics
    w = lambda s: pdfmetrics.stringWidth(s, "Helvetica", 11)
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


def test_numeric_column_stays_unmerged_enclosing_box_ignored_and_shared_stream_isolated():
    # Page 0 & Page 1 share the same indirect /Contents stream; page 0 also has a border rectangle enclosing narrative
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    shared_stream = pdf.make_stream(
        b"0.95 0.95 0.95 rg 42 660 220 80 re f\n"
        b"0 0 0 rg BT /F1 11 Tf 1 0 0 1 54 710 Tm (Narrative inside box note) Tj\n"
        b"1 0 0 1 480 710 Tm (1,250.00) Tj\n"
        b"1 0 0 1 486 694 Tm (250.00) Tj\n"
        b"1 0 0 1 480 678 Tm (8,175.00) Tj ET\n"
    )
    for _ in range(2):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.Resources = Dictionary(Font=Dictionary(F1=font))
        pg.Contents = shared_stream
    buf = BytesIO()
    pdf.save(buf)
    src = buf.getvalue()

    with pikepdf.open(BytesIO(src)) as p:
        m0 = inspect_page(p, 0)
    # Right-aligned numeric figures MUST remain 3 separate single-line rows (never merged!)
    num_paras = [pr for pr in m0.paragraphs if pr.bbox_visual.left > 400]
    assert len(num_paras) == 3

    box_para = next(pr for pr in m0.paragraphs if "Narrative inside box" in pr.text)
    out, _ = replace_paragraph_bytes(src, 0, box_para.id, "Updated note inside box")
    # Page 1 must remain completely untouched despite original shared /Contents stream!
    with pikepdf.open(BytesIO(out)) as p_after:
        m_p0 = inspect_page(p_after, 0)
        m_p1 = inspect_page(p_after, 1)
        assert any("Updated note inside box" in pr.text for pr in m_p0.paragraphs)
        assert any("Narrative inside box" in pr.text for pr in m_p1.paragraphs)


def _page_gs_names(pdf_bytes: bytes, page_index: int = 0) -> list[str]:
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        contents = pdf.pages[page_index].obj.get(Name("/Contents"))
        streams = list(contents) if isinstance(contents, Array) else [contents]
        used: list[str] = []
        for s in streams:
            for args, op in pikepdf.parse_content_stream(s):
                if str(op) == "gs" and args:
                    used.append(str(args[0]).lstrip("/"))
        return used


def test_extgstate_never_reuses_blend_mode_or_extra_properties_but_reuses_safe_opacity_only():
    # Case 1: Only same-opacity states with extra properties (BM, SMask, Font) exist -> must create fresh safe state.
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    pg.Resources = Dictionary(
        Font=Dictionary(F1=f1),
        ExtGState=Dictionary(
            GS_BLEND=Dictionary(Type=Name("/ExtGState"), ca=1.0, CA=1.0, BM=Name("/Multiply")),
            GS_SMASK=Dictionary(Type=Name("/ExtGState"), ca=1.0, CA=1.0, SMask=Name("/None")),
            GS_FONT=Dictionary(Type=Name("/ExtGState"), ca=1.0, CA=1.0, Font=Array([f1, 14])),
        ),
    )
    pg.Contents = pdf.make_stream(b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Original blend guard sentence.) Tj ET")
    buf = BytesIO()
    pdf.save(buf)
    src_unsafe_only = buf.getvalue()

    with pikepdf.open(BytesIO(src_unsafe_only)) as p:
        m = inspect_page(p, 0)
    out_unsafe, meta_unsafe = replace_paragraph_bytes(
        src_unsafe_only, 0, m.paragraphs[0].id, "Edited blend guard sentence."
    )
    assert meta_unsafe["lineCountAfter"] == 1
    assert meta_unsafe["pixelReport"]["unauthorizedChangedPixels"] == 0
    used_unsafe = _page_gs_names(out_unsafe, 0)
    assert used_unsafe, "Expected edited text to emit a graphics state operator"
    assert "GS_BLEND" not in used_unsafe
    assert "GS_SMASK" not in used_unsafe
    assert "GS_FONT" not in used_unsafe
    with pikepdf.open(BytesIO(out_unsafe)) as p_out:
        ext = p_out.pages[0].obj[Name("/Resources")][Name("/ExtGState")]
        chosen_gs = ext[Name("/" + used_unsafe[-1])]
        assert {str(k) for k in chosen_gs.keys()} <= {"/Type", "/ca", "/CA"}
        assert float(chosen_gs[Name("/ca")]) == pytest.approx(1.0)
        assert float(chosen_gs[Name("/CA")]) == pytest.approx(1.0)
        assert ext[Name("/GS_BLEND")][Name("/BM")] == Name("/Multiply")

    # Case 2: Unsafe blend-mode state appears alongside a safe opacity-only state -> must reuse safe state only.
    pdf2 = pikepdf.Pdf.new()
    pg2 = pdf2.add_blank_page(page_size=(612, 792))
    f2 = pdf2.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    pg2.Resources = Dictionary(
        Font=Dictionary(F1=f2),
        ExtGState=Dictionary(
            GS_BLEND=Dictionary(Type=Name("/ExtGState"), ca=1.0, CA=1.0, BM=Name("/Multiply")),
            GS_SAFE=Dictionary(Type=Name("/ExtGState"), ca=1.0, CA=1.0),
        ),
    )
    pg2.Contents = pdf2.make_stream(b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Original safe reuse sentence.) Tj ET")
    buf2 = BytesIO()
    pdf2.save(buf2)
    src_with_safe = buf2.getvalue()

    with pikepdf.open(BytesIO(src_with_safe)) as p2:
        m2 = inspect_page(p2, 0)
    out_safe, meta_safe = replace_paragraph_bytes(
        src_with_safe, 0, m2.paragraphs[0].id, "Edited safe reuse sentence."
    )
    assert meta_safe["lineCountAfter"] == 1
    assert meta_safe["pixelReport"]["unauthorizedChangedPixels"] == 0
    used_safe = _page_gs_names(out_safe, 0)
    assert "GS_SAFE" in used_safe
    assert "GS_BLEND" not in used_safe
    with pikepdf.open(BytesIO(out_safe)) as p_out2:
        ext2 = p_out2.pages[0].obj[Name("/Resources")][Name("/ExtGState")]
        assert Name("/GS_NE1") not in ext2


def test_enclosing_shaded_card_and_table_cell_allow_inside_and_refuse_crossing(tmp_path: Path):
    from workpaper_engine.native_editor.api import native_edit_preview

    pdf = pikepdf.Pdf.new()
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))

    # Page 0: shaded card [42..262, visual 52..132] and stroked table cell [320..520, visual 52..132]
    pg0 = pdf.add_blank_page(page_size=(612, 792))
    pg0.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg0.Contents = pdf.make_stream(
        b"0.93 0.95 0.98 rg 42 660 220 80 re f\n"
        b"0 0 0 RG 1 w 320 660 200 80 re S\n"
        b"0 0 0 rg BT /F1 11 Tf\n"
        b"1 0 0 1 54 716 Tm (Shaded card narrative.) Tj\n"
        b"1 0 0 1 332 716 Tm (Table cell narrative.) Tj\n"
        b"ET\n"
    )
    # Page 1: unrelated page that must remain untouched
    pg1 = pdf.add_blank_page(page_size=(612, 792))
    pg1.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg1.Contents = pdf.make_stream(b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Unrelated page two text.) Tj ET")

    src_path = tmp_path / "enclosed_source.pdf"
    pdf.save(src_path)
    src_bytes = src_path.read_bytes()

    with pikepdf.open(BytesIO(src_bytes)) as p:
        m0 = inspect_page(p, 0)
    card_para = next(pr for pr in m0.paragraphs if "Shaded card" in pr.text)
    cell_para = next(pr for pr in m0.paragraphs if "Table cell" in pr.text)

    # 1. Short edits that stay inside each enclosure succeed cleanly
    out_card, meta_card = replace_paragraph_bytes(
        src_bytes, 0, card_para.id, "Short card note inside box.", allow_expand_into_clear_space=True
    )
    assert meta_card["pixelReport"]["unauthorizedChangedPixels"] == 0
    cl, ct, cr, cb = meta_card["afterRect"]
    assert cl >= 42.0 and ct >= 52.0 and cr <= 262.0 and cb <= 132.0
    with pikepdf.open(BytesIO(out_card)) as p_after:
        assert "Short card note inside box." in inspect_page(p_after, 0).paragraphs[0].text.replace("\n", " ")
        assert "Unrelated page two text." in inspect_page(p_after, 1).paragraphs[0].text

    out_cell, meta_cell = replace_paragraph_bytes(
        src_bytes, 0, cell_para.id, "Short cell note inside.", allow_expand_into_clear_space=True
    )
    assert meta_cell["pixelReport"]["unauthorizedChangedPixels"] == 0
    tl, tt, tr, tb = meta_cell["afterRect"]
    assert tl >= 320.0 and tt >= 52.0 and tr <= 520.0 and tb <= 132.0

    # 2. Longer edits that extend beyond either enclosure MUST be refused before writing a copy
    long_overflow = " ".join(["Overflowing"] * 28)
    with pytest.raises(NativeEditRefusal) as exc_card:
        replace_paragraph_bytes(src_bytes, 0, card_para.id, long_overflow, allow_expand_into_clear_space=True)
    assert exc_card.value.code == "PARAGRAPH_COLLISION"
    assert exc_card.value.details["overflowWarning"]["reason"] == "enclosure-overflow"

    with pytest.raises(NativeEditRefusal) as exc_cell:
        replace_paragraph_bytes(src_bytes, 0, cell_para.id, long_overflow, allow_expand_into_clear_space=True)
    assert exc_cell.value.code == "PARAGRAPH_COLLISION"
    assert exc_cell.value.details["overflowWarning"]["reason"] == "enclosure-overflow"

    # API preview also refuses before any copy can be written, leaving source bytes identical
    with pytest.raises(NativeEditRefusal) as exc_api:
        native_edit_preview({
            "path": str(src_path),
            "pageIndex": 0,
            "operations": [
                {
                    "kind": "replace_paragraph",
                    "paragraphId": card_para.id,
                    "text": long_overflow,
                    "allowExpandIntoClearSpace": True,
                }
            ],
        })
    assert exc_api.value.code == "PARAGRAPH_COLLISION"
    assert src_path.read_bytes() == src_bytes


def test_alignment_only_change_preserves_wording_and_updates_placement(tmp_path: Path):
    from workpaper_engine.native_editor.api import native_edit_apply, native_edit_preview

    pdf = pikepdf.Pdf.new()
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    pg0 = pdf.add_blank_page(page_size=(612, 792))
    pg0.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg0.Contents = pdf.make_stream(
        b"BT /F1 11 Tf\n"
        b"1 0 0 1 72 700 Tm (Longer first line establishing column width.) Tj\n"
        b"1 0 0 1 72 685 Tm (Short line.) Tj\n"
        b"1 0 0 1 72 600 Tm (Neighboring paragraph stays untouched.) Tj\n"
        b"ET\n"
    )
    pg1 = pdf.add_blank_page(page_size=(612, 792))
    pg1.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg1.Contents = pdf.make_stream(b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Unrelated page two anchor.) Tj ET")

    src_path = tmp_path / "align_two_line_source.pdf"
    pdf.save(src_path)
    src = src_path.read_bytes()

    with pikepdf.open(BytesIO(src)) as p:
        m = inspect_page(p, 0)
    assert len(m.paragraphs) == 2
    para = m.paragraphs[0]
    neighbor = m.paragraphs[1]
    assert para.alignment == "left"
    orig_line2_left = para.lines[1].left_x

    # Change alignment to right while keeping exact same wording and line breaks (preview + save copy)
    right_op = {"kind": "replace_paragraph", "paragraphId": para.id, "text": para.text, "alignment": "right"}
    prev_right = native_edit_preview({"path": str(src_path), "pageIndex": 0, "operations": [right_op]})
    assert prev_right["results"][0]["alignment"] == "right"
    assert prev_right["results"][0]["pixelReport"]["unauthorizedChangedPixels"] == 0
    out_right_path = tmp_path / "align_two_line_right.pdf"
    native_edit_apply({
        "path": str(src_path),
        "output": str(out_right_path),
        "expectedSha256": prev_right["sha256"],
        "expectedEditedSha256": prev_right["editedSha256"],
        "pageIndex": 0,
        "previewId": prev_right["previewId"],
        "operations": [right_op],
    })
    assert src_path.read_bytes() == src
    with pikepdf.open(out_right_path) as p_r:
        mr = inspect_page(p_r, 0)
        mr1 = inspect_page(p_r, 1)
    pr = mr.paragraphs[0]
    assert pr.text == para.text
    assert pr.lines[1].left_x > orig_line2_left + 40.0
    assert abs(pr.lines[1].right_x - pr.lines[0].right_x) <= 2.0
    assert mr.paragraphs[1].text == neighbor.text
    assert mr.paragraphs[1].bbox_visual.to_list() == neighbor.bbox_visual.to_list()
    assert mr1.paragraphs[0].text == "Unrelated page two anchor."

    # Change alignment to center while keeping exact same wording and line breaks (preview + save copy)
    center_op = {"kind": "replace_paragraph", "paragraphId": para.id, "text": para.text, "alignment": "center"}
    prev_center = native_edit_preview({"path": str(src_path), "pageIndex": 0, "operations": [center_op]})
    assert prev_center["results"][0]["alignment"] == "center"
    assert prev_center["results"][0]["pixelReport"]["unauthorizedChangedPixels"] == 0
    out_center_path = tmp_path / "align_two_line_center.pdf"
    native_edit_apply({
        "path": str(src_path),
        "output": str(out_center_path),
        "expectedSha256": prev_center["sha256"],
        "expectedEditedSha256": prev_center["editedSha256"],
        "pageIndex": 0,
        "previewId": prev_center["previewId"],
        "operations": [center_op],
    })
    assert src_path.read_bytes() == src
    with pikepdf.open(out_center_path) as p_c:
        mc = inspect_page(p_c, 0)
        mc1 = inspect_page(p_c, 1)
    pc = mc.paragraphs[0]
    assert pc.text == para.text
    c0 = (pc.lines[0].left_x + pc.lines[0].right_x) / 2.0
    c1 = (pc.lines[1].left_x + pc.lines[1].right_x) / 2.0
    assert abs(c1 - c0) <= 2.0
    assert pc.lines[1].left_x > orig_line2_left + 20.0
    assert mc.paragraphs[1].text == neighbor.text
    assert mc.paragraphs[1].bbox_visual.to_list() == neighbor.bbox_visual.to_list()
    assert mc1.paragraphs[0].text == "Unrelated page two anchor."

    # True vertical overflow with extra line still refuses cleanly
    overflow_op = {
        "kind": "replace_paragraph",
        "paragraphId": para.id,
        "text": para.text + "\nExtra third line.",
        "alignment": "right",
    }
    with pytest.raises(NativeEditRefusal) as exc_ov:
        native_edit_preview({"path": str(src_path), "pageIndex": 0, "operations": [overflow_op]})
    assert exc_ov.value.code == "PARAGRAPH_OVERFLOW"
    assert exc_ov.value.details["overflowWarning"]["reason"] == "vertical-overflow"
