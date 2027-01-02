"""Search and redact on pages that are pictures. All numbers here are made up."""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Name
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
import pypdfium2 as pdfium
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine import ocr, picture_redaction, text_redaction
from workpaper_engine.text_redaction import TextRedactionRefusal, redact_sensitive_text, search_sensitive_text

FONT = Path(__file__).resolve().parents[2] / "tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf"
SKIPPED_PRINT = picture_redaction.skipped_print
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

    def read(data, index, turned=None):
        words = layer(data, index)
        if words:
            if said["before"] == "as the text layer says":
                return [[(*word[:2], True) for word in words]]
            return said["before"] and [[(text, box, True)] for text, box in said["before"]]
        if said["lines"] is None:
            return None
        return [[(text, [x, HIGH - y - 16, x + 80, HIGH - y], True)] for x, y, text in said["lines"]]
    monkeypatch.setattr(picture_redaction, "read_page", read)
    # The stand-in does not read the whole page, so most of it would count as skipped.
    monkeypatch.setattr(picture_redaction, "skipped_print", lambda *_: False)
    return said


#: The file each copy was made from.
MADE: dict[str, str] = {}


def redact(src, out, **more):
    result = redact_sensitive_text({"path": src, "output_path": str(out), "patterns": ["ssn"], **more})
    MADE[str(out)] = str(src)
    only_pictures(out)
    return result


def only_pictures(path) -> None:
    """Every copy is a new file with one picture to a page, words for searching over it, and nothing else."""
    with pikepdf.open(path) as doc:
        assert set(doc.Root.keys()) == {"/Type", "/Pages"} and "/Info" not in doc.trailer
        known = {doc.Root.objgen, doc.Root.Pages.objgen}
        for one in doc.pages:
            assert set(one.obj.keys()) <= {"/Type", "/Parent", "/MediaBox", "/Rotate", "/UserUnit", "/Resources", "/Contents", "/WPT_SearchableCopy"}
            assert set(one.Resources.keys()) <= {"/XObject", "/Font"} and list(one.Resources.XObject.keys()) == ["/Page"]
            steps = [str(op) for _, op in pikepdf.parse_content_stream(one)]
            assert steps.count("Do") == 1 and set(steps) <= {"q", "Q", "cm", "Do", "BT", "ET", "Tf", "Tr", "Tz", "Tm", "Tj"}
            assert all(int(v[0]) == 3 for v, op in pikepdf.parse_content_stream(one) if str(op) == "Tr")
            known |= {one.obj.objgen, one.Contents.objgen, one.Resources.XObject.Page.objgen, *(f.objgen for f in (one.Resources.get("/Font") or {}).values()),
                      *(f.ToUnicode.objgen for f in (one.Resources.get("/Font") or {}).values() if "/ToUnicode" in f)}
        assert {o.objgen for o in doc.objects} == known


def left(path, index=0) -> str:
    """The typed words a person still sees on a page of a copy: those of the old page that are not under black."""
    with pikepdf.open(path) as doc:
        image = pikepdf.PdfImage(doc.pages[index].Resources.XObject.Page).as_pil_image().convert("L")
        x0, y0, x1, y1 = (float(v) for v in doc.pages[index].MediaBox)
    sx, sy, out = image.width / (x1 - x0), image.height / (y1 - y0), ""
    with pdfium.PdfDocument(MADE[str(path)]) as doc:
        text = doc[index].get_textpage()
        for i, ch in enumerate(picture_redaction.characters(text)):
            l, b, r, top = text.get_charbox(i, loose=True)
            area = [round((l - x0) * sx), round((y1 - top) * sy), round((r - x0) * sx), round((y1 - b) * sy)]
            if ch.isspace() or area[0] >= area[2] or area[1] >= area[3]:
                out += ch
                continue
            spot = image.crop(area)
            # Not under black, and not wiped either.
            if sum(spot.histogram()[:60]) < 0.55 * spot.width * spot.height and spot.getextrema()[0] < 160:
                out += ch
    return out


LINES = [(72, 100, f"Number {SSN} wages"), (72, 200, "Box 1 41,250.00")]


@pytest.mark.parametrize("shift, strips", [(0, 1), (3, 1), (-3, 1), (0, 9)])
def test_the_number_leaves_the_picture_and_the_old_picture_leaves_the_file(tmp_path, reader, shift, strips):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES, shift=shift, strips=strips))
    result = redact(src, tmp_path / "out.pdf")
    assert result["verification"]["verified"] is True, result["verification"]
    assert result["rasterizedPages"] == 1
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
            c.drawImage(ImageReader(Image.radial_gradient("L").resize((40, 40))), 72, 60, 40, 40)
        c.showPage()
    return make


def test_a_typed_page_becomes_a_picture_that_can_be_searched(tmp_path, reader):
    src = pdf(tmp_path / "text.pdf", typed((72, 92, f"Number {SSN} wages"), logo=True), lambda c: page(c, [(72, 100, "No number here")]))
    result = redact(src, tmp_path / "out.pdf")
    assert result["rasterizedPages"] == 2
    assert result["smallPicturesNotSearched"] == [1] and result["scannedPages"] == [2]
    assert result["verification"]["verified"] is True and result["verification"]["notSearchable"] == []
    assert "wages" in left(tmp_path / "out.pdf") and "3456" not in left(tmp_path / "out.pdf")
    # The words come from what was read in the new picture.
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        assert [one.get_textpage().get_text_range().split() for one in doc] == [["nothing", "left"]] * 2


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
    assert result["rasterizedPages"] == 3 and result["verification"]["verified"] is True
    with pikepdf.open(tmp_path / "out.pdf") as doc:
        assert set(doc.Root.keys()) == {"/Type", "/Pages"} and "/Info" not in doc.trailer
        assert len(doc.objects) == 2 + 3 * 3 + 1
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
    assert result["verification"]["verified"] is True, result["verification"]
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
    redact(src, tmp_path / "out.pdf")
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
    redact(src, tmp_path / "out.pdf")
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 122, 103, 190, 111) > 0.98


def all_text(path) -> str:
    """What is left on every page of a copy."""
    with pdfium.PdfDocument(path) as doc:
        count = len(doc)
    return "\n".join(left(path, i) for i in range(count))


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
    redact(src, tmp_path / "out.pdf")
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
    assert len(pictures(tmp_path / "out.pdf")) == 1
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
    for flag, count in ((4, 2), (2, 1)):
        text_stamp(src, look, flag, box=(100, 370, 300, 400))
        result = redact(src, tmp_path / f"out{flag}.pdf")
        assert result["verification"]["verified"] is True and result["redactedMatchCount"] == count
        [image] = pictures(tmp_path / f"out{flag}.pdf")
        assert dark(image, 101, 393, 299, 421) == pytest.approx(1 if flag == 4 else 0, abs=0.01)


def test_a_number_only_in_a_form_box_is_found(tmp_path, reader):
    src = pdf(tmp_path / "form.pdf", typed((72, 92, "Your social security number")))
    with_fields(src, lambda doc: [field(doc, SSN, (72, 600, 272, 620), V=SSN)])
    [match] = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    assert match["boxesPdfPt"] == [[72, 600, 272, 620]]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[match["matchId"]])
    assert result["verification"]["verified"] is True, result["verification"]
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 73, 173, 271, 191) > 0.99 and dark(image, 72, 80, 250, 95) > 0.02


def test_a_form_box_that_was_left_keeps_its_number(tmp_path, reader):
    src = pdf(tmp_path / "form.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, OTHER, (72, 600, 272, 620), V=OTHER)])
    chosen = [m["matchId"] for m in search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"] if m["text"] == SSN]
    redact(src, tmp_path / "out.pdf", approved_match_ids=chosen)
    [image] = pictures(tmp_path / "out.pdf")
    assert 0.02 < dark(image, 72, 172, 160, 192) < 0.5 and "9" not in left(tmp_path / "out.pdf")


def test_a_stored_number_nobody_was_shown(tmp_path, reader):
    """In a link's address. It is not on a page, so it cannot be chosen, but it does not stay either."""
    src = pdf(tmp_path / "link.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots = pikepdf.Array([pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=[72, 300, 172, 320],
            A=pikepdf.Dictionary(S=Name.URI, URI="https://example.com/?id=900987654"))])
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


def test_a_stamp_over_the_chosen_number_when_the_same_number_stays_elsewhere(tmp_path, reader):
    src = pdf(tmp_path / "two.pdf", typed((72, 113, SSN)), typed((72, 113, SSN)))
    text_stamp(src, SPLIT, 4, box=(72, 670, 272, 700))
    first = next(m for m in search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"] if m["pageIndex"] == 0)
    with pytest.raises(TextRedactionRefusal, match="lies over text you left"):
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
    assert result["verification"]["verified"] is True, result["verification"]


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
    text = " ".join(word for line in lines for word, *_ in line)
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
    redact(src, tmp_path / "out.pdf")
    assert len(pictures(tmp_path / "out.pdf")) == 1


def test_a_stored_small_picture_is_known_however_it_is_packed(tmp_path, reader):
    src = pdf(tmp_path / "thumb.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        thumb = doc.make_indirect(pikepdf.Stream(doc, bytes(range(200)) * 50, Type=Name.XObject, Subtype=Name.Image, Width=100,
                                                 Height=100, ColorSpace=Name.DeviceGray, BitsPerComponent=8))
        doc.pages[0].Thumb = thumb
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(Unused=thumb)
        doc.save(src, compress_streams=False)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("names, found", [
    ("nine zero zero hyphen one two hyphen three four five six", True),
    ("g1 g2 g3 g4 g5 g6 g7 g8 g9", False),
])
def test_a_stamp_whose_letters_are_renamed(tmp_path, reader, names, found):
    """The first spells the number through its font. The second cannot be told, so it is named."""
    src = pdf(tmp_path / "stamp.pdf", typed((72, 113, SSN)))
    named = names.split()
    text_stamp(src, b"BT /F 12 Tf (" + bytes(range(65, 65 + len(named))) + b") Tj ET", 4, box=(72, 670, 272, 700))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots[0].AP.N.Resources.Font.F.Encoding = pikepdf.Dictionary(
            Type=Name.Encoding, Differences=pikepdf.Array([65, *(Name("/" + n) for n in named)]))
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1 + found and result["verification"]["verified"] is found
    assert result["verification"]["stampsNotChecked"] == ([] if found else [1])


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
    assert result["verification"]["verified"] is True, result["verification"]


def test_attached_files_are_left_out_of_the_copy(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.attachments[f"return_{SSN}.txt"] = SSN.encode()
        doc.attachments["notes.txt"] = SSN.replace("-", "\u2013").encode()
        for name in ("/AF",):
            doc.Root[name] = pikepdf.Array([doc.attachments["notes.txt"].obj])
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["attachmentsRemoved"] == 2 and result["verification"]["verified"] is True


def test_two_of_the_same_on_close_lines(tmp_path, reader):
    """Every reading is nearer to the wrong line of the text layer. The spacing says which is which."""
    lines = [(72, 100, SSN), (72, 120, SSN)]
    src = pdf(tmp_path / "two.pdf", lambda c: page(c, lines, shift=12))
    reader["before"] = [(SSN, [72, HIGH - y - 14, 155, HIGH - y - 2]) for y in (100, 120)]
    reader["lines"] = [(72, 120, SSN)]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[choose_first(src)])
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 74, 103, 150, 113) > 0.98 and dark(image, 74, 123, 150, 133) < 0.5
    assert result["verification"]["pictureNotRead"] == []


def test_one_of_two_the_same_was_not_seen(tmp_path, reader):
    lines = [(72, 100, SSN), (72, 120, SSN)]
    src = pdf(tmp_path / "two.pdf", lambda c: page(c, lines))
    reader["before"] = [(SSN, [72, HIGH - 134, 155, HIGH - 122])]
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"] is False


def test_pieces_far_apart_are_not_one_number(tmp_path, reader):
    src = pdf(tmp_path / "far.pdf", lambda c: page(c, [(72, 100, SSN), (400, 700, "3456")]))
    reader["before"] = [("900-12-", [72, HIGH - 114, 125, HIGH - 102]), ("3456", [400, HIGH - 714, 430, HIGH - 702])]
    result = redact(src, tmp_path / "out.pdf")
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 400, 702, 430, 714) < 0.5 and result["verification"]["pictureNotRead"] == [1]


def test_a_doubtful_reading_is_never_called_clean(tmp_path, reader, monkeypatch):
    src = pdf(tmp_path / "doubt.pdf", lambda c: page(c, LINES))
    sure = picture_redaction.read_page
    monkeypatch.setattr(picture_redaction, "read_page", lambda d, i: [
        [(w, box, SSN not in w) for w, box, _ in line] for line in sure(d, i)])
    assert redact(src, tmp_path / "out.pdf")["verification"]["pictureNotRead"] == [1]


def field(doc, value, box, **more):
    font = pikepdf.Dictionary(F=pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    look = pikepdf.Stream(doc, b"BT /F 12 Tf (" + str(value).encode() + b") Tj ET", Type=Name.XObject, Subtype=Name.Form,
                          BBox=[0, 0, box[2] - box[0], box[3] - box[1]], Resources=pikepdf.Dictionary(Font=font))
    return doc.make_indirect(pikepdf.Dictionary(
        Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T=f"f{box[0]}", Rect=list(box), F=4, AP=pikepdf.Dictionary(N=look), **more))


def with_fields(src, make):
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        fields = make(doc)
        doc.pages[0].Annots = pikepdf.Array(fields)
        doc.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array(fields))
        doc.save(src)


@pytest.mark.parametrize("value", [SSN, SSN.replace("-", ""), pikepdf.String(b"\xfe\xff" + SSN.encode("utf-16-be"))])
def test_a_form_box_does_not_keep_the_number(tmp_path, reader, value):
    src = pdf(tmp_path / "form.pdf", typed((72, 113, SSN)))
    with_fields(src, lambda doc: [field(doc, "x", (300, 300, 400, 320), V=value, DV=value)])
    result = redact(src, tmp_path / "out.pdf")
    with pikepdf.open(tmp_path / "out.pdf") as doc:
        kept = [str(o.get(k)) for o in doc.objects if isinstance(o, pikepdf.Dictionary) for k in ("/V", "/DV") if o.get(k) is not None]
    assert not any("3456" in k for k in kept) and result["verification"]["verified"] is True


@pytest.mark.parametrize("over", [True, False])
def test_a_number_split_over_three_form_boxes(tmp_path, reader, over):
    src = pdf(tmp_path / "three.pdf", typed((72, 113, SSN)))
    low = 670 if over else 300
    with_fields(src, lambda doc: [field(doc, v, (x, low, x + 30, low + 20), V=v) for v, x in (("900", 72), ("12", 104), ("3456", 136))])
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 2 and result["verification"]["verified"] is True


def test_a_stamp_whose_letter_table_lies(tmp_path, reader):
    src = pdf(tmp_path / "stamp.pdf", typed((72, 113, "Name " + SSN)))
    text_stamp(src, b"BT /F 12 Tf (ABC) Tj ET", 4, box=(300, 300, 400, 330))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        font = doc.pages[0].Annots[0].AP.N.Resources.Font.F
        font.Encoding = pikepdf.Dictionary(Type=Name.Encoding, Differences=pikepdf.Array([65, Name.nine, Name.zero, Name.one]))
        font.ToUnicode = doc.make_stream(b"1 beginbfrange <41> <43> <0041> endbfrange")
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["stampsNotChecked"] == [1]


