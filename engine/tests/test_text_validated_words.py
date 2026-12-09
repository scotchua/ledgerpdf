"""Only painted native PDF glyphs may become linked evidence words."""

from pathlib import Path

import pikepdf
import pytest
from reportlab.pdfgen import canvas

from workpaper_engine.text import extract_text


@pytest.mark.parametrize("malformed", [False, True])
def test_saved_ocr_is_searchable_but_never_authorizes_printed_evidence(tmp_path, monkeypatch, malformed):
    from workpaper_engine import ocr
    path = tmp_path / "saved-ocr.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(400, 400))
    sheet._code.append("BT /F1 12 Tf 3 Tr 40 330 Td (8175.00) Tj ET")
    sheet.showPage()
    sheet.drawString(40, 330, "9025.00")
    sheet.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj.WPT_SearchableCopy = (pikepdf.String("invalid") if malformed else
            pikepdf.Dictionary(Version=1, Backend=pikepdf.String("tesseract")))
        pdf.save(path)
    monkeypatch.setattr(ocr, "ocr_page", lambda page: pytest.fail("a saved layer ran OCR again"))
    read, ordinary = extract_text({"path": str(path), "ocr": True})["pages"]
    assert read["source"] == "ocr" and read["ocr_layer_saved"] and read["words"][0]["t"] == "8175.00"
    assert read.get("ocr_engine") == (None if malformed else "tesseract")
    assert ordinary["source"] == "pdf" and "ocr_layer_saved" not in ordinary
    result = extract_text({"path": str(path), "pages": [0], "validated_pdf_words": True, "ocr": True})
    assert result["pages"][0]["source"] == "none" and result["pages"][0]["words"] == []
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        del pdf.pages[0].obj["/WPT_SearchableCopy"]
        pdf.save(path)
    unmarked = extract_text({"path": str(path), "pages": [0]})["pages"][0]
    assert unmarked["source"] == "unverified" and unmarked["words"][0]["t"] == "8175.00"


def _fixture(path: Path, rotation: int) -> None:
    sheet = canvas.Canvas(str(path), pagesize=(612, 792), pageCompression=0)
    sheet.setFont("Helvetica", 14)
    sheet.drawString(70, 700, "Visible receipt 8,175.00")
    sheet.drawString(160, 740, "9,875.00")
    # Identical searchable OCR overlay. Its geometry is as convincing as the
    # printed figure's, but PDF render modes 3 and 7 paint no ink.
    sheet._code.append("BT /F1 14 Tf 3 Tr 163 700 Td (8,175.00) Tj ET")
    sheet._code.append("BT /F1 14 Tf 7 Tr 163 680 Td (7,999.00) Tj ET")
    sheet.setFillAlpha(0)
    sheet._code.append("BT /F1 14 Tf 0 Tr 163 660 Td (6,999.00) Tj ET")
    sheet.setFillAlpha(1)
    sheet.setStrokeAlpha(0)
    sheet._code.append("BT /F1 14 Tf 1 Tr 163 640 Td (5,999.00) Tj ET")
    sheet.setStrokeAlpha(1)
    # One lexical word with a hidden middle glyph. A filtered char stream
    # would wrongly promote 1245 into a printable amount.
    sheet._code.append("BT /F1 14 Tf 0 Tr 163 620 Td (12) Tj 3 Tr (3) Tj 0 Tr (45) Tj ET")
    sheet.showPage()
    sheet.save()
    if rotation:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].Rotate = rotation
            pdf.save(path)


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_validated_words_exclude_nonpainting_native_text_without_changing_raw_read(tmp_path, rotation):
    path = tmp_path / f"overlay-{rotation}.pdf"
    _fixture(path, rotation)
    base = {"path": str(path), "pages": [0], "words": True, "ocr": False}
    raw = extract_text(base)["pages"][0]
    checked = extract_text({**base, "validated_pdf_words": True})["pages"][0]
    raw_amounts = [w for w in raw["words"] if w["t"] == "8,175.00"]
    visible_amounts = [w for w in checked["words"] if w["t"] == "8,175.00"]
    assert len(raw_amounts) == 2
    assert not visible_amounts  # the native text objects physically overlap
    confirmed = next(w for w in checked["words"] if w["t"] == "9,875.00")
    assert all(0 <= coordinate <= 1 for coordinate in confirmed["box"])
    for amount in ("7,999.00", "6,999.00", "5,999.00", "12345", "1245", "12", "345"):
        assert amount not in [w["t"] for w in checked["words"]]
    assert "12" in raw["text"] and "345" in raw["text"]
    assert raw["source"] == "pdf" and checked["source"] == "pdf"


