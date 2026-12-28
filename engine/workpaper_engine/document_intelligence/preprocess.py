"""Milestone 2 — OpenCV & NumPy local image preprocessing for OCR.

Preserves original color images for searchable PDF creation while preparing
cleaned, deskewed, shadow-free, contrast-enhanced grayscale bitmaps for OCR.
Every spatial transform records an inverse coordinate mapping so OCR boxes map
back accurately to the original displayed page's normalized [0, 1] space.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from typing import Any

if os.environ.get("LEDGERPDF_NO_OPENCV", "").strip().lower() in ("1", "true", "yes"):
    cv2 = None  # type: ignore[assignment]
else:
    try:
        import cv2
    except ImportError:
        cv2 = None  # type: ignore[assignment]
import numpy as np
from PIL import Image, ImageFilter, ImageOps


@dataclass(frozen=True)
class PreprocessOptions:
    auto_orient: bool = True
    deskew: bool = True
    perspective_correct: bool = False
    remove_borders: bool = True
    reduce_shadows: bool = True
    denoise: bool = True
    enhance_contrast: bool = True
    recover_faint_text: bool = False
    adaptive_threshold: bool = False
    handle_inverted: bool = True
    dewarp_book_curve: bool = False
    preserve_color: bool = True
    min_long_edge_px: int = 1600
    max_long_edge_px: int = 4000


@dataclass
class PreprocessResult:
    ocr_image: Image.Image  # Preprocessed grayscale/binary PIL image for OCR
    display_image: Image.Image  # Color-preserved image for visual review
    orientation_applied_deg: int = 0
    skew_angle_deg: float = 0.0
    inverted_detected: bool = False
    crop_norm: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)  # portion of original kept
    perspective_applied: bool = False
    dewarp_applied: bool = False
    scale_factor: float = 1.0
    ocr_dpi: float = 240.0  # resolution of ocr_image; the caller sets it from the real render
    steps: list[str] = field(default_factory=list)

    def map_box_to_original(self, box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        """Map a normalized box from preprocessed image space back to original page [0, 1]."""
        x0, y0, x1, y1 = box
        cx0, cy0, cx1, cy1 = self.crop_norm
        cw = max(cx1 - cx0, 1e-6)
        ch = max(cy1 - cy0, 1e-6)
        return (
            round(max(0.0, min(1.0, cx0 + x0 * cw)), 5),
            round(max(0.0, min(1.0, cy0 + y0 * ch)), 5),
            round(max(0.0, min(1.0, cx0 + x1 * cw)), 5),
            round(max(0.0, min(1.0, cy0 + y1 * ch)), 5),
        )


def _optimize_resolution(arr: np.ndarray, min_edge: int, max_edge: int) -> tuple[np.ndarray, float]:
    h, w = arr.shape[:2]
    longest = max(h, w, 1)
    scale = 1.0
    if longest < min_edge:
        scale = min(3.0, min_edge / longest)
    elif longest > max_edge:
        scale = max_edge / longest
    if abs(scale - 1.0) < 0.05:
        return arr, 1.0
    interp = cv2.INTER_CUBIC if scale > 1.0 else cv2.INTER_AREA
    resized = cv2.resize(arr, (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), interpolation=interp)
    return resized, round(scale, 4)


def _remove_dark_borders(gray: np.ndarray) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    h, w = gray.shape
    if h < 40 or w < 40:
        return gray, (0.0, 0.0, 1.0, 1.0)
    # Trim continuous dark scan borders (< 55 brightness across > 85% of edge)
    row_dark = np.mean(gray < 55, axis=1) > 0.85
    col_dark = np.mean(gray < 55, axis=0) > 0.85
    top = 0
    while top < h // 8 and row_dark[top]:
        top += 1
    bottom = h
    while bottom > h - h // 8 and row_dark[bottom - 1]:
        bottom -= 1
    left = 0
    while left < w // 8 and col_dark[left]:
        left += 1
    right = w
    while right > w - w // 8 and col_dark[right - 1]:
        right -= 1
    if top == 0 and bottom == h and left == 0 and right == w:
        return gray, (0.0, 0.0, 1.0, 1.0)
    return gray[top:bottom, left:right], (left / w, top / h, right / w, bottom / h)


def _detect_document_quad(gray: np.ndarray) -> np.ndarray | None:
    """Detect a 4-corner document contour for perspective correction."""
    h, w = gray.shape
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    contours = sorted(contours, key=cv2.contourArea, reverse=True)
    area_img = float(h * w)
    for cnt in contours[:5]:
        area = cv2.contourArea(cnt)
        if area < area_img * 0.35 or area > area_img * 0.97:
            continue
        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
        if len(approx) == 4:
            pts = approx.reshape(4, 2).astype(np.float32)
            # Order points: tl, tr, br, bl
            s = pts.sum(axis=1)
            d = np.diff(pts, axis=1).reshape(-1)
            ordered = np.array(
                [pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]],
                dtype=np.float32,
            )
            return ordered
    return None


def _apply_perspective(gray: np.ndarray, quad: np.ndarray) -> np.ndarray:
    tl, tr, br, bl = quad
    w_top = float(np.linalg.norm(tr - tl))
    w_bot = float(np.linalg.norm(br - bl))
    h_left = float(np.linalg.norm(bl - tl))
    h_right = float(np.linalg.norm(br - tr))
    dst_w = max(100, int(round(max(w_top, w_bot))))
    dst_h = max(100, int(round(max(h_left, h_right))))
    dst = np.array([[0, 0], [dst_w - 1, 0], [dst_w - 1, dst_h - 1], [0, dst_h - 1]], dtype=np.float32)
    mat = cv2.getPerspectiveTransform(quad, dst)
    return cv2.warpPerspective(gray, mat, (dst_w, dst_h), borderMode=cv2.BORDER_CONSTANT, borderValue=255)


def estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate small document skew angle in [-15°, +15°] via projection variance & Hough lines."""
    h, w = gray.shape
    scale = min(1.0, 900.0 / max(h, w, 1))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else gray
    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if float(np.mean(bw > 0)) < 0.004:
        return 0.0

    # Coarse-to-fine projection profile variance maximization (robust on text lines without ruling lines)
    best_angle = 0.0
    best_score = -1.0
    sh, sw = bw.shape
    center = (sw * 0.5, sh * 0.5)
    for angle in np.linspace(-12.0, 12.0, 49):
        m = cv2.getRotationMatrix2D(center, float(angle), 1.0)
        rot = cv2.warpAffine(bw, m, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = np.sum(rot > 0, axis=1, dtype=np.float64)
        score = float(np.var(proj))
        if score > best_score:
            best_score = score
            best_angle = float(angle)

    # Fine refinement around best_angle
    for angle in np.linspace(best_angle - 0.8, best_angle + 0.8, 17):
        m = cv2.getRotationMatrix2D(center, float(angle), 1.0)
        rot = cv2.warpAffine(bw, m, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = np.sum(rot > 0, axis=1, dtype=np.float64)
        score = float(np.var(proj))
        if score > best_score:
            best_score = score
            best_angle = float(angle)

    return round(best_angle, 2) if abs(best_angle) >= 0.4 else 0.0


def _rotate_image(img: np.ndarray, angle_deg: float) -> np.ndarray:
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), angle_deg, 1.0)
    border = (255, 255, 255) if img.ndim == 3 else 255
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=border)


