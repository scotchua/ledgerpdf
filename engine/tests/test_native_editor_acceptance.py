"""Acceptance tests proving ED-1..ED-3 and ED-5..ED-8 on synthetic PDFs and real binders."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, String
from PIL import Image
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import session_store
from workpaper_engine.binder import export_binder
from workpaper_engine.native_editor.api import (
    native_edit_apply,
    native_edit_inspect,
    native_edit_preview,
)
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.fonts import (
    _bundled_font_paths,
    inspect_font_capabilities,
)
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.object_editor import (
    insert_image_bytes,
    insert_vector_bytes,
)
from workpaper_engine.native_editor.paragraph_editor import replace_paragraph_bytes
from workpaper_engine.native_editor.textbox_editor import insert_text_box_bytes


def _pdfium_text(pdf_bytes: bytes, page_index: int = 0) -> str:
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        tp = doc[page_index].get_textpage()
        try:
            return tp.get_text_range()
        finally:
            tp.close()
    finally:
        doc.close()


def _poppler_text(pdf_bytes: bytes, tmp_path: Path, name: str, page_number: int = 1) -> str:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    pdf_path = tmp_path / name
    pdf_path.write_bytes(pdf_bytes)
    return subprocess.run(
        ["pdftotext", "-f", str(page_number), "-l", str(page_number), "-enc", "UTF-8", str(pdf_path), "-"],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout


def _pdfium_rgb(pdf_bytes: bytes, page_index: int = 0, scale: float = 1.5) -> np.ndarray:
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        return np.asarray(doc[page_index].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
    finally:
        doc.close()


def _poppler_rgb(pdf_bytes: bytes, tmp_path: Path, name: str, page_number: int = 1, dpi: int = 108) -> np.ndarray:
    if not shutil.which("pdftoppm"):
        pytest.skip("pdftoppm not installed")
    pdf_path = tmp_path / f"{name}.pdf"
    pdf_path.write_bytes(pdf_bytes)
    out_prefix = tmp_path / name
    subprocess.run(
        ["pdftoppm", "-r", str(dpi), "-f", str(page_number), "-l", str(page_number), "-png", "-singlefile", str(pdf_path), str(out_prefix)],
        check=True,
    )
    return np.asarray(Image.open(tmp_path / f"{name}.png").convert("RGB"), dtype=np.int16)


def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def _make_signed_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "signed.pdf"
    raw = tmp_path / "raw.pdf"
    c = Canvas(str(raw), pagesize=(612, 792), invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(72, 700, "Signed agreement text.")
    c.save()
    with pikepdf.open(raw) as pdf:
        sig = pdf.make_indirect(Dictionary(
            Type=Name("/Sig"),
            Filter=Name("/Adobe.PPKLite"),
            SubFilter=Name("/adbe.pkcs7.detached"),
            ByteRange=Array([0, 10, 20, 30]),
            Contents=String(b"\x00" * 16),
        ))
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=sig)
        pdf.save(path)
    return path


def _make_encrypted_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "encrypted.pdf"
    raw = tmp_path / "enc_raw.pdf"
    c = Canvas(str(raw), pagesize=(612, 792), invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(72, 700, "Encrypted memo.")
    c.save()
    with pikepdf.open(raw) as pdf:
        pdf.save(path, encryption=pikepdf.Encryption(owner="owner-pw", user="user-pw", R=4))
    return path


# ---------------------------------------------------------------- ED-1 (EDIT-05)
def test_ed1_multiline_paragraph_reflow_dual_reader_and_isolated_neighbors(tmp_path: Path):
    src_path = tmp_path / "two_col_schedule.pdf"
    c = Canvas(str(src_path), pagesize=(612, 792), invariant=1)
    c.setFont("Helvetica", 10)
    # Left column narrative paragraph (3 lines, ~190pt wide)
    c.drawString(48, 700, "The management team completed")
    c.drawString(48, 686, "its preliminary review of cash")
    c.drawString(48, 672, "balances for the fiscal year.")
    # Right column financial schedule (must remain untouched)
    c.drawString(330, 700, "Cash - Operating")
    c.drawString(480, 700, "$8,175.00")
    c.drawString(330, 686, "Cash - Reserve")
    c.drawString(480, 686, "$8,175.00")
    c.drawString(330, 672, "Unresolved Var.")
    c.drawString(480, 672, "$250.00")
    c.showPage()
    # Second page (must remain completely identical)
    c.setFont("Helvetica", 10)
    c.drawString(72, 700, "Page two reference note: $12,345.67")
    c.save()

    src_bytes = src_path.read_bytes()
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, 0)
    left_para = next(p for p in model.paragraphs if "management team" in p.text)
    orig_font = left_para.primary_font_base
    orig_size = left_para.font_size_pt
    orig_leading = left_para.leading_pt

    new_text = "The audit committee completed its detailed review of cash reserves."
    edited_bytes, meta = replace_paragraph_bytes(
        src_bytes, 0, left_para.id, new_text, allow_expand_into_clear_space=True
    )
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0
    assert meta["leadingPt"] == pytest.approx(orig_leading, abs=0.5)

    with pikepdf.open(BytesIO(edited_bytes)) as pdf_after:
        after_model = inspect_page(pdf_after, 0)
    after_left = [p for p in after_model.paragraphs if "audit committee" in p.text]
    assert len(after_left) == 1
    assert after_left[0].font_size_pt == pytest.approx(orig_size, abs=0.5)
    assert len(after_left[0].lines) >= 2  # rewrapped inside its column
    assert orig_font.split("+")[-1].lower()[:5] in after_left[0].primary_font_base.lower() or "liberation" in after_left[0].primary_font_base.lower()

    # Dual independent readers agree on page 0 text and untouched figures
    t_pdfium = _norm_ws(_pdfium_text(edited_bytes, 0))
    t_poppler = _norm_ws(_poppler_text(edited_bytes, tmp_path, "ed1_out.pdf", 1))
    for expected in ("audit committee", "detailed review", "cash reserves", "$8,175.00", "$250.00"):
        assert expected in t_pdfium
        assert expected in t_poppler
    assert "management team" not in t_pdfium
    assert "management team" not in t_poppler

    # Right column pixels unchanged in BOTH PDFium and Poppler
    b_p0, a_p0 = _pdfium_rgb(src_bytes, 0), _pdfium_rgb(edited_bytes, 0)
    w = b_p0.shape[1]
    right_start = int(w * 0.52)
    assert np.array_equal(b_p0[:, right_start:], a_p0[:, right_start:])
    bp_p0 = _poppler_rgb(src_bytes, tmp_path, "ed1_before_p0", 1)
    ap_p0 = _poppler_rgb(edited_bytes, tmp_path, "ed1_after_p0", 1)
    assert np.array_equal(bp_p0[:, int(bp_p0.shape[1] * 0.52):], ap_p0[:, int(ap_p0.shape[1] * 0.52):])

    # Page 2 completely identical (pixels and text)
    assert np.array_equal(_pdfium_rgb(src_bytes, 1), _pdfium_rgb(edited_bytes, 1))
    assert _norm_ws(_pdfium_text(edited_bytes, 1)) == _norm_ws(_poppler_text(edited_bytes, tmp_path, "ed1_p2.pdf", 2))
    assert "$12,345.67" in _pdfium_text(edited_bytes, 1)


def test_ed1_rewrapped_paragraph_draws_identically_in_pdfium_and_poppler(tmp_path: Path):
    """The rewrapped lines themselves match a page drawn independently at the original size and leading."""
    face_path = next(p for _kind, p in _bundled_font_paths() if p.name == "LiberationSans-Regular.ttf")
    font_name, size, leading, left, top = "Ed1ReflowFace", 12, 16, 48, 700
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(face_path)))

    def draw(lines: list[str]) -> bytes:
        buf = BytesIO()
        c = Canvas(buf, pagesize=(612, 792), invariant=1)
        c.setFont(font_name, size)
        for i, line in enumerate(lines):
            c.drawString(left, top - i * leading, line)
        c.drawString(330, top, "Cash - Operating $8,175.00")
        c.save()
        return buf.getvalue()

    original = [
        "The management team completed",
        "its preliminary review of cash",
        "balances for the fiscal year.",
    ]
    column = max(pdfmetrics.stringWidth(line, font_name, size) for line in original)
    src_bytes = draw(original)
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        para = next(p for p in inspect_page(pdf, 0).paragraphs if "management team" in p.text)

    new_text = "The audit committee completed its detailed review of cash reserves and all related bank accounts."
    edited_bytes, _meta = replace_paragraph_bytes(
        src_bytes, 0, para.id, new_text, allow_expand_into_clear_space=True
    )

    # Wrap the same words here, without the editor, to say where the lines should fall.
    expected: list[str] = []
    for word in new_text.split():
        joined = f"{expected[-1]} {word}" if expected else word
        if expected and pdfmetrics.stringWidth(joined, font_name, size) <= column + 0.01:
            expected[-1] = joined
        elif expected:
            expected.append(word)
        else:
            expected = [word]
    assert len(expected) >= 3
    reference_bytes = draw(expected)

    assert np.array_equal(_pdfium_rgb(edited_bytes, scale=2.0), _pdfium_rgb(reference_bytes, scale=2.0))
    for dpi in (72, 144, 288):
        assert np.array_equal(
            _poppler_rgb(edited_bytes, tmp_path, f"reflow_edit_{dpi}", dpi=dpi),
            _poppler_rgb(reference_bytes, tmp_path, f"reflow_ref_{dpi}", dpi=dpi),
        ), f"Poppler draws the rewrapped paragraph differently at {dpi} dpi"


# ---------------------------------------------------------------- ED-2 (EDIT-06)
@pytest.mark.parametrize(
    ("rotate", "crop_offset", "user_unit"),
    [
        (0, (0, 0), 1.0),
        (90, (0, 0), 1.0),
        (180, (0, 0), 1.0),
        (270, (0, 0), 1.0),
        (0, (50, 60), 1.0),
        (90, (40, 30), 1.0),
        (0, (50, 60), 2.0),
        (0, (50, 60), 0.5),
        (90, (40, 30), 2.0),
    ],
)
def test_ed2_textbox_dual_readers_across_rotation_crop_and_user_unit(
    tmp_path: Path, rotate: int, crop_offset: tuple[int, int], user_unit: float
):
    pdf = pikepdf.Pdf.new()
    uw, uh = (600 / user_unit, 800 / user_unit) if rotate in (0, 180) else (800 / user_unit, 600 / user_unit)
    ox, oy = crop_offset
    pdf.add_blank_page(page_size=(ox + uw + 20, oy + uh + 20))
    page = pdf.pages[0].obj
    page.CropBox = [ox, oy, ox + uw, oy + uh]
    page.UserUnit = user_unit
    if rotate:
        page.Rotate = rotate
    buf = BytesIO()
    pdf.save(buf)
    src = buf.getvalue()

    out, meta = insert_text_box_bytes(
        src,
        0,
        {
            "text": "Verified Box Text 18pt",
            "bbox": [72, 72, 380, 150],
            "fontFamily": "Liberation Sans",
            "fontSizePt": 18,
            "colorRgb": [0.1, 0.2, 0.65],
        },
    )
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0
    assert "LiberationSans" in meta["fontBase"]
    assert meta["bbox"] == [72.0, 72.0, 380.0, 150.0]

    # Independent readers agree on extracted text
    assert "Verified Box Text 18pt" in _norm_ws(_pdfium_text(out, 0))
    assert "Verified Box Text 18pt" in _norm_ws(_poppler_text(out, tmp_path, f"ed2_{rotate}_{ox}_{user_unit}.pdf", 1))


# ---------------------------------------------------------------- ED-3 (EDIT-07)
def test_ed3_documents_exact_bundled_fonts_and_refuses_unknown_subset(tmp_path: Path):
    bundled_names = sorted(p.name for _kind, p in _bundled_font_paths())
    assert "LiberationSans-Regular.ttf" in bundled_names
    assert "LiberationSans-Bold.ttf" in bundled_names
    assert "LiberationSans-Italic.ttf" in bundled_names
    assert "LiberationSans-BoldItalic.ttf" in bundled_names
    assert "Vera.ttf" in bundled_names

    # Unmatched font subset (no matching local reference TTF) must be refused plainly
    pdf_path = tmp_path / "unmatched_font.pdf"
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(Dictionary(
        Type=Name("/Font"),
        Subtype=Name("/Type1"),
        BaseFont=Name("/ABCDEF+ProprietaryWorkpaperFont"),
    ))
    pg = pdf.add_blank_page(page_size=(612, 792))
    pg.Resources = Dictionary(Font=Dictionary(F1=font))
    pg.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td (ABC) Tj ET")
    pdf.save(pdf_path)

    with pikepdf.open(pdf_path) as p:
        caps = inspect_font_capabilities(p, 0)
        assert len(caps) == 1
        assert caps[0]["capability"] == "substitution-required"
        assert caps[0]["referenceMatch"] is None
        para = inspect_page(p, 0).paragraphs[0]

    with pytest.raises(NativeEditRefusal) as exc:
        replace_paragraph_bytes(pdf_path.read_bytes(), 0, para.id, "XYZ €")
    assert exc.value.code in (
        "PARAGRAPH_UNEDITABLE",
        "FONT_GLYPH_UNAVAILABLE",
        "FONT_EXTENSION_UNAVAILABLE",
        "FONT_SUBSTITUTION_REQUIRED",
    )
    assert "ProprietaryWorkpaperFont" in exc.value.message


# ---------------------------------------------------------------- ED-5 (EDIT-09)
def test_ed5_insert_image_and_vector_share_same_refusals(tmp_path: Path):
    signed_bytes = _make_signed_pdf(tmp_path).read_bytes()
    encrypted_bytes = _make_encrypted_pdf(tmp_path).read_bytes()

    im = Image.new("RGBA", (40, 40), (30, 100, 180, 200))
    ibuf = BytesIO()
    im.save(ibuf, format="PNG")
    png_bytes = ibuf.getvalue()

    plain_pdf = pikepdf.Pdf.new()
    plain_pdf.add_blank_page(page_size=(400, 400))
    pbuf = BytesIO()
    plain_pdf.save(pbuf)
    plain_bytes = pbuf.getvalue()

    # Signed PDF refused for both image and vector insert
    with pytest.raises(NativeEditRefusal) as exc_s_im:
        insert_image_bytes(signed_bytes, 0, png_bytes, {"xPt": 40, "yPt": 40, "widthPt": 60})
    assert exc_s_im.value.code == "UNSUPPORTED_SIGNED"
    with pytest.raises(NativeEditRefusal) as exc_s_vec:
        insert_vector_bytes(signed_bytes, 0, {"shape": "rectangle", "bbox": [40, 40, 120, 100], "strokeRgb": [0, 0, 0]})
    assert exc_s_vec.value.code == "UNSUPPORTED_SIGNED"

    # Encrypted PDF refused for both
    with pytest.raises(pikepdf.PasswordError):
        insert_image_bytes(encrypted_bytes, 0, png_bytes, {"xPt": 40, "yPt": 40, "widthPt": 60})
    with pytest.raises(pikepdf.PasswordError):
        insert_vector_bytes(encrypted_bytes, 0, {"shape": "rectangle", "bbox": [40, 40, 120, 100]})

    # Out-of-bounds refused for both image and vector
    with pytest.raises(NativeEditRefusal) as exc_oob_im:
        insert_image_bytes(plain_bytes, 0, png_bytes, {"xPt": 380, "yPt": 40, "widthPt": 60})
    assert exc_oob_im.value.code == "OUT_OF_PAGE_BOUNDS"
    with pytest.raises(NativeEditRefusal) as exc_oob_vec:
        insert_vector_bytes(plain_bytes, 0, {"shape": "rectangle", "bbox": [380, 40, 450, 100]})
    assert exc_oob_vec.value.code == "OUT_OF_PAGE_BOUNDS"

    # Corrupt image refused
    with pytest.raises(NativeEditRefusal):
        insert_image_bytes(plain_bytes, 0, b"not-an-image", {"xPt": 40, "yPt": 40, "widthPt": 60})

    # Valid vector & image insert produce separate bytes & overlap refusal
    with_vec, _ = insert_vector_bytes(
        plain_bytes, 0, {"shape": "rectangle", "bbox": [40, 40, 140, 120], "strokeRgb": [0.1, 0.2, 0.6]}
    )
    assert with_vec != plain_bytes
    with pytest.raises(NativeEditRefusal) as exc_ov:
        insert_image_bytes(with_vec, 0, png_bytes, {"xPt": 50, "yPt": 50, "widthPt": 60}, refuse_overlap=True)
    assert exc_ov.value.code == "OBJECT_OVERLAP_REFUSED"
    with pytest.raises(NativeEditRefusal) as exc_ov_vec:
        insert_vector_bytes(with_vec, 0, {"shape": "rectangle", "bbox": [50, 50, 110, 110]}, refuse_overlap=True)
    assert exc_ov_vec.value.code == "OBJECT_OVERLAP_REFUSED"


# ---------------------------------------------------------------- ED-6 & ED-7
def test_ed6_ed7_immutable_source_no_overwrite_signed_and_changed_source(tmp_path: Path):
    src = tmp_path / "src.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(72, 700, "Source paragraph text.")
    c.save()
    orig_bytes = src.read_bytes()
    orig_sha = sha256(orig_bytes).hexdigest()

    insp = native_edit_inspect({"path": str(src), "pageIndex": 0})
    para = insp["page"]["paragraphs"][0]
    op = {"kind": "replace_paragraph", "paragraphId": para["id"], "text": "Edited paragraph text."}
    prev = native_edit_preview({"path": str(src), "pageIndex": 0, "expectedSha256": orig_sha, "operations": [op]})
    assert src.read_bytes() == orig_bytes

    # Overwriting source refused
    with pytest.raises(NativeEditRefusal) as exc_ow:
        native_edit_apply({
            "path": str(src),
            "output": str(src),
            "pageIndex": 0,
            "expectedSha256": orig_sha,
            "previewId": prev["previewId"],
            "operations": [op],
            "actor": "user",
        })
    assert exc_ow.value.code == "OVERWRITE_REFUSED"

    # Existing destination refused without partial change
    existing = tmp_path / "existing.pdf"
    existing.write_bytes(b"keep-me")
    with pytest.raises(FileExistsError):
        native_edit_apply({
            "path": str(src),
            "output": str(existing),
            "pageIndex": 0,
            "expectedSha256": orig_sha,
            "previewId": prev["previewId"],
            "operations": [op],
            "actor": "user",
        })
    assert existing.read_bytes() == b"keep-me"

    # Valid output matches preview digest and leaves source untouched
    out = tmp_path / "edited.pdf"
    res = native_edit_apply({
        "path": str(src),
        "output": str(out),
        "pageIndex": 0,
        "expectedSha256": orig_sha,
        "previewId": prev["previewId"],
        "operations": [op],
        "actor": "user",
    })
    assert src.read_bytes() == orig_bytes
    assert res["editedSha256"] == prev["editedSha256"]
    assert res["outputSha256"] == sha256(out.read_bytes()).hexdigest()

    # Changed source after preview refused with no output created
    src.write_bytes(orig_bytes + b"\n% modified\n")
    out2 = tmp_path / "should_not_exist.pdf"
    with pytest.raises(NativeEditRefusal) as exc_chg:
        native_edit_apply({
            "path": str(src),
            "output": str(out2),
            "pageIndex": 0,
            "expectedSha256": orig_sha,
            "previewId": prev["previewId"],
            "operations": [op],
            "actor": "user",
        })
    assert exc_chg.value.code == "SOURCE_CHANGED"
    assert not out2.exists()

    # Signed PDF refused
    signed = _make_signed_pdf(tmp_path)
    with pytest.raises(NativeEditRefusal) as exc_sig:
        native_edit_inspect({"path": str(signed), "pageIndex": 0})
    assert exc_sig.value.code == "UNSUPPORTED_SIGNED"


# ---------------------------------------------------------------- ED-8
@pytest.mark.parametrize("rotate", [0, 90])
def test_ed8_real_binder_with_ticks_tape_note_survives_edit_clean_copy_and_reopen(tmp_path: Path, rotate: int):
    src = tmp_path / f"src_{rotate}.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(72, 700, "Original narrative paragraph awaiting revision.")
    c.drawString(72, 684, "Second line of the narrative paragraph here.")
    c.drawString(72, 620, "Cash balance total: $8,175.00")
    c.save()

    binder_pdf = tmp_path / f"binder_{rotate}.pdf"
    annotations = [
        {"kind": "tick", "page": "pg_1", "nx": 0.72, "ny": 0.22, "color": "green", "label": "PY"},
        {"kind": "note", "page": "pg_1", "nx": 0.65, "ny": 0.35, "color": "amber", "label": "Check cutoff date"},
        {
            "kind": "tape",
            "page": "pg_1",
            "nx": 0.55,
            "ny": 0.55,
            "lines": ["Cash tie-out", "  8,175.00 +", "  8,175.00 T"],
            "tape": {
                "id": "tp_1",
                "title": "Cash tie-out",
                "entries": [
                    {
                        "op": "+",
                        "value": 8175.0,
                        "label": "Cash balance",
                        "source": {"page": "pg_1", "rect": [0.11, 0.20, 0.45, 0.23], "text": "$8,175.00"},
                    }
                ],
            },
        },
    ]
    session = {
        "formatVersion": 2,
        "title": "ED-8 Test Binder",
        "sources": [{"id": "s1", "name": src.name, "pages": 1}],
        "pages": [{"id": "pg_1", "source": "s1", "index": 0, "rotate": rotate}],
        "marks": [
            {"id": "mk_1", "page": "pg_1", "kind": "tick", "nx": 0.72, "ny": 0.22, "color": "green", "label": "PY"},
            {"id": "mk_2", "page": "pg_1", "kind": "note", "nx": 0.65, "ny": 0.35, "color": "amber", "label": "Check cutoff date"},
        ],
        "tapes": [
            {
                "id": "tp_1",
                "page": "pg_1",
                "nx": 0.55,
                "ny": 0.55,
                "title": "Cash tie-out",
                "entries": [
                    {
                        "op": "+",
                        "value": 8175.0,
                        "label": "Cash balance",
                        "source": {"page": "pg_1", "rect": [0.11, 0.20, 0.45, 0.23], "text": "$8,175.00"},
                    }
                ],
            }
        ],
        "bookmarks": [],
    }
    exported = export_binder({
        "sources": {"s1": str(src)},
        "pages": session["pages"],
        "annotations": annotations,
        "bookmarks": [],
        "output": str(binder_pdf),
        "session": session,
    })
    assert exported["marks"] == 3

    with pikepdf.open(binder_pdf) as p:
        before_rects = [
            (str(a.get("/NM")), [round(float(v), 2) for v in a.get("/Rect")])
            for a in p.pages[0].obj.get("/Annots", [])
        ]
    assert len(before_rects) == 3

    sha0 = sha256(binder_pdf.read_bytes()).hexdigest()
    insp = native_edit_inspect({"path": str(binder_pdf), "pageIndex": 0})
    if rotate == 0:
        target = next(p for p in insp["page"]["paragraphs"] if "Original narrative" in p["text"])
        op = {"kind": "replace_paragraph", "paragraphId": target["id"], "text": "Updated narrative paragraph for review."}
        expected_snippet = "Updated narrative paragraph for review."
    else:
        # On a page with /Rotate=90 over upright text, paragraph reflow is refused safely;
        # verify inserting a visual-upright text box preserves every mark on reopen.
        op = {
            "kind": "insert_textbox",
            "spec": {
                "text": "Rotated binder review note",
                "bbox": [40, 40, 260, 100],
                "fontFamily": "Liberation Sans",
                "fontSizePt": 12,
                "colorRgb": [0.1, 0.2, 0.6],
            },
        }
        expected_snippet = "Rotated binder review note"
    prev = native_edit_preview({"path": str(binder_pdf), "pageIndex": 0, "expectedSha256": sha0, "operations": [op]})
    assert prev["evidenceImpact"]["hasBinderSession"] is True

    edited_pdf = tmp_path / f"edited_{rotate}.pdf"
    native_edit_apply({
        "path": str(binder_pdf),
        "output": str(edited_pdf),
        "pageIndex": 0,
        "expectedSha256": sha0,
        "previewId": prev["previewId"],
        "operations": [op],
        "actor": "user",
    })

    # Reopen the exact way the desktop app does: read_session -> clean_copy -> redraw marks
    with pikepdf.open(edited_pdf) as p:
        saved = session_store.read_session(p)
    assert saved["found"] is True
    assert saved["payload_intact"] is True
    assert saved["geometry_matches"] is True
    assert saved["changed_evidence_page_ids"] == ["pg_1"]
    assert saved["changed_linked_evidence_page_ids"] == ["pg_1"]
    assert len(saved["session"]["marks"]) == 2
    assert len(saved["session"]["tapes"]) == 1

    cleaned_pdf = tmp_path / f"cleaned_{rotate}.pdf"
    cc = session_store.clean_copy(str(edited_pdf), str(cleaned_pdf))
    assert cc["annotations_removed"] == 3

    reopened_pdf = tmp_path / f"reopened_{rotate}.pdf"
    # Note: clean_copy already holds the page at its baked rotation; pass rotate=0 on re-export like app reopen
    reopen_pages = [{**pg, "rotate": 0} for pg in saved["session"]["pages"]]
    reopen_annots = [{**a, "page": "pg_1"} for a in annotations]
    export_binder({
        "sources": {"s1": str(cleaned_pdf)},
        "pages": reopen_pages,
        "annotations": reopen_annots,
        "bookmarks": [],
        "output": str(reopened_pdf),
        "session": saved["session"],
    })

    with pikepdf.open(reopened_pdf) as p:
        after_rects = [
            (str(a.get("/NM")), [round(float(v), 2) for v in a.get("/Rect")])
            for a in p.pages[0].obj.get("/Annots", [])
        ]
    assert after_rects == before_rects
    reopened_txt = _norm_ws(_pdfium_text(reopened_pdf.read_bytes(), 0))
    assert expected_snippet in reopened_txt
    assert "$8,175.00" in reopened_txt
