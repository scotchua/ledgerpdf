"""Check that a candidate figure contributes ink to the rendered page.

All changes are temporary PDFium object flags on a private in-memory document.
Overlapping text is ineligible. Disjoint eligible objects share bounded
renders while every candidate glyph is tested against its own underlay.
"""
from __future__ import annotations

from ctypes import byref, c_float, c_int, c_uint, cast, c_void_p
from math import ceil, floor, isfinite

from PIL import ImageChops
import pypdfium2.raw as pdfium_c
from .geometry import PageGeom, user_to_visual

_SIGN_CHARS = frozenset("-−‒–—‐‑﹣－⁻₋˗➖+()<>[]（）")
_CURRENCY_CHARS = frozenset("$€£¥")


def _sign_word(text):
    token = text.strip().upper()
    if token.strip(".()[]（）") in {"CR", "DR", "C/R", "D/R", "CREDIT", "DEBIT"}:
        return True
    chars = set(token)
    return bool(chars & _SIGN_CHARS) and chars <= _SIGN_CHARS | _CURRENCY_CHARS


def _ordinary_numeric_ink(obj):
    # A text object's own clipping/masking is independent of any later
    # overprint. The default PDFium empty clip has a negative path count.
    clip = pdfium_c.FPDFPageObj_GetClipPath(obj)
    if (clip and pdfium_c.FPDFClipPath_CountPaths(clip) > 0) or pdfium_c.FPDFPageObj_HasTransparency(obj):
        return False
    mode = pdfium_c.FPDFTextObj_GetTextRenderMode(obj)
    if mode not in (0, 1, 2):
        return False
    for applies, get_color in ((mode != 1, pdfium_c.FPDFPageObj_GetFillColor),
                               (mode != 0, pdfium_c.FPDFPageObj_GetStrokeColor)):
        if applies:
            r, g, b, a = (c_uint() for _ in range(4))
            if not get_color(obj, byref(r), byref(g), byref(b), byref(a)):
                return False
            if a.value != 255 or max(r.value, g.value, b.value) - min(r.value, g.value, b.value) > 12:
                return False
    return True


def object_id(raw):
    return cast(raw, c_void_p).value


def _overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _raster(page, scale):
    bitmap = page.render(scale=scale, draw_annots=True)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def _glyph_contributes(final, without, rect):
    x0, y0, x1, y1 = rect
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return False
    # Round inward at fractional edges to keep adjacent ink out of a glyph's
    # probe. Exceptionally small or indistinct marks cannot be confirmed.
    w, h = final.size
    box = (ceil(x0 * w), ceil(y0 * h), floor(x1 * w), floor(y1 * h))
    if box[2] <= box[0] or box[3] <= box[1]:
        return False
    underlay = without.crop(box).convert("L")
    baseline = list(underlay.get_flattened_data())
    # A figure over an image, ruling or other patterned underlay cannot be
    # attributed to one readable native token from these pixels alone.
    if not baseline or max(baseline) - min(baseline) > 32:
        return False
    difference = ImageChops.difference(final.crop(box).convert("L"), underlay)
    strong = sum(value >= 72 for value in difference.get_flattened_data())
    return strong >= max(2, ceil((box[2] - box[0]) * (box[3] - box[1]) * 0.01))


def _object_bounds(obj):
    edges = [c_float() for _ in range(4)]
    if not pdfium_c.FPDFPageObj_GetBounds(obj, *(byref(edge) for edge in edges)):
        return None
    values = [edge.value for edge in edges]
    if not all(isfinite(value) for value in values):
        return None
    return (min(values[0], values[2]), min(values[1], values[3]),
            max(values[0], values[2]), max(values[1], values[3]))


def _plain_underlay(image, geom, region):
    """Inspect the full amount and sign gutters with its text object disabled."""
    x0, y0, x1, y1 = region
    corners = [user_to_visual(geom, x, y) for x in (x0, x1) for y in (y0, y1)]
    xs, ys = zip(*corners)
    w, h = image.size
    box = (max(0, floor(min(xs)*w)), max(0, floor(min(ys)*h)),
           min(w, ceil(max(xs)*w)), min(h, ceil(max(ys)*h)))
    if box[0] >= box[2] or box[1] >= box[3]:
        return False
    return all(high - low <= 32 for low, high in image.crop(box).getextrema())


