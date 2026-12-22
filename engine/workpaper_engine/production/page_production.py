"""Phase 2: Advanced page production — cropping, normalization, deskew, N-up, booklet, poster, boxes (Milestones 16-30)."""

from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Rectangle, Stream
from PIL import Image

from .common import (
    ProductionRefusal,
    detect_form_widgets,
    effective_box,
    effective_rotate,
    extract_all_text,
    has_embedded_session,
    open_pdf_bytes,
    parse_page_ranges,
    publish_output_pdf,
    read_snapshot,
    refuse_if_signed,
    render_page_rgb,
    save_pdf_bytes,
)

PAGE_SIZES_PT: dict[str, tuple[float, float]] = {
    "letter": (612.0, 792.0),
    "legal": (612.0, 1008.0),
    "tabloid": (792.0, 1224.0),
    "a3": (841.89, 1190.55),
    "a4": (595.28, 841.89),
    "a5": (419.53, 595.28),
}

BOX_KEYS = ("MediaBox", "CropBox", "TrimBox", "BleedBox", "ArtBox")


def inspect_page_boxes(source_path: str | Path, *, page_range: str | list[int] | None = None) -> dict[str, Any]:
    """Milestone 30: Inspect MediaBox, CropBox, TrimBox, BleedBox, ArtBox and rotation."""
    data, digest = read_snapshot(source_path, operation="Inspect page boxes")
    with open_pdf_bytes(data) as pdf:
        indices = parse_page_ranges(page_range, len(pdf.pages))
        pages_out: list[dict[str, Any]] = []
        for idx in indices:
            p = pdf.pages[idx]
            boxes: dict[str, list[float] | None] = {}
            for k in BOX_KEYS:
                val = p.obj.get(f"/{k}")
                boxes[k] = [round(float(x), 3) for x in val] if isinstance(val, Array) and len(val) == 4 else None
            mb = boxes["MediaBox"] or [0.0, 0.0, 612.0, 792.0]
            cb = boxes["CropBox"] or mb
            rot = effective_rotate(p)
            w, h = cb[2] - cb[0], cb[3] - cb[1]
            if rot in (90, 270):
                w, h = h, w
            pages_out.append({
                "page": idx + 1,
                "rotate": rot,
                "displaySizePt": [round(w, 2), round(h, 2)],
                "orientation": "landscape" if w > h else "portrait",
                "boxes": boxes,
            })
        return {"sourceSha256": digest, "pageCount": len(pdf.pages), "pages": pages_out}