def _reduce_shadows_and_background(gray: np.ndarray) -> np.ndarray:
    # Estimate slow-varying background illumination via morphological dilation + Gaussian blur
    k = max(15, (min(gray.shape[:2]) // 30) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)
    bg = cv2.GaussianBlur(bg, (k, k), 0)
    normalized = np.clip((gray.astype(np.float32) / np.maximum(bg.astype(np.float32), 1.0)) * 255.0, 0, 255)
    return normalized.astype(np.uint8)


def _dewarp_book_curve(gray: np.ndarray) -> tuple[np.ndarray, bool]:
    """Mild vertical-baseline dewarping for curved book scans using quadratic column shift fit."""
    h, w = gray.shape
    if h < 120 or w < 200:
        return gray, False
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Sample 9 vertical strips and track median ink Y-centroid across strips
    n_strips = 9
    xs = []
    ys = []
    for s in range(n_strips):
        x0 = int(s * w / n_strips)
        x1 = int((s + 1) * w / n_strips)
        strip = bw[:, x0:x1]
        row_mass = np.sum(strip > 0, axis=1)
        if np.sum(row_mass) < 50:
            continue
        centroid_y = float(np.sum(np.arange(h) * row_mass) / np.sum(row_mass))
        xs.append((x0 + x1) * 0.5)
        ys.append(centroid_y)
    if len(xs) < 5:
        return gray, False
    coeffs = np.polyfit(np.array(xs), np.array(ys), 2)
    curve = np.polyval(coeffs, np.arange(w, dtype=np.float32))
    shift = curve - float(np.median(curve))
    if float(np.max(np.abs(shift))) < 3.0 or float(np.max(np.abs(shift))) > h * 0.08:
        return gray, False
    map_x = np.tile(np.arange(w, dtype=np.float32), (h, 1))
    map_y = np.arange(h, dtype=np.float32)[:, None] + shift[None, :]
    dewarped = cv2.remap(gray, map_x, map_y, interpolation=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    return dewarped, True


# --- Pillow + NumPy fallback (no OpenCV) ------------------------------------------------------
# Clean, high-contrast scans must reach OCR byte-for-byte. Unconditional autocontrast (cutoff=1)
# and a 3x3 median filter erode narrow monetary glyphs ("$" -> "5", cents digits, decimal points),
# so the fallback measures the page first and only applies invasive filters when it is actually
# low contrast or noisy, and only when the caller requested that filter.

# Minimum paper-to-ink separation (grey levels) treated as already high contrast. Kept modest so
# thin anti-aliased monospace strokes on clean scans are never mistaken for faded print.
_PIL_HIGH_CONTRAST_SPAN = 100.0
# Minimum separation from paper for a pixel to count as ink (raised further on grainy paper).
_PIL_MIN_INK_MARGIN = 24.0
# Above this robust paper grain sigma the page is considered grainy.
_PIL_GRAIN_SIGMA_NOISY = 10.0
# Isolated single dark pixels (pepper). Tiny decimal points and commas are also single pixels, so
# speckle must be numerous AND either dominate the dark pixels or cover a large share of the page.
_PIL_SPECKLE_MIN_COUNT = 16
_PIL_SPECKLE_RATIO_MIN = 2e-4
_PIL_SPECKLE_SHARE_OF_INK = 0.15
_PIL_SPECKLE_RATIO_HEAVY = 5e-3
# Upper bound on the linear stretch gain so faint pages do not turn grain into static.
_PIL_MAX_STRETCH_GAIN = 8.0
# Resampled or JPEG-smoothed grain is spatially correlated, so adjacent-pixel differences
# under-read it. Grain is also measured at these pixel lags, on paper-only pairs (pixels within
# this many grey levels of paper), so dark ink edges cannot inflate the estimate on dense crops.
_PIL_GRAIN_LAGS = (2, 3, 4)
_PIL_GRAIN_PAPER_BAND = 96.0

# Directional (left-right) shadow: per-column paper level is the 80th percentile of the column.
# Applied only when nearly every column is dominated by paper near that level, the paper level
# falls off by a measurable amount and the fall-off is gradual (a hard step is a shaded table
# column or a scanner edge, not illumination).
_PIL_SHADOW_PAPER_PERCENTILE = 80.0
_PIL_SHADOW_MIN_SUPPORT = 0.5
_PIL_SHADOW_SUPPORTED_COLUMNS = 0.9
_PIL_SHADOW_MIN_PAPER = 140.0
_PIL_SHADOW_MAX_JUMP_SHARE = 0.5
_PIL_SHADOW_MAX_GAIN = 4.0

# Fold creases: long, narrow, shallow-sloped grey lines on bright paper. Exactly axis-aligned
# lines are treated as rulings and never touched; detected creases are suppressed only in the
# runs where they touch ink, and only pixels no darker than the crease itself are changed.
_PIL_CREASE_MIN_PAPER = 160.0
_PIL_CREASE_DARK_FRACTION = 0.35
_PIL_CREASE_MAX_SLOPE = 0.07
_PIL_CREASE_MIN_LENGTH_SHARE = 0.25
_PIL_CREASE_MIN_EXTENT_SHARE = 0.4
_PIL_CREASE_MAX_GAP_SHARE = 0.15
_PIL_CREASE_MIN_DRIFT_PX = 2.0
_PIL_CREASE_MAX_RIDGE_SHARE = 0.02
_PIL_CREASE_MAX_LINES = 3
_PIL_CREASE_MAX_CANDIDATES = 5


@dataclass(frozen=True)
class _PilScanStats:
    paper_level: float
    ink_level: float
    ink_pixels: int
    grain_sigma: float
    speckle_count: int
    speckle_ratio: float
    speckle_share_of_ink: float

    @property
    def has_ink(self) -> bool:
        return self.ink_pixels > 0

    @property
    def contrast_span(self) -> float:
        return max(0.0, self.paper_level - self.ink_level) if self.has_ink else 0.0

    @property
    def is_low_contrast(self) -> bool:
        return self.has_ink and self.contrast_span < _PIL_HIGH_CONTRAST_SPAN

    @property
    def is_noisy(self) -> bool:
        if self.grain_sigma > _PIL_GRAIN_SIGMA_NOISY:
            return True
        if self.speckle_count < _PIL_SPECKLE_MIN_COUNT:
            return False
        if self.speckle_ratio > _PIL_SPECKLE_RATIO_HEAVY:
            return True
        return self.speckle_ratio > _PIL_SPECKLE_RATIO_MIN and self.speckle_share_of_ink > _PIL_SPECKLE_SHARE_OF_INK


def _pil_grain_sigma(arr: np.ndarray) -> float:
    """Robust grain sigma from pixel differences (flat regions dominate the median).

    The adjacent-pixel estimate is kept, and the result is the maximum of it and paper-only
    estimates at a few larger lags, which see correlated (resampled / JPEG) grain that adjacent
    differences miss. Flat clean paper gives zero at every lag.
    """
    if arr.shape[1] < 2:
        return 0.0
    a = arr.astype(np.int16)
    norm = 0.6745 * math.sqrt(2.0)
    best = float(np.median(np.abs(np.diff(a, axis=1)))) / norm
    h, w = a.shape
    paper = float(np.percentile(a, 90))
    ok = a >= paper - max(_PIL_GRAIN_PAPER_BAND, 6.0 * best)
    min_pairs = max(64, int(a.size * 0.05))
    for lag in _PIL_GRAIN_LAGS:
        parts: list[np.ndarray] = []
        if w > lag:
            pair_ok = ok[:, lag:] & ok[:, :-lag]
            parts.append(np.abs(a[:, lag:] - a[:, :-lag])[pair_ok])
        if h > lag:
            pair_ok = ok[lag:, :] & ok[:-lag, :]
            parts.append(np.abs(a[lag:, :] - a[:-lag, :])[pair_ok])
        if not parts:
            continue
        d = np.concatenate(parts)
        if d.size < min_pairs:
            continue
        best = max(best, float(np.median(d)) / norm)
    return best


def _pil_isolated_pixels(mask: np.ndarray) -> int:
    """Count True pixels with no True 8-neighbour (single-pixel specks)."""
    h, w = mask.shape
    if h < 3 or w < 3:
        return 0
    padded = np.pad(mask, 1, mode="constant", constant_values=False).astype(np.uint8)
    neighbours = np.zeros((h, w), dtype=np.uint8)
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            if dy == 1 and dx == 1:
                continue
            neighbours += padded[dy : dy + h, dx : dx + w]
    return int(np.count_nonzero(mask & (neighbours == 0)))


def _measure_pil_scan(arr: np.ndarray) -> _PilScanStats:
    """Measure paper level, ink level, grain and speckle on a dark-ink-on-light grayscale page."""
    total = int(arr.size)
    if total == 0:
        return _PilScanStats(255.0, 255.0, 0, 0.0, 0, 0.0, 0.0)
    # Paper = 90th percentile, robust to sparse pages (ink << 1%) and to dense crops (ink up to ~90%).
    paper = float(np.percentile(arr, 90))
    sigma = _pil_grain_sigma(arr)
    margin = max(_PIL_MIN_INK_MARGIN, 4.0 * sigma)
    ink_mask = arr < (paper - margin)
    ink_pixels = int(np.count_nonzero(ink_mask))
    # A handful of stray pixels is not measurable ink (blank page with scanner dust).
    if ink_pixels < max(4, int(total * 1e-5)):
        return _PilScanStats(paper, paper, 0, sigma, 0, 0.0, 0.0)
    # Ink level from the ink pixels themselves, never from whole-page percentiles, so sparse
    # text on a bright background cannot pull the black point onto the paper.
    ink = float(np.percentile(arr[ink_mask], 5))
    mid = (paper + ink) * 0.5
    dark = arr < mid
    # Only dark specks count. Single light pixels inside ink are often the counters of small
    # digits ("0", "8", "$"), which a median filter would erase.
    isolated = _pil_isolated_pixels(dark)
    dark_count = max(1, int(np.count_nonzero(dark)))
    return _PilScanStats(
        paper_level=paper,
        ink_level=ink,
        ink_pixels=ink_pixels,
        grain_sigma=sigma,
        speckle_count=isolated,
        speckle_ratio=isolated / total,
        speckle_share_of_ink=isolated / dark_count,
    )


def _pil_linear_stretch(work: Image.Image, stats: _PilScanStats) -> Image.Image:
    """Map measured ink to black and measured paper to white without percentile clipping."""
    hi = stats.paper_level
    lo = min(stats.ink_level, hi - 255.0 / _PIL_MAX_STRETCH_GAIN)
    span = max(hi - lo, 1.0)
    lut = [int(max(0.0, min(255.0, round((i - lo) * 255.0 / span)))) for i in range(256)]
    return work.point(lut)


def _pil_running_median(values: np.ndarray, win: int) -> np.ndarray:
    """Edge-padded running median (same length as ``values``)."""
    from numpy.lib.stride_tricks import sliding_window_view

    half = max(0, win // 2)
    padded = np.pad(values, half, mode="edge")
    return np.median(sliding_window_view(padded, 2 * half + 1), axis=1)


def _pil_column_shadow_gain(arr: np.ndarray, stats: _PilScanStats) -> np.ndarray | None:
    """Per-column multiplicative gain that lifts a measured left-right shadow back to paper.

    Returns None unless the page shows a gradual paper fall-off with a strong paper signal in
    nearly every column. Flat (clean) paper always returns None.
    """
    h, w = arr.shape
    if h < 32 or w < 32:
        return None
    a = arr.astype(np.float32)
    col = np.percentile(a, _PIL_SHADOW_PAPER_PERCENTILE, axis=0).astype(np.float32)
    band = max(12.0, 3.0 * stats.grain_sigma)
    support = np.mean(np.abs(a - col[None, :]) <= band, axis=0)
    if float(np.mean(support >= _PIL_SHADOW_MIN_SUPPORT)) < _PIL_SHADOW_SUPPORTED_COLUMNS:
        return None
    # Running median removes narrow dips (vertical rulings, dense digit columns).
    profile = _pil_running_median(col, max(9, (w // 40) | 1))
    target = float(np.max(profile))
    drop = target - float(np.min(profile))
    if target < _PIL_SHADOW_MIN_PAPER or drop < max(_PIL_MIN_INK_MARGIN, 3.0 * stats.grain_sigma):
        return None
    lag = max(4, w // 40)
    jump = float(np.max(np.abs(profile[lag:] - profile[:-lag])))
    if jump > _PIL_SHADOW_MAX_JUMP_SHARE * drop:
        return None
    return np.clip(target / np.maximum(profile, 1.0), 1.0, _PIL_SHADOW_MAX_GAIN).astype(np.float32)


def _pil_apply_column_gain(arr: np.ndarray, gain: np.ndarray) -> np.ndarray:
    scaled = arr.astype(np.float32) * gain[None, :]
    return np.clip(np.rint(scaled), 0, 255).astype(np.uint8)


def _pil_crease_ridges(a: np.ndarray, paper_floor: float, dark_cut: float) -> np.ndarray:
    """Pale pixels on a thin horizontal-ish ridge: paper within 2-4 rows above and below, no ink adjacent."""
    h = a.shape[0]
    pale = (a <= paper_floor) & (a > dark_cut)
    if not pale.any():
        return pale
    p = np.pad(a, ((4, 4), (0, 0)), mode="edge")

    def row(offset: int) -> np.ndarray:
        return p[4 + offset : 4 + offset + h]

    up_paper = (row(-2) > paper_floor) | (row(-3) > paper_floor) | (row(-4) > paper_floor)
    down_paper = (row(2) > paper_floor) | (row(3) > paper_floor) | (row(4) > paper_floor)
    return pale & (row(-1) > dark_cut) & (row(1) > dark_cut) & up_paper & down_paper


def _pil_clean_crease_line(
    a: np.ndarray,
    out: np.ndarray,
    ridge: np.ndarray,
    slope: float,
    intercept: float,
    cx: float,
    paper: float,
    paper_floor: float,
    dark_cut: float,
    min_len: int,
) -> bool:
    """Validate one candidate line ``y = intercept + slope * (x - cx)`` and suppress it near ink.

    Reads the unmodified page ``a`` and writes only to ``out``. Returns True if pixels changed.
    """
    h, w = a.shape
    k = 7
    xs_all = np.arange(w)
    yc = np.rint(intercept + slope * (xs_all - cx)).astype(np.int64)
    inb = (yc - k >= 0) & (yc + k < h)
    cols = xs_all[inb]
    if cols.size < min_len:
        return False
    rows = yc[inb][None, :] + np.arange(-k, k + 1)[:, None]
    colgrid = np.broadcast_to(cols[None, :], rows.shape)
    vals = a[rows, colgrid]
    ridge_col = ridge[rows[k - 1 : k + 2], colgrid[k - 1 : k + 2]].any(axis=0)
    n_ridge = int(np.count_nonzero(ridge_col))
    if n_ridge < min_len:
        return False

    # Crease band: contiguous rows around the centre that are pale on most ridge columns.
    frac = np.mean(vals[:, ridge_col] <= paper_floor, axis=1)
    c0 = k - 1 + int(np.argmax(frac[k - 1 : k + 2]))
    lo = hi = c0
    while lo - 1 >= k - 4 and frac[lo - 1] >= 0.35:
        lo -= 1
    while hi + 1 <= k + 4 and frac[hi + 1] >= 0.35:
        hi += 1
    band_min = vals[lo : hi + 1].min(axis=0)
    core = float(np.median(band_min[ridge_col]))
    if not (dark_cut < core <= paper_floor):
        return False  # not a pale grey line

    ridge_pos = np.nonzero(ridge_col)[0]
    first, last = int(ridge_pos[0]), int(ridge_pos[-1])
    extent = int(cols[last] - cols[first]) + 1
    if extent < _PIL_CREASE_MIN_EXTENT_SHARE * w:
        return False  # not long
    if abs(slope) * extent < _PIL_CREASE_MIN_DRIFT_PX:
        return False  # axis-aligned: an ordinary ruling, never altered
    seg = slice(first, last + 1)
    if float(np.mean(band_min[seg] > paper_floor)) > _PIL_CREASE_MAX_GAP_SHARE:
        return False  # dashed or dotted (leaders, dashed rules), not a continuous fold
    # A thin dark line with paper on both sides along most of its course is an anti-aliased rule.
    dark_thin = (band_min <= dark_cut) & (vals[lo - 3] > paper_floor) & (vals[hi + 3] > paper_floor)
    if int(np.count_nonzero(dark_thin[seg])) > 0.5 * n_ridge:
        return False

    # Pixels darker than this are ink (or ink crossing the crease) and are never touched.
    threshold = max(dark_cut + 1.0, core - max(8.0, 0.5 * (paper - core)))
    window = vals[lo - 1 : hi + 2]
    band_h = hi - lo + 1
    pad = max(3, band_h + 1)
    merge_gap = max(6, 3 * band_h + 2)
    lo_lim = max(0, first - pad)
    hi_lim = min(cols.size - 1, last + pad)
    ink_col = (window < threshold).any(axis=0)
    ink_col[:lo_lim] = False
    ink_col[hi_lim + 1 :] = False
    ink_pos = np.nonzero(ink_col)[0]
    if ink_pos.size == 0:
        return False  # crease never touches ink: leave it as scanned
    breaks = np.nonzero(np.diff(ink_pos) > merge_gap)[0]
    starts = np.concatenate(([ink_pos[0]], ink_pos[breaks + 1]))
    ends = np.concatenate((ink_pos[breaks], [ink_pos[-1]]))
    affected = np.zeros(cols.size, dtype=bool)
    for s, e in zip(starts, ends):
        affected[max(lo_lim, int(s) - pad) : min(hi_lim, int(e) + pad) + 1] = True

    paper_fill = int(round(min(255.0, paper)))
    mask = (window >= threshold) & (window < paper_fill) & affected[None, :]
    if not mask.any():
        return False
    out[rows[lo - 1 : hi + 2][mask], colgrid[lo - 1 : hi + 2][mask]] = paper_fill
    return True


def _pil_suppress_fold_creases(arr: np.ndarray, stats: _PilScanStats) -> tuple[np.ndarray, int]:
    """Find long shallow-sloped pale grey lines on bright paper and whiten them where they touch ink.

    Returns the (possibly unchanged) page and the number of creases suppressed. Darker ink,
    axis-aligned rulings and crease segments away from ink are left exactly as scanned.
    """
    h, w = arr.shape
    if h < 24 or w < 64 or not stats.has_ink:
        return arr, 0
    paper = stats.paper_level
    span = stats.contrast_span
    if paper < _PIL_CREASE_MIN_PAPER or span < 3.0 * _PIL_MIN_INK_MARGIN:
        return arr, 0
    paper_floor = paper - max(12.0, 3.0 * stats.grain_sigma)
    dark_cut = stats.ink_level + _PIL_CREASE_DARK_FRACTION * span
    if paper_floor <= dark_cut:
        return arr, 0
    a = arr.astype(np.int16)
    ridge = _pil_crease_ridges(a, paper_floor, dark_cut)
    ys, xs = np.nonzero(ridge)
    min_len = max(48, int(math.ceil(_PIL_CREASE_MIN_LENGTH_SHARE * w)))
    if ys.size < min_len or ys.size > _PIL_CREASE_MAX_RIDGE_SHARE * h * w:
        return arr, 0

    cx = (w - 1) * 0.5
    xc_all = xs.astype(np.float64) - cx
    # Slope step keeps end-to-end drift resolution under one pixel; search smallest |slope| first
    # so ties resolve toward axis-aligned (and are then rejected as rulings).
    n_half = int(math.ceil(_PIL_CREASE_MAX_SLOPE * w / 0.75))
    slopes = np.linspace(-_PIL_CREASE_MAX_SLOPE, _PIL_CREASE_MAX_SLOPE, 2 * n_half + 1)
    slopes = slopes[np.argsort(np.abs(slopes), kind="stable")]
    off = int(math.ceil(_PIL_CREASE_MAX_SLOPE * cx)) + 2

    out = a.copy()
    remaining = np.ones(ys.size, dtype=bool)
    suppressed = 0
    for _ in range(_PIL_CREASE_MAX_CANDIDATES):
        idx = np.nonzero(remaining)[0]
        if idx.size < min_len:
            break
        sy = ys[idx]
        sxc = xc_all[idx]
        best_count, best_s, best_r = 0, 0.0, 0
        for s in slopes:
            r = sy - np.rint(s * sxc).astype(np.int64) + off
            counts = np.bincount(r, minlength=h + 2 * off)
            i = int(np.argmax(counts))
            if counts[i] > best_count:
                best_count, best_s, best_r = int(counts[i]), float(s), i - off
        if best_count < min_len // 2:
            break
        near = np.abs(sy - (best_r + np.rint(best_s * sxc))) <= 3
        if np.count_nonzero(near) >= 2 and float(np.ptp(sxc[near])) >= min_len * 0.5:
            # Least-squares refinement on the supporting ridge pixels gives the true centre line
            # and an exact zero slope for axis-aligned rulings.
            fit_slope, fit_intercept = np.polyfit(sxc[near], sy[near].astype(np.float64), 1)
            slope = float(np.clip(fit_slope, -_PIL_CREASE_MAX_SLOPE, _PIL_CREASE_MAX_SLOPE))
            intercept = float(fit_intercept)
            if _pil_clean_crease_line(a, out, ridge, slope, intercept, cx, paper, paper_floor, dark_cut, min_len):
                suppressed += 1
            near |= np.abs(sy - (intercept + slope * sxc)) <= 4
        remaining[idx[near]] = False
        if suppressed >= _PIL_CREASE_MAX_LINES:
            break
    if suppressed == 0:
        return arr, 0
    return out.astype(np.uint8), suppressed


def _preprocess_pil_fallback(display_img: Image.Image, opts: PreprocessOptions) -> PreprocessResult:
    """Pure-permissive Pillow + NumPy preprocessing (zero LGPL/OpenCV dependency).

    Clean high-contrast grayscale is returned unchanged as the primary OCR input. Median
    denoising, column shadow normalization, fold-crease suppression and contrast stretching run
    only when requested *and* measured as needed. No step moves, crops or rescales pixels, so
    OCR boxes keep the identity mapping to the original page.
    """
    steps: list[str] = []
    work = display_img.convert("L")
    inverted = False
    if opts.handle_inverted and float(np.mean(np.asarray(work, dtype=np.float32))) < 95.0:
        work = ImageOps.invert(work)
        inverted = True
        steps.append("inverted_polarity_flipped_pil")

    stats = _measure_pil_scan(np.asarray(work, dtype=np.uint8))
    filtered = False

    if opts.denoise and stats.is_noisy:
        work = work.filter(ImageFilter.MedianFilter(size=3))
        steps.append("denoised_median_pil")
        filtered = True
        stats = _measure_pil_scan(np.asarray(work, dtype=np.uint8))

    if opts.reduce_shadows:
        arr = np.asarray(work, dtype=np.uint8)
        gain = _pil_column_shadow_gain(arr, stats)
        if gain is not None:
            work = Image.fromarray(_pil_apply_column_gain(arr, gain))
            steps.append("shadow_columns_normalized_pil")
            filtered = True
            stats = _measure_pil_scan(np.asarray(work, dtype=np.uint8))

    if opts.denoise:
        cleaned, n_creases = _pil_suppress_fold_creases(np.asarray(work, dtype=np.uint8), stats)
        if n_creases:
            work = Image.fromarray(cleaned)
            steps.append(f"fold_creases_suppressed_pil:{n_creases}")
            filtered = True
            stats = _measure_pil_scan(np.asarray(work, dtype=np.uint8))

    if opts.enhance_contrast and stats.is_low_contrast:
        work = _pil_linear_stretch(work, stats)
        steps.append("contrast_measured_stretch_pil")
        filtered = True

    if not filtered:
        if not stats.has_ink:
            steps.append("blank_page_preserved_pil")
        elif stats.is_low_contrast or stats.is_noisy:
            steps.append("unfiltered_by_request_pil")
        else:
            steps.append("clean_high_contrast_preserved_pil")

    return PreprocessResult(
        ocr_image=work,
        display_image=display_img,
        inverted_detected=inverted,
        scale_factor=1.0,
        steps=steps + ["permissive_pil_mode"],
    )


def preprocess_for_ocr(image: Image.Image, options: PreprocessOptions | None = None) -> PreprocessResult:
    """Run the configurable local OpenCV preprocessing pipeline on a PIL page image."""
    opts = options or PreprocessOptions()
    steps: list[str] = []
    rgb = image.convert("RGB")
    display_img = rgb.copy() if opts.preserve_color else rgb.convert("L")
    if cv2 is None:
        return _preprocess_pil_fallback(display_img, opts)

    gray = np.asarray(rgb.convert("L"), dtype=np.uint8)

    # 1. Resolution optimization
    gray, scale = _optimize_resolution(gray, opts.min_long_edge_px, opts.max_long_edge_px)
    if scale != 1.0:
        steps.append(f"resolution_scale:{scale}")

    # 2. Inverted text handling (white text on dark background)
    inverted = False
    if opts.handle_inverted and float(np.mean(gray)) < 95.0:
        gray = 255 - gray
        inverted = True
        steps.append("inverted_polarity_flipped")

    # 3. Dark border removal
    crop_norm = (0.0, 0.0, 1.0, 1.0)
    if opts.remove_borders:
        gray, crop_norm = _remove_dark_borders(gray)
        if crop_norm != (0.0, 0.0, 1.0, 1.0):
            steps.append("dark_borders_removed")

    # 4. Perspective correction (when a skewed document quad is explicitly enabled & found)
    persp_applied = False
    if opts.perspective_correct:
        quad = _detect_document_quad(gray)
        if quad is not None:
            gray = _apply_perspective(gray, quad)
            persp_applied = True
            steps.append("perspective_corrected")

    # 5. Shadow reduction & illumination cleanup
    if opts.reduce_shadows:
        gray = _reduce_shadows_and_background(gray)
        steps.append("shadow_background_normalized")

    # 6. Deskewing
    skew_angle = 0.0
    if opts.deskew:
        skew_angle = estimate_skew_angle(gray)
        if abs(skew_angle) >= 0.4:
            gray = _rotate_image(gray, skew_angle)
            steps.append(f"deskewed:{skew_angle:+.2f}deg")

    # 7. Curved-page / book-scan correction
    dewarp_applied = False
    if opts.dewarp_book_curve:
        gray, dewarp_applied = _dewarp_book_curve(gray)
        if dewarp_applied:
            steps.append("book_curve_dewarped")

    # 8. Gentle noise / stair-step anti-aliasing (preserves crisp decimal points & commas, 100x faster than NLM)
    if opts.denoise:
        gray = cv2.GaussianBlur(gray, (3, 3), 0.75)
        steps.append("denoised_gaussian_antialias")

    # 9. Safe sparse-page contrast normalization + paper background whitening
    #    (Never use p1.5 on sparse pages where text ink covers <1.5% of pixels, or noisy paper stretches into black static!)
    if opts.enhance_contrast:
        p_med = float(np.median(gray))
        p_lo = float(np.percentile(gray, 0.1))
        if p_med > 160.0:
            # Gently stretch only if paper is dim (<245) while anchoring dark ink safely
            lo = min(p_lo, 40.0)
            hi = max(p_med, 200.0)
            if hi > lo + 40.0:
                gray = np.clip((gray.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8)
            # Whiten noisy off-white paper grain (within ~35 levels of white) without touching dark ink
            gray = np.where(gray >= 218, 255, gray).astype(np.uint8)
        steps.append("contrast_safe_sparse_and_paper_whitened")
    if opts.recover_faint_text:
        lut = np.array([min(255, int(((i / 255.0) ** 1.6) * 255.0)) for i in range(256)], dtype=np.uint8)
        gray = cv2.LUT(gray, lut)
        blur = cv2.GaussianBlur(gray, (0, 0), 1.2)
        gray = cv2.addWeighted(gray, 1.5, blur, -0.5, 0)
        steps.append("faint_text_recovered")

    # 10. Optional adaptive thresholding
    if opts.adaptive_threshold:
        gray = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12
        )
        steps.append("adaptive_threshold")

    return PreprocessResult(
        ocr_image=Image.fromarray(gray, mode="L"),
        display_image=display_img,
        skew_angle_deg=skew_angle,
        inverted_detected=inverted,
        crop_norm=crop_norm,
        perspective_applied=persp_applied,
        dewarp_applied=dewarp_applied,
        scale_factor=scale,
        steps=steps,
    )


def remove_table_and_fold_lines(gray: np.ndarray) -> np.ndarray:
    """Suppress long horizontal/vertical table rulings and gray fold creases while preserving crossing text strokes."""
    if cv2 is None:
        return gray
    h, w = gray.shape[:2]
    if h < 40 or w < 80:
        return gray
    _, bw_inv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(35, w // 6), 1))
    v_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(35, h // 4)))
    h_lines = cv2.morphologyEx(bw_inv, cv2.MORPH_OPEN, h_k, iterations=1)
    v_lines = cv2.morphologyEx(bw_inv, cv2.MORPH_OPEN, v_k, iterations=1)
    lines_mask = cv2.bitwise_or(h_lines, v_lines)
    if int(np.count_nonzero(lines_mask)) == 0:
        return 255 - bw_inv
    no_lines = cv2.subtract(bw_inv, lines_mask)
    restore_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3))
    restored = cv2.morphologyEx(no_lines, cv2.MORPH_CLOSE, restore_k, iterations=1)
    return 255 - restored


def generate_preprocess_candidates(
    image: Image.Image,
    base_prep: PreprocessResult,
) -> list[tuple[str, Image.Image]]:
    """Build complementary preprocessing candidates for multi-pass financial OCR (Milestone 55)."""
    candidates: list[tuple[str, Image.Image]] = [("primary_gray", base_prep.ocr_image)]
    arr = np.asarray(base_prep.ocr_image.convert("L"), dtype=np.uint8)
    if cv2 is None:
        thresh = int(np.percentile(arr, 18) + (np.percentile(arr, 85) - np.percentile(arr, 18)) * 0.45)
        bw = np.where(arr > thresh, 255, 0).astype(np.uint8)
        candidates.append(("pil_binary", Image.fromarray(bw, mode="L")))
        candidates.append(("pil_sharpen", base_prep.ocr_image.filter(ImageFilter.SHARPEN)))
        return candidates

    # Candidate 2: Otsu binary on smoothed grayscale (cleanly eliminates light-gray fold creases & JPEG halo noise!)
    _, otsu = cv2.threshold(arr, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    candidates.append(("otsu_binary", Image.fromarray(otsu, mode="L")))

    # Candidate 3: Strong-ink threshold (separates dark text < 145 from gray folds/shadows)
    dark_ink = np.where(arr < 145, 0, 255).astype(np.uint8)
    candidates.append(("dark_ink_isolated", Image.fromarray(dark_ink, mode="L")))

    # Candidate 4: Adaptive Gaussian threshold (median-despeckled to prevent noise explosion)
    despeckled = cv2.medianBlur(arr, 3)
    adap = cv2.adaptiveThreshold(despeckled, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 35, 14)
    if float(np.mean(adap == 0)) < 0.35:
        candidates.append(("adaptive_gaussian", Image.fromarray(adap, mode="L")))

    # Candidate 5: Table & fold line removal
    line_clean = remove_table_and_fold_lines(arr)
    candidates.append(("line_removed_binary", Image.fromarray(line_clean, mode="L")))

    return candidates