@pytest.mark.parametrize("own, content", [(False, b"612 0 0 792 0 0 cm /I Do"), (True, b"BT /F 14 Tf 72 680 Td (900) Tj (-12-) Tj (3456) Tj ET")])
def test_a_mask_that_shows_words_any_way(tmp_path, reader, own, content):
    src = pdf(tmp_path / "mask.pdf", typed((72, 113, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        group = doc.make_indirect(pikepdf.Stream(
            doc, content, Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 612, 792],
            Group=pikepdf.Dictionary(S=Name.Transparency, CS=Name.DeviceGray)))
        if own:
            group.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F=pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)))
        else:
            doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, scan(LINES).convert("L")))
        doc.pages[0].Resources.ExtGState = pikepdf.Dictionary(G=pikepdf.Dictionary(SMask=pikepdf.Dictionary(S=Name.Luminosity, G=group)))
        doc.pages[0].contents_add(b"q /G gs 0.5 g 0 0 612 792 re f Q", prepend=True)
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("again", [False, True])
def test_the_black_box_lands_on_the_words_when_the_page_moves_its_origin(tmp_path, reader, again):
    def moved(c):
        c.setFont("Helvetica", 14)
        c.translate(0, 250)
        c.drawString(72, 100, SSN)
        c.drawString(72, 350, OTHER)
        c.showPage()
    src = pdf(tmp_path / "moved.pdf", moved, *([lambda c: page(c, LINES)] if again else []))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        body = doc.pages[0].Contents.read_bytes()
        doc.pages[0].Contents = doc.make_stream(body.strip().removeprefix(b"q").removesuffix(b"Q"))
        doc.save(src)
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    ids = [m["matchId"] for m in found if m["text"] == SSN]
    reader["lines"] = [(72, HIGH - 600 - 14, OTHER)]
    redact(src, tmp_path / "out.pdf", approved_match_ids=ids)
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        shown = doc[0].render(scale=2).to_pil().convert("RGB")
    assert dark(shown, 74, HIGH - 359, 150, HIGH - 352) > 0.95 and dark(shown, 74, HIGH - 609, 150, HIGH - 602) < 0.5


def test_two_receipts_side_by_side_and_one_was_read(tmp_path, reader):
    def both(c):
        half = scan(LINES).crop((0, 0, 850, 1100))
        c.drawImage(ImageReader(half), 50, 300, 200, 280)
        c.drawImage(ImageReader(half), 250, 300, 250, 280)
        hide(c, 60, 400, "left receipt")
        c.showPage()
    result = redact(pdf(tmp_path / "r.pdf", typed((72, 92, SSN)), both), tmp_path / "out.pdf")
    assert result["scannedPages"] == [2] and result["verification"]["pagesNotSearched"] == [2]


def test_hidden_letter_on_the_same_line(tmp_path, reader):
    def make(c):
        hide(c, 50, 92, "i")
        typed((200, 92, f"Number {SSN} wages"))(c)
    redact(pdf(tmp_path / "t.pdf", make), tmp_path / "out.pdf")


@pytest.mark.parametrize("text", ["900\u201312\u20133456", "900 12 3456", "900.12.3456", "900123456", "id_900-12-3456", "9 0 0 1 2 3 4 5 6", "9 0 0 - 1 2 - 3 4 5 6"])
def test_ways_a_number_is_printed(text):
    from workpaper_engine.text_redaction import BUILTIN_PATTERNS, LOOKALIKES
    assert BUILTIN_PATTERNS["ssn"].search(text.translate(LOOKALIKES))


@pytest.mark.parametrize("text", ["41,250.00", "1900123456", "900-12-34567", "Form 1040 2026"])
def test_things_that_are_not_a_number(text):
    from workpaper_engine.text_redaction import BUILTIN_PATTERNS
    assert not BUILTIN_PATTERNS["ssn"].search(text)


def test_a_name_in_capitals_is_found_and_removed(tmp_path, reader):
    src = pdf(tmp_path / "name.pdf", typed((72, 92, "PAT  EXAMPLE and Pat Example")))
    result = redact(src, tmp_path / "out.pdf", patterns=[], terms=["pat example"])
    assert result["redactedMatchCount"] == 2
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        assert "example" not in doc[0].get_textpage().get_text_range().lower()


def test_digits_spread_over_boxes_are_removed(tmp_path, reader):
    def comb(c):
        c.setFont("Courier", 12)
        for i, digit in enumerate(SSN.replace("-", "")):
            c.drawString(300 + 14.4 * i, 700, digit)
        c.drawString(72, 600, "Wages 41,250.00")
        c.showPage()
    src = pdf(tmp_path / "comb.pdf", comb)
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1
    still = left(tmp_path / "out.pdf")
    assert "41,250.00" in still and not any(d in still.replace("41,250.00", "") for d in "3469")


def test_more_matches_than_can_be_kept_are_refused(tmp_path, reader, monkeypatch):
    from workpaper_engine import text_redaction
    monkeypatch.setattr(text_redaction, "MAX_MATCHES", 2)
    src = pdf(tmp_path / "many.pdf", typed(*((72, 92 + 20 * i, SSN) for i in range(3))))
    with pytest.raises(TextRedactionRefusal, match="more than 2 matches"):
        redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("seen", ["900-98-/654", "9OO-98-7654", "900-98-76S4", "900 98-7G54", "900~98~7654"])
def test_a_number_the_scan_reader_got_slightly_wrong_is_still_found(tmp_path, reader, seen):
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, [(72, 100, seen), (72, 200, "Box 12-31 41,250.00")]))
    [match] = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    assert match["text"] == seen
    redact(src, tmp_path / "out.pdf")
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 74, 104, 138, 112) > 0.94 and dark(image, 72, 200, 180, 216) < 0.5
    assert not search_sensitive_text({"path": pdf(tmp_path / "typed.pdf", typed((72, 92, "Part 9OO-98-7GSA"))), "patterns": ["ssn"]})["matches"]


def test_print_the_reader_skipped_is_reported(tmp_path, reader, monkeypatch):
    """The scan's text layer never had the second number, and the reader does not see it either."""
    def make(c):
        c.drawImage(ImageReader(scan([(72, 100, "Wages 41,250.00"), (72, 300, OTHER)])), 0, 0, WIDE, HIGH)
        hide(c, 72, 113, "Wages 41,250.00")
        c.showPage()
    monkeypatch.setattr(picture_redaction, "skipped_print", SKIPPED_PRINT)
    src = pdf(tmp_path / "part.pdf", typed((72, 92, SSN)), make)
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["verified"] is False and check["pictureNotRead"] == [2]


def test_a_number_the_old_text_layer_missed_is_reported(tmp_path, reader):
    lines = [(72, 100, "Wages 41,250.00")]
    src = pdf(tmp_path / "old.pdf", typed((72, 92, SSN)), lambda c: page(c, lines))
    real = picture_redaction.read_page
    picture_redaction.read_page = lambda d, i: [*real(d, i), [(OTHER, [72, 480, 155, 492], True)]] if i else real(d, i)
    try:
        check = redact(src, tmp_path / "out.pdf")["verification"]
    finally:
        picture_redaction.read_page = real
    assert check["verified"] is False and check["pictureMoreFound"] == [2]


def test_an_unsure_word_beside_an_exact_blackout_is_no_scrap():
    black, removed = [[100, 100, 180, 112]], [picture_redaction.squeezed(SSN)]
    assert picture_redaction.scraps([[("wag?s", [184, 101, 210, 111], False)]], black, removed)
    assert not picture_redaction.scraps([[("wag?s", [184, 101, 210, 111], False)]], black, removed, False)
    assert picture_redaction.scraps([[("56", [178, 101, 190, 111], False)]], black, removed, False)


def test_letters_made_out_of_solid_black_are_not_scraps():
    black = [[100, 100, 180, 112]]
    assert not picture_redaction.scraps([[("SEE", [110, 101, 140, 111], False)]], black, [picture_redaction.squeezed(SSN)])
    assert picture_redaction.scraps([[("6", [178, 101, 186, 111], True)]], black, [picture_redaction.squeezed(SSN)])
    assert picture_redaction.scraps([[("b", [181, 101, 187, 111], False)]], black, [picture_redaction.squeezed(SSN)])


@pytest.mark.parametrize("tops", [(603.5, 602.5, 603.5), (600, 600, 600)])
def test_boxes_a_little_out_of_line_still_make_one_number(tmp_path, reader, tops):
    src = pdf(tmp_path / "three.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, v, (x, y, x + 30, y + 20), V=v) for (v, x), y in zip((("900", 72), ("12", 104), ("3456", 136)), tops)])
    result = redact(src, tmp_path / "out.pdf", patterns=[], terms=[SSN, "900 12 3456"])
    assert result["redactedMatchCount"] == 2
    [image] = pictures(tmp_path / "out.pdf")
    assert all(dark(image, x + 1, HIGH - y - 19, x + 29, HIGH - y - 1) > 0.98 for x, y in zip((72, 104, 136), tops))


def test_a_number_partly_printed_and_partly_typed_in(tmp_path, reader):
    src = pdf(tmp_path / "acct.pdf", typed((72, 92, "ACCT 123456789"), (72, 192, "ACCT")))
    with_fields(src, lambda doc: [field(doc, "987654321", (112, 595, 232, 612), V="987654321")])
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert result["redactedMatchCount"] == 2 and result["verification"]["verified"] is True
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 113, 181, 231, 196) > 0.98


def test_a_short_word_inside_a_longer_one_is_listed_once(tmp_path, reader):
    src = pdf(tmp_path / "part.pdf", typed((72, 92, f"Number {SSN}")))
    assert len(search_sensitive_text({"path": src, "terms": [SSN[4:7]]})["matches"]) == 1


def test_a_number_read_with_doubt_and_wrong_is_pointed_out(tmp_path):
    src = pdf(tmp_path / "doubt.pdf", typed((72, 92, "Name"), (72, 192, SSN), (72, 292, "8,175.00")))
    data = Path(src).read_bytes()
    wrong = [[("Name", [70, 695, 110, 712], True)], [("9OO-12-34S6", [70, 595, 150, 612], False)], [("8,175.00", [70, 495, 130, 512], False)]]
    assert SKIPPED_PRINT(data, 0, wrong, []) is True
    wrong[1] = [(SSN, [70, 595, 150, 612], True)]
    assert SKIPPED_PRINT(data, 0, wrong, []) is False


def test_boxes_far_apart_are_not_one_number(tmp_path, reader):
    src = pdf(tmp_path / "row.pdf", typed((72, 92, "Nothing here")))
    with_fields(src, lambda doc: [field(doc, v, (x, 600, x + 30, 620), V=v) for v, x in (("125", 32), ("10", 280), ("2026", 505))])
    assert search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"] == []


def test_a_plain_nine_digit_ein(tmp_path, reader):
    src = pdf(tmp_path / "ein.pdf", typed((72, 92, "EIN 98-7654321"), (72, 192, "Paid 1,998,765.43 and 45,000.00"), (72, 206, "3456789 units")))
    with_fields(src, lambda doc: [field(doc, "987654321", (72, 500, 172, 520), V="987654321")])
    assert len(search_sensitive_text({"path": src, "patterns": ["ein"]})["matches"]) == 2


@pytest.mark.parametrize("how", ["cropped", "covered"])
def test_a_picture_that_only_looks_blank_is_named(tmp_path, reader, how):
    def make(c):
        c.saveState()
        if how == "cropped":
            clip = c.beginPath()
            clip.rect(300, 80, 60, 40)
            c.clipPath(clip, stroke=0)
        c.drawImage(ImageReader(scan(LINES)), 0, 0, WIDE, HIGH)
        c.restoreState()
        if how == "covered":
            c.setFillColorRGB(1, 1, 1)
            c.rect(0, 0, WIDE, HIGH, stroke=0, fill=1)
            c.setFillColorRGB(0, 0, 0)
        typed((72, 600, SSN))(c)
    result = redact(pdf(tmp_path / "crop.pdf", make), tmp_path / "out.pdf")
    assert dark(pictures(tmp_path / "out.pdf")[0], 72, 90, 300, 120) == 0
    assert result["verification"]["pagesNotSearched"] == [1] and result["verification"]["verified"] is False


def test_words_that_only_look_alike_are_left(tmp_path, reader):
    src = pdf(tmp_path / "pat.pdf", typed((72, 92, "PAT EXAMPLE"), (72, 192, "Reference PATEXAMPLE")))
    [match] = search_sensitive_text({"path": src, "terms": ["pat example"]})["matches"]
    result = redact(src, tmp_path / "out.pdf", patterns=[], terms=["pat example"], approved_match_ids=[match["matchId"]])
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        shown = doc[0].render(scale=2).to_pil().convert("RGB")
    assert dark(shown, 72, 181, 220, 194) > 0.05 and result["verification"]["verified"] is True
    assert dark(shown, 74, 83, 150, 90) > 0.95


def test_letters_beside_a_removed_name_do_not_move(tmp_path, reader):
    text = f"WILLIAM W WASHINGTON {SSN}"
    src = pdf(tmp_path / "move.pdf", typed((72, 92, text)))
    found = search_sensitive_text({"path": src, "patterns": ["ssn"], "terms": ["William W Washington"]})["matches"]
    ids = [m["matchId"] for m in found if m["text"] != SSN]
    redact(src, tmp_path / "out.pdf", terms=["William W Washington"], approved_match_ids=ids)
    assert left(tmp_path / "out.pdf").split() == [SSN]


def test_a_filled_form_saved_as_plain_print(tmp_path, reader):
    """The words are inside a drawing the page places, not in the page's own text."""
    def make(c):
        c.beginForm("sheet")
        c.setFont("Helvetica", 12)
        c.drawString(72, 700, f"Number {SSN} wages")
        c.endForm()
        c.doForm("sheet")
        c.showPage()
    reader["lines"] = [(72, 80, "Number"), (200, 80, "wages")]
    result = redact(pdf(tmp_path / "flat.pdf", make), tmp_path / "out.pdf")
    assert result["verification"]["verified"] is True, result["verification"]
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 118, 84, 180, 91) > 0.98 and dark(image, 72, 75, 112, 95) < 0.3


def test_the_same_letters_elsewhere_in_the_file_force_a_rebuild(tmp_path, reader):
    src = pdf(tmp_path / "raw.pdf", typed((72, 92, "Apple total")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Resources.Font[next(iter(doc.pages[0].Resources.Font.keys()))].Notes = doc.make_stream(b"(c) Apple")
        doc.save(src)
    redact(src, tmp_path / "out.pdf", patterns=[], terms=["Apple"])


def test_a_number_only_in_a_comment(tmp_path, reader):
    src = pdf(tmp_path / "note.pdf", typed((72, 92, "Nothing here")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Text, Rect=[300, 300, 320, 320], Contents=f"Client gave {SSN}"))])
        doc.save(src)
    [match] = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[match["matchId"]])
    assert result["verification"]["verified"] is True, result["verification"]
    assert result["commentsRemoved"] == 1