def edit_page_boxes(
    source_path: str | Path,
    output_path: str | Path,
    *,
    boxes: dict[str, list[float]],
    page_range: str | list[int] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 30: Edit MediaBox, CropBox, TrimBox, BleedBox, and ArtBox safely."""
    for k, coords in boxes.items():
        if k not in BOX_KEYS:
            raise ProductionRefusal("INVALID_BOX", f"Unsupported box name: {k!r}")
        if not isinstance(coords, (list, tuple)) or len(coords) != 4:
            raise ProductionRefusal("INVALID_BOX", f"{k} must have 4 numeric coordinates [x0, y0, x1, y1].")
        vals = [float(v) for v in coords]
        if not all(math.isfinite(v) for v in vals) or vals[2] - vals[0] < 1.0 or vals[3] - vals[1] < 1.0:
            raise ProductionRefusal("INVALID_BOX", f"{k} must define a valid positive rectangle.")

    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Edit page boxes")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "editing page boxes")
        indices = parse_page_ranges(page_range, len(pdf.pages))
        for idx in indices:
            p = pdf.pages[idx]
            for k, coords in boxes.items():
                p.obj[Name(f"/{k}")] = Array([round(float(v), 3) for v in coords])
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {"pagesUpdated": len(indices), "sourceSha256": digest, **pub}


def detect_whitespace_bounds(pdf_bytes: bytes, page_index: int, *, padding_pt: float = 12.0, white_threshold: int = 248) -> list[float]:
    """Milestone 17: Detect tight content bounding box in PDF user coordinates."""
    with open_pdf_bytes(pdf_bytes) as pdf:
        mb = effective_box(pdf.pages[page_index], "/MediaBox")
    img = render_page_rgb(pdf_bytes, page_index, dpi=72.0).convert("L")
    arr = np.asarray(img, dtype=np.uint8)
    mask = arr < white_threshold
    if not np.any(mask):
        return mb
    ys, xs = np.where(mask)
    h_px, w_px = arr.shape
    pw = mb[2] - mb[0]
    ph = mb[3] - mb[1]
    sx = pw / max(1, w_px)
    sy = ph / max(1, h_px)
    x0 = max(mb[0], mb[0] + float(xs.min()) * sx - padding_pt)
    x1 = min(mb[2], mb[0] + float(xs.max() + 1) * sx + padding_pt)
    # Image y=0 is top of PDF page (y1)
    y1 = min(mb[3], mb[3] - float(ys.min()) * sy + padding_pt)
    y0 = max(mb[1], mb[3] - float(ys.max() + 1) * sy - padding_pt)
    if x1 - x0 < 10.0 or y1 - y0 < 10.0:
        return mb
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


def crop_pages_batch(
    source_path: str | Path,
    output_path: str | Path,
    *,
    margins: dict[str, float] | None = None,
    odd_margins: dict[str, float] | None = None,
    even_margins: dict[str, float] | None = None,
    auto_whitespace: bool = False,
    padding_pt: float = 12.0,
    page_range: str | list[int] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestones 16-19: Numeric, auto-whitespace, batch, and odd/even page cropping."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Batch crop pages")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "page cropping")
        had_session = has_embedded_session(pdf)
        indices = parse_page_ranges(page_range, len(pdf.pages))
        applied: list[dict[str, Any]] = []
        for idx in indices:
            p = pdf.pages[idx]
            mb = effective_box(p, "/MediaBox")
            if auto_whitespace:
                new_box = detect_whitespace_bounds(data, idx, padding_pt=padding_pt)
            else:
                is_odd = (idx + 1) % 2 == 1
                m = (odd_margins if is_odd and odd_margins else even_margins if (not is_odd and even_margins) else margins) or {}
                left = max(0.0, float(m.get("left", 0.0)))
                right = max(0.0, float(m.get("right", 0.0)))
                top = max(0.0, float(m.get("top", 0.0)))
                bottom = max(0.0, float(m.get("bottom", 0.0)))
                x0 = mb[0] + left
                x1 = mb[2] - right
                y0 = mb[1] + bottom
                y1 = mb[3] - top
                if x1 - x0 < 10.0 or y1 - y0 < 10.0:
                    raise ProductionRefusal("INVALID_CROP", f"Crop margins leave <10pt visible on page {idx + 1}.")
                new_box = [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]
            p.obj[Name("/CropBox")] = Array(new_box)
            applied.append({"page": idx + 1, "cropBox": new_box})
        out_bytes = save_pdf_bytes(pdf)
    with open_pdf_bytes(out_bytes) as check_pdf:
        sess_ok = (not had_session) or has_embedded_session(check_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "pagesCropped": len(applied),
        "crops": applied,
        "sessionPreserved": sess_ok,
        **pub,
    }


def _resolve_target_size(target_size: str | list[float] | tuple[float, float]) -> tuple[float, float]:
    if isinstance(target_size, str):
        key = target_size.strip().lower()
        if key not in PAGE_SIZES_PT:
            raise ProductionRefusal("INVALID_PAGE_SIZE", f"Unknown page size: {target_size!r}")
        return PAGE_SIZES_PT[key]
    if isinstance(target_size, (list, tuple)) and len(target_size) == 2:
        w, h = float(target_size[0]), float(target_size[1])
        if w < 36 or h < 36 or w > 14400 or h > 14400:
            raise ProductionRefusal("INVALID_PAGE_SIZE", "Custom page size must be between 36 and 14400 pt.")
        return w, h
    raise ProductionRefusal("INVALID_PAGE_SIZE", "Provide a named size (letter, legal, a3, a4) or [widthPt, heightPt].")


def normalize_page_sizes(
    source_path: str | Path,
    output_path: str | Path,
    *,
    target_size: str | list[float] = "letter",
    auto_orientation: bool = True,
    scale_mode: str = "fit",
    printer_safe_margin_pt: float = 0.0,
    offset_x_pt: float = 0.0,
    offset_y_pt: float = 0.0,
    align_h: str = "center",
    align_v: str = "center",
    page_range: str | list[int] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestones 20-25: Normalize page sizes, proportional scaling, H/V positioning, printer-safe margins."""
    tw_base, th_base = _resolve_target_size(target_size)
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Normalize page sizes")
    with open_pdf_bytes(data) as src_pdf:
        refuse_if_signed(src_pdf, "page normalization")
        had_session = has_embedded_session(src_pdf)
        if had_session and detect_form_widgets(src_pdf) > 0:
            raise ProductionRefusal("UNSUPPORTED_PRESERVATION", "Cannot rescale pages with live form widgets without explicit drop.")
        selected = set(parse_page_ranges(page_range, len(src_pdf.pages)))
        out_pdf = pikepdf.new()
        placed: list[dict[str, Any]] = []

        for idx, page in enumerate(src_pdf.pages):
            if idx not in selected:
                out_pdf.pages.append(page)
                continue
            cb = effective_box(page, "/CropBox")
            rot = effective_rotate(page)
            sw = cb[2] - cb[0]
            sh = cb[3] - cb[1]
            disp_w, disp_h = (sh, sw) if rot in (90, 270) else (sw, sh)
            tw, th = tw_base, th_base
            if auto_orientation and ((disp_w > disp_h) != (tw > th)):
                tw, th = th, tw

            avail_w = max(10.0, tw - 2.0 * printer_safe_margin_pt)
            avail_h = max(10.0, th - 2.0 * printer_safe_margin_pt)
            if scale_mode == "fit":
                scale = min(avail_w / max(1.0, disp_w), avail_h / max(1.0, disp_h))
            elif scale_mode == "shrink_only":
                scale = min(1.0, avail_w / max(1.0, disp_w), avail_h / max(1.0, disp_h))
            elif scale_mode == "none":
                scale = 1.0
            else:
                raise ProductionRefusal("INVALID_SCALE_MODE", f"Unknown scale_mode: {scale_mode!r}")

            draw_w = disp_w * scale
            draw_h = disp_h * scale
            if align_h == "left":
                dx = printer_safe_margin_pt
            elif align_h == "right":
                dx = tw - printer_safe_margin_pt - draw_w
            else:
                dx = (tw - draw_w) / 2.0
            if align_v == "bottom":
                dy = printer_safe_margin_pt
            elif align_v == "top":
                dy = th - printer_safe_margin_pt - draw_h
            else:
                dy = (th - draw_h) / 2.0
            dx += float(offset_x_pt)
            dy += float(offset_y_pt)

            new_page = out_pdf.add_blank_page(page_size=(tw, th))
            form_xo = out_pdf.copy_foreign(page.as_form_xobject())
            fx_name = Name("/LPNormSrc")
            new_page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/LPNormSrc": form_xo}))
            # Account for source page rotation inside Form XObject placement
            if rot == 90:
                mat = f"0 {-scale:.6f} {scale:.6f} 0 {dx:.3f} {dy + draw_h:.3f}"
            elif rot == 180:
                mat = f"{-scale:.6f} 0 0 {-scale:.6f} {dx + draw_w:.3f} {dy + draw_h:.3f}"
            elif rot == 270:
                mat = f"0 {scale:.6f} {-scale:.6f} 0 {dx + draw_w:.3f} {dy:.3f}"
            else:
                mat = f"{scale:.6f} 0 0 {scale:.6f} {dx - cb[0] * scale:.3f} {dy - cb[1] * scale:.3f}"
            cmd = f"q {mat} cm /LPNormSrc Do Q\n".encode("ascii")
            new_page.obj[Name("/Contents")] = out_pdf.make_stream(cmd)
            placed.append({
                "page": idx + 1,
                "targetSizePt": [round(tw, 2), round(th, 2)],
                "scale": round(scale, 4),
                "offsetPt": [round(dx, 2), round(dy, 2)],
            })

        # Preserve basic document metadata & page labels if present
        if "/PageLabels" in src_pdf.Root:
            pl = src_pdf.Root["/PageLabels"]
            out_pdf.Root[Name("/PageLabels")] = out_pdf.copy_foreign(pl if pl.is_indirect else src_pdf.make_indirect(pl))
        if "/Info" in src_pdf.trailer:
            inf = src_pdf.trailer["/Info"]
            out_pdf.trailer[Name("/Info")] = out_pdf.copy_foreign(inf if inf.is_indirect else src_pdf.make_indirect(inf))
        # Preserve top-level outlines remapped to same page indices
        if "/Outlines" in src_pdf.Root:
            _copy_outlines_same_index(src_pdf, out_pdf)

        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "pagesNormalized": len(placed),
        "targetSize": target_size,
        "sessionNotice": "Embedded binder session is preserved on source; normalized copy is a separate derivative." if had_session else None,
        "pages": placed,
        **pub,
    }


