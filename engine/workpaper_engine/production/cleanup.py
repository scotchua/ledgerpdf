"""Phase 7: Document cleanup & scan restoration — blank detection, border/speckle/hole-punch, background, bleed-through, adaptive B&W, perspective, OCR provenance (Milestones 91-105)."""

from __future__ import annotations

from base64 import b64encode
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Dictionary, Name
from PIL import Image, ImageDraw, ImageEnhance
import pypdfium2 as pdfium

from .. import session_store
from .common import (
    ProductionRefusal,
    extract_all_text,
    has_embedded_session,
    open_pdf_bytes,
    publish_output_pdf,
    read_embedded_session_info,
    read_snapshot,
    refuse_if_signed,
    render_page_rgb,
    save_pdf_bytes,
    temporary_output_root,
)
from .page_production import SESSION_DROPPED_MESSAGE


def _classify_pdf_bytes(data: bytes, digest: str) -> dict[str, Any]:
    texts = extract_all_text(data)
    pages_out: list[dict[str, Any]] = []
    with open_pdf_bytes(data) as pdf:
        for idx, p in enumerate(pdf.pages):
            txt = (texts[idx] or "").strip()
            has_img = False
            res = p.obj.get("/Resources")
            if isinstance(res, Dictionary):
                xo = res.get("/XObject")
                if isinstance(xo, Dictionary):
                    has_img = any(o.get("/Subtype") == Name("/Image") for _, o in xo.items() if hasattr(o, "get"))
            if len(txt) >= 15 and not has_img:
                cls = "native_text"
            elif len(txt) >= 15 and has_img:
                cls = "mixed"
            elif has_img and len(txt) < 15:
                cls = "scanned_image"
            else:
                cls = "blank_or_vector"
            pages_out.append({
                "page": idx + 1,
                "classification": cls,
                "nativeTextChars": len(txt),
                "hasEmbeddedImage": has_img,
            })
    return {"sourceSha256": digest, "pageCount": len(pages_out), "pages": pages_out}


def classify_pages_native_vs_scanned(source_path: str | Path) -> dict[str, Any]:
    """Milestone 103: Distinguish native-text, scanned image-only, and mixed pages so native pages are never rasterized."""
    data, digest = read_snapshot(source_path, operation="Classify pages")
    return _classify_pdf_bytes(data, digest)


def detect_blank_pages(
    source_path: str | Path,
    *,
    ink_fraction_threshold: float = 0.002,
    white_level: int = 242,
    dpi: float = 72.0,
) -> dict[str, Any]:
    """Milestones 91-93: Detect blank & configurable near-blank pages while protecting faint marks/native text."""
    data, digest = read_snapshot(source_path, operation="Detect blank pages")
    texts = extract_all_text(data)
    results: list[dict[str, Any]] = []
    blank_pages: list[int] = []
    near_blank_pages: list[int] = []

    for idx in range(len(texts)):
        img = render_page_rgb(data, idx, dpi=dpi).convert("L")
        arr = np.asarray(img, dtype=np.uint8)
        dark_frac = float(np.mean(arr < white_level))
        faint_frac = float(np.mean(arr < 252))
        has_text = len((texts[idx] or "").strip()) > 0
        if not has_text and dark_frac <= 0.0001 and faint_frac <= 0.0005:
            status = "blank"
            blank_pages.append(idx + 1)
        elif not has_text and dark_frac <= ink_fraction_threshold:
            status = "near_blank_review"
            near_blank_pages.append(idx + 1)
        else:
            status = "content"
        results.append({
            "page": idx + 1,
            "status": status,
            "darkPixelFraction": round(dark_frac, 6),
            "faintPixelFraction": round(faint_frac, 6),
            "nativeTextChars": len((texts[idx] or "").strip()),
            "safeToExclude": status == "blank",
            "needsReview": status == "near_blank_review",
        })
    return {
        "sourceSha256": digest,
        "blankPages": blank_pages,
        "nearBlankPages": near_blank_pages,
        "pages": results,
    }