def test_words_kept_for_screen_readers_inside_the_drawing_steps(tmp_path, reader):
    src = pdf(tmp_path / "tag.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        kept = b"<FEFF" + SSN.encode("utf-16-be").hex().encode() + b">"
        doc.pages[0].contents_add(b"/Span <</ActualText " + kept + b">> BDC", prepend=True)
        doc.pages[0].contents_add(b"EMC")
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"]


@pytest.mark.parametrize("place", ["mask in a mask", "unused state", "private data of a form"])
def test_a_picture_kept_out_of_sight_forces_a_rebuild(tmp_path, reader, place):
    src = pdf(tmp_path / "kept.pdf", typed((72, 113, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        def group(content, **resources):
            return doc.make_indirect(pikepdf.Stream(
                doc, content, Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 612, 792],
                Group=pikepdf.Dictionary(S=Name.Transparency, CS=Name.DeviceGray), Resources=pikepdf.Dictionary(**resources)))
        shown = image_stream(doc, scan(LINES).convert("L"))
        inner = group(b"612 0 0 792 0 0 cm /I Do", XObject=pikepdf.Dictionary(I=shown))
        state = pikepdf.Dictionary(SMask=pikepdf.Dictionary(S=Name.Luminosity, G=inner))
        page_one = doc.pages[0]
        if place == "mask in a mask":
            outer = group(b"/N gs 1 g 0 0 612 792 re f", ExtGState=pikepdf.Dictionary(N=state))
            page_one.Resources.ExtGState = pikepdf.Dictionary(G=pikepdf.Dictionary(SMask=pikepdf.Dictionary(S=Name.Luminosity, G=outer)))
            page_one.contents_add(b"q /G gs 0.9 g 0 0 612 792 re f Q", prepend=True)
        elif place == "unused state":
            page_one.Resources.ExtGState = pikepdf.Dictionary(Unused=state)
        else:
            form = group(b"0 0 1 rg 10 10 5 5 re f")
            form.PieceInfo = pikepdf.Dictionary(App=pikepdf.Dictionary(Private=shown))
            page_one.Resources.XObject = pikepdf.Dictionary(F=form)
            page_one.contents_add(b"q /F Do Q")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


def test_a_plain_stamp_font_whose_letter_table_lies(tmp_path, reader):
    src = pdf(tmp_path / "stamp.pdf", typed((72, 113, "Name " + SSN)))
    text_stamp(src, b"BT /F 12 Tf (900) Tj (-12-) Tj (3456) Tj ET", 4, box=(300, 300, 400, 330))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        font = doc.pages[0].Annots[0].AP.N.Resources.Font.F
        font.Encoding = Name.WinAnsiEncoding
        font.ToUnicode = doc.make_stream(b"1 beginbfrange <30> <39> <0041> endbfrange")
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["stampsNotChecked"] == [1]


def test_letters_a_file_does_not_explain_are_named(tmp_path, reader):
    """Typed text in a font without a letter table shows a number that no search can find."""
    src = pdf(tmp_path / "font.pdf", typed((72, 92, SSN)), typed((72, 92, "ABC")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        font = doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica,
            Encoding=pikepdf.Dictionary(Type=Name.Encoding, Differences=pikepdf.Array([65, Name.g1, Name.g2, Name.g3]))))
        fonts = doc.pages[1].Resources.Font
        doc.pages[1].Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary({k: font for k in fonts.keys()}))
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["pagesNotSearched"] == [2]


A, B, C = SSN.split("-")


def test_a_wide_right_aligned_form_box_is_blacked_out_whole(tmp_path, reader):
    src = pdf(tmp_path / "wide.pdf", typed((30, 92, "ACCT")))
    with_fields(src, lambda doc: [field(doc, "987654321 (checking)", (72, 695, 412, 712), V="987654321 (checking)")])
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    [image] = pictures(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1 and dark(image, 74, 82, 410, 95) > 0.98


@pytest.mark.parametrize("terms, patterns, printed, values", [
    ([SSN], [], SSN, (A, B, C)),
    ([], ["account"], "ACCT", tuple("987654321")),
    ([], ["account"], "ACCT", ("987", "654", "321")),
    ([], ["ssn"], "SSN", tuple(SSN.replace("-", ""))),
])
def test_a_number_split_over_boxes_is_found_however_it_is_searched(tmp_path, reader, terms, patterns, printed, values):
    src = pdf(tmp_path / "split.pdf", typed((72, 192, printed), (72, 292, "Other")))
    with_fields(src, lambda doc: [field(doc, v, (118 + 34 * i, 595, 146 + 34 * i, 612), V=v) for i, v in enumerate(values)])
    if printed == SSN:
        with pikepdf.open(src, allow_overwriting_input=True) as doc:
            for i, note in enumerate(doc.pages[0].Annots):
                note.Rect = [72 + 34 * i, 400, 100 + 34 * i, 417]
            doc.save(src)
    redact(src, tmp_path / "out.pdf", patterns=patterns, terms=terms)
    [image] = pictures(tmp_path / "out.pdf")
    left, top = (72, 375) if printed == SSN else (118, 180)
    assert all(dark(image, left + 34 * i + 1, top + 1, left + 34 * i + 27, top + 16) > 0.98 for i in range(len(values)))


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_boxes_on_a_turned_page(tmp_path, reader, turn):
    src = pdf(tmp_path / "turn.pdf", typed((72, 192, SSN)))
    at = {90: lambda i: (300, 300 + 34 * i, 317, 328 + 34 * i), 180: lambda i: (300 - 34 * i, 300, 328 - 34 * i, 317),
          270: lambda i: (300, 300 - 34 * i, 317, 328 - 34 * i)}[turn]
    with_fields(src, lambda doc: [field(doc, v, at(i), V=v) for i, v in enumerate((A, B, C))])
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Rotate = turn
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 2


def test_numbers_in_three_columns_are_left(tmp_path, reader):
    src = pdf(tmp_path / "columns.pdf", typed((72, 92, "125"), (285, 92, "10"), (505, 92, "2026"), (72, 192, SSN)))
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1
    assert "125" in left(tmp_path / "out.pdf") and "2026" in left(tmp_path / "out.pdf")


@pytest.mark.parametrize("gap", [10, 28, 45])
def test_a_number_printed_in_spaced_boxes_is_found(tmp_path, reader, gap):
    src = pdf(tmp_path / "boxes.pdf", typed((72, 92, A), (96 + gap, 92, B), (112 + 2 * gap, 92, C)))
    assert redact(src, tmp_path / "out.pdf")["redactedMatchCount"] == 1
    assert not any(part in left(tmp_path / "out.pdf") for part in (A, B, C))


def split_print(doc, text: bytes) -> None:
    doc.pages[0].contents_add(b"BT /" + str(next(iter(doc.pages[0].Resources.Font.keys())))[1:].encode() + b" 14 Tf 72 400 Td " + text + b" TJ ET")


def test_a_flattened_form_beside_a_number_in_pieces(tmp_path, reader):
    def make(c):
        c.beginForm("sheet")
        c.setFont("Helvetica", 12)
        c.drawString(72, 700, f"Number {SSN} wages")
        c.endForm()
        c.doForm("sheet")
        typed((72, 192, "Total"))(c)
    src = pdf(tmp_path / "flat.pdf", make)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        split_print(doc, b"[(800-7) -500 (6-54) -500 (32)]")
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    [image] = pictures(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 2 and all(dark(image, x, 383, x + 15, 391) > 0.98 for x in (75, 118, 150))


def test_a_match_in_pieces_does_not_hide_that_other_words_went(tmp_path, reader):
    src = pdf(tmp_path / "pat.pdf", typed((72, 92, "PAT EXAMPLE"), (72, 192, "Reference PATEXAMPLE")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        split_print(doc, b"[(900-9) -500 (8-76) -500 (54)]")
        doc.save(src)
    redact(src, tmp_path / "out.pdf", terms=["pat example"])
    with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
        assert dark(doc[0].render(scale=2).to_pil().convert("RGB"), 150, 181, 250, 194) > 0.05


def comments(doc, *texts):
    return pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
        Type=Name.Annot, Subtype=Name.Text, Rect=[300, 300 + 40 * i, 320, 320 + 40 * i], Contents=text)) for i, text in enumerate(texts)])


def hide_picture(doc, how):
    shown = image_stream(doc, scan(LINES).convert("L"))
    white = Image.new("L", (scan(LINES).width, scan(LINES).height), 255)
    one = doc.pages[0]
    if how == "mask of a white picture":
        one.Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, white, SMask=shown))
        one.contents_add(b"q 200 0 0 100 300 100 cm /I Do Q")
    elif how == "unused pattern":
        tile = doc.make_indirect(pikepdf.Stream(
            doc, b"0 0 5 5 re f", PatternType=1, PaintType=1, TilingType=1, BBox=[0, 0, 9, 9], XStep=9, YStep=9,
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=shown))))
        one.Resources.Pattern = pikepdf.Dictionary(P=tile)
    elif how == "inline picture under white":
        raw = Image.new("L", (60, 20), 255)
        for x in range(10, 50):
            raw.putpixel((x, 10), 0)
        one.contents_add(b"q 200 0 0 100 300 100 cm BI /W 60 /H 20 /CS /G /BPC 8 ID " + raw.tobytes() + b" EI Q 1 g 300 100 200 100 re f")
    elif how == "attached file behind a link":
        file = doc.make_indirect(pikepdf.Stream(doc, SSN.encode(), Type=Name.EmbeddedFile))
        spec = doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Filespec, F="a.txt", EF=pikepdf.Dictionary(F=file), RF=pikepdf.Dictionary(F=pikepdf.Array(["a.txt", file]))))
        one.Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=[1, 1, 9, 9], A=pikepdf.Dictionary(S=Name.GoToR, F=spec)))])
    elif how == "words for screen readers in pieces":
        one.contents_add(f"/Span <</ActualText ({A}-{B}-)>> BDC EMC /Span <</ActualText ({C})>> BDC EMC".encode())
    else:
        one.Extra = doc.make_stream(b"some other data")


@pytest.mark.parametrize("how", ["mask of a white picture", "unused pattern", "inline picture under white", "attached file behind a link",
                                 "words for screen readers in pieces", "data of an unknown kind"])
def test_anything_out_of_sight_is_not_in_the_copy(tmp_path, reader, how):
    src = pdf(tmp_path / "kept.pdf", typed((72, 113, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        hide_picture(doc, how)
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


def test_a_letter_table_that_lies_beside_other_changes(tmp_path, reader):
    src = pdf(tmp_path / "lie.pdf", typed((72, 92, SSN)), typed((72, 92, "800-76-5432")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        font = doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica,
            Encoding=pikepdf.Dictionary(BaseEncoding=Name.WinAnsiEncoding, Differences=pikepdf.Array([65, Name.A])),
            ToUnicode=doc.make_stream(b"1 beginbfrange <30> <39> <0041> endbfrange")))
        doc.pages[1].Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary({k: font for k in doc.pages[1].Resources.Font.keys()}))
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["pagesNotSearched"] == [2]


@pytest.mark.parametrize("where", ["title", "tag"])
def test_the_search_says_when_only_the_properties_match(tmp_path, reader, where):
    src = pdf(tmp_path / "title.pdf", typed((72, 92, "Nothing here")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        if where == "title":
            doc.docinfo["/Title"] = pikepdf.String("Return " + SSN.replace("-", "\u2013"))
        else:
            doc.pages[0].contents_add(f"/Span <</ActualText ({SSN})>> BDC EMC".encode())
        doc.save(src)
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})
    assert found["matches"] == [] and found["nonStreamHits"]["metadata" if where == "title" else "tags"]


def test_the_last_look_finds_what_the_file_calls_something_else(tmp_path, reader):
    src = pdf(tmp_path / "look.pdf", typed((72, 92, SSN)), typed((72, 92, "ABC")))
    real = picture_redaction.read_page
    picture_redaction.read_page = lambda d, i: [[(OTHER, [72, 690, 155, 712], True)]] if i else real(d, i)
    try:
        check = redact(src, tmp_path / "out.pdf")["verification"]
    finally:
        picture_redaction.read_page = real
    assert check["pictureMoreFound"] == [2] and check["verified"] is False


def test_a_small_doubtful_number_is_pointed_out(tmp_path, reader):
    src = pdf(tmp_path / "tiny.pdf", lambda c: page(c, LINES))
    real = picture_redaction.read_page
    picture_redaction.read_page = lambda d, i: [*real(d, i), [("800?76?5432", [72, 300, 100, 305], False)]]
    try:
        check = redact(src, tmp_path / "out.pdf")["verification"]
    finally:
        picture_redaction.read_page = real
    assert check["pictureNotRead"] == [1]


@pytest.mark.parametrize("turn", [0, 90])
def test_a_blackout_does_not_show_how_wide_each_digit_was(tmp_path, reader, turn):
    def make(c):
        c.setFont("Helvetica", 14)
        c.translate(300, 300)
        c.rotate(turn)
        for i, ch in enumerate("911984111"):
            c.drawString(16 * i, 0, ch)
        c.showPage()
    [match] = search_sensitive_text({"path": pdf(tmp_path / "ones.pdf", make), "patterns": ["ssn"]})["matches"]
    assert len(match["boxesPdfPt"]) == 1


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_pieces_drawn_out_of_order(tmp_path, reader, turn):
    def make(c):
        c.setFont("Helvetica", 14)
        wide = c.stringWidth(SSN[:5])
        c.drawString(72 + wide, 400, SSN[5:])
        c.drawString(72, 400, SSN[:5])
        c.drawString(72, 300, f"His number is {SSN[:7]}")
        c.drawString(72, 284, f"{SSN[7:]} he said")
        c.showPage()
    src = pdf(tmp_path / "pieces.pdf", make)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Rotate = turn
        doc.save(src)
    redact(src, tmp_path / "out.pdf")
    if pictures(tmp_path / "out.pdf"):
        image = pictures(tmp_path / "out.pdf")[0]
    else:
        with pdfium.PdfDocument(str(tmp_path / "out.pdf")) as doc:
            doc[0].set_rotation(0)
            image = doc[0].render(scale=200 / 72).to_pil().convert("RGB")
    assert dark(image, 74, 384, 140, 391) > 0.95 and dark(image, 74, 500, 98, 507) > 0.95


def test_a_small_number_that_ends_in_a_tall_form_box(tmp_path, reader):
    def make(c):
        c.setFont("Helvetica", 6)
        c.drawString(72, 304, f"{A}-{B}-")
        c.showPage()
    src = pdf(tmp_path / "tall.pdf", make)
    with_fields(src, lambda doc: [field(doc, C, (95, 300, 145, 322), V=C)])
    assert redact(src, tmp_path / "out.pdf")["redactedMatchCount"] == 1


@pytest.mark.parametrize("turn, lie", [(90, 0), (0, 90), (0, 270), (180, 0)])
def test_letters_on_their_side_are_read_upright(tmp_path, turn, lie):
    def make(c):
        c.translate(300, 300)
        c.rotate(lie)
        c.setFont("Helvetica", 14)
        c.drawString(0, 0, "Wages and tips")
        c.showPage()
    src = pdf(tmp_path / "side.pdf", make)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Rotate = turn
        doc.save(src)
    data = (tmp_path / "side.pdf").read_bytes()
    assert picture_redaction.upright(data, [0]) == {0: lie}
    if picture_redaction.ocr.available():
        words = [(w, box) for line in picture_redaction.read_page(data, 0, lie) for w, box, _ in line]
        assert [w for w, _ in words] == ["Wages", "and", "tips"]
        middle = [(box[0] + box[2]) / 2 - 300 for _, box in words] if lie == 0 else [(box[1] + box[3]) / 2 - 300 for _, box in words]
        assert all(0 < (m if lie in (0, 90) else -m) < 100 for m in middle)


@pytest.mark.parametrize("below", [0, 5])
def test_a_number_in_groups_on_a_scan_is_blacked_out_where_it_is_seen(tmp_path, reader, below):
    """The text layer has the groups apart, and may sit above the print."""
    def make(c):
        sheet = scan([])
        pen = ImageDraw.Draw(sheet)
        for x, part in ((72, A), (100, B), (128, C)):
            pen.text((x * sheet.width / 612, (292 + below) * sheet.width / 612), part, fill=0, font=ImageFont.load_default(6 * sheet.width / 612), anchor="ls")
        c.drawImage(ImageReader(sheet), 0, 0, 612, 792)
        c.setFont("Helvetica", 6)
        text = c.beginText()
        text.setTextRenderMode(3)
        for x, part in ((72, A), (100, B), (128, C)):
            text.setTextOrigin(x, 500)
            text.textOut(part)
        c.drawText(text)
        c.showPage()
    src = pdf(tmp_path / "groups.pdf", make)
    top = 792 - 500 + below
    words = [(x, part) for x, part in ((72, A), (100, B), (128, C))]
    real = picture_redaction.read_page
    calls = []

    def read(data, index, turned=None):
        calls.append(1)
        # Before the blackout all three are read; afterwards what is left of them.
        out = []
        with pdfium.PdfDocument(data) as doc:
            image = doc[0].render(scale=200 / 72).to_pil().convert("RGB")
        for x, part in words:
            # The reader gets the page with white where it is black.
            if 0 < dark(image, x, top - 4, x + 9, top) < 0.9:
                out.append((part, [x, 500 - below, x + 3.4 * len(part), 504.5 - below], True))
        return [out]
    picture_redaction.read_page = read
    try:
        result = redact(src, tmp_path / "out.pdf", patterns=[], terms=[SSN])
    finally:
        picture_redaction.read_page = real
    [image] = pictures(tmp_path / "out.pdf")
    assert all(dark(image, x + 0.5, top - 4, x + 3.2 * len(part), top) > 0.95 for x, part in words)
    assert result["verification"]["verified"] is True, result["verification"]


@pytest.mark.parametrize("how", ["cropped", "clipped", "under white", "under black"])
def test_a_picture_that_is_partly_hidden_is_not_in_the_copy(tmp_path, reader, how):
    src = pdf(tmp_path / "part.pdf", typed((72, 60, SSN)), lambda c: (c.drawImage(ImageReader(scan(LINES)), 0, 0, 612, 792), c.showPage()))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        page_ = doc.pages[1]
        if how == "cropped":
            page_.CropBox = [0, 692, 612, 792]
        elif how == "clipped":
            page_.contents_add(b"0 692 612 100 re W n", prepend=True)
        else:
            page_.contents_add(b"q 0 0 612 692 re " + (b"1 g f Q" if how == "under white" else b"0 g f Q"))
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("turn", [0, 90])
def test_a_picture_shown_whole_keeps_the_real_text(tmp_path, reader, turn):
    def make(c):
        c.saveState()
        c.translate(300, 300)
        c.rotate(turn)
        c.drawImage(ImageReader(scan(LINES)), 0, 0, 200, 260)
        c.restoreState()
        typed((72, 60, SSN), (320, 400, "Words over the picture"))(c)
    result = redact(pdf(tmp_path / "logo.pdf", make), tmp_path / "out.pdf")


def test_named_words_for_screen_readers_in_pieces(tmp_path, reader):
    src = pdf(tmp_path / "named.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        one = doc.pages[0]
        one.Resources.Properties = pikepdf.Dictionary(
            P0=doc.make_indirect(pikepdf.Dictionary(ActualText=SSN[:7])), P1=doc.make_indirect(pikepdf.Dictionary(ActualText=SSN[7:])))
        one.contents_add(b"/Span /P0 BDC EMC /Span /P1 BDC EMC")
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"]


@pytest.mark.parametrize("pattern, text, found", [
    ("ssn", f"{SSN},{OTHER}", 2), ("ssn", f"{SSN}A", 1), ("ssn", f"SSN{SSN}", 1), ("ssn", "900123456,800765432", 2),
    ("ssn", "1,250 12 3456", 0), ("ssn", "0.123456789", 0), ("ssn", "1900-12-34567", 0),
    ("ein", "12-3456789,98-7654321", 2), ("ein", "41,250.00 1234567", 0),
    ("account", "ACCT 1234 5678 9012", 1), ("account", "Account No. 12345678", 1), ("account", "Account number: 12-3456-789", 1),
    ("account", "Acct. # 12345678901234567", 1), ("account", "ACCT 1234 41,250.00", 0), ("account", "Accounting 2026 1040", 0),
])
def test_what_the_built_in_searches_find(pattern, text, found):
    assert len(list(text_redaction.BUILTIN_PATTERNS[pattern].finditer(text))) == found


def test_a_grouped_account_number_is_removed(tmp_path, reader):
    src = pdf(tmp_path / "groups.pdf", typed((72, 92, "ACCT 888888"), (72, 192, "ACCT 1234 5678 9012 open")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert "5678" not in still and "9012" not in still and "open" in still


@pytest.mark.parametrize("turn", [0, 90])
def test_a_number_over_tall_form_boxes(tmp_path, reader, turn):
    src = pdf(tmp_path / "tall.pdf", typed((72, 92, SSN)))
    at = (lambda i: (100 + 90 * i, 400, 180 + 90 * i, 440)) if turn == 0 else (lambda i: (400, 100 + 90 * i, 420, 180 + 90 * i))
    with_fields(src, lambda doc: [field(doc, v, at(i), V=v) for i, v in enumerate(OTHER.split("-"))])
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Rotate = turn
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["redactedMatchCount"] == 2


def with_icons(src, *texts, key="Contents"):
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        notes = comments(doc, *texts)
        for note in notes:
            if key != "Contents":
                note[f"/{key}"], note.Contents = note.Contents, "Plain words"
            note.AP = pikepdf.Dictionary(N=doc.make_indirect(pikepdf.Stream(
                doc, b"0 0 20 20 re f", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 20, 20])))
        doc.pages[0].Annots = notes
        doc.save(src)


@pytest.mark.parametrize("key", ["Subj", "T"])
def test_a_match_in_a_comments_subject_or_author(tmp_path, reader, key):
    src = pdf(tmp_path / "subject.pdf", typed((72, 92, "Nothing here")))
    with_icons(src, f"About {SSN}", key=key)
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1


def test_a_comment_match_inside_one_that_stays_is_refused(tmp_path, reader):
    src = pdf(tmp_path / "inside.pdf", typed((72, 92, "Nothing here")))
    with_icons(src, "Client 123456, related 12345678")
    terms = ["123456", "12345678"]
    found = search_sensitive_text({"path": src, "terms": terms})["matches"]
    with pytest.raises(TextRedactionRefusal):
        redact(src, tmp_path / "out.pdf", patterns=[], terms=terms, approved_match_ids=[m["matchId"] for m in found if m["text"] == "123456"])


def test_a_spaced_number_in_plain_text_keeps_the_real_text(tmp_path, reader):
    src = pdf(tmp_path / "spaced.pdf", typed((72, 92, "Wages for 900 12 3456 here")))
    result = redact(src, tmp_path / "out.pdf", patterns=[], terms=[SSN])
    still = left(tmp_path / "out.pdf")
    assert "Wages for" in still and "3456" not in still


def test_pages_the_last_look_did_not_reach_are_named(tmp_path, reader, monkeypatch):
    src = pdf(tmp_path / "late.pdf", typed((72, 92, SSN)), typed((72, 92, "More")))
    monkeypatch.setattr(text_redaction, "CHECK_SECONDS", -1)
    check = redact(src, tmp_path / "out.pdf")["verification"]
    assert check["notSearchable"] == [1, 2] and check["verified"] is True


def test_an_amount_beside_a_form_number_on_a_scan_is_not_a_match():
    assert not any(rx.search("41,250.00 1040") for rx in [*text_redaction.BUILTIN_PATTERNS.values(), *text_redaction.MISREAD_PATTERNS.values()])


def one_comment(src, **parts):
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Text, Rect=[300, 300, 320, 320], **parts))])
        doc.save(src)