def _copy_outlines_same_index(src_pdf: pikepdf.Pdf, dst_pdf: pikepdf.Pdf) -> None:
    """Copy outline items preserving hierarchy and pointing to matching page indices."""
    src_pages = {p.obj.objgen: i for i, p in enumerate(src_pdf.pages)}
    with dst_pdf.open_outline() as dst_outline:
        def _walk(src_items: list[Any], dst_list: list[Any]) -> None:
            for item in src_items:
                page_idx = None
                dest = item.destination
                if isinstance(dest, Array) and len(dest) > 0:
                    try:
                        page_idx = src_pages.get(dest[0].objgen)
                    except Exception:
                        page_idx = None
                if page_idx is not None and 0 <= page_idx < len(dst_pdf.pages):
                    new_item = pikepdf.OutlineItem(item.title, page_idx)
                    dst_list.append(new_item)
                    if item.children:
                        _walk(item.children, new_item.children)
        with src_pdf.open_outline() as src_outline:
            _walk(src_outline.root, dst_outline.root)


def detect_skew_angle(img: Image.Image, *, max_angle: float = 10.0, step: float = 0.5) -> dict[str, Any]:
    """Milestone 26: Projection-profile variance skew detection with confidence score."""
    gray = img.convert("L")
    # Downscale for fast, robust projection scoring
    if gray.width > 900:
        ratio = 900.0 / gray.width
        gray = gray.resize((900, max(100, int(gray.height * ratio))), Image.Resampling.BILINEAR)
    arr = np.asarray(gray, dtype=np.uint8)
    inv = (arr < 200).astype(np.float32)
    if float(inv.sum()) < 50.0:
        return {"angleDeg": 0.0, "confidence": 0.0, "needsReview": True}

    scores: list[tuple[float, float]] = []
    angle = -max_angle
    while angle <= max_angle + 1e-6:
        rot = Image.fromarray((inv * 255).astype(np.uint8), mode="L").rotate(
            angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0
        )
        proj = np.asarray(rot, dtype=np.float32).sum(axis=1)
        score = float(np.var(proj))
        scores.append((angle, score))
        angle = round(angle + step, 3)

    best_angle, best_score = max(scores, key=lambda x: x[1])
    zero_score = next((s for a, s in scores if abs(a) < 1e-3), best_score)
    median_score = float(np.median([s for _, s in scores]))
    confidence = round(min(1.0, max(0.0, (best_score - median_score) / max(1.0, best_score))), 3)
    return {
        "angleDeg": round(best_angle, 2),
        "confidence": confidence,
        "zeroAngleScore": round(zero_score, 2),
        "bestScore": round(best_score, 2),
        "needsReview": confidence < 0.25 or abs(best_angle) >= 6.0,
    }


