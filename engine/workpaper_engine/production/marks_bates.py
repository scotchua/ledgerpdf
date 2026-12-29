"""Phase 3: Headers, footers, watermarks, Bates numbering, templates, marked-content update/remove, collision detection (Milestones 31-45)."""

from __future__ import annotations

from base64 import b64encode
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any
from uuid import uuid4

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream
from PIL import Image
import pypdfium2 as pdfium
import reportlab
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from .common import (
    ProductionRefusal,
    effective_box,
    effective_rotate,
    extract_all_text,
    has_embedded_session,
    open_pdf_bytes,
    parse_page_ranges,
    publish_new_bytes,
    publish_output_pdf,
    read_authorized_file_bytes,
    read_snapshot,
    refuse_if_signed,
    render_page_rgb,
    safe_output_dir,
    save_pdf_bytes,
    validate_safe_filename,
)

_MARK_TAG = Name("/Artifact")
_MARK_PROP_KEY = "LedgerPDFProductionMark"
_MARK_KIND_KEY = "LPProdMarkKind"
_PLACEHOLDER_RE = re.compile(r"\{(page|total|filename|date|section|bates)\}")
_BUNDLED_FONT_DIR = (
    Path(getattr(sys, "_MEIPASS", "")) / "reportlab" / "fonts"
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")
    else Path(reportlab.__file__).parent / "fonts"
)
_BUNDLED_FONT_MAP = {
    "Helvetica": ("LPVera", "Vera.ttf"),
    "Helvetica-Bold": ("LPVeraBd", "VeraBd.ttf"),
    "Helvetica-Oblique": ("LPVeraIt", "VeraIt.ttf"),
    "Helvetica-BoldOblique": ("LPVeraBI", "VeraBI.ttf"),
    "Times-Roman": ("LPVera", "Vera.ttf"),
    "Times-Bold": ("LPVeraBd", "VeraBd.ttf"),
    "Courier": ("LPVera", "Vera.ttf"),
    "Courier-Bold": ("LPVeraBd", "VeraBd.ttf"),
}
_REGISTERED_BUNDLED_FONTS: set[str] = set()


def _ensure_bundled_font(preferred_font: str) -> str:
    """P9/P12: Register and return an embedded TrueType font shipped with ReportLab (no system/app-dir dependency)."""
    reg_name, filename = _BUNDLED_FONT_MAP.get(preferred_font, ("LPVera", "Vera.ttf"))
    if reg_name not in _REGISTERED_BUNDLED_FONTS:
        fpath = _BUNDLED_FONT_DIR / filename
        if not fpath.is_file():
            fpath = _BUNDLED_FONT_DIR / "Vera.ttf"
            reg_name = "LPVera"
        pdfmetrics.registerFont(TTFont(reg_name, str(fpath)))
        _REGISTERED_BUNDLED_FONTS.add(reg_name)
    return reg_name


def _validate_printable_text(text: str, font_reg_name: str) -> None:
    """P9: Refuse text containing glyphs absent from the embedded font instead of drawing black boxes."""
    if not text:
        return
    font_obj = pdfmetrics.getFont(font_reg_name)
    cmap = getattr(getattr(font_obj, "face", None), "charToGlyph", None) or {}
    bad: list[str] = []
    for ch in text:
        if ch.isspace():
            continue
        if ord(ch) not in cmap:
            bad.append(f"{ch!r} (U+{ord(ch):04X})")
            if len(bad) >= 5:
                break
    if bad:
        raise ProductionRefusal(
            "UNPRINTABLE_TEXT",
            f"Bundled embedded font cannot draw character(s): {', '.join(bad)}. Replace them with supported characters.",
        )


def _pick_font_for_text(text: str, preferred_font: str) -> str:
    """P9/P12: Always use bundled embedded Vera TTF and refuse unsupported glyphs."""
    reg_name = _ensure_bundled_font(preferred_font)
    _validate_printable_text(text, reg_name)
    return reg_name


def _hex_to_rgb(color: str) -> tuple[float, float, float]:
    c = (color or "#333333").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        return (0.2, 0.2, 0.2)
    try:
        return (int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0)
    except ValueError:
        return (0.2, 0.2, 0.2)


def _expand_placeholders(text: str, *, page_num: int, total_pages: int, filename: str, section: str, date_str: str, bates_str: str) -> str:
    values = {
        "page": str(page_num),
        "total": str(total_pages),
        "filename": filename,
        "date": date_str,
        "section": section,
        "bates": bates_str,
    }
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text or "")


