"""Black out words that a person sees in a picture, such as a scanned page.

Taking a word out of the text layer of a scan hides nothing: the picture still
shows it, even under a black rectangle. When a match is part of a picture, the
whole copy is therefore built as a new file of page pictures with the words
painted out of their pixels. Nothing from the old file is carried over.
"""

from __future__ import annotations

from collections.abc import Iterable
from hashlib import sha256
from io import BytesIO
from datetime import date
import math
import re
import time
import unicodedata
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageChops, ImageDraw
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from . import ocr

DPI = 200
MAX_PIXELS = 16_000_000
MAX_PAGES = 500
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
MAX_DEPTH = 8
#: Letters with accents, as the plain letter: a name is often typed both ways.
ACCENTS = {chr(n): base for n in [*range(0xC0, 0x250), *range(0x1E00, 0x1F00)]
           if (base := unicodedata.normalize("NFD", chr(n))[0]) != chr(n) and base.isascii()}
#: Word and other programs print dashes, quotes and spaces that look ordinary and are not. Each stands for one character.
LOOKALIKES = str.maketrans({**ACCENTS, **{chr(n): chr(n - 0xFEE0) for n in range(0xFF01, 0xFF5F)},
                            **dict.fromkeys("\u2018\u2019\u201a\u201b\u02bc\u2032\xb4`", "'"), **dict.fromkeys("\u201c\u201d\u201e\u2033", '"'), **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\xad\ufe58\ufe63\uff0d\x02", "-"),
                            **dict.fromkeys("\xa0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u3000\t", " ")})
#: Words further apart than this, in points, are not read as one number. Forms print an SSN in boxes up to half an
#: inch apart, and missing one is worse than listing three amounts that a person can leave out.
MAX_GAP = 60.0
#: What looks like a day, with dashes.
DATE = r"(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])-(?:\d{4}|\d{2})(?!\d)|(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)"
#: Letters that fonts join into one.
JOINED = {"ffi": ("\ufb03", "\ufb00i", "f\ufb01"), "ffl": ("\ufb04", "\ufb00l", "f\ufb02"), "ff": ("\ufb00",), "fi": ("\ufb01",), "fl": ("\ufb02",),
          "st": ("\ufb05", "\ufb06")}
#: How finely a page is drawn to see whether its pictures are shown whole, and how many pictures are worth comparing.
COMPARE_SCALE = 1.5
MAX_PICTURES_COMPARED = 500
#: Shades of gray, of 255, that count as something to see in a picture.
FAINT = 0.5
#: An amount, a date or a short number.
PLAIN_NUMBER = re.compile(r"^(?:[($-]*\d{1,3}(?:,\d{3})*(?:\.\d\d)?\)?%?|\d{1,2}/\d{1,2}/\d{2,4}|\d{1,4})$")
#: A word read with less confidence than this, out of 100, is not relied on.
SURE = 60.0
#: Pictures covering this much of a page may hold words of their own. A logo is smaller.
PICTURE_SHARE = 0.03
Box = list[float]


class TooClose(ValueError):
    """A match to black out lies over one that is staying."""


class CannotRebuild(ValueError):
    """The copy is too large or slow to build, or does not check out."""


def _multiply(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j, e * g + f * i + k, e * h + f * j + l)


class PageArt:
    """Where a page draws pictures, and whether it shows or hides text."""

    def __init__(self, page: Any):
        self.pictures: list[Box] = []
        #: The picture itself for each place, where there is one.
        self.images: list[Any] = []
        #: How each picture is laid on the page.
        self.laid: list[tuple[float, ...] | None] = []
        #: Letters drawn in a font that does not say which letters they are.
        self.unsure_letters = False
        self.hidden_text = False
        self.shows_text = False
        #: Where each run of hidden text lies. Its end is a generous guess.
        self.hidden: list[Box] = []
        self.unreadable = False
        self.box = [float(v) for v in page.cropbox]
        self.box = [min(self.box[0], self.box[2]), min(self.box[1], self.box[3]),
                    max(self.box[0], self.box[2]), max(self.box[1], self.box[3])]
        self._walk(page, page.obj.get("/Resources") or _inherited(page.obj, "/Resources"), (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), 0)

    @staticmethod
    def _bounds(ctm: tuple[float, ...]) -> Box:
        a, b, c, d, e, f = ctm
        xs, ys = [e, e + a, e + c, e + a + c], [f, f + b, f + d, f + b + d]
        return [min(xs), min(ys), max(xs), max(ys)]

    def _walk(self, content: Any, resources: Any, ctm: tuple[float, ...], depth: int) -> None:
        if depth > MAX_DEPTH:
            self.unreadable = True
            return
        try:
            instructions = list(pikepdf.parse_content_stream(content))
        except (pikepdf.PdfError, ValueError, RuntimeError, TypeError):
            self.unreadable = True
            return
        xobjects = resources.get("/XObject") if isinstance(resources, Dictionary) else None
        stack: list[tuple[tuple[float, ...], int]] = []
        mode, leading, size, gone, unsure = 0, 0.0, 12.0, 0.0, False
        line = place = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        for operands, operator in instructions:
            op = str(operator)
            if op == "q":
                stack.append((ctm, mode))
            elif op == "Q" and stack:
                ctm, mode = stack.pop()
            elif op == "cm" and len(operands) >= 6:
                ctm = _multiply(tuple(float(v) for v in operands[:6]), ctm)
            elif op == "Tr" and operands:
                mode = int(operands[0])
            elif op == "Tf" and len(operands) >= 2:
                size = float(operands[1])
                font = (resources.get("/Font") or {}).get(str(operands[0])) if isinstance(resources, Dictionary) else None
                unsure = isinstance(font, Dictionary) and _unsearchable_font(font)
            elif op == "BT":
                line = place = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                gone = 0.0
            elif op == "Tm" and len(operands) >= 6:
                gone = 0.0
                line = place = tuple(float(v) for v in operands[:6])
            elif op == "TL" and operands:
                leading = float(operands[0])
            elif op in ("Td", "TD") and len(operands) >= 2:
                gone = 0.0
                if op == "TD":
                    leading = -float(operands[1])
                line = place = _multiply((1.0, 0.0, 0.0, 1.0, float(operands[0]), float(operands[1])), line)
            elif op == "T*":
                gone = 0.0
                line = place = _multiply((1.0, 0.0, 0.0, 1.0, 0.0, -leading), line)
            elif op == "gs" and operands and isinstance(resources, Dictionary):
                state = (resources.get("/ExtGState") or {}).get(str(operands[0]))
                mask = state.get("/SMask") if isinstance(state, Dictionary) else None
                if isinstance(mask, Dictionary) and isinstance(mask.get("/G"), Stream) and _shows_words(mask.get("/G"), resources, depth + 1):
                    # A mask can show words anywhere it is painted through.
                    self._add(list(self.box))
            elif op in ("Tj", "TJ", "'", '"'):
                if op in ("'", '"'):
                    gone = 0.0
                    line = place = _multiply((1.0, 0.0, 0.0, 1.0, 0.0, -leading), line)
                if not _has_letters(operands):
                    continue
                if mode in (3, 7):
                    self.hidden_text = True
                    gone += _longest(operands) * abs(size)
                    at = _multiply(place, ctm)
                    ends = [(at[4] + x * at[0] + y * at[2], at[5] + x * at[1] + y * at[3])
                            for x in (0.0, gone) for y in (-0.25 * abs(size), abs(size))]
                    self.hidden.append([min(x for x, _ in ends), min(y for _, y in ends), max(x for x, _ in ends), max(y for _, y in ends)])
                else:
                    self.shows_text = True
                    self.unsure_letters |= unsure
            elif op in ("scn", "SCN") and operands and isinstance(operands[-1], Name):
                paint = (resources.get("/Pattern") or {}).get(str(operands[-1])) if isinstance(resources, Dictionary) else None
                if isinstance(paint, Stream) and _holds_picture(paint, depth + 1):
                    # A picture laid down as tiles can be anywhere on the page.
                    self._add(list(self.box))
            elif op == "INLINE IMAGE":
                self._add(self._bounds(ctm), operands[0] if operands else None, ctm)
            elif op == "Do" and operands and isinstance(xobjects, Dictionary):
                target = xobjects.get(str(operands[0]))
                if not isinstance(target, Stream):
                    continue
                if target.get("/Subtype") == Name.Image:
                    self._add(self._bounds(ctm), target, ctm)
                elif target.get("/Subtype") == Name.Form:
                    matrix = target.get("/Matrix")
                    inner = _multiply(tuple(float(v) for v in matrix), ctm) if matrix is not None else ctm
                    self._walk(target, target.get("/Resources") or resources, inner, depth + 1)

    def _add(self, box: Box, image: Any = None, ctm: tuple[float, ...] | None = None) -> None:
        self.pictures.append(box)
        self.images.append(image)
        self.laid.append(ctm)

    def measure_hidden(self, page: Any) -> "PageArt":
        """Take the places of hidden text from the PDF reader, which knows how wide the letters are."""
        if self.hidden:
            found: list[Box] = []
            text = page.get_textpage()
            for i in range(text.count_chars()):
                drawn = pdfium_c.FPDFText_GetTextObject(text, i)
                if drawn and pdfium_c.FPDFTextObj_GetTextRenderMode(drawn) in (3, 7):
                    l, b, r, t = text.get_charbox(i, loose=True)
                    if r > l and t > b:
                        found.append([l, b, r, t])
            text.close()
            self.hidden = found or self.hidden
        return self

    def under(self, boxes: list[Box]) -> bool:
        """Whether a picture lies under any of these boxes, or may."""
        return self.unreadable or any(
            box[0] < pic[2] and pic[0] < box[2] and box[1] < pic[3] and pic[1] < box[3]
            for box in boxes for pic in self.pictures)

    def hidden_at(self, boxes: list[Box]) -> bool:
        """Whether one of these boxes may be part of a run of hidden text."""
        return any(_overlap([b[0] - 3, b[1] - 3, b[2] + 3, b[3] + 3], self.hidden) for b in boxes)

    def _share(self, areas: list[Box]) -> float:
        area = max(1.0, (self.box[2] - self.box[0]) * (self.box[3] - self.box[1]))
        return sum(max(0.0, min(a[2], self.box[2]) - max(a[0], self.box[0])) *
                   max(0.0, min(a[3], self.box[3]) - max(a[1], self.box[1])) for a in areas) / area

    def split(self, page: Any) -> tuple[list[Box], list[Box]]:
        """Pictures with hidden text over them, and pictures without. Blank ones, such as the empty strips some
        scanners cut a page into, are left out."""
        read, bare = [], []
        image = None
        for pic, drawn in zip(self.pictures, self.images):
            if _overlap(pic, self.hidden):
                read.append(pic)
                continue
            if image is None:
                frame = _frame(page)
                page.set_rotation(0)
                image = _draw(page, 1.0).convert("L")
            area = _region(pic, frame, 1.0, image.size)
            low, high = image.crop(area).getextrema() if area[0] < area[2] and area[1] < area[3] else (0, 0)
            # A picture that looks blank may be cropped or covered. What it holds is still in the file.
            if high - low > 16 or (drawn is not None and not _blank(drawn)):
                bare.append(pic)
        return read, bare

    def conceals(self, page: Any) -> bool:
        """Whether a picture holds something that is not seen here: it looks blank, or part of it is cropped or covered."""
        if not self.pictures:
            return False
        if len(self.pictures) > MAX_PICTURES_COMPARED:
            return True
        frame = _frame(page)
        page.set_rotation(0)
        image = _draw(page, 1.0).convert("L")
        for pic, drawn in zip(self.pictures, self.images):
            area = _region(pic, frame, 1.0, image.size)
            low, high = image.crop(area).getextrema() if area[0] < area[2] and area[1] < area[3] else (0, 0)
            if high - low <= 16 and (drawn is None or not _blank(drawn)):
                return True
        sharp = np.asarray(_draw(page, COMPARE_SCALE))
        return any(drawn is not None and ctm is not None and _partly_hidden(drawn, ctm, sharp, frame)
                   for drawn, ctm in zip(self.images, self.laid))

    def large_picture(self) -> bool:
        area = max(1.0, (self.box[2] - self.box[0]) * (self.box[3] - self.box[1]))
        shown = 0.0
        for pic in self.pictures:
            shown += max(0.0, min(pic[2], self.box[2]) - max(pic[0], self.box[0])) * \
                max(0.0, min(pic[3], self.box[3]) - max(pic[1], self.box[1]))
        # Many scanners cut a page into strips, so the pieces count together.
        return shown / area >= PICTURE_SHARE


