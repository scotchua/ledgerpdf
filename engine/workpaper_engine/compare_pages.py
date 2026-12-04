"""Bounded, read-only comparison of two explicitly selected PDF pages.

Native text is the PDF text layer intersecting the displayed CropBox. It is
not OCR and can include clipped or covered text. Appearance is a PDFium screen
render composited onto white, including annotation and form appearances. The
separate transparency flag compares rendered alpha. Pages keep their
physical aspect ratio and share one point-based, top-left-aligned render frame.
Neither answer claims byte or semantic equality of PDFs.
"""
from __future__ import annotations

import base64
from collections import Counter
from ctypes import byref
from io import BytesIO
import math

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageChops, ImageFilter

from .geometry import PageGeom
from .pdf_snapshot import read_pdf_snapshot
from .text import MAX_CHARS_PER_PAGE, MAX_WORDS_PER_PAGE, _lines_from_words, _page_words


MAX_SIDE = 1200
MAX_SCAN_CHARS = 20_000
MAX_DIFF_LINES = 100
MAX_LINE_CHARS = 512
MAX_REGIONS = 64
MAX_IMAGE_BYTES = 1_500_000


class _PageUnavailable(ValueError):
    """Only documented failures of one selected page may become a row."""


_PAGE_ERROR_MESSAGES = (
    "The selected page has no valid MediaBox.",
    "The selected page has no valid CropBox.",
    "The selected page has an invalid page tree.",
    "The selected page has unsupported geometry.",
    "PDF readers disagree about the selected page geometry.",
    "The selected page cannot be rendered within the comparison limit.",
    "The selected page has inconsistent visible geometry.",
    "The selected form appearance cannot be compared reliably.",
    "The selected page exceeded the bounded comparison frame.",
)


def _page_failure(exc: Exception) -> None:
    if isinstance(exc, (pikepdf.PdfError, pdfium.PdfiumError)) or \
            isinstance(exc, ValueError) and str(exc) in _PAGE_ERROR_MESSAGES:
        raise _PageUnavailable(str(exc)) from exc
    raise exc


def _snapshot(value: str) -> tuple[bytes, str]:
    return read_pdf_snapshot(value, operation="Page comparison")


def _open_pdf(data: bytes):
    try:
        pdf = pikepdf.open(BytesIO(data))
    except pikepdf.PasswordError as exc:
        raise ValueError("Encrypted PDFs cannot be compared without a decrypted copy.") from exc
    if pdf.is_encrypted:
        pdf.close()
        raise ValueError("Encrypted PDFs cannot be compared without a decrypted copy.")
    return pdf


def _page(command: dict, key: str, count: int) -> int:
    index = command.get(key)
    if type(index) is not int or not 0 <= index < count:
        raise ValueError(f"Choose an existing {key} (0-based physical page index).")
    return index


def _inherited(page_obj, key: str):
    """Resolve inheritable page-tree entries without materializing the page."""
    seen = set()
    current = page_obj
    for _ in range(32):
        identity = current.objgen
        if identity in seen:
            break
        seen.add(identity)
        value = current.get(key)
        if value is not None:
            return value
        current = current.get("/Parent")
        if current is None:
            return None
    raise ValueError("The selected page has an invalid page tree.")


def _geometry(page) -> tuple[tuple[tuple[float, ...], tuple[float, ...], int, float], PageGeom]:
    raw_media = _inherited(page.obj, "/MediaBox")
    if raw_media is None or len(raw_media) != 4:
        raise ValueError("The selected page has no valid MediaBox.")
    media = tuple(float(x) for x in raw_media)
    raw_crop = _inherited(page.obj, "/CropBox")
    if raw_crop is not None and len(raw_crop) != 4:
        raise ValueError("The selected page has no valid CropBox.")
    requested_crop = tuple(float(x) for x in raw_crop) if raw_crop is not None else media
    # A CropBox can extend outside MediaBox. PDFium displays their
    # intersection, and text coordinates/render framing must use that same
    # effective visible box.
    crop = (max(media[0], requested_crop[0]), max(media[1], requested_crop[1]),
            min(media[2], requested_crop[2]), min(media[3], requested_crop[3]))
    raw_rotate = _inherited(page.obj, "/Rotate")
    geom = PageGeom(crop=crop, rotate=int(raw_rotate) if raw_rotate is not None else 0)
    user_unit = float(page.obj.get("/UserUnit", 1))
    if (not all(math.isfinite(v) for v in (*media, *geom.crop, user_unit)) or
            media[2] <= media[0] or media[3] <= media[1] or
            geom.crop_w <= 0 or geom.crop_h <= 0 or user_unit <= 0):
        raise ValueError("The selected page has unsupported geometry.")
    return (media, geom.crop, geom.rotate, user_unit), geom


