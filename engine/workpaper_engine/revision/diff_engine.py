"""Visual and semantic page diff engine with filter transparency (Stage 4)."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image, ImageChops, ImageFilter
import pypdfium2 as pdfium

from ..form_calc import AppearanceReadBudget, shown_field_text
from ..geometry import PageGeom
from ..pdf_snapshot import read_pdf_snapshot
from .descriptors import RevisionInputError, _page_geometry

_MAX_DIFF_SIDE = 960
_FORBIDDEN_ACTION_NAMES = frozenset({Name("/JavaScript"), Name("/Launch"), Name("/SubmitForm"), Name("/ImportData")})


def inspect_embedded_actions(pdf: pikepdf.Pdf) -> list[dict[str, str]]:
    """Detect embedded scripts/actions WITHOUT executing any of them."""
    findings: list[dict[str, str]] = []
    oa = pdf.Root.get("/OpenAction")
    if isinstance(oa, Dictionary):
        s = oa.get("/S")
        if s in _FORBIDDEN_ACTION_NAMES or "/JS" in oa:
            findings.append({"location": "Catalog/OpenAction", "action": str(s or "/JS")})
    names = pdf.Root.get("/Names")
    if isinstance(names, Dictionary) and "/JavaScript" in names:
        findings.append({"location": "Catalog/Names/JavaScript", "action": "/JavaScript"})
    for idx, page in enumerate(pdf.pages):
        aa = page.obj.get("/AA")
        if isinstance(aa, Dictionary):
            findings.append({"location": f"Page[{idx}]/AA", "action": "additional_action"})
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for s_idx, a in enumerate(annots):
                if isinstance(a, Dictionary):
                    act = a.get("/A")
                    if isinstance(act, Dictionary) and (act.get("/S") in _FORBIDDEN_ACTION_NAMES or "/JS" in act):
                        findings.append({"location": f"Page[{idx}]/Annots[{s_idx}]/A", "action": str(act.get("/S") or "/JS")})
    return findings


def _page_annotations_summary(page_obj: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    annots = page_obj.get("/Annots")
    if not isinstance(annots, Array):
        return out
    for a in annots:
        if not isinstance(a, Dictionary):
            continue
        sub = str(a.get("/Subtype", ""))
        if sub == "/Widget":
            continue
        out.append({
            "subtype": sub,
            "name": str(a.get("/NM", "")),
            "contents": str(a.get("/Contents", "")),
            "state": str(a.get("/State", "")),
        })
    return out


def _page_form_values(page_obj: Any, budget: AppearanceReadBudget | None = None) -> dict[str, str]:
    vals: dict[str, str] = {}
    if budget is None:
        budget = AppearanceReadBudget()
    annots = page_obj.get("/Annots")
    if not isinstance(annots, Array):
        return vals
    for a in annots:
        if isinstance(a, Dictionary) and a.get("/Subtype") == Name("/Widget"):
            parent = a.get("/Parent")
            if not isinstance(parent, Dictionary):
                parent = {}
            t = str(a.get("/T", "")) or str(parent.get("/T", ""))
            if t:
                v = a.get("/V", parent.get("/V", ""))
                vals[t] = shown_field_text(a, v, budget) if v is not None else ""
    return vals


def _vector_and_image_counts(page_obj: Any) -> dict[str, Any]:
    images = 0
    res = page_obj.get("/Resources")
    if isinstance(res, Dictionary) and isinstance(res.get("/XObject"), Dictionary):
        for xo in res["/XObject"].values():
            if hasattr(xo, "get") and xo.get("/Subtype") == Name("/Image"):
                images += 1
    path_ops = 0
    has_inv = False
    content_sha = ""
    try:
        raw_c = page_obj.get("/Contents")
        if raw_c is not None:
            chunks = [bytes(s.read_bytes()) for s in raw_c] if isinstance(raw_c, Array) else [bytes(raw_c.read_bytes())]
            blob = b"\n".join(chunks)
            content_sha = sha256(blob).hexdigest()
            path_ops = len(re.findall(rb"\b(?:m|l|re|c|S|s|f|B)\b", blob))
            has_inv = bool(re.search(rb"\b3\s+Tr\b", blob))
    except Exception:
        pass
    return {
        "imageCount": images,
        "pathOpCount": path_ops,
        "hasInvisibleText": int(has_inv),
        "contentStreamSha256": content_sha,
    }


def _extract_lines(data: bytes, page_index: int) -> tuple[list[str], bool]:
    with pdfium.PdfDocument(data) as doc:
        page = doc[page_index]
        tp = page.get_textpage()
        try:
            count = tp.count_chars()
            truncated = count > 200_000
            raw = tp.get_text_range(0, min(count, 200_000)) if count > 0 else ""
        finally:
            tp.close()
            page.close()
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return lines, truncated


def _render_rgb(data: bytes, page_index: int, max_side: int) -> Image.Image:
    with pdfium.PdfDocument(data) as doc:
        page = doc[page_index]
        w, h = page.get_size()
        scale = min(2.0, max_side / max(1.0, max(w, h)))
        bmp = page.render(scale=max(0.1, scale))
        try:
            return bmp.to_pil().convert("RGB")
        finally:
            bmp.close()
            page.close()


def _diff_regions_from_mask(mask: Image.Image, max_regions: int = 32) -> list[list[float]]:
    arr = np.asarray(mask, dtype=np.uint8)
    if arr.max() == 0:
        return []
    h, w = arr.shape
    ys, xs = np.where(arr > 0)
    if len(xs) == 0:
        return []
    # Coarse grid clustering (24x24 cells) for fast deterministic regions
    gh, gw = 24, 24
    cell_h = max(1, h // gh)
    cell_w = max(1, w // gw)
    boxes: list[list[float]] = []
    visited = np.zeros((gh, gw), dtype=bool)
    grid = np.zeros((gh, gw), dtype=bool)
    for r in range(gh):
        for c in range(gw):
            patch = arr[r * cell_h:min(h, (r + 1) * cell_h), c * cell_w:min(w, (c + 1) * cell_w)]
            if patch.size and patch.max() > 0:
                grid[r, c] = True
    for r in range(gh):
        for c in range(gw):
            if not grid[r, c] or visited[r, c]:
                continue
            stack = [(r, c)]
            visited[r, c] = True
            r0 = r1 = r
            c0 = c1 = c
            while stack:
                cr, cc = stack.pop()
                r0, r1 = min(r0, cr), max(r1, cr)
                c0, c1 = min(c0, cc), max(c1, cc)
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nr, nc = cr + dr, cc + dc
                    if 0 <= nr < gh and 0 <= nc < gw and grid[nr, nc] and not visited[nr, nc]:
                        visited[nr, nc] = True
                        stack.append((nr, nc))
            boxes.append([
                round(c0 * cell_w / w, 4),
                round(r0 * cell_h / h, 4),
                round(min(w, (c1 + 1) * cell_w) / w, 4),
                round(min(h, (r1 + 1) * cell_h) / h, 4),
            ])
            if len(boxes) >= max_regions:
                return boxes
    return boxes


def _estimate_background_tint_diff(img_b: Image.Image, img_a: Image.Image) -> bool:
    # Check median RGB shift across border pixels to detect uniform page tinting
    ab = np.asarray(img_b, dtype=np.int16)
    aa = np.asarray(img_a, dtype=np.int16)
    border_b = np.concatenate([ab[0, :, :], ab[-1, :, :]], axis=0)
    border_a = np.concatenate([aa[0, :, :], aa[-1, :, :]], axis=0)
    med_b = np.median(border_b, axis=0)
    med_a = np.median(border_a, axis=0)
    shift = float(np.abs(med_b - med_a).max())
    return 2.0 <= shift <= 40.0


def compare_aligned_pair(
    before_path: str | Path,
    after_path: str | Path,
    before_page: int,
    after_page: int,
    *,
    suppress_scan_noise: bool = True,
    suppress_background: bool = True,
    max_side: int = _MAX_DIFF_SIDE,
    before_appearance_budget: AppearanceReadBudget | None = None,
    after_appearance_budget: AppearanceReadBudget | None = None,
) -> dict[str, Any]:
    """Compute semantic, structural, raw visual, and filtered visual diffs for an aligned pair."""
    try:
        b_bytes, b_sha = read_pdf_snapshot(str(before_path), operation="Revision diff before")
        a_bytes, a_sha = read_pdf_snapshot(str(after_path), operation="Revision diff after")
    except (OSError, ValueError) as exc:
        raise RevisionInputError("UNREADABLE_PDF", f"Could not read comparison PDF: {type(exc).__name__}") from None

    with pikepdf.open(BytesIO(b_bytes), attempt_recovery=False) as pb, pikepdf.open(BytesIO(a_bytes), attempt_recovery=False) as pa:
        if pb.is_encrypted or pa.is_encrypted:
            raise RevisionInputError("ENCRYPTED_PDF", "Encrypted PDFs require a decrypted saved copy.")
        b_actions = inspect_embedded_actions(pb)
        a_actions = inspect_embedded_actions(pa)
        bp = pb.pages[before_page].obj
        ap = pa.pages[after_page].obj
        b_geo = _page_geometry(bp)
        a_geo = _page_geometry(ap)
        b_annots = _page_annotations_summary(bp)
        a_annots = _page_annotations_summary(ap)
        b_forms = _page_form_values(bp, before_appearance_budget)
        a_forms = _page_form_values(ap, after_appearance_budget)
        b_vec = _vector_and_image_counts(bp)
        a_vec = _vector_and_image_counts(ap)

    b_lines, b_trunc = _extract_lines(b_bytes, before_page)
    a_lines, a_trunc = _extract_lines(a_bytes, after_page)
    text_complete = not (b_trunc or a_trunc)
    text_changed = (b_lines != a_lines) if text_complete else None
    text_reordered = (Counter(b_lines) == Counter(a_lines) and b_lines != a_lines) if text_complete else None

    b_counter = Counter(b_lines)
    a_counter = Counter(a_lines)
    added_lines = list((a_counter - b_counter).elements())[:100] if text_complete else []
    removed_lines = list((b_counter - a_counter).elements())[:100] if text_complete else []

    # Render both pages at matched scale
    img_b = _render_rgb(b_bytes, before_page, max_side)
    img_a = _render_rgb(a_bytes, after_page, max_side)
    if img_b.size != img_a.size:
        w = max(img_b.width, img_a.width)
        h = max(img_b.height, img_a.height)
        pb_img = Image.new("RGB", (w, h), (255, 255, 255))
        pa_img = Image.new("RGB", (w, h), (255, 255, 255))
        pb_img.paste(img_b, (0, 0))
        pa_img.paste(img_a, (0, 0))
        img_b, img_a = pb_img, pa_img

    raw_diff = ImageChops.difference(img_b, img_a).convert("L")
    raw_arr = np.asarray(raw_diff, dtype=np.uint8)
    raw_changed = bool(raw_arr.max() > 0)

    applied_filters: list[str] = []
    filtered_img = raw_diff
    bg_tint_detected = _estimate_background_tint_diff(img_b, img_a)
    if suppress_background and bg_tint_detected:
        # Subtract median global shift before thresholding
        ab = np.asarray(img_b, dtype=np.int16)
        aa = np.asarray(img_a, dtype=np.int16)
        shift = np.median(aa - ab, axis=(0, 1))
        adj = np.abs((aa - shift) - ab).max(axis=2)
        filtered_img = Image.fromarray(np.clip(adj, 0, 255).astype(np.uint8))
        applied_filters.append("background_tint_compensation")

    if suppress_scan_noise:
        # Suppress isolated low-amplitude sensor noise (<= 18) & 1px speckles
        f_arr = np.asarray(filtered_img, dtype=np.uint8)
        mask_arr = np.where(f_arr > 18, 255, 0).astype(np.uint8)
        filtered_mask = Image.fromarray(mask_arr).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
        applied_filters.append("scan_noise_threshold_18_despeckle_3px")
    else:
        f_arr = np.asarray(filtered_img, dtype=np.uint8)
        filtered_mask = Image.fromarray(np.where(f_arr > 0, 255, 0).astype(np.uint8))

    filtered_changed = bool(np.asarray(filtered_mask, dtype=np.uint8).max() > 0)
    regions = _diff_regions_from_mask(filtered_mask) if filtered_changed else []

    geometry_changed = b_geo != a_geo
    annotations_changed = b_annots != a_annots
    forms_changed = b_forms != a_forms
    images_changed = b_vec["imageCount"] != a_vec["imageCount"]
    vector_ops_changed = (
        b_vec["pathOpCount"] != a_vec["pathOpCount"]
        or b_vec["contentStreamSha256"] != a_vec["contentStreamSha256"]
    )
    invisible_text_changed = (bool(b_vec["hasInvisibleText"]) != bool(a_vec["hasInvisibleText"])) or (
        bool(b_vec["hasInvisibleText"]) and text_changed is True
    )
    embedded_actions = {"before": b_actions, "after": a_actions}

    # Conservative unchanged verdict: NEVER call unchanged if incomplete, raw diff,
    # annotations, forms, invisible text, geometry, or embedded actions changed.
    any_semantic_or_struct_change = any([
        text_changed is True,
        raw_changed,
        filtered_changed,
        geometry_changed,
        annotations_changed,
        forms_changed,
        images_changed,
        vector_ops_changed,
        invisible_text_changed,
    ])
    if not text_complete:
        verdict = "incomplete"
    elif any_semantic_or_struct_change:
        verdict = "changed"
    else:
        verdict = "unchanged"

    return {
        "beforeSha256": b_sha,
        "afterSha256": a_sha,
        "beforePage": before_page,
        "afterPage": after_page,
        "verdict": verdict,
        "rawAppearanceChanged": raw_changed,
        "filteredAppearanceChanged": filtered_changed,
        "backgroundTintDetected": bg_tint_detected,
        "appliedFilters": applied_filters,
        "textChanged": text_changed,
        "textReordered": text_reordered,
        "textTruncated": not text_complete,
        "addedLines": added_lines,
        "removedLines": removed_lines,
        "geometryChanged": geometry_changed,
        "annotationsChanged": annotations_changed,
        "formsChanged": forms_changed,
        "imagesChanged": images_changed,
        "vectorOpsChanged": vector_ops_changed,
        "invisibleTextChanged": invisible_text_changed,
        "embeddedActionsDetected": embedded_actions,
        "regions": regions,
        "beforeLines": b_lines,
        "afterLines": a_lines,
    }