def _annotation_bounds(page):
    count = pdfium_c.FPDFPage_GetAnnotCount(page.raw)
    if count < 0 or count > 1000:
        return None
    bounds = []
    for index in range(count):
        annot = pdfium_c.FPDFPage_GetAnnot(page.raw, index)
        if not annot:
            return None
        try:
            rect = pdfium_c.FS_RECTF()
            if not pdfium_c.FPDFAnnot_GetRect(annot, byref(rect)):
                return None
            box = (min(rect.left, rect.right), min(rect.bottom, rect.top),
                   max(rect.left, rect.right), max(rect.bottom, rect.top))
            if not all(isfinite(value) for value in box):
                return None
            bounds.append(box)
        finally:
            pdfium_c.FPDFPage_CloseAnnot(annot)
    return bounds


def _nearby_sign(word, signs):
    x0, y0, x1, y1 = word["_u"]
    height = max(1, y1 - y0)
    for other in signs:
        if other is word:
            continue
        ox0, oy0, ox1, oy1 = other["_u"]
        if min(y1, oy1) - max(y0, oy0) < 0.4 * min(height, max(1, oy1 - oy0)):
            continue
        gap = max(ox0 - x1, x0 - ox1)
        if 0 <= gap <= max(32, height * 3):
            return True
    return False