def _native_lines(data: bytes, index: int, geom) -> tuple[list[str], bool, bool]:
    with pdfium.PdfDocument(data) as doc:
        page = doc[index]
        textpage = page.get_textpage()
        try:
            count = textpage.count_chars()
            # PDFium may report at most 32,767 characters even when a PDF
            # text object contains more. Stop well before that saturation,
            # rather than treating its prefix as a complete text layer.
            if count >= min(MAX_SCAN_CHARS, MAX_CHARS_PER_PAGE):
                return [], count > 0, True
            words, word_truncated = _page_words(textpage, geom, MAX_WORDS_PER_PAGE, include_angle=True)
        finally:
            textpage.close()
        # A text object outside the visible CropBox is not visible page text.
        visible = [word for word in words if word["box"][0] < 1 and word["box"][2] > 0
                   and word["box"][1] < 1 and word["box"][3] > 0]
        # Group in the direction the glyphs actually run on the displayed
        # sheet. A producer can counter-rotate text on a rotated page.
        width, height = geom.display_size
        groups = {}
        for word in visible:
            x0, y0, x1, y1 = word["box"]
            left, top, right, bottom = x0 * width, y0 * height, x1 * width, y1 * height
            # Undo the displayed baseline's signed quarter-turn before
            # sorting. Rotating a sheet alone does not reorder its sentences.
            quarter = round((math.degrees(word["_angle"]) + geom.rotate) / 90) % 4
            cos, sin = ((1, 0), (0, 1), (-1, 0), (0, -1))[quarter]
            points = ((left, top), (right, top), (left, bottom), (right, bottom))
            along = [cos*x + sin*y for x, y in points]
            up = [sin*x - cos*y for x, y in points]
            word["_u"] = [min(along), min(up), max(along), max(up)]
            groups.setdefault(quarter, []).append(word)
        lines_by_orientation = []
        for group in groups.values():
            if group:
                text = _lines_from_words(group)
                lines_by_orientation.append((min(w["box"][1] for w in group),
                                             min(w["box"][0] for w in group), text))
        body = "\n".join(text for _, _, text in sorted(lines_by_orientation))
    complete = not word_truncated and len(body) <= MAX_CHARS_PER_PAGE
    if not complete:
        body = body[:MAX_CHARS_PER_PAGE]
    lines = [" ".join(line.split()) for line in body.splitlines() if line.strip()]
    return lines, bool(lines), not complete


def _verify_pdfium(data: bytes, count: int, index: int, geometry: tuple, geom: PageGeom) -> None:
    """Refuse a page if the two PDF readers disagree about what is displayed."""
    with pdfium.PdfDocument(data) as doc:
        if len(doc) != count:
            raise ValueError("PDF readers disagree about the page count.")
        page = doc[index]
        _, crop, rotation, _ = geometry
        # PDFium's box getters can return a default Letter MediaBox when the
        # real box is inherited. get_bbox() resolves the effective visible
        # MediaBox/CropBox intersection and get_size() its rotated dimensions.
        actual = page.get_bbox()
        if (page.get_rotation() != rotation or
                any(abs(float(a) - float(b)) > 0.5 for a, b in zip(crop, actual)) or
                any(abs(a - b) > 0.5 for a, b in zip(page.get_size(), geom.display_size))):
            raise ValueError("PDF readers disagree about the selected page geometry.")