def _build_overlay_pdf_bytes(
    *,
    width_pt: float,
    height_pt: float,
    header_footer: dict[str, Any] | None,
    watermark: dict[str, Any] | None,
    watermark_image_bytes: bytes | None = None,
    page_num: int,
    total_pages: int,
    filename: str,
    section: str,
    date_str: str,
    bates_str: str,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate one transparent overlay page PDF plus exact drawn mark bounding boxes for collision checks."""
    buf = BytesIO()
    init_font = _ensure_bundled_font("Helvetica")
    c = canvas.Canvas(buf, pagesize=(width_pt, height_pt), invariant=1, initialFontName=init_font)
    boxes: list[dict[str, Any]] = []

    if header_footer:
        font_name = str(header_footer.get("fontName", "Helvetica"))
        if font_name not in ("Helvetica", "Helvetica-Bold", "Times-Roman", "Times-Bold", "Courier", "Courier-Bold"):
            font_name = "Helvetica"
        font_size = max(5.0, min(36.0, float(header_footer.get("fontSize", 8.5))))
        color_rgb = _hex_to_rgb(str(header_footer.get("color", "#333333")))
        margin_x = max(12.0, float(header_footer.get("marginX", 36.0)))
        margin_y = max(10.0, float(header_footer.get("marginY", 22.0)))
        line_gap = font_size * 1.25
        c.setFont(_ensure_bundled_font(font_name), font_size)
        c.setFillColorRGB(*color_rgb)

        for band in ("header", "footer"):
            band_cfg = header_footer.get(band) or {}
            for slot in ("left", "center", "right"):
                raw = str(band_cfg.get(slot, "") or "")
                if not raw:
                    continue
                lines = [
                    _expand_placeholders(
                        ln, page_num=page_num, total_pages=total_pages,
                        filename=filename, section=section, date_str=date_str, bates_str=bates_str,
                    )
                    for ln in raw.splitlines()
                ]
                for li, line_text in enumerate(lines):
                    if not line_text:
                        continue
                    eff_font = _pick_font_for_text(line_text, font_name)
                    c.setFont(eff_font, font_size)
                    tw = c.stringWidth(line_text, eff_font, font_size)
                    if slot == "left":
                        x = margin_x
                    elif slot == "right":
                        x = width_pt - margin_x - tw
                    else:
                        x = (width_pt - tw) / 2.0
                    if band == "header":
                        y = height_pt - margin_y - font_size - li * line_gap
                    else:
                        y = margin_y + (len(lines) - 1 - li) * line_gap
                    c.drawString(x, y, line_text)
                    boxes.append({
                        "kind": f"{band}_{slot}",
                        "text": line_text,
                        "rect": [round(x, 2), round(y - 1.5, 2), round(x + tw, 2), round(y + font_size + 1.5, 2)],
                    })

    if watermark:
        wm_kind = str(watermark.get("kind", "text"))
        opacity = max(0.03, min(1.0, float(watermark.get("opacity", 0.22))))
        scale = max(0.1, min(5.0, float(watermark.get("scale", 1.0))))
        angle = float(watermark.get("rotationDeg", watermark.get("rotation", 45.0)))
        pos = str(watermark.get("position", "center"))
        cx, cy = width_pt / 2.0, height_pt / 2.0
        if pos == "top":
            cy = height_pt * 0.78
        elif pos == "bottom":
            cy = height_pt * 0.22
        elif pos == "top_right":
            cx, cy = width_pt * 0.78, height_pt * 0.82
        elif pos == "bottom_right":
            cx, cy = width_pt * 0.78, height_pt * 0.18
        if watermark.get("offsetX"):
            cx += float(watermark["offsetX"])
        if watermark.get("offsetY"):
            cy += float(watermark["offsetY"])

        c.saveState()
        c.setFillAlpha(opacity)
        c.setStrokeAlpha(opacity)
        c.translate(cx, cy)
        c.rotate(angle)

        if wm_kind == "text":
            wm_text = _expand_placeholders(
                str(watermark.get("text", "DRAFT")),
                page_num=page_num, total_pages=total_pages,
                filename=filename, section=section, date_str=date_str, bates_str=bates_str,
            )
            fsize = max(8.0, min(144.0, float(watermark.get("fontSize", 48.0)) * scale))
            fname = str(watermark.get("fontName", "Helvetica-Bold"))
            if fname not in ("Helvetica", "Helvetica-Bold", "Times-Roman", "Times-Bold", "Courier", "Courier-Bold"):
                fname = "Helvetica-Bold"
            fname = _pick_font_for_text(wm_text, fname)
            c.setFont(fname, fsize)
            c.setFillColorRGB(*_hex_to_rgb(str(watermark.get("color", "#666666"))))
            c.drawCentredString(0, -fsize / 3.0, wm_text)
        elif wm_kind == "image" and (watermark_image_bytes is not None or watermark.get("imagePath")):
            if watermark_image_bytes is None:
                img_bytes, _ = read_authorized_file_bytes(
                    watermark["imagePath"],
                    expected_sha256=watermark.get("imageExpectedSha256"),
                    is_pdf=False,
                    operation="Read watermark image",
                )
            else:
                img_bytes = watermark_image_bytes
            pil = Image.open(BytesIO(img_bytes))
            iw = min(width_pt * 0.7, pil.width * 0.5) * scale
            ih = iw * (pil.height / max(1, pil.width))
            ibuf = BytesIO()
            pil.convert("RGBA").save(ibuf, format="PNG")
            c.drawImage(ImageReader(BytesIO(ibuf.getvalue())), -iw / 2.0, -ih / 2.0, width=iw, height=ih, mask="auto")
        c.restoreState()

    c.showPage()
    c.save()
    return buf.getvalue(), boxes


def _detect_collisions(pdf_bytes: bytes, page_index: int, mark_boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Milestone 45 / B5: Detect overlap against BOTH displayed-space text charboxes AND rendered pixel ink."""
    from .page_production import _transform_pt, _user_to_display_matrix

    collisions: list[dict[str, Any]] = []
    if not mark_boxes:
        return collisions
    with open_pdf_bytes(pdf_bytes) as pk:
        pg_obj = pk.pages[page_index]
        cb = effective_box(pg_obj, "/CropBox")
        rot = effective_rotate(pg_obj)
    u2d = _user_to_display_matrix(cb, rot)

    with pdfium.PdfDocument(pdf_bytes) as doc:
        page = doc[page_index]
        pw, ph = page.get_size()
        tp = page.get_textpage()
        try:
            n_chars = min(tp.count_chars(), 25_000)
            char_boxes: list[tuple[float, float, float, float]] = []
            for ci in range(n_chars):
                box = tp.get_charbox(ci)
                if box and (box[2] - box[0] > 0.1) and (box[3] - box[1] > 0.1):
                    p0 = _transform_pt(u2d, float(box[0]), float(box[1]))
                    p1 = _transform_pt(u2d, float(box[2]), float(box[3]))
                    char_boxes.append((min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])))
        finally:
            tp.close()
            page.close()

    # Render page at 72 dpi so mark_boxes (in displayed pts) map 1:1 to image pixels (B5)
    img_gray = render_page_rgb(pdf_bytes, page_index, dpi=72.0).convert("L")
    arr = np.asarray(img_gray, dtype=np.uint8)
    h_px, w_px = arr.shape
    sx = w_px / max(1.0, float(pw))
    sy = h_px / max(1.0, float(ph))

    for mb in mark_boxes:
        mx0, my0, mx1, my1 = mb["rect"]
        hit_count = 0
        for cx0, cy0, cx1, cy1 in char_boxes:
            if cx0 < mx1 and cx1 > mx0 and cy0 < my1 and cy1 > my0:
                hit_count += 1
        ink_hits = 0
        px0 = max(0, min(w_px, int(math.floor(mx0 * sx))))
        px1 = max(0, min(w_px, int(math.ceil(mx1 * sx))))
        py0 = max(0, min(h_px, int(math.floor((ph - my1) * sy))))
        py1 = max(0, min(h_px, int(math.ceil((ph - my0) * sy))))
        if px1 > px0 and py1 > py0:
            patch = arr[py0:py1, px0:px1]
            ink_hits = int(np.sum(patch < 220))
        if hit_count > 0 or ink_hits > 12:
            collisions.append({
                "page": page_index + 1,
                "markKind": mb["kind"],
                "markText": mb["text"],
                "overlappingChars": hit_count,
                "overlappingInkPixels": ink_hits,
                "rect": mb["rect"],
            })
    return collisions


