"""Phase 2: Advanced page production — cropping, normalization, deskew, N-up, booklet, poster, boxes (Stage 2 repaired)."""

from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image

from .common import (
    ProductionRefusal,
    detect_form_widgets,
    effective_box,
    effective_rotate,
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


def _effective_user_unit(page: pikepdf.Page) -> float:
    try:
        uu = float(page.obj.get("/UserUnit", 1.0))
        return uu if math.isfinite(uu) and uu > 0 else 1.0
    except Exception:
        return 1.0


def _user_to_display_matrix(cb: list[float], rot: int) -> tuple[float, float, float, float, float, float]:
    """Return affine matrix [a, b, c, d, e, f] mapping raw user-space CropBox coords to upright [0..disp_w, 0..disp_h]."""
    x0, y0, x1, y1 = cb
    if rot == 90:
        return (0.0, -1.0, 1.0, 0.0, -y0, x1)
    if rot == 180:
        return (-1.0, 0.0, 0.0, -1.0, x1, y1)
    if rot == 270:
        return (0.0, 1.0, -1.0, 0.0, y1, -x0)
    return (1.0, 0.0, 0.0, 1.0, -x0, -y0)


def _display_to_user_point(cb: list[float], rot: int, u: float, v: float) -> tuple[float, float]:
    """Inverse of _user_to_display_matrix: map upright display coords (u, v) back into raw user-space coords."""
    x0, y0, x1, y1 = cb
    if rot == 90:
        return (x1 - v, u + y0)
    if rot == 180:
        return (x1 - u, y1 - v)
    if rot == 270:
        return (v + x0, y1 - u)
    return (u + x0, v + y0)


def _compose_matrix(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    """Apply m1 first, then m2: p -> m2(m1(p))."""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a2 * a1 + c2 * b1,
        b2 * a1 + d2 * b1,
        a2 * c1 + c2 * d1,
        b2 * c1 + d2 * d1,
        a2 * e1 + c2 * f1 + e2,
        b2 * e1 + d2 * f1 + f2,
    )


def _placement_matrix(
    cb: list[float],
    rot: int,
    user_unit: float,
    scale_eff: float,
    dx: float,
    dy: float,
) -> tuple[float, float, float, float, float, float]:
    """Single exact matrix from raw unrotated page user space -> placed target sheet coords (A1, A2, A7)."""
    u2d = _user_to_display_matrix(cb, rot)
    s = scale_eff * user_unit
    place = (s, 0.0, 0.0, s, dx, dy)
    return _compose_matrix(u2d, place)


def _fmt_mat(m: tuple[float, float, float, float, float, float]) -> str:
    return f"{m[0]:.6f} {m[1]:.6f} {m[2]:.6f} {m[3]:.6f} {m[4]:.3f} {m[5]:.3f}"


def _transform_pt(m: tuple[float, float, float, float, float, float], x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _make_crop_form_xobject(out_pdf: pikepdf.Pdf, src_page: pikepdf.Page) -> tuple[Any, list[float], int, float]:
    """Build a Form XObject clipped strictly to /CropBox (NEVER /TrimBox!) with identity /Matrix (A1, A2, A7)."""
    cb = effective_box(src_page, "/CropBox")
    rot = effective_rotate(src_page)
    uu = _effective_user_unit(src_page)
    fx = out_pdf.copy_foreign(src_page.as_form_xobject())
    fx[Name("/BBox")] = Array([round(v, 4) for v in cb])
    fx[Name("/Matrix")] = Array([1, 0, 0, 1, 0, 0])
    return fx, cb, rot, uu


def _transform_annot_for_placement(
    out_pdf: pikepdf.Pdf,
    annot: Dictionary,
    mat: tuple[float, float, float, float, float, float],
    target_page_obj: Dictionary,
) -> Any | None:
    """A4/A5: Preserve and transform non-destructive page annotations (/Stamp, /Text, /Link, etc.)."""
    try:
        cloned = out_pdf.copy_foreign(annot) if annot.is_indirect else Dictionary(annot)
    except Exception:
        return None
    if not isinstance(cloned, Dictionary):
        return None
    rect = cloned.get("/Rect")
    if isinstance(rect, Array) and len(rect) == 4:
        rx0, ry0, rx1, ry1 = [float(x) for x in rect]
        pts = [_transform_pt(mat, rx0, ry0), _transform_pt(mat, rx1, ry0), _transform_pt(mat, rx0, ry1), _transform_pt(mat, rx1, ry1)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        cloned[Name("/Rect")] = Array([round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)])
    if "/QuadPoints" in cloned and isinstance(cloned["/QuadPoints"], Array):
        qp = [float(x) for x in cloned["/QuadPoints"]]
        out_qp: list[float] = []
        for i in range(0, len(qp) - 1, 2):
            nx, ny = _transform_pt(mat, qp[i], qp[i + 1])
            out_qp.extend([round(nx, 2), round(ny, 2)])
        cloned[Name("/QuadPoints")] = Array(out_qp)
    if "/L" in cloned and isinstance(cloned["/L"], Array) and len(cloned["/L"]) == 4:
        lx0, ly0, lx1, ly1 = [float(x) for x in cloned["/L"]]
        nx0, ny0 = _transform_pt(mat, lx0, ly0)
        nx1, ny1 = _transform_pt(mat, lx1, ly1)
        cloned[Name("/L")] = Array([round(nx0, 2), round(ny0, 2), round(nx1, 2), round(ny1, 2)])
    cloned[Name("/P")] = target_page_obj
    return out_pdf.make_indirect(cloned)


def _lookup_named_dest(pdf: pikepdf.Pdf, name_obj: Any) -> Any | None:
    """A8: Resolve named destinations from both legacy /Dests dict and /Names /Dests name tree."""
    target_key = str(name_obj)
    # 1. Legacy /Dests dictionary on Catalog
    dests = pdf.Root.get("/Dests")
    if isinstance(dests, Dictionary):
        for k in dests.keys():
            if str(k) == target_key or str(k).lstrip("/") == target_key.lstrip("/"):
                val = dests.get(k)
                return val.get("/D") if isinstance(val, Dictionary) and "/D" in val else val
    # 2. Modern /Names /Dests name tree
    names = pdf.Root.get("/Names")
    if isinstance(names, Dictionary):
        nd = names.get("/Dests")
        if isinstance(nd, Dictionary):
            stack = [nd]
            seen: set[Any] = set()
            while stack:
                node = stack.pop()
                if not isinstance(node, Dictionary):
                    continue
                k = node.objgen if node.objgen != (0, 0) else id(node)
                if k in seen:
                    continue
                seen.add(k)
                arr = node.get("/Names")
                if isinstance(arr, Array):
                    for i in range(0, len(arr) - 1, 2):
                        if str(arr[i]) == target_key:
                            val = arr[i + 1]
                            return val.get("/D") if isinstance(val, Dictionary) and "/D" in val else val
                kids = node.get("/Kids")
                if isinstance(kids, Array):
                    stack.extend(list(kids))
    return None


def resolve_outline_target_page(pdf: pikepdf.Pdf, item: Any, src_pages: dict[tuple[int, int], int]) -> int | None:
    """A8: Resolve explicit Array, named destination (/Dest name or string), or /A /GoTo action."""
    dest = getattr(item, "destination", None)
    obj = getattr(item, "obj", None)
    if dest is None and isinstance(obj, Dictionary):
        dest = obj.get("/Dest")
    if dest is None and isinstance(obj, Dictionary):
        act = obj.get("/A")
        if isinstance(act, Dictionary) and act.get("/S") == Name("/GoTo"):
            dest = act.get("/D")
    if isinstance(dest, (pikepdf.String, Name, str)):
        dest = _lookup_named_dest(pdf, dest)
    if isinstance(dest, Array) and len(dest) > 0:
        try:
            return src_pages.get(dest[0].objgen)
        except Exception:
            return None
    return None


def _bake_widget_values_cmd(
    out_pdf: pikepdf.Pdf,
    src_page: pikepdf.Page,
    mat: tuple[float, float, float, float, float, float],
    xobjs: dict[str, Any],
    prefix: str,
) -> list[str]:
    """A5: Bake filled form widget appearances or /V text into page content so values never vanish."""
    from reportlab.pdfgen import canvas as rl_canvas

    annots = src_page.obj.get("/Annots")
    if not isinstance(annots, Array):
        return []
    cmds: list[str] = []
    for wi, a in enumerate(annots):
        if not isinstance(a, Dictionary) or a.get("/Subtype") != Name("/Widget"):
            continue
        rect = a.get("/Rect")
        if not isinstance(rect, Array) or len(rect) != 4:
            continue
        rx0, ry0, rx1, ry1 = [float(x) for x in rect]
        rw, rh = abs(rx1 - rx0), abs(ry1 - ry0)
        if rw < 1.0 or rh < 1.0:
            continue
        ap = a.get("/AP")
        ap_n = ap.get("/N") if isinstance(ap, Dictionary) else None
        if isinstance(ap_n, Stream):
            try:
                xo_name = f"/{prefix}_W{wi}"
                xobjs[xo_name] = out_pdf.copy_foreign(ap_n)
                ap_mat = _compose_matrix((1.0, 0.0, 0.0, 1.0, min(rx0, rx1), min(ry0, ry1)), mat)
                cmds.append(f"q {_fmt_mat(ap_mat)} cm {xo_name} Do Q")
                continue
            except Exception:
                pass
        val = a.get("/V")
        if val is None and isinstance(a.get("/Parent"), Dictionary):
            val = a["/Parent"].get("/V")
        text = str(val).strip() if val is not None else ""
        if not text:
            continue
        buf = BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=(rw, rh), invariant=1)
        fsize = max(5.0, min(12.0, rh * 0.65))
        c.setFont("Helvetica", fsize)
        c.setFillColorRGB(0.05, 0.05, 0.05)
        c.drawString(2.0, max(1.5, (rh - fsize) / 2.0), text)
        c.showPage()
        c.save()
        with pikepdf.open(BytesIO(buf.getvalue())) as wpdf:
            wfx = out_pdf.copy_foreign(wpdf.pages[0].as_form_xobject())
            wfx[Name("/BBox")] = Array([0, 0, round(rw, 2), round(rh, 2)])
            wfx[Name("/Matrix")] = Array([1, 0, 0, 1, 0, 0])
            xo_name = f"/{prefix}_W{wi}"
            xobjs[xo_name] = wfx
            w_mat = _compose_matrix((1.0, 0.0, 0.0, 1.0, min(rx0, rx1), min(ry0, ry1)), mat)
            cmds.append(f"q {_fmt_mat(w_mat)} cm {xo_name} Do Q")
    return cmds


def _copy_outlines_same_index(src_pdf: pikepdf.Pdf, dst_pdf: pikepdf.Pdf) -> None:
    """Copy outline items preserving hierarchy, named destinations, and /A /GoTo actions (A8)."""
    src_pages = {p.obj.objgen: i for i, p in enumerate(src_pdf.pages)}
    with dst_pdf.open_outline() as dst_outline:
        def _walk(src_items: list[Any], dst_list: list[Any]) -> None:
            for item in src_items:
                page_idx = resolve_outline_target_page(src_pdf, item, src_pages)
                if page_idx is not None and 0 <= page_idx < len(dst_pdf.pages):
                    new_item = pikepdf.OutlineItem(item.title, page_idx)
                    dst_list.append(new_item)
                    if item.children:
                        _walk(list(item.children), new_item.children)
        with src_pdf.open_outline() as src_outline:
            _walk(list(src_outline.root), dst_outline.root)


def _copy_page_labels_and_info(src_pdf: pikepdf.Pdf, dst_pdf: pikepdf.Pdf) -> None:
    if "/PageLabels" in src_pdf.Root:
        pl = src_pdf.Root["/PageLabels"]
        dst_pdf.Root[Name("/PageLabels")] = dst_pdf.copy_foreign(pl if pl.is_indirect else src_pdf.make_indirect(pl))
    if "/Info" in src_pdf.trailer:
        inf = src_pdf.trailer["/Info"]
        dst_pdf.trailer[Name("/Info")] = dst_pdf.copy_foreign(inf if inf.is_indirect else src_pdf.make_indirect(inf))


def inspect_page_boxes(source_path: str | Path, *, page_range: str | list[int] | None = None) -> dict[str, Any]:
    """Milestone 30: Inspect MediaBox, CropBox, TrimBox, BleedBox, ArtBox, rotation, and UserUnit."""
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
            uu = _effective_user_unit(p)
            w, h = (cb[2] - cb[0]) * uu, (cb[3] - cb[1]) * uu
            if rot in (90, 270):
                w, h = h, w
            pages_out.append({
                "page": idx + 1,
                "rotate": rot,
                "userUnit": uu,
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
    """Milestone 30 / A14: Edit page boxes safely; refuse empty boxes dict."""
    if not isinstance(boxes, dict) or not boxes:
        raise ProductionRefusal("INVALID_BOX", "Provide at least one page box to update.")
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
    """Milestone 17 / A3: Map displayed pixel bounds through /Rotate back into active /CropBox."""
    with open_pdf_bytes(pdf_bytes) as pdf:
        p = pdf.pages[page_index]
        cb = effective_box(p, "/CropBox")
        rot = effective_rotate(p)
        uu = _effective_user_unit(p)
    img = render_page_rgb(pdf_bytes, page_index, dpi=72.0).convert("L")
    arr = np.asarray(img, dtype=np.uint8)
    mask = arr < white_threshold
    if not np.any(mask):
        return cb
    ys, xs = np.where(mask)
    h_px, w_px = arr.shape
    sw = cb[2] - cb[0]
    sh = cb[3] - cb[1]
    disp_w, disp_h = (sh, sw) if rot in (90, 270) else (sw, sh)
    sx = disp_w / max(1, w_px)
    sy = disp_h / max(1, h_px)
    pad_u = padding_pt / max(0.01, uu)

    # Display coords (0..disp_w, 0..disp_h) with y=0 at bottom
    u0 = max(0.0, float(xs.min()) * sx - pad_u)
    u1 = min(disp_w, float(xs.max() + 1) * sx + pad_u)
    v1 = min(disp_h, disp_h - float(ys.min()) * sy + pad_u)
    v0 = max(0.0, disp_h - float(ys.max() + 1) * sy - pad_u)

    p0 = _display_to_user_point(cb, rot, u0, v0)
    p1 = _display_to_user_point(cb, rot, u1, v1)
    x0 = max(cb[0], min(p0[0], p1[0]))
    x1 = min(cb[2], max(p0[0], p1[0]))
    y0 = max(cb[1], min(p0[1], p1[1]))
    y1 = min(cb[3], max(p0[1], p1[1]))
    if x1 - x0 < 10.0 or y1 - y0 < 10.0:
        return cb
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
    """Milestones 16-19 / A3 / A14: Rotation-aware crop clamped strictly inside existing /CropBox."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Batch crop pages")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "page cropping")
        had_session = has_embedded_session(pdf)
        indices = parse_page_ranges(page_range, len(pdf.pages))
        applied: list[dict[str, Any]] = []
        for idx in indices:
            p = pdf.pages[idx]
            cb = effective_box(p, "/CropBox")
            rot = effective_rotate(p)
            uu = _effective_user_unit(p)
            if auto_whitespace:
                new_box = detect_whitespace_bounds(data, idx, padding_pt=padding_pt)
            else:
                is_odd = (idx + 1) % 2 == 1
                m = (odd_margins if is_odd and odd_margins else even_margins if (not is_odd and even_margins) else margins) or {}
                sw = cb[2] - cb[0]
                sh = cb[3] - cb[1]
                disp_w, disp_h = (sh, sw) if rot in (90, 270) else (sw, sh)
                left = max(0.0, float(m.get("left", 0.0))) / max(0.01, uu)
                right = max(0.0, float(m.get("right", 0.0))) / max(0.01, uu)
                top = max(0.0, float(m.get("top", 0.0))) / max(0.01, uu)
                bottom = max(0.0, float(m.get("bottom", 0.0))) / max(0.01, uu)
                u0, u1 = left, disp_w - right
                v0, v1 = bottom, disp_h - top
                if u1 - u0 < 10.0 or v1 - v0 < 10.0:
                    raise ProductionRefusal("INVALID_CROP", f"Crop margins leave <10pt visible on page {idx + 1}.")
                p0 = _display_to_user_point(cb, rot, u0, v0)
                p1 = _display_to_user_point(cb, rot, u1, v1)
                x0 = max(cb[0], min(p0[0], p1[0]))
                x1 = min(cb[2], max(p0[0], p1[0]))
                y0 = max(cb[1], min(p0[1], p1[1]))
                y1 = min(cb[3], max(p0[1], p1[1]))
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
        "geometryChanged": True,
        "hiddenContentNotice": "Cropping adjusts /CropBox only; content outside the crop rectangle remains inside the PDF (use redaction to permanently remove content).",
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
    """Milestones 20-25 / A1 / A4 / A7 / A8: Exact CropBox + Rotate + UserUnit normalization preserving annotations & stamps."""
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
        copied_widgets: list[Any] = []

        for idx, page in enumerate(src_pdf.pages):
            if idx not in selected:
                out_pdf.pages.append(page)
                continue
            fx, cb, rot, uu = _make_crop_form_xobject(out_pdf, page)
            sw = (cb[2] - cb[0]) * uu
            sh = (cb[3] - cb[1]) * uu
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
            xobjs: dict[str, Any] = {"/LPNormSrc": fx}
            mat = _placement_matrix(cb, rot, uu, scale, dx, dy)
            cmds = [f"q {_fmt_mat(mat)} cm /LPNormSrc Do Q"]

            # A4 & A5: Preserve and transform stamps, comments, links AND filled form widgets!
            src_annots = page.obj.get("/Annots")
            if isinstance(src_annots, Array) and len(src_annots) > 0:
                new_annots = Array()
                for a in src_annots:
                    if not isinstance(a, Dictionary):
                        continue
                    ta = _transform_annot_for_placement(out_pdf, a, mat, new_page.obj)
                    if ta is not None:
                        new_annots.append(ta)
                        if a.get("/Subtype") == Name("/Widget"):
                            copied_widgets.append(ta)
                if len(new_annots) > 0:
                    new_page.obj[Name("/Annots")] = new_annots
                cmds.extend(_bake_widget_values_cmd(out_pdf, page, mat, xobjs, f"LPN{idx}"))

            new_page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
            new_page.obj[Name("/Contents")] = out_pdf.make_stream(("\n".join(cmds) + "\n").encode("ascii"))

            placed.append({
                "page": idx + 1,
                "targetSizePt": [round(tw, 2), round(th, 2)],
                "scale": round(scale, 4),
                "offsetPt": [round(dx, 2), round(dy, 2)],
                "userUnit": uu,
                "sourceRotate": rot,
            })

        if copied_widgets:
            out_pdf.Root[Name("/AcroForm")] = Dictionary(
                Fields=Array(copied_widgets),
                NeedAppearances=True,
            )

        _copy_page_labels_and_info(src_pdf, out_pdf)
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


def detect_skew_angle(img: Image.Image, *, max_angle: float = 10.0, step: float = 0.5) -> dict[str, Any]:
    """Milestone 26: Projection-profile variance skew detection with confidence score."""
    gray = img.convert("L")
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


def _page_has_native_text(page: pikepdf.Page, pdf_bytes: bytes, idx: int) -> bool:
    """Return True if page contains non-invisible native text or zero full-page raster images."""
    has_image = False
    res = page.obj.get("/Resources")
    if isinstance(res, Dictionary):
        xo = res.get("/XObject")
        if isinstance(xo, Dictionary):
            for obj in xo.values():
                if isinstance(obj, Stream) and obj.get("/Subtype") == Name("/Image"):
                    has_image = True
                    break
    if not has_image:
        return True
    # Check if page actually contains visible text operators (Tj/TJ/'/") not solely Tr=3 invisible OCR text
    try:
        content = b""
        c = page.obj.get("/Contents")
        if isinstance(c, Stream):
            content = bytes(c.read_bytes())
        elif isinstance(c, Array):
            content = b"\n".join(bytes(s.read_bytes()) for s in c if isinstance(s, Stream))
        has_text_show = (b"Tj" in content or b"TJ" in content) and (b"BT" in content)
        if has_text_show and b"3 Tr" not in content:
            return True
    except Exception:
        pass
    return False


def deskew_scanned_pages(
    source_path: str | Path,
    output_path: str | Path,
    *,
    dpi: int = 150,
    min_angle_deg: float = 0.5,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 26 / A6: Deskew ONLY skewed scanned pages; NEVER rasterize native-text or straight pages."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Deskew scanned pages")
    with open_pdf_bytes(data) as src_pdf:
        refuse_if_signed(src_pdf, "deskewing")
        out_pdf = pikepdf.new()
        reports: list[dict[str, Any]] = []
        for idx, src_page in enumerate(src_pdf.pages):
            if _page_has_native_text(src_page, data, idx):
                out_pdf.pages.append(src_page)
                reports.append({"page": idx + 1, "applied": False, "angleDeg": 0.0, "confidence": 1.0, "needsReview": False, "preservedNative": True})
                continue
            img = render_page_rgb(data, idx, dpi=float(dpi))
            skew = detect_skew_angle(img)
            angle = skew["angleDeg"]
            applied = abs(angle) >= min_angle_deg
            if not applied:
                out_pdf.pages.append(src_page)
                reports.append({"page": idx + 1, "applied": False, "preservedNative": True, **skew})
                continue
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
            reports.append({"page": idx + 1, "applied": True, "preservedNative": False, **skew})

        _copy_page_labels_and_info(src_pdf, out_pdf)
        if "/Outlines" in src_pdf.Root:
            _copy_outlines_same_index(src_pdf, out_pdf)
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
    """Milestone 27 / A2 / A7: Honor /Rotate, /CropBox, shifted MediaBox, and /UserUnit."""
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
            sheet_annots = Array()
            for slot in range(per_sheet):
                pi = start + slot
                if pi >= n:
                    break
                src_p = src_pdf.pages[pi]
                fx, cb, rot, uu = _make_crop_form_xobject(out_pdf, src_p)
                pw = (cb[2] - cb[0]) * uu
                ph = (cb[3] - cb[1]) * uu
                disp_w, disp_h = (ph, pw) if rot in (90, 270) else (pw, ph)
                col = slot % cols
                row = slot // cols
                ox = margin_pt + col * (cell_w + gutter_pt)
                oy = sh - margin_pt - (row + 1) * cell_h - row * gutter_pt
                scale = min(cell_w / max(1.0, disp_w), cell_h / max(1.0, disp_h))
                dx = ox + (cell_w - disp_w * scale) / 2.0
                dy = oy + (cell_h - disp_h * scale) / 2.0
                xo_name = f"/LPNup{slot}"
                xobjs[xo_name] = fx
                mat = _placement_matrix(cb, rot, uu, scale, dx, dy)
                cmds.append(f"q {_fmt_mat(mat)} cm {xo_name} Do Q")
                # A4 & A5: carry non-widget annotations and bake filled widget values
                for a in (src_p.obj.get("/Annots") or []):
                    if isinstance(a, Dictionary) and a.get("/Subtype") != Name("/Widget"):
                        ta = _transform_annot_for_placement(out_pdf, a, mat, sheet.obj)
                        if ta is not None:
                            sheet_annots.append(ta)
                cmds.extend(_bake_widget_values_cmd(out_pdf, src_p, mat, xobjs, f"LPNupS{slot}"))
            if len(sheet_annots) > 0:
                sheet.obj[Name("/Annots")] = sheet_annots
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
    """Milestone 28 / A2 / A7: Honor /Rotate, /CropBox, shifted MediaBox, and /UserUnit."""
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
            sheet_annots = Array()
            for slot_idx, src_i in enumerate((left_i, right_i)):
                if src_i is None:
                    continue
                src_p = src_pdf.pages[src_i]
                fx, cb, rot, uu = _make_crop_form_xobject(out_pdf, src_p)
                pw = (cb[2] - cb[0]) * uu
                ph = (cb[3] - cb[1]) * uu
                disp_w, disp_h = (ph, pw) if rot in (90, 270) else (pw, ph)
                sx, sy, cw, ch = slots[slot_idx]
                avail_w, avail_h = max(10.0, cw - 2 * margin_pt), max(10.0, ch - 2 * margin_pt)
                scale = min(avail_w / max(1.0, disp_w), avail_h / max(1.0, disp_h))
                dx = sx + (cw - disp_w * scale) / 2.0
                dy = sy + (ch - disp_h * scale) / 2.0
                xn = f"/LPBk{slot_idx}"
                xobjs[xn] = fx
                mat = _placement_matrix(cb, rot, uu, scale, dx, dy)
                cmds.append(f"q {_fmt_mat(mat)} cm {xn} Do Q")
                for a in (src_p.obj.get("/Annots") or []):
                    if isinstance(a, Dictionary) and a.get("/Subtype") != Name("/Widget"):
                        ta = _transform_annot_for_placement(out_pdf, a, mat, sheet.obj)
                        if ta is not None:
                            sheet_annots.append(ta)
                cmds.extend(_bake_widget_values_cmd(out_pdf, src_p, mat, xobjs, f"LPBkS{slot_idx}"))
            if len(sheet_annots) > 0:
                sheet.obj[Name("/Annots")] = sheet_annots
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
    """Milestone 29 / A2 / A7: Poster tiling honoring /Rotate, /CropBox, shifted MediaBox, and /UserUnit."""
    if not (1 <= cols <= 5 and 1 <= rows <= 5):
        raise ProductionRefusal("INVALID_TILE", "cols and rows must be between 1 and 5.")
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Poster tiling")
    with open_pdf_bytes(data) as src_pdf:
        refuse_if_signed(src_pdf, "poster tiling")
        indices = parse_page_ranges(page_range, len(src_pdf.pages))
        out_pdf = pikepdf.new()
        tiles_written = 0
        for idx in indices:
            fx, cb, rot, uu = _make_crop_form_xobject(out_pdf, src_pdf.pages[idx])
            pw = (cb[2] - cb[0]) * uu
            ph = (cb[3] - cb[1]) * uu
            disp_w, disp_h = (ph, pw) if rot in (90, 270) else (pw, ph)
            tile_w = disp_w / cols + overlap_pt
            tile_h = disp_h / rows + overlap_pt
            for r in range(rows):
                for c in range(cols):
                    u0 = max(0.0, c * (disp_w / cols) - (overlap_pt / 2.0 if c > 0 else 0.0))
                    u1 = min(disp_w, u0 + tile_w)
                    v1 = min(disp_h, disp_h - r * (disp_h / rows) + (overlap_pt / 2.0 if r > 0 else 0.0))
                    v0 = max(0.0, v1 - tile_h)
                    tw, th = max(10.0, u1 - u0), max(10.0, v1 - v0)
                    tpage = out_pdf.add_blank_page(page_size=(tw, th))
                    xobjs: dict[str, Any] = {"/LPTile": fx}
                    mat = _placement_matrix(cb, rot, uu, 1.0, -u0, -v0)
                    cmds = [f"q {_fmt_mat(mat)} cm /LPTile Do Q"]
                    # A4 & A5: preserve non-widget annotations intersecting tile & bake filled widgets
                    t_annots = Array()
                    for a in (src_pdf.pages[idx].obj.get("/Annots") or []):
                        if isinstance(a, Dictionary) and a.get("/Subtype") != Name("/Widget"):
                            ta = _transform_annot_for_placement(out_pdf, a, mat, tpage.obj)
                            if ta is not None:
                                r_arr = ta.get("/Rect")
                                if isinstance(r_arr, Array) and len(r_arr) == 4:
                                    rx0, ry0, rx1, ry1 = [float(v) for v in r_arr]
                                    if rx1 > 0 and rx0 < tw and ry1 > 0 and ry0 < th:
                                        t_annots.append(ta)
                    if len(t_annots) > 0:
                        tpage.obj[Name("/Annots")] = t_annots
                    cmds.extend(_bake_widget_values_cmd(out_pdf, src_pdf.pages[idx], mat, xobjs, f"LPT_{r}_{c}"))
                    tpage.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
                    tpage.obj[Name("/Contents")] = out_pdf.make_stream(("\n".join(cmds) + "\n").encode("ascii"))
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