def deskew_scanned_pages(
    source_path: str | Path,
    output_path: str | Path,
    *,
    dpi: int = 150,
    min_angle_deg: float = 0.5,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 26: Deskew scanned pages and return per-page angle + confidence review."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Deskew scanned pages")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "deskewing")
        n_pages = len(pdf.pages)

    out_pdf = pikepdf.new()
    reports: list[dict[str, Any]] = []
    for idx in range(n_pages):
        img = render_page_rgb(data, idx, dpi=float(dpi))
        skew = detect_skew_angle(img)
        angle = skew["angleDeg"]
        applied = abs(angle) >= min_angle_deg
        if applied:
            img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(255, 255, 255))
        jbuf = BytesIO()
        img.save(jbuf, format="JPEG", quality=88, optimize=True)
        w_pt = img.width * 72.0 / dpi
        h_pt = img.height * 72.0 / dpi
        page = out_pdf.add_blank_page(page_size=(w_pt, h_pt))
        img_s = out_pdf.make_stream(jbuf.getvalue())
        img_s[Name("/Type")] = Name("/XObject")
        img_s[Name("/Subtype")] = Name("/Image")
        img_s[Name("/Width")] = img.width
        img_s[Name("/Height")] = img.height
        img_s[Name("/ColorSpace")] = Name("/DeviceRGB")
        img_s[Name("/BitsPerComponent")] = 8
        img_s[Name("/Filter")] = Name("/DCTDecode")
        page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": img_s}))
        cmd = f"q {w_pt:.3f} 0 0 {h_pt:.3f} 0 0 cm /Im0 Do Q\n".encode("ascii")
        page.obj[Name("/Contents")] = out_pdf.make_stream(cmd)
        reports.append({"page": idx + 1, "applied": applied, **skew})

    out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {"sourceSha256": digest, "pages": reports, **pub}


