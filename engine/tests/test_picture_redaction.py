"""Search and redact on pages that are pictures. All numbers here are made up."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Name
from PIL import Image, ImageDraw, ImageFont
import pypdfium2 as pdfium
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine import ocr, picture_redaction
from workpaper_engine.text_redaction import TextRedactionRefusal, redact_sensitive_text, search_sensitive_text

FONT = Path(__file__).resolve().parents[2] / "tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf"
SSN, OTHER = "900-12-3456", "900-98-7654"
WIDE, HIGH, DOT = 612, 792, 200 / 72


def scan(lines: list[tuple[float, float, str]]) -> Image.Image:
    """A picture of a page. Places are in points from the top left."""
    image = Image.new("RGB", (round(WIDE * DOT), round(HIGH * DOT)), "white")
    pen = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(FONT), round(14 * DOT))
    for x, y, text in lines:
        pen.text((x * DOT, y * DOT), text, font=font, fill="black")
    return image


def page(c: canvas.Canvas, lines, *, read=True, shift=0.0, strips=1, picture=None) -> None:
    image = picture or scan(lines)
    step = image.height // strips
    for i in range(strips):
        part = image.crop((0, i * step, image.width, image.height if i == strips - 1 else (i + 1) * step))
        high = part.height / DOT
        c.drawImage(ImageReader(part), 0, HIGH - i * step / DOT - high, WIDE, high)
    if read:
        for x, y, text in lines:
            layer = c.beginText(x, HIGH - y - 13 + shift)
            layer.setTextRenderMode(3)
            layer.setFont("Helvetica", 14)
            layer.textOut(text)
            c.drawText(layer)
    c.showPage()


def pdf(path: Path, *pages) -> str:
    c = canvas.Canvas(str(path), pagesize=(WIDE, HIGH))
    for make in pages:
        make(c)
    c.save()
    return str(path)


def pictures(path) -> list[Image.Image]:
    """Every picture anywhere in the file, used or not."""
    with pikepdf.open(path) as doc:
        return [pikepdf.PdfImage(o).as_pil_image().convert("RGB") for o in doc.objects
                if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == Name.Image]


def dark(image: Image.Image, x0, y0, x1, y1) -> float:
    """How much of an area, in points from the top left, is black."""
    sx, sy = image.width / WIDE, image.height / HIGH
    area = image.convert("L").crop((round(x0 * sx), round(y0 * sy), round(x1 * sx), round(y1 * sy)))
    return sum(area.histogram()[:60]) / (area.width * area.height)


def layer(data: bytes, index: int) -> list[tuple[str, list[float]]]:
    """The words of a page's text layer with their places. The finished copy has none."""
    words, open_word = [], False
    with pdfium.PdfDocument(data) as doc:
        text = doc[index].get_textpage()
        for i, ch in enumerate(text.get_text_range()):
            if ch.isspace():
                open_word = False
                continue
            l, b, r, t = text.get_charbox(i)
            if open_word:
                old = words[-1]
                words[-1] = (old[0] + ch, [min(old[1][0], l), min(old[1][1], b), max(old[1][2], r), max(old[1][3], t)])
            else:
                words.append((ch, [l, b, r, t]))
            open_word = True
    return words


@pytest.fixture
def reader(monkeypatch):
    """Stands in for the scan reader, so these run the same everywhere."""
    said = {"lines": [(72, 700, "nothing left")], "before": "as the text layer says"}

    def read(data, index):
        words = layer(data, index)
        if words:
            if said["before"] == "as the text layer says":
                return [words]
            return said["before"] and [[(text, box)] for text, box in said["before"]]
        if said["lines"] is None:
            return None
        return [[(text, [x, HIGH - y - 16, x + 80, HIGH - y])] for x, y, text in said["lines"]]
    monkeypatch.setattr(picture_redaction, "read_page", read)
    return said


def redact(src, out, **more):
    return redact_sensitive_text({"path": src, "output_path": str(out), "patterns": ["ssn"], **more})


LINES = [(72, 100, f"Number {SSN} wages"), (72, 200, "Box 1 41,250.00")]


