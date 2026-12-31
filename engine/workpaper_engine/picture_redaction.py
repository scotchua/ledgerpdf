"""Black out words that a person sees in a picture, such as a scanned page.

Taking a word out of the text layer of a scan hides nothing: the picture still
shows it, even under a black rectangle. When a match is part of a picture, the
whole copy is therefore built as a new file of page pictures with the words
painted out of their pixels. Nothing from the old file is carried over.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
import re
import time
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageChops, ImageDraw
import pypdfium2 as pdfium

from . import ocr

DPI = 200
MAX_PIXELS = 16_000_000
MAX_PAGES = 500
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
MAX_DEPTH = 8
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
        self.hidden_text = False
        self.shows_text = False
        #: Where each run of hidden text starts, and whether it runs up or down the page.
        self.hidden: list[tuple[float, float, bool]] = []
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
        mode, leading = 0, 0.0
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
            elif op == "BT":
                line = place = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            elif op == "Tm" and len(operands) >= 6:
                line = place = tuple(float(v) for v in operands[:6])
            elif op == "TL" and operands:
                leading = float(operands[0])
            elif op in ("Td", "TD") and len(operands) >= 2:
                if op == "TD":
                    leading = -float(operands[1])
                line = place = _multiply((1.0, 0.0, 0.0, 1.0, float(operands[0]), float(operands[1])), line)
            elif op == "T*":
                line = place = _multiply((1.0, 0.0, 0.0, 1.0, 0.0, -leading), line)
            elif op == "gs" and operands and isinstance(resources, Dictionary):
                state = (resources.get("/ExtGState") or {}).get(str(operands[0]))
                mask = state.get("/SMask") if isinstance(state, Dictionary) else None
                if isinstance(mask, Dictionary) and isinstance(mask.get("/G"), Stream) and _holds_picture(mask.get("/G"), depth + 1):
                    # A picture used as a mask can show words anywhere it is painted through.
                    self.pictures.append(list(self.box))
            elif op in ("Tj", "TJ", "'", '"'):
                if op in ("'", '"'):
                    line = place = _multiply((1.0, 0.0, 0.0, 1.0, 0.0, -leading), line)
                if not _has_letters(operands):
                    continue
                if mode in (3, 7):
                    self.hidden_text = True
                    at = _multiply(place, ctm)
                    self.hidden.append((at[4], at[5], abs(at[1]) > abs(at[0])))
                else:
                    self.shows_text = True
            elif op in ("scn", "SCN") and operands and isinstance(operands[-1], Name):
                paint = (resources.get("/Pattern") or {}).get(str(operands[-1])) if isinstance(resources, Dictionary) else None
                if isinstance(paint, Stream) and _holds_picture(paint, depth + 1):
                    # A picture laid down as tiles can be anywhere on the page.
                    self.pictures.append(list(self.box))
            elif op == "INLINE IMAGE":
                self.pictures.append(self._bounds(ctm))
            elif op == "Do" and operands and isinstance(xobjects, Dictionary):
                target = xobjects.get(str(operands[0]))
                if not isinstance(target, Stream):
                    continue
                if target.get("/Subtype") == Name.Image:
                    self.pictures.append(self._bounds(ctm))
                elif target.get("/Subtype") == Name.Form:
                    matrix = target.get("/Matrix")
                    inner = _multiply(tuple(float(v) for v in matrix), ctm) if matrix is not None else ctm
                    self._walk(target, target.get("/Resources") or resources, inner, depth + 1)

    def under(self, boxes: list[Box]) -> bool:
        """Whether a picture lies under any of these boxes, or may."""
        return self.unreadable or any(
            box[0] < pic[2] and pic[0] < box[2] and box[1] < pic[3] and pic[1] < box[3]
            for box in boxes for pic in self.pictures)

    def hidden_at(self, boxes: list[Box]) -> bool:
        """Whether one of these boxes may be part of a run of hidden text."""
        return any(
            (box[0] - 3 <= x <= box[2] + 3) if upright else (box[1] - 3 <= y <= box[3] + 3 and x <= box[2] + 3)
            for box in boxes for x, y, upright in self.hidden)

    def _share(self, areas: list[Box]) -> float:
        area = max(1.0, (self.box[2] - self.box[0]) * (self.box[3] - self.box[1]))
        return sum(max(0.0, min(a[2], self.box[2]) - max(a[0], self.box[0])) *
                   max(0.0, min(a[3], self.box[3]) - max(a[1], self.box[1])) for a in areas) / area

    def regions(self) -> tuple[list[Box], list[Box]]:
        """Pictures with hidden text over them, and pictures without. Pieces that touch are one picture."""
        whole: list[Box] = []
        for pic in self.pictures:
            pic = list(pic)
            while True:
                near = next((w for w in whole if w[0] - 1 <= pic[2] and pic[0] <= w[2] + 1 and w[1] - 1 <= pic[3] and pic[1] <= w[3] + 1), None)
                if near is None:
                    break
                whole.remove(near)
                pic = [min(pic[0], near[0]), min(pic[1], near[1]), max(pic[2], near[2]), max(pic[3], near[3])]
            whole.append(pic)
        read = [w for w in whole if any(w[0] - 2 <= x <= w[2] + 2 and w[1] - 2 <= y <= w[3] + 2 for x, y, _ in self.hidden)]
        return read, [w for w in whole if w not in read]

    def large_picture(self) -> bool:
        area = max(1.0, (self.box[2] - self.box[0]) * (self.box[3] - self.box[1]))
        shown = 0.0
        for pic in self.pictures:
            shown += max(0.0, min(pic[2], self.box[2]) - max(pic[0], self.box[0])) * \
                max(0.0, min(pic[3], self.box[3]) - max(pic[1], self.box[1]))
        # Many scanners cut a page into strips, so the pieces count together.
        return shown / area >= PICTURE_SHARE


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


def picture_pages(pdf: pikepdf.Pdf) -> tuple[list[int], list[int], list[int]]:
    """Pages whose words were read from a picture, pages with a picture whose words were not, and pages
    with only small unread pictures beside their text, such as a logo or a pasted receipt."""
    read, unread, small = [], [], []
    for index, page in enumerate(pdf.pages):
        art = PageArt(page)
        over, bare = art.regions()
        if over:
            read.append(index)
        if art.unreadable or (bare and (art._share(bare) >= PICTURE_SHARE or not (art.shows_text or over))):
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


def _unsure_font(font: Any) -> bool:
    """Whether the letters a font shows cannot be told from the file, so its words are no better than a picture."""
    if font.get("/Subtype") == Name.Type3:
        return True
    if font.get("/ToUnicode") is not None:
        return False
    if font.get("/Subtype") == Name.Type0:
        return True
    encoding = font.get("/Encoding")
    names = encoding.get("/Differences") or [] if isinstance(encoding, Dictionary) else []
    return any(isinstance(n, Name) and re.fullmatch(r"/(?!uni[0-9A-Fa-f]{4})[A-Za-z_.]*\d+", str(n)) for n in names)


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
    """Whether the file still holds one of these streams."""
    with pikepdf.open(BytesIO(candidate)) as pdf:
        return bool(digests) and any(
            isinstance(item, Stream) and content_digest(item) in digests for item in pdf.objects)


def read_page(candidate: bytes, index: int) -> list[list[tuple[str, Box]]] | None:
    """What a scan reader makes of the finished page, marks and stamps included: lines of words with their
    places in PDF points. None when nothing could read it."""
    if not ocr.available():
        return None
    with pdfium.PdfDocument(candidate) as doc:
        page = doc[index]
        words, problem, _name = ocr.ocr_page(page)
        turn = page.get_rotation() % 360
        frame = _frame(page)
    if problem:
        return None
    ocr.ocr_lines(words)  # numbers the lines and the words in them
    lines: dict[int, list[dict]] = {}
    for word in words:
        lines.setdefault(word["r"], []).append(word)
    return [[(w["t"], _unturned(w["box"], turn, frame)) for w in sorted(lines[row], key=lambda w: w["ro"])] for row in sorted(lines)]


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
    for word, box in (item for line in lines for item in line):
        text += " " if text and not text.endswith("-") and not word.startswith("-") else ""
        spans.append((len(text), len(text) + len(word), box))
        text += word
    out: list[tuple[str, list[Box]]] = []
    seen: list[tuple[int, int]] = []
    every = sorted({m.span() for rx in patterns for m in rx.finditer(text) if m.end() > m.start()}, key=lambda s: (s[0] - s[1], s[0]))
    for start, end in every:
        if any(start < b and a < end for a, b in seen):
            continue
        seen.append((start, end))
        out.append((text[start:end], [_piece(box, a, b, start, end) for a, b, box in spans if a < end and start < b]))
    return out


def _piece(box: Box, a: int, b: int, start: int, end: int) -> Box:
    """The part of a word's box that a match takes up, a little generously."""
    if start <= a and b <= end:
        return box
    # Read sideways, a word is taller than it is wide: leave its box whole.
    if box[3] - box[1] > box[2] - box[0]:
        return box
    step = (box[2] - box[0]) / (b - a)
    return [max(box[0], box[0] + (max(start, a) - a - 0.5) * step), box[1],
            min(box[2], box[0] + (min(end, b) - a + 0.5) * step), box[3]]