@pytest.mark.parametrize("plain", [True, False])
def test_a_number_in_two_styles_in_a_comment(tmp_path, reader, plain):
    src = pdf(tmp_path / "rich.pdf", typed((72, 92, "Nothing here")))
    rich = f"<body><p>Client {SSN[:7]}<span style='font-weight:bold'>{SSN[7:]}</span> &amp; co</p></body>"
    one_comment(src, RC=rich, **({"Contents": f"Client {SSN}"} if plain else {}))
    assert redact(src, tmp_path / "out.pdf")["redactedMatchCount"] == 1


def test_comments_lost_in_the_copy_are_counted(tmp_path, reader):
    src = pdf(tmp_path / "both.pdf", typed((72, 92, "Nothing here")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots = comments(doc, f"One {SSN}", f"Two {SSN}")
        doc.pages[0].Annots.append(doc.make_indirect(field(doc, OTHER, (72, 400, 200, 420), V=OTHER)))
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["commentsRemoved"] == 2


def test_named_words_in_pieces_with_a_language(tmp_path, reader):
    src = pdf(tmp_path / "lang.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        one = doc.pages[0]
        one.Resources.Properties = pikepdf.Dictionary(
            P0=pikepdf.Dictionary(ActualText=SSN[:7], Lang="en-US"), P1=pikepdf.Dictionary(ActualText=SSN[7:], Lang="en-US"))
        one.contents_add(b"/Span /P0 BDC EMC /Span /P1 BDC EMC")
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"]


@pytest.mark.parametrize("how", ["faint under white", "under stripes"])
def test_print_covered_by_a_correction_is_not_in_the_copy(tmp_path, reader, how):
    sheet = scan([(72, 60, "Statement")])
    shade = 204 if how == "faint under white" else 0
    ImageDraw.Draw(sheet).text((72 * DOT, 300 * DOT), SSN, font=ImageFont.truetype(str(FONT), round(14 * DOT)), fill=(shade,) * 3)

    def make(c):
        c.drawImage(ImageReader(sheet), 0, 0, 612, 792)
        c.setFillGray(1)
        c.rect(60, 460, 200, 40, stroke=0, fill=1)
        c.setFillGray(0)
        for i in range(0 if how == "faint under white" else 10):
            c.rect(60, 460 + 4 * i, 200, 2, stroke=0, fill=1)
        c.showPage()
    src = pdf(tmp_path / "covered.pdf", typed((72, 60, SSN)), make)
    redact(src, tmp_path / "out.pdf")


def test_a_number_only_in_a_pictures_mask(tmp_path, reader):
    src = pdf(tmp_path / "mask.pdf", typed((72, 60, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        mask = image_stream(doc, scan([(72, 300, SSN)]).convert("L"))
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, scan([(72, 60, "Statement")]).convert("L"), SMask=mask))
        doc.pages[0].contents_add(b"q 300 0 0 300 150 100 cm /I Do Q")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("where", [(250, 92), (72, 108)])
def test_an_account_number_apart_from_its_label(tmp_path, reader, where):
    src = pdf(tmp_path / "apart.pdf", typed((72, 40, "ACCT 888888"), (50, 92, "Account No."), (*where, "2345678901"), (72, 300, "Total")))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert result["redactedMatchCount"] == 2 and "2345678901" not in left(tmp_path / "out.pdf")


@pytest.mark.parametrize("far", [(72, 700), (400, 92)])
def test_a_year_far_from_an_account_number_stays(tmp_path, reader, far):
    src = pdf(tmp_path / "far.pdf", typed((72, 92, "ACCT 1234 5678"), (*far, "2026 totals")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert "2026 totals" in still and "5678" not in still


def test_a_column_of_small_numbers_is_not_a_number(tmp_path, reader):
    src = pdf(tmp_path / "column.pdf", typed((72, 92, "125"), (72, 108, "10"), (72, 124, "2026"), (300, 92, SSN)))
    redact(src, tmp_path / "out.pdf")
    assert "125" in left(tmp_path / "out.pdf") and "2026" in left(tmp_path / "out.pdf")


def test_a_filled_form_nobody_could_read_afterwards_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(picture_redaction, "read_page", lambda *a, **k: None)
    src = pdf(tmp_path / "form.pdf", typed((72, 92, "Nothing here")))
    with_fields(src, lambda doc: [field(doc, SSN, (72, 400, 200, 420), V=SSN)])
    assert redact(src, tmp_path / "out.pdf")["verification"]["notSearchable"] == [1]


@pytest.mark.parametrize("printed, term", [
    ("Paid to O\u2019Brien LLC", "O'Brien"), ("Paid to O'Brien LLC", "O\u2019Brien"), ("Paid to Gri\ufb01n LLC", "Grifin"),
    ("Paid to Jos\u00e9 Diaz", "Jose Diaz"), ("Paid to Jose Diaz", "Jos\u00e9 Diaz"),
])
def test_names_however_they_are_typed(tmp_path, reader, printed, term):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont("Names", str(FONT)))

    def make(c):
        c.setFont("Names", 14)
        c.drawString(72, 600, printed)
        c.drawString(72, 500, "Total")
        c.showPage()
    result = redact(pdf(tmp_path / "name.pdf", make), tmp_path / "out.pdf", patterns=[], terms=[term])
    still = left(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1 and not any(w in still for w in ("Brien", "Gri", "Jos", "Diaz"))


def test_a_name_hyphenated_at_the_end_of_a_line_or_spaced_out(tmp_path, reader):
    src = pdf(tmp_path / "parts.pdf", typed((300, 92, "Paid to Ander-"), (72, 108, "son today"), *((72 + 14 * i, 300, ch) for i, ch in enumerate("ANDERSON"))))
    result = redact(src, tmp_path / "out.pdf", patterns=[], terms=["Anderson"])
    still = left(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 2 and "Ander" not in still and "today" in still


def test_short_words_do_not_match_across_others(tmp_path, reader):
    found = search_sensitive_text({"path": pdf(tmp_path / "irs.pdf", typed((72, 92, "Paid the IRS in May"))), "terms": ["theirs"]})
    assert found["matchCount"] == 0


def test_joined_letters_and_loose_accents():
    for term, printed in (("Griffin", "Gri\ufb03n"), ("Griffin", "Gri\ufb00in"), ("Stone", "\ufb06one"), ("Jos\u00e9", "Jose\u0301"), ("Jose\u0301", "JOSE")):
        [(_, rx)] = text_redaction._compile_matchers([term], [], [])
        assert rx.fullmatch(printed.translate(picture_redaction.LOOKALIKES)), (term, printed)
        assert picture_redaction.squeezed(term) == picture_redaction.squeezed(printed)


def test_a_letter_without_a_name_does_not_shift_the_blackout(tmp_path, reader):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont("Names", str(FONT)))

    def draw(text):
        def make(c):
            c.setFont("Names", 14)
            c.drawString(72, 600, text)
            c.showPage()
        return make
    plain, odd = (search_sensitive_text({"path": pdf(tmp_path / f"{i}.pdf", draw(text)), "patterns": ["ssn"]})["matches"]
                  for i, text in enumerate((f"x{SSN} end", f"\ufb03{SSN} end")))
    wide = lambda m: m["boxesPdfPt"][0][2] - m["boxesPdfPt"][0][0]  # noqa: E731
    assert len(odd) == 1 and len(odd[0]["boxesPdfPt"]) == 1 and abs(wide(plain[0]) - wide(odd[0])) < 0.1


def test_a_box_farther_on_does_not_join_a_number_in_boxes(tmp_path, reader):
    src = pdf(tmp_path / "near.pdf", typed((72, 92, SSN)))
    digits = SSN.replace("-", "")
    with_fields(src, lambda doc: [field(doc, d, (72 + 18 * i, 400, 88 + 18 * i, 418), V=d) for i, d in enumerate(digits)]
                + [field(doc, "2", (72 + 18 * 8 + 16 + 44, 400, 72 + 18 * 8 + 76, 418), V="2")])
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    assert sorted(picture_redaction.squeezed(m["text"]) for m in found) == [digits, digits]
    redact(src, tmp_path / "out.pdf")
    image = pictures(tmp_path / "out.pdf")[0]
    assert dark(image, 73, HIGH - 417, 87, HIGH - 401) > 0.98 and dark(image, 217, HIGH - 417, 231, HIGH - 401) > 0.98


@pytest.mark.parametrize("where", ["title", "link", "page", "field"])
def test_an_account_number_without_its_label_elsewhere(tmp_path, reader, where):
    more = [typed((72, 92, "Statement 123456789 continued"))] if where == "page" else []
    src = pdf(tmp_path / "bare.pdf", typed((72, 92, "Account No. 123456789"), (72, 300, "Total")), *more)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        if where == "title":
            doc.docinfo[Name.Title] = "Statement for 123456789"
        if where == "link":
            doc.pages[0].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
                Type=Name.Annot, Subtype=Name.Link, Rect=[72, 400, 200, 420],
                A=pikepdf.Dictionary(S=Name.URI, URI="https://example.com/123456789")))])
        doc.save(src)
    if where == "field":
        with_fields(src, lambda doc: [field(doc, "123456789", (72, 400, 200, 420), V="123456789")])
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    with pikepdf.open(tmp_path / "out.pdf") as doc:
        kept = b"".join(o.read_bytes() if isinstance(o, pikepdf.Stream) and o.get("/Subtype") != Name.Image else o.unparse()
                        for o in doc.objects) + str(doc.docinfo.get("/Title", "")).encode()
    assert b"123456789" not in kept and "123456789" not in all_text(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == (2 if where in ("page", "field") else 1)


def test_an_account_number_left_unchecked_elsewhere_stays(tmp_path, reader):
    src = pdf(tmp_path / "stay.pdf", typed((72, 92, "Account No. 123456789"), (72, 300, "Ref 123456789 end")))
    found = search_sensitive_text({"path": src, "patterns": ["account"]})["matches"]
    assert [m["text"] for m in found] == ["Account No. 123456789", "123456789"]
    redact(src, tmp_path / "out.pdf", patterns=["account"], approved_match_ids=[found[0]["matchId"]])
    still = left(tmp_path / "out.pdf")
    assert "Ref 123456789 end" in still and "Account No." not in still


@pytest.mark.parametrize("number", ["1234-567890", "12-3456-7890123", "Z12-345678", "1234 5678 9012"])
def test_account_numbers_in_groups(tmp_path, reader, number):
    src = pdf(tmp_path / "groups.pdf", typed((72, 92, "ACCT 888888"), (72, 120, f"Account No. {number}"), (72, 300, "Total")))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert result["redactedMatchCount"] == 2 and number[-4:] not in left(tmp_path / "out.pdf")


def test_account_numbers_below_their_heading(tmp_path, reader):
    src = pdf(tmp_path / "table.pdf", typed(
        (72, 60, "ACCT 888888"), (72, 92, "Account No."), (200, 92, "Balance"), (300, 92, "Date"),
        (72, 108, "12345678"), (200, 108, "$900.00"), (300, 108, "12-31-2026"),
        (72, 124, "2345-678901"), (200, 124, "1234567"), (300, 124, "01-31-2026"), (72, 300, "7654321 units")))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 3 and "12345678" not in still and "678901" not in still
    assert all(w in still for w in ("Balance", "$900.00", "1234567", "12-31-2026", "7654321 units"))


@pytest.mark.parametrize("heading", ["Account Balance", "Accounts payable"])
def test_other_headings_with_the_word_account(tmp_path, reader, heading):
    found = search_sensitive_text({"path": pdf(tmp_path / "other.pdf", typed((72, 92, heading), (72, 108, "1234567"))), "patterns": ["account"]})
    assert found["matchCount"] == 0


def test_words_for_screen_readers_in_pieces_in_any_order(tmp_path, reader):
    src = pdf(tmp_path / "order.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        last = doc.make_indirect(pikepdf.Dictionary(S=Name.Span, ActualText=SSN[7:], Lang="en-US"))
        first = doc.make_indirect(pikepdf.Dictionary(S=Name.Span, ActualText=SSN[:7], Lang="en-US"))
        doc.Root.StructTreeRoot = doc.make_indirect(pikepdf.Dictionary(Type=Name.StructTreeRoot, K=pikepdf.Array([first, last])))
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"]


def test_a_number_in_a_marked_section_of_a_comment(tmp_path, reader):
    src = pdf(tmp_path / "cdata.pdf", typed((72, 92, SSN)))
    one_comment(src, RC=f"<body><p>SSN {SSN[:4]}<span><![CDATA[{SSN[4:7]}]]></span>{SSN[7:]}</p></body>")
    assert redact(src, tmp_path / "out.pdf")["redactedMatchCount"] == 2


@pytest.mark.parametrize("how", ["shade", "stripes over a mask"])
def test_a_faint_or_masked_number_under_other_things(tmp_path, reader, how):
    src = pdf(tmp_path / "faint.pdf", typed((72, 60, SSN)))
    sheet = scan([])
    pen = ImageDraw.Draw(sheet)
    if how == "shade":
        pen.text((72 * DOT, 300 * DOT), SSN, font=ImageFont.truetype(str(FONT), round(14 * DOT)), fill=(242,) * 3)
    else:
        for y in range(0, sheet.height, 24):
            pen.rectangle((0, y, sheet.width, y + 10), fill=(60,) * 3)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        masks = {} if how == "shade" else {"SMask": image_stream(doc, scan([(72, 300, SSN)]).convert("L").point(lambda v: 255 - (255 - v) // 3))}
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, sheet.convert("L"), **masks))
        doc.pages[0].contents_add(b"q 300 0 0 300 150 100 cm /I Do Q" + (b" q 1 g 150 100 300 300 re f Q" if how == "shade" else b""))
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("parts", [((72, 92, "ACCT 1234 5678"), (400, 107, "2026 Total")), ((72, 142, f"Part {SSN[:7]}"), (400, 692, "3456 units"))])
def test_numbers_far_apart_are_not_one(tmp_path, reader, parts):
    src = pdf(tmp_path / "apart.pdf", typed(*parts, (72, 400, OTHER)))
    redact(src, tmp_path / "out.pdf", patterns=["ssn", "account"])
    still = left(tmp_path / "out.pdf")
    assert parts[1][2] in still and OTHER not in still


def test_a_search_for_the_end_of_a_page_ends(tmp_path, reader):
    src = pdf(tmp_path / "end.pdf", typed((72, 92, "Nothing here")))
    assert search_sensitive_text({"path": src, "regexes": ["$", r"\b"]})["matchCount"] == 0


@pytest.mark.parametrize("line", ["Refs 987654321,123456789", "Refs 123456789,987654321", "123456789."])
def test_a_known_account_number_in_a_list(tmp_path, reader, line):
    src = pdf(tmp_path / "list.pdf", typed((72, 92, "Account No. 123456789"), (72, 300, line)))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert result["redactedMatchCount"] == 2 and "123456789" not in left(tmp_path / "out.pdf")


@pytest.mark.parametrize("beside", [120, 132, 200])
@pytest.mark.parametrize("rows", [("12345678", "98765432"), ("123456 7890", "2345 678901")])
def test_account_columns_beside_a_balance(tmp_path, reader, beside, rows):
    words = [(50, 92, "Account No."), (beside + 10, 92, "Balance")]
    for i, number in enumerate(rows):
        words += [(50, 108 + 16 * i, number), (beside + 10, 108 + 16 * i, f"${200 + i}")]
    src = pdf(tmp_path / "beside.pdf", typed((72, 40, "ACCT 888888"), *words))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 3 and "$200" in still and "$201" in still and not any(n[-4:] in still for n in rows)


def test_account_numbers_in_form_boxes_below_a_heading(tmp_path, reader):
    src = pdf(tmp_path / "boxes.pdf", typed((72, 40, "ACCT 888888"), (72, 92, "Account No."), (220, 92, "Balance"), (220, 112, "$200"), (220, 136, "$500")))
    with_fields(src, lambda doc: [field(doc, v, (72, HIGH - y, 180, HIGH - y + 16), V=v) for v, y in (("12345678", 114), ("98765432", 138))])
    found = search_sensitive_text({"path": src, "patterns": ["account"]})["matches"]
    assert {"12345678", "98765432"} <= {m["text"] for m in found}


def test_a_status_box_as_near_as_the_groups(tmp_path, reader):
    digits = OTHER.replace("-", "")
    src = pdf(tmp_path / "status.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, d, (72 + 20 * i, 400, 86 + 20 * i, 418), V=d) for i, d in enumerate(digits)]
                + [field(doc, "1", (72 + 160 + 28, 400, 72 + 160 + 42, 418), V="1")])
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    # The whole row, since the number may start at any of its boxes.
    assert digits + "1" in [picture_redaction.squeezed(m["text"]) for m in found]


def test_an_account_table_on_a_scan_read_only_afterwards(tmp_path, monkeypatch):
    table = [(50, 92, "Account No."), (200, 92, "Balance"), (50, 108, "12345678"), (200, 108, "$900")]
    words = [[("Account", [50, 696, 92, 706], True), ("No.", [95, 696, 112, 706], True), ("Balance", [200, 696, 240, 706], True)],
             [("12345678", [50, 680, 100, 690], True), ("$900", [200, 680, 225, 690], True)]]
    monkeypatch.setattr(picture_redaction, "read_page", lambda data, index, turned=None: words if index == 1 else [])
    sheet = scan(table)

    def make(c):
        c.drawImage(ImageReader(sheet), 0, 0, 612, 792)
        text = c.beginText(50, 696)
        text.setTextRenderMode(3)
        text.textLine("Statement")
        c.drawText(text)
        c.showPage()
    src = pdf(tmp_path / "late.pdf", typed((72, 92, "Account No. 888888")), make)
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert result["verification"]["pictureMoreFound"] == [2] and result["verification"]["verified"] is False


def test_a_number_known_from_a_comment_goes_from_the_page(tmp_path, reader):
    src = pdf(tmp_path / "keep.pdf", typed((72, 92, "Ref 123456789 end")))
    one_comment(src, Contents="Account No. 123456789")
    found = search_sensitive_text({"path": src, "patterns": ["account"]})["matches"]
    redact(src, tmp_path / "out.pdf", patterns=["account"], approved_match_ids=[m["matchId"] for m in found if not m.get("noteOnly")])
    assert left(tmp_path / "out.pdf").split() == ["Ref", "end"]


def test_the_next_line_of_another_column_stays(tmp_path, reader):
    src = pdf(tmp_path / "column2.pdf", typed((400, 92, "ACCT 1234 5678"), (50, 106, "2026 Total")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert "2026 Total" in left(tmp_path / "out.pdf")


def test_a_number_that_runs_on_to_the_next_line_of_its_paragraph(tmp_path, reader):
    src = pdf(tmp_path / "wraps.pdf", typed((72, 92, "Please pay from the account we have on file, which is ACCT 1234 5678"), (72, 106, "9012 before May")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert "9012" not in still and "before May" in still


def test_an_empty_match_does_not_black_out_a_form_box(tmp_path, reader):
    src = pdf(tmp_path / "empty.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, "200.00", (72, 400, 200, 420), V="200.00")])
    found = search_sensitive_text({"path": src, "patterns": ["ssn"], "regexes": ["$"]})["matches"]
    assert [m["text"] for m in found] == [SSN]


def test_pages_a_person_should_look_at_are_named(tmp_path, reader):
    src = pdf(tmp_path / "look.pdf", typed((72, 92, "ACCT 888888")), typed((72, 92, "Ref 55512345")),
              typed((72, 92, "Paid 1,234,567.89 on 12-31-2026, call 907-555-0100, ZIP 99901-1234")))
    found = search_sensitive_text({"path": src, "patterns": ["account"]})
    assert found["numbersToCheck"] == [2] and found["stampsNotSearched"] == []
    assert redact(src, tmp_path / "out.pdf", patterns=["account"])["numbersToCheck"] == [2]
    assert search_sensitive_text({"path": src, "patterns": ["ssn"]})["numbersToCheck"] == []


def test_a_picture_stamp_is_named_without_any_match(tmp_path, reader):
    src = pdf(tmp_path / "stamp.pdf", typed((72, 92, "Nothing here")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        look = doc.make_stream(b"q 200 0 0 40 0 0 cm /I Do Q", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 200, 40],
                               Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image_stream(doc, scan([(72, 92, SSN)]).convert("L")))))
        doc.pages[0].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Stamp, Rect=[72, 400, 272, 440], F=4, AP=pikepdf.Dictionary(N=look)))])
        doc.save(src)
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})
    assert found["matchCount"] == 0 and found["stampsNotSearched"] == [1]


def test_a_year_below_an_account_number_in_groups(tmp_path, reader):
    src = pdf(tmp_path / "year.pdf", typed((72, 92, "Acct # 7572 5289"), (72, 106, "2026 Total"), (72, 300, "Ref 75725289 end")))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 2 and "2026 Total" in still and "5289" not in still


def test_tags_held_directly_in_the_list_of_another(tmp_path, reader):
    src = pdf(tmp_path / "direct.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.Root.StructTreeRoot = doc.make_indirect(pikepdf.Dictionary(Type=Name.StructTreeRoot, K=pikepdf.Array(
            [pikepdf.Dictionary(S=Name.Span, ActualText=part) for part in (SSN[:4], SSN[4:7], SSN[7:9], SSN[9:])])))
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["verified"]


@pytest.mark.parametrize("where", [0, 1])
def test_words_for_screen_readers_on_the_chosen_page_only(tmp_path, reader, where):
    src = pdf(tmp_path / "said.pdf", typed((72, 92, SSN)), typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[where].contents_add(f"/Span << /ActualText ({SSN}) >> BDC EMC".encode())
        doc.save(src)
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    redact(src, tmp_path / "out.pdf", approved_match_ids=[found[0]["matchId"]])
    assert [left(tmp_path / "out.pdf", i).strip() for i in (0, 1)] == ["", SSN]


def test_an_account_number_that_looks_like_a_date(tmp_path, reader):
    src = pdf(tmp_path / "date.pdf", typed((72, 92, "Account No. 888888")),
              typed((72, 92, "Account No."), (200, 92, "Balance"), (72, 108, "98-76-5432"), (200, 108, "$200"), (72, 300, "11-22-3333")))
    found = search_sensitive_text({"path": src, "patterns": ["account"]})
    assert [m["text"] for m in found["matches"]] == ["Account No. 888888", "98-76-5432"]


@pytest.mark.parametrize("text", ["Ref 98-76-5432", "Ref 12345,87654321", "Ref 1 2 3 4 5 6 7 8", "Ref 123-456-7890", "Ref 12345-6789"])
def test_more_shapes_of_numbers_to_check(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "shape.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == 0 and found["numbersToCheck"] == [1]


@pytest.mark.parametrize("text", ["Paid 1,234,567.89", "Paid 1234567.89", "On 12-31-2026", "Call 907-555-0100", "Call (907) 555-0100", "Juneau AK 99801-1234", "Rows 100 200"])
def test_ordinary_numbers_need_no_look(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "plain.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["numbersToCheck"] == ([1] if text.startswith("Rows") else [])


def test_an_account_number_printed_one_digit_at_a_time(tmp_path, reader):
    src = pdf(tmp_path / "single.pdf", typed((72, 92, "Account No. 1 2 3 4 5 6 7 8 9"), (72, 300, "Total")))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert result["redactedMatchCount"] == 1 and "7 8" not in left(tmp_path / "out.pdf")


def test_a_second_account_number_after_a_comma_is_named(tmp_path, reader):
    found = search_sensitive_text({"path": pdf(tmp_path / "comma.pdf", typed((72, 92, "Account No. 12345678,87654321"))), "patterns": ["account"]})
    assert found["matchCount"] == 1 and found["numbersToCheck"] == [1]


@pytest.mark.parametrize("sides", [(False, True), (True, True)])
def test_status_boxes_at_the_side_of_a_number_in_boxes(tmp_path, reader, sides):
    digits = OTHER.replace("-", "")
    row = ("7" if sides[0] else "") + digits + "1"
    src = pdf(tmp_path / "sides.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, d, (72 + 20 * i, 400, 86 + 20 * i, 418), V=d) for i, d in enumerate(row)])
    result = redact(src, tmp_path / "out.pdf")
    image = pictures(tmp_path / "out.pdf")[0]
    assert result["redactedMatchCount"] == 2
    assert all(dark(image, 73 + 20 * i, HIGH - 417, 85 + 20 * i, HIGH - 401) > 0.98 for i in range(len(row)))


@pytest.mark.parametrize("how", ["covered", "see-through"])
def test_lettering_as_light_as_its_background(tmp_path, reader, how):
    src = pdf(tmp_path / "color.pdf", typed((72, 60, SSN)))
    sheet = Image.new("RGB", (900, 900), (128, 128, 128))
    ImageDraw.Draw(sheet).text((100, 400), SSN, font=ImageFont.truetype(str(FONT), 60), fill=(214, 100, 48))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        masks = {"SMask": image_stream(doc, Image.new("L", (900, 900), 0))} if how == "see-through" else {}
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, sheet, **masks))
        doc.pages[0].contents_add(b"q 300 0 0 300 150 100 cm /I Do Q" + (b" q 0.5 g 150 100 300 300 re f Q" if how == "covered" else b""))
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


def test_a_logo_drawn_in_a_color_keeps_real_text(tmp_path, reader):
    src = pdf(tmp_path / "logo.pdf", typed((72, 60, SSN), (72, 200, "Total")))
    sheet = scan([(72, 300, "LOGO")]).convert("1")
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=doc.make_stream(
            sheet.tobytes(), Type=Name.XObject, Subtype=Name.Image, Width=sheet.width, Height=sheet.height, ImageMask=True, BitsPerComponent=1))
        doc.pages[0].contents_add(b"q 1 0 0 rg 300 0 0 300 150 100 cm /I Do Q")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("start", ["2345 Total", "12/31/2026 Due"])
def test_the_next_line_set_far_to_the_right_stays(tmp_path, reader, start):
    src = pdf(tmp_path / "right.pdf", typed((72, 92, "Please pay from the account we have on file, which is ACCT 1234 5678"), (260, 106, start)))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert start in left(tmp_path / "out.pdf")


def test_an_empty_match_is_no_match(tmp_path, reader):
    src = pdf(tmp_path / "blank.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, "200.00", (72, 400, 200, 420), V="200.00")])
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.docinfo[Name.Title] = "Plan"
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf", regexes=["$"])
    assert result["verification"]["stampsNotChecked"] == []


def test_screen_reader_pieces_over_several_forms(tmp_path, reader):
    src = pdf(tmp_path / "forms.pdf", typed((72, 92, SSN)), typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        forms = {f"/F{i}": doc.make_stream(f"/Span <</ActualText ({part})>> BDC EMC".encode(), Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 9, 9])
                 for i, part in enumerate((SSN[:4], SSN[4:7], SSN[7:9], SSN[9:]))}
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(forms)
        doc.pages[0].contents_add(b"/F0 Do /F1 Do /F2 Do /F3 Do")
        doc.save(src)
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    redact(src, tmp_path / "out.pdf", approved_match_ids=[found[0]["matchId"]])


def test_a_picture_in_a_letter_nobody_uses(tmp_path, reader):
    src = pdf(tmp_path / "glyph.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        shapes = pikepdf.Dictionary(a=doc.make_stream(b"500 0 0 0 500 500 d1 0 0 400 400 re f"), b=doc.make_stream(b"500 0 d0 q 400 0 0 400 0 0 cm /I Do Q"))
        doc.pages[0].Resources.Font["/T3"] = doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Font, Subtype=Name.Type3, FontBBox=[0, 0, 500, 500], FontMatrix=pikepdf.Array([0.001, 0, 0, 0.001, 0, 0]), FirstChar=65, LastChar=66,
            Widths=[500, 500], CharProcs=shapes, Encoding=pikepdf.Dictionary(Type=Name.Encoding, Differences=pikepdf.Array([65, Name.a, Name.b])),
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(I=image_stream(doc, scan([(72, 92, SSN)]).convert("L"))))))
        doc.pages[0].contents_add(b"BT /T3 20 Tf 72 300 Td (A) Tj ET")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


def test_the_cropped_part_of_a_mask(tmp_path, reader):
    src = pdf(tmp_path / "halfmask.pdf", typed((72, 92, SSN)))
    base = Image.new("L", (600, 600), 255)
    ImageDraw.Draw(base).rectangle((100, 50, 500, 200), fill=60)
    mask = Image.new("L", (600, 600), 255)
    ImageDraw.Draw(mask).text((60, 430), SSN, font=ImageFont.truetype(str(FONT), 70), fill=0)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, base, SMask=image_stream(doc, mask)))
        doc.pages[0].contents_add(b"q 120 0 0 120 200 -60 cm /I Do Q")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("pattern, plain, odd", [
    ("ein", "90-1234567", "EIN 90-123 4567"), ("ssn", SSN, f"SSN {SSN[:5]} {SSN[5:]}"), ("account", "Account No. 12345678", "Ref 1 2 3 4-5 6 7 8")])