@pytest.mark.parametrize("shift, strips", [(0, 1), (3, 1), (-3, 1), (0, 9)])
def test_the_number_leaves_the_picture_and_the_old_picture_leaves_the_file(tmp_path, reader, shift, strips):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES, shift=shift, strips=strips))
    result = redact(src, tmp_path / "out.pdf")
    assert result["verification"]["verified"] is True
    assert result["rebuilt"] is True and result["rasterizedPages"] == 1
    [image] = pictures(tmp_path / "out.pdf")
    original = scan(LINES)
    left = 72 + ImageFont.truetype(str(FONT), 140).getlength("Number ") / 10
    right = left + ImageFont.truetype(str(FONT), 140).getlength(SSN) / 10
    # Every dark dot of the number is now under solid black.
    assert dark(original, left, 100, right, 116) < 0.5
    assert dark(image, left + 1, 103, right - 1, 113) > 0.98
    # The rest of the page still reads the same.
    assert abs(dark(image, 72, 198, 250, 218) - dark(original, 72, 198, 250, 218)) < 0.03
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        assert SSN not in doc[0].get_textpage().get_text_range()


def typed(*lines, logo=False):
    def make(c):
        c.setFont("Helvetica", 14)
        for x, y, text in lines:
            c.drawString(x, HIGH - y, text)
        if logo:
            c.drawImage(ImageReader(Image.new("RGB", (40, 40), "red")), 72, 60, 40, 40)
        c.showPage()
    return make


def test_real_text_stays_text_when_no_match_is_in_a_picture(tmp_path, reader):
    src = pdf(tmp_path / "text.pdf", typed((72, 92, f"Number {SSN} wages"), logo=True), lambda c: page(c, [(72, 100, "No number here")]))
    result = redact(src, tmp_path / "out.pdf")
    assert result["rebuilt"] is False and result["rasterizedPages"] == 0
    assert result["smallPicturesNotSearched"] == [1] and result["scannedPages"] == [2]
    assert result["verification"]["verified"] is True
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        words = doc[0].get_textpage().get_text_range()
        assert "wages" in words and SSN not in words
        assert "No number here" in doc[1].get_textpage().get_text_range()


def test_nothing_from_the_old_file_is_carried_over(tmp_path, reader):
    """Typed text with a match, a scan with one, and everything a file can hide things in."""
    src = pdf(tmp_path / "full.pdf", typed((72, 92, f"Number {SSN} wages")), lambda c: page(c, LINES), typed((72, 92, "Last page")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.docinfo["/Title"] = "Old title"
        with doc.open_outline() as outline:
            outline.root.append(pikepdf.OutlineItem("Old bookmark", 0))
        doc.attachments["old.bin"] = bytes(range(256))
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["rebuilt"] is True and result["rasterizedPages"] == 3 and result["verification"]["verified"] is True
    with pikepdf.open(tmp_path / "out.pdf") as doc:
        assert set(doc.Root.keys()) == {"/Type", "/Pages"} and "/Info" not in doc.trailer
        assert len(doc.objects) == 2 + 3 * 3
    first, second, last = pictures(tmp_path / "out.pdf")
    assert dark(first, 128, 82, 195, 91) > 0.98 and dark(first, 210, 80, 250, 94) > 0.05
    assert dark(second, 125, 103, 185, 113) > 0.98 and dark(last, 72, 80, 130, 94) > 0.05


def test_filled_form_boxes_and_marks_still_show(tmp_path, reader):
    def form(c):
        c.acroForm.textfield(name="n", x=300, y=600, width=200, height=24, value="WWWWWWWW", fontSize=14, borderWidth=0,
                             fillColor=None, forceBorder=False)
        page(c, LINES)
    src = pdf(tmp_path / "form.pdf", form)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        look = pikepdf.Stream(doc, b"0 g 0 0 50 50 re f", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 50, 50])
        doc.pages[0].Annots.append(doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Stamp, Rect=[400, 400, 450, 450], F=4, AP=pikepdf.Dictionary(N=look))))
        doc.save(src)
    redact(src, tmp_path / "out.pdf")
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 405, 347, 445, 387) > 0.98
    assert dark(image, 302, 170, 400, 190) > 0.08


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_turned_scan(tmp_path, reader, turn):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Rotate = turn
        doc.save(src)
    redact(src, tmp_path / "out.pdf")
    with pikepdf.open(tmp_path / "out.pdf") as doc:
        assert doc.pages[0].Rotate == turn
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 130, 103, 190, 113) > 0.98