def test_numbers_must_contribute_ink_at_each_glyph_and_match_the_binder_snapshot(tmp_path):
    import hashlib
    from reportlab.lib.colors import white, black

    path = tmp_path / "applied-ink.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(320, 260))
    sheet.setFont("Helvetica", 16)
    sheet.drawString(24, 220, "101.25")
    sheet.drawString(24, 185, "202.25")
    sheet.setFillColor(white)
    sheet.rect(21, 181, 95, 22, fill=1, stroke=0)
    sheet.drawString(24, 150, "303.25")
    sheet.setFillColor(black)
    # Obscure an interior digit only. Ink from adjacent digits cannot confirm it.
    sheet.drawString(24, 115, "404.25")
    x = 24 + sheet.stringWidth("4", "Helvetica", 16)
    sheet.setFillColor(white)
    sheet.rect(x, 113, sheet.stringWidth("0", "Helvetica", 16), 18, fill=1, stroke=0)
    sheet.setFillColor(black)
    sheet.drawString(24, 80, "505.25")
    # Later text from a different object replaces the same patch of paper.
    sheet.setFillColor(white)
    sheet.rect(21, 76, 95, 22, fill=1, stroke=0)
    sheet.setFillColor(black)
    sheet.drawString(24, 80, "605.25")
    sheet.drawString(323, 45, "707.25")  # outside the visible page
    sheet.save()
    spec = {"path": str(path), "pages": [0], "words": True}
    original = path.read_bytes()
    sha = hashlib.sha256(original).hexdigest()
    raw = extract_text({**spec, "expected_sha256": sha})["pages"][0]["words"]
    seen = extract_text({**spec, "validated_pdf_words": True, "expected_sha256": sha})["pages"][0]["words"]
    assert {w["t"] for w in raw} >= {"101.25", "202.25", "303.25", "404.25", "505.25"}
    assert {w["t"] for w in seen} == {"101.25"}
    assert all(w["rawOccurrenceCount"] == 1 for w in seen)
    assert path.read_bytes() == original
    for checked in (False, True):
        with pytest.raises(ValueError, match="PDF changed"):
            extract_text({**spec, "validated_pdf_words": checked, "expected_sha256": "0"*64})


def test_exact_visible_hidden_duplicate_is_ambiguous_even_when_pdfium_collapses_it(tmp_path):
    path = tmp_path / "identical-position.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(250, 200), pageCompression=0)
    sheet._code.append("BT /F1 14 Tf 0 Tr 20 155 Td (8175) Tj ET")
    sheet._code.append("BT /F1 14 Tf 3 Tr 20 155 Td (8175) Tj ET")
    sheet.save()
    words = extract_text({"path": str(path), "validated_pdf_words": True})["pages"][0]["words"]
    assert words == []