def test_a_known_number_in_other_groups(tmp_path, reader, pattern, plain, odd):
    src = pdf(tmp_path / "odd.pdf", typed((72, 92, plain)), typed((72, 92, odd), (72, 300, "Total")))
    result = redact(src, tmp_path / "out.pdf", patterns=[pattern])
    assert result["redactedMatchCount"] == 2 and not any(ch.isdigit() for ch in all_text(tmp_path / "out.pdf"))


@pytest.mark.parametrize("pattern, text", [("ein", "EIN 90-123 4567"), ("ssn", f"SSN {SSN[:5]} {SSN[5:]}")])
def test_a_number_in_odd_groups_is_named(tmp_path, reader, pattern, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "named9.pdf", typed((72, 92, text))), "patterns": [pattern]})
    assert found["matchCount"] == 1 or found["numbersToCheck"] == [1]


@pytest.mark.parametrize("text, matches, named", [
    ("Account No. 1 2 3 4-5 6 7 8", 1, []), ("Account No. 12345678,9876 5432", 1, [1]), ("Account No. 1234 - 5678", 1, [])])
def test_account_numbers_in_mixed_groups(tmp_path, reader, text, matches, named):
    found = search_sensitive_text({"path": pdf(tmp_path / "mixed.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == matches and found["numbersToCheck"] == named


def test_boxes_in_groups_with_status_boxes(tmp_path, reader):
    digits = OTHER.replace("-", "") + "12"
    src = pdf(tmp_path / "groups11.pdf", typed((72, 92, SSN)))
    at = [72 + 20 * i + (10 if i >= 3 else 0) + (10 if i >= 5 else 0) for i in range(11)]
    with_fields(src, lambda doc: [field(doc, d, (x, 400, x + 14, 418), V=d) for d, x in zip(digits, at)])
    redact(src, tmp_path / "out.pdf")
    image = pictures(tmp_path / "out.pdf")[0]
    assert all(dark(image, x + 1, HIGH - 417, x + 13, HIGH - 401) > 0.98 for x in at)


def test_a_day_that_does_not_exist_is_named(tmp_path, reader):
    src = pdf(tmp_path / "feb.pdf", typed((72, 92, "Account"), (200, 92, "Balance"), (72, 108, "02-31-2026"), (200, 108, "$902")))
    found = search_sensitive_text({"path": src, "patterns": ["account"]})
    assert found["matchCount"] == 1 or found["numbersToCheck"] == [1]


@pytest.mark.parametrize("day", ["12/31/2026 Due", "12-31-2026 Due"])
@pytest.mark.parametrize("where", [(72, 106), (190, 92)])
def test_a_date_after_an_account_number_stays(tmp_path, reader, day, where):
    src = pdf(tmp_path / "due.pdf", typed((72, 92, "ACCT 1234 5678"), (*where, day)))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    still = left(tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1 and day in still and "5678" not in still


def test_a_zip_code_and_a_year_below_it_are_no_number(tmp_path, reader):
    src = pdf(tmp_path / "zip.pdf", typed((72, 92, "Anchorage AK 99501"), (72, 106, "2025 return")))
    assert search_sensitive_text({"path": src, "patterns": ["ssn", "ein"]})["matchCount"] == 0


@pytest.mark.parametrize("text", ["SSN 2-6-82 32673", "31 4-8-67 9-8 7"])
def test_part_of_a_number_that_looks_like_a_day_is_named(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "day.pdf", typed((72, 92, text))), "patterns": ["ssn"]})
    assert found["matchCount"] == 1 or found["numbersToCheck"] == [1]


@pytest.mark.parametrize("pattern, plain, lines", [
    ("ssn", SSN, (SSN[:3] + SSN[4:6], SSN[7:])), ("ein", "90-1234567", ("90123", "4567"))])
def test_a_known_number_over_two_lines(tmp_path, reader, pattern, plain, lines):
    label = pattern.upper()
    src = pdf(tmp_path / "two.pdf", typed((72, 92, f"{label} {plain}")), typed((72, 92, f"{label} {lines[0]}"), (72, 106, lines[1]), (72, 300, "Total")))
    redact(src, tmp_path / "out.pdf", patterns=[pattern])
    assert not any(ch.isdigit() for ch in all_text(tmp_path / "out.pdf"))


def test_an_account_number_with_periods(tmp_path, reader):
    src = pdf(tmp_path / "dots.pdf", typed((72, 92, "ACCT 123456789")), typed((72, 92, "ACCT 123.456.789"), (72, 300, "Total")))
    assert redact(src, tmp_path / "out.pdf", patterns=["account"])["redactedMatchCount"] == 2
    assert not any(ch.isdigit() for ch in all_text(tmp_path / "out.pdf"))


@pytest.mark.parametrize("pattern, plain, odd", [
    ("ein", "90-1234567", "EIN 98123-4567"), ("account", "ACCT 888888", "ID 98765-4321"), ("ssn", SSN, "Spouse SSN 90 09 87 65 4"),
    ("ssn", SSN, "Spouse SSN 900.98.76.54"), ("ein", "90-1234567", "Tax ID 98 12 34 56 7")])
def test_a_number_in_a_known_shape_is_still_named(tmp_path, reader, pattern, plain, odd):
    found = search_sensitive_text({"path": pdf(tmp_path / "shape.pdf", typed((72, 92, plain)), typed((72, 92, odd))), "patterns": [pattern]})
    assert any(m["pageNumber"] == 2 for m in found["matches"]) or found["numbersToCheck"] == [2]


@pytest.mark.parametrize("text", ["Anchorage AK 99501-1234", "Boise ID 83701-1234", "Zip code: 99501-1234"])
def test_a_zip_code_needs_no_look(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "zip.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == 0 and found["numbersToCheck"] == []


def test_a_long_number_in_a_comment_is_named(tmp_path, reader):
    src = pdf(tmp_path / "note.pdf", typed((72, 92, SSN)), typed((72, 92, "Nothing")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[1].Annots = pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Text, Rect=[72, 400, 92, 420], Contents="Spouse SSN 900-98 76-54"))])
        doc.save(src)
    found = search_sensitive_text({"path": src, "patterns": ["ssn"]})
    assert any(m["pageNumber"] == 2 for m in found["matches"]) or found["numbersToCheck"] == [2]


def test_screen_reader_pieces_in_a_pattern(tmp_path, reader):
    src = pdf(tmp_path / "tile.pdf", typed((72, 92, SSN)))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        steps = "".join(f"/Span <</ActualText ({part})>> BDC EMC " for part in (SSN[:4], SSN[4:7], SSN[7:])) + "0 0 2 2 re f"
        doc.pages[0].Resources.Pattern = pikepdf.Dictionary(P=doc.make_stream(
            steps.encode(), Type=Name.Pattern, PatternType=1, PaintType=1, TilingType=1, BBox=[0, 0, 9, 9], XStep=9, YStep=9, Resources=pikepdf.Dictionary()))
        doc.pages[0].contents_add(b"q /Pattern cs /P scn 72 300 90 20 re f Q")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("size, rebuilt", [((200, 24), True), ((20, 24), False)])
def test_an_inline_picture_in_a_letter_nobody_uses(tmp_path, reader, size, rebuilt):
    src = pdf(tmp_path / "inline.pdf", typed((72, 92, SSN)))
    wide, high = size
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        stencil = b"" if rebuilt else b"/IM true "
        kind = b"/CS /G /BPC 8" if rebuilt else b"/BPC 1"
        data = bytes(wide * high) if rebuilt else bytes((wide + 7) // 8 * high)
        shape = b"500 0 0 0 500 500 d1 q 400 0 0 400 0 0 cm BI /W %d /H %d %s%s ID " % (wide, high, stencil, kind) + data + b" EI Q"
        doc.pages[0].Resources.Font["/T3"] = doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Font, Subtype=Name.Type3, FontBBox=[0, 0, 500, 500], FontMatrix=pikepdf.Array([0.001, 0, 0, 0.001, 0, 0]), FirstChar=65, LastChar=66,
            Widths=[500, 500], CharProcs=pikepdf.Dictionary(a=doc.make_stream(b"500 0 0 0 500 500 d1 0 0 400 400 re f"), b=doc.make_stream(shape)),
            Encoding=pikepdf.Dictionary(Type=Name.Encoding, Differences=pikepdf.Array([65, Name.a, Name.b])), Resources=pikepdf.Dictionary()))
        doc.pages[0].contents_add(b"BT /T3 20 Tf 72 300 Td (A) Tj ET")
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