def place(lines: list[list[tuple[str, Box]]], matches: list[dict[str, Any]]) -> dict[str, list[Box]]:
    """Where each match is really seen on the page, by its id. A match that is not seen near its place is left out."""
    seen = find_in_lines(lines, [loose(text) for text in {m["text"] for m in matches}])
    pairs = []
    for m in matches:
        if not m["boxesPdfPt"]:
            continue
        a = m["boxesPdfPt"][0]
        reach = 3 * max(4.0, min(a[3] - a[1], a[2] - a[0]))
        for number, (text, boxes) in enumerate(seen):
            b = boxes[0]
            across, down = abs(a[0] - b[0]), abs((a[1] + a[3]) - (b[1] + b[3])) / 2
            if squeezed(text) == squeezed(m["text"]) and across <= reach and down <= reach:
                pairs.append((across + down, m["matchId"], number))
    out: dict[str, list[Box]] = {}
    used = set()
    for _, match_id, number in sorted(pairs):
        if match_id not in out and number not in used:
            out[match_id] = seen[number][1]
            used.add(number)
    return out


def scraps(lines: list[list[tuple[str, Box]]], black: list[Box], removed: list[str]) -> bool:
    """Whether a word beside a black area could be a piece of what was removed, such as a last digit."""
    for word, box in (item for line in lines for item in line):
        part = squeezed(word)
        if not part or not any(part in whole for whole in removed):
            continue
        for b in black:
            high = b[3] - b[1]
            if box[1] < b[3] and b[1] < box[3] and box[0] < b[2] + high and b[0] - high < box[2]:
                return True
    return False


def loose(text: str) -> re.Pattern[str]:
    """The same words however the reader spaced them or read their dashes."""
    return re.compile(r"[\s\-.,:#]*".join(re.escape(ch) for ch in squeezed(text)) or r"(?!)", re.IGNORECASE)


def squeezed(text: str) -> str:
    return re.sub(r"[\s\-.,:#]+", "", text).casefold()
