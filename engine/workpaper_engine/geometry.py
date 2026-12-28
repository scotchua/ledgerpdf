"""Visual <-> PDF user-space coordinate mapping.

Core rules (per the canonical spec / accepted review):
- Normalized coordinates are relative to the **CropBox** (what viewers display),
  never the MediaBox. Tax-software output with CropBox != MediaBox will offset
  every mark otherwise.
- (nx, ny) are *visual* coordinates on the DISPLAYED page: nx in [0,1]
  left->right, ny in [0,1] top->bottom — screen convention, matching what the
  future UI will produce from a click.
- Page /Rotate (0/90/180/270, clockwise on display) is fully accounted for here,
  and its inverse compensation lives in the annotation appearance /Matrix.

Derivation (display device space: origin top-left, y down; CropBox
[cx0, cy0, cx1, cy1], W = cx1-cx0, H = cy1-cy0):

  R=0:   dx = ux - cx0        dy = cy1 - uy        display W x H
  R=90:  dx = uy - cy0        dy = ux - cx0        display H x W
  R=180: dx = cx1 - ux        dy = uy - cy0        display W x H
  R=270: dx = cy1 - uy        dy = cx1 - ux        display H x W

The functions below are the inverses of those mappings.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math


@dataclass(frozen=True)
class PageGeom:
    """Geometry of one page as viewers display it."""

    crop: tuple[float, float, float, float]  # cx0, cy0, cx1, cy1 (user space)
    rotate: int  # 0 / 90 / 180 / 270

    def __post_init__(self) -> None:
        r = self.rotate % 360
        if r not in (0, 90, 180, 270):
            raise ValueError(f"unsupported /Rotate {self.rotate}")
        object.__setattr__(self, "rotate", r)

    @property
    def crop_w(self) -> float:
        return self.crop[2] - self.crop[0]

    @property
    def crop_h(self) -> float:
        return self.crop[3] - self.crop[1]

    @property
    def display_size(self) -> tuple[float, float]:
        """(width, height) of the page as displayed, in points."""
        if self.rotate in (90, 270):
            return (self.crop_h, self.crop_w)
        return (self.crop_w, self.crop_h)


def _whole_box(page_obj, key: str) -> list[float] | None:
    """A page box with its corners in order, or None if it is missing, broken or empty."""
    try:
        x0, y0, x1, y1 = (float(v) for v in page_obj[key])
    except (KeyError, AttributeError, TypeError, ValueError):
        return None
    box = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
    return box if all(map(math.isfinite, box)) and box[0] < box[2] and box[1] < box[3] else None


def visible_box(page_obj) -> list[float]:
    """The part of the page a viewer shows, in user space.

    Viewers cut a CropBox off at the paper (the MediaBox) and take its corners
    in either order. A page with no usable paper size is shown as US Letter.
    The app draws pages by the same rules, so a mark lands where it was placed.
    """
    media = _whole_box(page_obj, "/MediaBox") or [0.0, 0.0, 612.0, 792.0]
    crop = _whole_box(page_obj, "/CropBox") or media
    shown = [max(crop[0], media[0]), max(crop[1], media[1]), min(crop[2], media[2]), min(crop[3], media[3])]
    return shown if shown[0] < shown[2] and shown[1] < shown[3] else media


def drop_crop_off_the_paper(page_obj) -> None:
    """Remove a CropBox that lies wholly outside the page's paper.

    The app shows such a page whole. Other viewers show nothing at all.
    """
    media = _whole_box(page_obj, "/MediaBox") or [0.0, 0.0, 612.0, 792.0]
    crop = _whole_box(page_obj, "/CropBox")
    if crop and (crop[0] >= media[2] or crop[2] <= media[0] or crop[1] >= media[3] or crop[3] <= media[1]):
        del page_obj["/CropBox"]


def page_rotation(page_obj) -> int:
    """The page's own turn: 0, 90, 180 or 270. Viewers ignore any other angle."""
    try:
        turn = float(page_obj.get("/Rotate", 0))
    except (AttributeError, TypeError, ValueError):
        return 0
    return int(turn) % 360 if turn % 90 == 0 else 0


def page_geom(page_obj) -> PageGeom:
    """Geometry of one page, from its PDF dictionary.

    The single definition. Marks, page borders and extracted text all resolve
    the CropBox and /Rotate through here, so a word's coordinates and a tick's
    coordinates cannot mean different things.
    """
    return PageGeom(crop=tuple(visible_box(page_obj)), rotate=page_rotation(page_obj))


# ---------------------------------------------------------------- page crops
#
# A binder page's `crop` is the kept rectangle [left, top, right, bottom] as
# fractions of the page as its SOURCE displays it: the source's own /Rotate
# applied, the binder's extra turn not applied. Mirrors the app's page-crop.ts.

MIN_VISIBLE_POINTS = 1


def is_page_crop(value) -> bool:
    return (isinstance(value, list) and len(value) == 4 and
            all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in value) and
            value[0] < value[2] and value[1] < value[3])


def turn_rect(rect, degrees: int) -> list[float]:
    """Turn a normalized rectangle clockwise with its page."""
    x0, y0, x1, y1 = rect
    turn = degrees % 360
    if turn == 90:
        return [1 - y1, x0, 1 - y0, x1]
    if turn == 180:
        return [1 - x1, 1 - y1, 1 - x0, 1 - y0]
    if turn == 270:
        return [y0, 1 - x1, y1, 1 - x0]
    return [x0, y0, x1, y1]