@pytest.mark.parametrize("below", [3, 5])
def test_a_narrow_strip_of_a_mask_off_the_page(tmp_path, reader, below):
    src = pdf(tmp_path / "strip.pdf", typed((72, 92, SSN)))
    base, mask = Image.new("L", (1200, 1000), 255), Image.new("L", (1200, 1000), 255)
    ImageDraw.Draw(base).rectangle((100, 50, 900, 500), fill=60)
    ImageDraw.Draw(mask).text((60, 974), SSN, font=ImageFont.truetype(str(FONT), 24), fill=0)
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Resources.XObject = pikepdf.Dictionary(I=image_stream(doc, base, SMask=image_stream(doc, mask)))
        doc.pages[0].contents_add(f"q 120 0 0 100 200 -{below} cm /I Do Q".encode())
        doc.save(src)
    redact(src, tmp_path / "out.pdf")


def test_a_status_box_before_a_gap_near_the_end(tmp_path, reader):
    digits = "7" + OTHER.replace("-", "")
    at = [72 + 20 * i + (4 if i == 9 else 0) for i in range(10)]
    src = pdf(tmp_path / "seven.pdf", typed((72, 92, SSN)))
    with_fields(src, lambda doc: [field(doc, d, (x, 400, x + 14, 418), V=d) for d, x in zip(digits, at)])
    redact(src, tmp_path / "out.pdf")
    image = pictures(tmp_path / "out.pdf")[0]
    assert all(dark(image, x + 1, HIGH - 417, x + 13, HIGH - 401) > 0.98 for x in at)


def test_a_date_box_beside_an_account_box(tmp_path, reader):
    src = pdf(tmp_path / "datebox.pdf", typed((72, 388, "ACCT")))
    with_fields(src, lambda doc: [field(doc, v, box, V=v) for v, box in (("1234 5678", (110, 394, 180, 410)), ("12-31-2026", (190, 394, 260, 410)))])
    found = search_sensitive_text({"path": src, "patterns": ["account"]})["matches"]
    assert found and not any("2026" in m["text"] for m in found)


def test_the_start_of_an_account_number_is_no_account_number(tmp_path, reader):
    src = pdf(tmp_path / "invoice.pdf", typed((72, 92, "Account No. 123456 7890")), typed((72, 92, "Ref. 123456")))
    found = search_sensitive_text({"path": src, "patterns": ["account"]})
    assert {m["pageNumber"] for m in found["matches"]} == {1} and found["numbersToCheck"] == [2]


@pytest.mark.parametrize("pattern, text", [
    ("ssn", "Social Security No. 9008 - 7654 - 3"), ("ssn", "SSN: 90 087 6543"), ("ein", "Tax ID 9012 3456 7"), ("ein", "EIN 90-123 4567")])
def test_a_labeled_number_in_odd_groups_is_listed(tmp_path, reader, pattern, text):
    label, digits = text[:text.index("9")].strip(), "".join(ch for ch in text if ch.isdigit())
    src = pdf(tmp_path / "label.pdf", typed((72, 92, text)), typed((72, 92, f"See {digits[:7]}"), (72, 106, digits[7:]), (72, 300, "Total")))
    result = redact(src, tmp_path / "out.pdf", patterns=[pattern])
    still = all_text(tmp_path / "out.pdf")
    assert label in still and "Total" in still and not any(ch.isdigit() for ch in still)


