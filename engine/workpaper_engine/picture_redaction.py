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

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageChops, ImageDraw
import pypdfium2 as pdfium

from . import ocr

DPI = 250
MAX_PIXELS = 40_000_000
MAX_DEPTH = 8
#: A picture this large on a page may hold words of its own. A logo is smaller.
PICTURE_SHARE = 0.25
#: What a page keeps when its content is replaced.
PAGE_KEYS = {"/Type", "/Parent", "/MediaBox", "/CropBox", "/TrimBox", "/BleedBox", "/ArtBox", "/Rotate", "/UserUnit", "/Annots"}

Box = list[float]


def _multiply(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j, e * g + f * i + k, e * h + f * j + l)


class PageArt:
    """Where a page draws pictures, whether it holds hidden text, and what it draws them from."""

    def __init__(self, page: Any):
        self.pictures: list[Box] = []
        self.hidden_text = False
        self.objects: dict[tuple[int, int], Any] = {}
        self.unreadable = False
        self.box = [float(v) for v in page.cropbox]
        self.box = [min(self.box[0], self.box[2]), min(self.box[1], self.box[3]),
                    max(self.box[0], self.box[2]), max(self.box[1], self.box[3])]
        self._walk(page, page.obj.get("/Resources") or _inherited(page.obj, "/Resources"), (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), 0)

    def _picture(self, ctm: tuple[float, ...]) -> None:
        a, b, c, d, e, f = ctm
        xs, ys = [e, e + a, e + c, e + a + c], [f, f + b, f + d, f + b + d]
        self.pictures.append([min(xs), min(ys), max(xs), max(ys)])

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
            elif op in ("Tj", "TJ", "'", '"') and mode in (3, 7):
                self.hidden_text = True
            elif op == "INLINE IMAGE":
                self._picture(ctm)
            elif op == "Do" and operands and isinstance(xobjects, Dictionary):
                target = xobjects.get(str(operands[0]))
                if not isinstance(target, Stream):
                    continue
                self.objects[target.objgen] = target
                if target.get("/Subtype") == Name.Image:
                    self._picture(ctm)
                elif target.get("/Subtype") == Name.Form:
                    matrix = target.get("/Matrix")
                    inner = _multiply(tuple(float(v) for v in matrix), ctm) if matrix is not None else ctm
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


def _inherited(node: Any, key: str) -> Any:
    for _ in range(64):
        if node is None:
            return None
        if node.get(key) is not None:
            return node.get(key)
        node = node.get("/Parent")
    return None


def picture_pages(pdf: pikepdf.Pdf) -> tuple[list[int], list[int]]:
    """Pages that are pictures: those with a text layer that was read from the picture, and those without one."""
    read, unread = [], []
    for index, page in enumerate(pdf.pages):
        art = PageArt(page)
        if art.large_picture() or art.unreadable:
            (read if art.hidden_text else unread).append(index)
    return read, unread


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


def _grown(gray: Any, area: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Text read from a picture sits near the words, not exactly on them. Widen the area until its edges are clear."""
    left, top, right, bottom = area
    height = max(4, bottom - top)
    limit = max(3, round(height * 0.6))
    width, depth = gray.size

    def ink(strip: tuple[int, int, int, int]) -> bool:
        if strip[0] >= strip[2] or strip[1] >= strip[3]:
            return False
        low, high = gray.crop(strip).getextrema()
        return high - low > 48

    start = area
    while top > 0 and start[1] - top < limit and ink((left, top - 1, right, top + 1)):
        top -= 1
    while bottom < depth and bottom - start[3] < limit and ink((left, bottom - 1, right, bottom + 1)):
        bottom += 1
    while left > 0 and start[0] - left < limit and ink((left - 1, top, left + 1, bottom)):
        left -= 1
    while right < width and right - start[2] < limit and ink((right - 1, top, right + 1, bottom)):
        right += 1
    margin = max(2, round(height * 0.12))
    return max(0, left - margin), max(0, top - margin), min(width, right + margin), min(depth, bottom + margin)


def replace_pages(pdf: pikepdf.Pdf, data: bytes, boxes_by_page: dict[int, list[Box]]) -> list[str]:
    """Replace each page with one new picture, black where the boxes are. Returns digests that must be gone from the file."""
    replaced, kept = {}, set()
    for index, page in enumerate(pdf.pages):
        art = PageArt(page)
        if index in boxes_by_page:
            replaced.update(art.objects)
        else:
            kept.update(art.objects)
    gone = []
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
            for box in boxes:
                left, top, right, bottom = _grown(gray, _region(box, frame, scale, image.size))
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
    for key, target in replaced.items():
        if key in kept:
            continue
        for old in (target, target.get("/SMask"), target.get("/Mask")):
            if not isinstance(old, Stream):
                continue
            raw = old.read_raw_bytes()
            if len(raw) > 64:
                gone.append(sha256(raw).hexdigest())
            for name in list(old.keys()):
                if name != "/Length":
                    del old[name]
            old.write(b"\xff")
            for name, value in {"/Type": Name.XObject, "/Subtype": Name.Image, "/Width": 1, "/Height": 1,
                                "/ColorSpace": Name.DeviceGray, "/BitsPerComponent": 8}.items():
                old[name] = value
    return gone


def holds_any(candidate: bytes, digests: list[str]) -> bool:
    """Whether the file still holds one of the replaced pictures."""
    wanted = set(digests)
    if not wanted:
        return False
    with pikepdf.open(BytesIO(candidate)) as pdf:
        return any(isinstance(item, Stream) and sha256(item.read_raw_bytes()).hexdigest() in wanted for item in pdf.objects)


def read_page(candidate: bytes, index: int) -> str | None:
    """What a scan reader makes of the finished page, or None when none could read it."""
    if not ocr.available():
        return None
    with pdfium.PdfDocument(candidate) as doc:
        words, problem, _name = ocr.ocr_page(doc[index])
    return None if problem else ocr.ocr_lines(words)


def squeezed(text: str) -> str:
    return re.sub(r"[\s\-.,:#]+", "", text).casefold()
