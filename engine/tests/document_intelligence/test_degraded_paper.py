"""Pillow fallback on degraded paper: correlated grain, directional shadows, fold creases.

Every case is a synthetic image built here (no fixtures, no OCR). The fallback is forced by
patching ``preprocess.cv2`` to None, so these run identically with or without OpenCV installed.
"""

from __future__ import annotations

from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from workpaper_engine.document_intelligence import preprocess
from workpaper_engine.document_intelligence.preprocess import PreprocessOptions, preprocess_for_ocr


@pytest.fixture
def pil_mode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(preprocess, "cv2", None)

    def run(img: Image.Image, **options: object) -> preprocess.PreprocessResult:
        result = preprocess_for_ocr(img, PreprocessOptions(**options))  # type: ignore[arg-type]
        assert "permissive_pil_mode" in result.steps
        # No fallback step may move, crop or rescale pixels.
        assert result.ocr_image.size == img.size
        assert result.crop_norm == (0.0, 0.0, 1.0, 1.0)
        assert result.scale_factor == 1.0
        assert result.map_box_to_original((0.1, 0.2, 0.3, 0.4)) == (0.1, 0.2, 0.3, 0.4)
        return result

    return run


def _gray(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L"), dtype=np.uint8)


# --- resampled / JPEG grain -------------------------------------------------------------------


def _resampled_noise_page() -> tuple[np.ndarray, Image.Image]:
    w, h = 640, 480
    page = np.full((h, w), 200.0, dtype=np.float32)
    for i in range(12):
        x = 60 + 40 * i
        page[150:190, x : x + 5] = 20.0
        page[300:340, x + 10 : x + 15] = 20.0
    rng = np.random.default_rng(7)
    # Grain generated at quarter resolution and upsampled: adjacent pixels are strongly correlated.
    low = rng.normal(0.0, 30.0, size=(h // 4, w // 4)).astype(np.float32)
    noise = np.asarray(Image.fromarray(low).resize((w, h), Image.Resampling.BICUBIC), dtype=np.float32)
    gray = np.clip(page + noise, 0, 255).astype(np.uint8)
    buf = BytesIO()
    Image.fromarray(gray).convert("RGB").save(buf, format="JPEG", quality=80)
    return page, Image.open(BytesIO(buf.getvalue())).convert("RGB")


def test_resampled_jpeg_grain_is_measured_and_median_filtered(pil_mode) -> None:
    page, img = _resampled_noise_page()
    src = _gray(img)
    assert preprocess._pil_grain_sigma(src) > preprocess._PIL_GRAIN_SIGMA_NOISY
    assert preprocess._measure_pil_scan(src).is_noisy

    result = pil_mode(img)
    assert "denoised_median_pil" in result.steps
    out = _gray(result.ocr_image)
    # Stroke cores survive the 3x3 median.
    for i in range(12):
        x = 60 + 40 * i
        assert float(out[152:188, x + 1 : x + 4].mean()) < 90.0
    assert float(out[page > 128].mean()) > 150.0


def test_resampled_grain_respects_denoise_option(pil_mode) -> None:
    _, img = _resampled_noise_page()
    result = pil_mode(img, denoise=False)
    assert "denoised_median_pil" not in result.steps
    assert "unfiltered_by_request_pil" in result.steps
    assert np.array_equal(_gray(result.ocr_image), _gray(img))


# --- directional shadows ----------------------------------------------------------------------


def _shadowed_page(side: str) -> tuple[np.ndarray, Image.Image]:
    w, h = 640, 480
    page = np.full((h, w), 240.0, dtype=np.float32)
    for row in (80, 160, 240, 320, 400):
        for i in range(14):
            x = 40 + 42 * i
            page[row : row + 30, x : x + 4] = 20.0
            page[row : row + 4, x : x + 18] = 20.0
    ramp = np.linspace(0.5, 1.0, w, dtype=np.float32)
    if side == "right":
        ramp = ramp[::-1]
    shaded = np.clip(np.rint(page * ramp[None, :]), 0, 255).astype(np.uint8)
    return page, Image.fromarray(shaded).convert("RGB")


@pytest.mark.parametrize("side", ["left", "right"])
def test_directional_shadow_is_normalized_per_column(pil_mode, side: str) -> None:
    page, img = _shadowed_page(side)
    result = pil_mode(img)
    assert "shadow_columns_normalized_pil" in result.steps
    out = _gray(result.ocr_image).astype(np.int16)
    ink = page < 128
    col_paper = np.percentile(out, 80, axis=0)
    assert float(col_paper.max() - col_paper.min()) <= 6.0
    assert int(np.max(np.abs(out[~ink] - 240))) <= 2
    # Ink inside the shadow is restored to its own level, not stretched or thinned.
    assert int(np.max(np.abs(out[ink] - 20))) <= 4


def test_directional_shadow_respects_reduce_shadows_option(pil_mode) -> None:
    _, img = _shadowed_page("left")
    result = pil_mode(img, reduce_shadows=False)
    assert "shadow_columns_normalized_pil" not in result.steps
    assert np.array_equal(_gray(result.ocr_image), _gray(img))


# --- fold creases -----------------------------------------------------------------------------


def _creased_page() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    w, h = 900, 400
    page = np.full((h, w), 245, dtype=np.uint8)
    for i in range(25):
        x = 300 + 12 * i
        page[180:210, x : x + 4] = 25
    xs = np.arange(w)
    ys = np.floor(170.0 + 0.05 * xs + 0.5).astype(np.int64)
    creased = page.copy()
    for dy in (0, 1):
        creased[ys + dy, xs] = np.minimum(creased[ys + dy, xs], 195)
    return page, creased, ys


def test_fold_crease_is_suppressed_only_where_it_touches_ink(pil_mode) -> None:
    page, creased, ys = _creased_page()
    result = pil_mode(Image.fromarray(creased).convert("RGB"))
    assert "fold_creases_suppressed_pil:1" in result.steps
    out = _gray(result.ocr_image)

    # Darker ink is never altered.
    ink = page < 128
    assert np.array_equal(out[ink], creased[ink])
    # Crease pixels between strokes of the affected run are returned to paper.
    for i in range(24):
        x = 300 + 12 * i + 8
        assert out[ys[x], x] == 245 and out[ys[x] + 1, x] == 245
    # Crease segments away from ink are left exactly as scanned.
    for x in list(range(0, 250, 7)) + list(range(650, 900, 7)):
        assert out[ys[x], x] == 195 and out[ys[x] + 1, x] == 195
    changed = np.nonzero(out != creased)
    assert changed[1].size > 0
    assert int(changed[1].min()) >= 290 and int(changed[1].max()) <= 610
    assert int(changed[0].min()) >= 170 and int(changed[0].max()) <= 220


def test_fold_crease_respects_denoise_option(pil_mode) -> None:
    _, creased, _ = _creased_page()
    result = pil_mode(Image.fromarray(creased).convert("RGB"), denoise=False)
    assert not any(s.startswith("fold_creases_suppressed_pil") for s in result.steps)
    assert np.array_equal(_gray(result.ocr_image), creased)


# --- clean sources preserved ------------------------------------------------------------------


def _ruled_clean_page() -> Image.Image:
    img = Image.new("L", (900, 400), 250)
    d = ImageDraw.Draw(img)
    for i in range(10):
        x = 100 + 40 * i
        d.rectangle([x, 100, x + 3, 129], fill=15)
    d.line([(40, 60), (840, 60)], fill=15, width=1)  # thin dark rule
    d.line([(100, 130), (520, 130)], fill=160, width=1)  # thin grey rule touching stroke feet
    d.rectangle([40, 200, 840, 201], fill=15)  # 2 px dark rule
    d.line([(860, 20), (860, 380)], fill=15, width=1)  # vertical rule
    d.line([(100, 300), (800, 320)], fill=160, width=1)  # sloped grey rule clear of ink
    for i in range(6):
        x = 150 + 60 * i
        d.rectangle([x, 250, x + 1, 251], fill=15)  # decimal-point sized marks
    return img.convert("RGB")


def test_ordinary_clean_thin_rules_are_preserved_byte_for_byte(pil_mode) -> None:
    img = _ruled_clean_page()
    result = pil_mode(img)
    assert "clean_high_contrast_preserved_pil" in result.steps
    assert result.ocr_image.tobytes() == img.convert("L").tobytes()


def test_sparse_high_contrast_page_is_preserved_byte_for_byte(pil_mode) -> None:
    img = Image.new("RGB", (1200, 900), (252, 252, 252))
    d = ImageDraw.Draw(img)
    d.text((80, 80), "Total Due $8,175.00", fill=(10, 10, 10))
    d.text((900, 820), "Page 1 of 1", fill=(10, 10, 10))
    d.rectangle([600, 450, 602, 452], fill=(10, 10, 10))
    assert preprocess._pil_grain_sigma(_gray(img)) < 1.0

    result = pil_mode(img)
    assert "clean_high_contrast_preserved_pil" in result.steps
    assert result.ocr_image.tobytes() == img.convert("L").tobytes()