@pytest.mark.parametrize("text", ["SSN 900.98-765.43", "TIN 9009.8-7654 3", "ACCT 98-76.5-43"])
def test_a_number_with_a_period_and_a_dash_is_found(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "mix.pdf", typed((72, 92, text))), "patterns": ["ssn", "account"]})
    assert found["matchCount"] == 1 or found["numbersToCheck"] == [1]


@pytest.mark.parametrize("lines, stays", [
    ([(72, 92, "Account No."), (72, 108, "123456 7890")], True), ([(72, 92, "Account No. 123456"), (72, 108, "7890")], False)])
def test_part_of_an_account_number_is_known_only_when_it_is_broken_over_lines(tmp_path, reader, lines, stays):
    """A heading on a line of its own is no reason to take the first group for a number of its own."""
    src = pdf(tmp_path / "invoice.pdf", typed(*lines), typed((72, 92, "Invoice 123456")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert "7890" not in left(tmp_path / "out.pdf") and ("123456" in left(tmp_path / "out.pdf", 1)) is stays


def test_a_known_number_on_an_indented_next_line(tmp_path, reader):
    src = pdf(tmp_path / "indent.pdf", typed((72, 92, SSN)), typed((72, 92, SSN[:4]), (102, 108, SSN[4:])))
    assert redact(src, tmp_path / "out.pdf")["redactedMatchCount"] == 2
    assert not left(tmp_path / "out.pdf", 1).strip()


def test_an_account_number_with_a_point_after_its_label_is_listed(tmp_path, reader):
    src = pdf(tmp_path / "point.pdf", typed((72, 92, "ACCT 888888")), typed((72, 92, "Account No. 123456.78"), (72, 300, "Paid 1234.56")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert left(tmp_path / "out.pdf", 1).split() == ["Paid", "1234.56"]


def test_grouped_digits_beside_a_year_are_named(tmp_path, reader):
    src = pdf(tmp_path / "w2.pdf", typed((72, 92, SSN)), typed((72, 92, "Employee SSN Federal Tax Withheld Year"), (72, 108, "90-09-87-65-4    2026")))
    assert redact(src, tmp_path / "out.pdf")["numbersToCheck"] == [2]


def test_an_unchecked_letter_below_a_number_over_two_lines_stays(tmp_path, reader):
    src = pdf(tmp_path / "below.pdf", typed((72, 92, SSN[:7]), (72, 108, f"{SSN[7:]} X")))
    found = search_sensitive_text({"path": src, "patterns": ["ssn"], "terms": ["X"]})["matches"]
    redact(src, tmp_path / "out.pdf", terms=["X"], approved_match_ids=[m["matchId"] for m in found if m["text"] != "X"])
    assert left(tmp_path / "out.pdf").split() == ["X"]


def test_a_crowded_row_with_a_wide_gap_is_named(tmp_path, reader):
    """Nine digits after a status digit, the last one a little apart."""
    places = [72 + 20 * i for i in range(9)] + [72 + 20 * 8 + 39]
    row = [(x, 92, ch) for x, ch in zip(places, "7" + OTHER.replace("-", ""))]
    result = redact(pdf(tmp_path / "row.pdf", typed((72, 300, SSN), *row)), tmp_path / "out.pdf")
    assert result["numbersToCheck"] == [1] or not any(ch.isdigit() for ch in left(tmp_path / "out.pdf"))


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_the_words_of_a_copy_lie_over_their_print(tmp_path, turn, monkeypatch):
    """Found by a search, in the right place whichever way the page is turned, and never under black."""
    place = [215, 500, 255, 514] if turn in (0, 180) else [300, 500, 314, 540]
    monkeypatch.setattr(picture_redaction, "read_page", lambda data, index, turned=None: [
        [("3456", [128, 678, 190, 692], True)], [("wages", place, True)]])
    src = pdf(tmp_path / "scan.pdf", lambda c: page(c, LINES))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Rotate = turn
        doc.save(src)
    assert redact(src, tmp_path / "out.pdf")["verification"]["notSearchable"] == []
    with pdfium.PdfDocument(tmp_path / "out.pdf") as doc:
        text = doc[0].get_textpage()
        assert text.get_text_range().split() == ["wages"]
        for i in range(5):
            x0, y0, x1, y1 = text.get_charbox(i)
            assert place[0] - 1 <= (x0 + x1) / 2 <= place[2] + 1 and place[1] - 1 <= (y0 + y1) / 2 <= place[3] + 1
    [image] = pictures(tmp_path / "out.pdf")
    assert dark(image, 125, 103, 185, 113) > 0.98


@pytest.mark.skipif(not ocr.available(), reason="no scan reader on this computer")
def test_a_copy_can_be_searched_and_redacted_again(tmp_path):
    src = pdf(tmp_path / "typed.pdf", typed((72, 92, f"Number {SSN} wages"), (72, 300, f"Spouse {OTHER}")))
    first = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    chosen = [m["matchId"] for m in first if m["text"] == SSN]
    redact_sensitive_text({"path": src, "output_path": str(tmp_path / "one.pdf"), "patterns": ["ssn"], "approved_match_ids": chosen})
    again = search_sensitive_text({"path": str(tmp_path / "one.pdf"), "patterns": ["ssn"]})
    assert [m["text"] for m in again["matches"]] == [OTHER] and again["scannedPages"] == [1]
    result = redact_sensitive_text({"path": str(tmp_path / "one.pdf"), "output_path": str(tmp_path / "two.pdf"), "patterns": ["ssn"]})
    only_pictures(tmp_path / "two.pdf")
    # The first copy is a scan, and a reader may miss a word on it. Then the page is named. It must find nothing left.
    assert result["verification"]["pictureMoreFound"] == [] and result["verification"]["notSearchable"] == [], result["verification"]
    with pdfium.PdfDocument(tmp_path / "two.pdf") as doc:
        words = doc[0].get_textpage().get_text_range()
    assert "7654" not in words and "3456" not in words
    assert ("wages" in words and "Spouse" in words) or result["verification"]["pictureNotRead"] == [1]


def read_as(monkeypatch, *pages):
    """A scan reader that finds these words: text, left, top and how sure it is."""
    def read(data, index, turned=None):
        said = pages[index] if index < len(pages) else []
        if said is None:
            return None
        return [[(word, [x + 7 * at, HIGH - y - 12, x + 7 * (at + len(word)), HIGH - y], sure)
                 for word, at in ((m[0], m.start()) for m in re.finditer(r"\S+", text))] for text, x, y, sure in said]
    monkeypatch.setattr(picture_redaction, "read_page", read)
    monkeypatch.setattr(picture_redaction, "skipped_print", lambda *_: False)


def test_an_account_number_with_a_point_below_its_heading_is_found(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "ACCT 888888")),
              typed((72, 92, "Account No."), (200, 92, "Balance"), (72, 108, "123456.78"), (200, 108, "$200")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert left(tmp_path / "out.pdf", 1).split() == ["Account", "No.", "Balance", "$200"]


def test_an_account_number_with_a_point_below_a_vague_heading_is_named(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "ACCT 888888")),
              typed((72, 92, "Account"), (200, 92, "Balance"), (72, 108, "123456.78"), (200, 108, "$200")))
    assert search_sensitive_text({"path": src, "patterns": ["account"]})["numbersToCheck"] == [2]


@pytest.mark.parametrize("row", ["90 - 09 - 87 - 65 - 4   2026", "90 09 87 65 4 2026", "2026 90 09 87 65 4", "17 90-09-87-65-4 2026"])
def test_an_odd_number_beside_another_column_is_named(tmp_path, reader, row):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed((72, 92, "Employee SSN Federal Tax Withheld Year"), (72, 108, row)))
    assert search_sensitive_text({"path": src, "patterns": ["ssn"]})["numbersToCheck"] == [2]


def test_a_listed_number_beside_another_column_is_not_named(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, f"{SSN} 12345 2026")))
    assert search_sensitive_text({"path": src, "patterns": ["ssn"]})["numbersToCheck"] == []


@pytest.mark.parametrize("sure", [True, False])
def test_a_number_only_the_reader_sees_is_reported_however_sure_it_was(tmp_path, monkeypatch, sure):
    read_as(monkeypatch, [], [(OTHER, 72, 92, sure)])
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed((72, 300, "wages")))
    verification = redact(src, tmp_path / "out.pdf")["verification"]
    assert verification["pictureMoreFound"] == [2] and verification["verified"] is False


@pytest.mark.parametrize("text", ["SSN 90 09 87 65 4", "Social Security number 90-09-87-65-4"])
def test_a_labeled_number_only_the_reader_sees_is_reported(tmp_path, monkeypatch, text):
    read_as(monkeypatch, [], [(text, 72, 92, True)])
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed((72, 300, "wages")))
    assert redact(src, tmp_path / "out.pdf")["verification"]["pictureMoreFound"] == [2]


def test_an_odd_number_only_the_reader_sees_is_named(tmp_path, monkeypatch):
    read_as(monkeypatch, [], [("90 09 87 65 4 2026", 72, 92, True)])
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed((72, 300, "wages")))
    assert redact(src, tmp_path / "out.pdf")["numbersToCheck"] == [2]


def test_a_number_that_stays_is_not_reported_by_the_last_checks(tmp_path, monkeypatch):
    read_as(monkeypatch, [(f"SSN {OTHER}", 72, 300, True)])
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN), (72, 300, f"SSN {OTHER}")))
    chosen = [m["matchId"] for m in search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"] if m["text"] == SSN]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=chosen)
    assert result["verification"]["verified"] is True and result["numbersToCheck"] == []


@pytest.mark.parametrize("head, number, gone", [
    ((72, 92), (480, 108), False), ((480, 92), (72, 108), False), ((72, 92), (72, 108), True), ((72, 92), (110, 108), True)])
def test_a_number_far_from_an_account_heading_stays_and_is_named(tmp_path, reader, head, number, gone):
    src = pdf(tmp_path / "a.pdf", typed((*head, "Account No."), (72, 300, "ACCT 888888"), (*number, "7654321")))
    result = redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert ("7654321" in left(tmp_path / "out.pdf")) is not gone
    assert result["numbersToCheck"] == ([] if gone else [1])


def test_an_account_number_that_runs_on_to_the_next_line_is_found(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "Please send all of the money to this Account No."), (72, 108, "7654321 today")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert "7654321" not in left(tmp_path / "out.pdf")


def test_pages_without_words_are_named(tmp_path, monkeypatch):
    read_as(monkeypatch, [("######", 72, 82, True)], [], [("wages", 72, 92, True)], None)
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed(), typed((72, 92, "wages")), typed((72, 92, "tips")))
    verification = redact(src, tmp_path / "out.pdf")["verification"]
    assert verification["noWords"] == [1, 2] and verification["notSearchable"] == [4] and verification["wordsLeftOut"] == []


def test_words_with_letters_of_any_kind_can_be_searched(tmp_path, monkeypatch):
    many = "".join(chr(0x4E00 + i) for i in range(90))
    read_as(monkeypatch, [("Wages Łukasz Ελένη Иван 王小明", 72, 300, True), (many, 72, 330, True), ("x" * 161, 72, 360, True)])
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)))
    verification = redact(src, tmp_path / "out.pdf")["verification"]
    with pdfium.PdfDocument(tmp_path / "out.pdf") as doc:
        text = doc[0].get_textpage()
        words = text.get_text_range()
        assert words.split() == ["Wages", "Łukasz", "Ελένη", "Иван", "王小明", many]
        box = text.get_charbox(words.index("Ł"))
    assert abs(box[0] - (72 + 7 * 6)) < 2
    assert PdfReader(str(tmp_path / "out.pdf")).pages[0].extract_text().split() == words.split()
    assert verification["wordsLeftOut"] == [1]


@pytest.mark.skipif(not ocr.available(), reason="no scan reader on this computer")
def test_the_words_beside_a_black_area_can_be_searched(tmp_path):
    src = pdf(tmp_path / "a.pdf", typed((72, 72, f"First SSN: {SSN} is hers"), (72, 102, f"Second SSN: {OTHER}")))
    first = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[m["matchId"] for m in first if m["text"] == SSN])
    with pdfium.PdfDocument(tmp_path / "out.pdf") as doc:
        words = doc[0].get_textpage().get_text_range().split()
    # The edge of the black may be read as one more letter.
    assert words[1].startswith("SSN:") and [words[0], *words[2:]] == ["First", "is", "hers", "Second", "SSN:", OTHER]
    assert result["verification"]["verified"] is True, result["verification"]


def test_a_digit_that_stands_out_past_the_black_stays_in_view_of_the_reader(tmp_path):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)))
    data = Path(src).read_bytes()
    with pdfium.PdfDocument(picture_redaction.blanked(data, {0: [[72, HIGH - 95, 138, HIGH - 78]]})) as doc:
        image = doc[0].render(scale=2).to_pil().convert("RGB")
    assert dark(image, 72, 78, 138, 95) == 0 and dark(image, 139, 78, 150, 95) > 0.05


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_a_word_only_the_second_reading_has_goes_in_its_place(turn):
    def at(x):
        box = [x, 10, x + 20, 20]
        return {0: box, 90: [10, x, 20, x + 20], 180: [-x - 20, 10, -x, 20], 270: [10, -x - 20, 20, -x]}[turn]
    words = [(text, at(30 * i), True) for i, text in enumerate(["First", "SSN:", "000", "is", "hers"])]
    below = [("Next", [b + 40 if turn % 180 == (90 if i % 2 == 0 else 0) else b for i, b in enumerate(at(0))], True)]
    first = [[words[0], words[3]], below]
    read = picture_redaction.also_read(first, [words[:2] + words[2:], below], [words[2][1]])
    assert [[w[0] for w in line] for line in read] == [["First", "SSN:", "is", "hers"], ["Next"]]
    assert picture_redaction.also_read(None, first, []) == first and picture_redaction.also_read(first, None, []) == first


@pytest.mark.parametrize("junk, place, clean", [
    ("1", [136, HIGH - 92, 142, HIGH - 82], True), ("3", [70, HIGH - 90, 75, HIGH - 84], True),
    # Here a digit really does stand out past the black.
    ("6", [140, HIGH - 92, 156, HIGH - 82], False)])
def test_letters_a_reader_makes_out_of_black_do_not_count(tmp_path, monkeypatch, junk, place, clean):
    lines = [[(junk, place, True)]]
    monkeypatch.setattr(picture_redaction, "read_page", lambda data, index, turned=None: lines if index == 0 else [])
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN), *([] if clean else [(150, 92, "6")])))
    verification = redact(src, tmp_path / "out.pdf", patterns=[], terms=[SSN])["verification"]
    assert verification["verified"] is clean and verification["pictureNotRead"] == ([] if clean else [1])


# Codex round 17, and what a test with 240 made-up tax pages found.


@pytest.mark.parametrize("second", ["2026", "1998"])
def test_a_heading_that_starts_with_a_year_does_not_hide_the_column_beside_it(tmp_path, reader, second):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "ACCT 888888")),
              typed((72, 92, "Account No."), (200, 92, f"{second} Balance"), (72, 108, "123456.78"), (200, 108, "$200")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert left(tmp_path / "out.pdf", 1).split() == ["Account", "No.", second, "Balance", "$200"]


@pytest.mark.parametrize("sure", [True, False])
def test_a_known_number_the_copy_shows_over_two_lines_is_blacked_out(tmp_path, monkeypatch, sure):
    """Drawn as lines on page 2, so that only the reader sees it."""
    shown = {"lines": [[("900-12-", [72, HIGH - 104, 121, HIGH - 92], True)], [("3456", [72, HIGH - 118, 100, HIGH - 106], sure)]]}

    def read(data, index, turned=None):
        if index == 0:
            return []
        with pdfium.PdfDocument(data) as doc:
            image = doc[1].render(scale=2).to_pil().convert("RGB")
        return [] if dark(image, 74, 94, 118, 102) > 0.9 else shown["lines"]
    monkeypatch.setattr(picture_redaction, "read_page", read)
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed((72, 300, "Total")))
    result = redact(src, tmp_path / "out.pdf")
    assert result["verification"]["foundInCopy"] == [{"pageNumber": 2, "count": 1}]
    image = pictures(tmp_path / "out.pdf")[1]
    assert dark(image, 74, 94, 118, 102) > 0.95 and dark(image, 74, 107, 98, 116) > 0.95