def _line_delta(before: list[str], after: list[str]) -> tuple[list[str], list[str], bool]:
    removed = Counter(before) - Counter(after)
    added = Counter(after) - Counter(before)
    out_before, out_after = [], []
    clipped = False
    for line in before:
        if removed[line] <= 0:
            continue
        removed[line] -= 1
        if len(out_before) < MAX_DIFF_LINES:
            out_before.append(line[:MAX_LINE_CHARS])
            clipped |= len(line) > MAX_LINE_CHARS
        else:
            clipped = True
    for line in after:
        if added[line] <= 0:
            continue
        added[line] -= 1
        if len(out_after) < MAX_DIFF_LINES:
            out_after.append(line[:MAX_LINE_CHARS])
            clipped |= len(line) > MAX_LINE_CHARS
        else:
            clipped = True
    return out_before, out_after, clipped


def _render(data: bytes, index: int, scale: float, geom: PageGeom, user_unit: float) -> Image.Image:
    with pdfium.PdfDocument(data) as doc:
        doc.init_forms()
        page = doc[index]
        page_width, page_height = page.get_size()
        if (not math.isfinite(page_width) or not math.isfinite(page_height) or
                page_width <= 0 or page_height <= 0 or max(page_width, page_height) > 20_000):
            raise ValueError("The selected page cannot be rendered within the comparison limit.")
        expected_width, expected_height = geom.display_size
        if abs(page_width - expected_width) > 0.5 or abs(page_height - expected_height) > 0.5:
            raise ValueError("The selected page has inconsistent visible geometry.")
        pixel_scale = scale * user_unit
        width, height = math.ceil(page_width * pixel_scale), math.ceil(page_height * pixel_scale)
        if doc.formenv and pdfium_c.FPDFPage_GetAnnotCount(page.raw) > 0:
            # Interactive widgets use a separate integer-viewport renderer.
            # Bake their *normal screen* appearances into this private in-memory
            # page so the exact same matrix drives widgets and native content.
            # A missing or poorly regenerated appearance must not disappear
            # from the result. Compare both paths before trusting this copy.
            def form_sample(target, interactive):
                bitmap = target.render(scale=pixel_scale, draw_annots=True,
                                       may_draw_forms=interactive, fill_color=(255, 255, 255, 0))
                try:
                    return bitmap.to_pil().convert("RGBA")
                finally:
                    bitmap.close()

            screen = form_sample(page, True)
            flattened = pdfium_c.FPDFPage_Flatten(page.raw, pdfium_c.FLAT_NORMALDISPLAY)
            if flattened == pdfium_c.FLATTEN_FAIL:
                raise ValueError("The selected form appearance cannot be compared reliably.")
            page.close()
            page = doc[index]
            if ImageChops.difference(screen, form_sample(page, False)).getbbox(alpha_only=False):
                raise ValueError("The selected form appearance cannot be compared reliably.")
        bitmap = pdfium.PdfBitmap.new_native(width, height, pdfium_c.FPDFBitmap_BGRA)
        try:
            bitmap.fill_rect((255, 255, 255, 0), 0, 0, width, height)
            # The matrix acts on PDFium's visible, rotated display space.
            # Integer bitmap dimensions bound storage only: neither page is
            # stretched to whatever its fractional point dimensions round to.
            matrix = pdfium_c.FS_MATRIX(pixel_scale, 0, 0, pixel_scale, 0, 0)
            clipping = pdfium_c.FS_RECTF(0, 0, width, height)
            pdfium_c.FPDF_RenderPageBitmapWithMatrix(bitmap.raw, page.raw, byref(matrix),
                                                     byref(clipping), pdfium_c.FPDF_ANNOT)
            return bitmap.to_pil().convert("RGBA").copy()
        finally:
            bitmap.close()