def test_only_the_chosen_number_is_blacked_out(tmp_path, reader):
    lines = [(72, 100, SSN), (72, 300, SSN), (72, 500, OTHER)]
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, lines))
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})
    assert found["scannedPages"] == [1] and found["smallPicturesNotSearched"] == [] and found["pagesNotSearched"] == []
    first = max(found["matches"], key=lambda m: m["boxesPdfPt"][0][1])
    reader["lines"] = [(72, 300, SSN), (72, 500, OTHER)]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[first["matchId"]])
    assert result["verification"]["verified"] is True
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 75, 103, 140, 113) > 0.98
    assert dark(image, 75, 303, 140, 313) < 0.5 and dark(image, 75, 503, 140, 513) < 0.5


def test_nothing_is_saved_when_the_number_can_still_be_read(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    reader["lines"] = [(72, 100, "Number 900 12 3456 wages")]
    with pytest.raises(TextRedactionRefusal, match="could still be read on page 1") as caught:
        redact(src, tmp_path / "out.pdf")
    assert SSN not in str(caught.value) and not (tmp_path / "out.pdf").exists()


def test_a_page_that_could_not_be_read_again_is_not_called_clean(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    reader["lines"] = None
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pictureNotRead"] == [1]


def test_another_number_found_on_the_new_picture_is_reported(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    reader["lines"] = [(72, 600, f"Spouse {OTHER}")]
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pictureMoreFound"] == [1]


def test_a_scan_nobody_read_is_named(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES), lambda c: page(c, [(72, 400, OTHER)], read=False))
    assert search_sensitive_text({"path": src, "patterns": ["ssn"]})["pagesNotSearched"] == [2]
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pagesNotSearched"] == [2]


def test_words_shown_by_a_picture_under_real_text(tmp_path, reader):
    """Ordinary text drawn over a picture that shows the same words."""
    def both(c):
        page_image = scan(LINES)
        c.drawImage(ImageReader(page_image), 0, 0, WIDE, HIGH)
        c.setFont("Helvetica", 14)
        c.drawString(72, HIGH - 113, LINES[0][2])
        c.showPage()
    src = pdf(tmp_path / "both.pdf", both)
    assert redact(src, tmp_path / "out.pdf")["rebuilt"] is True
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 125, 103, 185, 113) > 0.98


def test_words_drawn_as_shapes_do_not_survive(tmp_path, reader):
    """Hidden text over letters drawn as filled shapes, with no picture at all."""
    def shapes(c):
        for i in range(11):
            c.rect(120 + i * 7, 680, 4, 10, stroke=0, fill=1)
        layer = c.beginText(120, 680)
        layer.setTextRenderMode(3)
        layer.setFont("Helvetica", 14)
        layer.textOut(SSN)
        c.drawText(layer)
        c.showPage()
    src = pdf(tmp_path / "shapes.pdf", shapes)
    assert redact(src, tmp_path / "out.pdf")["rebuilt"] is True
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 122, 103, 190, 111) > 0.98


def image_stream(doc, image: Image.Image, **more) -> pikepdf.Stream:
    coded = BytesIO()
    image.save(coded, "JPEG")
    return doc.make_indirect(pikepdf.Stream(
        doc, coded.getvalue(), Type=Name.XObject, Subtype=Name.Image, Width=image.width, Height=image.height, BitsPerComponent=8,
        ColorSpace=Name.DeviceRGB if image.mode == "RGB" else Name.DeviceGray, Filter=Name.DCTDecode, **more))


