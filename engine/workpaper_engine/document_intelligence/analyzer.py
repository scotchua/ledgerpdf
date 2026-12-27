"""Milestone 1 — Universal PDF Document Analysis Engine.

Independently analyzes every page of an arbitrary PDF into the versioned
`DocumentModel` IR using strictly permissive (Apache-2.0/MIT/BSD) local
libraries: `pypdf`, `pdfplumber`/`pdfminer.six`, `pypdfium2`, and `PIL`/`numpy`.

Zero AGPL/GPL dependencies. Original PDFs are never modified.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from io import BytesIO
import math
import re
from typing import Any

import numpy as np
import pdfplumber
import pypdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from ..form_calc import AppearanceReadBudget, shown_field_text
from ..geometry import PageGeom, user_to_visual
from ..pdf_snapshot import read_pdf_snapshot
from . import (
    IR_SCHEMA_VERSION,
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)
from .ir import (
    AnnotationElement,
    BBox,
    CharSpan,
    DocumentModel,
    FontStyle,
    FormFieldElement,
    ImageElement,
    LineSpan,
    PageClassification,
    PageModel,
    SourceRef,
    TextBlock,
    VectorElement,
    WordSpan,
)

MAX_PAGES_DEFAULT = 2_000
MAX_CHARS_PER_PAGE = 40_000
MAX_WORDS_PER_PAGE = 6_000
MAX_VECTORS_PER_PAGE = 2_500
MAX_CHAR_SPANS_STORED = 2_000

_TAX_PATTERNS = re.compile(
    r"\b(?:form\s+(?:w-?2|w-?3|1099(?:-[a-z]+)?|1098(?:-t)?|1095-a|1040|1065|1120(?:-s)?|1041)|"
    r"schedule\s+k-?1|internal\s+revenue\s+service|omb\s+no\.|taxpayer\s+identification)\b",
    re.IGNORECASE,
)
_FIN_PATTERNS = re.compile(
    r"\b(?:balance\s+sheet|income\s+statement|statement\s+of\s+(?:operations|cash\s+flows|equity)|"
    r"trial\s+balance|general\s+ledger|total\s+assets|total\s+liabilities|net\s+income|"
    r"depreciation\s+schedule|accounts\s+(?:receivable|payable)\s+aging|bank\s+statement|reconciliation)\b",
    re.IGNORECASE,
)
_INVOICE_PATTERNS = re.compile(
    r"\b(?:invoice\s*(?:no\.?|number|#)|bill\s+to|amount\s+due|payment\s+terms|net\s+30|remit\s+to|subtotal)\b",
    re.IGNORECASE,
)
_RECEIPT_PATTERNS = re.compile(
    r"\b(?:receipt|sales\s+tax|card\s+ending|visa|mastercard|change\s+due|thank\s+you\s+for\s+shopping|store\s+#)\b",
    re.IGNORECASE,
)
_LETTER_PATTERNS = re.compile(
    r"(?:\bdear\s+[a-z]{2,}\b|\bsincerely\b|\bregards\b|\bto\s+whom\s+it\s+may\s+concern\b|\bre:\s+)",
    re.IGNORECASE,
)
_ENG_PATTERNS = re.compile(
    r"\b(?:scale\s*[:=]\s*1\s*[:/]|drawing\s+no\.?|rev\.\s*[a-z0-9]|section\s+[a-z]-[a-z]|elevation|tolerance|cad)\b",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(r"(?:[$£€]\s*)?\(?\d{1,3}(?:[,\s]\d{3})*(?:\.\d{2})\)?|\d+\.\d{2}-?")


@dataclass(frozen=True)
class AnalysisOptions:
    page_indices: tuple[int, ...] | None = None  # None = all pages
    include_chars: bool = False  # Keep IR compact unless caller explicitly requests char spans
    max_pages: int = MAX_PAGES_DEFAULT
    max_words_per_page: int = MAX_WORDS_PER_PAGE
    max_vectors_per_page: int = MAX_VECTORS_PER_PAGE
    detect_handwriting: bool = True


def _color_to_hex(color: Any) -> str:
    if color is None:
        return "#000000"
    if isinstance(color, (int, float)):
        v = max(0, min(255, int(round(float(color) * 255))))
        return f"#{v:02x}{v:02x}{v:02x}"
    if isinstance(color, (tuple, list)):
        if len(color) == 1:
            return _color_to_hex(color[0])
        if len(color) == 3:
            r, g, b = (max(0, min(255, int(round(float(c) * 255)))) for c in color)
            return f"#{r:02x}{g:02x}{b:02x}"
        if len(color) == 4:
            c, m, y, k = (float(v) for v in color)
            r = max(0, min(255, int(round(255 * (1 - c) * (1 - k)))))
            g = max(0, min(255, int(round(255 * (1 - m) * (1 - k)))))
            b = max(0, min(255, int(round(255 * (1 - y) * (1 - k)))))
            return f"#{r:02x}{g:02x}{b:02x}"
    return "#000000"


def _font_weight_italic(font_name: str) -> tuple[str, bool]:
    low = (font_name or "").lower()
    weight = "bold" if any(k in low for k in ("bold", "black", "heavy", "demi", "semibold")) else (
        "light" if "light" in low or "thin" in low else "normal"
    )
    italic = any(k in low for k in ("italic", "oblique", "slant"))
    return weight, italic


def _detect_scripts(text: str) -> tuple[str, ...]:
    scripts: set[str] = set()
    for ch in text:
        cp = ord(ch)
        if 0x0041 <= cp <= 0x024F:
            scripts.add("Latin")
        elif 0x0400 <= cp <= 0x04FF:
            scripts.add("Cyrillic")
        elif 0x0590 <= cp <= 0x05FF:
            scripts.add("Hebrew")
        elif 0x0600 <= cp <= 0x06FF:
            scripts.add("Arabic")
        elif 0x4E00 <= cp <= 0x9FFF:
            scripts.add("CJK")
        elif 0x0370 <= cp <= 0x03FF:
            scripts.add("Greek")
        elif 0x0900 <= cp <= 0x097F:
            scripts.add("Devanagari")
    return tuple(sorted(scripts))


def _detect_encoding_defects(text: str) -> tuple[bool, bool, list[str]]:
    """Detect damaged encodings (CID, U+FFFD, private use, garbage control chars) or defective text."""
    warnings: list[str] = []
    if not text:
        return False, False, warnings
    total = len(text)
    cid_hits = len(re.findall(r"\(cid:\d+\)", text))
    replacement_hits = text.count("\ufffd")
    pua_hits = sum(1 for ch in text if 0xE000 <= ord(ch) <= 0xF8FF)
    non_print = sum(1 for ch in text if ord(ch) < 32 and ch not in "\n\r\t")
    damaged = cid_hits > 0 or replacement_hits > 0 or (pua_hits / max(total, 1)) > 0.05 or non_print > 3
    if cid_hits:
        warnings.append(f"Detected {cid_hits} unresolved (cid:...) glyph codes (damaged font ToUnicode map).")
    if replacement_hits:
        warnings.append(f"Detected {replacement_hits} Unicode replacement characters (damaged text encoding).")
    if pua_hits / max(total, 1) > 0.05:
        warnings.append("High private-use-area character density suggests custom/broken glyph encoding.")

    # Defective text layer: high ratio of isolated single characters or gibberish symbols
    tokens = text.split()
    single_char_ratio = sum(1 for t in tokens if len(t) == 1 and t.isalpha()) / max(len(tokens), 1)
    defective = damaged or (len(tokens) >= 20 and single_char_ratio > 0.45)
    if not damaged and defective:
        warnings.append("Excessive fragmented single-letter tokens suggest a defective text/OCR layer.")
    return damaged, defective, warnings


def _pdfium_invisible_text_ratio(pdfium_doc: pdfium.PdfDocument, page_index: int) -> tuple[bool, float]:
    """Check whether PDFium text objects use invisible render mode 3/7 (typical OCR layer)."""
    page = pdfium_doc[page_index]
    total_objs = 0
    invisible_objs = 0
    for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT], max_depth=16):
        total_objs += 1
        mode = pdfium_c.FPDFTextObj_GetTextRenderMode(obj)
        if mode in (3, 7):
            invisible_objs += 1
        if total_objs >= 512:
            break
    if total_objs == 0:
        return False, 0.0
    ratio = invisible_objs / total_objs
    return ratio >= 0.65, round(ratio, 4)


def _estimate_handwriting_from_scan(pdfium_doc: pdfium.PdfDocument, page_index: int, geom: PageGeom) -> bool:
    """Heuristic ink-stroke irregularity check on image-only pages to flag suspected handwriting.

    Never claims certainty — sets `handwriting_suspected` boolean signal only.
    """
    w, h = geom.display_size
    scale = min(1.0, 240.0 / max(w, h, 1.0))
    page = pdfium_doc[page_index]
    bmp = page.render(scale=scale)
    try:
        arr = np.asarray(bmp.to_pil().convert("L"), dtype=np.uint8)
    finally:
        bmp.close()
    ink = arr < 210
    ink_ratio = float(np.mean(ink))
    if ink_ratio < 0.008 or ink_ratio > 0.45:
        return False
    # Printed text has strong horizontal row-projection periodicity; handwriting has diagonal/slanted variance
    row_proj = np.mean(ink, axis=1)
    gx = np.abs(np.diff(arr.astype(np.int16), axis=1))
    gy = np.abs(np.diff(arr.astype(np.int16), axis=0))
    # Printed pages have crisp axis-aligned edges; cursive/handwriting has higher diagonal & irregular stroke variance
    row_peaks = float(np.std(row_proj))
    diag_ratio = float(np.mean(gx > 25)) / max(float(np.mean(gy > 25)), 1e-4)
    return 0.72 <= diag_ratio <= 1.38 and row_peaks < 0.045 and ink_ratio > 0.015


def _extract_page_geometry(pypdf_page: Any) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float], int, float, PageGeom]:
    mb = pypdf_page.mediabox
    if mb is None:
        raise DocumentIntelligenceError("INVALID_GEOMETRY", "Page has no valid MediaBox.")
    media = (float(mb.left), float(mb.bottom), float(mb.right), float(mb.top))
    cb = pypdf_page.cropbox if pypdf_page.cropbox is not None else mb
    req_crop = (float(cb.left), float(cb.bottom), float(cb.right), float(cb.top))
    crop = (
        max(media[0], req_crop[0]),
        max(media[1], req_crop[1]),
        min(media[2], req_crop[2]),
        min(media[3], req_crop[3]),
    )
    rotate = int(pypdf_page.rotation or 0) % 360
    if rotate not in (0, 90, 180, 270):
        raise DocumentIntelligenceError("INVALID_GEOMETRY", "Page has unsupported /Rotate value.")
    user_unit = float(pypdf_page.get("/UserUnit", 1.0))
    geom = PageGeom(crop=crop, rotate=rotate)
    if (
        not all(math.isfinite(v) for v in (*media, *crop, user_unit))
        or geom.crop_w <= 0
        or geom.crop_h <= 0
        or user_unit <= 0
    ):
        raise DocumentIntelligenceError("INVALID_GEOMETRY", "Page has non-positive or non-finite geometry.")
    return media, crop, rotate, user_unit, geom


def _user_rect_to_bbox(geom: PageGeom, rect: tuple[float, float, float, float]) -> BBox:
    ux0, uy0, ux1, uy1 = rect
    xs, ys = [], []
    for ux, uy in ((ux0, uy0), (ux1, uy0), (ux1, uy1), (ux0, uy1)):
        vx, vy = user_to_visual(geom, ux, uy)
        xs.append(vx)
        ys.append(vy)
    return BBox(
        max(0.0, min(1.0, min(xs))),
        max(0.0, min(1.0, min(ys))),
        max(0.0, min(1.0, max(xs))),
        max(0.0, min(1.0, max(ys))),
    )


def _extract_annotations_and_fields(
    pypdf_page: Any,
    geom: PageGeom,
    page_idx: int,
    appearance_budget: AppearanceReadBudget,
) -> tuple[tuple[AnnotationElement, ...], tuple[FormFieldElement, ...]]:
    annots: list[AnnotationElement] = []
    fields: list[FormFieldElement] = []
    raw_annots = pypdf_page.get("/Annots")
    if not raw_annots:
        return (), ()
    try:
        annot_list = list(raw_annots)
    except Exception:
        return (), ()
    for idx, ref in enumerate(annot_list[:500]):
        try:
            obj = ref.get_object()
        except Exception:
            continue
        subtype = str(obj.get("/Subtype", "")).lstrip("/")
        rect_raw = obj.get("/Rect")
        box = None
        if rect_raw and len(rect_raw) == 4:
            try:
                box = _user_rect_to_bbox(geom, tuple(float(v) for v in rect_raw))
            except Exception:
                box = None
        if subtype == "Widget":
            try:
                parent = obj["/Parent"]
                if not isinstance(parent, dict):
                    parent = {}
            except Exception:
                parent = {}
            ft = (str(obj.get("/FT", "")) or str(parent.get("/FT", ""))).lstrip("/")
            t_name = str(obj.get("/T", "")) or str(parent.get("/T", ""))
            val = str(obj.get("/V", parent.get("/V", obj.get("/AS", ""))))
            if ft == "Tx":
                val = shown_field_text(obj, val, appearance_budget)
            ff = int(obj.get("/Ff", 0) or 0)
            ftype = {
                "Tx": "text",
                "Btn": "checkbox" if not (ff & (1 << 15)) else "radio",
                "Ch": "choice",
                "Sig": "signature",
            }.get(ft, "unknown")
            fields.append(
                FormFieldElement(
                    field_id=f"p{page_idx}_f{idx}",
                    name=t_name,
                    field_type=ftype,
                    value=val.lstrip("/"),
                    box=box,
                    read_only=bool(ff & 1),
                )
            )
        else:
            annots.append(
                AnnotationElement(
                    annot_id=f"p{page_idx}_a{idx}",
                    subtype=subtype or "Unknown",
                    contents=str(obj.get("/Contents", ""))[:500],
                    author=str(obj.get("/T", ""))[:120],
                    box=box,
                )
            )
    return tuple(annots), tuple(fields)


def _estimate_columns(words: list[WordSpan]) -> tuple[bool, int]:
    """Detect multi-column layout via vertical whitespace gutter analysis in body region."""
    body = [w for w in words if 0.12 <= w.box.cy <= 0.88 and w.box.width < 0.42]
    if len(body) < 24:
        return False, 1
    # Project word X intervals onto 100 horizontal bins
    bins = np.zeros(100, dtype=np.int32)
    for w in body:
        b0 = max(0, min(99, int(w.box.x0 * 100)))
        b1 = max(b0 + 1, min(100, int(math.ceil(w.box.x1 * 100))))
        bins[b0:b1] += 1
    # Check interior bins [25..75] for a clear continuous gutter with substantial text on both sides
    left_mass = int(np.sum(bins[5:45]))
    right_mass = int(np.sum(bins[55:95]))
    if left_mass < 15 or right_mass < 15:
        return False, 1
    # Find zero/near-zero gutters of width >= 3 bins in [20..80]
    gutters = 0
    in_gutter = False
    run_len = 0
    min_density = max(1, int(len(body) * 0.015))
    for idx in range(22, 78):
        if bins[idx] <= min_density:
            run_len += 1
            if run_len == 3 and not in_gutter:
                gutters += 1
                in_gutter = True
        else:
            run_len = 0
            in_gutter = False
    if gutters >= 1:
        return True, min(4, gutters + 1)
    return False, 1


def _group_words_to_lines_and_blocks(
    words: list[WordSpan],
    page_index: int,
    is_multi_column: bool,
) -> tuple[tuple[LineSpan, ...], tuple[TextBlock, ...], tuple[TextBlock, ...], tuple[TextBlock, ...]]:
    """Build lines, paragraphs/blocks, headers, and footers in logical reading order."""
    if not words:
        return (), (), (), ()

    # Split into columns if multi-column body detected
    def _build_lines(subset: list[WordSpan], col_idx: int, start_line_id: int) -> list[tuple[int, LineSpan]]:
        ordered = sorted(subset, key=lambda w: (w.box.cy, w.box.x0))
        raw_lines: list[list[WordSpan]] = []
        for w in ordered:
            if not raw_lines:
                raw_lines.append([w])
                continue
            prev = raw_lines[-1]
            avg_y = sum(p.box.cy for p in prev) / len(prev)
            tol = max(max(p.box.height for p in prev) * 0.65, 0.008)
            if abs(w.box.cy - avg_y) <= tol:
                prev.append(w)
            else:
                raw_lines.append([w])
        built: list[tuple[int, LineSpan]] = []
        for offset, rw in enumerate(raw_lines):
            rw.sort(key=lambda item: item.box.x0)
            b = rw[0].box
            for item in rw[1:]:
                b = b.union(item.box)
            dom_font = Counter(item.font for item in rw).most_common(1)[0][0]
            avg_conf = sum(item.confidence for item in rw) / len(rw)
            prov = "ocr" if all(item.provenance == "ocr" for item in rw) else "extracted"
            built.append(
                (
                    col_idx,
                    LineSpan(
                        line_id=f"p{page_index}_l{start_line_id + offset}",
                        text=" ".join(item.text for item in rw),
                        box=b,
                        words=tuple(rw),
                        font=dom_font,
                        provenance=prov,
                        confidence=round(avg_conf, 4),
                    ),
                )
            )
        return built

    tagged_lines: list[tuple[int, LineSpan]] = []
    if is_multi_column:
        top_w = [w for w in words if w.box.cy < 0.12]
        bot_w = [w for w in words if w.box.cy > 0.88]
        mid_w = [w for w in words if 0.12 <= w.box.cy <= 0.88]
        left_w = [w for w in mid_w if w.box.cx < 0.5]
        right_w = [w for w in mid_w if w.box.cx >= 0.5]
        tagged_lines.extend(_build_lines(top_w, 0, len(tagged_lines)))
        tagged_lines.extend(_build_lines(left_w, 0, len(tagged_lines)))
        tagged_lines.extend(_build_lines(right_w, 1, len(tagged_lines)))
        tagged_lines.extend(_build_lines(bot_w, 0, len(tagged_lines)))
    else:
        tagged_lines.extend(_build_lines(words, 0, 0))

    # Group adjacent lines into TextBlocks based on vertical gap, column, and font-size jump
    blocks: list[TextBlock] = []
    headers: list[TextBlock] = []
    footers: list[TextBlock] = []
    cur_lines: list[LineSpan] = []
    cur_col = 0

    def flush_block() -> None:
        nonlocal cur_lines
        if not cur_lines:
            return
        b = cur_lines[0].box
        for ln in cur_lines[1:]:
            b = b.union(ln.box)
        role = "paragraph"
        if b.y1 <= 0.095:
            role = "header"
        elif b.y0 >= 0.905:
            role = "footer"
        elif len(cur_lines) <= 2 and cur_lines[0].font.size_pt >= 15.0:
            role = "title" if b.y0 < 0.30 else "heading"
        elif len(cur_lines) <= 2 and (cur_lines[0].font.weight == "bold" and cur_lines[0].font.size_pt >= 11.5):
            role = "heading"
        avg_conf = sum(ln.confidence for ln in cur_lines) / len(cur_lines)
        prov = "ocr" if all(ln.provenance == "ocr" for ln in cur_lines) else "extracted"
        blk = TextBlock(
            block_id=f"p{page_index}_b{len(blocks)}",
            text="\n".join(ln.text for ln in cur_lines),
            box=b,
            lines=tuple(cur_lines),
            reading_order=len(blocks),
            role=role,
            column_index=cur_col,
            provenance=prov,
            confidence=round(avg_conf, 4),
        )
        blocks.append(blk)
        if role == "header":
            headers.append(blk)
        elif role == "footer":
            footers.append(blk)
        cur_lines = []

    for col_idx, ln in tagged_lines:
        if not cur_lines:
            cur_lines = [ln]
            cur_col = col_idx
            continue
        prev = cur_lines[-1]
        vgap = ln.box.y0 - prev.box.y1
        line_h = max(prev.box.height, 0.012)
        size_jump = abs(ln.font.size_pt - prev.font.size_pt) >= 2.5
        band_break = (prev.box.y1 <= 0.095 < ln.box.y0) or (prev.box.y0 < 0.905 <= ln.box.y0)
        if col_idx != cur_col or vgap > line_h * 1.45 or vgap < -line_h * 0.5 or size_jump or band_break:
            flush_block()
            cur_lines = [ln]
            cur_col = col_idx
        else:
            cur_lines.append(ln)
    flush_block()

    return tuple(ln for _, ln in tagged_lines), tuple(blocks), tuple(headers), tuple(footers)


def _classify_page(
    *,
    geom: PageGeom,
    words: list[WordSpan],
    images: list[ImageElement],
    vectors: list[VectorElement],
    form_fields: tuple[FormFieldElement, ...],
    has_ocr_marker: bool,
    invisible_ocr: bool,
    damaged_encoding: bool,
    defective_text: bool,
    is_multi_col: bool,
    col_count: int,
    handwriting_suspected: bool,
) -> PageClassification:
    full_text = " ".join(w.text for w in words)
    has_text = len(words) > 0
    max_img_cov = max((im.covers_page_ratio for im in images), default=0.0)
    has_large_image = max_img_cov >= 0.45

    if not has_text and images:
        source_kind = "image_only" if max_img_cov < 0.85 else "scanned"
    elif not has_text and not images and not vectors:
        source_kind = "empty"
    elif has_text and (has_ocr_marker or invisible_ocr) and has_large_image:
        source_kind = "scanned"
    elif has_text and has_large_image:
        source_kind = "hybrid"
    else:
        source_kind = "born_digital"

    dw, dh = geom.display_size
    orientation = "landscape" if dw > dh * 1.05 else ("portrait" if dh > dw * 1.05 else "square")

    doc_types: list[str] = []
    signals: list[str] = []
    if _TAX_PATTERNS.search(full_text):
        doc_types.append("tax_document")
        signals.append("Matched US tax form identifier")
    if _FIN_PATTERNS.search(full_text):
        doc_types.append("financial_statement")
        signals.append("Matched accounting/financial statement vocabulary")
    if _INVOICE_PATTERNS.search(full_text):
        doc_types.append("invoice")
        signals.append("Matched invoice keywords")
    if _RECEIPT_PATTERNS.search(full_text):
        doc_types.append("receipt")
        signals.append("Matched receipt keywords")
    if _LETTER_PATTERNS.search(full_text):
        doc_types.append("letter")
        signals.append("Matched correspondence salutation/closing")
    if form_fields or ("____" in full_text and len(words) >= 6):
        doc_types.append("form")
        signals.append("Contains AcroForm widgets or fill-in blanks")
    # Table heuristic: >= 4 aligned numeric amounts or >= 6 grid vector lines
    amt_hits = len(_AMOUNT_RE.findall(full_text))
    h_lines = sum(1 for v in vectors if v.kind in ("line", "rect") and v.box.width > 0.15 and v.box.height < 0.02)
    v_lines = sum(1 for v in vectors if v.kind in ("line", "rect") and v.box.height > 0.10 and v.box.width < 0.02)
    if amt_hits >= 4 or (h_lines >= 3 and v_lines >= 2):
        doc_types.append("table")
        signals.append(f"Tabular cues: {amt_hits} amounts, {h_lines}H/{v_lines}V vectors")
    if _ENG_PATTERNS.search(full_text) or (len(vectors) >= 40 and len(words) < 60 and orientation == "landscape"):
        doc_types.append("engineering_drawing")
        signals.append("High vector-to-text density or CAD drawing cues")

    scripts = _detect_scripts(full_text)
    mixed_languages = len(scripts) >= 2

    conf = 0.92
    if defective_text or damaged_encoding:
        conf -= 0.25
    if source_kind in ("scanned", "image_only") and not has_text:
        conf -= 0.15

    return PageClassification(
        source_kind=source_kind,
        has_existing_ocr_layer=bool(has_ocr_marker or invisible_ocr),
        defective_text_layer=defective_text,
        damaged_encoding=damaged_encoding,
        is_rotated=geom.rotate != 0,
        orientation=orientation,
        is_multi_column=is_multi_col,
        estimated_columns=col_count,
        document_types=tuple(dict.fromkeys(doc_types)),
        mixed_languages=mixed_languages,
        detected_scripts=scripts,
        handwriting_suspected=handwriting_suspected,
        confidence=round(max(0.1, min(1.0, conf)), 4),
        signals=tuple(signals),
    )


def analyze_pdf(
    path: str,
    *,
    expected_sha256: str | None = None,
    options: AnalysisOptions | None = None,
    progress_cb: ProgressCallback = None,
    cancel: CancelToken = None,
) -> DocumentModel:
    """Analyze a PDF into a versioned, library-agnostic `DocumentModel` IR."""
    opts = options or AnalysisOptions()
    check_cancelled(cancel, "snapshot")
    try:
        data, file_sha = read_pdf_snapshot(path, operation="Document analysis")
    except OSError as exc:
        raise DocumentIntelligenceError("UNREADABLE_PDF", "Choose a readable regular PDF file.") from exc
    except ValueError as exc:
        msg = str(exc)
        code = "STALE_SNAPSHOT" if "changed" in msg.lower() else ("SIZE_LIMIT" if "128 MiB" in msg else "INVALID_PDF")
        raise DocumentIntelligenceError(code, msg) from exc

    if expected_sha256 and file_sha != expected_sha256.lower():
        raise DocumentIntelligenceError("STALE_SNAPSHOT", "The PDF changed before analysis started.")

    # Structural reader (pypdf) — rejects encrypted or corrupt PDFs immediately
    try:
        pypdf_reader = pypdf.PdfReader(BytesIO(data), strict=False)
    except Exception as exc:
        raise DocumentIntelligenceError("CORRUPT_PDF", "The selected PDF could not be parsed.") from exc
    if pypdf_reader.is_encrypted:
        raise DocumentIntelligenceError("ENCRYPTED_PDF", "Encrypted PDFs require a decrypted copy for analysis.")
    try:
        total_pages = len(pypdf_reader.pages)
    except Exception as exc:
        raise DocumentIntelligenceError("CORRUPT_PDF", "The selected PDF has an invalid page tree.") from exc
    if total_pages <= 0:
        raise DocumentIntelligenceError("CORRUPT_PDF", "The selected PDF has no pages.")
    if total_pages > opts.max_pages and opts.page_indices is None:
        raise DocumentIntelligenceError(
            "PAGE_LIMIT",
            f"PDF has {total_pages} pages, exceeding the analysis limit of {opts.max_pages}. Specify page_indices.",
        )

    try:
        page_labels = list(pypdf_reader.page_labels)
        if len(page_labels) != total_pages:
            page_labels = [str(i + 1) for i in range(total_pages)]
    except Exception:
        page_labels = [str(i + 1) for i in range(total_pages)]

    indices = list(opts.page_indices) if opts.page_indices is not None else list(range(total_pages))
    for idx in indices:
        if type(idx) is not int or not 0 <= idx < total_pages:
            raise DocumentIntelligenceError("INVALID_PAGE", f"Page index {idx} is out of range (0..{total_pages - 1}).")

    doc_warnings: list[str] = []
    pages_out: list[PageModel] = []
    appearance_budget = AppearanceReadBudget()

    from . import PDFIUM_LOCK
    with PDFIUM_LOCK, pdfplumber.open(BytesIO(data)) as plumber_doc, pdfium.PdfDocument(data) as pdfium_doc:
        if len(pdfium_doc) != total_pages:
            raise DocumentIntelligenceError("READER_MISMATCH", "PDF readers disagree about the document page count.")

        for step, p_idx in enumerate(indices):
            check_cancelled(cancel, f"analyzing_page_{p_idx + 1}")
            py_page = pypdf_reader.pages[p_idx]
            pl_page = plumber_doc.pages[p_idx]
            media, crop, rotate, user_unit, geom = _extract_page_geometry(py_page)
            dw, dh = geom.display_size
            page_warnings: list[str] = []

            has_wpt_ocr_marker = "/WPT_SearchableCopy" in py_page
            invisible_ocr, inv_ratio = _pdfium_invisible_text_ratio(pdfium_doc, p_idx)
            if has_wpt_ocr_marker or invisible_ocr:
                page_warnings.append("Page contains an existing invisible OCR text layer.")

            # Extract words with rich typography from pdfplumber (normalized to displayed CropBox)
            pw = float(pl_page.width) or max(dw, 1.0)
            ph = float(pl_page.height) or max(dh, 1.0)
            words: list[WordSpan] = []
            prov_default = "ocr" if (has_wpt_ocr_marker or invisible_ocr) else "extracted"
            if rotate in (90, 270):
                # PDFium character stream preserves word order regardless of /Rotate 90/270
                tp = pdfium_doc[p_idx].get_textpage()
                try:
                    n_chars = min(tp.count_chars(), MAX_CHARS_PER_PAGE)
                    buf_chars: list[str] = []
                    cur_box: list[float] | None = None
                    for ci in range(n_chars):
                        ch = tp.get_text_range(ci, 1)
                        if not ch or not ch.strip():
                            if buf_chars and cur_box is not None and len(words) < opts.max_words_per_page:
                                txt = "".join(buf_chars).strip()
                                if txt:
                                    words.append(
                                        WordSpan(
                                            word_id=f"p{p_idx}_w{len(words)}",
                                            text=txt,
                                            box=BBox(
                                                max(0.0, min(1.0, cur_box[0])),
                                                max(0.0, min(1.0, cur_box[1])),
                                                max(0.0, min(1.0, cur_box[2])),
                                                max(0.0, min(1.0, cur_box[3])),
                                            ),
                                            font=FontStyle(),
                                            provenance=prov_default,
                                            confidence=0.85 if prov_default == "ocr" else 1.0,
                                            engine="existing_ocr_layer" if prov_default == "ocr" else "native_pdf",
                                            is_invisible_ocr=(prov_default == "ocr"),
                                            char_count=len(txt),
                                        )
                                    )
                            buf_chars = []
                            cur_box = None
                            continue
                        l, b, r, t = tp.get_charbox(ci)
                        xs, ys = [], []
                        for ux, uy in ((l, b), (r, b), (r, t), (l, t)):
                            vx, vy = user_to_visual(geom, ux, uy)
                            xs.append(vx)
                            ys.append(vy)
                        cb = [min(xs), min(ys), max(xs), max(ys)]
                        cur_box = cb if cur_box is None else [
                            min(cur_box[0], cb[0]), min(cur_box[1], cb[1]),
                            max(cur_box[2], cb[2]), max(cur_box[3], cb[3]),
                        ]
                        buf_chars.append(ch)
                    if buf_chars and cur_box is not None and len(words) < opts.max_words_per_page:
                        txt = "".join(buf_chars).strip()
                        if txt:
                            words.append(
                                WordSpan(
                                    word_id=f"p{p_idx}_w{len(words)}",
                                    text=txt,
                                    box=BBox(
                                        max(0.0, min(1.0, cur_box[0])),
                                        max(0.0, min(1.0, cur_box[1])),
                                        max(0.0, min(1.0, cur_box[2])),
                                        max(0.0, min(1.0, cur_box[3])),
                                    ),
                                    font=FontStyle(),
                                    provenance=prov_default,
                                    confidence=0.85 if prov_default == "ocr" else 1.0,
                                    engine="existing_ocr_layer" if prov_default == "ocr" else "native_pdf",
                                    is_invisible_ocr=(prov_default == "ocr"),
                                    char_count=len(txt),
                                )
                            )
                finally:
                    tp.close()
            else:
                raw_words = pl_page.extract_words(
                    extra_attrs=["fontname", "size", "non_stroking_color"],
                    keep_blank_chars=False,
                    use_text_flow=False,
                    x_tolerance=3,
                    y_tolerance=3,
                ) or []
                if len(raw_words) > opts.max_words_per_page:
                    raw_words = raw_words[: opts.max_words_per_page]
                    page_warnings.append(f"Word extraction capped at {opts.max_words_per_page} words.")
                for wi, rw in enumerate(raw_words):
                    txt = str(rw.get("text", "")).strip()
                    if not txt:
                        continue
                    x0 = max(0.0, min(1.0, float(rw["x0"]) / pw))
                    y0 = max(0.0, min(1.0, float(rw["top"]) / ph))
                    x1 = max(x0, min(1.0, float(rw["x1"]) / pw))
                    y1 = max(y0, min(1.0, float(rw["bottom"]) / ph))
                    fname = str(rw.get("fontname") or "Unknown")
                    fsize = round(float(rw.get("size") or 10.0), 2)
                    weight, italic = _font_weight_italic(fname)
                    color_hex = _color_to_hex(rw.get("non_stroking_color"))
                    words.append(
                        WordSpan(
                            word_id=f"p{p_idx}_w{wi}",
                            text=txt,
                            box=BBox(x0, y0, x1, y1),
                            font=FontStyle(family=fname, size_pt=fsize, weight=weight, italic=italic, color_hex=color_hex),
                            provenance=prov_default,
                            confidence=0.85 if prov_default == "ocr" else 1.0,
                            engine="existing_ocr_layer" if prov_default == "ocr" else "native_pdf",
                            is_invisible_ocr=(prov_default == "ocr"),
                            char_count=len(txt),
                        )
                    )

            # Optional char spans
            char_spans: list[CharSpan] = []
            if opts.include_chars:
                for ch in (pl_page.chars or [])[:MAX_CHAR_SPANS_STORED]:
                    ct = str(ch.get("text", ""))
                    if not ct:
                        continue
                    fname = str(ch.get("fontname") or "Unknown")
                    weight, italic = _font_weight_italic(fname)
                    char_spans.append(
                        CharSpan(
                            text=ct,
                            box=BBox(
                                max(0.0, min(1.0, float(ch["x0"]) / pw)),
                                max(0.0, min(1.0, float(ch["top"]) / ph)),
                                max(0.0, min(1.0, float(ch["x1"]) / pw)),
                                max(0.0, min(1.0, float(ch["bottom"]) / ph)),
                            ),
                            font=FontStyle(
                                family=fname,
                                size_pt=round(float(ch.get("size") or 10.0), 2),
                                weight=weight,
                                italic=italic,
                                color_hex=_color_to_hex(ch.get("non_stroking_color")),
                            ),
                        )
                    )

            # Extract images
            images: list[ImageElement] = []
            for ii, im in enumerate((pl_page.images or [])[:200]):
                ix0 = max(0.0, min(1.0, float(im.get("x0", 0)) / pw))
                iy0 = max(0.0, min(1.0, float(im.get("top", 0)) / ph))
                ix1 = max(ix0, min(1.0, float(im.get("x1", 0)) / pw))
                iy1 = max(iy0, min(1.0, float(im.get("bottom", 0)) / ph))
                box = BBox(ix0, iy0, ix1, iy1)
                images.append(
                    ImageElement(
                        image_id=f"p{p_idx}_im{ii}",
                        box=box,
                        width_px=int(im.get("srcsize", (0, 0))[0] or 0) if isinstance(im.get("srcsize"), (list, tuple)) else 0,
                        height_px=int(im.get("srcsize", (0, 0))[1] or 0) if isinstance(im.get("srcsize"), (list, tuple)) else 0,
                        color_space=str(im.get("colorspace", "unknown")),
                        bits_per_component=int(im.get("bits", 8) or 8),
                        covers_page_ratio=round(box.width * box.height, 4),
                    )
                )

            # Extract bounded vector drawings (lines, rects, curves)
            vectors: list[VectorElement] = []
            v_budget = opts.max_vectors_per_page
            for li, ln in enumerate((pl_page.lines or [])[:v_budget]):
                vectors.append(
                    VectorElement(
                        vector_id=f"p{p_idx}_vl{li}",
                        kind="line",
                        box=BBox(
                            max(0.0, min(1.0, float(ln["x0"]) / pw)),
                            max(0.0, min(1.0, float(ln["top"]) / ph)),
                            max(0.0, min(1.0, float(ln["x1"]) / pw)),
                            max(0.0, min(1.0, float(ln["bottom"]) / ph)),
                        ),
                        stroke_color=_color_to_hex(ln.get("stroking_color")),
                        line_width=round(float(ln.get("linewidth") or 1.0), 2),
                    )
                )
            rem_v = max(0, v_budget - len(vectors))
            for ri, rc in enumerate((pl_page.rects or [])[:rem_v]):
                vectors.append(
                    VectorElement(
                        vector_id=f"p{p_idx}_vr{ri}",
                        kind="rect",
                        box=BBox(
                            max(0.0, min(1.0, float(rc["x0"]) / pw)),
                            max(0.0, min(1.0, float(rc["top"]) / ph)),
                            max(0.0, min(1.0, float(rc["x1"]) / pw)),
                            max(0.0, min(1.0, float(rc["bottom"]) / ph)),
                        ),
                        stroke_color=_color_to_hex(rc.get("stroking_color")),
                        fill_color=_color_to_hex(rc.get("non_stroking_color")) if rc.get("fill") else None,
                        line_width=round(float(rc.get("linewidth") or 1.0), 2),
                    )
                )
            rem_v = max(0, v_budget - len(vectors))
            for ci, cv in enumerate((pl_page.curves or [])[:rem_v]):
                vectors.append(
                    VectorElement(
                        vector_id=f"p{p_idx}_vc{ci}",
                        kind="curve",
                        box=BBox(
                            max(0.0, min(1.0, float(cv["x0"]) / pw)),
                            max(0.0, min(1.0, float(cv["top"]) / ph)),
                            max(0.0, min(1.0, float(cv["x1"]) / pw)),
                            max(0.0, min(1.0, float(cv["bottom"]) / ph)),
                        ),
                        stroke_color=_color_to_hex(cv.get("stroking_color")),
                        line_width=round(float(cv.get("linewidth") or 1.0), 2),
                    )
                )

            annots, form_fields = _extract_annotations_and_fields(py_page, geom, p_idx, appearance_budget)
            full_text = " ".join(w.text for w in words)
            damaged_enc, defective_txt, enc_warns = _detect_encoding_defects(full_text)
            page_warnings.extend(enc_warns)

            is_multi_col, col_count = _estimate_columns(words)
            lines, blocks, headers, footers = _group_words_to_lines_and_blocks(words, p_idx, is_multi_col)

            handwriting = False
            if opts.detect_handwriting and not words and images:
                handwriting = _estimate_handwriting_from_scan(pdfium_doc, p_idx, geom)

            classification = _classify_page(
                geom=geom,
                words=words,
                images=images,
                vectors=vectors,
                form_fields=form_fields,
                has_ocr_marker=has_wpt_ocr_marker,
                invisible_ocr=invisible_ocr,
                damaged_encoding=damaged_enc,
                defective_text=defective_txt,
                is_multi_col=is_multi_col,
                col_count=col_count,
                handwriting_suspected=handwriting,
            )

            pages_out.append(
                PageModel(
                    page_index=p_idx,
                    page_number=p_idx + 1,
                    page_label=str(page_labels[p_idx] or (p_idx + 1)),
                    width_pt=round(dw * user_unit, 2),
                    height_pt=round(dh * user_unit, 2),
                    media_box=media,
                    crop_box=crop,
                    rotation=rotate,
                    user_unit=user_unit,
                    coordinate_transform={
                        "origin": "top_left_displayed_cropbox",
                        "normalizedRange": [0.0, 1.0],
                        "cropBox": list(crop),
                        "rotate": rotate,
                        "userUnit": user_unit,
                    },
                    classification=classification,
                    blocks=blocks,
                    lines=lines,
                    words=tuple(words),
                    chars=tuple(char_spans),
                    images=tuple(images),
                    vectors=tuple(vectors),
                    tables=(),
                    form_fields=form_fields,
                    annotations=annots,
                    headers=headers,
                    footers=footers,
                    reading_order_ids=tuple(b.block_id for b in blocks),
                    confidence=classification.confidence,
                    warnings=tuple(page_warnings),
                    source_ref=SourceRef(
                        file_sha256=file_sha,
                        page_index=p_idx,
                        page_number=p_idx + 1,
                        box=BBox(0.0, 0.0, 1.0, 1.0),
                        provenance="ocr" if classification.has_existing_ocr_layer else "extracted",
                        confidence=classification.confidence,
                        engine="document_intelligence.analyzer",
                    ),
                )
            )
            emit_progress(progress_cb, step + 1, len(indices), "analyzing_pages")

    # Verify snapshot did not change during analysis (TOCTOU guard)
    if read_pdf_snapshot(path, operation="Document analysis")[1] != file_sha:
        raise DocumentIntelligenceError("STALE_SNAPSHOT", "The PDF changed during analysis.")

    # Roll up document-level kind & primary categories
    kinds = {p.classification.source_kind for p in pages_out}
    if kinds == {"born_digital"}:
        doc_kind = "born_digital"
    elif kinds <= {"scanned", "image_only"}:
        doc_kind = "scanned" if "scanned" in kinds else "image_only"
    elif kinds == {"empty"}:
        doc_kind = "empty"
    else:
        doc_kind = "hybrid"

    cat_counts: Counter[str] = Counter()
    for p in pages_out:
        for dt in p.classification.document_types:
            cat_counts[dt] += 1
    primary_cats = tuple(cat for cat, _ in cat_counts.most_common(6))

    return DocumentModel(
        schema_version=IR_SCHEMA_VERSION,
        file_sha256=file_sha,
        page_count=total_pages,
        document_kind=doc_kind,
        primary_categories=primary_cats,
        pages=tuple(pages_out),
        warnings=tuple(doc_warnings),
        metadata={"analyzedPageCount": len(pages_out)},
    )
