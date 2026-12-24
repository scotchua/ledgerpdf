"""Common post-edit verification checks for every native PDF editing operation.

Enforces before anything is accepted or written:
- Every other page is unchanged in content-stream bytes and rendered picture.
- Edited text reads back accurately via PDFium (and Poppler `pdftotext` when available).
- Edited regions contain visible ink (never silently invisible/clipped) and target
  paragraphs were actually visible before editing (never uncovering hidden text).
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Name, Stream
import pypdfium2 as pdfium

from .models import NativeEditRefusal, Rect

_WS_RE = re.compile(r"\s+")


def _normalize_ws(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")).strip()


def _page_raw_stream_digest(page_obj: pikepdf.Dictionary) -> str:
    contents = page_obj.get(Name("/Contents"))
    h = sha256()
    if contents is None:
        return h.hexdigest()
    streams = list(contents) if isinstance(contents, Array) else [contents]
    for s in streams:
        if isinstance(s, Stream):
            raw = s.read_bytes()
            h.update(len(raw).to_bytes(8, "big"))
            h.update(raw)
    return h.hexdigest()


def verify_other_pages_unchanged(
    before_bytes: bytes,
    after_bytes: bytes,
    edited_page_index: int,
    *,
    scale: float = 1.0,
) -> None:
    """Verify every page other than `edited_page_index` kept identical streams and pixels.

    A single edit asks this twice about the same two documents: once inside the
    edit and once for the whole request. The answer depends only on the inputs,
    so the pair that passed last is not compared again.
    """
    global _last_unchanged
    asked = (sha256(before_bytes).digest(), sha256(after_bytes).digest(), edited_page_index, scale)
    if asked == _last_unchanged:
        return
    _compare_other_pages(before_bytes, after_bytes, edited_page_index, scale)
    _last_unchanged = asked


# Digests of the last pair that passed, never the documents and never a failure.
_last_unchanged: tuple[bytes, bytes, int, float] | None = None


def _compare_other_pages(before_bytes: bytes, after_bytes: bytes, edited_page_index: int, scale: float) -> None:
    with pikepdf.open(BytesIO(before_bytes)) as pb, pikepdf.open(BytesIO(after_bytes)) as pa:
        if len(pb.pages) != len(pa.pages):
            raise NativeEditRefusal(
                "UNAUTHORIZED_OTHER_PAGE_CHANGE",
                "Page count changed unexpectedly during edit.",
            )
        if len(pb.pages) <= 1:
            return
        for idx in range(len(pb.pages)):
            if idx == edited_page_index:
                continue
            if _page_raw_stream_digest(pb.pages[idx].obj) != _page_raw_stream_digest(pa.pages[idx].obj):
                raise NativeEditRefusal(
                    "UNAUTHORIZED_OTHER_PAGE_CHANGE",
                    f"Page {idx + 1} content stream changed while editing page {edited_page_index + 1}.",
                )
    with pdfium.PdfDocument(before_bytes) as db, pdfium.PdfDocument(after_bytes) as da:
        for idx in range(len(db)):
            if idx == edited_page_index:
                continue
            ib = np.asarray(db[idx].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
            ia = np.asarray(da[idx].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
            if ib.shape != ia.shape or not np.array_equal(ib, ia):
                raise NativeEditRefusal(
                    "UNAUTHORIZED_OTHER_PAGE_CHANGE",
                    f"Page {idx + 1} rendered differently while editing page {edited_page_index + 1}.",
                )


def _rect_to_px_bounds(rect: Rect, display_w: float, display_h: float, w_px: int, h_px: int, pad_pt: float = 2.0) -> tuple[int, int, int, int]:
    sx = w_px / max(1.0, display_w)
    sy = h_px / max(1.0, display_h)
    x0 = max(0, int(math.floor((rect.left - pad_pt) * sx)))
    y0 = max(0, int(math.floor((rect.top - pad_pt) * sy)))
    x1 = min(w_px, int(math.ceil((rect.right + pad_pt) * sx)))
    y1 = min(h_px, int(math.ceil((rect.bottom + pad_pt) * sy)))
    return x0, y0, x1, y1


def _count_contrasting_pixels(arr: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> int:
    if x1 <= x0 or y1 <= y0:
        return 0
    crop = arr[y0:y1, x0:x1]
    if crop.size == 0:
        return 0
    # Background estimated from region median so colored boxes still measure real ink contrast
    bg = np.median(crop.reshape(-1, 3), axis=0)
    dist = np.abs(crop - bg).max(axis=2)
    return int((dist > 18).sum())


def verify_paragraph_visible_before_edit(
    before_bytes: bytes,
    page_index: int,
    rect: Rect,
    display_w: float,
    display_h: float,
    *,
    scale: float = 2.0,
) -> None:
    """Refuse editing a paragraph that has zero visible contrasting ink before the edit (e.g. white-boxed)."""
    with pdfium.PdfDocument(before_bytes) as doc:
        arr = np.asarray(doc[page_index].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
    h_px, w_px, _ = arr.shape
    x0, y0, x1, y1 = _rect_to_px_bounds(rect, display_w, display_h, w_px, h_px, pad_pt=1.0)
    if _count_contrasting_pixels(arr, x0, y0, x1, y1) == 0:
        raise NativeEditRefusal(
            "PARAGRAPH_OCCLUDED",
            "Target text appears covered or invisible on the page and cannot be edited safely.",
        )


def verify_region_has_ink(
    pdf_bytes: bytes,
    page_index: int,
    rects: list[Rect],
    display_w: float,
    display_h: float,
    *,
    scale: float = 2.0,
    code: str = "TEXT_NOT_VISIBLE",
    message: str = "The edited text or object is not visible on the saved page.",
) -> None:
    """Verify every expected non-empty box shows contrasting ink on the rendered page."""
    if not rects:
        return
    with pdfium.PdfDocument(pdf_bytes) as doc:
        arr = np.asarray(doc[page_index].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
    h_px, w_px, _ = arr.shape
    for rect in rects:
        if rect.width < 1.0 or rect.height < 1.0:
            continue
        x0, y0, x1, y1 = _rect_to_px_bounds(rect, display_w, display_h, w_px, h_px, pad_pt=2.0)
        if _count_contrasting_pixels(arr, x0, y0, x1, y1) == 0:
            raise NativeEditRefusal(code, message, {"rect": rect.to_list()})


def _pdfium_page_text(pdf_bytes: bytes, page_index: int) -> str:
    with pdfium.PdfDocument(pdf_bytes) as doc:
        tp = doc[page_index].get_textpage()
        try:
            return tp.get_text_range()
        finally:
            tp.close()


def _poppler_page_text(pdf_bytes: bytes, page_index: int) -> str | None:
    if not shutil.which("pdftotext"):
        return None
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(pdf_bytes)
        tmp_path = Path(tf.name)
    try:
        res = subprocess.run(
            ["pdftotext", "-f", str(page_index + 1), "-l", str(page_index + 1), "-enc", "UTF-8", "-raw", str(tmp_path), "-"],
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        return res.stdout if res.returncode == 0 else None
    finally:
        tmp_path.unlink(missing_ok=True)


def _token_pattern(tok: str) -> str:
    if len(tok) <= 1:
        return re.escape(tok)
    pieces: list[str] = []
    for i, ch in enumerate(tok):
        pieces.append(re.escape(ch))
        if i < len(tok) - 1:
            pieces.append(r"(?:\s+)?" if ch == "-" else r"(?:-\s+)?")
    return "".join(pieces)


def _matches_expected_text(want: str, got: str) -> bool:
    if want in got:
        return True
    tokens = [tok for tok in want.split(" ") if tok]
    if not tokens:
        return True
    # Preserve required whitespace between words (e.g. reject "Helloworld" for "Hello world")
    # while permitting mid-word soft hyphen breaks ("foo- bar") created by line wrapping.
    pat = re.compile(r"\s+".join(_token_pattern(tok) for tok in tokens))
    return pat.search(got) is not None


def verify_text_present_dual_readers(
    pdf_bytes: bytes,
    page_index: int,
    expected_text: str,
) -> None:
    """Verify `expected_text` reads back accurately in PDFium (and Poppler when installed)."""
    want = _normalize_ws(expected_text)
    if not want:
        return
    got_pdfium = _normalize_ws(_pdfium_page_text(pdf_bytes, page_index))
    if not _matches_expected_text(want, got_pdfium):
        raise NativeEditRefusal(
            "TEXT_VERIFICATION_FAILED",
            f"Saved page text did not match the requested text in PDFium (expected: {want[:80]!r}).",
        )
    got_poppler_raw = _poppler_page_text(pdf_bytes, page_index)
    if got_poppler_raw is not None:
        got_poppler = _normalize_ws(got_poppler_raw)
        if not _matches_expected_text(want, got_poppler):
            raise NativeEditRefusal(
                "TEXT_VERIFICATION_FAILED",
                f"Saved page text did not match the requested text in Poppler (expected: {want[:80]!r}).",
            )


def verify_edit_result(
    before_bytes: bytes,
    after_bytes: bytes,
    page_index: int,
    display_w: float,
    display_h: float,
    *,
    expected_text: str | None = None,
    require_ink_rects: list[Rect] | None = None,
    check_other_pages: bool = True,
) -> None:
    """Run common post-edit checks before accepting any edit result."""
    if check_other_pages:
        verify_other_pages_unchanged(before_bytes, after_bytes, page_index)
    if expected_text and expected_text.strip():
        verify_text_present_dual_readers(after_bytes, page_index, expected_text)
    if require_ink_rects:
        verify_region_has_ink(after_bytes, page_index, require_ink_rects, display_w, display_h)