def rect_within(rect, frame) -> list[float]:
    """A rectangle given as fractions of `frame`, in the space `frame` is given in."""
    w, h = frame[2] - frame[0], frame[3] - frame[1]
    return [frame[0] + rect[0] * w, frame[1] + rect[1] * h,
            frame[0] + rect[2] * w, frame[1] + rect[3] * h]


def _user_box(geom: PageGeom, rect) -> list[float]:
    (ax, ay), (bx, by) = (visual_to_user(geom, rect[0], rect[1]), visual_to_user(geom, rect[2], rect[3]))
    return [min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)]


def crop_page_object(page_obj, crop: list) -> None:
    """Narrow a page's CropBox to `crop`. Call before the binder's turn is added to /Rotate."""
    import pikepdf

    geom = page_geom(page_obj)
    width, height = geom.display_size
    if ((crop[2] - crop[0]) * width < MIN_VISIBLE_POINTS - 1e-6 or
            (crop[3] - crop[1]) * height < MIN_VISIBLE_POINTS - 1e-6):
        raise ValueError("A page crop must leave at least one visible point in each direction.")
    page_obj.CropBox = pikepdf.Array([Decimal(str(round(v, 6))) for v in _user_box(geom, crop)])


def uncrop_page_object(page_obj, crop: list, turn: int) -> None:
    """Undo `crop_page_object` on a page whose /Rotate now includes the binder's `turn`.

    Page boxes are written to thousandths of a point, so saving and reopening
    again and again cannot make the page creep.
    """
    import pikepdf

    left, top, right, bottom = turn_rect(crop, turn)
    w, h = right - left, bottom - top
    whole = [-left / w, -top / h, (1 - left) / w, (1 - top) / h]
    page_obj.CropBox = pikepdf.Array(
        [Decimal(str(round(v, 3))) for v in _user_box(page_geom(page_obj), whole)])


def visual_to_user(geom: PageGeom, nx: float, ny: float) -> tuple[float, float]:
    """Map normalized visual coords (nx right, ny down) to user-space (x, y)."""
    cx0, cy0, cx1, cy1 = geom.crop
    w, h = geom.crop_w, geom.crop_h
    r = geom.rotate
    if r == 0:
        return (cx0 + nx * w, cy1 - ny * h)
    if r == 90:
        # dx = uy - cy0 -> uy = cy0 + nx * H ; dy = ux - cx0 -> ux = cx0 + ny * W
        return (cx0 + ny * w, cy0 + nx * h)
    if r == 180:
        return (cx1 - nx * w, cy0 + ny * h)
    # r == 270
    return (cx1 - ny * w, cy1 - nx * h)


def user_to_visual(geom: PageGeom, ux: float, uy: float) -> tuple[float, float]:
    """Map user-space (x, y) back to normalized visual coords — the exact
    inverse of `visual_to_user`.

    Text extraction needs this direction: pdfium reports character boxes in raw
    user space with the MediaBox origin and **no rotation applied**, while its
    `get_size` is the rotated display size. Dividing one by the other silently
    misplaces every word on a rotated or CropBox-offset page, so the mapping
    goes through the same geometry the marks use.
    """
    cx0, cy0, cx1, cy1 = geom.crop
    w, h = geom.crop_w, geom.crop_h
    r = geom.rotate
    if r == 0:
        return ((ux - cx0) / w, (cy1 - uy) / h)
    if r == 90:
        return ((uy - cy0) / h, (ux - cx0) / w)
    if r == 180:
        return ((cx1 - ux) / w, (uy - cy0) / h)
    # r == 270
    return ((cy1 - uy) / h, (cx1 - ux) / w)


def visual_rect_to_user_rect(
    geom: PageGeom, nx: float, ny: float, visual_w: float, visual_h: float
) -> tuple[float, float, float, float]:
    """User-space /Rect for a mark centered at visual (nx, ny) with a fixed
    on-screen size of visual_w x visual_h points.

    For 90/270 pages the user-space width/height swap so the displayed mark
    keeps its intended visual dimensions.
    """
    ux, uy = visual_to_user(geom, nx, ny)
    if geom.rotate in (90, 270):
        uw, uh = visual_h, visual_w
    else:
        uw, uh = visual_w, visual_h
    return (ux - uw / 2, uy - uh / 2, ux + uw / 2, uy + uh / 2)


def center_on_page(
    geom: PageGeom, nx: float, ny: float, visual_w: float, visual_h: float
) -> tuple[float, float]:
    """The nearest center that keeps a visual_w x visual_h mark on the page.

    A center that already fits comes back unchanged. A mark larger than the
    page is centered; the caller decides whether that may be written.
    Mirrors `centerOnPage` in the app's mark-layout.ts.
    """
    def axis(at: float, size: float, page: float) -> float:
        half = size / (2 * page)
        return 0.5 if half > 0.5 else min(1 - half, max(half, at))

    dw, dh = geom.display_size
    return axis(nx, visual_w, dw), axis(ny, visual_h, dh)


def appearance_matrix(rotate: int) -> list[float] | None:
    """Form-XObject /Matrix that keeps an appearance upright on a rotated page.

    Display rotates the page clockwise by /Rotate; compensate by rotating the
    appearance counter-clockwise by the same amount. Viewers fit the
    Matrix-transformed BBox to /Rect (PDF 2.0 12.5.5), so translation terms
    are irrelevant.

    Returns None for rotate == 0 (omit /Matrix).
    """
    r = rotate % 360
    if r == 0:
        return None
    if r == 90:
        return [0, 1, -1, 0, 0, 0]
    if r == 180:
        return [-1, 0, 0, -1, 0, 0]
    if r == 270:
        return [0, -1, 1, 0, 0, 0]
    raise ValueError(f"unsupported /Rotate {rotate}")