def _strip_production_marks_from_pdf(
    pdf: pikepdf.Pdf,
    mark_id: str | None = None,
    *,
    target_kinds: set[str] | None = None,
    page_indices: list[int] | None = None,
) -> int:
    """Milestone 45 / B21 / P10: Remove matching LedgerPDF marks; when target_kinds is set with '*', strip only overlapping kinds."""
    removed = 0

    def _kind_matches(obj_dict: Any) -> bool:
        if not target_kinds:
            return True
        raw_k = str(obj_dict.get(f"/{_MARK_KIND_KEY}", "") or "").strip() if hasattr(obj_dict, "get") else ""
        if not raw_k:
            # X5: Refuse selective replacement when an existing production mark has no stored kind!
            raise ProductionRefusal(
                "UNTYPED_EXISTING_MARK",
                "Cannot selectively replace marks because an existing production mark has no stored kind; remove it explicitly first.",
            )
        existing_kinds = {k.strip() for k in raw_k.split(",") if k.strip()}
        return bool(existing_kinds & target_kinds)

    for page_index in range(len(pdf.pages)) if page_indices is None else page_indices:
        page = pdf.pages[page_index]
        page_stream_removed = 0
        contents = page.obj.get("/Contents")
        if isinstance(contents, Array):
            keep = []
            for s in contents:
                if isinstance(s, Stream) and f"/{_MARK_PROP_KEY}" in s.stream_dict:
                    sd_mid = str(s.stream_dict.get(f"/{_MARK_PROP_KEY}"))
                    if mark_id is None or (mark_id == "*" and _kind_matches(s.stream_dict)) or sd_mid == mark_id:
                        page_stream_removed += 1
                        continue
                keep.append(s)
            if len(keep) != len(contents):
                page.obj[Name("/Contents")] = Array(keep) if keep else pdf.make_stream(b"")
        xobj_removed = 0
        res = page.obj.get("/Resources")
        if isinstance(res, Dictionary):
            xo = res.get("/XObject")
            if isinstance(xo, Dictionary):
                # A resource dictionary can be shared by pages outside the selection.
                xo = Dictionary(xo)
                for key in list(xo.keys()):
                    ks = str(key)
                    if ks.startswith("/LPProdMark_"):
                        xobj = xo.get(key)
                        # U13: Match mark_id strictly by exact property or exact token boundary (removing 'hdr' never removes 'hdr_2').
                        if mark_id is None:
                            del xo[key]
                            xobj_removed += 1
                        elif mark_id == "*" and _kind_matches(xobj):
                            del xo[key]
                            xobj_removed += 1
                        else:
                            xobj_mid = str(xobj.get(f"/{_MARK_PROP_KEY}", "")) if hasattr(xobj, "get") and f"/{_MARK_PROP_KEY}" in xobj else None
                            if xobj_mid is not None:
                                if xobj_mid == mark_id:
                                    del xo[key]
                                    xobj_removed += 1
                            else:
                                import re as _re_mk
                                if ks == f"/LPProdMark_{mark_id}" or _re_mk.fullmatch(rf"/LPProdMark_{_re_mk.escape(mark_id)}(?:_wm)?_\d+", ks):
                                    del xo[key]
                                    xobj_removed += 1
                if xobj_removed:
                    resources = Dictionary(res)
                    resources[Name.XObject] = xo
                    page.obj[Name.Resources] = resources
        removed += page_stream_removed if page_stream_removed > 0 else xobj_removed
    return removed


