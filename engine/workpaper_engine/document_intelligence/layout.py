"""Milestone 3 — Document Layout Reconstruction Engine.

Reconstructs 23 semantic document element types, multi-column logical reading
order, hyphenated-word joining, cross-page paragraph continuation, repeated
headers/footers, typography & font substitution recommendations, and all 5
extraction modes from the library-agnostic `DocumentModel` IR.

Strict distinction between extracted content (`provenance="extracted"`) and
inferred structure (`provenance="inferred"`): visual proximity alone is never
reported as verified semantic proof.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
import math
import re
from typing import Any

from .ir import BBox, DocumentModel, FontStyle, LineSpan, PageModel, SourceRef, TextBlock

ELEMENT_TYPES = (
    "title",
    "heading",
    "subheading",
    "paragraph",
    "bullet_list",
    "numbered_list",
    "footnote",
    "endnote",
    "header",
    "footer",
    "page_number",
    "sidebar",
    "caption",
    "image",
    "figure",
    "equation",
    "column",
    "table",
    "signature",
    "stamp",
    "form_label",
    "checkbox",
    "decorative",
)

EXTRACTION_MODES = (
    "exact_visual",
    "logical_reading_order",
    "plain_text",
    "structured_document",
    "accessibility_reading_order",
)

_BULLET_RE = re.compile(r"^\s*(?:[•·▪◦‣–—\-\*]|\(cid:127\))\s+\S")
_NUMBERED_RE = re.compile(r"^\s*(?:\(?\d{1,3}[\.\)]|[a-zA-Z][\.\)]|[ivxlcdm]+[\.\)])\s+\S")
_PAGE_NUM_RE = re.compile(r"^\s*(?:page\s*)?\d{1,5}(?:\s*(?:of|/)\s*\d{1,5})?\s*$", re.IGNORECASE)
_FOOTNOTE_RE = re.compile(r"^\s*(?:\[\d{1,3}\]|\(\d{1,3}\)|\d{1,2}\s+[A-Z]|[*†‡])\s*\S")
_CAPTION_RE = re.compile(r"^\s*(?:figure|fig\.?|table|exhibit|schedule|chart)\s+\d+[A-Za-z]?\s*[:.\-–]", re.IGNORECASE)
_EQUATION_RE = re.compile(r"(?:[=≈≤≥∑∫√±×÷].*[+\-*/^=]|^[A-Za-z]\([A-Za-z0-9,]+\)\s*=)")
_SIGNATURE_RE = re.compile(r"(?:signature|signed\s+by|authorized\s+officer|preparer\s+signature|/s/)", re.IGNORECASE)
_STAMP_RE = re.compile(r"\b(?:DRAFT|CONFIDENTIAL|APPROVED|PAID|VOID|COPY|FINAL|RECEIVED|REVIEWED)\b")
_CHECKBOX_RE = re.compile(r"^\s*(?:[\[\(]\s*[xX✓✔ ]?\s*[\]\)]|[☐☑☒□■])\s*")
_FORM_LABEL_RE = re.compile(r"(?:_{4,}|:\s*$)")

_FONT_SUBSTITUTIONS = {
    "helvetica": {"macOS": "Helvetica Neue", "Windows": "Arial", "openSource": "Liberation Sans / Inter"},
    "arial": {"macOS": "Arial / Helvetica Neue", "Windows": "Arial", "openSource": "Liberation Sans / Inter"},
    "times": {"macOS": "Times New Roman", "Windows": "Times New Roman", "openSource": "Liberation Serif"},
    "courier": {"macOS": "Menlo / Courier New", "Windows": "Consolas / Courier New", "openSource": "JetBrains Mono"},
    "calibri": {"macOS": "Helvetica Neue / Carlito", "Windows": "Calibri", "openSource": "Carlito / Inter"},
    "georgia": {"macOS": "Georgia", "Windows": "Georgia", "openSource": "DejaVu Serif"},
    "cambria": {"macOS": "Georgia / Caladea", "Windows": "Cambria", "openSource": "Caladea"},
}


@dataclass(frozen=True)
class LayoutElement:
    element_id: str
    page_index: int
    page_number: int
    element_type: str  # One of ELEMENT_TYPES
    text: str
    box: BBox
    reading_order: int
    column_index: int
    indent_level: int
    font: FontStyle | None
    heading_level: int | None  # 1, 2, 3 for titles/headings/subheadings
    provenance: str  # "extracted" | "ocr" | "inferred"
    confidence: float
    source_ref: SourceRef
    continued_from_id: str | None = None
    continued_to_id: str | None = None
    alt_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SpatialRelation:
    source_id: str
    target_id: str
    relation: str  # "caption_of" | "label_for" | "continues_to" | "inside_column" | "above"
    confidence: float
    provenance: str = "inferred"


@dataclass(frozen=True)
class ReconstructedPage:
    page_index: int
    page_number: int
    column_count: int
    elements: tuple[LayoutElement, ...]
    spatial_relations: tuple[SpatialRelation, ...]
    repeated_header_ids: tuple[str, ...]
    repeated_footer_ids: tuple[str, ...]


@dataclass(frozen=True)
class ReconstructedDocument:
    schema_version: str
    file_sha256: str
    page_count: int
    pages: tuple[ReconstructedPage, ...]
    cross_page_continuations: tuple[tuple[str, str], ...]
    font_recommendations: list[dict[str, str]]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def join_hyphenated_lines(lines: list[str]) -> str:
    """Reconstruct hyphenated words split across line breaks cleanly."""
    if not lines:
        return ""
    out = lines[0].rstrip()
    for nxt in lines[1:]:
        nxt_clean = nxt.lstrip()
        if not nxt_clean:
            continue
        if (
            len(out) >= 3
            and out.endswith("-")
            and not out.endswith("--")
            and out[-2].isalpha()
            and nxt_clean[0].islower()
        ):
            out = out[:-1] + nxt_clean
        else:
            out = out + " " + nxt_clean
    return out


def recommend_font_substitutions(doc: DocumentModel) -> list[dict[str, str]]:
    """Produce cross-platform font substitution recommendations for every font used in the PDF."""
    seen: set[str] = set()
    recs: list[dict[str, str]] = []
    for p in doc.pages:
        for w in p.words:
            raw = w.font.family
            # Strip PDF subset prefix like "ABCDEF+"
            clean = raw.split("+", 1)[-1] if "+" in raw else raw
            if clean in seen:
                continue
            seen.add(clean)
            low = clean.lower()
            matched = None
            for key, mapping in _FONT_SUBSTITUTIONS.items():
                if key in low:
                    matched = mapping
                    break
            if matched is None:
                matched = {"macOS": "Helvetica Neue", "Windows": "Segoe UI / Arial", "openSource": "Inter / Liberation Sans"}
            recs.append({"pdfFont": clean, **matched})
    return recs


def _detect_repeated_chrome(doc: DocumentModel) -> tuple[set[str], set[str]]:
    if len(doc.pages) < 2:
        return set(), set()
    thresh = max(2, math.ceil(len(doc.pages) * 0.4))
    top_counts: Counter[str] = Counter()
    bot_counts: Counter[str] = Counter()
    for p in doc.pages:
        top_seen = {re.sub(r"\d+", "#", b.text.strip().lower()) for b in p.blocks if b.box.y1 <= 0.11}
        bot_seen = {re.sub(r"\d+", "#", b.text.strip().lower()) for b in p.blocks if b.box.y0 >= 0.89}
        for s in top_seen:
            if s:
                top_counts[s] += 1
        for s in bot_seen:
            if s:
                bot_counts[s] += 1
    rep_headers = {s for s, c in top_counts.items() if c >= thresh}
    rep_footers = {s for s, c in bot_counts.items() if c >= thresh}
    return rep_headers, rep_footers


def _classify_block_role(
    blk: TextBlock,
    page: PageModel,
    median_font_pt: float,
    rep_headers: set[str],
    rep_footers: set[str],
    is_last_page: bool,
) -> tuple[str, int | None, float]:
    """Classify a TextBlock into one of the 23 semantic element types."""
    txt = blk.text.strip()
    norm = re.sub(r"\d+", "#", txt.lower())
    first_line = blk.lines[0] if blk.lines else None
    fsize = first_line.font.size_pt if first_line else median_font_pt
    fweight = first_line.font.weight if first_line else "normal"

    # Page numbers
    if (blk.box.y0 >= 0.88 or blk.box.y1 <= 0.10) and _PAGE_NUM_RE.fullmatch(txt):
        return "page_number", None, 0.95

    # Repeated headers & footers (large non-repeated bold text at top of page is a document title, not running chrome!)
    if blk.box.y1 <= 0.11 and (norm in rep_headers or (blk.role == "header" and fsize < median_font_pt * 1.25)):
        return "header", None, 0.92
    if blk.box.y0 >= 0.89 and (norm in rep_footers or blk.role == "footer"):
        return "footer", None, 0.92

    # Footnotes & endnotes
    if blk.box.y0 >= 0.78 and fsize <= median_font_pt * 0.90 and _FOOTNOTE_RE.match(txt):
        return ("endnote" if is_last_page and "endnote" in txt.lower() else "footnote"), None, 0.82
    if is_last_page and re.match(r"^\s*endnotes?\b", txt, re.IGNORECASE):
        return "endnote", None, 0.85

    # Stamps (short uppercase standalone callout)
    if len(txt) <= 24 and txt.isupper() and _STAMP_RE.fullmatch(txt):
        return "stamp", None, 0.86

    # Checkboxes & form labels
    if _CHECKBOX_RE.match(txt):
        return "checkbox", None, 0.88
    if _SIGNATURE_RE.search(txt) and len(txt) <= 80:
        return "signature", None, 0.84
    if _FORM_LABEL_RE.search(txt) and len(txt) <= 90 and len(blk.lines) <= 2:
        return "form_label", None, 0.78

    # Captions (typically near an image or starting with Figure/Table/Exhibit)
    if _CAPTION_RE.match(txt):
        return "caption", None, 0.88

    # Equations
    if len(blk.lines) <= 2 and _EQUATION_RE.search(txt) and len(txt) <= 90:
        return "equation", None, 0.78

    # Titles & large headings take precedence over numbered-list syntax (e.g. "1. Executive Overview" at 13pt bold)
    if len(blk.lines) <= 2 and fsize >= median_font_pt * 1.45:
        return ("title" if blk.box.y0 < 0.30 else "heading"), (1 if blk.box.y0 < 0.30 else 2), 0.90
    if len(blk.lines) <= 2 and fsize >= median_font_pt * 1.18:
        return "heading", 2, 0.87

    # Bulleted & numbered lists
    if _BULLET_RE.match(txt):
        return "bullet_list", None, 0.93
    if _NUMBERED_RE.match(txt) and len(txt) > 4:
        return "numbered_list", None, 0.90

    # Sidebars (narrow box pinned to far left or far right margin in a non-symmetric layout)
    if blk.box.width <= 0.28 and (blk.box.x0 >= 0.70 or blk.box.x1 <= 0.30) and not page.classification.is_multi_column and len(blk.lines) >= 2:
        return "sidebar", None, 0.74

    # Table-versus-prose discrimination: multiple aligned numeric columns on 2+ lines
    if len(blk.lines) >= 2:
        tab_like_lines = 0
        for ln in blk.lines:
            if len(ln.words) >= 3:
                gaps = [ln.words[i + 1].box.x0 - ln.words[i].box.x1 for i in range(len(ln.words) - 1)]
                if any(g >= 0.06 for g in gaps):
                    tab_like_lines += 1
        if tab_like_lines >= 2 and tab_like_lines >= len(blk.lines) * 0.6:
            return "table", None, 0.80

    # Bold subheadings at body size
    if len(blk.lines) <= 2 and fweight == "bold" and fsize >= median_font_pt * 1.02 and len(txt) <= 100:
        return "subheading", 3, 0.85

    return "paragraph", None, 0.90


def _order_blocks_reading_order(blocks: list[TextBlock], is_multi_column: bool) -> list[TextBlock]:
    """Sequence blocks in logical reading order (top chrome -> columns left-to-right -> bottom chrome)."""
    if not blocks:
        return []
    top_chrome = sorted([b for b in blocks if b.box.y1 <= 0.11], key=lambda b: (b.box.y0, b.box.x0))
    bot_chrome = sorted([b for b in blocks if b.box.y0 >= 0.89], key=lambda b: (b.box.y0, b.box.x0))
    body = [b for b in blocks if b.box.y1 > 0.11 and b.box.y0 < 0.89]

    if not is_multi_column:
        body_ordered = sorted(body, key=lambda b: (b.box.y0, b.box.x0))
    else:
        # Full-width spans (e.g. titles) stay at top before splitting left column -> right column
        full_top = sorted([b for b in body if b.box.width >= 0.60 and b.box.y0 < 0.30], key=lambda b: b.box.y0)
        rest = [b for b in body if b not in full_top]
        left_col = sorted([b for b in rest if b.box.cx < 0.5], key=lambda b: (b.box.y0, b.box.x0))
        right_col = sorted([b for b in rest if b.box.cx >= 0.5], key=lambda b: (b.box.y0, b.box.x0))
        body_ordered = full_top + left_col + right_col

    return top_chrome + body_ordered + bot_chrome


def reconstruct_layout(doc: DocumentModel) -> ReconstructedDocument:
    """Reconstruct rich semantic layout, reading order, and cross-page continuations."""
    rep_headers, rep_footers = _detect_repeated_chrome(doc)
    reconstructed_pages: list[ReconstructedPage] = []
    # Temporary mutable lists to link cross-page paragraph continuations
    page_elem_lists: list[list[LayoutElement]] = []
    page_rels_lists: list[list[SpatialRelation]] = []
    page_rep_h: list[list[str]] = []
    page_rep_f: list[list[str]] = []

    for p_pos, page in enumerate(doc.pages):
        font_sizes = sorted(w.font.size_pt for w in page.words if w.font.size_pt > 0)
        median_pt = font_sizes[len(font_sizes) // 2] if font_sizes else 10.0
        left_margins = [b.box.x0 for b in page.blocks if 0.11 < b.box.y0 < 0.89]
        base_indent = min(left_margins) if left_margins else 0.08

        ordered_blocks = _order_blocks_reading_order(list(page.blocks), page.classification.is_multi_column)
        elems: list[LayoutElement] = []
        rels: list[SpatialRelation] = []
        rh_ids: list[str] = []
        rf_ids: list[str] = []

        is_last = p_pos == len(doc.pages) - 1
        for order_idx, blk in enumerate(ordered_blocks):
            etype, hlevel, conf = _classify_block_role(blk, page, median_pt, rep_headers, rep_footers, is_last)
            reconstructed_text = (
                join_hyphenated_lines([ln.text for ln in blk.lines])
                if etype in ("paragraph", "bullet_list", "numbered_list", "footnote", "endnote", "sidebar", "caption")
                else blk.text
            )
            indent_lvl = max(0, int(round((blk.box.x0 - base_indent) / 0.035))) if blk.column_index == 0 else 0
            el_id = f"p{page.page_index}_e{len(elems)}"
            el = LayoutElement(
                element_id=el_id,
                page_index=page.page_index,
                page_number=page.page_number,
                element_type=etype,
                text=reconstructed_text,
                box=blk.box,
                reading_order=order_idx,
                column_index=blk.column_index,
                indent_level=indent_lvl,
                font=blk.lines[0].font if blk.lines else None,
                heading_level=hlevel,
                provenance=blk.provenance,
                confidence=round(min(conf, blk.confidence), 4),
                source_ref=SourceRef(
                    file_sha256=doc.file_sha256,
                    page_index=page.page_index,
                    page_number=page.page_number,
                    box=blk.box,
                    provenance=blk.provenance,
                    confidence=round(min(conf, blk.confidence), 4),
                    engine="document_intelligence.layout",
                ),
            )
            elems.append(el)
            if etype == "header":
                rh_ids.append(el_id)
            elif etype == "footer":
                rf_ids.append(el_id)

        # Add image/figure & decorative vector elements
        for im in page.images:
            el_id = f"p{page.page_index}_e{len(elems)}"
            is_fig = im.covers_page_ratio >= 0.05 and im.covers_page_ratio < 0.85
            elems.append(
                LayoutElement(
                    element_id=el_id,
                    page_index=page.page_index,
                    page_number=page.page_number,
                    element_type="figure" if is_fig else "image",
                    text="",
                    box=im.box,
                    reading_order=len(elems),
                    column_index=0,
                    indent_level=0,
                    font=None,
                    heading_level=None,
                    provenance="extracted",
                    confidence=0.95,
                    source_ref=SourceRef(
                        file_sha256=doc.file_sha256,
                        page_index=page.page_index,
                        page_number=page.page_number,
                        box=im.box,
                        provenance="extracted",
                        confidence=0.95,
                        engine="document_intelligence.layout",
                    ),
                    alt_text=f"Embedded image ({im.width_px}x{im.height_px}px) on page {page.page_number}",
                )
            )

        # Decorative horizontal dividers (thin wide lines without intersecting text)
        deco_count = 0
        for vec in page.vectors:
            if vec.kind == "line" and vec.box.width >= 0.45 and vec.box.height <= 0.005 and deco_count < 10:
                if not any(e.box.intersects(vec.box) for e in elems if e.element_type == "table"):
                    elems.append(
                        LayoutElement(
                            element_id=f"p{page.page_index}_e{len(elems)}",
                            page_index=page.page_index,
                            page_number=page.page_number,
                            element_type="decorative",
                            text="",
                            box=vec.box,
                            reading_order=len(elems),
                            column_index=0,
                            indent_level=0,
                            font=None,
                            heading_level=None,
                            provenance="inferred",
                            confidence=0.75,
                            source_ref=SourceRef(
                                file_sha256=doc.file_sha256,
                                page_index=page.page_index,
                                page_number=page.page_number,
                                box=vec.box,
                                provenance="inferred",
                                confidence=0.75,
                                engine="document_intelligence.layout",
                            ),
                        )
                    )
                    deco_count += 1

        # Infer caption -> figure/table proximity relations explicitly as provenance="inferred"
        visual_targets = [e for e in elems if e.element_type in ("figure", "image", "table")]
        for cap in [e for e in elems if e.element_type == "caption"]:
            if visual_targets:
                nearest = min(visual_targets, key=lambda t: abs(t.box.cy - cap.box.cy))
                if abs(nearest.box.cy - cap.box.cy) <= 0.25:
                    rels.append(
                        SpatialRelation(
                            source_id=cap.element_id,
                            target_id=nearest.element_id,
                            relation="caption_of",
                            confidence=0.72,
                            provenance="inferred",
                        )
                    )

        page_elem_lists.append(elems)
        page_rels_lists.append(rels)
        page_rep_h.append(rh_ids)
        page_rep_f.append(rf_ids)

    # Cross-page paragraph continuation detection
    continuations: list[tuple[str, str]] = []
    for i in range(len(page_elem_lists) - 1):
        prev_body = [e for e in page_elem_lists[i] if e.element_type == "paragraph"]
        next_body = [e for e in page_elem_lists[i + 1] if e.element_type == "paragraph"]
        if not prev_body or not next_body:
            continue
        last_p = prev_body[-1]
        first_p = next_body[0]
        ends_open = bool(last_p.text) and last_p.text[-1] not in ".!?:;\"')"
        starts_cont = bool(first_p.text) and (first_p.text[0].islower() or first_p.text.startswith((",", ";", "and ", "or ")))
        if ends_open and starts_cont:
            continuations.append((last_p.element_id, first_p.element_id))
            # Update links cleanly
            idx_last = page_elem_lists[i].index(last_p)
            idx_first = page_elem_lists[i + 1].index(first_p)
            page_elem_lists[i][idx_last] = LayoutElement(**{**asdict(last_p), "box": last_p.box, "font": last_p.font, "source_ref": last_p.source_ref, "continued_to_id": first_p.element_id})
            page_elem_lists[i + 1][idx_first] = LayoutElement(**{**asdict(first_p), "box": first_p.box, "font": first_p.font, "source_ref": first_p.source_ref, "continued_from_id": last_p.element_id})
            page_rels_lists[i].append(
                SpatialRelation(
                    source_id=last_p.element_id,
                    target_id=first_p.element_id,
                    relation="continues_to",
                    confidence=0.82,
                    provenance="inferred",
                )
            )

    for i, page in enumerate(doc.pages):
        reconstructed_pages.append(
            ReconstructedPage(
                page_index=page.page_index,
                page_number=page.page_number,
                column_count=page.classification.estimated_columns,
                elements=tuple(page_elem_lists[i]),
                spatial_relations=tuple(page_rels_lists[i]),
                repeated_header_ids=tuple(page_rep_h[i]),
                repeated_footer_ids=tuple(page_rep_f[i]),
            )
        )

    return ReconstructedDocument(
        schema_version=doc.schema_version,
        file_sha256=doc.file_sha256,
        page_count=doc.page_count,
        pages=tuple(reconstructed_pages),
        cross_page_continuations=tuple(continuations),
        font_recommendations=recommend_font_substitutions(doc),
    )


def extract_by_mode(doc: DocumentModel, layout_doc: ReconstructedDocument, mode: str) -> Any:
    """Export document content in any of the 5 supported extraction modes."""
    if mode not in EXTRACTION_MODES:
        raise ValueError(f"Unsupported extraction mode: {mode}. Choose one of {EXTRACTION_MODES}.")

    if mode == "structured_document":
        return layout_doc.to_dict()

    if mode == "exact_visual":
        # Project each page's words onto a fixed-width monospace grid preserving visual alignment
        cols = 110
        page_renders: list[str] = []
        for page in doc.pages:
            lines_out: list[str] = []
            for ln in sorted(page.lines, key=lambda l: l.box.cy):
                buf = [" "] * cols
                for w in ln.words:
                    pos = max(0, min(cols - 1, int(round(w.box.x0 * (cols - 1)))))
                    for k, ch in enumerate(w.text):
                        if pos + k < cols:
                            buf[pos + k] = ch
                lines_out.append("".join(buf).rstrip())
            page_renders.append(f"=== Page {page.page_number} ===\n" + "\n".join(lines_out))
        return "\n\n".join(page_renders)

    if mode == "logical_reading_order":
        skip_ids: set[str] = set()
        by_id = {e.element_id: e for p in layout_doc.pages for e in p.elements}
        chunks: list[str] = []
        for p in layout_doc.pages:
            for e in p.elements:
                if e.element_id in skip_ids or e.element_type in ("header", "footer", "page_number", "decorative", "image", "figure"):
                    continue
                text = e.text
                cur = e
                while cur.continued_to_id and cur.continued_to_id in by_id:
                    nxt = by_id[cur.continued_to_id]
                    skip_ids.add(nxt.element_id)
                    text = join_hyphenated_lines([text, nxt.text])
                    cur = nxt
                if text.strip():
                    chunks.append(text.strip())
        return "\n\n".join(chunks)

    if mode == "plain_text":
        lines = []
        for p in layout_doc.pages:
            for e in p.elements:
                if e.text.strip():
                    lines.append(e.text.strip())
        return "\n".join(lines)

    # accessibility_reading_order
    a11y_blocks: list[dict[str, Any]] = []
    footnotes: list[dict[str, Any]] = []
    for p in layout_doc.pages:
        for e in p.elements:
            if e.element_type in ("header", "footer", "page_number", "decorative"):
                continue
            item = {
                "elementId": e.element_id,
                "pageNumber": e.page_number,
                "role": f"H{e.heading_level}" if e.heading_level else e.element_type,
                "text": e.text or e.alt_text,
                "altText": e.alt_text if e.element_type in ("image", "figure") else None,
                "sourceRef": e.source_ref.to_dict(),
            }
            if e.element_type in ("footnote", "endnote"):
                footnotes.append(item)
            else:
                a11y_blocks.append(item)
    return {"readingOrder": a11y_blocks, "notes": footnotes}