def numbers_with_ink(page, words, *, signs_vetted=False, sign_ids=frozenset()):
    """Return identities of numeric words with a rendered mark in every glyph.

    `signs_vetted` means the caller already decided, word by word, which nearby
    sign tokens belong to a figure and declined every other. `sign_ids` names
    claimed sign tokens (digit-free) whose own ink must be proven as well; they
    are held to the same overlap, covering, clipping, colour and per-glyph tests.
    """
    wanted = {}
    for word in words:
        if not (any(c.isdigit() for c in word["t"]) or id(word) in sign_ids):
            continue
        glyphs = word["_glyphs"]
        if not glyphs or len(glyphs) > 64:
            continue
        owner = glyphs[0][0]
        if owner and all(key == owner for key, _ in glyphs):
            wanted.setdefault(owner, []).append(word)
    if not wanted:
        return set()
    signs = [word for word in words if _sign_word(word["t"])]

    # Bound work on crowded PDFs. Each batch contains page-level text objects
    # with disjoint bounds. Nested Form objects may be reused and are skipped.
    count = pdfium_c.FPDFPage_CountObjects(page.raw)
    if len(wanted) > 4000 or count < 0 or count > 5000:
        return set()
    # PDFium's text layer can collapse coincident glyphs, even leaving a
    # single "6" searchable where a redrawn amount actually says "605.25".
    # Check the physical objects as well as the word list. An overlapping
    # text object makes the attribution ambiguous even if its glyphs were
    # omitted from the raw text layer.
    objects = []
    for index in range(count):
        obj = pdfium_c.FPDFPage_GetObject(page.raw, index)
        if not obj:
            return set()
        active = c_int()
        if not pdfium_c.FPDFPageObj_GetIsActive(obj, byref(active)):
            return set()
        bounds = _object_bounds(obj)
        if bounds is None:
            return set()
        objects.append((obj, object_id(obj), pdfium_c.FPDFPageObj_GetType(obj), bounds, bool(active.value)))
    bounds_by_key = {key: bounds for _, key, kind, bounds, active in objects
                     if active and kind == pdfium_c.FPDF_PAGEOBJ_TEXT}
    order_by_key = {key: index for index, (_, key, _, _, active) in enumerate(objects) if active}
    annotations = _annotation_bounds(page)
    if annotations is None:
        return set()
    geom = PageGeom(tuple(page.get_bbox()), page.get_rotation())
    bottom, top = geom.crop[1::2]
    if not isfinite(top - bottom) or top <= bottom:
        return set()

    def band(y):
        return max(0, min(31, floor((y-bottom)/(top-bottom)*32)))

    bands = [[] for _ in range(32)]
    object_bands = [[] for _ in range(32)]
    for key, bounds in bounds_by_key.items():
        for i in range(band(bounds[1]), band(bounds[3]) + 1):
            bands[i].append((key, bounds))
    for index, (_, key, kind, bounds, active) in enumerate(objects):
        if active:
            for i in range(band(bounds[1]), band(bounds[3]) + 1):
                object_bands[i].append((index, key, kind, bounds))

    template_regions = {}

    def unique(word, owner):
        x0, y0, x1, y1 = word["_u"]
        if owner not in order_by_key or (not signs_vetted and _nearby_sign(word, signs)):
            return False
        for i in range(band(y0), band(y1) + 1):
            for other, bounds in bands[i]:
                if owner == other:
                    continue
                a, b, c, d = bounds
                if min(x1, c)-max(x0, a) > 0.25 and min(y1, d)-max(y0, b) > 0.25:
                    return False
        # Anything painted later over the figure could leave only a plausible
        # fragment of a digit. Rectangles, images, Forms and strokes all count;
        # a zero-height path bound still intersects the word's vertical band.
        figure = (x0, y0, x1, y1)
        sign_width = max(32, (y1 - y0) * 3)
        margins = ((x0 - sign_width, y0, x0, y1),
                   (x1, y0, x1 + sign_width, y1))
        checked = set()
        for i in range(band(y0), band(y1) + 1):
            for index, key, kind, bounds in object_bands[i]:
                if index in checked or key == owner:
                    continue
                checked.add(index)
                if kind != pdfium_c.FPDF_PAGEOBJ_TEXT and index > order_by_key[owner] and _overlap(figure, bounds):
                    return False
                # A drawn minus/credit stroke can sit just outside the text box.
                # Earlier underlays are also ambiguous there, so reject both.
                if kind != pdfium_c.FPDF_PAGEOBJ_TEXT and any(_overlap(margin, bounds) for margin in margins):
                    # A prior full-cell background is checked by the clean
                    # underlay pixel test. A small drawn sign in the gutter,
                    # whether a path, image or Form, must be declined.
                    spans_figure = bounds[0] <= x0 and bounds[2] >= x1 and bounds[1] <= y0 and bounds[3] >= y1
                    if not spans_figure or index > order_by_key[owner]:
                        return False
                    template_regions[id(word)] = (x0-sign_width, y0, x1+sign_width, y1)
        if any(_overlap(region, bounds) for bounds in annotations for region in (figure, *margins)):
            return False
        return True

    batches = []
    for obj, key, kind, bounds, active in objects:
        if not active or kind != pdfium_c.FPDF_PAGEOBJ_TEXT or key not in wanted or not _ordinary_numeric_ink(obj):
            continue
        members = [w for w in wanted[key] if unique(w, key)]
        if not members:
            continue
        # Add a one-point margin around object bounds for antialiasing.
        padded = (bounds[0]-1, bounds[1]-1, bounds[2]+1, bounds[3]+1)
        for batch in batches:
            if all(not _overlap(padded, previous) for _, previous, _ in batch):
                break
        else:
            if len(batches) == 8:
                continue
            batch = []
            batches.append(batch)
        batch.append((obj, padded, members))

    if not batches:
        return set()
    width, height = page.get_size()
    if not all(isfinite(v) and v > 0 for v in (width, height)):
        return set()
    scale = min(2.5, 2000 / max(width, height))
    reference = _raster(page, scale)
    verified = set()
    for batch in batches:
        disabled = []
        try:
            for obj, _, members in batch:
                previous = c_int()
                if not pdfium_c.FPDFPageObj_GetIsActive(obj, byref(previous)) or not previous.value:
                    continue
                if pdfium_c.FPDFPageObj_SetIsActive(obj, False):
                    disabled.append((obj, previous.value, members))
            if not disabled:
                continue
            without = _raster(page, scale)
            for _, _, members in disabled:
                for word in members:
                    region = template_regions.get(id(word))
                    if region and not _plain_underlay(without, geom, region):
                        continue
                    if all(_glyph_contributes(reference, without, rect) for _, rect in word["_glyphs"]):
                        verified.add(id(word))
        finally:
            for obj, previous, _ in disabled:
                if not pdfium_c.FPDFPageObj_SetIsActive(obj, previous):
                    raise ValueError("The PDF figure could not be verified.")
    return verified