def _resolve_layout_for_page(config: dict[str, Any], page_num: int) -> dict[str, Any] | None:
    """B17: Support firstPageDifferent, oddEvenDifferent, firstPage/oddPages/evenPages, and nested/flat headerFooter."""
    if page_num == 1 and config.get("firstPageDifferent"):
        if config.get("firstPage"):
            return config["firstPage"]
        if config.get("firstPageHeader") or config.get("firstPageFooter"):
            return {
                "fontSize": config.get("fontSize", 8.5),
                "color": config.get("color", "#333333"),
                "header": config.get("firstPageHeader") or {},
                "footer": config.get("firstPageFooter") or {},
            }
        # Suppress default header/footer on page 1 when firstPageDifferent is enabled with no override
        return {"fontSize": config.get("fontSize", 8.5), "color": config.get("color", "#333333"), "header": {}, "footer": {}}
    if page_num == 1 and config.get("firstPage"):
        return config["firstPage"]
    if page_num % 2 == 1 and config.get("oddPages"):
        return config["oddPages"]
    if page_num % 2 == 0 and config.get("evenPages"):
        return config["evenPages"]
    if config.get("oddEvenDifferent"):
        if page_num % 2 == 1 and (config.get("oddHeader") or config.get("oddFooter")):
            return {"fontSize": config.get("fontSize", 8.5), "color": config.get("color", "#333333"), "header": config.get("oddHeader") or {}, "footer": config.get("oddFooter") or {}}
        if page_num % 2 == 0 and (config.get("evenHeader") or config.get("evenFooter")):
            return {"fontSize": config.get("fontSize", 8.5), "color": config.get("color", "#333333"), "header": config.get("evenHeader") or {}, "footer": config.get("evenFooter") or {}}
    if config.get("headerFooter"):
        return config["headerFooter"]
    if "header" in config or "footer" in config:
        return config
    return None


