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

from .common import (
    ProductionRefusal,
    extract_all_text,
    open_pdf_bytes,
    publish_output_pdf,
    read_snapshot,
    refuse_if_signed,
    render_page_rgb,
    save_pdf_bytes,
    temporary_output_root,
)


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


def _detect_scanned_page_dpi(page: pikepdf.Page) -> float:
    """C8: Estimate native resolution of a scanned page from its embedded Image XObjects."""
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
            for _, obj in xo.items():
                if hasattr(obj, "get") and obj.get("/Subtype") == Name("/Image"):
                    iw = float(obj.get("/Width", 0) or 0)
                    ih = float(obj.get("/Height", 0) or 0)
                    if iw > 0 and ih > 0:
                        best_dpi = max(best_dpi, iw / pw_in, ih / ph_in)
    if best_dpi <= 0.0:
        return 200.0
    return float(max(100.0, min(600.0, round(best_dpi, 1))))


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
        # B19: Strictly contiguous edge-connected scan inward from each outer border.
        # Stops at the FIRST non-dark row/column so interior rules/lines are never erased.
        h, w = gray.shape
        margin_x = max(4, int(w * 0.04))
        margin_y = max(4, int(h * 0.04))
        for y in range(margin_y):
            if np.mean(gray[y, :] < 95) > 0.55:
                arr[y, :, :] = 255.0
            else:
                break
        for y in range(h - 1, max(-1, h - 1 - margin_y), -1):
            if np.mean(gray[y, :] < 95) > 0.55:
                arr[y, :, :] = 255.0
            else:
                break
        for x in range(margin_x):
            if np.mean(gray[:, x] < 95) > 0.55:
                arr[:, x, :] = 255.0
            else:
                break
        for x in range(w - 1, max(-1, w - 1 - margin_x), -1):
            if np.mean(gray[:, x] < 95) > 0.55:
                arr[:, x, :] = 255.0
            else:
                break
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
    page_reports: list[dict[str, Any]] = []

    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "scan cleanup")
        if excluded and len(excluded) >= len(pdf.pages):
            raise ProductionRefusal("EMPTY_OUTPUT", "Cannot exclude every page from the document.")
        for idx, p in enumerate(pdf.pages):
            if idx in excluded:
                page_reports.append({"page": idx + 1, "action": "excluded_blank_recoverable"})
                continue
            p_info = cls_info["pages"][idx]
            p_cls = p_info["classification"]
            text_chars = int(p_info.get("nativeTextChars", 0) or 0)
            # B1: ONLY rasterize pure image-only scanned pages (no native text and no searchable OCR text layer).
            if p_cls != "scanned_image" or text_chars > 0:
                page_reports.append({"page": idx + 1, "action": "preserved_native_vector"})
                continue
            # C8: Keep the scan's own native DPI unless caller explicitly requested a DPI override.
            eff_dpi = float(dpi) if dpi is not None else _detect_scanned_page_dpi(p)
            raw_img = render_page_rgb(data, idx, dpi=eff_dpi)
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
            clean_img.save(jbuf, format="JPEG", quality=90, optimize=True)
            w_pt = clean_img.width * 72.0 / eff_dpi
            h_pt = clean_img.height * 72.0 / eff_dpi
            im_s = pdf.make_stream(jbuf.getvalue())
            im_s[Name("/Type")] = Name("/XObject")
            im_s[Name("/Subtype")] = Name("/Image")
            im_s[Name("/Width")] = clean_img.width
            im_s[Name("/Height")] = clean_img.height
            im_s[Name("/ColorSpace")] = Name("/DeviceRGB")
            im_s[Name("/BitsPerComponent")] = 8
            im_s[Name("/Filter")] = Name("/DCTDecode")
            p.obj[Name("/MediaBox")] = pikepdf.Array([0, 0, w_pt, h_pt])
            if "/CropBox" in p.obj:
                del p.obj["/CropBox"]
            if "/Rotate" in p.obj:
                del p.obj["/Rotate"]
            p.obj[Name("/Resources")] = Dictionary(XObject=Dictionary({"/Im0": im_s}))
            p.obj[Name("/Contents")] = pdf.make_stream(f"q {w_pt:.3f} 0 0 {h_pt:.3f} 0 0 cm /Im0 Do Q\n".encode("ascii"))
            page_reports.append({"page": idx + 1, "action": "restored_scan", "dpi": round(eff_dpi, 1), **meta})

        # Delete excluded blank pages in reverse order so all surviving pages, outlines, labels, forms, attachments & session remain intact.
        for idx in sorted(excluded, reverse=True):
            if 0 <= idx < len(pdf.pages):
                del pdf.pages[idx]

        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "excludedBlankPages": sorted(p + 1 for p in excluded),
        "pages": page_reports,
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
                ocr_applied = True
                ocr_status = "applied"
                ocr_backend = str(ocr_res.get("backend") or mapped_backend or "auto")
                ocr_pages = len(ocr_res.get("pages") or [])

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
                "ocrFallback": False,
            },
            **pub,
        }