def _spread(shade: Any, around: bool) -> Any:
    """How much the shades differ in each block of 8 by 8 dots, or in the block and 4 dots around it."""
    high, wide = -(-shade.shape[0] // 8) * 2, -(-shade.shape[1] // 8) * 2
    full = np.pad(shade, ((0, high * 4 - shade.shape[0]), (0, wide * 4 - shade.shape[1])), mode="edge").astype(np.int16)
    parts = full.reshape(high, 4, wide, 4)
    out = []
    for least, pick in ((parts.min(axis=(1, 3)), np.minimum), (parts.max(axis=(1, 3)), np.maximum)):
        grid = np.pad(least, 1, mode="edge")
        first, last = (0, 4) if around else (1, 3)
        rows = pick.reduce([grid[i:high + i:2][:high // 2] for i in range(first, last)])
        out.append(pick.reduce([rows[:, i:wide + i:2][:, :wide // 2] for i in range(first, last)]))
    return out[1] - out[0]


def _drawn_alone(image: Any, ctm: tuple[float, ...], box: Box, masks: bool) -> Any:
    """Shades of one picture drawn by itself on a white page that shows this area. Without its masks, all it holds is seen."""
    with pikepdf.Pdf.new() as sheet:
        one = sheet.add_blank_page(page_size=(box[2] - box[0], box[3] - box[1]))
        if isinstance(image, pikepdf.PdfInlineImage):
            plain = image.as_pil_image().convert("RGB")
            copy = sheet.make_stream(plain.tobytes(), Type=Name.XObject, Subtype=Name.Image, Width=plain.width, Height=plain.height,
                                     ColorSpace=Name.DeviceRGB, BitsPerComponent=8)
        else:
            copy = sheet.copy_foreign(image)
            for key in ("/OC",) if masks else ("/SMask", "/Mask", "/OC"):
                if key in copy:
                    del copy[key]
        one.obj.Resources = Dictionary(XObject=Dictionary(I=copy))
        a, b, c, d, e, f = ctm
        one.obj.Contents = sheet.make_stream(f"{a:.5f} {b:.5f} {c:.5f} {d:.5f} {e - box[0]:.5f} {f - box[1]:.5f} cm /I Do".encode())
        stream = BytesIO()
        sheet.save(stream)
    with pdfium.PdfDocument(stream.getvalue()) as doc:
        return np.asarray(_draw(doc[0], COMPARE_SCALE)).astype(np.int16)


def _partly_hidden(image: Any, ctm: tuple[float, ...], page: Any, frame: Box) -> bool:
    """Whether a picture or its mask holds detail that the page does not show: cropped, clipped, covered or see-through."""
    box = PageArt._bounds(ctm)
    if box[2] - box[0] > 5000 or box[3] - box[1] > 5000:
        return True
    try:
        over = max(frame[0] - box[0], frame[1] - box[1], box[2] - frame[2], box[3] - frame[3])
        fine = max([float(one.get("/Width") or 1) / max(1.0, box[2] - box[0]) for one in [image, image.get("/SMask"), image.get("/Mask")] if isinstance(one, Stream)]
                   or [image.width / max(1.0, box[2] - box[0])]) if over > 0.01 else 0.0
        # Six dots are the least that a digit needs.
        if over >= 4 or over * fine >= 6:
            # Part of it is off the page. Look at that part by itself.
            whole = _drawn_alone(image, ctm, box, False)
            x0, y0 = (math.ceil(v * COMPARE_SCALE) - 1 for v in (frame[0] - box[0], box[3] - frame[3]))
            x1, y1 = (int(v * COMPARE_SCALE) + 1 for v in (frame[2] - box[0], box[3] - frame[1]))
            inside = np.zeros(whole.shape[:2], bool)
            inside[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = True
            for part in [whole, *(_drawn_alone(image[key], ctm, box, False) for key in ("/SMask", "/Mask")
                                  if isinstance(image, Stream) and isinstance(image.get(key), Stream))]:
                if any(_differs(part[..., c], ~inside) for c in range(3)):
                    return True
        # The same page size gives the same dots, so what is not covered is the same in both. Each color by itself:
        # orange on gray may be as light as the gray.
        alone = _drawn_alone(image, ctm, frame, True)
        if alone.shape != page.shape:
            return True
        colors = range(3)
        masks = [image[key] for key in ("/SMask", "/Mask") if isinstance(image, Stream) and isinstance(image.get(key), Stream)]
        layers = [_drawn_alone(one, ctm, frame, False) for one in masks]
        if isinstance(image, Stream) and image.get("/ImageMask"):
            layers.append(alone)  # drawn in whatever color the page sets
        else:
            for c in colors:
                detail = _spread(alone[..., c], False)
                off = np.abs(page[..., c].astype(np.int16) - alone[..., c])
                high, wide = detail.shape
                changed = np.pad(off, ((0, high * 8 - off.shape[0]), (0, wide * 8 - off.shape[1]))).reshape(high, 8, wide, 8).max(axis=(1, 3))
                if ((detail > FAINT) & (changed > 0.5 * detail)).sum() >= 2:
                    return True
        if isinstance(image, Stream) and ("/SMask" in image or "/Mask" in image):
            under = _drawn_alone(image, ctm, frame, False)
            if any(((_spread(under[..., c], False) > FAINT) & (_alike(under[..., c], page[..., c]) < 0.5)).sum() >= 2 for c in colors):
                return True
        for layer in layers:
            shown = np.maximum.reduce([_alike(layer[..., 0], page[..., c]) for c in colors])
            if ((_spread(layer[..., 0], False) > FAINT) & (shown < 0.5)).sum() >= 2:
                return True
    except Exception:  # the readers raise many kinds of errors; a picture that cannot be compared is not known to be shown
        return True
    return False


def _alike(one: Any, two: Any) -> Any:
    """How far each block of 8 by 8 dots shows the same shapes in both, lighter or darker: 0 for not at all, 1 for the same."""
    high, wide = -(-one.shape[0] // 8), -(-one.shape[1] // 8)

    def blocks(dots: Any) -> Any:
        full = np.pad(dots.astype(np.float64), ((0, high * 8 - dots.shape[0]), (0, wide * 8 - dots.shape[1])), mode="edge").reshape(high, 8, wide, 8)
        return full - full.mean(axis=(1, 3), keepdims=True)

    a, b = blocks(one), blocks(two)
    size = np.sqrt((a * a).sum(axis=(1, 3)) * (b * b).sum(axis=(1, 3)))
    return np.abs((a * b).sum(axis=(1, 3))) / np.maximum(size, 1e-6)


def _differs(dots: Any, where: Any) -> bool:
    """Whether the dots of this area have detail, in at least two blocks of 8 by 8."""
    high, wide = -(-dots.shape[0] // 8), -(-dots.shape[1] // 8)
    room = ((0, high * 8 - dots.shape[0]), (0, wide * 8 - dots.shape[1]))
    ends = [getattr(np.pad(np.where(where, dots, none), room, constant_values=none).reshape(high, 8, wide, 8), how)(axis=(1, 3)) for none, how in ((-999, "max"), (999, "min"))]
    return bool((ends[0] - ends[1] > FAINT).sum() >= 2)


def _blank(image: Any) -> bool:
    """Whether a picture has nothing in it, and nothing in its masks."""
    try:
        if isinstance(image, pikepdf.PdfInlineImage):
            parts = [image.as_pil_image()]
        else:
            parts = [pikepdf.PdfImage(one).as_pil_image() for one in (image, image.get("/SMask"), image.get("/Mask")) if isinstance(one, Stream)]
        spans = [span for part in parts for span in part.convert("RGB").getextrema()]
    except Exception:  # the reader raises many kinds of errors; a picture it cannot open is not known to be blank
        return False
    return all(high - low <= FAINT for low, high in spans)


def _longest(operands: Any) -> float:
    """At most how far a string moves along its line, for text of size one."""
    items = operands[-1] if operands and isinstance(operands[-1], Array) else operands
    far = 0.0
    for item in items:
        if isinstance(item, pikepdf.String):
            far += len(bytes(item))
        elif not isinstance(item, Name):
            far += max(0.0, -float(item) / 1000)
    return far


def _has_letters(operands: Any) -> bool:
    items = operands[-1] if operands and isinstance(operands[-1], Array) else operands
    return any(isinstance(item, pikepdf.String) and bytes(item).strip(b" \0\t\r\n") for item in items)


def _inherited(node: Any, key: str) -> Any:
    for _ in range(64):
        if node is None:
            return None
        if node.get(key) is not None:
            return node.get(key)
        node = node.get("/Parent")
    return None


def picture_pages(pdf: pikepdf.Pdf, data: bytes) -> tuple[list[int], list[int], list[int]]:
    """Pages whose words were read from a picture, pages with a picture whose words were not, and pages
    with only small unread pictures beside their text, such as a logo or a pasted receipt."""
    read, unread, small = [], [], []
    with pdfium.PdfDocument(data) as doc:
        for index, page in enumerate(pdf.pages):
            art = PageArt(page).measure_hidden(doc[index])
            over, bare = art.split(doc[index])
            if over:
                read.append(index)
            if art.unreadable or art.unsure_letters or (bare and (art._share(bare) >= PICTURE_SHARE or not (art.shows_text or over))):
                unread.append(index)
            elif bare:
                small.append(index)
    return read, unread, small


def looks(note: Any) -> list[Any]:
    """Every appearance a mark has, shown or not."""
    found, streams = [note.get("/AP")], []
    while found:
        look = found.pop()
        if isinstance(look, Stream):
            streams.append(look)
        elif isinstance(look, Dictionary):
            found.extend(look.values())
    return streams


def _holds_picture(content: Any, depth: int) -> bool:
    """Whether a form, pattern or mark draws a picture, or may."""
    if depth > MAX_DEPTH or content.get("/Subtype") == Name.Image:
        return True
    try:
        if any(str(op) == "INLINE IMAGE" for _, op in pikepdf.parse_content_stream(content)):
            return True
    except (pikepdf.PdfError, ValueError, RuntimeError, TypeError):
        return True
    resources = content.get("/Resources")
    if isinstance(resources, Dictionary):
        if any(_unsure_font(font) for font in (resources.get("/Font") or {}).values()):
            return True
    return any(_holds_picture(item, depth + 1) for item in _listed(resources))


def _shows_words(group: Any, outer: Any, depth: int) -> bool:
    """Whether a mask may show words: it draws text or a picture, or shapes detailed enough to be letters."""
    if depth > MAX_DEPTH:
        return True
    resources = group.get("/Resources") or outer
    shapes = 0
    try:
        for operands, operator in pikepdf.parse_content_stream(group):
            op = str(operator)
            if op in ("INLINE IMAGE", "Tj", "TJ", "'", '"'):
                return True
            if op == "gs" and operands:
                state = (resources.get("/ExtGState") or {}).get(str(operands[0])) if isinstance(resources, Dictionary) else None
                if not isinstance(state, Dictionary) or isinstance(state.get("/SMask"), Dictionary):
                    return True
            shapes += op in ("c", "v", "y", "l", "re")
            if op == "scn" and operands and isinstance(operands[-1], Name):
                paint = (resources.get("/Pattern") or {}).get(str(operands[-1])) if isinstance(resources, Dictionary) else None
                if isinstance(paint, Stream) and _shows_words(paint, resources, depth + 1):
                    return True
            if op == "Do" and operands:
                inner = (resources.get("/XObject") or {}).get(str(operands[0])) if isinstance(resources, Dictionary) else None
                if not isinstance(inner, Stream) or inner.get("/Subtype") == Name.Image or _shows_words(inner, resources, depth + 1):
                    return True
    except (pikepdf.PdfError, ValueError, RuntimeError, TypeError):
        return True
    return shapes > 40


GLYPHS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
          "nine": "9", "hyphen": "-", "minus": "-", "period": ".", "space": " "}


def _names_disagree(font: Any) -> bool:
    """Whether a font's own names for its letters contradict the table that says what they mean."""
    from .text_redaction import _extract_tounicode_map
    encoding = font.get("/Encoding")
    names = encoding.get("/Differences") or [] if isinstance(encoding, Dictionary) else []
    meant, code = _extract_tounicode_map(font), 0
    for item in names:
        if not isinstance(item, Name):
            code = int(item)
            continue
        name = str(item)[1:]
        shown = GLYPHS.get(name, name if len(name) == 1 else None)
        if shown is not None and code in meant and meant[code] not in (shown, "\xad", "\xa0", "\u2010", "\u2011", "\u2212"):
            return True
        code += 1
    # With the usual encoding, or none, the codes for digits show digits.
    base = encoding.get("/BaseEncoding") if isinstance(encoding, Dictionary) else encoding
    about = font.get("/FontDescriptor")
    own = isinstance(about, Dictionary) and any(k in about for k in ("/FontFile", "/FontFile2", "/FontFile3"))
    if font.get("/Subtype") in (Name.Type1, Name.TrueType, Name.MMType1) and (base is not None or not own):
        named, code = set(), 0
        for item in names:
            named |= {code} if isinstance(item, Name) else set()
            code = code + 1 if isinstance(item, Name) else int(item)
        return any(meant.get(code, chr(code)) != chr(code) for code in range(0x30, 0x3A) if code not in named)
    return False


def _unsearchable_font(font: Any) -> bool:
    """Whether a page's words in this font cannot be searched, because the file does not say what its letters are."""
    if font.get("/ToUnicode") is not None:
        return _names_disagree(font)
    if font.get("/Subtype") == Name.Type0:
        return str(font.get("/Encoding")) in ("/Identity-H", "/Identity-V") or isinstance(font.get("/Encoding"), Stream)
    return _odd_names(font)


def _unsure_font(font: Any) -> bool:
    """Whether the letters a font shows cannot be told from the file, so its words are no better than a picture."""
    if font.get("/Subtype") == Name.Type3:
        return True
    if font.get("/ToUnicode") is not None:
        return _names_disagree(font)
    if font.get("/Subtype") == Name.Type0:
        return True
    return _odd_names(font)


def _odd_names(font: Any) -> bool:
    encoding = font.get("/Encoding")
    names = encoding.get("/Differences") or [] if isinstance(encoding, Dictionary) else []
    return any(isinstance(n, Name) and re.fullmatch(r"/(?!uni[0-9A-Fa-f]{4})[A-Za-z_.]*\d+", str(n)) for n in names)


def _dictionaries(pdf: pikepdf.Pdf) -> list[Any]:
    """Every dictionary and stream in the file, also those written inside another."""
    out, todo = [], [*pdf.objects, pdf.trailer]
    while todo:
        one = todo.pop()
        if isinstance(one, (Dictionary, Stream)):
            out.append(one)
            todo.extend(v for v in one.values() if isinstance(v, (Dictionary, Array)) and not v.is_indirect)
        elif isinstance(one, Array):
            todo.extend(v for v in one if isinstance(v, (Dictionary, Array)) and not v.is_indirect)
    return out


def leftovers(candidate: bytes) -> bool:
    """Whether the file holds anything besides what its pages and marks draw and what draws it: a picture nobody
    sees, a file, a script, a mask that may show words, or data of a kind that is not known here."""
    with pikepdf.open(BytesIO(candidate)) as pdf, pdfium.PdfDocument(candidate) as doc:
        known: set[tuple[int, int]] = set()

        def draws(content: Any, resources: Any, depth: int) -> bool:
            """Note what these drawing steps use. False when that cannot be told."""
            if depth > MAX_DEPTH:
                return False
            if isinstance(content, Stream):
                if content.objgen in known:
                    return True
                known.add(content.objgen)
            held = lambda kind, name: (resources.get(kind) or {}).get(str(name)) if isinstance(resources, Dictionary) else None  # noqa: E731
            try:
                steps = pikepdf.parse_content_stream(content, "Do scn SCN")
            except (pikepdf.PdfError, ValueError, RuntimeError, TypeError):
                return False
            for operands, operator in steps:
                name = operands[-1] if operands else None
                if not isinstance(name, Name):
                    continue
                item = held("/XObject" if str(operator) == "Do" else "/Pattern", name)
                if not isinstance(item, Stream):
                    continue
                if item.get("/Subtype") == Name.Image:
                    known.update(one.objgen for one in (item, item.get("/SMask"), item.get("/Mask")) if isinstance(one, Stream))
                elif not draws(item, item.get("/Resources") or resources, depth + 1):
                    return False
            return True

        for index, page in enumerate(pdf.pages):
            content = page.obj.get("/Contents")
            known.update(one.objgen for one in (content if isinstance(content, Array) else [content]) if isinstance(one, Stream))
            if not draws(page, page.obj.get("/Resources") or _inherited(page.obj, "/Resources"), 0):
                return True
            for mark in page.obj.get("/Annots") or []:
                for look in looks(mark) if isinstance(mark, Dictionary) else []:
                    if not draws(look, look.get("/Resources"), 0):
                        return True
            if PageArt(page).conceals(doc[index]):
                return True
        every = _dictionaries(pdf)
        for item in every:
            mask = item.get("/SMask")
            if isinstance(mask, Dictionary) and not isinstance(mask, Stream):
                group = mask.get("/G")
                if not isinstance(group, Stream) or _shows_words(group, None, 0) or not draws(group, group.get("/Resources"), 0):
                    return True
            if item.get("/Type") == Name.Font or "/BaseFont" in item or "/FontDescriptor" in item or "/FontBBox" in item:
                parts = [item.get(k) for k in ("/ToUnicode", "/Encoding", "/CIDToGIDMap", "/CIDSet", "/FontFile", "/FontFile2", "/FontFile3")]
                known.update(one.objgen for one in parts if isinstance(one, Stream))
                for shape in (item.get("/CharProcs") or {}).values():
                    if not draws(shape, item.get("/Resources"), 0) or _draws_more(shape):
                        return True
        for item in every:
            if not isinstance(item, Stream) or item.objgen in known:
                continue
            if "/FunctionType" in item or "/ShadingType" in item or item.get("/Subtype") == Name.XML or item.get("/Type") in (Name.XRef, Name.ObjStm):
                continue
            # A color profile says so itself.
            if "/N" in item and item.read_bytes()[36:40] == b"acsp":
                continue
            return True
    return False


def _draws_more(shape: Any) -> bool:
    """Whether one letter of a font holds a picture or words of its own. Nobody sees a letter that is not used."""
    try:
        for operands, operator in pikepdf.parse_content_stream(shape):
            if str(operator) in ("Do", "BT", "sh"):
                return True
            if str(operator) == "INLINE IMAGE":
                one = operands[0]
                # Old fonts draw each letter as a small stencil. One much wider than high could hold a whole number.
                small, large = sorted((one.width, one.height))
                if not one.image_mask or large > 300 or (small >= 6 and large > 3 * small):
                    return True
    except (pikepdf.PdfError, ValueError, RuntimeError, TypeError, AttributeError):
        return True
    return False


def untouched(before: bytes, after: bytes, boxes_by_page: dict[int, list[Box]]) -> set[int]:
    """Pages where every letter in the boxes is still in the text."""
    with pdfium.PdfDocument(before) as old, pdfium.PdfDocument(after) as new:
        return {i for i, boxes in boxes_by_page.items()
                if [one for one in _letters(old[i]) if _overlap(_middle(one[1]), boxes)]
                == [one for one in _letters(new[i]) if _overlap(_middle(one[1]), boxes)]}


def disturbed(before: bytes, after: bytes, boxes_by_page: dict[int, list[Box]], unplaced: dict[int, str]) -> set[int]:
    """Pages where taking the words out moved or removed other letters, or left some of the chosen ones.
    `unplaced` has the letters of chosen words whose place is not known."""
    out: set[int] = set()
    with pdfium.PdfDocument(before) as old, pdfium.PdfDocument(after) as new:
        for index in {*boxes_by_page, *unplaced}:
            stay = sorted((one for one in _letters(old[index]) if not _overlap(_middle(one[1]), boxes_by_page.get(index, []))), key=_place)
            left = sorted(_letters(new[index]), key=_place)
            gone, at = [], 0
            for one in stay:
                if at < len(left) and one[0] == left[at][0] and abs(one[1][0] - left[at][1][0]) <= 1 and abs(one[1][1] - left[at][1][1]) <= 1:
                    at += 1
                else:
                    gone.append(one[0])
            if at < len(left) or sorted(gone) != sorted("".join(unplaced.get(index, "").split())):
                out.add(index)
    return out


def _letters(page: Any) -> list[tuple[str, Box]]:
    text = page.get_textpage()
    out = []
    for i in range(text.count_chars()):
        code = pdfium_c.FPDFText_GetUnicode(text, i)
        l, b, r, t = text.get_charbox(i)
        if code > 32 and code not in (0xA0, 0xAD) and (r > l or t > b):
            out.append((chr(code), [l, b, r, t]))
    text.close()
    return out


def _middle(box: Box) -> Box:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return [x - 0.01, y - 0.01, x + 0.01, y + 0.01]


def _place(letter: tuple[str, Box]) -> tuple:
    return round(letter[1][1] / 2), round(letter[1][0]), letter[0]


class Word(str):
    """A word with the place of each of its letters."""
    places: list[Box]
    mark = False
    #: Whether it is one letter, or was put together from form boxes of one letter.
    single = False


def _word(text: str, places: list[Box], mark: bool = False) -> Word:
    word = Word(text)
    word.places, word.mark = places, mark
    return word


def lines_seen(page: Any, marks: list[tuple[str, Box]]) -> list[list[tuple[Word, Box]]]:
    """Words of a page and of its marks, in the lines a person sees, whatever order the file draws them in.
    A wide gap, such as between columns, starts a new line. Letters are read the way they are turned, and marks
    also the way the page is."""
    letters: dict[int, list[tuple[str, Box, Box]]] = {page.get_rotation() % 360: []}
    text = page.get_textpage()
    for i in range(text.count_chars()):
        code = pdfium_c.FPDFText_GetUnicode(text, i)
        tight = list(text.get_charbox(i))
        if code <= 32 or code == 0xA0 or tight[2] <= tight[0]:
            continue
        way = _way(text, i)
        letters.setdefault(way, []).append((chr(code), tight, list(text.get_charbox(i, loose=True))))
    text.close()
    if marks:
        letters.setdefault(0, [])
    # The boxes are also read by themselves: they may lie over print.
    return [line for way, some in letters.items() for these in ([some, []] if some and marks else [some]) for line in _lines_seen(these, marks, way)]


def characters(text: Any) -> str:
    """The page's letters, one for each place the PDF reader counts. Its own text leaves out letters it has no name for,
    which would put every later letter in the wrong place."""
    codes = (pdfium_c.FPDFText_GetUnicode(text, i) for i in range(text.count_chars()))
    return "".join(chr(c) if 0 < c < 0x110000 and not 0xD800 <= c < 0xE000 else "\ufffd" for c in codes)


def _way(text: Any, index: int) -> int:
    """How far a letter is turned to the left: 0, 90, 180 or 270."""
    return round(-math.degrees(pdfium_c.FPDFText_GetCharAngle(text, index)) / 90) * 90 % 360


def sideways(text: Any, index: int) -> bool:
    return _way(text, index) in (90, 270)


def _lines_seen(letters: list[tuple[str, Box, Box]], marks: list[tuple[str, Box]], way: int) -> list[list[tuple[Word, Box]]]:
    def seen(box: Box) -> Box:
        x0, y0, x1, y1 = box
        return {90: [y0, -x1, y1, -x0], 180: [-x1, -y1, -x0, -y0], 270: [-y1, x0, -y0, x1]}.get(way, [x0, y0, x1, y1])

    items = [(_word(ch, [tight]), seen(whole)) for ch, tight, whole in letters]
    # A form box is blacked out whole, wherever in it the letters are.
    items += [(_word(word, [box] * len(word), True), seen(box)) for word, box in marks]
    rows: list[list[tuple[Word, Box]]] = []
    for one in sorted(items, key=lambda w: -(w[1][1] + w[1][3])):
        low, high = one[1][1], one[1][3]
        row = next((r for r in reversed(rows[-6:]) if min(high, r[0][1][3]) - max(low, r[0][1][1]) > 0.6 * min(high - low, r[0][1][3] - r[0][1][1])), None)
        if row is None:
            rows.append([one])
        else:
            row.append(one)
    out: list[list[tuple[Word, Box]]] = []
    for row in rows:
        row.sort(key=lambda w: w[1][0])
        # How far apart the boxes of one number are. A box much farther on is something else.
        gaps = sorted(max(0.0, b[1][0] - a[1][2]) for a, b in zip(row, row[1:]) if a[0].mark and b[0].mark and len(a[0]) == len(b[0]) == 1)
        usual = gaps[len(gaps) // 2] if gaps else 0.0
        line: list[tuple[Word, Box]] = []
        end = 0.0
        for word, whole in row:
            tall = whole[3] - whole[1]
            last, before = line[-1] if line else (None, whole)
            gap = whole[0] - before[2]
            if last is None or whole[0] - end > MAX_GAP:
                line = [(word, whole)]
                out.append(line)
                word.single = len(word) == 1
            elif not word.mark and not last.mark and last.endswith(word) and abs(whole[2] - before[2]) < 0.15 * tall:
                pass  # The same letter drawn twice, to look bold.
            elif (not word.mark and not last.mark and -0.5 * tall < gap < 0.15 * tall and word != "$") or (
                    word.mark and last.mark and len(word) == 1 and last.single and gap < 2 * usual + 4):
                # Letters of one word, or one letter to a form box.
                joined = _word(last + word, [*last.places, *word.places], word.mark)
                joined.single = last.single
                line[-1] = (joined, _union(before, whole))
            else:
                word.single = len(word) == 1
                line.append((word, whole))
            end = max(end, whole[2]) if last is not None and line[0][0] is not word else whole[2]
    return out


def box_parts(lines: list[list[tuple[Word, Box]]]) -> list[list[tuple[Word, Box]]]:
    """Numbers over form boxes, taken apart at each gap wider than the rest. A box that stands beside a number, such as
    a count of dependents, is not part of it, but may be as near as its own groups are."""
    out = []
    for word, box in (item for line in lines for item in line):
        if not word.mark or not word.single or len(word) < 7:
            continue
        gaps = [max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3]) for a, b in zip(word.places, word.places[1:])]
        for at in (i + 1 for i, gap in enumerate(gaps) if gap > min(gaps) + 1):
            out += [[(_word(word[a:b], word.places[a:b], True), _around(word.places[a:b]))] for a, b in ((0, at), (at, len(word)))]
    return out


def crowded(lines: list[list[tuple[Word, Box]]], most: int = 14) -> list[tuple[str, list[Box]]]:
    """Rows of ten to fourteen boxes of one digit, in groups or not: a number of nine digits may be among them, with
    other boxes at its side."""
    out = []
    for line in lines:
        rows: list[list[tuple[Word, Box]]] = [[]]
        for word, box in line:
            if not (word.mark and word.single and word.isdigit()):
                rows.append([])
                continue
            if rows[-1] and box[0] - rows[-1][-1][1][2] > MAX_GAP / 2:
                rows.append([])
            rows[-1].append((word, box))
        out += [("".join(w for w, _ in row), [list(b) for w, _ in row for b in w.places]) for row in rows if 10 <= sum(len(w) for w, _ in row) <= most]
    return out


def is_date(text: str) -> bool:
    """Whether this is a day that exists, with dashes or slashes."""
    parts = re.split(r"[-/]", text.strip())
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return False
    year, month, day = parts if len(parts[0]) == 4 else (parts[2], parts[0], parts[1])
    try:
        date(int(year) if len(year) == 4 else 2000 + int(year), int(month), int(day))
    except ValueError:
        return False
    return len(year) == 2 or 1900 <= int(year) < 2100


_AMOUNT = (r"\$ ?\d[\d,]*(?:\.\d+)?|(?<![\d,.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?!\d|,\d)"
           # With a dash between it and more digits it is a part of a longer number.
           r"|(?<![\d.])(?<!\d-)(?<!\d -)(?<!\d - )\d+\.\d{1,2}(?![\d.]| ?- ?\d)"
           # A day. With a short year, only when no other digits stand beside it.
           r"|(?P<day>(?<![\d/-])(?:\d{4}[-/]\d{1,2}[-/]\d{2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}|(?<!\d )\d{1,2}[-/]\d{1,2}[-/]\d{2}(?! ?-? ?\d))(?![\d/-]))")
_STATE = (r"(?:A[KLRZ]|C[AOT]|D[CE]|FL|GA|HI|I[AL]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]|W[AIVY]) {1,2}\d{5}"
          # These two are also short for other things, so the ZIP code must be one of theirs.
          r"|(?:ZIP|Zip)(?: [Cc]ode| CODE)?:? {1,2}\d{5}|ID {1,2}83[2-8]\d\d|IN {1,2}4[67]\d{3}")
_KNOWN_KINDS = re.compile(
    _AMOUNT + r"|(?<![\d-])(?:1[- ])?(?:\([2-9]\d\d\) ?|[2-9]\d\d[- ])[2-9]\d\d-\d{4}(?![\d-])" + rf"|(?<![A-Za-z])(?:{_STATE})-\d{{4}}(?![\d-])")
_AMOUNTS = re.compile(_AMOUNT)


def _hide(kinds: re.Pattern[str], text: str) -> str:
    return kinds.sub(lambda m: m[0] if m["day"] and not is_date(m["day"]) else "x" * len(m[0]), text)


def odd_numbers(text: str, least: int, most: int, label: re.Pattern[str]) -> list[tuple[int, int]]:
    """Where a text has a number of this many digits, in whatever groups, that is none of the kinds everyone knows, or
    any number right after one of these labels."""
    out = []
    for m in re.finditer(r"\d(?:(?: ?[-.] ?| )?\d)+", _hide(_KNOWN_KINDS, text)):
        groups = re.split(r"[ .-]+", m[0])
        if least <= sum(map(len, groups)) <= most and (len(groups) == 1 or not all(re.fullmatch(r"(?:19|20)\d\d", g) for g in groups)):
            out.append(m.span())
    for m in label.finditer(_hide(_AMOUNTS, text)):
        if sum(ch.isdigit() for ch in m["number"]) >= 5:
            out.append(m.span("number"))
    return out


def long_numbers(lines: list[list[tuple[Word, Box]]], least: int, most: int, label: re.Pattern[str]) -> list[list[Box]]:
    """The places of such numbers on a page. Groups may be as far apart as words are, and boxes of one digit farther."""
    text, spans, last = "", [], None
    for line in lines:
        text, last = text + "\n" if text else "", None
        for word, box in line:
            if last is not None:
                single = len(word) == 1 and len(last[0]) == 1
                text += " " if box[0] - last[1][2] <= (MAX_GAP if single or word.mark else 1.2 * (box[3] - box[1])) else "\n"
            spans.append((len(text), len(text) + len(word), box, word))
            text += word.translate(LOOKALIKES)
            last = (word, box)
    return [[piece for a, b, box, word in spans if a < end and start < b for piece in _piece(word, box, a, b, start, end)]
            for start, end in odd_numbers(text, least, most, label)]


def _union(a: Box, b: Box) -> Box:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _listed(resources: Any) -> list[Any]:
    """The pictures, forms and patterns a list of resources names."""
    if not isinstance(resources, Dictionary):
        return []
    out = [item for kind in ("/XObject", "/Pattern") for item in (resources.get(kind) or {}).values()]
    for item in (resources.get("/ExtGState") or {}).values():
        mask = item.get("/SMask")
        if isinstance(mask, Dictionary):
            out.append(mask.get("/G"))
    return [item for item in out if isinstance(item, Stream)]


def _draw(page: Any, scale: float, marks: bool = False) -> Any:
    bitmap = page.render(scale=scale, draw_annots=marks, may_draw_forms=marks)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def _region(box: Box, frame: Box, scale: float, size: tuple[int, int], pad: float = 0.0) -> tuple[int, int, int, int]:
    return (max(0, math.floor((box[0] - frame[0] - pad) * scale)), max(0, math.floor((frame[3] - box[3] - pad) * scale)),
            min(size[0], math.ceil((box[2] - frame[0] + pad) * scale)), min(size[1], math.ceil((frame[3] - box[1] + pad) * scale)))


def still_shown(before: bytes, after: bytes, boxes_by_page: dict[int, list[Box]]) -> set[int]:
    """Pages where taking the words out of the text changed nothing a person sees, although something is there."""
    out: set[int] = set()
    with pdfium.PdfDocument(before) as old, pdfium.PdfDocument(after) as new:
        for index, boxes in boxes_by_page.items():
            pages = old[index], new[index]
            for page in pages:
                page.set_rotation(0)
            frame = _frame(pages[0])
            first, second = (_draw(page, 2.0) for page in pages)
            for box in boxes:
                area = _region(box, frame, 2.0, first.size)
                if area[0] >= area[2] or area[1] >= area[3]:
                    continue
                one, two = first.crop(area).convert("L"), second.crop(area).convert("L")
                low, high = one.getextrema()
                if high - low > 32 and ImageChops.difference(one, two).getextrema()[1] <= 16:
                    out.add(index)
    return out


def _frame(page: Any) -> Box:
    left, bottom, right, top = page.get_cropbox()
    media = page.get_mediabox()
    return [max(left, media[0]), max(bottom, media[1]), min(right, media[2]), min(top, media[3])]


def _grown(gray: Any, area: tuple[int, int, int, int], keep: list[tuple[int, int, int, int]]) -> tuple[tuple[int, int, int, int], bool]:
    """Text read from a picture sits near the words, not exactly on them. Widen the area until its edges are clear.

    Going sideways it steps over the gaps between letters, but not between
    words. Ruled lines of a form run on past the words, so they do not count,
    and the area never spreads into a match that is staying. Also says whether
    the edges came out clear.
    """
    left, top, right, bottom = area
    height = max(4, bottom - top)
    up, side = max(3, round(height * 0.6)), max(6, round(height * 1.2))
    x0, y0 = max(0, left - side), max(0, top - up)
    zone = np.asarray(gray.crop((x0, y0, min(gray.width, right + side), min(gray.height, bottom + up))), dtype=np.int16)
    if not zone.size:
        return area, False
    paper = int(np.bincount(zone.ravel().astype(np.int64), minlength=256).argmax())
    ink = np.abs(zone - paper) > 48
    ink[:, ink.mean(axis=0) > 0.9] = False
    ink[ink.mean(axis=1) > 0.9, :] = False
    l, t, r, b = left - x0, top - y0, right - x0, bottom - y0
    # A reader's box is looser than the letters. Start from the ink, so that a gap to the next word looks like one.
    within = ink[t:b, l:r]
    if within.any():
        across, down = np.flatnonzero(within.any(axis=0)), np.flatnonzero(within.any(axis=1))
        l, r = l + int(across[0]), l + int(across[-1]) + 1
        t, b = t + int(down[0]), t + int(down[-1]) + 1
    height = max(4, b - t)
    core = slice(t, b)
    while t > 0 and ink[t - 1, l:r].any():
        t -= 1
    while b < zone.shape[0] and ink[b, l:r].any():
        b += 1
    gap = max(3, math.ceil(height * 0.3))
    wide = zone.shape[1]
    # The core rows only: a line above or below must not pull the area sideways.
    rows = core
    while l > 0 and (near := np.flatnonzero(ink[rows, max(0, l - gap):l].any(axis=0))).size:
        l = max(0, l - gap) + int(near[0])
    while r < wide and (near := np.flatnonzero(ink[rows, r:r + gap].any(axis=0))).size:
        r += int(near[-1]) + 1
    clear = (t > 0 or y0 == 0) and (b < zone.shape[0] or y0 + b >= gray.height) and \
        (l > 0 or x0 == 0) and (r < wide or x0 + r >= gray.width)
    margin = max(2, round(height * 0.12))
    grown = [min(left, x0 + l - margin), min(top, y0 + t - margin), max(right, x0 + r + margin), max(bottom, y0 + b + margin)]
    for k in keep:
        across, down = min(right, k[2]) - max(left, k[0]), min(bottom, k[3]) - max(top, k[1])
        slack = max(1, round(0.12 * min(k[3] - k[1], k[2] - k[0], bottom - top)))
        if across > slack and down > slack:
            raise TooClose
        if not (grown[0] < k[2] and k[0] < grown[2] and grown[1] < k[3] and k[1] < grown[3]):
            continue
        # Stop at the edge of the match that is staying.
        if down <= slack and across > slack:
            if k[1] > top:
                grown[3] = min(grown[3], k[1])
            else:
                grown[1] = max(grown[1], k[3])
        elif k[0] > left:
            grown[2] = min(grown[2], k[0])
        else:
            grown[0] = max(grown[0], k[2])
    return (max(0, grown[0]), max(0, grown[1]), min(gray.width, grown[2]), min(gray.height, grown[3])), clear


def _overlap(box: Box, boxes: list[Box]) -> bool:
    return any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes)


def rebuild(
    data: bytes, boxes_by_page: dict[int, list[Box]], keep_by_page: dict[int, list[Box]], exact: set[int], deadline: float,
) -> tuple[bytes, dict[int, list[Box]], list[int]]:
    """A new file with one picture for each page, black where the boxes are.

    On the exact pages the words were already taken out as text, so the boxes
    are right and are not widened.

    Returns the file, what was blacked out on each page in PDF points, and the
    pages where ink ran on past the edge of a black area.
    """
    digests, black, points, unclear = [], {}, {}, []
    with pdfium.PdfDocument(data) as doc, pikepdf.Pdf.new() as out, pikepdf.open(BytesIO(data)) as source:
        if len(doc) != len(source.pages) or len(doc) > MAX_PAGES:
            raise CannotRebuild
        doc.init_forms()
        total = 0
        for index in range(len(doc)):
            if time.monotonic() > deadline:
                raise CannotRebuild
            page = doc[index]
            turn = page.get_rotation() % 360
            page.set_rotation(0)
            frame = _frame(page)
            wide, high = frame[2] - frame[0], frame[3] - frame[1]
            if not (wide > 0 and high > 0):
                raise CannotRebuild
            scale = min(DPI / 72, math.sqrt(MAX_PIXELS / (wide * high)))
            image = _draw(page, scale, marks=True)
            page.close()
            boxes = boxes_by_page.get(index, [])
            if boxes:
                gray = image.convert("L")
                staying = [_region(box, frame, scale, image.size) for box in keep_by_page.get(index, [])]
                pen = ImageDraw.Draw(image)
                for box in boxes:
                    area, clear = _region(box, frame, scale, image.size), True
                    if index not in exact:
                        area, clear = _grown(gray, area, staying)
                    if area[0] >= area[2] or area[1] >= area[3]:
                        raise CannotRebuild
                    pen.rectangle((area[0], area[1], area[2] - 1, area[3] - 1), fill=(0, 0, 0))
                    black.setdefault(index, []).append(area)
                    points.setdefault(index, []).append([
                        frame[0] + area[0] / scale, frame[3] - area[3] / scale, frame[0] + area[2] / scale, frame[3] - area[1] / scale])
                    if not clear and index not in unclear:
                        unclear.append(index)
            channels = image.split()
            if all(ImageChops.difference(channels[0], other).getextrema()[1] <= 8 for other in channels[1:]):
                image = image.convert("L")
            coded = BytesIO()
            image.save(coded, "JPEG", quality=85)
            total += coded.tell()
            if total > MAX_OUTPUT_BYTES:
                raise CannotRebuild
            digests.append(sha256(coded.getvalue()).hexdigest())
            fresh = out.add_blank_page(page_size=(wide, high))
            fresh.obj.MediaBox = Array([round(v, 4) for v in frame])
            if turn:
                fresh.obj.Rotate = turn
            unit = source.pages[index].obj.get("/UserUnit")
            if unit is not None:
                fresh.obj.UserUnit = float(unit)
            fresh.obj.Resources = Dictionary(XObject=Dictionary(Page=out.make_indirect(Stream(
                out, coded.getvalue(), Type=Name.XObject, Subtype=Name.Image, Width=image.width, Height=image.height,
                ColorSpace=Name.DeviceGray if image.mode == "L" else Name.DeviceRGB, BitsPerComponent=8, Filter=Name.DCTDecode))))
            fresh.obj.Contents = out.make_stream(
                f"q {wide:.4f} 0 0 {high:.4f} {frame[0]:.4f} {frame[1]:.4f} cm /Page Do Q".encode())
        coded = BytesIO()
        out.save(coded, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
    candidate = coded.getvalue()
    _confirm(candidate, digests, black)
    return candidate, points, unclear


def _confirm(candidate: bytes, digests: list[str], black: dict[int, list[tuple[int, int, int, int]]]) -> None:
    """The new file holds the new pictures and nothing else, and the areas are black in them."""
    with pikepdf.open(BytesIO(candidate), attempt_recovery=False) as pdf:
        allowed = {pdf.Root.objgen, pdf.Root.Pages.objgen}
        fine = len(pdf.pages) == len(digests) and set(pdf.Root.keys()) == {"/Type", "/Pages"} and "/Info" not in pdf.trailer
        for index, page in enumerate(pdf.pages):
            image = page.obj.Resources.XObject.Page
            allowed |= {page.obj.objgen, page.obj.Contents.objgen, image.objgen}
            fine = (fine and set(page.obj.keys()) <= {"/Type", "/Parent", "/MediaBox", "/Rotate", "/UserUnit", "/Resources", "/Contents"}
                    and set(page.obj.Resources.keys()) == {"/XObject"} and set(page.obj.Resources.XObject.keys()) == {"/Page"}
                    and sha256(image.read_raw_bytes()).hexdigest() == digests[index])
            if fine and black.get(index):
                pixels = pikepdf.PdfImage(image).as_pil_image().convert("L")
                fine = all(pixels.crop(area).getextrema()[1] <= 40 for area in black[index])
        if not fine or {item.objgen for item in pdf.objects} != allowed:
            raise CannotRebuild
    with pdfium.PdfDocument(candidate) as doc:
        for page in doc:
            if page.get_textpage().count_chars():
                raise CannotRebuild


def content_digest(item: Any) -> str:
    """The same for a stream however it is packed: saving a file may pack it again."""
    try:
        return sha256(item.read_bytes()).hexdigest()
    except (pikepdf.PdfError, ValueError, RuntimeError, NotImplementedError):
        return sha256(item.read_raw_bytes()).hexdigest()


def holds(candidate: bytes, digests: set[str]) -> bool:
    """Whether the file still holds one of these pictures, or one of the same width and height."""
    with pikepdf.open(BytesIO(candidate)) as pdf:
        return bool(digests) and any(
            isinstance(item, Stream) and (
                content_digest(item) in digests or f"{item.get('/Width')}x{item.get('/Height')}" in digests) for item in pdf.objects)


def upright(data: bytes, pages: Iterable[int]) -> dict[int, int]:
    """Pages whose letters do not stand upright as the page is shown, and the turn that would set them upright.
    A scan reader makes nonsense of letters that lie on their side."""
    out = {}
    with pdfium.PdfDocument(data) as doc:
        for index in pages:
            page = doc[index]
            text = page.get_textpage()
            ways = [_way(text, i) for i in range(text.count_chars()) if pdfium_c.FPDFText_GetUnicode(text, i) > 32]
            text.close()
            most = max(set(ways), key=ways.count) if ways else 0
            if ways and most != page.get_rotation() % 360:
                out[index] = most
    return out


def read_page(candidate: bytes, index: int, turned: int | None = None) -> list[list[tuple[str, Box, bool]]] | None:
    """What a scan reader makes of the finished page, marks and stamps included: lines of words with their
    places in PDF points and whether the reader was sure of them. None when nothing could read it."""
    if not ocr.available():
        return None
    with pdfium.PdfDocument(candidate) as doc:
        doc.init_forms()  # some form boxes are only drawn by the program that shows them
        page = doc[index]
        if turned is not None:
            page.set_rotation(turned)
        words, problem, _name = ocr.ocr_page(page)
        turn = page.get_rotation() % 360
        frame = _frame(page)
    if problem:
        return None
    ocr.ocr_lines(words)  # numbers the lines and the words in them
    lines: dict[int, list[dict]] = {}
    for word in words:
        lines.setdefault(word["r"], []).append(word)
    return [[(w["t"], _unturned(w["box"], turn, frame), not w.get("review") and w.get("conf", 100.0) >= SURE) for w in sorted(lines[row], key=lambda w: w["ro"])] for row in sorted(lines)]


def _garbled(word: str) -> bool:
    return sum(ch.isdigit() for ch in word) >= 3 and not PLAIN_NUMBER.match(word.strip(".,:;"))


def skipped_print(candidate: bytes, index: int, lines: list[list[tuple]], black: list[Box]) -> bool:
    """Whether a page shows something the size and shape of a printed number where the scan reader read no words.

    A word read with doubt that has digits and is not a plain amount or date counts as not read: it may be a
    number read wrong. Measured on the 108 made-up scans in tools/ocr-accuracy: it pointed at nine pages, three
    with a printed amount the reader had skipped and six with an amount it garbled, and noticed about four in
    five numbers of eight digits or more when they were taken out of the reading.
    """
    scale = 100 / 72
    with pdfium.PdfDocument(candidate) as doc:
        page = doc[index]
        frame = _frame(page)
        page.set_rotation(0)
        image = _draw(page, scale).convert("L")
    ink = np.asarray(image) < 128
    ink = ink & ~(_long_runs(ink, 36) | _long_runs(ink.T, 36).T)
    for box in [word[1] for line in lines for word in line if word[2] or not _garbled(word[0])] + black:
        l, t, r, b = _region([box[0] - 3, box[1] - 2, box[2] + 3, box[3] + 2], frame, scale, image.size)
        ink[t:b, l:r] = False
    # Close the gaps between letters, so that a number is one blob.
    pad = 6
    count = np.cumsum(np.pad(ink.astype(np.int32), ((0, 0), (pad + 1, pad))), axis=1)
    near = np.pad((count[:, 2 * pad + 1:] - count[:, :-2 * pad - 1]) > 0, ((0, 1), (0, 0)))
    growing: list[list[int]] = []
    for y, row in enumerate(near):
        step = np.diff(np.pad(row.astype(np.int8), 1))
        for left, right in zip(np.flatnonzero(step == 1).tolist(), np.flatnonzero(step == -1).tolist()):
            joined = [g for g in growing if g[0] < right and left < g[1]]
            growing = [g for g in growing if g not in joined]
            growing.append([min([left, *(g[0] for g in joined)]), max([right, *(g[1] for g in joined)]),
                            min([y, *(g[2] for g in joined)]), y + 1])
        for left, right, top, bottom in [g for g in growing if g[3] < y + 1]:
            if right - left - 2 * pad >= 36 and 4 * scale <= bottom - top <= 24 * scale \
                    and 0.12 <= ink[top:bottom, left:right].mean() <= 0.75:
                return True
        growing = [g for g in growing if g[3] == y + 1]
    return False


def _long_runs(ink: Any, least: int) -> Any:
    """Ruled lines: dark dots in a row longer than any letter."""
    padded = np.pad(ink.astype(np.int8), ((0, 0), (1, 1)))
    step = np.diff(padded, axis=1)
    rows, starts = np.nonzero(step == 1)
    _, ends = np.nonzero(step == -1)
    out = np.zeros_like(ink)
    for r, s, e in zip(rows, starts, ends):
        if e - s >= least:
            out[r, s:e] = True
    return out


def _unturned(box: list[float], turn: int, frame: Box) -> Box:
    """A place on the page as displayed, as a share of it from the top left, in PDF points."""
    points = []
    for x, y in ((box[0], box[1]), (box[2], box[3])):
        across, down = {0: (x, y), 90: (y, 1 - x), 180: (1 - x, 1 - y), 270: (1 - y, x)}[turn]
        points.append((frame[0] + across * (frame[2] - frame[0]), frame[3] - down * (frame[3] - frame[1])))
    (x0, y0), (x1, y1) = points
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def find_in_lines(lines: list[list[tuple[str, Box]]], patterns: list[re.Pattern[str]]) -> list[tuple[str, list[Box]]]:
    """Each match in the words that were read, once, with the boxes of its words. A match may run on to the
    next line. Where two overlap, the longer one is what the page says."""
    text, spans = "", []
    for word, box, *_ in (item for line in lines for item in line):
        text += " " if text and not text.endswith("-") and not word.startswith("-") else ""
        spans.append((len(text), len(text) + len(word), box, word))
        text += word.translate(LOOKALIKES)
    out: list[tuple[str, list[Box]]] = []
    seen: list[tuple[int, int]] = []


    def pieces(start: int, end: int) -> list[tuple[int, int, Box]]:
        # Letters of a form box all have the place of the box.
        return [(max(a, start) - start, min(b, end) - max(a, start), one) for a, b, box, word in spans if a < end and start < b
                for one in [_around(_piece(word, box, a, b, start, end))]]

    every = sorted({(a, b) for rx in patterns for a, b, whole in held_matches(rx, text, pieces) if whole}, key=lambda s: (s[0] - s[1], s[0]))
    for start, end in every:
        if any(start < b and a < end for a, b in seen):
            continue
        boxes = [piece for a, b, box, word in spans if a < end and start < b for piece in _piece(word, box, a, b, start, end)]
        seen.append((start, end))
        out.append((text[start:end], boxes))
    return out


def under_labels(lines: list[list[tuple]], number: re.Pattern[str]) -> list[tuple[str, list[Box]]]:
    """Account numbers below the heading of their column, as in a table: the lines between hold other columns."""
    words: list[tuple[str, str, Box]] = []
    for word, box, *_ in (item for line in lines for item in line):
        # Form boxes are read with the print around them and once more by themselves.
        if not getattr(word, "mark", False) or not any(w[1] == word and w[2] == box for w in words):
            words.append((str(word).translate(LOOKALIKES), word, box))
    out: list[tuple[str, list[Box]]] = []
    for line in lines:
        names = [(str(word).translate(LOOKALIKES), box) for word, box, *_ in line]
        for i, (name, box) in enumerate(names):
            head = re.fullmatch(r"\W*(?:ACCOUNT|ACCT|ACC|A/C)(S?)([.:#]*(?:NUMBERS?|NUM|NBR|NOS?)?)[.:#)]*", name, re.IGNORECASE)
            if head is None:
                continue
            sure, end = bool(head[2].strip(".:")), i + 1
            while end < len(names) and re.fullmatch(r"(?:NUMBERS?|NUM|NBR|NOS?|#)[.:#)]*", names[end][0], re.IGNORECASE):
                box, sure, end = _union(box, names[end][1]), True, end + 1
            tall = box[3] - box[1]
            after = names[end] if end < len(names) else None
            if after is not None and (after[0][:1].isdigit() or (not sure and after[1][0] - box[2] < 0.6 * tall)):
                continue  # The number follows, or this is the start of other words, such as Account Balance.
            low = box[1]
            for middle in sorted({(b[1] + b[3]) / 2 for _, _, b in words if (b[1] + b[3]) / 2 < box[1]}, reverse=True):
                row = sorted((w for w in words if w[2][1] < middle < w[2][3] and (w[2][1] + w[2][3]) / 2 < box[1]), key=lambda w: w[2][0])
                inside = [w for w in row if w[2][0] < box[2] + tall and box[0] - tall < w[2][2]]
                if not inside:
                    continue
                if low - max(w[2][3] for w in inside) > 3 * tall:
                    break
                # The cells of the row: numbers in groups stay together, and anything else or a gap starts another.
                cells: list[list[tuple[str, str, Box]]] = []
                for w in row:
                    near = cells and w[2][0] - cells[-1][-1][2][2] < 0.6 * tall and all(re.fullmatch(r"[A-Z]{0,3}-?[\d-]+", v[0], re.IGNORECASE) for v in (cells[-1][-1], w))
                    if near:
                        cells[-1].append(w)
                    else:
                        cells.append([w])
                fitting = [(min(c[-1][2][2], box[2]) - max(c[0][2][0], box[0]), k) for k, c in enumerate(cells)
                           if number.fullmatch(" ".join(w[0] for w in c))]
                overlap, best = max(fitting, default=(-math.inf, 0))
                if overlap <= -tall:
                    continue
                some = cells[best]
                text = " ".join(w[0] for w in some)
                # Below Account No. everything is one. Below Account alone, a date is a date.
                if sure or not is_date(text):
                    found = (text, [piece for w in some for piece in _piece(w[1], w[2], 0, len(w[1]), 0, len(w[1]))])
                    out += [found] if found not in out else []
                    low = min(w[2][1] for w in some)
    return out


def _around(boxes: list[Box]) -> Box:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _piece(word: str, box: Box, a: int, b: int, start: int, end: int) -> list[Box]:
    """The part of a word's box that a match takes up, a little generously, or exactly where the letters' places are known."""
    if isinstance(word, Word):
        out: list[Box] = []
        for place in word.places[max(start, a) - a:min(end, b) - a]:
            if out and place != out[-1] and not word.mark:
                out[-1] = _union(out[-1], place)
            elif not out or place != out[-1]:
                out.append(list(place))
        return out
    if start <= a and b <= end:
        return [box]
    # Read sideways, a word is taller than it is wide: leave its box whole.
    if box[3] - box[1] > box[2] - box[0]:
        return [box]
    step = (box[2] - box[0]) / (b - a)
    return [[max(box[0], box[0] + (max(start, a) - a - 0.5) * step), box[1],
             min(box[2], box[0] + (min(end, b) - a + 0.5) * step), box[3]]]


def _held(text: str, at: list[tuple[int, int, Box]], before: list[tuple[int, int, Box]], known: bool) -> int:
    """How much of a match stands together on the page. Numbers of three columns, or far down the page, are not one
    number: 125 | 10 | 2026. Each piece has its start, its length and its place. A label such as Account No. may stand
    well to the left of its number. What stands before the match says where its line starts. A known number was found
    elsewhere in the file, so its digits are no chance."""
    dashed = "-" in text.translate(LOOKALIKES)
    label = re.match(r"[^\W\d]", text) is not None
    first = next((i for i, ch in enumerate(text) if ch.isdigit()), 0)
    votes = sum((1 if b[3] - b[1] > b[2] - b[0] else -1) for _, n, b in at if n > 1)
    if not votes:
        votes = sum((1 if min(a[2], b[2]) > max(a[0], b[0]) else 0) - (1 if min(a[3], b[3]) > max(a[1], b[1]) else 0)
                    for (_, _, a), (_, _, b) in zip(at, at[1:]))
    turned = [(s, [b[1], b[0], b[3], b[2]] if votes > 0 else b) for s, _, b in at]
    breaks = []
    # Groups of digits stand near each other. Single digits may be in boxes.
    groups = max((len(run) for run in re.findall(r"\d+", text)), default=0) > 1
    row = [[b[1], b[0], b[3], b[2]] if votes > 0 else b for _, _, b in before]
    steps = [(a, b) for (_, a), (_, b) in zip(turned, turned[1:]) if min(a[3], b[3]) - max(a[1], b[1]) > 0.5 * min(a[3] - a[1], b[3] - b[1])]
    back = sum(1 if b[0] > a[0] else -1 for a, b in steps) < 0
    for (_, a), (start, b) in zip(turned, turned[1:]):
        tall = max(a[3] - a[1], b[3] - b[1])
        same_line = min(a[3], b[3]) - max(a[1], b[1]) > 0.5 * min(a[3] - a[1], b[3] - b[1])
        gap = max(b[0] - a[2], a[0] - b[2])
        if label and start <= first:
            apart = not same_line and max(b[1] - a[3], a[1] - b[3]) > 2 * tall
        elif same_line:
            apart = gap > (max(24.0, 3 * tall) if label and groups else MAX_GAP * (2 if dashed else 1))
        else:
            breaks.append(start)
            # It starts again at the other side, not farther along.
            apart = max(b[1] - a[3], a[1] - b[3]) > 2 * tall or (b[2] < a[0] if back else b[0] > a[2])
            if not apart and not back and not text[:start].rstrip().translate(LOOKALIKES).endswith("-"):
                # A line that runs on starts near where the line above it started.
                left = min(p[0] for _, p in turned if min(a[3], p[3]) > max(a[1], p[1]))
                for p in reversed(row):
                    if min(a[3], p[3]) > max(a[1], p[1]) and p[0] < left and left - p[2] < MAX_GAP:
                        left = p[0]
                starts = [p[0] for s, p in turned if s == 0 or s == first]
                # A year at the start of the next line is a year.
                apart = (label and re.match(DATE, text[start:].translate(LOOKALIKES)) is not None) or (abs(left - b[0]) > 72 and all(abs(x - b[0]) > 2 * tall for x in starts)) or (label and sum(ch.isdigit() for ch in text[:start]) >= 6 and re.match(r"(?:19|20)\d\d(?!\d)", text[start:]) is not None)
        if apart:
            return start
    if breaks and not dashed and not known and re.fullmatch(r"\d{5}\s+\d{4}|[\d\s]+\s(?:19|20)\d\d", text):
        return breaks[0]  # A ZIP code or other number, and a year on the next line.
    # A number may run on to the next line. Over three lines it is a column of numbers.
    return breaks[0] if len(breaks) > 1 and not label and not dashed else len(text)


def held_matches(rx: re.Pattern[str], text: str, places: Any) -> Iterable[tuple[int, int, bool]]:
    """Matches as start and end, and whether each stands together. One that runs too far is cut where it parts."""
    at = 0
    while at <= len(text) and (m := rx.search(text, at)) is not None:
        start, end = m.span()
        if end == start:
            at = end + 1
            continue
        cut = start + _held(text[start:end], places(start, end), places(max(0, start - 200), start), bool(m.groupdict().get("known")))
        if cut < end:
            yield start, end, False
            shorter = rx.match(text, start, cut)
            if shorter is None or shorter.end() == start:
                at = start + 1
                continue
            end = shorter.end()
        yield start, end, True
        at = end


def place(lines: list[list[tuple]], matches: list[dict[str, Any]]) -> tuple[dict[str, list[Box]], set[str]]:
    """Where each match is really seen on the page, by its id, and which of them the reader was sure of.

    A match that is not seen near its place is left out. When the same words
    stand in several places, the text layer's own spacing says which is which.
    """
    out: dict[str, list[Box]] = {}
    sure: set[str] = set()
    doubtful = [box for line in lines for _, box, *rest in line if rest and not rest[0]]
    groups: dict[str, list[dict[str, Any]]] = {}
    for m in matches:
        if m["boxesPdfPt"]:
            groups.setdefault(squeezed(m["text"]), []).append(m)
    found = find_in_lines(lines, [loose(text) for text in groups])
    for key, group in groups.items():
        seen = [boxes for text, boxes in found if squeezed(text) == key]
        best: tuple[int, float, dict[int, int]] | None = None
        for first in group:
            for boxes in seen:
                shift = _shift(first, boxes)
                if shift is None:
                    continue
                pairs = sorted(
                    (gap, g, s) for g, m in enumerate(group) for s, at in enumerate(seen)
                    if (own := _shift(m, at)) is not None and (gap := abs(own[0] - shift[0]) + abs(own[1] - shift[1])) <= _reach(m) / 3)
                chosen: dict[int, int] = {}
                total = 0.0
                for gap, g, s in pairs:
                    if g not in chosen and s not in chosen.values():
                        chosen[g] = s
                        total += gap
                score = (-len(chosen), total + 0.01 * (abs(shift[0]) + abs(shift[1])), chosen)
                if best is None or score[:2] < best[:2]:
                    best = score
        if best is None:
            continue
        # One of several was not read, so which one the others are is only a guess.
        whole = len(best[2]) == len(group) or len(group) == 1
        for g, s in best[2].items():
            out[group[g]["matchId"]] = seen[s]
            if whole and not any(_overlap(box, doubtful) for box in seen[s]):
                sure.add(group[g]["matchId"])
    return out, sure


def _reach(match: dict[str, Any]) -> float:
    a = match["boxesPdfPt"][0]
    return 3 * max(4.0, min(a[3] - a[1], a[2] - a[0]))


def _shift(match: dict[str, Any], boxes: list[Box]) -> tuple[float, float] | None:
    """How far a reading lies from a match, or None when any part of it is too far away to be the same words."""
    reach = _reach(match)
    around = [[b[0] - reach, b[1] - reach, b[2] + reach, b[3] + reach] for b in match["boxesPdfPt"]]
    if not all(any(a[0] <= b[0] and b[2] <= a[2] and a[1] <= b[1] and b[3] <= a[3] for a in around) for b in boxes):
        return None
    a, b = match["boxesPdfPt"][0], boxes[0]
    return b[0] - a[0], (b[1] + b[3] - a[1] - a[3]) / 2


def scraps(lines: list[list[tuple[str, Box]]], black: list[Box], removed: list[str], guessed: bool = True) -> bool:
    """Whether a word beside a black area could be a piece of what was removed, such as a last digit,
    or could not be read with certainty. Where the file itself gave the exact place, only a piece counts."""
    for word, box, *rest in (item for line in lines for item in line):
        part = squeezed(word)
        doubtful = guessed and bool(rest) and not rest[0]
        if not part or not (doubtful or any(part in whole for whole in removed)):
            continue
        for b in black:
            high = b[3] - b[1]
            wide = min(box[2], b[2]) - max(box[0], b[0])
            tall = min(box[3], b[3]) - max(box[1], b[1])
            if wide > 0 and tall > 0 and wide * tall >= 0.7 * (box[2] - box[0]) * (box[3] - box[1]):
                # Letters made out of solid black. The area was checked to be black all over.
                break
            # A longer piece also counts just above or below: the black area may be on the wrong line.
            slack = high if len(part) >= 3 and part.isdigit() and any(part in whole and part != whole for whole in removed) else 0.0
            if box[1] < b[3] + slack and b[1] - slack < box[3] and box[0] < b[2] + high and b[0] - high < box[2]:
                return True
    return False


def loose(text: str) -> re.Pattern[str]:
    """The same words however the reader spaced them or read their dashes."""
    return re.compile(letters(squeezed(text), r"[\s\-.,:#]*") or r"(?!)", re.IGNORECASE)


def letters(text: str, between: str) -> str:
    """A pattern for these letters with something allowed between them, also where a font joins them, such as fi, or
    keeps an accent apart."""
    out, at = [], 0
    while at < len(text):
        joined = next((k for k in JOINED if text[at:at + len(k)].casefold() == k), None)
        one = text[at:at + len(joined or " ")]
        plain = between.join(re.escape(ch) + "[\u0300-\u036f]*" for ch in one)
        out.append(f"(?:{plain}|{'|'.join(JOINED[joined])})" if joined else plain)
        at += len(one)
    return between.join(out)


def squeezed(text: str) -> str:
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text.translate(LOOKALIKES)) if not unicodedata.combining(ch))
    return re.sub(r"[\s\-.,:#]+", "", plain).casefold()
