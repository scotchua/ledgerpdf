"""Black out words that a person sees in a picture, such as a scanned page.

Taking a word out of the text layer of a scan hides nothing: the picture still
shows it, even under a black rectangle. A page with such a match is therefore
drawn again as one new picture with the words painted out of its pixels, and the
old picture is removed from the file.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
import re
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageChops, ImageDraw
import pypdfium2 as pdfium

from . import ocr

DPI = 250
MAX_PIXELS = 40_000_000
MAX_DEPTH = 8
#: Pictures covering this much of a page may hold words of their own. A logo is smaller.
PICTURE_SHARE = 0.03
#: What a page keeps when its content is replaced.
PAGE_KEYS = {"/Type", "/Parent", "/MediaBox", "/CropBox", "/TrimBox", "/BleedBox", "/ArtBox", "/Rotate", "/UserUnit", "/Annots"}

Box = list[float]


class TooClose(ValueError):
    """A match to black out lies over one that is staying."""


def _multiply(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j, e * g + f * i + k, e * h + f * j + l)


class PageArt:
    """Where a page draws pictures, whether it holds hidden text, and what it draws them from."""

    def __init__(self, page: Any):
        self.pictures: list[Box] = []
        #: Each picture or form with where it is drawn.
        self.placed: list[tuple[Box, tuple[int, int]]] = []
        self.hidden_text = False
        self.shows_text = False
        self.objects: dict[tuple[int, int], Any] = {}
        self.unreadable = False
        self.box = [float(v) for v in page.cropbox]
        self.box = [min(self.box[0], self.box[2]), min(self.box[1], self.box[3]),
                    max(self.box[0], self.box[2]), max(self.box[1], self.box[3])]
        self._walk(page, page.obj.get("/Resources") or _inherited(page.obj, "/Resources"), (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), 0)

    @staticmethod
    def _bounds(ctm: tuple[float, ...], area: tuple[float, ...] = (0.0, 0.0, 1.0, 1.0)) -> Box:
        a, b, c, d, e, f = ctm
        corners = [(x, y) for x in (area[0], area[2]) for y in (area[1], area[3])]
        xs, ys = [a * x + c * y + e for x, y in corners], [b * x + d * y + f for x, y in corners]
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
        mode = 0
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
            elif op in ("Tj", "TJ", "'", '"'):
                if mode in (3, 7):
                    self.hidden_text = True
                elif _has_letters(operands):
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
                self.objects[target.objgen] = target
                if target.get("/Subtype") == Name.Image:
                    self.pictures.append(self._bounds(ctm))
                    self.placed.append((self.pictures[-1], target.objgen))
                elif target.get("/Subtype") == Name.Form:
                    matrix = target.get("/Matrix")
                    inner = _multiply(tuple(float(v) for v in matrix), ctm) if matrix is not None else ctm
                    area = target.get("/BBox")
                    self.placed.append((self._bounds(inner, tuple(float(v) for v in area)) if area is not None else list(self.box), target.objgen))
                    self._walk(target, target.get("/Resources") or resources, inner, depth + 1)

    def under(self, boxes: list[Box]) -> bool:
        """Whether a picture lies under any of these boxes, or may."""
        return self.unreadable or any(
            box[0] < pic[2] and pic[0] < box[2] and box[1] < pic[3] and pic[1] < box[3]
            for box in boxes for pic in self.pictures)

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


def picture_pages(pdf: pikepdf.Pdf) -> tuple[list[int], list[int]]:
    """Pages whose words were read from a picture, and pages with a picture whose words were not."""
    read, unread = [], []
    for index, page in enumerate(pdf.pages):
        art = PageArt(page)
        if art.large_picture() or art.unreadable or (art.pictures and not art.shows_text):
            (read if art.hidden_text else unread).append(index)
    return read, unread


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


def stamp_pictures(page: Any) -> list[Box]:
    """Where a page has marks or stamps that hold a picture, shown or hidden, in any of their looks."""
    out = []
    for note in page.obj.get("/Annots") or []:
        if isinstance(note, Dictionary) and any(_holds_picture(look, 0) for look in looks(note)):
            box = [float(v) for v in note.get("/Rect") or [0, 0, 0, 0]]
            out.append([min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])])
    return out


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
        for font in (resources.get("/Font") or {}).values():
            if font.get("/Subtype") == Name.Type3:
                return True
    return any(_holds_picture(item, depth + 1) for item in _listed(resources))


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


def _with_inner(streams: list[Any]) -> dict[tuple[int, int], Any]:
    """These streams with everything they draw from: masks, inner forms, patterns and pictures."""
    out: dict[tuple[int, int], Any] = {}
    todo = list(streams)
    while todo:
        item = todo.pop()
        if not isinstance(item, Stream) or item.objgen in out:
            continue
        out[item.objgen] = item
        todo.extend(_listed(item.get("/Resources")))
        todo.extend(item.get(key) for key in ("/SMask", "/Mask"))
        for other in item.get("/Alternates") or []:
            todo.append(other.get("/Image"))
    return out


def _draw(page: Any, scale: float) -> Any:
    bitmap = page.render(scale=scale, draw_annots=False)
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


def _grown(gray: Any, area: tuple[int, int, int, int], keep: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    """Text read from a picture sits near the words, not exactly on them. Widen the area until its edges are clear.

    Ruled lines of a form run on past the words, so they do not count, and the
    area never spreads into a match that is staying.
    """
    left, top, right, bottom = area
    height = max(4, bottom - top)
    limit = max(3, round(height * 0.6))
    x0, y0 = max(0, left - limit), max(0, top - limit)
    zone = np.asarray(gray.crop((x0, y0, min(gray.width, right + limit), min(gray.height, bottom + limit))), dtype=np.int16)
    if not zone.size:
        return area
    paper = int(np.bincount(zone.ravel().astype(np.int64), minlength=256).argmax())
    ink = np.abs(zone - paper) > 48
    ink[:, ink.mean(axis=0) > 0.9] = False
    ink[ink.mean(axis=1) > 0.9, :] = False
    l, t, r, b = left - x0, top - y0, right - x0, bottom - y0
    while t > 0 and ink[t - 1, l:r].any():
        t -= 1
    while b < zone.shape[0] and ink[b, l:r].any():
        b += 1
    while l > 0 and ink[t:b, l - 1].any():
        l -= 1
    while r < zone.shape[1] and ink[t:b, r].any():
        r += 1
    margin = max(2, round(height * 0.12))
    grown = [x0 + l - margin, y0 + t - margin, x0 + r + margin, y0 + b + margin]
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
    return max(0, grown[0]), max(0, grown[1]), min(gray.width, grown[2]), min(gray.height, grown[3])


def _overlap(box: Box, boxes: list[Box]) -> bool:
    return any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes)


def replace_pages(
    pdf: pikepdf.Pdf, data: bytes, boxes_by_page: dict[int, list[Box]], keep_by_page: dict[int, list[Box]],
) -> tuple[list[str], set[int], set[int]]:
    """Replace each page with one new picture, black where the boxes are.

    Returns digests that must be gone from the file, and other pages that also
    draw a picture from under a match: from a scan, and from an ordinary page.
    """
    old: dict[tuple[int, int], Any] = {}
    kept: dict[tuple[int, int], set[int]] = {}
    from_scan, from_text = set(), set()
    gone = []
    for index, page in enumerate(pdf.pages):
        art = PageArt(page)
        listed = _listed(page.obj.get("/Resources") or _inherited(page.obj, "/Resources"))
        # What a page only names, without drawing it, does not count as in use.
        unplaced = [s for s in listed if s.get("/Subtype") not in (Name.Image, Name.Form)]
        thumb = page.obj.get("/Thumb")
        in_use = _with_inner([*art.objects.values(), *unplaced, thumb])
        if index not in boxes_by_page:
            for key in in_use:
                kept.setdefault(key, set()).add(index)
            continue
        old.update(in_use)
        touching = {key for box, key in art.placed if _overlap(box, boxes_by_page[index])}
        # Only a picture whose every place is known, and clear of the matches, is harmless elsewhere.
        clear = _with_inner([art.objects[key] for _, key in art.placed if key not in touching])
        risky = {key for key in in_use if key not in clear}
        risky |= set(_with_inner([s for key, s in art.objects.items() if key in touching and s.get("/Subtype") == Name.Image]))
        risky |= set(_with_inner([*unplaced, thumb]))
        (from_scan if art.hidden_text else from_text).update(risky)
    also_scan = {i for key in from_scan for i in kept.get(key, ())}
    also_text = {i for key in from_text for i in kept.get(key, ())}
    with pdfium.PdfDocument(data) as doc:
        for index, boxes in boxes_by_page.items():
            source = doc[index]
            source.set_rotation(0)
            frame = _frame(source)
            wide, high = frame[2] - frame[0], frame[3] - frame[1]
            scale = min(DPI / 72, math.sqrt(MAX_PIXELS / max(1.0, wide * high)))
            image = _draw(source, scale)
            gray = image.convert("L")
            pen = ImageDraw.Draw(image)
            staying = [_region(box, frame, scale, image.size) for box in keep_by_page.get(index, [])]
            for box in boxes:
                left, top, right, bottom = _grown(gray, _region(box, frame, scale, image.size), staying)
                pen.rectangle((left, top, right - 1, bottom - 1), fill=(0, 0, 0))
            channels = image.split()
            if all(ImageChops.difference(channels[0], other).getextrema()[1] <= 8 for other in channels[1:]):
                image = image.convert("L")
            coded = BytesIO()
            image.save(coded, "JPEG", quality=88)
            picture = Stream(pdf, coded.getvalue())
            for key, value in {"/Type": Name.XObject, "/Subtype": Name.Image, "/Width": image.width, "/Height": image.height,
                               "/ColorSpace": Name.DeviceGray if image.mode == "L" else Name.DeviceRGB,
                               "/BitsPerComponent": 8, "/Filter": Name.DCTDecode}.items():
                picture[key] = value
            page = pdf.pages[index].obj
            rotate = _inherited(page, "/Rotate")
            for key in list(page.keys()):
                if key not in PAGE_KEYS:
                    del page[key]
            page.MediaBox = Array([round(v, 4) for v in frame])
            page.CropBox = Array([round(v, 4) for v in frame])
            page.Rotate = int(rotate or 0)
            page.Resources = Dictionary(XObject=Dictionary(Page=pdf.make_indirect(picture)))
            page.Contents = pdf.make_indirect(Stream(
                pdf, f"q {wide:.4f} 0 0 {high:.4f} {frame[0]:.4f} {frame[1]:.4f} cm /Page Do Q".encode()))
    # Another page's list of resources may still name an old picture that only these pages showed.
    for key, item in old.items():
        if key in kept:
            continue
        raw = item.read_raw_bytes()
        if len(raw) > 64:
            gone.append(sha256(raw).hexdigest())
        for name in list(item.keys()):
            if name != "/Length":
                del item[name]
        item.write(b"\xff")
        for name, value in {"/Type": Name.XObject, "/Subtype": Name.Image, "/Width": 1, "/Height": 1,
                            "/ColorSpace": Name.DeviceGray, "/BitsPerComponent": 8}.items():
            item[name] = value
    return gone, also_scan, also_text - also_scan


def holds_any(candidate: bytes, digests: list[str]) -> bool:
    """Whether the file still holds one of the replaced pictures."""
    wanted = set(digests)
    if not wanted:
        return False
    with pikepdf.open(BytesIO(candidate)) as pdf:
        return any(isinstance(item, Stream) and sha256(item.read_raw_bytes()).hexdigest() in wanted for item in pdf.objects)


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
    """Each match in the words that were read, once, with the boxes of its words. A match may run on to the next line."""
    text, spans = "", []
    for word, box in (item for line in lines for item in line):
        text += " " if text else ""
        spans.append((len(text), len(text) + len(word), box))
        text += word
    out: list[tuple[str, list[Box]]] = []
    seen: list[tuple[int, int]] = []
    for rx in patterns:
        for m in rx.finditer(text):
            if m.start() == m.end() or any(m.start() < b and a < m.end() for a, b in seen):
                continue
            seen.append(m.span())
            out.append((m.group(0), [box for a, b, box in spans if a < m.end() and m.start() < b]))
    return out


def loose(text: str) -> re.Pattern[str]:
    """The same words however the reader spaced them or read their dashes."""
    return re.compile(r"[\s\-.,:#]*".join(re.escape(ch) for ch in squeezed(text)) or r"(?!)", re.IGNORECASE)


def squeezed(text: str) -> str:
    return re.sub(r"[\s\-.,:#]+", "", text).casefold()