def _apply_marks_to_bytes(
    src_data: bytes,
    *,
    filename: str,
    mark_id: str,
    header_footer_cfg: dict[str, Any] | None = None,
    watermark_cfg: dict[str, Any] | None = None,
    bates_cfg: dict[str, Any] | None = None,
    page_range: str | list[int] | None = None,
    exclude_pages: str | list[int] | None = None,
    section_title: str = "",
    date_str: str | None = None,
    replace_existing_mark_id: str | None = None,
) -> tuple[bytes, dict[str, Any]]:
    eff_date = date_str or date.today().isoformat()
    bates_start = int((bates_cfg or {}).get("start", 1))
    bates_digits = max(1, min(12, int((bates_cfg or {}).get("digits", 6))))
    bates_prefix = str((bates_cfg or {}).get("prefix", ""))
    bates_suffix = str((bates_cfg or {}).get("suffix", ""))
    bates_pos = str((bates_cfg or {}).get("position", "bottom_right"))
    bates_cursor = bates_start
    bates_assigned: list[str] = []

    with open_pdf_bytes(src_data) as pdf:
        refuse_if_signed(pdf, "applying production marks")
        had_session = has_embedded_session(pdf)
        removed_count = 0
        def _band_has_text(band_obj: Any) -> bool:
            return isinstance(band_obj, dict) and any(str(v or "").strip() for v in band_obj.values())

        applied_kinds: set[str] = set()
        if header_footer_cfg:
            nested_hf = header_footer_cfg.get("headerFooter") if isinstance(header_footer_cfg.get("headerFooter"), dict) else {}
            if any(_band_has_text(header_footer_cfg.get(k)) for k in ("header", "firstPageHeader", "oddHeader", "evenHeader")) or _band_has_text(nested_hf.get("header")):
                applied_kinds.add("header")
            if any(_band_has_text(header_footer_cfg.get(k)) for k in ("footer", "firstPageFooter", "oddFooter", "evenFooter")) or _band_has_text(nested_hf.get("footer")):
                applied_kinds.add("footer")
        if watermark_cfg:
            wm_kind = str(watermark_cfg.get("kind", "text"))
            if wm_kind != "text" or str(watermark_cfg.get("text", "") or "").strip():
                applied_kinds.add("watermark")
        if bates_cfg:
            applied_kinds.add("bates")
        n_pages = len(pdf.pages)
        selected = set(parse_page_ranges(page_range, n_pages))
        excluded = set(parse_page_ranges(exclude_pages, n_pages)) if exclude_pages else set()
        targets = sorted(selected - excluded)

        collision_src_data = src_data
        if replace_existing_mark_id is not None:
            if replace_existing_mark_id == "*" and not applied_kinds:
                removed_count = 0
            else:
                tk = applied_kinds if replace_existing_mark_id == "*" else None
                removed_count = _strip_production_marks_from_pdf(
                    pdf, replace_existing_mark_id, target_kinds=tk, page_indices=targets,
                )
            if removed_count > 0:
                # P10: Run collision detection against the stripped document so replaced marks never collide with themselves!
                collision_src_data = save_pdf_bytes(pdf)

        all_collisions: list[dict[str, Any]] = []
        pdf_wm_doc = None
        pdf_wm_xo = None
        if watermark_cfg and str(watermark_cfg.get("kind")) == "pdf" and watermark_cfg.get("pdfPath"):
            wm_data, _ = read_snapshot(
                watermark_cfg["pdfPath"],
                expected_sha256=watermark_cfg.get("pdfExpectedSha256"),
                operation="Read watermark PDF",
            )
            pdf_wm_doc = open_pdf_bytes(wm_data)
            wm_idx = int(watermark_cfg.get("pdfPageIndex", 0))
            pdf_wm_xo = pdf_wm_doc.pages[wm_idx].as_form_xobject()
        wm_img_bytes: bytes | None = None
        if watermark_cfg and str(watermark_cfg.get("kind")) == "image" and watermark_cfg.get("imagePath"):
            wm_img_bytes, _ = read_authorized_file_bytes(
                watermark_cfg["imagePath"],
                expected_sha256=watermark_cfg.get("imageExpectedSha256"),
                is_pdf=False,
                operation="Read watermark image",
            )

        try:
            for idx in targets:
                p = pdf.pages[idx]
                cb = effective_box(p, "/CropBox")
                rot = effective_rotate(p)
                pw, ph = cb[2] - cb[0], cb[3] - cb[1]
                disp_w, disp_h = (sh, sw) if (rot in (90, 270) and (sw := pw, sh := ph)) else (pw, ph)

                bates_str = ""
                if bates_cfg:
                    bates_str = f"{bates_prefix}{bates_cursor:0{bates_digits}d}{bates_suffix}"
                    bates_assigned.append(bates_str)
                    bates_cursor += 1

                hf_layout = _resolve_layout_for_page(header_footer_cfg or {}, idx + 1) if (header_footer_cfg or bates_cfg) else None
                bates_only_layout = None
                if bates_cfg:
                    already_has_bates_placeholder = bool(hf_layout) and any(
                        "{bates}" in str((hf_layout.get(b) or {}).get(s, "") or "")
                        for b in ("header", "footer")
                        for s in ("left", "center", "right")
                    )
                    if not already_has_bates_placeholder:
                        band, slot = bates_pos.split("_", 1) if "_" in bates_pos else ("footer", "right")
                        band = "header" if band in ("top", "header") else "footer"
                        slot = slot if slot in ("left", "center", "right") else "right"
                        hf_font_size = max(5.0, min(72.0, float((hf_layout or {}).get("fontSize", 8.5))))
                        hf_margin_x = max(12.0, float((hf_layout or {}).get("marginX", 36.0)))
                        hf_margin_y = max(10.0, float((hf_layout or {}).get("marginY", 22.0)))
                        hf_line_gap = hf_font_size * 1.25
                        existing_raw = str(((hf_layout or {}).get(band) or {}).get(slot, "") or "")
                        # N3: Count blank lines inside non-empty multi-line text so Bates clears the top/bottom line.
                        n_existing = len(existing_raw.splitlines()) if existing_raw.strip() else 0
                        bates_font_size = 8.5
                        if n_existing:
                            bates_margin_y = hf_margin_y + n_existing * hf_line_gap + 3.0
                        else:
                            bates_margin_y = hf_margin_y
                        # Z2: Verify horizontal and vertical clearance inside the page before drawing.
                        bates_font = _pick_font_for_text(bates_str, "Helvetica")
                        bates_tw = pdfmetrics.stringWidth(bates_str, bates_font, bates_font_size)
                        other_band = "header" if band == "footer" else "footer"
                        other_raw = str(((hf_layout or {}).get(other_band) or {}).get(slot, "") or "")
                        n_other = len(other_raw.splitlines()) if other_raw.strip() else 0
                        horiz_ok = bates_tw <= (disp_w - 2.0 * hf_margin_x)
                        if band == "footer":
                            bates_bottom = bates_margin_y
                            bates_top = bates_margin_y + bates_font_size + 1.5
                            ceiling = (disp_h - hf_margin_y - n_other * hf_line_gap - 2.0) if n_other else (disp_h - 6.0)
                            vert_ok = bates_bottom >= 6.0 and bates_top <= ceiling
                        else:
                            bates_bottom = disp_h - bates_margin_y - bates_font_size
                            bates_top = disp_h - bates_margin_y + 1.5
                            floor_y = (hf_margin_y + n_other * hf_line_gap + 2.0) if n_other else 6.0
                            vert_ok = bates_bottom >= floor_y and bates_top <= disp_h - 6.0
                        if not (horiz_ok and vert_ok):
                            raise ProductionRefusal(
                                "MARK_CORNER_NO_SPACE",
                                f"Bates number does not fit alongside {band} text at {bates_pos} on page {idx + 1}.",
                            )
                        bates_only_layout = {
                            "fontSize": bates_font_size,
                            "color": "#222222",
                            "marginX": hf_margin_x,
                            "marginY": bates_margin_y,
                            "header": {slot: bates_str} if band == "header" else {},
                            "footer": {slot: bates_str} if band == "footer" else {},
                        }

                # X5: Build SEPARATE overlay Form XObjects & /Contents streams per mark kind so replacing one leaves the rest!
                layer_specs: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None, bool]] = []
                if hf_layout:
                    h_part = {k: v for k, v in hf_layout.items() if k != "footer"}
                    if any(str(v).strip() for v in (h_part.get("header") or {}).values()):
                        layer_specs.append(("header", {**h_part, "footer": {}}, None, False))
                    f_part = {k: v for k, v in hf_layout.items() if k != "header"}
                    if any(str(v).strip() for v in (f_part.get("footer") or {}).values()):
                        layer_specs.append(("footer", {**f_part, "header": {}}, None, False))
                if bates_only_layout:
                    layer_specs.append(("bates", bates_only_layout, None, False))
                if watermark_cfg and watermark_cfg.get("kind") != "pdf":
                    layer_specs.append(("watermark", None, watermark_cfg, bool(watermark_cfg.get("behindContent", False))))
                if pdf_wm_xo is not None:
                    layer_specs.append(("watermark", None, watermark_cfg, bool((watermark_cfg or {}).get("behindContent", False))))

                res = p.obj.get("/Resources")
                res = Dictionary(res) if isinstance(res, Dictionary) else Dictionary()
                existing_xobjects = res.get("/XObject")
                xo_dict = Dictionary(existing_xobjects) if isinstance(existing_xobjects, Dictionary) else Dictionary()
                res[Name.XObject] = xo_dict
                p.obj[Name.Resources] = res

                # B4: Transform from displayed upright space back to page user space when rotated
                if rot == 90:
                    mat = f"0 1 -1 0 {cb[2]:.3f} {cb[1]:.3f}"
                elif rot == 180:
                    mat = f"-1 0 0 -1 {cb[2]:.3f} {cb[3]:.3f}"
                elif rot == 270:
                    mat = f"0 -1 1 0 {cb[0]:.3f} {cb[3]:.3f}"
                else:
                    mat = f"1 0 0 1 {cb[0]:.3f} {cb[1]:.3f}"

                front_streams: list[Any] = []
                behind_streams: list[Any] = []
                for li, (l_kind, l_hf, l_wm, l_behind) in enumerate(layer_specs):
                    if l_kind == "watermark" and pdf_wm_xo is not None and l_wm is watermark_cfg and watermark_cfg.get("kind") == "pdf":
                        wm_xo_name = f"LPProdMark_{mark_id}_wm_{idx + 1}"
                        copied_wm = pdf.copy_foreign(pdf_wm_xo)
                        copied_wm[Name(f"/{_MARK_PROP_KEY}")] = pikepdf.String(mark_id)
                        copied_wm[Name(f"/{_MARK_KIND_KEY}")] = pikepdf.String("watermark")
                        xo_dict[Name(f"/{wm_xo_name}")] = copied_wm
                        opacity = max(0.05, min(1.0, float((watermark_cfg or {}).get("opacity", 0.25))))
                        gs_name = f"LPGS_{mark_id}"
                        egs = res.get("/ExtGState")
                        if not isinstance(egs, Dictionary):
                            egs = Dictionary()
                            res[Name("/ExtGState")] = egs
                        egs[Name(f"/{gs_name}")] = Dictionary(Type=Name("/ExtGState"), ca=opacity, CA=opacity)
                        ms = pdf.make_stream(
                            f"/Artifact << /{_MARK_PROP_KEY} ({mark_id}) >> BDC\nq /{gs_name} gs {mat} cm /{wm_xo_name} Do Q\nEMC\n".encode("ascii")
                        )
                    else:
                        overlay_bytes, mark_boxes = _build_overlay_pdf_bytes(
                            width_pt=disp_w,
                            height_pt=disp_h,
                            header_footer=l_hf,
                            watermark=l_wm,
                            watermark_image_bytes=wm_img_bytes if l_wm is not None else None,
                            page_num=idx + 1,
                            total_pages=n_pages,
                            filename=filename,
                            section=section_title,
                            date_str=eff_date,
                            bates_str=bates_str,
                        )
                        all_collisions.extend(_detect_collisions(collision_src_data, idx, mark_boxes))
                        with pikepdf.open(BytesIO(overlay_bytes)) as ov_pdf:
                            ov_xo = pdf.copy_foreign(ov_pdf.pages[0].as_form_xobject())
                        ov_xo[Name(f"/{_MARK_KIND_KEY}")] = pikepdf.String(l_kind)
                        ov_xo[Name(f"/{_MARK_PROP_KEY}")] = pikepdf.String(mark_id)
                        xo_name_str = f"LPProdMark_{mark_id}_{l_kind}_{idx + 1}" if li > 0 or len(layer_specs) > 1 else f"LPProdMark_{mark_id}_{idx + 1}"
                        xo_dict[Name(f"/{xo_name_str}")] = ov_xo
                        ms = pdf.make_stream(
                            f"/Artifact << /{_MARK_PROP_KEY} ({mark_id}) >> BDC\nq {mat} cm /{xo_name_str} Do Q\nEMC\n".encode("ascii")
                        )
                    ms[Name(f"/{_MARK_PROP_KEY}")] = pikepdf.String(mark_id)
                    ms[Name(f"/{_MARK_KIND_KEY}")] = pikepdf.String(l_kind)
                    if l_behind:
                        behind_streams.append(ms)
                    else:
                        front_streams.append(ms)

                # Wrap existing content in q ... Q so graphics state never leaks into overlays
                old_contents = p.obj.get("/Contents")
                new_arr = Array()
                for bs in behind_streams:
                    new_arr.append(bs)
                if isinstance(old_contents, Array):
                    new_arr.append(pdf.make_stream(b"q\n"))
                    for s in old_contents:
                        new_arr.append(s)
                    new_arr.append(pdf.make_stream(b"\nQ\n"))
                elif isinstance(old_contents, Stream):
                    new_arr.append(pdf.make_stream(b"q\n"))
                    new_arr.append(old_contents)
                    new_arr.append(pdf.make_stream(b"\nQ\n"))
                for fs in front_streams:
                    new_arr.append(fs)
                p.obj[Name("/Contents")] = new_arr
        finally:
            if pdf_wm_doc is not None:
                pdf_wm_doc.close()

        # Persist mark registry inside catalog piece info / custom dict so update/remove works across saves
        out_bytes = save_pdf_bytes(pdf)

    with open_pdf_bytes(out_bytes) as chk:
        sess_ok = (not had_session) or has_embedded_session(chk)

    meta = {
        "markId": mark_id,
        "pagesMarked": len(targets),
        "removedPreviousMarks": removed_count,
        "collisions": all_collisions,
        "collisionCount": len(all_collisions),
        "batesStart": bates_assigned[0] if bates_assigned else None,
        "batesEnd": bates_assigned[-1] if bates_assigned else None,
        "batesNextStart": bates_cursor if bates_cfg else None,
        "sessionPreserved": sess_ok,
    }
    return out_bytes, meta