def impose_nup(
    source_path: str | Path,
    output_path: str | Path,
    *,
    cols: int = 2,
    rows: int = 1,
    sheet_size: str | list[float] = "letter",
    landscape: bool = True,
    gutter_pt: float = 12.0,
    margin_pt: float = 18.0,
    allow_drop_widgets: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 27: Two-up, four-up, and configurable N-up imposition layout."""
    if not (1 <= cols <= 6 and 1 <= rows <= 6):
        raise ProductionRefusal("INVALID_NUP", "cols and rows must be between 1 and 6.")
    sw, sh = _resolve_target_size(sheet_size)
    if landscape and sw < sh:
        sw, sh = sh, sw
    elif not landscape and sw > sh:
        sw, sh = sh, sw

    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="N-up imposition")
    with open_pdf_bytes(data) as src_pdf:
        refuse_if_signed(src_pdf, "N-up imposition")
        widgets = detect_form_widgets(src_pdf)
        if widgets > 0 and not allow_drop_widgets:
            raise ProductionRefusal("UNSUPPORTED_PRESERVATION", f"Source contains {widgets} interactive form widget(s); confirm drop before N-up imposition.")
        per_sheet = cols * rows
        cell_w = (sw - 2 * margin_pt - (cols - 1) * gutter_pt) / cols
        cell_h = (sh - 2 * margin_pt - (rows - 1) * gutter_pt) / rows
        out_pdf = pikepdf.new()
        n = len(src_pdf.pages)

        for start in range(0, n, per_sheet):
            sheet = out_pdf.add_blank_page(page_size=(sw, sh))
            xobjs: dict[str, Any] = {}
            cmds: list[str] = []
            for slot in range(per_sheet):
                pi = start + slot
                if pi >= n:
                    break
                p = src_pdf.pages[pi]
                cb = effective_box(p, "/CropBox")
                pw, ph = cb[2] - cb[0], cb[3] - cb[1]
                col = slot % cols
                row = slot // cols
                ox = margin_pt + col * (cell_w + gutter_pt)
                oy = sh - margin_pt - (row + 1) * cell_h - row * gutter_pt
                scale = min(cell_w / max(1.0, pw), cell_h / max(1.0, ph))
                dx = ox + (cell_w - pw * scale) / 2.0 - cb[0] * scale
                dy = oy + (cell_h - ph * scale) / 2.0 - cb[1] * scale
                xo_name = f"/LPNup{slot}"
                xobjs[xo_name] = out_pdf.copy_foreign(p.as_form_xobject())
                cmds.append(f"q {scale:.6f} 0 0 {scale:.6f} {dx:.3f} {dy:.3f} cm {xo_name} Do Q")
            sheet.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
            sheet.obj[Name("/Contents")] = out_pdf.make_stream("\n".join(cmds).encode("ascii"))
        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "sourcePages": n,
        "outputSheets": math.ceil(n / (cols * rows)),
        "layout": f"{cols}x{rows}",
        "sheetSizePt": [round(sw, 2), round(sh, 2)],
        **pub,
    }


def impose_booklet(
    source_path: str | Path,
    output_path: str | Path,
    *,
    sheet_size: str | list[float] = "letter",
    binding_edge: str = "left",
    margin_pt: float = 12.0,
    allow_drop_widgets: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 28: Saddle-stitch booklet imposition with configurable binding edge (left, right, top)."""
    if binding_edge not in ("left", "right", "top"):
        raise ProductionRefusal("INVALID_BINDING", "binding_edge must be 'left', 'right', or 'top'.")
    sw, sh = _resolve_target_size(sheet_size)
    if binding_edge in ("left", "right") and sw < sh:
        sw, sh = sh, sw
    elif binding_edge == "top" and sw > sh:
        sw, sh = sh, sw

    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Booklet imposition")
    with open_pdf_bytes(data) as src_pdf:
        refuse_if_signed(src_pdf, "booklet imposition")
        widgets = detect_form_widgets(src_pdf)
        if widgets > 0 and not allow_drop_widgets:
            raise ProductionRefusal("UNSUPPORTED_PRESERVATION", f"Source contains {widgets} interactive form widget(s); confirm drop before booklet imposition.")
        n = len(src_pdf.pages)
        padded = int(math.ceil(n / 4.0) * 4)
        spreads: list[tuple[int | None, int | None]] = []
        lo, hi = 0, padded - 1
        front = True
        while lo < hi:
            pair = (hi if hi < n else None, lo if lo < n else None) if front else (lo if lo < n else None, hi if hi < n else None)
            if binding_edge == "right":
                pair = (pair[1], pair[0])
            spreads.append(pair)
            lo += 1
            hi -= 1
            front = not front

        out_pdf = pikepdf.new()
        for left_i, right_i in spreads:
            sheet = out_pdf.add_blank_page(page_size=(sw, sh))
            xobjs: dict[str, Any] = {}
            cmds: list[str] = []
            slots = (
                [(0, 0, sw / 2, sh), (sw / 2, 0, sw / 2, sh)]
                if binding_edge in ("left", "right")
                else [(0, sh / 2, sw, sh / 2), (0, 0, sw, sh / 2)]
            )
            for slot_idx, src_i in enumerate((left_i, right_i)):
                if src_i is None:
                    continue
                p = src_pdf.pages[src_i]
                cb = effective_box(p, "/CropBox")
                pw, ph = cb[2] - cb[0], cb[3] - cb[1]
                sx, sy, cw, ch = slots[slot_idx]
                avail_w, avail_h = max(10.0, cw - 2 * margin_pt), max(10.0, ch - 2 * margin_pt)
                scale = min(avail_w / max(1.0, pw), avail_h / max(1.0, ph))
                dx = sx + (cw - pw * scale) / 2.0 - cb[0] * scale
                dy = sy + (ch - ph * scale) / 2.0 - cb[1] * scale
                xn = f"/LPBk{slot_idx}"
                xobjs[xn] = out_pdf.copy_foreign(p.as_form_xobject())
                cmds.append(f"q {scale:.6f} 0 0 {scale:.6f} {dx:.3f} {dy:.3f} cm {xn} Do Q")
            if xobjs:
                sheet.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
            sheet.obj[Name("/Contents")] = out_pdf.make_stream("\n".join(cmds).encode("ascii"))
        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "sourcePages": n,
        "paddedPages": padded,
        "outputSides": len(spreads),
        "bindingEdge": binding_edge,
        "spreadOrder": [[(a + 1) if a is not None else None, (b + 1) if b is not None else None] for a, b in spreads],
        **pub,
    }


