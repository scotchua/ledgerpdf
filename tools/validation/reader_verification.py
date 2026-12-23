"""Independent multi-reader PDF text, geometry, position, and pixel verification."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
import unicodedata
import xml.etree.ElementTree as ET

import numpy as np
import pikepdf
from PIL import Image
import pypdf
import pypdfium2 as pdfium

try:
    import Quartz  # type: ignore
    from Foundation import NSData  # type: ignore
    from CoreFoundation import CFDataCreate, kCFAllocatorDefault  # type: ignore

    HAVE_QUARTZ = True
except Exception:
    HAVE_QUARTZ = False

HAVE_PDFTOTEXT = shutil.which("pdftotext") is not None
HAVE_PDFTOPPM = shutil.which("pdftoppm") is not None

NORMALIZATION_RULES: dict[str, Any] = {
    "unicodeForm": "NFC",
    "ligatureMap": {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"},
    "spaceChars": ["\\u00a0", "\\u2009", "\\u202f"],
    "stripChars": ["\\u200b", "\\ufeff"],
    "proseRule": "Apply NFC, expand ligatures, map NBSP/thin spaces to ASCII space, collapse whitespace runs to single space, strip.",
    "financialRule": "Apply proseRule plus remove spaces immediately inside accounting parentheses '( 1,250.00 )' -> '(1,250.00)' while preserving sign, commas, and decimals.",
}

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}


class ReaderVerificationError(AssertionError):
    """Structured failure raised when independent PDF verification fails or catches a mutation."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.details = details or {}


def normalize_text_base(text: str) -> str:
    s = unicodedata.normalize("NFC", text or "")
    for lig, rep in _LIGATURES.items():
        s = s.replace(lig, rep)
    s = s.replace("\u2212", "-")
    s = s.replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    s = s.replace("\u200b", "").replace("\ufeff", "")
    return s


def normalize_prose(text: str) -> str:
    return " ".join(normalize_text_base(text).split())


def normalize_financial(text: str) -> str:
    s = normalize_prose(text)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+\)", ")", s)
    return s


def parse_financial_decimal(token: str) -> Decimal | None:
    """Parse an accounting/currency token (supporting parentheses negative and Unicode minus) into Decimal."""
    s = normalize_financial(token)
    if not s or not any(ch.isdigit() for ch in s):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    if s.startswith("-"):
        neg = not neg
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()
    for sym in ("$", "€", "£", "¥"):
        if s.startswith(sym):
            s = s[1:].strip()
    s = s.replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        return None
    try:
        val = Decimal(s)
        return -val if neg else val
    except InvalidOperation:
        return None


def pdfium_extract_text(pdf_bytes: bytes, page_index: int = 0) -> tuple[str, int]:
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        n_pages = len(doc)
        if not 0 <= page_index < n_pages:
            raise ReaderVerificationError("PAGE_OUT_OF_RANGE", f"PDFium page {page_index} out of range (n={n_pages}).")
        tp = doc[page_index].get_textpage()
        try:
            return tp.get_text_range(), n_pages
        finally:
            tp.close()
    finally:
        doc.close()


def pdfium_word_boxes(pdf_bytes: bytes, page_index: int = 0) -> list[dict[str, Any]]:
    """Extract word tokens with top-down visual-ish user-space bounding boxes from PDFium."""
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        page = doc[page_index]
        pw, ph = page.get_size()
        tp = page.get_textpage()
        try:
            n_chars = tp.count_chars()
            full = tp.get_text_range(0, n_chars) if n_chars > 0 else ""
            # Group contiguous non-whitespace characters using charboxes
            words: list[dict[str, Any]] = []
            cur_chars: list[str] = []
            cur_boxes: list[tuple[float, float, float, float]] = []

            def flush() -> None:
                if not cur_chars or not cur_boxes:
                    cur_chars.clear()
                    cur_boxes.clear()
                    return
                l = min(b[0] for b in cur_boxes)
                b_bot = min(b[1] for b in cur_boxes)
                r = max(b[2] for b in cur_boxes)
                t_top = max(b[3] for b in cur_boxes)
                words.append(
                    {
                        "text": "".join(cur_chars),
                        "x0": round(l, 2),
                        "y0": round(ph - t_top, 2),  # top-down y
                        "x1": round(r, 2),
                        "y1": round(ph - b_bot, 2),
                        "pageWidth": round(pw, 2),
                        "pageHeight": round(ph, 2),
                    }
                )
                cur_chars.clear()
                cur_boxes.clear()

            limit = min(n_chars, len(full))
            for idx in range(limit):
                ch = full[idx]
                if ch.isspace():
                    flush()
                    continue
                try:
                    box = tp.get_charbox(idx)  # (left, bottom, right, top)
                except Exception:
                    continue
                if cur_boxes and abs(box[1] - cur_boxes[-1][1]) > 6.0:
                    flush()
                cur_chars.append(ch)
                cur_boxes.append(box)
            flush()
            return words
        finally:
            tp.close()
    finally:
        doc.close()