def preview_production_marks(
    source_path: str | Path,
    *,
    header_footer: dict[str, Any] | None = None,
    watermark: dict[str, Any] | None = None,
    bates: dict[str, Any] | None = None,
    page_range: str | list[int] | None = None,
    exclude_pages: str | list[int] | None = None,
    section_title: str = "",
    date_str: str | None = None,
    preview_page_index: int = 0,
) -> dict[str, Any]:
    """Generate a live preview PNG + collision diagnostics without writing any file."""
    src_data, src_sha = read_snapshot(source_path, operation="Preview production marks")
    out_bytes, meta = _apply_marks_to_bytes(
        src_data,
        filename=Path(source_path).name,
        mark_id="preview",
        header_footer_cfg=header_footer,
        watermark_cfg=watermark,
        bates_cfg=bates,
        page_range=page_range,
        exclude_pages=exclude_pages,
        section_title=section_title,
        date_str=date_str,
    )
    img = render_page_rgb(out_bytes, preview_page_index, dpi=110)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return {
        "sourceSha256": src_sha,
        "previewPage": preview_page_index + 1,
        "previewPngBase64": b64encode(buf.getvalue()).decode("ascii"),
        **meta,
    }


def apply_production_marks(
    source_path: str | Path,
    output_path: str | Path,
    *,
    mark_id: str | None = None,
    header_footer: dict[str, Any] | None = None,
    watermark: dict[str, Any] | None = None,
    bates: dict[str, Any] | None = None,
    page_range: str | list[int] | None = None,
    exclude_pages: str | list[int] | None = None,
    section_title: str = "",
    date_str: str | None = None,
    replace_existing_mark_id: str | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestones 31-45: Apply editable, removable headers, footers, watermarks, or Bates stamps."""
    mid = mark_id or f"mk{uuid4().hex[:8]}"
    src_data, src_sha = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Apply production marks")
    out_bytes, meta = _apply_marks_to_bytes(
        src_data,
        filename=Path(source_path).name,
        mark_id=mid,
        header_footer_cfg=header_footer,
        watermark_cfg=watermark,
        bates_cfg=bates,
        page_range=page_range,
        exclude_pages=exclude_pages,
        section_title=section_title,
        date_str=date_str,
        replace_existing_mark_id=replace_existing_mark_id,
    )
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=src_sha)
    return {"sourceSha256": src_sha, **meta, **pub}


def remove_production_marks(
    source_path: str | Path,
    output_path: str | Path,
    *,
    mark_id: str | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 45: Remove previously generated production marks without touching source content."""
    src_data, src_sha = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Remove production marks")
    with open_pdf_bytes(src_data) as pdf:
        refuse_if_signed(pdf, "removing production marks")
        had_session = has_embedded_session(pdf)
        removed = _strip_production_marks_from_pdf(pdf, mark_id)
        out_bytes = save_pdf_bytes(pdf)
    with open_pdf_bytes(out_bytes) as chk:
        sess_ok = (not had_session) or has_embedded_session(chk)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=src_sha)
    return {"sourceSha256": src_sha, "removedCount": removed, "sessionPreserved": sess_ok, **pub}


