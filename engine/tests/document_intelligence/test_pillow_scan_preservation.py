"""Pillow/NumPy fallback (cv2 absent) must preserve clean scans and only filter measured problems.

Glyphs are drawn from tiny 1-pixel-stroke bitmaps so the tests are deterministic (no fonts, no
OCR backend) and sensitive to exactly the damage seen in production: a 3x3 median filter erases
single-pixel decimal points and thins "$" strokes, and percentile autocontrast on sparse pages
moves the black point onto the paper.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter, ImageOps

from workpaper_engine.document_intelligence import preprocess as prep_mod
from workpaper_engine.document_intelligence.preprocess import PreprocessOptions, preprocess_for_ocr

ENGINE_ROOT = Path(__file__).resolve().parents[2]

# 5x7 monospace bitmaps with 1-pixel strokes (narrow monetary glyphs).
_GLYPHS: dict[str, list[str]] = {
    "$": ["..#..", ".####", "#.#..", ".###.", "..#.#", "####.", "..#.."],
    "0": [".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."],
    "1": ["..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."],
    "2": [".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"],
    "5": ["#####", "#....", "####.", "....#", "....#", "#...#", ".###."],
    "7": ["#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."],
    ",": [".....", ".....", ".....", ".....", ".....", "..#..", ".#..."],
    ".": [".....", ".....", ".....", ".....", ".....", ".....", "..#.."],
}
_ADVANCE = 6


def _draw_amount(arr: np.ndarray, x: int, y: int, text: str, ink: int) -> list[tuple[int, int]]:
    """Stamp text into arr; return the (row, col) of every decimal-point pixel."""
    points: list[tuple[int, int]] = []
    for i, ch in enumerate(text):
        rows = _GLYPHS[ch]
        for dy, row in enumerate(rows):
            for dx, cell in enumerate(row):
                if cell == "#":
                    arr[y + dy, x + i * _ADVANCE + dx] = ink
                    if ch == ".":
                        points.append((y + dy, x + i * _ADVANCE + dx))
    return points


def _page(paper: int, ink: int, amounts: list[tuple[int, int, str]], size=(600, 400)):
    w, h = size
    arr = np.full((h, w), paper, dtype=np.uint8)
    points: list[tuple[int, int]] = []
    for x, y, text in amounts:
        points += _draw_amount(arr, x, y, text, ink)
    return arr, points


_SPARSE_AMOUNTS = [(420, 60, "$1,250.07"), (420, 180, "$75.10"), (420, 300, "$2,005.25")]


@pytest.fixture(autouse=True)
def _cv2_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prep_mod, "cv2", None)


def _run(arr: np.ndarray, **opts) -> prep_mod.PreprocessResult:
    return preprocess_for_ocr(Image.fromarray(arr, mode="L"), PreprocessOptions(**opts))


def test_clean_sparse_monetary_glyphs_reach_ocr_byte_for_byte() -> None:
    arr, points = _page(252, 12, _SPARSE_AMOUNTS)
    # Fixture sanity: the legacy unconditional filters really do damage these glyphs.
    legacy = ImageOps.autocontrast(Image.fromarray(arr, mode="L"), cutoff=1).filter(ImageFilter.MedianFilter(3))
    legacy_arr = np.asarray(legacy)
    assert all(legacy_arr[r, c] > 128 for r, c in points), "median filter should erase 1px decimal points"

    res = _run(arr)  # defaults request enhance_contrast=True and denoise=True
    out = np.asarray(res.ocr_image.convert("L"))
    assert res.ocr_image.mode == "L"
    assert out.tobytes() == arr.tobytes()
    assert all(out[r, c] == 12 for r, c in points)
    assert "clean_high_contrast_preserved_pil" in res.steps
    assert "denoised_median_pil" not in res.steps
    assert not any(s.startswith("contrast_") for s in res.steps)
    assert res.inverted_detected is False


def test_clean_tight_amount_crop_is_preserved() -> None:
    arr, points = _page(250, 20, [(2, 2, "$1,250.07")], size=(9 * _ADVANCE + 4, 11))
    res = _run(arr)
    assert np.asarray(res.ocr_image).tobytes() == arr.tobytes()
    assert points and all(np.asarray(res.ocr_image)[r, c] == 20 for r, c in points)


def test_clean_rgb_scan_uses_plain_grayscale_bytes() -> None:
    arr, _ = _page(252, 12, _SPARSE_AMOUNTS)
    rgb = Image.fromarray(np.stack([arr] * 3, axis=-1), mode="RGB")
    res = preprocess_for_ocr(rgb, PreprocessOptions())
    assert res.display_image.mode == "RGB"
    assert np.asarray(res.ocr_image).tobytes() == np.asarray(rgb.convert("L")).tobytes()


def test_blank_bright_page_is_not_stretched_into_static() -> None:
    rng = np.random.default_rng(7)
    arr = (250 + rng.integers(-2, 3, size=(400, 600))).astype(np.uint8)
    legacy = np.asarray(ImageOps.autocontrast(Image.fromarray(arr, mode="L"), cutoff=1))
    assert float(np.std(legacy)) > 40.0, "legacy autocontrast amplifies paper grain"

    res = _run(arr)
    out = np.asarray(res.ocr_image)
    assert out.tobytes() == arr.tobytes()
    assert "blank_page_preserved_pil" in res.steps


def test_perfectly_uniform_blank_page_is_safe() -> None:
    arr = np.full((300, 300), 255, dtype=np.uint8)
    res = _run(arr)
    assert np.asarray(res.ocr_image).tobytes() == arr.tobytes()
    assert "blank_page_preserved_pil" in res.steps


def test_inverted_clean_page_is_flipped_once_and_otherwise_untouched() -> None:
    arr, points = _page(5, 245, _SPARSE_AMOUNTS)
    res = _run(arr)
    out = np.asarray(res.ocr_image)
    assert res.inverted_detected is True
    assert "inverted_polarity_flipped_pil" in res.steps
    assert out.tobytes() == (255 - arr).tobytes()
    assert all(out[r, c] == 10 for r, c in points)


def test_inversion_disabled_is_respected() -> None:
    arr, _ = _page(5, 245, _SPARSE_AMOUNTS)
    res = _run(arr, handle_inverted=False)
    assert res.inverted_detected is False
    assert "inverted_polarity_flipped_pil" not in res.steps
    assert np.asarray(res.ocr_image).tobytes() == arr.tobytes()


def test_low_contrast_page_is_recovered_without_moving_glyphs() -> None:
    arr, points = _page(200, 150, _SPARSE_AMOUNTS)
    res = _run(arr)
    out = np.asarray(res.ocr_image)
    assert "contrast_measured_stretch_pil" in res.steps
    assert "denoised_median_pil" not in res.steps
    ink_mask = arr == 150
    assert int(out[~ink_mask].min()) == 255
    assert int(out[ink_mask].max()) == 0
    # Pointwise only: the set of ink pixels (including 1px decimal points) is unchanged.
    assert np.array_equal(out < 128, ink_mask)
    assert all(out[r, c] == 0 for r, c in points)


def test_low_contrast_inverted_page_is_flipped_then_recovered() -> None:
    arr, points = _page(60, 110, _SPARSE_AMOUNTS)
    res = _run(arr)
    out = np.asarray(res.ocr_image)
    assert res.inverted_detected is True
    assert "contrast_measured_stretch_pil" in res.steps
    assert np.array_equal(out < 128, arr == 110)
    assert all(out[r, c] == 0 for r, c in points)


def test_low_contrast_left_alone_when_enhancement_not_requested() -> None:
    arr, _ = _page(200, 150, _SPARSE_AMOUNTS)
    res = _run(arr, enhance_contrast=False)
    assert np.asarray(res.ocr_image).tobytes() == arr.tobytes()
    assert not any(s.startswith("contrast_") for s in res.steps)


def test_measured_speckle_noise_is_denoised_only_when_requested() -> None:
    arr, _ = _page(250, 15, _SPARSE_AMOUNTS)
    rng = np.random.default_rng(11)
    pepper = rng.random(arr.shape) < 0.004
    noisy = arr.copy()
    noisy[pepper] = 20

    res = _run(noisy)
    out = np.asarray(res.ocr_image)
    assert "denoised_median_pil" in res.steps
    assert int(np.count_nonzero(out < 128)) < int(np.count_nonzero(noisy < 128)) * 0.2

    res_off = _run(noisy, denoise=False)
    assert np.asarray(res_off.ocr_image).tobytes() == noisy.tobytes()
    assert "denoised_median_pil" not in res_off.steps


def test_opencv_physically_absent_subprocess_preserves_clean_scan() -> None:
    arr, _ = _page(252, 12, _SPARSE_AMOUNTS)
    runner = r"""
import importlib.abc
import os
import sys

os.environ.pop("LEDGERPDF_NO_OPENCV", None)
for k in list(sys.modules):
    if k == "cv2" or k.startswith("cv2."):
        del sys.modules[k]

class _BlockCv2(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "cv2" or fullname.startswith("cv2.") or "opencv" in fullname:
            raise ModuleNotFoundError(fullname)
        return None

sys.meta_path.insert(0, _BlockCv2())

from PIL import Image
from workpaper_engine.document_intelligence import preprocess as p

assert p.cv2 is None
res = p.preprocess_for_ocr(Image.open(sys.argv[1]), p.PreprocessOptions())
res.ocr_image.save(sys.argv[2], format="PNG")
print("|".join(res.steps))
"""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.png"
        dst = Path(td) / "out.png"
        Image.fromarray(arr, mode="L").save(src, format="PNG")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ENGINE_ROOT)
        env.pop("LEDGERPDF_NO_OPENCV", None)
        proc = subprocess.run(
            [sys.executable, "-c", runner, str(src), str(dst)],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        assert "clean_high_contrast_preserved_pil" in proc.stdout
        with Image.open(dst) as im:
            assert np.asarray(im.convert("L")).tobytes() == arr.tobytes()