def tile_poster(
    source_path: str | Path,
    output_path: str | Path,
    *,
    cols: int = 2,
    rows: int = 2,
    overlap_pt: float = 18.0,
    page_range: str | list[int] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 29: Poster / tiled-page output splitting each page across cols x rows tiles with overlap."""
    if not (1 <= cols <= 5 and 1 <= rows <= 5):
        raise ProductionRefusal("INVALID_TILE", "cols and rows must be between 1 and 5.")
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Poster tiling")
    with open_pdf_bytes(data) as src_pdf:
        refuse_if_signed(src_pdf, "poster tiling")
        indices = parse_page_ranges(page_range, len(src_pdf.pages))
        out_pdf = pikepdf.new()
        tiles_written = 0
        for idx in indices:
            p = src_pdf.pages[idx]
            cb = effective_box(p, "/CropBox")
            pw, ph = cb[2] - cb[0], cb[3] - cb[1]
            tile_w = pw / cols + overlap_pt
            tile_h = ph / rows + overlap_pt
            for r in range(rows):
                for c in range(cols):
                    x0 = max(cb[0], cb[0] + c * (pw / cols) - (overlap_pt / 2.0 if c > 0 else 0.0))
                    x1 = min(cb[2], x0 + tile_w)
                    y1 = min(cb[3], cb[3] - r * (ph / rows) + (overlap_pt / 2.0 if r > 0 else 0.0))
                    y0 = max(cb[1], y1 - tile_h)
                    tw, th = max(10.0, x1 - x0), max(10.0, y1 - y0)
                    tpage = out_pdf.add_blank_page(page_size=(tw, th))
                    tpage.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/LPTile": out_pdf.copy_foreign(p.as_form_xobject())}))
                    cmd = f"q 1 0 0 1 {-x0:.3f} {-y0:.3f} cm /LPTile Do Q\n".encode("ascii")
                    tpage.obj[Name("/Contents")] = out_pdf.make_stream(cmd)
                    tiles_written += 1
        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "sourcePages": len(indices),
        "tilesWritten": tiles_written,
        "grid": f"{cols}x{rows}",
        "overlapPt": overlap_pt,
        **pub,
    }