def test_the_old_picture_cannot_hide_in_another_place(tmp_path, reader):
    """The same scan as tiles, a mask, a small page picture and an unused entry on another page."""
    src = pdf(tmp_path / "many.pdf", lambda c: page(c, LINES), lambda c: page(c, [(72, 100, "Second")]))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        image = image_stream(doc, scan(LINES).convert("L"))
        tile = doc.make_indirect(pikepdf.Stream(
            doc, b"612 0 0 792 0 0 cm /I Do", Type=Name.Pattern, PatternType=1, PaintType=1, TilingType=1, BBox=[0, 0, 612, 792],
            XStep=612, YStep=792, Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image))))
        group = doc.make_indirect(pikepdf.Stream(
            doc, b"612 0 0 792 0 0 cm /I Do", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 612, 792],
            Group=pikepdf.Dictionary(S=Name.Transparency, CS=Name.DeviceGray),
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image))))
        doc.pages[0].Resources.Pattern = pikepdf.Dictionary(T=tile)
        doc.pages[0].Resources.ExtGState = pikepdf.Dictionary(G=pikepdf.Dictionary(SMask=pikepdf.Dictionary(S=Name.Luminosity, G=group)))
        doc.pages[0].Thumb = image
        doc.pages[1].Resources.XObject.Unused = group
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"] is True
    new = pictures(tmp_path / "out.pdf")
    assert len(new) == 2 and dark(new[0], 125, 103, 185, 113) > 0.98
    # Neither new picture shows the number anywhere: the second page is as it was.
    assert abs(dark(new[1], 0, 0, WIDE, HIGH) - dark(scan([(72, 100, "Second")]), 0, 0, WIDE, HIGH)) < 0.002


@pytest.mark.parametrize("also_drawn", [False, True])
def test_a_stored_small_picture_of_a_typed_page(tmp_path, reader, also_drawn):
    """Taken out on its own. When another page uses it too, the copy is built from pictures."""
    src = pdf(tmp_path / "thumb.pdf", typed((72, 92, f"Number {SSN} wages")), typed((72, 92, "Second")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        thumb = image_stream(doc, Image.new("L", (300, 400), 0))
        doc.pages[0].Thumb = thumb
        if also_drawn:
            doc.pages[1].Resources.XObject = pikepdf.Dictionary(T=thumb)
            doc.pages[1].contents_add(b"q 300 0 0 400 100 100 cm /T Do Q")
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["rebuilt"] is also_drawn
    kept = pictures(tmp_path / "out.pdf")
    assert (300, 400) not in [image.size for image in kept]
    if also_drawn:
        assert dark(kept[1], 110, 300, 390, 680) > 0.98


def stamp(src: str, box: list[float], hidden: bool) -> None:
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        look = pikepdf.Stream(doc, b"q 100 0 0 100 0 0 cm /I Do Q", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 100, 100],
                              Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image_stream(doc, scan(LINES)))))
        doc.pages[0].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Stamp, Rect=box, F=2 if hidden else 4, AP=pikepdf.Dictionary(N=look)))])
        doc.save(src)


@pytest.mark.parametrize("hidden", [True, False])
@pytest.mark.parametrize("make", [lambda c: page(c, LINES), typed((72, 113, LINES[0][2]))])
def test_a_picture_stamp_over_the_number(tmp_path, reader, hidden, make):
    """A hidden one is left behind. One that shows is named, since its picture is not searched."""
    src = pdf(tmp_path / "scan.pdf", make)
    stamp(src, [100, 650, 300, 750], hidden)
    result = redact(src, tmp_path / "out.pdf")
    assert result["rebuilt"] is True and len(pictures(tmp_path / "out.pdf")) == 1
    assert result["verification"]["stampsNotChecked"] == ([] if hidden else [1])
    assert result["verification"]["verified"] is hidden


SPLIT = b"BT /F 12 Tf 0 0 Td (900) Tj 20 0 Td (-12-) Tj 20 0 Td (3456) Tj ET"
NESTED = b"BT /F 12 Tf (900-) Tj ET /N Do BT /F 12 Tf (3456) Tj ET"


def text_stamp(src: str, look: bytes, flag: int, box=(100, 670, 300, 700), index=0) -> None:
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        font = pikepdf.Dictionary(F=pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
        inner = doc.make_indirect(pikepdf.Stream(doc, b"BT /F 12 Tf (12-) Tj ET", Type=Name.XObject, Subtype=Name.Form,
                                                 BBox=[0, 0, 200, 30], Resources=pikepdf.Dictionary(Font=font)))
        form = pikepdf.Stream(doc, look, Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 200, 30],
                              Resources=pikepdf.Dictionary(Font=font, XObject=pikepdf.Dictionary(N=inner)))
        doc.pages[index].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Stamp, Rect=list(box), F=flag, AP=pikepdf.Dictionary(N=form)))])
        doc.save(src)


