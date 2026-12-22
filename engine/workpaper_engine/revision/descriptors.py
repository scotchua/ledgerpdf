"""Versioned, bounded whole-document page descriptors and local content-addressed cache."""

from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image
import pypdfium2 as pdfium

from ..geometry import PageGeom
from ..pdf_snapshot import read_pdf_snapshot
from . import DESCRIPTOR_SCHEMA_VERSION

_WORD_RE = re.compile(r"[a-z0-9]+(?:[.,'/-][a-z0-9]+)*", re.I)
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "page", "of", "in", "on", "to", "at", "by", "or", "as", "is", "an", "a",
})
_AMOUNT_RE = re.compile(r"(?<![A-Za-z\d])(?<!\d\.)(?:\$\s*)?(?:\(\s*)?-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?(?:\s*\))?(?!\d)(?!\.\d)")
_MAX_NORM_TEXT_CHARS = 8_000
_MAX_WORDS_BAG = 256
_MAX_SHINGLES = 128
_VISUAL_THUMB_SIDE = 160


class RevisionInputError(ValueError):
    """Structured refusal for encrypted, malformed, changed, or cancelled inputs."""

    def __init__(self, code: str, message: str):
        super().__init__(f"REVISION_{code}: {message}")
        self.code = code


@dataclass
class PageDescriptor:
    schemaVersion: int
    pageIndex: int
    pageNumber: int
    pageLabel: str
    mediaBox: list[float]
    cropBox: list[float]
    effectiveCropBox: list[float]
    rotate: int
    userUnit: float
    displaySizePt: list[float]
    hasNativeText: bool
    isBlank: bool
    isScanLike: bool
    textTruncated: bool
    textSha256: str
    normText: str
    wordCount: int
    headingAnchors: list[str]
    headerFooterLines: list[str]
    tableShape: dict[str, int]
    spatialZones: list[int]
    simhash64: str
    shingles: list[str]
    topTokens: list[str]
    visualHashesByQuarter: dict[str, str]
    annotCount: int
    formFieldCount: int
    hasInvisibleText: bool
    confidenceLimitations: list[str] = field(default_factory=list)
    contentSignature: str = ""
    imageStreamSha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PageDescriptor":
        return cls(**raw)


class BoundedDescriptorCache:
    """In-memory, content-addressed, size- and entry-bounded LRU cache.

    Never stores or logs document text on eviction or stats reporting.
    """

    def __init__(self, *, max_entries: int = 16, max_bytes: int = 64 * 1024 * 1024):
        self._max_entries = max(1, max_entries)
        self._max_bytes = max(1024, max_bytes)
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[str, str], tuple[int, dict[str, Any]]] = OrderedDict()
        self._total_bytes = 0
        self.hits = 0
        self.misses = 0

    def get(self, content_sha256: str, settings_hash: str) -> dict[str, Any] | None:
        key = (content_sha256, settings_hash)
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                self.misses += 1
                return None
            self.hits += 1
            self._items.move_to_end(key)
            return entry[1]

    def put(self, content_sha256: str, settings_hash: str, payload: dict[str, Any]) -> None:
        raw_size = len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        if raw_size > self._max_bytes:
            return
        key = (content_sha256, settings_hash)
        with self._lock:
            if key in self._items:
                old_size, _ = self._items.pop(key)
                self._total_bytes -= old_size
            while self._items and (len(self._items) >= self._max_entries or self._total_bytes + raw_size > self._max_bytes):
                _, (ev_size, _) = self._items.popitem(last=False)
                self._total_bytes -= ev_size
            self._items[key] = (raw_size, payload)
            self._total_bytes += raw_size

    def revoke(self, content_sha256: str) -> int:
        removed = 0
        with self._lock:
            for k in [k for k in self._items if k[0] == content_sha256]:
                sz, _ = self._items.pop(k)
                self._total_bytes -= sz
                removed += 1
        return removed

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._total_bytes = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._items),
                "bytes": self._total_bytes,
                "maxEntries": self._max_entries,
                "maxBytes": self._max_bytes,
                "hits": self.hits,
                "misses": self.misses,
            }


def _int_to_roman(n: int) -> str:
    vals = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"),
            (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"),
            (5, "V"), (4, "IV"), (1, "I")]
    out: list[str] = []
    for v, sym in vals:
        while n >= v:
            out.append(sym)
            n -= v
    return "".join(out) or str(n)


