"""Text near or past the edge of an uncropped sheet (synthetic data only).

A font whose ink cannot be measured must not turn an unseen amount into a table cell, and a
font whose ink can be measured must not have a fully visible amount refused.
"""
import pikepdf
from pikepdf import Dictionary, Name
import pypdfium2 as pdfium
import pytest

from test_accessible_path_clips import TTF, export, read_marks, source
from workpaper_engine.accessible_export import AccessibleExportRefusal
from workpaper_engine.native_editor.fonts import TrueTypeFace, embed_type0_truetype, encode_text_to_pdf_hex

AMOUNT = "125.00"
UNCERTAIN = "PDFUA_UNCERTAIN_TEXT_CLIP: Page 1"
TURNS = [0, 90, 180, 270]


def truetype_fonts(page):
    fonts = [font for _, font in page.Resources.Font.items() if font.Subtype == Name.TrueType]
    assert fonts
    return fonts


def uncrop(src, *, unknown=False, edit_font=None):
    """Remove the CropBox. `unknown` makes the font program valid but outside the ink proof."""
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        del page.obj["/CropBox"]
        for font in truetype_fonts(page):
            if unknown:
                font.FontDescriptor.FontFile2[Name.DecodeParms] = Dictionary(Predictor=1)
            if edit_font:
                edit_font(font)
        pdf.save(src)
    if unknown:
        with pikepdf.open(src) as pdf:
            for font in truetype_fonts(pdf.pages[0]):
                program = font.FontDescriptor.FontFile2
                assert program.DecodeParms.Predictor == 1
                assert len(program.read_bytes()) == program.Length1
    return src


def replace_show(src, text, replacement):
    old = b"(" + text.encode("ascii") + b") Tj"
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        contents = page.Contents.read_bytes()
        assert contents.count(old) == 1
        page.Contents = pdf.make_stream(contents.replace(old, replacement))
        pdf.save(src)


def moved(dx, dy=0):
    return f"q 1 0 0 1 {dx} {dy} cm"


def assert_refused(tmp_path, src, match=UNCERTAIN):
    out = tmp_path / "tagged.pdf"
    out.write_bytes(b"previous")
    with pytest.raises(AccessibleExportRefusal, match=match) as exc:
        export(src, out)
    assert AMOUNT not in str(exc.value) and "Extra" not in str(exc.value)
    assert out.read_bytes() == b"previous"
    return str(exc.value)


def assert_tagged(tmp_path, src):
    out = tmp_path / "tagged.pdf"
    export(src, out)
    marks = read_marks(out)
    assert "/Artifact" not in marks.values()
    assert list(marks.values()).count("/TD") == 2
    return marks


def pixels(src):
    document = pdfium.PdfDocument(str(src))
    try:
        return document[0].render(scale=2).to_pil().convert("RGB").tobytes()
    finally:
        document.close()


# ------------------------------------------------------------------- unmeasured ink


@pytest.mark.parametrize("rotation", TURNS)
def test_unmeasured_off_sheet_amount_is_not_a_hidden_cell(tmp_path, rotation):
    src = uncrop(source(tmp_path, moved(440), target=AMOUNT, rotation=rotation), unknown=True)
    blank = tmp_path / "blank"
    blank.mkdir()
    without = uncrop(source(blank, moved(440), target=AMOUNT, rotation=rotation), unknown=True)
    replace_show(without, AMOUNT, b"")
    assert pixels(src) == pixels(without)  # The amount is not on the printed sheet.
    message = assert_refused(tmp_path, src)
    assert "page edge" in message and "fully visible" in message


@pytest.mark.parametrize("rotation", TURNS)
def test_unmeasured_visible_text_still_exports(tmp_path, rotation):
    src = uncrop(source(tmp_path, "q", rotation=rotation), unknown=True)
    marks = assert_tagged(tmp_path, src)
    assert marks[AMOUNT] == "/TD" and marks["Extra"] == "/P"


@pytest.mark.parametrize("dx,dy", [
    (-400, 0), (0, 300), (0, -700),  # wholly past the left, top and bottom edges
    (335, 0), (0, 188), (0, -599),  # crossing an edge
])
def test_unmeasured_text_at_any_edge_is_refused(tmp_path, dx, dy):
    assert_refused(tmp_path, uncrop(source(tmp_path, moved(dx, dy), target=AMOUNT), unknown=True))


@pytest.mark.parametrize("rotation", TURNS)
@pytest.mark.parametrize("show", [
    b"[-50000 (Extra) 50000] TJ",
    b"[(Ex) -50000 (tra) 50000] TJ",  # The run starts and ends on the sheet.
    b"500 Ts (Extra) Tj 0 Ts",
    b"-400 Ts (Extra) Tj 0 Ts",
    b"[50000] TJ (Extra) Tj",  # An earlier adjustment moved the start.
])
def test_unmeasured_displacement_and_rise_are_followed(tmp_path, rotation, show):
    src = uncrop(source(tmp_path, "q", rotation=rotation), unknown=True)
    replace_show(src, "Extra", show)
    assert_refused(tmp_path, src)