@pytest.mark.parametrize("make", [lambda c: page(c, LINES), typed((72, 113, LINES[0][2]))])
@pytest.mark.parametrize("look", [SPLIT, NESTED, b"BT /F 12 Tf [(900-12-) 0 (3456)] TJ ET"])
def test_a_stamp_that_spells_the_number(tmp_path, reader, make, look):
    src = pdf(tmp_path / "shown.pdf", make)
    text_stamp(src, look, 4)
    with pytest.raises(TextRedactionRefusal, match="also holds the text"):
        redact(src, tmp_path / "out.pdf")
    assert not (tmp_path / "out.pdf").exists()
    text_stamp(src, look, 2)
    result = redact(src, tmp_path / "out.pdf")
    assert result["rebuilt"] is True and result["verification"]["verified"] is True


def test_a_stamp_over_the_chosen_number_when_the_same_number_stays_elsewhere(tmp_path, reader):
    src = pdf(tmp_path / "two.pdf", typed((72, 113, SSN)), typed((72, 113, SSN)))
    text_stamp(src, SPLIT, 4, box=(72, 670, 272, 700))
    first = next(m for m in search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"] if m["pageIndex"] == 0)
    with pytest.raises(TextRedactionRefusal, match="also holds the text"):
        redact(src, tmp_path / "out.pdf", approved_match_ids=[first["matchId"]])


def choose_first(src: str) -> str:
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    return max(found, key=lambda m: m["boxesPdfPt"][0][1])["matchId"]


@pytest.mark.parametrize("still", [[(72, 100, SSN), (72, 300, SSN)], [(72, 100, SSN)]])
def test_the_wrong_one_of_two_the_same_was_covered(tmp_path, reader, still):
    """Both readable, or only the one that should have gone."""
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, [(72, 100, SSN), (72, 300, SSN)]))
    reader["lines"] = still
    with pytest.raises(TextRedactionRefusal, match="could still be read"):
        redact(src, tmp_path / "out.pdf", approved_match_ids=[choose_first(src)])


def test_a_new_number_is_reported_when_some_were_left_on_purpose(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, [(72, 100, SSN), (72, 300, OTHER)]))
    reader["lines"] = [(72, 300, OTHER), (72, 500, "900-55-1111")]
    check = redact(src, tmp_path / "out.pdf", approved_match_ids=[choose_first(src)])["verification"]
    assert check["verified"] is False and check["pictureMoreFound"] == [1]


@pytest.mark.parametrize("heading, size, large", [("Receipt", (300, 200), True), ("Receipt", (120, 90), False), ("", (100, 60), True)])
def test_an_unread_picture_is_named(tmp_path, reader, heading, size, large):
    def receipt(c):
        if heading:
            c.drawString(72, 700, heading)
        c.drawImage(ImageReader(scan(LINES)), 100, 200, *size)
        c.showPage()
    result = redact(pdf(tmp_path / "r.pdf", typed((72, 92, SSN)), receipt), tmp_path / "out.pdf")
    assert result["verification"]["verified"] is not large
    assert result["verification"]["pagesNotSearched"] == ([2] if large else [])
    assert result["smallPicturesNotSearched"] == ([] if large else [2])


def test_a_number_just_below_that_was_left_stays_readable(tmp_path, reader):
    """A table rule runs down through both rows."""
    image = scan([(72, 100, SSN)])
    pen = ImageDraw.Draw(image)
    small = ImageFont.truetype(str(FONT), round(6 * DOT))
    pen.text((72 * DOT, 116 * DOT), OTHER, font=small, fill="black")
    pen.line((100 * DOT, 60 * DOT, 100 * DOT, 200 * DOT), fill="black", width=3)

    def both(c):
        c.drawImage(ImageReader(image), 0, 0, WIDE, HIGH)
        for y, size, text in ((113, 14, SSN), (121.5, 6, OTHER)):
            layer = c.beginText(72, HIGH - y)
            layer.setTextRenderMode(3)
            layer.setFont("Helvetica", size)
            layer.textOut(text)
            c.drawText(layer)
        c.showPage()
    src = pdf(tmp_path / "ruled.pdf", both)
    reader["lines"] = [(72, 114, OTHER)]
    redact(src, tmp_path / "out.pdf", approved_match_ids=[choose_first(src)])
    [out] = pictures(tmp_path / "out.pdf")
    assert dark(out, 75, 103, 140, 113) > 0.98
    # Still small grey print, neither covered nor wiped.
    assert 0.02 < dark(out, 72, 117, 98, 122.5) < 0.3