def pypdf_extract_text(pdf_bytes: bytes, page_index: int = 0) -> tuple[str, int, dict[str, Any]]:
    reader = pypdf.PdfReader(BytesIO(pdf_bytes))
    n_pages = len(reader.pages)
    if not 0 <= page_index < n_pages:
        raise ReaderVerificationError("PAGE_OUT_OF_RANGE", f"pypdf page {page_index} out of range (n={n_pages}).")
    page = reader.pages[page_index]
    txt = page.extract_text() or ""
    # Effective inherited Rotate via pypdf
    rot = int(page.rotation or 0) % 360
    mbox = [round(float(v), 2) for v in page.mediabox]
    cbox = [round(float(v), 2) for v in page.cropbox]
    return txt, n_pages, {"rotation": rot, "mediaBox": mbox, "cropBox": cbox}


def quartz_extract_text(pdf_bytes: bytes, page_index: int = 0) -> tuple[bool, str, int]:
    if not HAVE_QUARTZ:
        return False, "", 0
    ns_data = NSData.dataWithBytes_length_(pdf_bytes, len(pdf_bytes))
    doc = Quartz.PDFDocument.alloc().initWithData_(ns_data)
    if doc is None:
        raise ReaderVerificationError("QUARTZ_OPEN_FAILED", "Apple Quartz failed to parse PDF.")
    n_pages = int(doc.pageCount())
    if not 0 <= page_index < n_pages:
        raise ReaderVerificationError("PAGE_OUT_OF_RANGE", f"Quartz page {page_index} out of range.")
    pg = doc.pageAtIndex_(page_index)
    txt = str(pg.string() or "")
    return True, txt, n_pages