def _int_to_alpha(n: int) -> str:
    if n <= 0:
        return ""
    ch = chr(ord("A") + ((n - 1) % 26))
    return ch * (((n - 1) // 26) + 1)


def extract_page_labels(pdf: pikepdf.Pdf) -> list[str]:
    count = len(pdf.pages)
    default = [str(i + 1) for i in range(count)]
    pl = pdf.Root.get("/PageLabels")
    if not isinstance(pl, Dictionary):
        return default
    nums = pl.get("/Nums")
    if not isinstance(nums, Array) or len(nums) < 2:
        return default
    ranges: list[tuple[int, dict[str, Any]]] = []
    for i in range(0, len(nums) - 1, 2):
        try:
            start = int(nums[i])
            spec = nums[i + 1]
            if isinstance(spec, Dictionary):
                ranges.append((start, {
                    "S": str(spec.get("/S", "")) if "/S" in spec else "",
                    "P": str(spec.get("/P", "")) if "/P" in spec else "",
                    "St": int(spec.get("/St", 1)) if "/St" in spec else 1,
                }))
        except (TypeError, ValueError):
            continue
    if not ranges:
        return default
    ranges.sort(key=lambda item: item[0])
    labels: list[str] = []
    ri = 0
    for p_idx in range(count):
        while ri + 1 < len(ranges) and ranges[ri + 1][0] <= p_idx:
            ri += 1
        start, spec = ranges[ri]
        if p_idx < start:
            labels.append(str(p_idx + 1))
            continue
        num = spec["St"] + (p_idx - start)
        style = spec["S"]
        if style == "/D":
            body = str(num)
        elif style == "/R":
            body = _int_to_roman(num)
        elif style == "/r":
            body = _int_to_roman(num).lower()
        elif style == "/A":
            body = _int_to_alpha(num)
        elif style == "/a":
            body = _int_to_alpha(num).lower()
        else:
            body = ""
        labels.append(f"{spec['P']}{body}" or str(p_idx + 1))
    return labels


def _inherited(page_obj: Any, key: str) -> Any:
    seen: set[tuple[int, int]] = set()
    cur = page_obj
    for _ in range(32):
        og = cur.objgen
        if og in seen:
            break
        seen.add(og)
        val = cur.get(key)
        if val is not None:
            return val
        cur = cur.get("/Parent")
        if cur is None:
            return None
    raise RevisionInputError("INVALID_PAGE_TREE", "Page tree has a cycle or exceeds depth limit.")


def _page_geometry(page_obj: Any) -> tuple[list[float], list[float], list[float], int, float, list[float]]:
    raw_media = _inherited(page_obj, "/MediaBox")
    if raw_media is None or len(raw_media) != 4:
        media = [0.0, 0.0, 612.0, 792.0]
    else:
        media = [float(x) for x in raw_media]
    raw_crop = _inherited(page_obj, "/CropBox")
    crop = [float(x) for x in raw_crop] if raw_crop is not None and len(raw_crop) == 4 else list(media)
    eff = [
        max(media[0], crop[0]),
        max(media[1], crop[1]),
        min(media[2], crop[2]),
        min(media[3], crop[3]),
    ]
    if eff[2] <= eff[0] or eff[3] <= eff[1]:
        eff = list(media)
    raw_rot = _inherited(page_obj, "/Rotate")
    rotate = (int(raw_rot) if raw_rot is not None else 0) % 360
    user_unit = float(page_obj.get("/UserUnit", 1.0) or 1.0)
    if not math.isfinite(user_unit) or user_unit <= 0:
        user_unit = 1.0
    geom = PageGeom(crop=tuple(eff), rotate=rotate)
    disp = [round(geom.display_size[0] * user_unit, 2), round(geom.display_size[1] * user_unit, 2)]
    return media, crop, eff, rotate, user_unit, disp


def _simhash64(tokens: list[str]) -> str:
    if not tokens:
        return "0" * 16
    acc = [0] * 64
    counts = Counter(tokens)
    for tok, w in counts.items():
        h = int.from_bytes(sha256(tok.encode("utf-8")).digest()[:8], "big")
        for bit in range(64):
            if (h >> bit) & 1:
                acc[bit] += w
            else:
                acc[bit] -= w
    out = 0
    for bit in range(64):
        if acc[bit] >= 0:
            out |= 1 << bit
    return f"{out:016x}"


def _dhash64(img: Image.Image) -> str:
    # 256-bit BOX-averaged difference hash preserves thin scan text lines
    # across 600->17 downsampling (64 hex chars).
    gray = img.convert("L").resize((17, 16), Image.Resampling.BOX)
    arr = np.asarray(gray, dtype=np.int16)
    diff = arr[:, 1:] > arr[:, :-1]
    val = 0
    for bit, b in enumerate(diff.flatten()):
        if b:
            val |= 1 << bit
    return f"{val:064x}"


def _visual_hashes_all_quarters(img: Image.Image) -> dict[str, str]:
    # Compute orientation-normalized dHash at all four 90-degree rotations
    # so any pair among the 16 source x binder quarter-turn combos matches.
    out: dict[str, str] = {}
    for q in (0, 90, 180, 270):
        rotated = img if q == 0 else img.rotate(-q, expand=True)
        out[str(q)] = _dhash64(rotated)
    return out


def _detect_invisible_text(page_obj: Any) -> bool:
    try:
        raw = page_obj.get("/Contents")
        if raw is None:
            return False
        if isinstance(raw, Array):
            chunks = [bytes(s.read_bytes()) for s in raw[:4]]
            blob = b"\n".join(chunks)
        else:
            blob = bytes(raw.read_bytes())
        return bool(re.search(rb"\b3\s+Tr\b", blob))
    except Exception:
        return False


def _has_image_xobjects(page_obj: Any) -> bool:
    res = page_obj.get("/Resources")
    if not isinstance(res, Dictionary):
        return False
    xo = res.get("/XObject")
    if not isinstance(xo, Dictionary):
        return False
    for obj in xo.values():
        if hasattr(obj, "get") and obj.get("/Subtype") == Name("/Image"):
            return True
    return False


_MAX_IMAGE_STREAM_HASH_BYTES = 2 * 1024 * 1024


def _image_stream_sha256(page_obj: Any) -> str:
    """Hash raw encoded bytes of image XObjects on an image-only page (rotation-invariant)."""
    res = page_obj.get("/Resources")
    if not isinstance(res, Dictionary):
        return ""
    xo = res.get("/XObject")
    if not isinstance(xo, Dictionary):
        return ""
    digests: list[str] = []
    for obj in xo.values():
        if not (hasattr(obj, "get") and obj.get("/Subtype") == Name("/Image")):
            continue
        try:
            raw = bytes(obj.read_raw_bytes())
        except Exception:
            try:
                raw = bytes(obj.read_bytes())
            except Exception:
                continue
        if len(raw) > _MAX_IMAGE_STREAM_HASH_BYTES:
            h = sha256(raw[:_MAX_IMAGE_STREAM_HASH_BYTES]).hexdigest()
        else:
            h = sha256(raw).hexdigest()
        digests.append(f"{len(raw)}:{h}")
    if not digests:
        return ""
    digests.sort()
    return sha256("|".join(digests).encode("ascii")).hexdigest()


def _extract_tokens_and_shingles(norm_text: str) -> tuple[list[str], list[str], int]:
    words = [w.lower() for w in _WORD_RE.findall(norm_text)]
    filtered = [w for w in words if len(w) >= 2 and w not in _STOPWORDS]
    counts = Counter(filtered)
    top_tokens = [tok for tok, _ in counts.most_common(_MAX_WORDS_BAG)]
    shingles: list[str] = []
    seen: set[str] = set()
    for i in range(0, max(0, len(filtered) - 2)):
        sh = " ".join(filtered[i:i + 3])
        if sh not in seen:
            seen.add(sh)
            shingles.append(sha256(sh.encode("utf-8")).hexdigest()[:12])
            if len(shingles) >= _MAX_SHINGLES:
                break
    return top_tokens, shingles, len(words)


def _table_shape(lines: list[str]) -> dict[str, int]:
    amount_lines = 0
    total_amounts = 0
    max_cols = 0
    for ln in lines:
        amts = [m for m in _AMOUNT_RE.findall(ln) if any(ch.isdigit() for ch in m)]
        if len(amts) >= 2 or (len(amts) == 1 and re.search(r"[A-Za-z]{3,}", ln)):
            amount_lines += 1
            total_amounts += len(amts)
            max_cols = max(max_cols, len(amts))
    return {"amountRows": amount_lines, "amountCells": total_amounts, "maxAmountCols": max_cols}


def index_document(
    path: str | Path,
    *,
    expected_sha256: str | None = None,
    cache: BoundedDescriptorCache | None = None,
    fast_mode: bool = False,
    render_visual: bool = True,
    max_pages: int = 10_000,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Build versioned, bounded page descriptors for an entire PDF document."""
    t0 = time.perf_counter()
    p_str = str(path)
    try:
        data, digest = read_pdf_snapshot(p_str, operation="Revision document indexing")
    except (OSError, ValueError) as exc:
        raise RevisionInputError("UNREADABLE_PDF", f"Could not read PDF: {type(exc).__name__}") from None

    if expected_sha256 is not None and expected_sha256.lower() != digest:
        raise RevisionInputError("SOURCE_CHANGED", "Source PDF changed since it was selected.")

    settings_hash = sha256(
        json.dumps({"v": DESCRIPTOR_SCHEMA_VERSION, "fast": fast_mode, "visual": render_visual and not fast_mode}).encode()
    ).hexdigest()[:16]

    if cache is not None:
        cached = cache.get(digest, settings_hash)
        if cached is not None:
            return {**cached, "cacheHit": True, "indexElapsedMs": round((time.perf_counter() - t0) * 1000, 2)}

    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except pikepdf.PasswordError:
        raise RevisionInputError("ENCRYPTED_PDF", "Encrypted PDFs require a decrypted saved copy.") from None
    except pikepdf.PdfError as exc:
        raise RevisionInputError("MALFORMED_PDF", f"Malformed PDF structure: {exc}") from None

    descriptors: list[PageDescriptor] = []
    render_count = 0
    raw_lines_all: list[list[str]] = []

    with pdf:
        if pdf.is_encrypted:
            raise RevisionInputError("ENCRYPTED_PDF", "Encrypted PDFs require a decrypted saved copy.")
        page_count = len(pdf.pages)
        if page_count > max_pages:
            raise RevisionInputError("TOO_MANY_PAGES", f"Document has {page_count} pages (limit {max_pages}).")
        labels = extract_page_labels(pdf)

        doc = None
        if not fast_mode:
            try:
                doc = pdfium.PdfDocument(data)
            except pdfium.PdfiumError as exc:
                raise RevisionInputError("MALFORMED_PDF", f"PDFium could not open PDF: {exc}") from None

        try:
            for p_idx in range(page_count):
                if cancel_check and cancel_check():
                    raise RevisionInputError("CANCELLED", "Indexing cancelled by caller.")
                page_obj = pdf.pages[p_idx].obj
                media, crop, eff, rotate, user_unit, disp = _page_geometry(page_obj)
                annots = page_obj.get("/Annots")
                annot_count = 0
                form_count = 0
                if isinstance(annots, Array):
                    annot_count = len(annots)
                    for a in annots:
                        if isinstance(a, Dictionary) and a.get("/Subtype") == Name("/Widget"):
                            form_count += 1
                has_img = _has_image_xobjects(page_obj)
                has_inv = _detect_invisible_text(page_obj)
                limitations: list[str] = []

                norm_text = ""
                text_lines: list[str] = []
                text_truncated = False
                visual_hashes: dict[str, str] = {}
                is_blank = False
                spatial_zones = [0] * 16

                if fast_mode:
                    # Lightweight structural descriptor (for 10,000-page scale)
                    raw_c = page_obj.get("/Contents")
                    raw_len = 0
                    if raw_c is not None:
                        try:
                            if isinstance(raw_c, Array):
                                raw_bytes = b"".join(bytes(x.read_bytes()) for x in raw_c[:2])
                            else:
                                raw_bytes = bytes(raw_c.read_bytes())
                            raw_len = len(raw_bytes)
                            text_sha = sha256(raw_bytes).hexdigest()
                        except Exception:
                            text_sha = sha256(f"err:{p_idx}".encode()).hexdigest()
                    else:
                        text_sha = sha256(b"").hexdigest()
                    is_blank = raw_len == 0 and not has_img and annot_count == 0
                    limitations.append("fast_mode_no_text_or_render")
                    top_tokens: list[str] = []
                    shingles: list[str] = []
                    word_count = 0
                    simhash = "0" * 16
                    headings: list[str] = []
                    tshape = {"amountRows": 0, "amountCells": 0, "maxAmountCols": 0}
                else:
                    assert doc is not None
                    f_page = doc[p_idx]
                    tp = f_page.get_textpage()
                    try:
                        ch_count = tp.count_chars()
                        if ch_count > 20_000:
                            text_truncated = True
                            limitations.append("text_truncated_over_20000_chars")
                        raw_text = tp.get_text_range(0, min(ch_count, 20_000)) if ch_count > 0 else ""
                    finally:
                        tp.close()
                    text_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
                    norm_text = "\n".join(text_lines)[:_MAX_NORM_TEXT_CHARS]
                    text_sha = sha256(norm_text.encode("utf-8")).hexdigest()
                    top_tokens, shingles, word_count = _extract_tokens_and_shingles(norm_text)
                    simhash = _simhash64(top_tokens)
                    headings = [ln[:120] for ln in text_lines[:3]]
                    tshape = _table_shape(text_lines)

                    if render_visual:
                        scale = min(1.0, _VISUAL_THUMB_SIDE / max(1.0, max(disp[0] / user_unit, disp[1] / user_unit)))
                        bmp = f_page.render(scale=max(0.08, scale))
                        try:
                            pil = bmp.to_pil().convert("RGB")
                        finally:
                            bmp.close()
                        render_count += 1
                        visual_hashes = _visual_hashes_all_quarters(pil)
                        arr = np.asarray(pil.convert("L"), dtype=np.uint8)
                        dark_ratio = float((arr < 235).mean())
                        is_blank = (word_count == 0 and dark_ratio < 0.002 and annot_count == 0)
                        # 4x4 spatial ink density quantiles (0..100)
                        h, w = arr.shape
                        zones: list[int] = []
                        for r in range(4):
                            for col in range(4):
                                cell = arr[r * h // 4:(r + 1) * h // 4, col * w // 4:(col + 1) * w // 4]
                                zones.append(int(round(float((cell < 235).mean()) * 100)))
                        spatial_zones = zones
                    else:
                        is_blank = word_count == 0 and not has_img and annot_count == 0
                        limitations.append("visual_render_disabled")
                    f_page.close()

                has_native = word_count > 0
                is_scan = (not has_native) and has_img and not is_blank
                img_stream_sha = _image_stream_sha256(page_obj) if is_scan else ""
                if is_scan:
                    limitations.append("image_only_no_native_text")
                if has_inv:
                    limitations.append("contains_invisible_text")

                sig_payload = json.dumps({
                    "t": text_sha,
                    "v0": visual_hashes.get("0", ""),
                    "b": is_blank,
                    "g": eff,
                    "r": rotate,
                    "u": user_unit,
                }, separators=(",", ":"))
                content_sig = sha256(sig_payload.encode()).hexdigest()[:24]

                raw_lines_all.append(text_lines)
                descriptors.append(PageDescriptor(
                    schemaVersion=DESCRIPTOR_SCHEMA_VERSION,
                    pageIndex=p_idx,
                    pageNumber=p_idx + 1,
                    pageLabel=labels[p_idx],
                    mediaBox=media,
                    cropBox=crop,
                    effectiveCropBox=eff,
                    rotate=rotate,
                    userUnit=user_unit,
                    displaySizePt=disp,
                    hasNativeText=has_native,
                    isBlank=is_blank,
                    isScanLike=is_scan,
                    textTruncated=text_truncated,
                    textSha256=text_sha,
                    normText=norm_text,
                    wordCount=word_count,
                    headingAnchors=headings,
                    headerFooterLines=[],
                    tableShape=tshape,
                    spatialZones=spatial_zones,
                    simhash64=simhash,
                    shingles=shingles,
                    topTokens=top_tokens,
                    visualHashesByQuarter=visual_hashes,
                    annotCount=annot_count,
                    formFieldCount=form_count,
                    hasInvisibleText=has_inv,
                    confidenceLimitations=limitations,
                    contentSignature=content_sig,
                    imageStreamSha256=img_stream_sha,
                ))
        finally:
            if doc is not None:
                doc.close()

    # Detect document-wide repeated headers/footers (>= 40% of pages when >= 4 pages)
    if len(descriptors) >= 4:
        line_freq: Counter[str] = Counter()
        for lns in raw_lines_all:
            edges = set(lns[:2] + lns[-2:])
            for ln in edges:
                line_freq[ln] += 1
        threshold = max(2, math.ceil(len(descriptors) * 0.4))
        repeated = {ln for ln, cnt in line_freq.items() if cnt >= threshold}
        if repeated:
            for d, lns in zip(descriptors, raw_lines_all):
                edges = [ln for ln in (lns[:2] + lns[-2:]) if ln in repeated]
                d.headerFooterLines = list(dict.fromkeys(edges))

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    result = {
        "schemaVersion": DESCRIPTOR_SCHEMA_VERSION,
        "sha256": digest,
        "fileName": Path(p_str).name,
        "pageCount": len(descriptors),
        "fastMode": fast_mode,
        "renderCount": render_count,
        "settingsHash": settings_hash,
        "cacheHit": False,
        "indexElapsedMs": elapsed_ms,
        "descriptors": [d.to_dict() for d in descriptors],
    }
    if cache is not None:
        cache.put(digest, settings_hash, result)
    return result