def test_a_number_read_over_two_lines(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, [(72, 100, SSN), (72, 300, SSN)]))
    first = choose_first(src)
    reader["lines"] = [(72, 100, "900-12-"), (72, 116, "3456")]
    with pytest.raises(TextRedactionRefusal, match="could still be read"):
        redact(src, tmp_path / "out.pdf", approved_match_ids=[first])
    for i, (start, end) in enumerate((("900-98", "7654"), ("900-98-", "7654"), ("900-98", "-7654"))):
        reader["lines"] = [(72, 300, SSN), (72, 500, start), (72, 516, end)]
        check = redact(src, tmp_path / f"out{i}.pdf", approved_match_ids=[first])["verification"]
        assert check["verified"] is False and check["pictureMoreFound"] == [1]


def test_a_number_lying_over_one_that_is_staying_is_refused(tmp_path, reader):
    def both(c):
        c.drawImage(ImageReader(scan([(72, 100, SSN)])), 0, 0, WIDE, HIGH)
        for y, size, text in ((116, 14, SSN), (119, 6, OTHER)):
            layer = c.beginText(72, HIGH - y)
            layer.setTextRenderMode(3)
            layer.setFont("Helvetica", size)
            layer.textOut(text)
            c.drawText(layer)
        c.showPage()
    src = pdf(tmp_path / "over.pdf", both)
    with pytest.raises(TextRedactionRefusal, match="lies over text you left"):
        redact(src, tmp_path / "out.pdf", approved_match_ids=[choose_first(src)])


def test_empty_text_does_not_hide_an_unread_picture(tmp_path, reader):
    def receipt(c):
        c.drawImage(ImageReader(scan([(72, 400, OTHER)])), 100, 200, 100, 60)
        c.showPage()
    def unread(c):
        page(c, [(72, 400, OTHER)], read=False)
    src = pdf(tmp_path / "r.pdf", typed((72, 92, SSN)), receipt, unread)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        for one in doc.pages:
            one.contents_add(b"BT () Tj ( ) Tj 3 Tr () Tj ( ) Tj ET")
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["verification"]["pagesNotSearched"] == [2, 3] and result["scannedPages"] == []
    assert result["rebuilt"] is False


def test_a_choice_that_is_part_of_one_left_is_refused(tmp_path, reader):
    src = pdf(tmp_path / "part.pdf", typed((72, 92, SSN)))
    ask = {"terms": ["3456"], "patterns": ["ssn"]}
    whole = next(m for m in search_sensitive_text({"path": src, **ask})["matches"] if m["text"] == SSN)
    with pytest.raises(TextRedactionRefusal, match="lies over text you left"):
        redact(src, tmp_path / "out.pdf", approved_match_ids=[whole["matchId"]], **ask)


def test_a_longer_number_that_starts_the_same_may_stay(tmp_path, reader):
    src = pdf(tmp_path / "acct.pdf", lambda c: page(c, [(72, 100, "ACCT 123456"), (72, 300, "ACCT 12345678")]))
    ask = {"patterns": ["account"]}
    short = next(m for m in search_sensitive_text({"path": src, **ask})["matches"] if m["text"] == "ACCT 123456")
    reader["lines"] = [(72, 300, "ACCT 12345678")]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[short["matchId"]], **ask)
    assert result["verification"]["verified"] is True


@pytest.mark.parametrize("off", [-4, -2, 2, 3.5, 4])
def test_small_print_a_little_beside_its_text_layer(tmp_path, reader, off):
    """No digit may be left at either end, and the next word stays."""
    small = ImageFont.truetype(str(FONT), round(6 * DOT))
    image = Image.new("RGB", (1700, 2200), "white")
    pen = ImageDraw.Draw(image)
    pen.text((100 * DOT, 100 * DOT), SSN, font=small, fill="black")
    end = 100 + small.getlength(SSN) / DOT
    pen.text(((end + 8) * DOT, 100 * DOT), "wages", font=small, fill="black")

    def make(c):
        c.drawImage(ImageReader(image), 0, 0, WIDE, HIGH)
        layer = c.beginText(100 - off, HIGH - 105.6)
        layer.setTextRenderMode(3)
        layer.setFont("Helvetica", 6)
        layer.textOut(SSN)
        c.drawText(layer)
        c.showPage()
    redact(pdf(tmp_path / "small.pdf", make), tmp_path / "out.pdf")
    [out] = pictures(tmp_path / "out.pdf")
    assert dark(out, 100, 101.5, end, 105) > 0.98
    assert 0.05 < dark(out, end + 9, 101, end + 22, 106) < 0.6