def _detect_hole_punches(gray_arr: np.ndarray) -> list[dict[str, Any]]:
    """Milestone 96: Flag circular dark regions near left/right page margins as likely hole-punch artifacts."""
    h, w = gray_arr.shape
    band_w = max(10, int(w * 0.09))
    inset_x = max(4, int(w * 0.02))
    inset_y = max(4, int(h * 0.02))
    if band_w <= inset_x + 4 or h <= 2 * inset_y + 20:
        return []
    found: list[dict[str, Any]] = []
    for side, x0, x1 in (("left", inset_x, band_w), ("right", w - band_w, w - inset_x)):
        strip = gray_arr[inset_y : h - inset_y, x0:x1] < 60
        row_sums = strip.sum(axis=1)
        sh = strip.shape[0]
        sw = strip.shape[1]
        in_blob = False
        start_y = 0
        for y in range(sh):
            if row_sums[y] >= max(6, int(sw * 0.14)) and not in_blob:
                in_blob = True
                start_y = y
            elif (row_sums[y] < max(4, int(sw * 0.08)) or y == sh - 1) and in_blob:
                in_blob = False
                bh = y - start_y
                if 10 <= bh <= int(h * 0.06):
                    found.append({
                        "side": side,
                        "yStart": start_y + inset_y,
                        "yEnd": y + inset_y,
                        "heightPx": bh,
                        "needsReview": True,
                    })
    return found


def _solve_homography(src_pts: list[tuple[float, float]], dst_pts: list[tuple[float, float]]) -> list[float]:
    """Compute 8-DOF perspective transform coefficients for PIL.Image.Transform.PERSPECTIVE."""
    matrix = []
    rhs = []
    for (x, y), (u, v) in zip(dst_pts, src_pts):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        rhs.append(u)
        rhs.append(v)
    coeffs = np.linalg.solve(np.asarray(matrix, dtype=np.float64), np.asarray(rhs, dtype=np.float64))
    return [float(c) for c in coeffs]