def test_numeric_ink_rejects_later_paint_faint_color_only_and_detached_signs(tmp_path):
    from reportlab.lib.colors import black, white, Color

    path = tmp_path / "ambiguous-print.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(320, 740), pageCompression=0)
    sheet.setFont("Helvetica", 16)
    sheet.drawString(40, 690, "101.25")  # clean black on white
    sheet.setFillColor(Color(.8, .8, .8))
    sheet.drawString(40, 650, "202.25")  # faint, though it contributes RGB pixels
    sheet.setFillColor(Color(1, 0, 0))
    sheet.rect(36, 605, 85, 24, fill=1, stroke=0)
    sheet.setFillColor(Color(0, .42, 0))
    sheet.drawString(40, 610, "303.25")  # color-only, weak luminance contrast
    sheet.setFillColor(black)
    sheet.drawString(20, 570, "-")
    sheet.drawString(40, 570, "404.25")  # detached minus
    sheet.drawString(40, 530, "505.25")
    sheet.drawString(113, 530, "CR")  # detached credit marker
    sheet.line(20, 496, 32, 496)  # graphic minus in sign margin
    sheet.drawString(40, 490, "606.25")
    sheet.drawString(40, 450, "707.25")
    sheet.line(38, 456, 103, 456)  # later strikethrough
    sheet.drawString(40, 410, "808.25")
    sheet.setFillColor(white)
    x = 40 + sheet.stringWidth("8", "Helvetica", 16)
    sheet.rect(x, 407, sheet.stringWidth("0", "Helvetica", 16), 18, fill=1, stroke=0)
    sheet.setFillColor(black)
    sheet.drawString(40, 370, "(125.00)")  # same-token negative is supported
    sheet.save()

    raw = extract_text({"path": str(path)})["pages"][0]
    checked = extract_text({"path": str(path), "validated_pdf_words": True})["pages"][0]
    raw_text = {word["t"] for word in raw["words"]}
    assert {"101.25", "202.25", "303.25", "404.25", "505.25", "606.25", "707.25", "808.25", "(125.00)"} <= raw_text
    assert {word["t"] for word in checked["words"] if any(c.isdigit() for c in word["t"])} == {"101.25", "(125.00)"}


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_validated_words_decline_split_sign_suffix_and_numeric_fragments(tmp_path, rotation):
    path = tmp_path / "split-figures.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(400, 400), pageCompression=0)
    sheet.setFont("Helvetica", 14)
    sheet.drawString(40, 350, "123.00")
    sheet.drawString(40 + sheet.stringWidth("123.00", "Helvetica", 14) + 7, 350, "4")
    sheet.drawString(20, 310, "-$")
    sheet.drawString(40, 310, "456.00")
    sheet.drawString(40, 270, "789.00")
    sheet.drawString(40 + sheet.stringWidth("789.00", "Helvetica", 14) + 10, 270, "DR.")
    sheet.drawString(40, 230, "111.00")
    sheet.drawString(230, 230, "222.00")
    sheet.drawString(40, 190, "(125.00)")
    sheet.save()
    if rotation:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].Rotate = rotation
            pdf.save(path)
    raw = extract_text({"path": str(path), "pages": [0]})["pages"][0]["words"]
    checked = extract_text({"path": str(path), "pages": [0],
                            "validated_pdf_words": True})["pages"][0]["words"]
    raw_figures = {word["t"] for word in raw}
    allowed = {word["t"] for word in checked if any(char.isdigit() for char in word["t"])}
    assert {"123.00", "4", "456.00", "789.00", "111.00", "222.00", "(125.00)"} <= raw_figures
    assert allowed == {"111.00", "222.00", "(125.00)"}


def test_annotation_cover_over_amount_is_not_linkable(tmp_path):
    path = tmp_path / "form-cover.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(300, 200))
    sheet.setFont("Helvetica", 16)
    sheet.drawString(24, 150, "321.00")
    sheet.drawString(24, 100, "654.00")
    sheet.acroForm.textfield(name="overlay", x=20, y=140, width=90, height=25,
                             borderWidth=0, fillColor=None, textColor=None)
    sheet.save()
    raw = extract_text({"path": str(path)})["pages"][0]["words"]
    checked = extract_text({"path": str(path), "validated_pdf_words": True})["pages"][0]["words"]
    assert {word["t"] for word in raw} >= {"321.00", "654.00"}
    assert {word["t"] for word in checked if any(c.isdigit() for c in word["t"])} == {"654.00"}


def test_patterned_underlay_cannot_confirm_a_numeric_glyph(tmp_path):
    from reportlab.lib.colors import black, white

    path = tmp_path / "patterned-underlay.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(300, 190))
    sheet.setFont("Helvetica", 16)
    sheet.drawString(25, 145, "111.00")
    sheet.setFillColor(black)
    for x in range(24, 120, 7):
        sheet.rect(x, 95, 3, 24, fill=1, stroke=0)
    sheet.setFillColor(white)
    sheet.drawString(25, 99, "222.00")
    sheet.save()
    words = extract_text({"path": str(path), "validated_pdf_words": True})["pages"][0]["words"]
    assert {word["t"] for word in words if any(c.isdigit() for c in word["t"])} == {"111.00"}