def test_a_digit_read_beside_the_black_area_is_reported(tmp_path, reader):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, [(72, 100, SSN)]))
    reader["lines"] = [(154, 100, "6")]
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pictureNotRead"] == [1]


def test_a_copy_too_large_to_build_is_refused(tmp_path, reader, monkeypatch):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    monkeypatch.setattr(picture_redaction, "MAX_OUTPUT_BYTES", 1000)
    with pytest.raises(TextRedactionRefusal, match="too large or unusual"):
        redact(src, tmp_path / "out.pdf")
    assert not (tmp_path / "out.pdf").exists()


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_places_read_on_a_turned_page(turn):
    """The top left corner of the page as displayed, in the page's own points."""
    corner = picture_redaction._unturned([0, 0, 0.1, 0.1], turn, [10, 20, 610, 820])
    assert corner == pytest.approx({0: [10, 740, 70, 820], 90: [10, 20, 70, 100],
                                    180: [550, 20, 610, 100], 270: [550, 740, 610, 820]}[turn])


@pytest.mark.skipif(not ocr.available(), reason="no scan reader on this computer")
def test_with_the_real_scan_reader(tmp_path):
    lines = [*LINES, (72, 300, f"Spouse {OTHER}")]
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, lines))
    result = redact(src, tmp_path / "out.pdf")
    assert result["verification"]["verified"] is True and result["redactedMatchCount"] == 2
    lines = picture_redaction.read_page((tmp_path / "out.pdf").read_bytes(), 0)
    text = " ".join(word for line in lines for word, _ in line)
    assert "41,250" in text and "3456" not in text and "7654" not in text


@pytest.mark.parametrize("off", [4, 8, -6])
def test_the_number_is_blacked_out_where_it_is_seen(tmp_path, reader, off):
    """The text layer sits a line too high or too low. The page is read to find the number."""
    lines = [(72, 100, SSN), (72, 300, "Total wages shown on form")]
    src = pdf(tmp_path / "off.pdf", lambda c: page(c, lines, shift=off))
    reader["before"] = [(SSN, [72, HIGH - 114, 155, HIGH - 102])]
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"] is True
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 74, 103, 150, 113) > 0.98
    assert abs(dark(image, 72, 298, 250, 318) - dark(scan(lines), 72, 298, 250, 318)) < 0.03


@pytest.mark.parametrize("before", [None, [("something else", [72, 600, 155, 612])], [(SSN, [72, 300, 155, 312])]])
def test_a_number_not_seen_in_its_place_is_never_called_clean(tmp_path, reader, before):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    reader["before"] = before
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pictureNotRead"] == [1]


def test_part_of_a_word_is_blacked_out(tmp_path, reader):
    lines = [(72, 100, f"Employee/{SSN}")]
    src = pdf(tmp_path / "part.pdf", lambda c: page(c, lines))
    redact(src, tmp_path / "out.pdf")
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 150, 103, 205, 113) > 0.95 and dark(image, 72, 100, 110, 116) < 0.5


def test_a_picture_used_as_a_mask_counts(tmp_path, reader):
    src = pdf(tmp_path / "mask.pdf", typed((72, 113, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        group = doc.make_indirect(pikepdf.Stream(
            doc, b"612 0 0 792 0 0 cm /I Do", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 612, 792],
            Group=pikepdf.Dictionary(S=Name.Transparency, CS=Name.DeviceGray),
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image_stream(doc, scan(LINES).convert("L"))))))
        doc.pages[0].Resources.ExtGState = pikepdf.Dictionary(G=pikepdf.Dictionary(SMask=pikepdf.Dictionary(S=Name.Luminosity, G=group)))
        doc.pages[0].contents_add(b"q /G gs 0.5 g 0 0 612 792 re f Q", prepend=True)
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["rebuilt"] is True
    assert len(pictures(tmp_path / "out.pdf")) == 1