def plan_bates_batch_outputs(
    documents: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    create_dir: bool = False,
) -> tuple[Path, list[Path]]:
    """Validate output_dir and EVERY Bates batch destination BEFORE writing any file (S11, R6)."""
    out_dir = safe_output_dir(output_dir, create=create_dir, allow_existing_symlink=True)
    planned: list[Path] = []
    seen_names: set[str] = set()
    for i, doc in enumerate(documents):
        src = Path(str(doc["sourcePath"]))
        raw_name = doc.get("outputName")
        dest_name = (
            validate_safe_filename(str(raw_name), label="outputName")
            if raw_name is not None
            else validate_safe_filename(f"bates_{i + 1:03d}_{src.name}", label="outputName")
        )
        fold = os.path.normcase(dest_name)
        if fold in seen_names:
            raise ProductionRefusal("DUPLICATE_OUTPUT_NAME", f"Duplicate Bates output filename: {dest_name}")
        seen_names.add(fold)
        dest = out_dir / dest_name
        if os.path.islink(dest):
            raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to write through symlink: {dest_name}")
        if os.path.lexists(dest):
            raise ProductionRefusal("OUTPUT_EXISTS", f"Destination already exists: {dest_name}")
        if src.exists():
            try:
                if os.path.samefile(src, dest):
                    raise ProductionRefusal("OVERWRITE_REFUSED", f"Output cannot overwrite input: {dest_name}")
            except OSError:
                pass
        planned.append(dest)
    return out_dir, planned