def test_ink_probe_restores_original_object_activity_after_render_error(tmp_path, monkeypatch):
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c
    from ctypes import byref, c_int
    from workpaper_engine import evidence_ink
    from workpaper_engine.text import _page_words
    from workpaper_engine.geometry import page_geom

    path = tmp_path / "activity.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(300, 190))
    sheet.setFont("Helvetica", 16)
    sheet.drawString(25, 145, "111.00")
    sheet.drawString(25, 95, "222.00")
    sheet.save()
    doc = pdfium.PdfDocument(path.read_bytes())
    try:
        page = doc[0]
        with pikepdf.open(path) as source_pdf:
            geom = page_geom(source_pdf.pages[0].obj)
        first = pdfium_c.FPDFPage_GetObject(page.raw, 0)
        second = pdfium_c.FPDFPage_GetObject(page.raw, 1)
        assert pdfium_c.FPDFPageObj_SetIsActive(second, False)
        text_page = page.get_textpage()
        try:
            words, truncated = _page_words(text_page, geom, 100, painted_only=True)
            assert not truncated
        finally:
            text_page.close()
        original = evidence_ink._raster
        calls = 0

        def failing_second_render(p, scale):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("injected raster failure")
            return original(p, scale)

        monkeypatch.setattr(evidence_ink, "_raster", failing_second_render)
        with pytest.raises(RuntimeError, match="injected raster failure"):
            evidence_ink.numbers_with_ink(page, words)
        first_active, second_active = c_int(), c_int()
        assert pdfium_c.FPDFPageObj_GetIsActive(first, byref(first_active))
        assert pdfium_c.FPDFPageObj_GetIsActive(second, byref(second_active))
        assert first_active.value == 1 and second_active.value == 0
    finally:
        doc.close()


@pytest.mark.parametrize("name,body", [
    ("memo.md", "## Review memo\n\nValue 123.45 appears on this page.\n"),
    ("trial.csv", "name,amount\nFees,123.45\n"),
])
def test_legacy_materialized_source_picker_retains_native_number(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    raw = extract_text({"path": str(path), "pages": [0]})["pages"][0]
    checked = extract_text({"path": str(path), "pages": [0],
                            "validated_pdf_words": True})["pages"][0]
    assert any(word["t"] == "123.45" for word in raw["words"])
    assert any(word["t"] == "123.45" and word["rawOccurrenceCount"] == 1
               for word in checked["words"])
    assert raw["source"] == checked["source"] == "pdf"


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_clips_colors_detached_signs_and_gutter_art_fail_closed_with_ordinary_cells(tmp_path, rotation):
    from io import BytesIO
    from PIL import Image, ImageDraw
    from reportlab.lib.colors import Color, black, red
    from reportlab.lib.utils import ImageReader

    path = tmp_path / f"ink-edges-{rotation}.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(320, 900), pageCompression=0)
    sheet.setFont("Helvetica", 16)
    sheet.drawString(40, 840, "101.11")  # ordinary black on white
    sheet.setFillColor(red)
    sheet.drawString(40, 780, "202.22")  # colorful print is conservatively refused
    sheet.setFillColor(black)
    sheet._code.append("q 43 715 6 18 re W n BT /F1 16 Tf 0 Tr 40 720 Td (303.33) Tj ET Q")
    sheet.drawString(20, 660, "-$")
    sheet.drawString(40, 660, "404.44")
    sheet.drawString(5, 600, "DR.")
    sheet.drawString(50, 600, "505.55")
    sign = Image.new("RGB", (14, 12), "white")
    ImageDraw.Draw(sign).line((1, 6, 13, 6), fill="black", width=2)
    buffer = BytesIO()
    sign.save(buffer, format="PNG")
    buffer.seek(0)
    sheet.drawImage(ImageReader(buffer), 23, 535, width=14, height=12)
    sheet.drawString(40, 540, "606.66")
    sheet.beginForm("DetachedSign", 0, 0, 14, 12)
    sheet.line(1, 6, 13, 6)
    sheet.endForm()
    sheet.saveState()
    sheet.translate(23, 475)
    sheet.doForm("DetachedSign")
    sheet.restoreState()
    sheet.drawString(40, 480, "707.77")
    sheet.setFillColor(Color(.92, .92, .92))
    sheet.rect(12, 412, 145, 27, fill=1, stroke=0)  # full-cell shaded underlay
    sheet.setFillColor(black)
    sheet.drawString(40, 420, "808.88")
    sheet.setFillAlpha(.5)
    sheet.drawString(40, 360, "909.99")
    sheet.setFillAlpha(1)
    sheet.save()
    if rotation:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].Rotate = rotation
            pdf.save(path)

    raw = extract_text({"path": str(path)})["pages"][0]
    validated = extract_text({"path": str(path), "validated_pdf_words": True})["pages"][0]
    raw_numbers = {word["t"] for word in raw["words"] if any(ch.isdigit() for ch in word["t"])}
    checked_numbers = {word["t"] for word in validated["words"] if any(ch.isdigit() for ch in word["t"])}
    assert {"101.11", "202.22", "303.33", "404.44", "505.55", "606.66", "707.77", "808.88", "909.99"} <= raw_numbers
    assert checked_numbers == {"101.11", "808.88"}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("template", ["form", "png"])