def test_a_stored_small_picture_is_known_however_it_is_packed(tmp_path, reader):
    src = pdf(tmp_path / "thumb.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        thumb = doc.make_indirect(pikepdf.Stream(doc, bytes(range(200)) * 50, Type=Name.XObject, Subtype=Name.Image, Width=100,
                                                 Height=100, ColorSpace=Name.DeviceGray, BitsPerComponent=8))
        doc.pages[0].Thumb = thumb
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(Unused=thumb)
        doc.save(src, compress_streams=False)
    assert redact(src, tmp_path / "out.pdf")["rebuilt"] is True


@pytest.mark.parametrize("names, message", [
    ("nine zero zero hyphen one two hyphen three four five six", "also holds the text"),
    ("g1 g2 g3 g4 g5 g6 g7 g8 g9", None),
])
def test_a_stamp_whose_letters_are_renamed(tmp_path, reader, names, message):
    """The first spells the number through its font. The second cannot be told, so it is named."""
    src = pdf(tmp_path / "stamp.pdf", typed((72, 113, SSN)))
    named = names.split()
    text_stamp(src, b"BT /F 12 Tf (" + bytes(range(65, 65 + len(named))) + b") Tj ET", 4, box=(72, 670, 272, 700))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots[0].AP.N.Resources.Font.F.Encoding = pikepdf.Dictionary(
            Type=Name.Encoding, Differences=pikepdf.Array([65, *(Name("/" + n) for n in named)]))
        doc.save(src)
    if message:
        with pytest.raises(TextRedactionRefusal, match=message):
            redact(src, tmp_path / "out.pdf")
    else:
        check = redact(src, tmp_path / "out.pdf")["verification"]
        assert check["verified"] is False and check["stampsNotChecked"] == [1]


def test_a_choice_inside_one_found_only_in_the_drawing_order_is_refused():
    from workpaper_engine.text_redaction import _same_spot
    digits = {"pageIndex": 0, "text": "123456", "boxesPdfPt": [[1, 1, 2, 2]], "charRange": [5, 11]}
    whole = {"pageIndex": 0, "text": "ACCT 123456", "boxesPdfPt": [], "charRange": [90, 101]}
    assert _same_spot(digits, whole) and _same_spot(whole, digits)
    assert not _same_spot(digits, {**whole, "pageIndex": 1}) and not _same_spot(digits, {**whole, "text": "ACCT 999888"})


def hide(c, x, y, text):
    run = c.beginText(x, HIGH - y)
    run.setTextRenderMode(3)
    run.setFont("Helvetica", 10)
    run.textOut(text)
    c.saveState()
    c.drawText(run)
    c.restoreState()


def test_hidden_text_away_from_a_picture_does_not_make_it_read(tmp_path, reader):
    def receipt(c):
        hide(c, 72, 40, "indexed header")
        c.drawImage(ImageReader(scan(LINES)), 100, 200, 300, 300)
        c.showPage()
    result = redact(pdf(tmp_path / "r.pdf", typed((72, 92, SSN)), receipt), tmp_path / "out.pdf")
    assert result["scannedPages"] == [] and result["verification"]["pagesNotSearched"] == [2]


def test_hidden_text_elsewhere_does_not_turn_a_typed_page_into_a_picture(tmp_path, reader):
    def make(c):
        hide(c, 72, 760, "indexword")
        typed((72, 92, f"Number {SSN} wages"))(c)
    result = redact(pdf(tmp_path / "t.pdf", make), tmp_path / "out.pdf")
    assert result["rebuilt"] is False and result["verification"]["verified"] is True


def test_an_attached_file_named_after_the_number_is_not_repeated(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.attachments[f"{SSN}.txt"] = SSN.encode()
        doc.attachments["notes.txt"] = SSN.encode()
        doc.save(src)
    with pytest.raises(TextRedactionRefusal) as caught:
        redact(src, tmp_path / "out.pdf")
    assert SSN not in str(caught.value) and "2 attached files (notes.txt and others) contain" in str(caught.value)