@pytest.mark.parametrize("show", [
    b"[(Ex) 20 (tra)] TJ",
    b"3 Ts (Extra) Tj 0 Ts",
    b"[-50000] TJ [50000 (Extra)] TJ",  # Moves away and back before painting.
    b"() Tj (Extra) Tj",
])
def test_unmeasured_ordinary_adjustments_still_export(tmp_path, show):
    src = uncrop(source(tmp_path, "q"), unknown=True)
    replace_show(src, "Extra", show)
    assert_tagged(tmp_path, src)


def drop_widths(font):
    del font["/Widths"]


def test_guessed_advances_do_not_prove_text_near_an_edge_visible(tmp_path):
    # At the fallback width the amount would seem to end 9 points inside the sheet.
    assert_refused(tmp_path, uncrop(source(tmp_path, moved(310), target=AMOUNT), edit_font=drop_widths))


def test_guessed_advances_carry_into_the_next_run(tmp_path):
    # Neither run nears the edge by itself. The first one's unknown length can push the second off.
    src = uncrop(source(tmp_path, "q"), edit_font=drop_widths)
    replace_show(src, "Extra", b"[(Extra) -36000] TJ (E) Tj")
    assert_refused(tmp_path, src)


def test_guessed_advances_well_inside_the_sheet_still_export(tmp_path):
    assert_tagged(tmp_path, uncrop(source(tmp_path, "q"), edit_font=drop_widths))


def use_type0(src, change=None):
    """Show the amount through an embedded Identity-H composite font."""
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        font, codes, _ = embed_type0_truetype(pdf, TrueTypeFace(TTF.read_bytes()), set(AMOUNT))
        if change:
            change(font)
        page.Resources.Font[Name("/Composite")] = font
        pdf.save(src)
    show = b"<" + encode_text_to_pdf_hex(AMOUNT, codes).hex().encode("ascii") + b"> Tj"
    replace_show(src, AMOUNT, b"/Composite 11 Tf " + show)
    return src


@pytest.mark.parametrize("rotation", TURNS)
def test_type0_amount_follows_the_sheet(tmp_path, rotation):
    src = use_type0(uncrop(source(tmp_path, "q", target=AMOUNT, rotation=rotation)))
    assert_tagged(tmp_path, src)
    for dx, dy in ((440, 0), (0, 300), (335, 0)):
        assert_refused(tmp_path, use_type0(uncrop(
            source(tmp_path, moved(dx, dy), target=AMOUNT, rotation=rotation))))


def test_vertical_type0_text_is_not_assumed_horizontal(tmp_path):
    def vertical(font):
        font.Encoding = Name("/Identity-V")

    assert_refused(tmp_path, use_type0(uncrop(source(tmp_path, "q", target=AMOUNT)), vertical))


def test_unmatched_restore_does_not_refuse_visible_text(tmp_path):
    assert_tagged(tmp_path, uncrop(source(tmp_path, "Q q")))


def test_malformed_matrix_leaves_position_unproven(tmp_path):
    assert_refused(tmp_path, uncrop(source(tmp_path, "q 1 0 0 1 450 cm")))


# ------------------------------------------------------------------- malformed operators


@pytest.mark.parametrize("show", [
    b"(Extra) TJ",
    b"[(Ex) /Hidden (tra)] TJ",
    b"[(Ex) null (tra)] TJ",
    b"[(Extra)] (Extra) TJ",
    b"[(Extra)] Tj",
    b"Tj",
])
def test_malformed_text_operator_is_refused_not_dropped(tmp_path, show):
    src = uncrop(source(tmp_path, "q"))
    replace_show(src, "Extra", show)
    assert_refused(tmp_path, src, "PDFUA_UNPARSEABLE_CONTENT: Page 1")


# ------------------------------------------------------------------- measured ink


@pytest.mark.parametrize("rotation", TURNS)
@pytest.mark.parametrize("prefix", [
    moved(316),  # x 576, ending at 609.65 on a 612 point sheet
    "q 259 595 38 18 re W n",
], ids=["sheet-edge", "tight-clip"])
def test_measured_visible_amount_is_kept(tmp_path, rotation, prefix):
    marks = assert_tagged(tmp_path, uncrop(source(tmp_path, prefix, target=AMOUNT, rotation=rotation)))
    assert marks[AMOUNT] == "/TD"


@pytest.mark.parametrize("prefix", [
    moved(320),  # The last zero crosses the sheet edge.
    "q 259 595 30 18 re W n",  # The last zero crosses the clip.
    "q 263 595 38 18 re W n",  # The first digit crosses the clip.
    "q 259 595 38 10 re W n",  # The tops of the digits are cut.
    "q 259 602 38 18 re W n",  # The feet of the digits are cut.
])
def test_measured_partial_amount_is_refused(tmp_path, prefix):
    assert_refused(tmp_path, uncrop(source(tmp_path, prefix, target=AMOUNT)))


def test_narrow_bounds_need_an_unambiguous_glyph_mapping(tmp_path):
    def add_encoding(font):
        font.Encoding = Name.WinAnsiEncoding

    assert_refused(tmp_path, uncrop(
        source(tmp_path, moved(316), target=AMOUNT), edit_font=add_encoding))


def test_unmeasured_ink_does_not_pass_a_tight_clip(tmp_path):
    src = uncrop(source(tmp_path, "q 259 595 38 18 re W n", target=AMOUNT), unknown=True)
    assert_refused(tmp_path, src)