def test_what_the_copy_still_shows_is_blacked_out_but_not_a_number_that_stays(tmp_path, monkeypatch):
    hers = [(OTHER, [72, HIGH - 212, 150, HIGH - 198], True)]

    def read(data, index, turned=None):
        with pdfium.PdfDocument(data) as doc:
            image = doc[0].render(scale=2).to_pil().convert("RGB")
        more = [] if dark(image, 76, 402, 146, 410) > 0.9 else [[("900-55-4321", [72, HIGH - 412, 150, HIGH - 400], True)]]
        return [hers, *more]
    monkeypatch.setattr(picture_redaction, "read_page", read)
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN), (72, 210, OTHER)))
    first = search_sensitive_text({"path": src, "patterns": ["ssn"]})["matches"]
    result = redact(src, tmp_path / "out.pdf", approved_match_ids=[m["matchId"] for m in first if m["text"] == SSN])
    image = pictures(tmp_path / "out.pdf")[0]
    assert dark(image, 76, 402, 146, 410) > 0.95 and dark(image, 72, 198, 150, 212) < 0.5
    assert result["verification"]["foundInCopy"] == [{"pageNumber": 1, "count": 1}] and result["verification"]["pictureMoreFound"] == []


@pytest.mark.parametrize("text", ["Account: 123456.78", "ACCT 456789.02", "Account No. A123456.78"])
def test_a_labeled_account_number_with_a_point_is_listed_or_named(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "a.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == 1 or found["numbersToCheck"] == [1]


@pytest.mark.parametrize("text", ["Account: 12345.78", "Account: $123,456.78"])
def test_an_amount_after_account_is_not_named(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "a.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == 0 and found["numbersToCheck"] == []


def test_a_number_a_person_typed_in_is_found_however_the_line_breaks(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, SSN)), typed((72, 92, "SSN 90012"), (72, 108, "3456"), (72, 300, "Total")))
    redact(src, tmp_path / "out.pdf", patterns=[], terms=[SSN])
    assert left(tmp_path / "out.pdf", 1).split() == ["SSN", "Total"]


def test_a_whole_second_reading_replaces_a_part():
    part, whole = ("900-", [72, 690, 100, 702], False), ("900-98-7654", [72, 690, 150, 702], True)
    name = ("Jane", [20, 690, 60, 702], True)
    read = picture_redaction.also_read([[name, part]], [[name, whole]], [])
    assert [[w[0] for w in line] for line in read] == [["Jane", "900-98-7654"]]
    # A second reading that has less changes nothing.
    assert picture_redaction.also_read([[name, whole]], [[name, part]], []) == [[name, whole]]


def test_a_word_beside_black_that_was_first_read_with_it_stays_searchable():
    black, both = [100, 690, 170, 702], ("IIIwages", [100, 690, 212, 702], False)
    read = picture_redaction.also_read([[both]], [[("wages", [174, 690, 212, 702], True)]], [black])
    assert "wages" in [w[0] for line in read for w in line]


@pytest.mark.parametrize("pattern, first, second", [
    ("account", "Account No. 12345678", "1234/5678"), ("ssn", f"SSN {SSN}", "900/12/3456")])
def test_a_known_number_with_slashes_is_found(tmp_path, reader, pattern, first, second):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, first)), typed((72, 92, f"Ref {second}")))
    redact(src, tmp_path / "out.pdf", patterns=[pattern])
    assert left(tmp_path / "out.pdf", 1).split() == ["Ref"]


@pytest.mark.parametrize("term, text", [
    ("\u0395\u03bb\u03ad\u03bd\u03b7", "\u0395\u03bb\u03ad\u03bd\u03b7"), ("\u0395\u03bb\u03ad\u03bd\u03b7", "\u0395\u03bb\u03b5\u03bd\u03b7"),
    ("\u0410\u043d\u0434\u0440\u0435\u0439", "\u0410\u043d\u0434\u0440\u0435\u0439"), ("\uae40\ubbfc", "\uae40\ubbfc"), ("Account", "\u0410\u0441count")])
def test_a_name_in_other_letters_is_found(term, text):
    (_, rx), = text_redaction._compile_matchers([term], [], [])
    assert rx.search(text.translate(picture_redaction.LOOKALIKES))


def test_an_account_number_with_two_points_is_taken_whole(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "Account No. 123.456.789")), typed((72, 92, "Ref. 123456")))
    assert [m["text"] for m in search_sensitive_text({"path": src, "patterns": ["account"]})["matches"]] == ["Account No. 123.456.789"]


@pytest.mark.parametrize("label", ["Member number", "Policy No.", "Loan #", "Contract number:", "Checking", "Savings:"])
@pytest.mark.parametrize("below", [True, False])
def test_account_numbers_with_other_names_are_found(tmp_path, reader, label, below):
    lines = [(72, 92, label), (72, 106, "98765432")] if below else [(72, 92, f"{label} 98765432")]
    redact(pdf(tmp_path / "a.pdf", typed(*lines)), tmp_path / "out.pdf", patterns=["account"])
    assert not any(ch.isdigit() for ch in left(tmp_path / "out.pdf", 0))


@pytest.mark.parametrize("text", ["Savings 125000", "Policy 123456 is ours", "Loan 250000 at 6%"])
def test_a_round_amount_beside_such_a_word_stays(tmp_path, reader, text):
    assert search_sensitive_text({"path": pdf(tmp_path / "a.pdf", typed((72, 92, text))), "patterns": ["account"]})["matchCount"] == 0


@pytest.mark.parametrize("text", ["Invoice 489821", "OMB No. 1545-0074", "CUSIP 820037A33", "Phone (907) 555-1234", "Shares: 2418.9513"])
def test_a_number_whose_label_says_what_it_is_is_not_named(tmp_path, reader, text):
    assert search_sensitive_text({"path": pdf(tmp_path / "a.pdf", typed((72, 92, text))), "patterns": ["ssn", "account"]})["numbersToCheck"] == []


def test_the_report_says_which_numbers_to_look_at_without_writing_them_out(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "Ref 77701234"), (72, 120, "Ref 77705678")))
    found = search_sensitive_text({"path": src, "patterns": ["account"]})
    assert found["numberEndings"] == [{"pageNumber": 1, "endings": ["1234", "5678"], "more": 0}]


@pytest.mark.parametrize("said", [["6661 24825"], ["89 98528108"], ["|5|8|10|0|20|7|7|"], ["2 2000006 1"], ["5810 2077"]])
def test_a_badly_read_number_below_its_heading_is_found_on_a_scan(said):
    lines = [[("SSN", [72, 700, 90, 706], True), ("Date", [300, 700, 320, 706], True)],
             [(w, [72 + 24 * k, 688, 92 + 24 * k, 696], True) for k, w in enumerate(said[0].split())] + [("12/16/2025", [300, 688, 340, 696], True)]]
    found = text_redaction._below_tax_heads(lines, {"pattern:ssn"})
    assert [text for text, _ in found] == said


@pytest.mark.parametrize("value", ["12/16/2025", "782,159.39", "XXX-XX-1461", "12345"])
def test_other_things_below_such_a_heading_stay(value):
    lines = [[("SSN", [72, 700, 90, 706], True)], [(value, [72, 688, 130, 696], True)]]
    assert text_redaction._below_tax_heads(lines, {"pattern:ssn"}) == []


def test_a_match_that_was_only_in_a_comment_is_counted_apart(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "Nothing here")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        doc.pages[0].Annots = doc.make_indirect(pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.Text, Rect=[300, 300, 320, 320], Contents=f"SSN {SSN}"))]))
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf")
    assert result["redactedMatchCount"] == 1 and result["onlyInComments"] == 1


def test_a_page_the_reader_sees_nothing_on_is_read_again_smaller(monkeypatch, tmp_path):
    sizes = []

    def once(png):
        with Image.open(png) as image:
            sizes.append(image.width)
        return ([], None) if len(sizes) == 1 else ([{"t": "Total", "box": [0.1, 0.1, 0.2, 0.12], "conf": 99.0}], None)
    monkeypatch.setattr(ocr, "_BACKENDS", [("stand-in", lambda: True, once)])
    monkeypatch.delenv("WPT_OCR_ENGINE", raising=False)
    with pdfium.PdfDocument(pdf(tmp_path / "a.pdf", typed((72, 92, "Total")))) as doc:
        words, problem, _ = ocr.ocr_page(doc[0])
    assert [w["t"] for w in words] == ["Total"] and problem is None and sizes[1] < sizes[0]


def test_a_word_beside_a_single_word_goes_on_the_right_side():
    one, two = ("900-12-", [72, 690, 120, 702], True), ("3456", [122, 690, 150, 702], True)
    for first, second in ((one, [one, two]), (two, [one, two])):
        assert [[w[0] for w in line] for line in picture_redaction.also_read([[first]], [second], [])] == [["900-12-", "3456"]]


@pytest.mark.parametrize("digits, named", [("1 3 . 2 9 5 9", True), ("1 . . 2", False)])
def test_boxes_of_which_the_reader_got_only_some_digits_name_the_page(tmp_path, monkeypatch, digits, named):
    row = [(d, [72 + 17 * k, 680, 80 + 17 * k, 692], True) for k, d in enumerate(digits.split()) if d != "."]
    monkeypatch.setattr(picture_redaction, "read_page", lambda *_, **__: [[("Social security number", [72, 698, 160, 706], True)], row])
    src = pdf(tmp_path / "a.pdf", typed((72, 300, "Total")))
    assert redact(src, tmp_path / "out.pdf")["numbersToCheck"] == ([1] if named else [])


# Codex round 18.


@pytest.mark.parametrize("text", [
    "Checking No. 123456.78", "Savings # 1234/5678", "Account No. 1234A5678", "Policy No. 4567B8901", "Loan Number 12-345B-678", "Account No. 1234/5678"])
def test_an_account_number_right_after_a_sure_label_is_found_in_any_form(tmp_path, reader, text):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "Account No. 888888")), typed((72, 92, text), (72, 300, "Total")))
    redact(src, tmp_path / "out.pdf", patterns=["account"])
    assert not any(ch.isdigit() for ch in left(tmp_path / "out.pdf", 1))


@pytest.mark.parametrize("text", ["Account 1234A5678", "Checking 1234/5678"])
def test_a_number_after_a_label_that_says_less_is_listed_or_named(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "a.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == 1 or found["numbersToCheck"] == [1]


@pytest.mark.parametrize("text", ["Account No. 12/31/2025", "Savings 125,000.00", "Checking 1,234.56"])
def test_a_date_or_amount_after_such_a_label_stays(tmp_path, reader, text):
    found = search_sensitive_text({"path": pdf(tmp_path / "a.pdf", typed((72, 92, text))), "patterns": ["account"]})
    assert found["matchCount"] == 0


@pytest.mark.parametrize("term, text, kept", [(SSN, "SSN 900/12/3456", "SSN"), ("12312025", "Due 12/31/2025", "Due 12/31/2025")])
def test_a_typed_number_is_found_with_slashes_but_not_in_a_date(tmp_path, reader, term, text, kept):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, term)), typed((72, 92, text)))
    redact(src, tmp_path / "out.pdf", patterns=[], terms=[term])
    assert left(tmp_path / "out.pdf", 1).split() == kept.split()


def test_a_nearly_whole_first_reading_gives_way_to_the_whole_number():
    part, whole = ("900-98-765", [72, 690, 142, 702], True), ("900-98-7654", [72, 690, 150, 702], True)
    assert picture_redaction.also_read([[part]], [[whole]], []) == [[whole]]


@pytest.mark.parametrize("wanted, head, number", [("pattern:ssn", "EIN", "12-3456789"), ("pattern:ein", "SSN", "900-12-3456"), ("pattern:ssn", "TIN", "12-3456789")])
def test_a_tax_number_of_the_other_kind_stays(wanted, head, number):
    lines = [[(head, [72, 700, 90, 706], True)], [(number, [72, 688, 130, 696], True)]]
    assert text_redaction._below_tax_heads(lines, {wanted}) == []
    assert text_redaction._below_tax_heads(lines, {"pattern:ssn", "pattern:ein"})


def test_the_word_account_does_not_reach_across_a_table(tmp_path, reader):
    table = typed((72, 92, "Type"), (460, 92, "Invoice No."), (72, 108, "Account"), (460, 108, "12345678"))
    found = search_sensitive_text({"path": pdf(tmp_path / "a.pdf", table), "patterns": ["account"]})
    assert found["matchCount"] == 0 and found["numbersToCheck"] == [1]
    form = typed((72, 92, "Account No."), (460, 92, "12345678"))
    assert search_sensitive_text({"path": pdf(tmp_path / "b.pdf", form), "patterns": ["account"]})["matchCount"] == 1


def test_a_match_in_the_author_of_a_comment_leaves_what_the_comment_shows(tmp_path, reader):
    src = pdf(tmp_path / "a.pdf", typed((72, 92, "Nothing here")))
    with pikepdf.open(src, allow_overwriting_input=True) as doc:
        font = doc.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
        look = doc.make_indirect(pikepdf.Stream(
            doc, b"BT /F 14 Tf 2 6 Td (Approved for filing) Tj ET", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 160, 20],
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F=font))))
        doc.pages[0].Annots = doc.make_indirect(pikepdf.Array([doc.make_indirect(pikepdf.Dictionary(
            Type=Name.Annot, Subtype=Name.FreeText, Rect=[300, 300, 460, 320], T="Jane Doe", Contents="Approved for filing",
            AP=pikepdf.Dictionary(N=look)))]))
        doc.save(src)
    result = redact(src, tmp_path / "out.pdf", patterns=[], terms=["Jane Doe"])
    assert result["onlyInComments"] == 1 and dark(pictures(tmp_path / "out.pdf")[0], 300, HIGH - 320, 460, HIGH - 300) < 0.5
    result = redact(src, tmp_path / "two.pdf", patterns=[], terms=["Approved"])
    assert result["onlyInComments"] == 0 and dark(pictures(tmp_path / "two.pdf")[0], 302, HIGH - 318, 458, HIGH - 302) > 0.95


@pytest.mark.parametrize("term, text", [
    ("\u0395\u03bb\u03ad\u03bd\u03b7", "\u0395\u039b\u0395\u039d\u0397"), ("\u0395\u039b\u0395\u039d\u0397", "\u0395\u03bb\u03ad\u03bd\u03b7"),
    ("\u0410\u043d\u0434\u0440\u0435\u0439", "\u0410\u041d\u0414\u0420\u0415\u0419"), ("\u0410\u041d\u0414\u0420\u0415\u0419", "\u0410\u043d\u0434\u0440\u0435\u0439")])
def test_capitals_and_small_letters_are_alike_in_other_alphabets(term, text):
    (_, rx), = text_redaction._compile_matchers([term], [], [])
    assert rx.search(text.translate(picture_redaction.LOOKALIKES))
    assert picture_redaction.squeezed(term) == picture_redaction.squeezed(text)
    assert picture_redaction.loose(term).search(text.translate(picture_redaction.LOOKALIKES))


def test_a_word_read_again_beside_black_is_not_reported_missing():
    black, both, alone = [100, 690, 170, 702], ("IIIwages", [100, 690, 212, 702], False), ("wages", [174, 690, 212, 702], True)
    _, count, missed = picture_redaction._word_steps([[both, alone]], [black], 0, picture_redaction._Letters())
    assert (count, missed) == (1, 0)
    assert picture_redaction._word_steps([[both]], [black], 0, picture_redaction._Letters())[2] == 1