def test_page_template_signs_are_checked_in_the_rendered_gutter(tmp_path, rotation, template):
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader

    path = tmp_path / f"template-{template}-{rotation}.pdf"
    width, height = 360, 220
    sheet = canvas.Canvas(str(path), pagesize=(width, height))
    if template == "form":
        sheet.beginForm("Template", 0, 0, width, height)
        sheet.setFillGray(1)
        sheet.rect(0, 0, width, height, stroke=0, fill=1)
        sheet.setLineWidth(2)
        sheet.bezier(26, 169, 20, 166, 20, 157, 26, 155)
        sheet.endForm()
        sheet.doForm("Template")
    else:
        template_image = Image.new("RGB", (width, height), "white")
        ImageDraw.Draw(template_image).line((19, height-162, 26, height-162), fill="black", width=3)
        sheet.drawImage(ImageReader(template_image), 0, 0, width=width, height=height)
    sheet.setFont("Helvetica", 16)
    sheet.drawString(50, 155, "975.00")
    sheet.drawString(50, 75, "825.00")
    sheet.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Rotate = rotation
        pdf.save(path)
    words = extract_text({"path": str(path), "validated_pdf_words": True})["pages"][0]["words"]
    assert [w["t"] for w in words] == ["825.00"]


@pytest.mark.parametrize("stored,inherited", [(0, False), (90, False), (180, False),
                                             (270, False), (90, True), (450, False), (-90, False)])
def test_text_reports_the_source_rotation_that_word_coordinates_already_include(tmp_path, stored, inherited):
    path = tmp_path / "turn.pdf"
    sheet = canvas.Canvas(str(path), pagesize=(612, 792))
    for label in ("Control", "Selected"):
        sheet.drawString(90, 610, label)
        sheet.showPage()
    sheet.save()
    rotated = tmp_path / "rotated.pdf"
    with pikepdf.open(path, inherit_page_attributes=False) as pdf:
        leaf = pdf.pages[1].obj
        if inherited:
            del leaf["/Rotate"]
            leaf.Parent.Rotate = stored
        else:
            leaf.Rotate = stored
        pdf.save(rotated)
    with pikepdf.open(rotated, inherit_page_attributes=False) as pdf:
        leaf = pdf.pages[1].obj
        if inherited:
            assert "/Rotate" not in leaf and leaf.Parent.Rotate == stored
        else:
            assert leaf.Rotate == stored
    rotation = stored % 360
    for extra in ({}, {"validated_pdf_words": True}):
        spec = {"pages": [1], "words": True, **extra}
        upright, = extract_text({"path": str(path), **spec})["pages"]
        page, = extract_text({"path": str(rotated), **spec})["pages"]
        assert page["index"] == 1 and page["source_rotate"] == rotation
        word, = page["words"]
        original, = upright["words"]
        assert original["t"] == word["t"] == "Selected"
        a, b, c, d = original["box"]
        expected = {0: [a,b,c,d], 90: [1-d,a,1-b,c], 180: [1-c,1-d,1-a,1-b],
                    270: [b,1-c,d,1-a]}[rotation]
        assert word["box"] == pytest.approx(expected, abs=0.000011)