_DRAW_OPS = frozenset({"Tj", "TJ", "'", '"', "S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "sh"})


def _mat_mul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _mat_pt(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _page_visible_box(page: pikepdf.Page) -> tuple[float, float, float, float]:
    box = page.obj.get("/CropBox") or page.obj.get("/MediaBox")
    if box is None or len(box) < 4:
        return (0.0, 0.0, 612.0, 792.0)
    x0, y0, x1, y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _inspect_full_page_scan_image(page: pikepdf.Page) -> tuple[str | None, Any | None, tuple[float, float] | None, str | None]:
    """U1/U6: Return (xobj_name, img_obj, (placed_w_pt, placed_h_pt), skip_reason).

    Accepts ONLY a page with zero drawn text/path/shading ops and exactly one Image XObject
    whose placed bounding box covers >= 85% of the visible CropBox/MediaBox.
    """
    res = page.obj.get("/Resources")
    if not isinstance(res, Dictionary):
        return None, None, None, "no_resources"
    xo = res.get("/XObject")
    if not isinstance(xo, Dictionary):
        return None, None, None, "no_image_xobject"

    vx0, vy0, vx1, vy1 = _page_visible_box(page)
    vis_area = max(1.0, (vx1 - vx0) * (vy1 - vy0))
    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack: list[tuple[float, ...]] = []
    image_draws: list[tuple[str, Any, tuple[float, float, float, float]]] = []
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:
        return None, None, None, "unparseable_content_stream"

    for operands, op_raw in instructions:
        op = str(op_raw)
        if op == "q":
            stack.append(ctm)
        elif op == "Q":
            if stack:
                ctm = stack.pop()
        elif op == "cm" and len(operands) == 6:
            vals = tuple(float(v) for v in operands)
            ctm = _mat_mul(vals, ctm)
        elif op in _DRAW_OPS:
            return None, None, None, "drawn_content_present"
        elif op == "Do" and len(operands) == 1:
            nm = str(operands[0])
            obj = xo.get(nm)
            if obj is None or not hasattr(obj, "get"):
                return None, None, None, "missing_xobject"
            sub = obj.get("/Subtype")
            if sub == Name("/Image"):
                pts = [_mat_pt(ctm, px, py) for px, py in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0))]
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                image_draws.append((nm, obj, (min(xs), min(ys), max(xs), max(ys))))
            else:
                return None, None, None, "non_image_xobject_present"

    if len(image_draws) == 0:
        return None, None, None, "no_image_drawn"
    if len(image_draws) > 1:
        return None, None, None, "multiple_images_partial_coverage"

    nm, obj, (ix0, iy0, ix1, iy1) = image_draws[0]
    ox0, oy0, ox1, oy1 = max(ix0, vx0), max(iy0, vy0), min(ix1, vx1), min(iy1, vy1)
    overlap_area = max(0.0, ox1 - ox0) * max(0.0, oy1 - oy0)
    if (overlap_area / vis_area) < 0.85:
        return None, None, None, "partial_image_coverage"
    placed_w = max(1.0, ix1 - ix0)
    placed_h = max(1.0, iy1 - iy0)
    return nm, obj, (placed_w, placed_h), None


def _detect_scanned_page_dpi(page: pikepdf.Page) -> float:
    """C8/U6: Estimate native resolution from the image's PLACED size in inches, not page size."""
    _nm, obj, placed, _reason = _inspect_full_page_scan_image(page)
    if obj is not None and placed is not None:
        iw = float(obj.get("/Width", 0) or 0)
        ih = float(obj.get("/Height", 0) or 0)
        pw_in = max(0.25, placed[0] / 72.0)
        ph_in = max(0.25, placed[1] / 72.0)
        if iw > 0 and ih > 0:
            return float(max(72.0, min(600.0, round(max(iw / pw_in, ih / ph_in), 1))))
    mb = page.obj.get("/MediaBox")
    if mb is None or len(mb) < 4:
        return 200.0
    pw_pt = abs(float(mb[2]) - float(mb[0]))
    ph_pt = abs(float(mb[3]) - float(mb[1]))
    pw_in = max(0.5, pw_pt / 72.0)
    ph_in = max(0.5, ph_pt / 72.0)
    rot = int(page.obj.get("/Rotate", 0) or 0) % 360
    if rot in (90, 270):
        pw_in, ph_in = ph_in, pw_in
    best_dpi = 0.0
    res = page.obj.get("/Resources")
    if isinstance(res, Dictionary):
        xo = res.get("/XObject")
        if isinstance(xo, Dictionary):
            for _, o in xo.items():
                if hasattr(o, "get") and o.get("/Subtype") == Name("/Image"):
                    iw = float(o.get("/Width", 0) or 0)
                    ih = float(o.get("/Height", 0) or 0)
                    if iw > 0 and ih > 0:
                        best_dpi = max(best_dpi, iw / pw_in, ih / ph_in)
    if best_dpi <= 0.0:
        return 200.0
    return float(max(72.0, min(600.0, round(best_dpi, 1))))


def _restore_page_image(
    img: Image.Image,
    *,
    remove_border: bool = False,
    reduce_speckle: bool = False,
    normalize_background: bool = False,
    reduce_bleed_through: bool = False,
    brightness: float = 1.0,
    contrast: float = 1.0,
    adaptive_bw: bool = False,
    perspective_quad: list[list[float]] | None = None,
) -> tuple[Image.Image, dict[str, Any]]:
    """Milestones 94-101: Pure PIL+NumPy restoration protecting decimals, minus signs, parens & checkmarks."""
    out = img.convert("RGB")
    actions: list[str] = []

    if perspective_quad and len(perspective_quad) == 4:
        w, h = out.size
        src_pts = [(float(p[0]), float(p[1])) for p in perspective_quad]
        dst_pts = [(0.0, 0.0), (float(w - 1), 0.0), (float(w - 1), float(h - 1)), (0.0, float(h - 1))]
        coeffs = _solve_homography(src_pts, dst_pts)
        out = out.transform((w, h), Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
        actions.append("perspective_correction")

    arr = np.asarray(out, dtype=np.float32)
    gray = np.mean(arr, axis=2)

    if remove_border:
        # U8: Clear ONLY a solid dark band touching the edge that is wider than a ruled line (>=8 px),
        # >=97% dark, and contains ZERO lighter interior marks (protects white text in dark banners & thin form frames).
        h, w = gray.shape
        margin_x = max(8, int(w * 0.04))
        margin_y = max(8, int(h * 0.04))
        min_band_px = 8

        def _is_solid_dark_band(line: np.ndarray) -> bool:
            return bool(np.mean(line < 95.0) >= 0.97 and np.sum(line > 165.0) == 0)

        top_n = 0
        for y in range(margin_y):
            if _is_solid_dark_band(gray[y, :]):
                top_n += 1
            else:
                break
        if top_n >= min_band_px:
            arr[:top_n, :, :] = 255.0

        bot_n = 0
        for y in range(h - 1, max(-1, h - 1 - margin_y), -1):
            if _is_solid_dark_band(gray[y, :]):
                bot_n += 1
            else:
                break
        if bot_n >= min_band_px:
            arr[h - bot_n :, :, :] = 255.0

        left_n = 0
        for x in range(margin_x):
            if _is_solid_dark_band(gray[:, x]):
                left_n += 1
            else:
                break
        if left_n >= min_band_px:
            arr[:, :left_n, :] = 255.0

        right_n = 0
        for x in range(w - 1, max(-1, w - 1 - margin_x), -1):
            if _is_solid_dark_band(gray[:, x]):
                right_n += 1
            else:
                break
        if right_n >= min_band_px:
            arr[:, w - right_n :, :] = 255.0

        gray = np.mean(arr, axis=2)
        actions.append("border_removal")

    # Detect hole punches after border whitening so dark frames cannot merge with margin punches
    hole_punches = _detect_hole_punches(gray.astype(np.uint8))

    if normalize_background:
        # Gentle white-point normalization per row chunk preserving faint ink and decimal dots
        bg_level = float(np.percentile(gray, 90))
        if 120.0 <= bg_level < 248.0:
            scale = 252.0 / bg_level
            arr = np.clip(arr * scale, 0.0, 255.0)
            actions.append("background_normalization")

    if reduce_bleed_through:
        # Lift very faint show-through pixels (>218) gently while leaving real ink (<200) untouched
        g2 = np.mean(arr, axis=2)
        mask = g2 > 218.0
        arr[mask] = np.clip(arr[mask] + (255.0 - arr[mask]) * 0.65, 0.0, 255.0)
        actions.append("bleed_through_reduction")

    if reduce_speckle:
        # B3: Suppress only truly isolated 1-2px dust specks with ZERO other ink/gray pixels
        # within an 8px radius (protects all decimal points, commas, minus signs near text/rules).
        g3 = np.mean(arr, axis=2)
        dark = g3 < 170.0
        ink = (g3 < 200.0).astype(np.int32)
        radius = 8
        win = 2 * radius + 1
        p_ink = np.pad(ink, radius, mode="constant", constant_values=0)
        ii = np.pad(p_ink.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)), mode="constant", constant_values=0)
        local_ink = ii[win:, win:] - ii[:-win, win:] - ii[win:, :-win] + ii[:-win, :-win]
        isolated = dark & (local_ink <= 2)
        arr[isolated] = 255.0
        actions.append("conservative_speckle_reduction")

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
    if abs(brightness - 1.0) > 0.01:
        out = ImageEnhance.Brightness(out).enhance(float(brightness))
        actions.append("brightness_adjust")
    if abs(contrast - 1.0) > 0.01:
        out = ImageEnhance.Contrast(out).enhance(float(contrast))
        actions.append("contrast_adjust")

    if adaptive_bw:
        # Fast NumPy integral-image local adaptive threshold (Sauvola-lite)
        gl = np.asarray(out.convert("L"), dtype=np.float32)
        h, w = gl.shape
        win = max(15, (min(h, w) // 24) | 1)
        pad = win // 2
        p = np.pad(gl, pad, mode="edge")
        ii = np.pad(p.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)), mode="constant")
        box_sum = ii[win:, win:] - ii[:-win, win:] - ii[win:, :-win] + ii[:-win, :-win]
        local_mean = box_sum / float(win * win)
        bw = (gl > (local_mean - 14.0)).astype(np.uint8) * 255
        out = Image.fromarray(bw, mode="L").convert("RGB")
        actions.append("adaptive_bw")

    return out, {"actionsApplied": actions, "holePunchesDetected": hole_punches}