def apply_bates_batch(
    documents: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    prefix: str = "LP-",
    suffix: str = "",
    start: int = 1,
    digits: int = 6,
    position: str = "bottom_right",
) -> dict[str, Any]:
    """Milestone 44 / B20: Sequential Bates numbering across multiple documents with rollback on mid-batch failure."""
    _out_dir, planned_dests = plan_bates_batch_outputs(documents, output_dir, create_dir=True)
    cursor = int(start)
    manifest: list[dict[str, Any]] = []
    written_paths: list[Path] = []
    try:
        for i, (doc, dest) in enumerate(zip(documents, planned_dests)):
            src = Path(str(doc["sourcePath"]))
            res = apply_production_marks(
                src,
                dest,
                mark_id=f"bates_{i + 1}",
                bates={"prefix": prefix, "suffix": suffix, "start": cursor, "digits": digits, "position": position},
                expected_sha256=doc.get("expectedSha256"),
            )
            written_paths.append(Path(res["outputPath"]))
            manifest.append({
                "sourceIndex": i,
                "sourcePath": str(src.resolve()),
                "sourceName": src.name,
                "outputPath": res["outputPath"],
                "outputSha256": res["outputSha256"],
                "pagesMarked": res["pagesMarked"],
                "batesStart": res["batesStart"],
                "batesEnd": res["batesEnd"],
                "collisionCount": res["collisionCount"],
            })
            cursor = int(res["batesNextStart"])
    except BaseException:
        for wp in written_paths:
            wp.unlink(missing_ok=True)
        raise
    return {"documentsProcessed": len(manifest), "nextBatesNumber": cursor, "manifest": manifest}


def save_mark_template(template: dict[str, Any], output_path: str | Path) -> dict[str, Any]:
    """Milestone 42: Save reusable header/footer/watermark/Bates JSON template."""
    payload = {"schemaVersion": 1, "kind": "ledgerpdf_mark_template", **template}
    raw = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    published = publish_new_bytes(output_path, raw)
    return {"templatePath": published, "bytes": len(raw)}


def load_mark_template(template_path: str | Path) -> dict[str, Any]:
    raw = json.loads(Path(template_path).read_text(encoding="utf-8"))
    if raw.get("kind") != "ledgerpdf_mark_template":
        raise ProductionRefusal("INVALID_TEMPLATE", "File is not a LedgerPDF production mark template.")
    return raw