def poppler_extract_text(pdf_bytes: bytes, *, page_index: int = 0, bbox: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"ran": False, "text": "", "words": []}
    if not HAVE_PDFTOTEXT:
        return out
    p1 = page_index + 1
    with tempfile.TemporaryDirectory() as td:
        pdf_p = Path(td) / "doc.pdf"
        pdf_p.write_bytes(pdf_bytes)
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-f", str(p1), "-l", str(p1), str(pdf_p), "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        out["ran"] = True
        out["text"] = proc.stdout
        if bbox:
            bproc = subprocess.run(
                ["pdftotext", "-enc", "UTF-8", "-bbox", "-f", str(p1), "-l", str(p1), str(pdf_p), "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            words: list[dict[str, Any]] = []
            try:
                root = ET.fromstring(bproc.stdout)
                for el in root.iter():
                    if el.tag.endswith("word"):
                        words.append(
                            {
                                "text": el.text or "",
                                "x0": round(float(el.attrib["xMin"]), 2),
                                "y0": round(float(el.attrib["yMin"]), 2),
                                "x1": round(float(el.attrib["xMax"]), 2),
                                "y1": round(float(el.attrib["yMax"]), 2),
                            }
                        )
            except ET.ParseError:
                pass
            out["words"] = words
    return out


def render_page_rgb(pdf_bytes: bytes, reader: str, page_index: int = 0, dpi: int = 96) -> np.ndarray | None:
    """Render PDF page into an RGB int16 numpy array via independent reader backends."""
    scale = dpi / 72.0
    if reader == "pdfium":
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            pil = doc[page_index].render(scale=scale).to_pil().convert("RGB")
            return np.asarray(pil, dtype=np.int16)
        finally:
            doc.close()

    if reader == "poppler":
        if not HAVE_PDFTOPPM:
            return None
        p1 = page_index + 1
        with tempfile.TemporaryDirectory() as td:
            pdf_p = Path(td) / "page.pdf"
            pdf_p.write_bytes(pdf_bytes)
            prefix = Path(td) / "out"
            subprocess.run(
                ["pdftoppm", "-png", "-cropbox", "-r", str(dpi), "-f", str(p1), "-l", str(p1), str(pdf_p), str(prefix)],
                check=True,
                capture_output=True,
            )
            pngs = sorted(Path(td).glob("out-*.png"))
            if not pngs:
                raise ReaderVerificationError("POPPLER_RENDER_FAILED", "pdftoppm produced no PNG output.")
            with Image.open(pngs[0]) as im:
                return np.asarray(im.convert("RGB"), dtype=np.int16)

    if reader == "quartz":
        if not HAVE_QUARTZ:
            return None
        ns_data = NSData.dataWithBytes_length_(pdf_bytes, len(pdf_bytes))
        doc = Quartz.PDFDocument.alloc().initWithData_(ns_data)
        if doc is None:
            raise ReaderVerificationError("QUARTZ_RENDER_FAILED", "Quartz PDFDocument failed to open PDF.")
        page = doc.pageAtIndex_(page_index)
        if page is None:
            raise ReaderVerificationError("QUARTZ_RENDER_FAILED", f"Quartz page {page_index + 1} missing.")
        rot = int(page.rotation() or 0) % 360
        crop = page.boundsForBox_(Quartz.kPDFDisplayBoxCropBox)
        cw = float(crop.size.width)
        ch = float(crop.size.height)
        vis_w, vis_h = (ch, cw) if rot in (90, 270) else (cw, ch)
        px_w = max(1, int(round(vis_w * scale)))
        px_h = max(1, int(round(vis_h * scale)))
        rep = Quartz.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, px_w, px_h, 8, 4, True, False, Quartz.NSCalibratedRGBColorSpace, px_w * 4, 32
        )
        ctx = Quartz.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
        Quartz.NSGraphicsContext.saveGraphicsState()
        try:
            Quartz.NSGraphicsContext.setCurrentContext_(ctx)
            cg = ctx.CGContext()
            Quartz.CGContextSetRGBFillColor(cg, 1.0, 1.0, 1.0, 1.0)
            Quartz.CGContextFillRect(cg, Quartz.CGRectMake(0, 0, px_w, px_h))
            Quartz.CGContextScaleCTM(cg, scale, scale)
            page.drawWithBox_toContext_(Quartz.kPDFDisplayBoxCropBox, cg)
        finally:
            Quartz.NSGraphicsContext.restoreGraphicsState()
        raw_bytes = bytes(rep.bitmapData()[: px_h * px_w * 4])
        arr_rgba = np.frombuffer(raw_bytes, dtype=np.uint8).reshape((px_h, px_w, 4))
        return arr_rgba[:, :, :3].astype(np.int16)

    raise ValueError(f"Unknown renderer '{reader}'")


def verify_multi_reader_text(
    pdf_bytes: bytes,
    *,
    must_contain: list[str] | None = None,
    must_not_contain: list[str] | None = None,
    financial_must_contain: list[str] | None = None,
    page_index: int = 0,
    run_poppler: bool = False,
    run_quartz: bool = True,
    required_readers: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Extract and compare text across PDFium, pypdf, Poppler, and Apple Quartz.

    Unlike legacy validation, pypdf text is always verified alongside PDFium, Poppler, and Quartz,
    and cross-reader disagreements are explicitly recorded and surfaced.
    """
    must_contain = must_contain or []
    must_not_contain = must_not_contain or []
    financial_must_contain = financial_must_contain or []

    readers_prose: dict[str, str] = {}
    readers_fin: dict[str, str] = {}
    page_counts: dict[str, int] = {}
    used: list[str] = []

    p_raw, p_n = pdfium_extract_text(pdf_bytes, page_index)
    readers_prose["pdfium"] = normalize_prose(p_raw)
    readers_fin["pdfium"] = normalize_financial(p_raw)
    page_counts["pdfium"] = p_n
    used.append("pdfium")

    y_raw, y_n, y_geom = pypdf_extract_text(pdf_bytes, page_index)
    readers_prose["pypdf"] = normalize_prose(y_raw)
    readers_fin["pypdf"] = normalize_financial(y_raw)
    page_counts["pypdf"] = y_n
    used.append("pypdf")

    if run_quartz and HAVE_QUARTZ:
        q_ok, q_raw, q_n = quartz_extract_text(pdf_bytes, page_index)
        if q_ok:
            readers_prose["quartz"] = normalize_prose(q_raw)
            readers_fin["quartz"] = normalize_financial(q_raw)
            page_counts["quartz"] = q_n
            used.append("quartz")

    if run_poppler and HAVE_PDFTOTEXT:
        pop = poppler_extract_text(pdf_bytes, page_index=page_index, bbox=False)
        if pop["ran"]:
            readers_prose["poppler"] = normalize_prose(pop["text"])
            readers_fin["poppler"] = normalize_financial(pop["text"])
            used.append("poppler")

    if required_readers:
        missing_readers = [r for r in required_readers if r not in used]
        if missing_readers:
            raise ReaderVerificationError(
                "REQUIRED_READER_MISSING",
                f"Required PDF reader(s) did not execute: {missing_readers} (ran={used})",
                {"missingReaders": missing_readers, "readersUsed": used},
            )

    if len(set(page_counts.values())) != 1:
        raise ReaderVerificationError(
            "READER_PAGE_COUNT_MISMATCH",
            f"Readers disagree on page count: {page_counts}",
            {"pageCounts": page_counts},
        )

    disagreements: list[dict[str, Any]] = []
    missing_failures: list[dict[str, Any]] = []
    forbidden_failures: list[dict[str, Any]] = []

    for needle in must_contain:
        norm_needle = normalize_prose(needle)
        per_reader = {r: (norm_needle in txt) for r, txt in readers_prose.items()}
        hits = set(per_reader.values())
        if len(hits) > 1:
            disagreements.append({"kind": "must_contain", "needle": needle, "perReader": per_reader})
        if not all(per_reader.values()):
            missing_failures.append({"needle": needle, "perReader": per_reader})

    for needle in financial_must_contain:
        norm_needle = normalize_financial(needle)
        per_reader = {r: (norm_needle in txt) for r, txt in readers_fin.items()}
        hits = set(per_reader.values())
        if len(hits) > 1:
            disagreements.append({"kind": "financial_must_contain", "needle": needle, "perReader": per_reader})
        if not all(per_reader.values()):
            missing_failures.append({"needle": needle, "financial": True, "perReader": per_reader})

    for forbidden in must_not_contain:
        norm_forb = normalize_prose(forbidden)
        per_reader = {r: (norm_forb in txt) for r, txt in readers_prose.items()}
        hits = set(per_reader.values())
        if len(hits) > 1:
            disagreements.append({"kind": "must_not_contain", "forbidden": forbidden, "perReader": per_reader})
        if any(per_reader.values()):
            forbidden_failures.append({"forbidden": forbidden, "perReader": per_reader})

    # Also compare normalized token sets between readers for substantial divergence
    ref_tokens = set(readers_prose["pdfium"].split())
    for rname, rtxt in readers_prose.items():
        if rname == "pdfium":
            continue
        rtok = set(rtxt.split())
        if not ref_tokens and not rtok:
            continue
        union = ref_tokens | rtok
        jaccard = len(ref_tokens & rtok) / max(1, len(union))
        if jaccard < 0.70:
            disagreements.append(
                {
                    "kind": "token_divergence",
                    "readerA": "pdfium",
                    "readerB": rname,
                    "jaccard": round(jaccard, 4),
                    "onlyA": sorted(ref_tokens - rtok)[:8],
                    "onlyB": sorted(rtok - ref_tokens)[:8],
                }
            )

    if missing_failures:
        code = "READER_DISAGREEMENT" if disagreements else "READER_MISSING_TEXT"
        raise ReaderVerificationError(
            code,
            f"Reader text verification missing expected string(s): {missing_failures}",
            {"missing": missing_failures, "disagreements": disagreements, "geometry": y_geom},
        )
    if forbidden_failures:
        raise ReaderVerificationError(
            "READER_FORBIDDEN_TEXT",
            f"Forbidden text still present after edit: {forbidden_failures}",
            {"forbidden": forbidden_failures, "disagreements": disagreements},
        )

    return {
        "readersUsed": used,
        "pageCount": page_counts["pdfium"],
        "geometry": y_geom,
        "disagreements": disagreements,
        "disagreementCount": len(disagreements),
    }


def verify_geometry_preserved(before_bytes: bytes, after_bytes: bytes, *, page_index: int = 0) -> dict[str, Any]:
    """Assert MediaBox, CropBox, and effective Rotation match before and after via pikepdf and pypdf."""
    with pikepdf.open(BytesIO(before_bytes)) as pb, pikepdf.open(BytesIO(after_bytes)) as pa:
        pg_b = pb.pages[page_index]
        pg_a = pa.pages[page_index]
        b_rot = int(pg_b.get(pikepdf.Name("/Rotate"), pg_b.obj.get("/Rotate", 0)) or 0) % 360
        a_rot = int(pg_a.get(pikepdf.Name("/Rotate"), pg_a.obj.get("/Rotate", 0)) or 0) % 360
        _ = (b_rot, a_rot)  # Inherited rotation checked via pypdf below

    _, _, g_b = pypdf_extract_text(before_bytes, page_index)
    _, _, g_a = pypdf_extract_text(after_bytes, page_index)
    if g_b["rotation"] != g_a["rotation"] or g_b["mediaBox"] != g_a["mediaBox"] or g_b["cropBox"] != g_a["cropBox"]:
        raise ReaderVerificationError(
            "GEOMETRY_MISMATCH",
            f"Page geometry/rotation changed unexpectedly: before={g_b}, after={g_a}",
            {"before": g_b, "after": g_a},
        )
    return g_a


def verify_edit_region_and_preservation(
    before_bytes: bytes,
    after_bytes: bytes,
    *,
    edited_bboxes: list[list[float]],
    preserved_texts: list[str] | None = None,
    page_index: int = 0,
    pad_pt: float = 6.0,
    dpi: int = 96,
    pixel_threshold: int = 16,
    max_outside_pixels: int = 0,
    expect_visual_change: bool = True,
    use_poppler: bool = False,
    use_quartz: bool = True,
    required_readers: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Measure both requested change inside target bbox(es) AND preservation of surrounding content.

    Uses independent rasterizers (PDFium, Quartz, Poppler pdftoppm) and checks outside-region pixels and text.
    """
    if sha256(before_bytes).digest() == sha256(after_bytes).digest():
        raise ReaderVerificationError("OUTPUT_UNCHANGED", "Output PDF bytes are identical to source bytes.")

    # Verify page count & non-target pages are strictly preserved
    _, b_pages = pdfium_extract_text(before_bytes, page_index)
    _, a_pages = pdfium_extract_text(after_bytes, page_index)
    if b_pages != a_pages:
        raise ReaderVerificationError(
            "PAGE_COUNT_MISMATCH",
            f"Page count changed unexpectedly: before={b_pages}, after={a_pages}",
            {"beforePages": b_pages, "afterPages": a_pages},
        )
    for other_idx in range(b_pages):
        if other_idx == page_index:
            continue
        tb, _ = pdfium_extract_text(before_bytes, other_idx)
        ta, _ = pdfium_extract_text(after_bytes, other_idx)
        if normalize_prose(tb) != normalize_prose(ta):
            raise ReaderVerificationError(
                "OTHER_PAGE_TEXT_CHANGED",
                f"Non-target page {other_idx} extracted text changed unexpectedly.",
                {"pageIndex": other_idx},
            )

    # Verify geometry first
    geom = verify_geometry_preserved(before_bytes, after_bytes, page_index=page_index)
    scale = dpi / 72.0

    backends = ["pdfium"]
    if use_quartz and HAVE_QUARTZ:
        backends.append("quartz")
    if use_poppler and HAVE_PDFTOPPM:
        backends.append("poppler")

    renderer_reports: dict[str, dict[str, Any]] = {}
    for backend in backends:
        arr_b = render_page_rgb(before_bytes, backend, page_index=page_index, dpi=dpi)
        arr_a = render_page_rgb(after_bytes, backend, page_index=page_index, dpi=dpi)
        if arr_b is None or arr_a is None:
            continue
        if arr_b.shape != arr_a.shape:
            raise ReaderVerificationError(
                "RENDER_DIMENSION_MISMATCH",
                f"{backend} render dimension changed: before={arr_b.shape}, after={arr_a.shape}",
                {"backend": backend, "beforeShape": arr_b.shape, "afterShape": arr_a.shape},
            )
        h, w = arr_a.shape[:2]
        mask = np.zeros((h, w), dtype=bool)
        for box in edited_bboxes:
            l_px = max(0, int(np.floor((float(box[0]) - pad_pt) * scale)))
            t_px = max(0, int(np.floor((float(box[1]) - pad_pt) * scale)))
            r_px = min(w, int(np.ceil((float(box[2]) + pad_pt) * scale)))
            b_px = min(h, int(np.ceil((float(box[3]) + pad_pt) * scale)))
            if r_px > l_px and b_px > t_px:
                mask[t_px:b_px, l_px:r_px] = True

        diff = np.abs(arr_a - arr_b).max(axis=2) > pixel_threshold
        inside_changed = int(diff[mask].sum()) if edited_bboxes else 0
        outside_changed = int(diff[~mask].sum())

        renderer_reports[backend] = {
            "shape": [h, w],
            "insideChangedPixels": inside_changed,
            "outsideChangedPixels": outside_changed,
        }
        if expect_visual_change and edited_bboxes and inside_changed == 0:
            raise ReaderVerificationError(
                "INSIDE_REGION_NO_CHANGE",
                f"{backend} rendered zero changed pixels inside edited target bbox(es) {edited_bboxes}.",
                {"backend": backend, "report": renderer_reports[backend]},
            )
        if outside_changed > max_outside_pixels:
            raise ReaderVerificationError(
                "OUTSIDE_REGION_PIXEL_CHANGE",
                f"{backend} detected {outside_changed} unauthorized changed pixels outside target bbox(es) {edited_bboxes}.",
                {"backend": backend, "report": renderer_reports[backend]},
            )

    if preserved_texts:
        verify_multi_reader_text(
            after_bytes,
            must_contain=preserved_texts,
            page_index=page_index,
            run_poppler=use_poppler,
            run_quartz=use_quartz,
            required_readers=required_readers,
        )

    return {
        "geometry": geom,
        "backends": renderer_reports,
    }


def _financial_word_matches(word_text: str, norm_tok: str) -> bool:
    """Whole-token financial comparison (never matches substrings like -8,175.00 or 18,175.00 for 8,175.00)."""
    wt = normalize_financial(word_text)
    if wt == norm_tok:
        return True
    # Permit currency prefix ONLY when token has none and prefix is a pure currency symbol (never '-' or digits!)
    if norm_tok and norm_tok[0] not in "$€£¥" and wt and wt[0] in "$€£¥" and wt[1:] == norm_tok:
        return True
    return False


def _find_token_boxes(words: list[dict[str, Any]], token: str) -> list[dict[str, Any]]:
    norm_tok = normalize_financial(token)
    hits: list[dict[str, Any]] = []
    for i, w in enumerate(words):
        if _financial_word_matches(w["text"], norm_tok):
            hits.append(w)
            continue
        # Handle split-paren negative "( 1,250.00 )" or "(" + "1,250.00" + ")" across adjacent tokens on same baseline
        if token.startswith("(") and token.endswith(")") and i + 2 < len(words):
            w1, w2 = words[i + 1], words[i + 2]
            inner = normalize_financial(w1["text"])
            if inner and inner[0] in "$€£¥" and not norm_tok.startswith("($") and not norm_tok.startswith("(€"):
                inner_cmp = inner[1:]
            else:
                inner_cmp = inner
            if (
                w["text"].strip() in ("(", "($", "(€", "(£", "(¥")
                and w2["text"].strip() == ")"
                and abs(w["y0"] - w1["y0"]) < 4.0
                and abs(w1["y0"] - w2["y0"]) < 4.0
                and f"({inner_cmp})" == norm_tok
            ):
                hits.append(
                    {
                        "text": f"({w1['text']})",
                        "x0": w["x0"],
                        "y0": min(w["y0"], w1["y0"], w2["y0"]),
                        "x1": w2["x1"],
                        "y1": max(w["y1"], w1["y1"], w2["y1"]),
                    }
                )
    return hits


def verify_financial_schedule_positions(
    before_bytes: bytes,
    after_bytes: bytes,
    *,
    duplicate_amount: str = "8,175.00",
    signed_amount: str = "(1,250.00)",
    stated_amount: str = "",
    page_index: int = 0,
    use_poppler: bool = False,
) -> dict[str, Any]:
    """Verify duplicate/signed financial amounts and stated total preserve Decimal values AND row/column geometry."""
    after_readers: dict[str, list[dict[str, Any]]] = {"pdfium": pdfium_word_boxes(after_bytes, page_index)}
    before_readers: dict[str, list[dict[str, Any]]] = {"pdfium": pdfium_word_boxes(before_bytes, page_index)}
    if use_poppler and HAVE_PDFTOTEXT:
        pop_b = poppler_extract_text(before_bytes, page_index=page_index, bbox=True)
        pop_a = poppler_extract_text(after_bytes, page_index=page_index, bbox=True)
        if pop_b["ran"] and pop_b["words"] and pop_a["ran"] and pop_a["words"]:
            before_readers["poppler"] = pop_b["words"]
            after_readers["poppler"] = pop_a["words"]

    expected_dup_dec = parse_financial_decimal(duplicate_amount)
    expected_signed_dec = parse_financial_decimal(signed_amount)
    expected_stated_dec = parse_financial_decimal(stated_amount) if stated_amount else None

    summary: dict[str, Any] = {}
    for rname, words in after_readers.items():
        b_words = before_readers[rname]
        b_dups = sorted(_find_token_boxes(b_words, duplicate_amount), key=lambda d: (d["y0"], d["x0"]))
        if len(b_dups) != 2:
            raise ReaderVerificationError(
                "FINANCIAL_AMOUNT_MISMATCH",
                f"{rname}: Before-PDF missing expected 2 occurrences of '{duplicate_amount}' (found {len(b_dups)}).",
                {"reader": rname, "beforeDups": b_dups},
            )
        dups = sorted(_find_token_boxes(words, duplicate_amount), key=lambda d: (d["y0"], d["x0"]))
        if len(dups) != 2:
            raise ReaderVerificationError(
                "FINANCIAL_AMOUNT_MISMATCH",
                f"{rname}: Expected 2 occurrences of '{duplicate_amount}', found {len(dups)}: {dups}",
                {"reader": rname, "found": dups},
            )
        for ad in dups:
            ad_dec = parse_financial_decimal(ad["text"])
            if expected_dup_dec is not None and ad_dec != expected_dup_dec:
                raise ReaderVerificationError(
                    "FINANCIAL_AMOUNT_MISMATCH",
                    f"{rname}: Decimal value mismatch for duplicate amount: expected {expected_dup_dec}, got {ad_dec} ({ad['text']!r})",
                    {"reader": rname, "token": ad},
                )
        # Same column X alignment & two distinct rows matching BEFORE coordinates from the SAME reader!
        if abs(dups[0]["x0"] - dups[1]["x0"]) > 5.0 or (dups[1]["y0"] - dups[0]["y0"]) < 10.0:
            raise ReaderVerificationError(
                "FINANCIAL_POSITION_MISMATCH",
                f"{rname}: Duplicate '{duplicate_amount}' rows/columns misaligned: {dups}",
                {"reader": rname, "dups": dups},
            )
        for idx, (bd, ad) in enumerate(zip(b_dups, dups)):
            if abs(bd["x0"] - ad["x0"]) > 4.0 or abs(bd["y0"] - ad["y0"]) > 4.0:
                raise ReaderVerificationError(
                    "FINANCIAL_POSITION_MISMATCH",
                    f"{rname}: Occurrence {idx} of '{duplicate_amount}' shifted from ({bd['x0']},{bd['y0']}) to ({ad['x0']},{ad['y0']}).",
                    {"reader": rname, "before": bd, "after": ad},
                )

        b_signed = sorted(_find_token_boxes(b_words, signed_amount), key=lambda d: (d["y0"], d["x0"]))
        signed_hits = sorted(_find_token_boxes(words, signed_amount), key=lambda d: (d["y0"], d["x0"]))
        if not signed_hits or len(signed_hits) != len(b_signed):
            raise ReaderVerificationError(
                "FINANCIAL_AMOUNT_MISMATCH",
                f"{rname}: Missing or altered signed amount '{signed_amount}' (before={len(b_signed)}, after={len(signed_hits)}).",
                {"reader": rname},
            )
        for sh in signed_hits:
            if expected_signed_dec is not None and parse_financial_decimal(sh["text"]) != expected_signed_dec:
                raise ReaderVerificationError(
                    "FINANCIAL_AMOUNT_MISMATCH",
                    f"{rname}: Signed Decimal mismatch for {sh['text']!r}",
                    {"reader": rname},
                )
        if signed_hits[0]["y0"] <= dups[1]["y0"] or abs(signed_hits[0]["x0"] - b_signed[0]["x0"]) > 4.0 or abs(signed_hits[0]["y0"] - b_signed[0]["y0"]) > 4.0:
            raise ReaderVerificationError(
                "FINANCIAL_POSITION_MISMATCH",
                f"{rname}: Signed amount '{signed_amount}' moved unexpectedly: {signed_hits[0]}",
                {"reader": rname, "before": b_signed[0], "after": signed_hits[0]},
            )

        if stated_amount:
            b_stated = sorted(_find_token_boxes(b_words, stated_amount), key=lambda d: (d["y0"], d["x0"]))
            stated_hits = sorted(_find_token_boxes(words, stated_amount), key=lambda d: (d["y0"], d["x0"]))
            if not stated_hits or (b_stated and len(stated_hits) != len(b_stated)):
                raise ReaderVerificationError(
                    "FINANCIAL_AMOUNT_MISMATCH",
                    f"{rname}: Stated total '{stated_amount}' missing or count changed (before={len(b_stated)}, after={len(stated_hits)}).",
                    {"reader": rname, "statedHits": stated_hits},
                )
            if expected_stated_dec is not None and parse_financial_decimal(stated_hits[0]["text"]) != expected_stated_dec:
                raise ReaderVerificationError(
                    "FINANCIAL_AMOUNT_MISMATCH",
                    f"{rname}: Stated Decimal mismatch for {stated_hits[0]['text']!r}",
                    {"reader": rname},
                )
            if stated_hits[0]["y0"] <= signed_hits[0]["y0"] or (b_stated and (abs(stated_hits[0]["x0"] - b_stated[0]["x0"]) > 4.0 or abs(stated_hits[0]["y0"] - b_stated[0]["y0"]) > 4.0)):
                raise ReaderVerificationError(
                    "FINANCIAL_POSITION_MISMATCH",
                    f"{rname}: Stated total '{stated_amount}' missing or out of row/column position: {stated_hits}",
                    {"reader": rname, "statedHits": stated_hits, "signedHits": signed_hits},
                )
        summary[rname] = {"dupCount": len(dups), "signedCount": len(signed_hits)}

    return summary