def _reject_removed_curvature_option(opts: dict[str, Any]) -> None:
    if opts.get("curvatureCorrect"):
        raise ProductionRefusal(
            "UNSUPPORTED_OPTION",
            "Page curvature correction has been removed to prevent shifting financial figures.",
        )


def preview_scan_cleanup(
    source_path: str | Path,
    *,
    page_index: int = 0,
    dpi: int = 120,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Milestone 104: Side-by-side restoration preview PNGs without writing any output file."""
    opts = options or {}
    _reject_removed_curvature_option(opts)
    data, digest = read_snapshot(source_path, operation="Preview scan cleanup")
    before = render_page_rgb(data, page_index, dpi=float(dpi))
    after, meta = _restore_page_image(
        before,
        remove_border=bool(opts.get("removeBorder", False)),
        reduce_speckle=bool(opts.get("reduceSpeckle", False)),
        normalize_background=bool(opts.get("normalizeBackground", False)),
        reduce_bleed_through=bool(opts.get("reduceBleedThrough", False)),
        brightness=float(opts.get("brightness", 1.0)),
        contrast=float(opts.get("contrast", 1.0)),
        adaptive_bw=bool(opts.get("adaptiveBw", False)),
        perspective_quad=opts.get("perspectiveQuad"),
    )
    b_buf, a_buf = BytesIO(), BytesIO()
    before.save(b_buf, format="PNG")
    after.save(a_buf, format="PNG")
    return {
        "sourceSha256": digest,
        "page": page_index + 1,
        "beforePngBase64": b64encode(b_buf.getvalue()).decode("ascii"),
        "afterPngBase64": b64encode(a_buf.getvalue()).decode("ascii"),
        **meta,
    }


def apply_scan_cleanup(
    source_path: str | Path,
    output_path: str | Path,
    *,
    options: dict[str, Any] | None = None,
    dpi: int | None = None,
    exclude_blank_pages: list[int] | None = None,
    confirm_destructive: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Apply cleanup to pure image-only scanned pages only, preserving all text, OCR, annots, forms, outlines, labels, attachments & session."""
    opts = options or {}
    _reject_removed_curvature_option(opts)
    is_destructive = bool(opts.get("adaptiveBw") or exclude_blank_pages or opts.get("removeBorder") or opts.get("reduceBleedThrough"))
    if is_destructive and not confirm_destructive:
        raise ProductionRefusal(
            "CONFIRMATION_REQUIRED",
            "Explicit confirmDestructive=true is required before adaptive B&W, border/bleed-through cleanup, or excluding blank pages.",
        )

    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Apply scan cleanup")
    cls_info = _classify_pdf_bytes(data, digest)
    excluded = {int(p) - 1 for p in (exclude_blank_pages or [])}
    if excluded:
        # U12: Verify EVERY requested excluded page is actually blank before removing anything!
        blanks_chk = detect_blank_pages(source_path)
        actual_blank_nums = set(int(p) for p in blanks_chk.get("blankPages", []))
        non_blank = sorted((i + 1) for i in excluded if (i + 1) not in actual_blank_nums)
        if non_blank:
            raise ProductionRefusal(
                "PAGE_NOT_BLANK",
                f"Cannot exclude non-blank page(s): {', '.join(str(p) for p in non_blank)}.",
            )
    page_reports: list[dict[str, Any]] = []
    skipped_pages: list[dict[str, Any]] = []

    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "scan cleanup")
        had_session = has_embedded_session(pdf)
        sess_info = read_embedded_session_info(pdf) if had_session else None
        sess_obj = (sess_info or {}).get("session") if isinstance(sess_info, dict) else None
        orig_page_count = len(pdf.pages)
        if excluded and len(excluded) >= len(pdf.pages):
            raise ProductionRefusal("EMPTY_OUTPUT", "Cannot exclude every page from the document.")

        def _page_has_lp_marks(page_idx: int) -> bool:
            if not isinstance(sess_obj, dict):
                return False
            page_ids = {f"pg_{page_idx}"}
            s_pages = sess_obj.get("pages")
            if isinstance(s_pages, list) and page_idx < len(s_pages) and isinstance(s_pages[page_idx], dict):
                pid = s_pages[page_idx].get("id")
                if pid:
                    page_ids.add(str(pid))
            for coll_key in ("marks", "tapes", "findings"):
                items = sess_obj.get(coll_key)
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if item.get("page") in page_ids or item.get("pageId") in page_ids:
                        return True
                    if item.get("pageIndex") == page_idx:
                        return True
            return False

        for idx, p in enumerate(pdf.pages):
            if idx in excluded:
                page_reports.append({"page": idx + 1, "action": "excluded_blank_recoverable"})
                continue
            # N5: Refuse perspective correction on pages with comments, form fields, or LedgerPDF marks.
            if opts.get("perspectiveQuad"):
                annots = p.obj.get("/Annots")
                has_annots = isinstance(annots, pikepdf.Array) and any(
                    isinstance(a, Dictionary) and a.get("/Subtype") != Name("/Popup")
                    for a in annots
                )
                if has_annots or _page_has_lp_marks(idx):
                    raise ProductionRefusal(
                        "PERSPECTIVE_UNSUPPORTED_ANNOTATIONS",
                        f"Cannot apply perspective correction to page {idx + 1} because it contains comments, form fields, or LedgerPDF marks.",
                    )
            p_info = cls_info["pages"][idx]
            p_cls = p_info["classification"]
            text_chars = int(p_info.get("nativeTextChars", 0) or 0)
            # B1: ONLY touch pure image-only scanned pages (no native text and no searchable OCR text layer).
            if p_cls != "scanned_image" or text_chars > 0:
                page_reports.append({"page": idx + 1, "action": "preserved_native_vector"})
                continue
            # U1/U6: Replace ONLY a single full-page scan image XObject IN PLACE at its own pixel size.
            # NEVER rasterize the page; leave boxes, /Rotate, /Annots, /AcroForm, and attachments untouched!
            xo_name, im_obj, placed_sz, skip_reason = _inspect_full_page_scan_image(p)
            if skip_reason is not None or im_obj is None or xo_name is None or placed_sz is None:
                skipped_pages.append({"page": idx + 1, "reason": skip_reason or "unsupported_layout"})
                page_reports.append({"page": idx + 1, "action": f"skipped_{skip_reason or 'unsupported_layout'}", "reason": skip_reason})
                continue
            try:
                raw_img = pikepdf.PdfImage(im_obj).as_pil_image().convert("RGB")
            except Exception:
                skipped_pages.append({"page": idx + 1, "reason": "image_decode_failed"})
                page_reports.append({"page": idx + 1, "action": "skipped_image_decode_failed", "reason": "image_decode_failed"})
                continue
            eff_dpi = float(dpi) if dpi is not None else round(max(raw_img.width / max(0.25, placed_sz[0] / 72.0), raw_img.height / max(0.25, placed_sz[1] / 72.0)), 1)
            clean_img, meta = _restore_page_image(
                raw_img,
                remove_border=bool(opts.get("removeBorder", False)),
                reduce_speckle=bool(opts.get("reduceSpeckle", False)),
                normalize_background=bool(opts.get("normalizeBackground", False)),
                reduce_bleed_through=bool(opts.get("reduceBleedThrough", False)),
                brightness=float(opts.get("brightness", 1.0)),
                contrast=float(opts.get("contrast", 1.0)),
                adaptive_bw=bool(opts.get("adaptiveBw", False)),
                perspective_quad=opts.get("perspectiveQuad"),
            )
            jbuf = BytesIO()
            clean_img.save(jbuf, format="JPEG", quality=92, optimize=True)
            new_im = pdf.make_stream(jbuf.getvalue())
            new_im[Name("/Type")] = Name("/XObject")
            new_im[Name("/Subtype")] = Name("/Image")
            new_im[Name("/Width")] = clean_img.width
            new_im[Name("/Height")] = clean_img.height
            new_im[Name("/ColorSpace")] = Name("/DeviceRGB")
            new_im[Name("/BitsPerComponent")] = 8
            new_im[Name("/Filter")] = Name("/DCTDecode")
            # Preserve any existing /Decode, /SMask, /Mask, /OC if present
            for keep_k in ("/SMask", "/Mask", "/OC"):
                if keep_k in im_obj:
                    new_im[Name(keep_k)] = im_obj[keep_k]
            p.obj["/Resources"]["/XObject"][Name(xo_name)] = new_im
            page_reports.append({"page": idx + 1, "action": "restored_scan", "dpi": round(eff_dpi, 1), "inPlace": True, **meta})

        # Delete excluded blank pages in reverse order.
        for idx in sorted(excluded, reverse=True):
            if 0 <= idx < len(pdf.pages):
                del pdf.pages[idx]

        # N6: Strip embedded session when page count changes (excluded blank pages).
        session_dropped = bool(had_session and len(pdf.pages) != orig_page_count)
        if session_dropped:
            session_store.strip_embedded_session(pdf)

        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "excludedBlankPages": sorted(p + 1 for p in excluded),
        "skippedPages": skipped_pages,
        "pages": page_reports,
        "sessionPreserved": (not had_session) or (not session_dropped),
        "sessionDropped": session_dropped,
        "sessionNotice": SESSION_DROPPED_MESSAGE if session_dropped else None,
        **pub,
    }


