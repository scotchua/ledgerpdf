"""Search and redact on pages that are pictures. All numbers here are made up."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Name
from PIL import Image, ImageChops, ImageDraw, ImageFont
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


@pytest.fixture
def reader(monkeypatch):
    """Stands in for the scan reader, so these run the same everywhere."""
    said = {"lines": [(72, 700, "nothing left")]}

    def read(_data, _index):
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
    assert result["redrawnPages"] == [1] and result["rasterizedPages"] == 1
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


def test_a_page_of_real_text_is_not_turned_into_a_picture(tmp_path, reader):
    def text(c):
        c.setFont("Helvetica", 14)
        c.drawString(72, 700, f"Number {SSN} wages")
        c.drawImage(ImageReader(Image.new("RGB", (40, 40), "red")), 72, 60, 40, 40)
        c.showPage()
    src = pdf(tmp_path / "mixed.pdf", text, lambda c: page(c, LINES))
    result = redact(src, tmp_path / "out.pdf")
    assert result["redrawnPages"] == [2]
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        words = doc[0].get_textpage().get_text_range()
    assert "wages" in words and SSN not in words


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
    assert found["scannedPages"] == [1] and found["pagesNotSearched"] == []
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
    assert redact(src, tmp_path / "out.pdf")["redrawnPages"] == [1]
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
    assert redact(src, tmp_path / "out.pdf")["redrawnPages"] == [1]
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 122, 103, 190, 111) > 0.98


def test_a_picture_listed_by_another_page_does_not_keep_the_number(tmp_path, reader):
    """Two pages may share one list of pictures, although each shows only its own."""
    src = pdf(tmp_path / "shared.pdf", lambda c: page(c, LINES), lambda c: page(c, [(72, 100, "Second page")]))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        both = pikepdf.Dictionary()
        for one in doc.pages:
            for key, value in one.Resources.XObject.items():
                both[key] = value
        shared = doc.make_indirect(both)
        for one in doc.pages:
            one.Resources.XObject = shared
        doc.save(src)
    redact(src, tmp_path / "out.pdf")
    original = scan(LINES)
    for image in pictures(tmp_path / "out.pdf"):
        if image.size == original.size:
            assert ImageChops.difference(image, original).getbbox() is not None
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        assert dark(doc[1].render(scale=2).to_pil(), 72, 98, 160, 118) > 0.05


def test_a_stored_small_picture_of_the_page_goes_too(tmp_path, reader):
    def text(c):
        c.drawString(72, 700, f"Number {SSN} wages")
        c.showPage()
    src = pdf(tmp_path / "thumb.pdf", text)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        coded = BytesIO()
        Image.new("L", (30, 40), 90).save(coded, "JPEG")
        doc.pages[0].Thumb = pikepdf.Stream(doc, coded.getvalue(), Width=30, Height=40, ColorSpace=Name.DeviceGray,
                                           BitsPerComponent=8, Filter=Name.DCTDecode)
        doc.save(src)
    redact(src, tmp_path / "out.pdf")
    with pikepdf.open(tmp_path / "out.pdf") as doc:
        assert "/Thumb" not in doc.pages[0].obj


def test_a_scan_used_again_on_another_page_is_refused(tmp_path, reader):
    image = scan(LINES)

    def small(c):
        c.drawImage(ImageReader(image), 100, 100, 122, 158)
        c.showPage()
    src = pdf(tmp_path / "again.pdf", lambda c: page(c, LINES, picture=image), small)
    with pytest.raises(TextRedactionRefusal, match="also used on page 2"):
        redact(src, tmp_path / "out.pdf")
    assert not (tmp_path / "out.pdf").exists()


def stamp(src: str, box: list[float], hidden: bool) -> None:
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        coded = BytesIO()
        scan(LINES).save(coded, "JPEG")
        image = pikepdf.Stream(doc, coded.getvalue(), Type=Name.XObject, Subtype=Name.Image, Width=1700, Height=2200,
                               ColorSpace=Name.DeviceRGB, BitsPerComponent=8, Filter=Name.DCTDecode)
        look = pikepdf.Stream(doc, b"q 100 0 0 100 0 0 cm /I Do Q", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 100, 100],
                              Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image)))
        doc.pages[0].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Stamp, Rect=box, F=2 if hidden else 4, AP=pikepdf.Dictionary(N=look)))])
        doc.save(src)


@pytest.mark.parametrize("hidden", [True, False])
def test_a_stamp_that_holds_a_picture(tmp_path, reader, hidden):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    stamp(src, [400, 100, 500, 200], hidden)
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["stampsNotChecked"] == [1]
    stamp(src, [100, 650, 300, 750], hidden)
    with pytest.raises(TextRedactionRefusal, match="stamp or mark on page 1"):
        redact(src, tmp_path / "over.pdf")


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


@pytest.mark.parametrize("typed", [True, False])
def test_a_small_unread_picture_is_named(tmp_path, reader, typed):
    def text(c):
        c.drawString(72, 700, f"Number {SSN} wages")
        c.showPage()

    def receipt(c):
        if typed:
            c.drawString(72, 700, "Receipt")
        c.drawImage(ImageReader(scan(LINES)), 100, 200, 300 if typed else 100, 200 if typed else 60)
        c.showPage()
    check = redact(pdf(tmp_path / "r.pdf", text, receipt), tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pagesNotSearched"] == [2]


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