def _pad(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    if image.width > size[0] or image.height > size[1]:
        raise ValueError("The selected page exceeded the bounded comparison frame.")
    frame = Image.new("RGBA", size, (0, 0, 0, 0))
    frame.paste(image, (0, 0))
    return frame


def _difference(before: Image.Image, after: Image.Image) -> Image.Image:
    # Compare the normal white-page view. RGB under alpha=0 is undefined; an
    # opaque white margin and a transparent margin look identical on paper.
    white = Image.new("RGBA", before.size, (255, 255, 255, 255))
    first = Image.alpha_composite(white, before).convert("RGB")
    second = Image.alpha_composite(white, after).convert("RGB")
    channels = ImageChops.difference(first, second).split()
    mask = channels[0]
    for channel in channels[1:]:
        mask = ImageChops.lighter(mask, channel)
    return mask.point(lambda value: 255 if value else 0)


def _regions(mask: Image.Image) -> tuple[list[list[float]], bool]:
    if mask.getbbox() is None:
        return [], False
    width, height = mask.size
    factor = max(1, math.ceil(max(width, height) / 200))
    small = mask.resize((math.ceil(width / factor), math.ceil(height / factor)), Image.Resampling.BOX)
    small = small.point(lambda value: 255 if value else 0).filter(ImageFilter.MaxFilter(5))
    pixels = small.load()
    seen = bytearray(small.width * small.height)
    boxes = []
    for y in range(small.height):
        for x in range(small.width):
            pos = y * small.width + x
            if not pixels[x, y] or seen[pos]:
                continue
            seen[pos] = 1
            queue = [(x, y)]
            left = right = x
            top = bottom = y
            while queue:
                px, py = queue.pop()
                left, right = min(left, px), max(right, px)
                top, bottom = min(top, py), max(bottom, py)
                for nx, ny in ((px - 1, py), (px + 1, py), (px, py - 1), (px, py + 1)):
                    if 0 <= nx < small.width and 0 <= ny < small.height:
                        other = ny * small.width + nx
                        if not seen[other] and pixels[nx, ny]:
                            seen[other] = 1
                            queue.append((nx, ny))
            # Use the coarse component only for grouping. Rebound it against
            # the original mask so a one-pixel change is still identified at
            # its actual location rather than as a 30-pixel block.
            x0, y0 = max(0, (left - 2) * factor), max(0, (top - 2) * factor)
            x1, y1 = min(width, (right + 3) * factor), min(height, (bottom + 3) * factor)
            exact = mask.crop((x0, y0, x1, y1)).getbbox()
            if exact is None:
                continue
            boxes.append([(x0 + exact[0]) / width, (y0 + exact[1]) / height,
                          (x0 + exact[2]) / width, (y0 + exact[3]) / height])
    boxes.sort(key=lambda box: (box[1], box[0]))
    truncated = len(boxes) > MAX_REGIONS
    return [[round(v, 5) for v in box] for box in boxes[:MAX_REGIONS]], truncated


def _images(before: Image.Image, after: Image.Image, mask: Image.Image) -> tuple[str, str, str]:
    white = Image.new("RGBA", before.size, (255, 255, 255, 255))
    images = [Image.alpha_composite(white, before), Image.alpha_composite(white, after),
              Image.new("RGBA", before.size, (255, 0, 0, 0))]
    images[2].putalpha(mask)
    while True:
        payloads = []
        for image in images:
            stream = BytesIO()
            image.save(stream, format="PNG", optimize=True)
            payloads.append(stream.getvalue())
        if all(len(data) <= MAX_IMAGE_BYTES for data in payloads):
            return tuple(base64.b64encode(data).decode("ascii") for data in payloads)
        if max(images[0].size) <= 160:
            raise ValueError("The rendered comparison is too detailed to return as bounded images.")
        size = (max(1, images[0].width // 2), max(1, images[0].height // 2))
        images = [image.resize(size, Image.Resampling.LANCZOS) for image in images[:2]] + [
            images[2].resize(size, Image.Resampling.NEAREST)]


def compare_pdf_info(command: dict) -> dict:
    data, digest = _snapshot(command["path"])
    with _open_pdf(data) as pdf:
        count = len(pdf.pages)
    with pdfium.PdfDocument(data) as doc:
        if len(doc) != count:
            raise ValueError("PDF readers disagree about the page count.")
    if _snapshot(command["path"])[1] != digest:
        raise ValueError("The PDF changed while it was inspected. Select it again.")
    return {"sha256": digest, "pageCount": count}


def compare_pdf_pages(command: dict) -> dict:
    before, before_hash = _snapshot(command["beforePath"])
    after, after_hash = _snapshot(command["afterPath"])
    if before_hash != command.get("beforeSha256") or after_hash != command.get("afterSha256"):
        raise ValueError("A selected PDF changed. Inspect both files again before comparing.")
    with _open_pdf(before) as before_pdf, _open_pdf(after) as after_pdf:
        before_count, after_count = len(before_pdf.pages), len(after_pdf.pages)
        before_index = _page(command, "beforePage", before_count)
        after_index = _page(command, "afterPage", after_count)
        before_geometry, before_geom = _geometry(before_pdf.pages[before_index])
        after_geometry, after_geom = _geometry(after_pdf.pages[after_index])
    _verify_pdfium(before, before_count, before_index, before_geometry, before_geom)
    _verify_pdfium(after, after_count, after_index, after_geometry, after_geom)
    geometry_changed = before_geometry != after_geometry
    before_lines, before_has_text, before_truncated = _native_lines(before, before_index, before_geom)
    after_lines, after_has_text, after_truncated = _native_lines(after, after_index, after_geom)
    native_complete = not before_truncated and not after_truncated
    text_changed = before_lines != after_lines if native_complete else None
    text_reordered = (Counter(before_lines) == Counter(after_lines) and before_lines != after_lines
                      if native_complete else None)
    # A scan's empty native layer is a complete extraction of that layer; it
    # says nothing about words visible in the raster image. HasNativeText makes
    # that limitation explicit to callers.
    if before_truncated or after_truncated:
        # A pre-scan cap has no partial line inventory. Treating the complete
        # other side as added/removed would fabricate a delta.
        removed, added, output_truncated = [], [], False
    else:
        removed, added, output_truncated = _line_delta(before_lines, after_lines)
    # Shared physical-point scale: a page enlarged from 612 to 792 points
    # really occupies more pixels; neither page is stretched to fit the other.
    before_size = tuple(v * before_geometry[3] for v in before_geom.display_size)
    after_size = tuple(v * after_geometry[3] for v in after_geom.display_size)
    max_width = max(before_size[0], after_size[0])
    max_height = max(before_size[1], after_size[1])
    if not all(math.isfinite(v) and 0 < v <= 20_000 for v in (max_width, max_height)):
        raise ValueError("The selected page cannot be rendered within the comparison limit.")
    scale = (MAX_SIDE - 1) / max(max_width, max_height)
    before_page_image = _render(before, before_index, scale, before_geom, before_geometry[3])
    after_page_image = _render(after, after_index, scale, after_geom, after_geometry[3])
    frame_size = (max(before_page_image.width, after_page_image.width),
                  max(before_page_image.height, after_page_image.height))
    before_image = _pad(before_page_image, frame_size)
    after_image = _pad(after_page_image, frame_size)
    mask = _difference(before_image, after_image)
    regions, regions_truncated = _regions(mask)
    result = {"beforeSha256": before_hash, "afterSha256": after_hash,
              "beforePage": before_index, "afterPage": after_index,
              "textChanged": text_changed, "removedLines": removed, "addedLines": added,
              "textReordered": text_reordered,
              "beforeHasNativeText": before_has_text, "afterHasNativeText": after_has_text,
              "textTruncated": before_truncated or after_truncated or output_truncated,
              "appearanceChanged": mask.getbbox() is not None,
              "transparencyChanged": ImageChops.difference(before_image.getchannel("A"),
                                                              after_image.getchannel("A")).getbbox() is not None,
              "geometryChanged": geometry_changed, "regions": regions,
              "regionsTruncated": regions_truncated}
    if command.get("includeImages") is True:
        b, a, d = _images(before_image, after_image, mask)
        result.update(beforeImage=b, afterImage=a, diffImage=d)
    if (_snapshot(command["beforePath"])[1] != before_hash or
            _snapshot(command["afterPath"])[1] != after_hash):
        raise ValueError("A selected PDF changed during comparison. Select it again.")
    return result


def _range_pair(before: bytes, after: bytes, before_pdf, after_pdf,
                before_count: int, after_count: int, index: int) -> dict:
    """The existing single-page comparison's scalar semantics, without output crops."""
    try:
        before_geometry, before_geom = _geometry(before_pdf.pages[index])
        after_geometry, after_geom = _geometry(after_pdf.pages[index])
        _verify_pdfium(before, before_count, index, before_geometry, before_geom)
        _verify_pdfium(after, after_count, index, after_geometry, after_geom)
        before_lines, _, before_truncated = _native_lines(before, index, before_geom)
        after_lines, _, after_truncated = _native_lines(after, index, after_geom)
    except (ValueError, pikepdf.PdfError, pdfium.PdfiumError) as exc:
        _page_failure(exc)
    before_size = tuple(value * before_geometry[3] for value in before_geom.display_size)
    after_size = tuple(value * after_geometry[3] for value in after_geom.display_size)
    max_width = max(before_size[0], after_size[0])
    max_height = max(before_size[1], after_size[1])
    if not all(math.isfinite(value) and 0 < value <= 20_000 for value in (max_width, max_height)):
        raise _PageUnavailable("The selected page cannot be rendered within the comparison limit.")
    scale = (MAX_SIDE - 1) / max(max_width, max_height)
    try:
        first = _render(before, index, scale, before_geom, before_geometry[3])
        second = _render(after, index, scale, after_geom, after_geometry[3])
        size = (max(first.width, second.width), max(first.height, second.height))
        first, second = _pad(first, size), _pad(second, size)
    except (ValueError, pikepdf.PdfError, pdfium.PdfiumError) as exc:
        _page_failure(exc)
    return {"page": index, "kind": "pair",
            "appearanceChanged": _difference(first, second).getbbox() is not None,
            "transparencyChanged": ImageChops.difference(first.getchannel("A"),
                                                           second.getchannel("A")).getbbox() is not None,
            "geometryChanged": before_geometry != after_geometry,
            "textChanged": before_lines != after_lines if not (before_truncated or after_truncated) else None,
            "textTruncated": before_truncated or after_truncated}


def compare_pdf_range(command: dict) -> dict:
    """Compare up to eight same-numbered physical pages from two pinned PDFs.

    This is a positional overview, not a page alignment or unchanged-file
    verdict. A single unsupported page is explicitly unavailable; invalid or
    changed source PDFs fail the entire request.
    """
    before, before_hash = _snapshot(command["beforePath"])
    after, after_hash = _snapshot(command["afterPath"])
    if before_hash != command.get("beforeSha256") or after_hash != command.get("afterSha256"):
        raise ValueError("A selected PDF changed. Inspect both files again before comparing.")
    limit = command.get("limit")
    start = command.get("startPage")
    if type(limit) is not int or not 1 <= limit <= 8:
        raise ValueError("Choose a comparison limit from 1 to 8 pages.")
    rows = []
    with _open_pdf(before) as before_pdf, _open_pdf(after) as after_pdf:
        before_count, after_count = len(before_pdf.pages), len(after_pdf.pages)
        count = max(before_count, after_count)
        if type(start) is not int or not 0 <= start < count:
            raise ValueError("Choose an existing startPage (0-based physical page index).")
        # A malformed whole document must not be reported as a set of
        # unavailable pages. Each reader must first accept the full page tree.
        with pdfium.PdfDocument(before) as before_view, pdfium.PdfDocument(after) as after_view:
            if len(before_view) != before_count or len(after_view) != after_count:
                raise ValueError("PDF readers disagree about a selected PDF's page count.")
        for index in range(start, min(start + limit, count)):
            if index >= before_count:
                rows.append({"page": index, "kind": "afterOnly"})
            elif index >= after_count:
                rows.append({"page": index, "kind": "beforeOnly"})
            else:
                try:
                    rows.append(_range_pair(before, after, before_pdf, after_pdf,
                                            before_count, after_count, index))
                except _PageUnavailable:
                    rows.append({"page": index, "kind": "unavailable"})
    if (_snapshot(command["beforePath"])[1] != before_hash or
            _snapshot(command["afterPath"])[1] != after_hash):
        raise ValueError("A selected PDF changed during comparison. Select it again.")
    return {"beforeSha256": before_hash, "afterSha256": after_hash,
            "beforeCount": before_count, "afterCount": after_count,
            "startPage": start, "rows": rows}
