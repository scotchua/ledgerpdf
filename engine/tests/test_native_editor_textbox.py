"""Phase 4 tests: editable text box insertion, formatting, rotation, round-trip reopen, and dual readers."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import subprocess

import pikepdf
import pypdf
import pypdfium2 as pdfium
import pytest

from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.models import NativeEditRefusal, Rect
from workpaper_engine.native_editor.textbox_editor import (
    compute_alignment_guides,
    delete_text_box_bytes,
    duplicate_text_box_bytes,
    insert_text_box_bytes,
    update_text_box_bytes,
)


def _blank_pdf_bytes() -> bytes:
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _pdftotext(pdf_bytes: bytes, tmp_path: Path, name: str = "tb.pdf") -> str:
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


def test_insert_rich_textbox_extracts_in_two_readers_and_roundtrips(tmp_path: Path):
    src = _blank_pdf_bytes()
    spec = {
        "text": "Audit Memo — Key Findings\nCash balance verified\nDebt covenant compliant",
        "bbox": [72, 72, 340, 220],
        "fontFamily": "Liberation Sans",
        "fontSizePt": 12,
        "bold": True,
        "italic": False,
        "underline": True,
        "strikethrough": False,
        "colorRgb": [0.1, 0.25, 0.55],
        "alpha": 0.9,
        "alignment": "left",
        "lineSpacing": 1.3,
        "paragraphSpacingPt": 4,
        "listStyle": "bullet",
        "indentPt": 6,
    }
    b1, meta1 = insert_text_box_bytes(src, 0, spec)
    assert meta1["pixelReport"]["unauthorizedChangedPixels"] == 0
    obj_id = meta1["objectId"]

    # Independent Reader 1: PDFium
    doc = pdfium.PdfDocument(b1)
    try:
        tp = doc[0].get_textpage()
        txt_pdfium = tp.get_text_range()
        tp.close()
        assert "Audit Memo — Key Findings" in txt_pdfium
        assert "Cash balance verified" in txt_pdfium
    finally:
        doc.close()

    # Independent Reader 2: Poppler pdftotext
    txt_poppler = _pdftotext(b1, tmp_path, "tb1.pdf")
    assert "Audit Memo — Key Findings" in txt_poppler
    assert "Debt covenant compliant" in txt_poppler

    # Independent Reader 3: pypdf
    reader = pypdf.PdfReader(BytesIO(b1))
    assert "Audit Memo" in reader.pages[0].extract_text()

    # Reopen saved copy, inspect it, and update/resize/rotate it!
    with pikepdf.open(BytesIO(b1)) as pdf:
        reopened_model = inspect_page(pdf, 0)
    assert len(reopened_model.text_boxes) == 1
    assert reopened_model.text_boxes[0].id == obj_id

    b2, meta2 = update_text_box_bytes(
        b1,
        0,
        obj_id,
        {
            "text": "Revised Memo €1,500",
            "bbox": [100, 120, 360, 200],
            "fontFamily": "Bitstream Vera Sans",
            "bold": False,
            "italic": True,
            "strikethrough": True,
            "underline": False,
            "rotationDeg": 5.0,
            "listStyle": "none",
        },
    )
    assert meta2["pixelReport"]["unauthorizedChangedPixels"] == 0
    txt_poppler2 = _pdftotext(b2, tmp_path, "tb2.pdf")
    assert "Revised Memo €1,500" in " ".join(txt_poppler2.replace("\n\n", "").splitlines())
    assert "Audit Memo" not in txt_poppler2
    doc2 = pdfium.PdfDocument(b2)
    try:
        tp2 = doc2[0].get_textpage()
        assert "Revised Memo €1,500" in tp2.get_text_range()
        tp2.close()
    finally:
        doc2.close()


def test_textbox_tabs_numbered_list_duplicate_guides_and_delete(tmp_path: Path):
    src = _blank_pdf_bytes()
    b1, m1 = insert_text_box_bytes(
        src,
        0,
        {
            "text": "Item A\t$100.00\nItem B\t$250.00",
            "bbox": [72, 72, 300, 160],
            "tabStopsPt": [120.0],
            "listStyle": "numbered",
            "alignment": "left",
        },
    )
    b2, m2 = duplicate_text_box_bytes(b1, 0, m1["objectId"], dx_pt=0.0, dy_pt=120.0)
    assert m2["objectId"] != m1["objectId"]

    with pikepdf.open(BytesIO(b2)) as pdf:
        model = inspect_page(pdf, 0)
    assert len(model.text_boxes) == 2
    guides = compute_alignment_guides(model, Rect(72, 300, 300, 380))
    assert any(g["kind"] == "left" and g["axis"] == "vertical" for g in guides)

    # Overlap refusal against existing box
    with pytest.raises(NativeEditRefusal) as exc_ov:
        insert_text_box_bytes(
            b2,
            0,
            {"text": "Colliding box", "bbox": [80, 80, 200, 140]},
            refuse_overlap=True,
        )
    assert exc_ov.value.code == "OBJECT_OVERLAP_REFUSED"

    # Delete duplicate
    b3, _ = delete_text_box_bytes(b2, 0, m2["objectId"])
    with pikepdf.open(BytesIO(b3)) as pdf:
        assert len(inspect_page(pdf, 0).text_boxes) == 1


def _unit_page_pdf(unit: float) -> bytes:
    """600x800 visual-pt page. unit 1: plain page. Otherwise a cropped page with nonzero origin."""
    pdf = pikepdf.Pdf.new()
    if unit == 1:
        pdf.add_blank_page(page_size=(600, 800))
    else:
        pdf.add_blank_page(page_size=(600 / unit + 100, 800 / unit + 120))
        page = pdf.pages[0].obj
        page.CropBox = [50, 60, 50 + 600 / unit, 60 + 800 / unit]
        page.UserUnit = unit
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _tf_sizes_and_widths(pdf_bytes: bytes) -> tuple[list[float], list[float]]:
    sizes: list[float] = []
    widths: list[float] = []
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        contents = pdf.pages[0].obj.Contents
        streams = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
        for s in streams:
            for args, op in pikepdf.parse_content_stream(s):
                if str(op) == "Tf":
                    sizes.append(float(args[1]))
                elif str(op) == "w":
                    widths.append(float(args[0]))
    return sizes, widths


def _ink_bbox_normalized(pdf_bytes: bytes) -> tuple[float, float, float, float]:
    """Ink bbox in visual points, rendered at a fixed 600 px width regardless of UserUnit."""
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        page = doc[0]
        scale = 600.0 / page.get_width()
        img = page.render(scale=scale).to_pil().convert("L")
    finally:
        doc.close()
    assert img.size[0] == 600
    ink = img.point(lambda v: 255 if v < 160 else 0).getbbox()
    assert ink is not None
    return tuple(float(v) for v in ink)  # type: ignore[return-value]


@pytest.mark.parametrize("underline", [False, True])
def test_user_unit_two_cropped_page_emits_physical_font_size(underline: bool):
    spec = {
        "text": "Physical Size",
        "bbox": [72, 72, 400, 140],
        "fontSizePt": 24,
        "underline": underline,
        "alignment": "justify",
    }
    ref_bytes, _ = insert_text_box_bytes(_unit_page_pdf(1), 0, spec)
    out, meta = insert_text_box_bytes(_unit_page_pdf(2), 0, spec)
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0

    ref_sizes, ref_widths = _tf_sizes_and_widths(ref_bytes)
    sizes, widths = _tf_sizes_and_widths(out)
    assert ref_sizes == [24.0]
    assert sizes == [12.0]
    assert widths == [round(w / 2, 3) for w in ref_widths]

    # Glyph size and placement match the unit-1 physical reference.
    ref_ink = _ink_bbox_normalized(ref_bytes)
    ink = _ink_bbox_normalized(out)
    for got, want in zip(ink, ref_ink):
        assert abs(got - want) <= 2.0
    # Ink sits inside the requested visual box (with small antialias slack).
    assert ink[0] >= 72 - 2 and ink[2] <= 400 + 2
    assert ink[1] >= 72 - 2 and ink[3] <= 140 + 2

    # Visual-point metadata and reopen/update round trip stay in visual points.
    assert meta["bbox"] == [72.0, 72.0, 400.0, 140.0]
    with pikepdf.open(BytesIO(out)) as pdf:
        model = inspect_page(pdf, 0)
    assert len(model.text_boxes) == 1
    updated, umeta = update_text_box_bytes(out, 0, meta["objectId"], {"text": "Updated Size"})
    assert umeta["pixelReport"]["unauthorizedChangedPixels"] == 0
    assert umeta["bbox"] == [72.0, 72.0, 400.0, 140.0]
    assert _tf_sizes_and_widths(updated)[0] == [12.0]