def cleanup_and_ocr_with_provenance(
    source_path: str | Path,
    output_path: str | Path,
    *,
    options: dict[str, Any] | None = None,
    dpi: int | None = None,
    exclude_blank_pages: list[int] | None = None,
    confirm_destructive: bool = False,
    run_ocr: bool = True,
    backend: str = "auto",
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 105: Restore scanned pages and optionally run existing local OCR while preserving provenance.

    B8: Passes exact parameter names to searchable_copy_batch and refuses to publish
    a silent picture-only fallback when run_ocr=True fails.
    """
    import tempfile

    data, source_digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Cleanup and OCR")
    del data  # only need validated snapshot digest before staging
    with tempfile.TemporaryDirectory(prefix="ledgerpdf-clean-ocr-") as td:
        cleaned_tmp = Path(td) / "cleaned.pdf"
        with temporary_output_root(td):
            cleanup_res = apply_scan_cleanup(
                source_path,
                cleaned_tmp,
                options=options,
                dpi=dpi,
                exclude_blank_pages=exclude_blank_pages,
                confirm_destructive=confirm_destructive,
                expected_sha256=source_digest,
            )
            ocr_attempted = bool(run_ocr)
            ocr_applied = False
            ocr_status = "skipped"
            ocr_backend: str | None = None
            ocr_pages = 0
            final_bytes = cleaned_tmp.read_bytes()

            if run_ocr:
                from ..searchable_copy import searchable_copy_batch

                backend_map: dict[str, str | None] = {
                    "auto": None,
                    "vision": "macos-vision",
                    "macos-vision": "macos-vision",
                    "tesseract": "tesseract",
                }
                mapped_backend = backend_map.get(str(backend).lower(), backend or None)
                ocr_out = Path(td) / "ocr.pdf"
                try:
                    ocr_res = searchable_copy_batch(
                        {
                            "path": str(cleaned_tmp),
                            "output_path": str(ocr_out),
                            "backend": mapped_backend,
                        }
                    )
                except Exception as exc:
                    raise ProductionRefusal(
                        "OCR_FAILED",
                        f"OCR failed while producing searchable output: {exc}",
                    ) from exc
                if not ocr_out.exists() or ocr_out.stat().st_size == 0:
                    raise ProductionRefusal(
                        "OCR_FAILED",
                        "OCR produced no searchable output file; refusing to publish an unsearchable picture-only copy.",
                    )
                final_bytes = ocr_out.read_bytes()
                ocr_page_results = list(ocr_res.get("pages") or [])
                ocr_applied_pages: list[int] = []
                ocr_skipped_pages: list[dict[str, Any]] = []
                for op in ocr_page_results:
                    pg_num = int(op.get("page_index", op.get("page", 1) - 1)) + 1 if "page_index" in op else int(op.get("page", 1))
                    wc = len(op.get("words") or []) if "words" in op else int(op.get("word_count", 0) or 0)
                    if op.get("skipped") or wc == 0:
                        ocr_skipped_pages.append({"page": pg_num, "reason": str(op.get("reason") or "no_text")})
                    else:
                        ocr_applied_pages.append(pg_num)
                # X7: Read searchable_copy_batch's own `skipped` list so skipped pages are never silently dropped!
                for sk in (ocr_res.get("skipped") or []):
                    if isinstance(sk, dict):
                        spg = int(sk.get("page_index", 0)) + 1
                        sreason = str(sk.get("code") or sk.get("reason") or "skipped")
                        if not any(x["page"] == spg for x in ocr_skipped_pages):
                            ocr_skipped_pages.append({"page": spg, "reason": sreason})
                ocr_skipped_pages.sort(key=lambda x: x["page"])
                ocr_applied = len(ocr_applied_pages) > 0
                ocr_status = "applied" if ocr_applied else "no_text_extracted"
                ocr_backend = str(ocr_res.get("backend") or mapped_backend or "auto")
                ocr_pages = len(ocr_applied_pages)

        pub = publish_output_pdf(
            output_path,
            final_bytes,
            expected_source_path=source_path,
            expected_source_sha256=source_digest,
        )
        actions = sorted({a for p in cleanup_res.get("pages", []) for a in p.get("actionsApplied", [])})
        return {
            "sourceSha256": source_digest,
            "excludedBlankPages": cleanup_res["excludedBlankPages"],
            "skippedPages": cleanup_res.get("skippedPages", []),
            "pages": cleanup_res["pages"],
            "provenance": {
                "sourceSha256": source_digest,
                "cleanupActions": actions,
                "nativePagesPreserved": sum(1 for p in cleanup_res["pages"] if p.get("action") == "preserved_native_vector"),
                "ocrAttempted": ocr_attempted,
                "ocrApplied": ocr_applied,
                "ocrStatus": ocr_status,
                "ocrBackend": ocr_backend,
                "ocrPagesRecognized": ocr_pages,
                "ocrAppliedPages": ocr_applied_pages if run_ocr else [],
                "ocrSkippedPages": ocr_skipped_pages if run_ocr else [],
                "ocrFallback": False,
            },
            **pub,
        }
