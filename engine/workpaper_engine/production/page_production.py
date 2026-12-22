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

from .. import session_store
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


def _extract_internal_links(src_pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    """P5: Extract internal /Link annotations and resolve their target page indices before flattening/imposing."""
    src_pages = {p.obj.objgen: i for i, p in enumerate(src_pdf.pages)}
    links: list[dict[str, Any]] = []
    for p_idx, page in enumerate(src_pdf.pages):
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for a in annots:
            if not isinstance(a, Dictionary) or a.get("/Subtype") != Name("/Link"):
                continue
            dest = a.get("/Dest")
            if dest is None:
                act = a.get("/A")
                if isinstance(act, Dictionary) and act.get("/S") == Name("/GoTo"):
                    dest = act.get("/D")
            if isinstance(dest, (pikepdf.String, Name, str)):
                dest = _lookup_named_dest(src_pdf, dest)
            tgt_idx: int | None = None
            if isinstance(dest, Array) and len(dest) > 0:
                try:
                    tgt_idx = src_pages.get(dest[0].objgen)
                except Exception:
                    tgt_idx = None
            if tgt_idx is None:
                continue
            rect = a.get("/Rect")
            if not isinstance(rect, Array) or len(rect) != 4:
                continue
            links.append({
                "srcPage": p_idx,
                "tgtPage": tgt_idx,
                "rect": [float(x) for x in rect],
                "contents": str(a.get("/Contents", "")) if a.get("/Contents") is not None else "",
            })
    return links


def _has_hidden_layers(pdf: pikepdf.Pdf) -> bool:
    """X3: Return True if /OCProperties defines any /OFF layers or /BaseState /OFF."""
    ocp = pdf.Root.get("/OCProperties")
    if not isinstance(ocp, Dictionary):
        return False
    d_cfg = ocp.get("/D")
    if not isinstance(d_cfg, Dictionary):
        return False
    if d_cfg.get("/BaseState") == Name("/OFF"):
        return True
    off_arr = d_cfg.get("/OFF")
    return isinstance(off_arr, Array) and len(off_arr) > 0


def _refuse_if_hidden_layers(pdf: pikepdf.Pdf, op_name: str) -> None:
    if _has_hidden_layers(pdf):
        raise ProductionRefusal(
            "HIDDEN_LAYERS_UNSUPPORTED",
            f"Cannot perform {op_name} on a PDF with hidden optional content layers (/OCProperties).",
        )


def _transform_annot_in_place(
    annot: Dictionary,
    mat: tuple[float, float, float, float, float, float],
    *,
    preserve_size_rotate: bool = False,
) -> bool:
    """X4/X10: Transform an annotation dictionary in place without cloning or dropping /Parent links."""
    rect = annot.get("/Rect")
    if not isinstance(rect, Array) or len(rect) != 4:
        return False
    rx0, ry0, rx1, ry1 = [float(x) for x in rect]
    if preserve_size_rotate:
        cx, cy = (rx0 + rx1) / 2.0, (ry0 + ry1) / 2.0
        nx, ny = _transform_pt(mat, cx, cy)
        dx, dy = nx - cx, ny - cy
        annot[Name("/Rect")] = Array([round(rx0 + dx, 2), round(ry0 + dy, 2), round(rx1 + dx, 2), round(ry1 + dy, 2)])
    else:
        pts = [
            _transform_pt(mat, rx0, ry0),
            _transform_pt(mat, rx1, ry0),
            _transform_pt(mat, rx0, ry1),
            _transform_pt(mat, rx1, ry1),
        ]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        annot[Name("/Rect")] = Array([round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)])
    if "/QuadPoints" in annot and isinstance(annot["/QuadPoints"], Array):
        qp = [float(x) for x in annot["/QuadPoints"]]
        out_qp: list[float] = []
        for i in range(0, len(qp) - 1, 2):
            nx, ny = _transform_pt(mat, qp[i], qp[i + 1])
            out_qp.extend([round(nx, 2), round(ny, 2)])
        annot[Name("/QuadPoints")] = Array(out_qp)
    if "/L" in annot and isinstance(annot["/L"], Array) and len(annot["/L"]) == 4:
        lx0, ly0, lx1, ly1 = [float(x) for x in annot["/L"]]
        nx0, ny0 = _transform_pt(mat, lx0, ly0)
        nx1, ny1 = _transform_pt(mat, lx1, ly1)
        annot[Name("/L")] = Array([round(nx0, 2), round(ny0, 2), round(nx1, 2), round(ny1, 2)])
    if "/Vertices" in annot and isinstance(annot["/Vertices"], Array):
        vs = [float(x) for x in annot["/Vertices"]]
        out_vs: list[float] = []
        for i in range(0, len(vs) - 1, 2):
            nx, ny = _transform_pt(mat, vs[i], vs[i + 1])
            out_vs.extend([round(nx, 2), round(ny, 2)])
        annot[Name("/Vertices")] = Array(out_vs)
    if "/InkList" in annot and isinstance(annot["/InkList"], Array):
        out_ink = Array()
        for stroke in annot["/InkList"]:
            if isinstance(stroke, Array):
                pts_s = [float(x) for x in stroke]
                new_s: list[float] = []
                for i in range(0, len(pts_s) - 1, 2):
                    nx, ny = _transform_pt(mat, pts_s[i], pts_s[i + 1])
                    new_s.extend([round(nx, 2), round(ny, 2)])
                out_ink.append(Array(new_s))
        annot[Name("/InkList")] = out_ink
    return True


def _annot_has_appearance(annot: Dictionary) -> bool:
    ap = annot.get("/AP")
    if not isinstance(ap, Dictionary):
        return False
    n_entry = ap.get("/N")
    if isinstance(n_entry, pikepdf.Stream):
        return True
    if isinstance(n_entry, Dictionary):
        return any(isinstance(v, pikepdf.Stream) for _, v in n_entry.items())
    return False


def _flatten_pdf_bytes_with_pdfium(data: bytes) -> tuple[bytes, list[dict[str, Any]], list[str]]:
    """P1/P2/P3/P7/X2/X14: Strip hidden/no-view annots, require appearances, flatten via PDFium, and visually verify."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    # X2/X14: Pre-pass removes hidden/no-view annotations and refuses visible comments without /AP /N.
    stripped_any = False
    with open_pdf_bytes(data) as spdf:
        preserved_links = _extract_internal_links(spdf)
        has_to_flatten = False
        for i, p in enumerate(spdf.pages):
            annots = p.obj.get("/Annots")
            if not isinstance(annots, Array):
                continue
            keep = Array()
            for a in annots:
                if not isinstance(a, Dictionary):
                    continue
                sub = a.get("/Subtype")
                if sub in (Name("/Link"), Name("/Popup")):
                    keep.append(a)
                    continue
                flags = int(a.get("/F", 0) or 0)
                if flags & (1 | 2 | 32):  # Invisible / Hidden / NoView — omit before flattening (X14)
                    stripped_any = True
                    continue
                if sub != Name("/Widget") and not _annot_has_appearance(a):
                    sub_name = str(sub or "/Annot").lstrip("/")
                    raise ProductionRefusal(
                        "MISSING_ANNOTATION_APPEARANCE",
                        f"Cannot flatten {sub_name} comment on page {i + 1}: missing appearance stream (/AP /N).",
                    )
                has_to_flatten = True
                keep.append(a)
            if len(keep) != len(annots):
                if len(keep) > 0:
                    p.obj[Name("/Annots")] = keep
                elif "/Annots" in p.obj:
                    del p.obj["/Annots"]
        pre_flat_bytes = save_pdf_bytes(spdf) if stripped_any else data
        if not has_to_flatten:
            return pre_flat_bytes, preserved_links, []

    with pdfium.PdfDocument(pre_flat_bytes) as doc:
        doc.init_forms()
        for i in range(len(doc)):
            page = doc[i]
            try:
                rc = pdfium_c.FPDFPage_Flatten(page.raw, pdfium_c.FLAT_NORMALDISPLAY)
                if rc == pdfium_c.FLATTEN_FAIL:
                    raise ProductionRefusal(
                        "FLATTEN_FAILED",
                        f"Could not flatten comments or form fields on page {i + 1}.",
                    )
            finally:
                page.close()
        buf = BytesIO()
        doc.save(buf)
        flat_bytes = buf.getvalue()

    # Verify no visible non-Link/non-Popup annotations were left unflattened
    remaining: list[str] = []
    with open_pdf_bytes(flat_bytes) as chk:
        for i, p in enumerate(chk.pages):
            annots = p.obj.get("/Annots")
            if not isinstance(annots, Array):
                continue
            keep = Array()
            for a in annots:
                if not isinstance(a, Dictionary):
                    continue
                sub = a.get("/Subtype")
                if sub in (Name("/Link"), Name("/Popup")):
                    keep.append(a)
                    continue
                flags = int(a.get("/F", 0) or 0)
                if flags & (1 | 2 | 32):
                    continue
                remaining.append(f"page {i + 1}: {sub}")
            if len(keep) != len(annots):
                if len(keep) > 0:
                    p.obj[Name("/Annots")] = keep
                elif "/Annots" in p.obj:
                    del p.obj["/Annots"]
        flat_bytes = save_pdf_bytes(chk)

    # X2: Visually compare every page of pre-flatten (with comments drawn) vs flattened (without annots)
    with pdfium.PdfDocument(pre_flat_bytes) as src_doc, pdfium.PdfDocument(flat_bytes) as dst_doc:
        src_doc.init_forms()
        for i in range(min(len(src_doc), len(dst_doc))):
            sp = src_doc[i]
            dp = dst_doc[i]
            try:
                sb = sp.render(scale=1.0, draw_annots=True)
                db = dp.render(scale=1.0, draw_annots=False)
                sa = np.asarray(sb.to_pil().convert("RGB"), dtype=np.float32)
                da = np.asarray(db.to_pil().convert("RGB"), dtype=np.float32)
                sb.close()
                db.close()
            finally:
                sp.close()
                dp.close()
            if sa.shape != da.shape:
                raise ProductionRefusal(
                    "FLATTEN_MISMATCH",
                    f"Flattened page {i + 1} changed size relative to source page.",
                )
            mad = float(np.mean(np.abs(sa - da)))
            if mad > 4.0:
                raise ProductionRefusal(
                    "FLATTEN_MISMATCH",
                    f"Flattened page {i + 1} did not match source page rendered with comments (MAD={mad:.2f}).",
                )
    return flat_bytes, preserved_links, remaining


def _remap_outlines(
    src_pdf: pikepdf.Pdf,
    dst_pdf: pikepdf.Pdf,
    page_map: dict[int, int],
) -> list[str]:
    """P5: Remap bookmarks using src_page_idx -> dst_page_idx; return list of unpreserved bookmark titles."""
    src_pages = {p.obj.objgen: i for i, p in enumerate(src_pdf.pages)}
    unpreserved: list[str] = []
    with dst_pdf.open_outline() as dst_outline:
        def _walk(src_items: list[Any], dst_list: list[Any]) -> None:
            for item in src_items:
                src_idx = resolve_outline_target_page(src_pdf, item, src_pages)
                dst_idx = page_map.get(src_idx) if src_idx is not None else None
                if dst_idx is not None and 0 <= dst_idx < len(dst_pdf.pages):
                    new_item = pikepdf.OutlineItem(item.title, dst_idx)
                    dst_list.append(new_item)
                    if item.children:
                        _walk(list(item.children), new_item.children)
                else:
                    unpreserved.append(str(item.title))
                    if item.children:
                        _walk(list(item.children), dst_list)
        with src_pdf.open_outline() as src_outline:
            _walk(list(src_outline.root), dst_outline.root)
    return unpreserved


def _copy_outlines_same_index(src_pdf: pikepdf.Pdf, dst_pdf: pikepdf.Pdf) -> None:
    """Copy outline items preserving hierarchy, named destinations, and /A /GoTo actions (A8)."""
    _remap_outlines(src_pdf, dst_pdf, {i: i for i in range(len(dst_pdf.pages))})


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


SESSION_DROPPED_MESSAGE = (
    "This copy keeps your marks as comments but can no longer be edited as a "
    "LedgerPDF binder. Your original is unchanged."
)


def edit_page_boxes(
    source_path: str | Path,
    output_path: str | Path,
    *,
    boxes: dict[str, list[float]],
    page_range: str | list[int] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 30 / A14 / N4: Edit page boxes safely; drop stale session if visible box changes."""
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
        had_session = has_embedded_session(pdf)
        indices = parse_page_ranges(page_range, len(pdf.pages))
        any_visible_box_changed = False
        for idx in indices:
            p = pdf.pages[idx]
            old_vis = effective_box(p, "/CropBox")
            for k, coords in boxes.items():
                p.obj[Name(f"/{k}")] = Array([round(float(v), 3) for v in coords])
            new_vis = effective_box(p, "/CropBox")
            if any(abs(new_vis[i] - old_vis[i]) >= 0.05 for i in range(4)):
                any_visible_box_changed = True
        session_dropped = bool(had_session and any_visible_box_changed)
        if session_dropped:
            session_store.strip_embedded_session(pdf)
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "pagesUpdated": len(indices),
        "sourceSha256": digest,
        "geometryChanged": any_visible_box_changed,
        "sessionPreserved": (not had_session) or (not any_visible_box_changed),
        "sessionDropped": session_dropped,
        "sessionNotice": SESSION_DROPPED_MESSAGE if session_dropped else None,
        **pub,
    }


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
        any_box_changed = False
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
            changed = any(abs(new_box[i] - cb[i]) >= 0.05 for i in range(4))
            if changed:
                p.obj[Name("/CropBox")] = Array(new_box)
                any_box_changed = True
            applied.append({"page": idx + 1, "cropBox": new_box, "changed": changed})
        session_dropped = bool(had_session and any_box_changed)
        if session_dropped:
            session_store.strip_embedded_session(pdf)
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "pagesCropped": len(applied),
        "crops": applied,
        "geometryChanged": any_box_changed,
        "hiddenContentNotice": "Cropping adjusts /CropBox only; content outside the crop rectangle remains inside the PDF (use redaction to permanently remove content).",
        "sessionPreserved": (not had_session) or (not any_box_changed),
        "sessionDropped": session_dropped,
        "sessionNotice": SESSION_DROPPED_MESSAGE if session_dropped else None,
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
    """Milestones 20-25 / X1/Y10 / X3 / X4 / X12: Mutate source pages IN PLACE so forms, radio groups, hidden layers, links, bookmarks & labels stay intact."""
    tw_base, th_base = _resolve_target_size(target_size)
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Normalize page sizes")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "page normalization")
        had_session = has_embedded_session(pdf)
        selected = set(parse_page_ranges(page_range, len(pdf.pages)))
        placed: list[dict[str, Any]] = []
        any_page_changed = False

        for idx, page in enumerate(pdf.pages):
            if idx not in selected:
                continue
            cb = effective_box(page, "/CropBox")
            rot = effective_rotate(page)
            uu = float(page.obj.get("/UserUnit", 1.0) or 1.0)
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

            # Preserve the page's own /Rotate so content & live annotations only scale+translate!
            raw_tw, raw_th = (th, tw) if rot in (90, 270) else (tw, th)
            raw_s = scale * uu
            raw_cb_x0, raw_cb_y0, raw_cb_x1, raw_cb_y1 = cb
            p_raw = _display_to_user_point([0.0, 0.0, raw_tw, raw_th], rot, dx, dy)
            p_raw_x1 = _display_to_user_point([0.0, 0.0, raw_tw, raw_th], rot, dx + draw_w, dy + draw_h)
            target_rx0 = min(p_raw[0], p_raw_x1[0])
            target_ry0 = min(p_raw[1], p_raw_x1[1])
            tx = target_rx0 - raw_s * raw_cb_x0
            ty = target_ry0 - raw_s * raw_cb_y0
            mat = (raw_s, 0.0, 0.0, raw_s, tx, ty)
            unchanged = (
                abs(raw_tw - (raw_cb_x1 - raw_cb_x0)) < 0.5
                and abs(raw_th - (raw_cb_y1 - raw_cb_y0)) < 0.5
                and abs(raw_cb_x0) < 0.5
                and abs(raw_cb_y0) < 0.5
                and abs(raw_s - 1.0) < 1e-4
                and abs(tx) < 0.5
                and abs(ty) < 0.5
                and abs(uu - 1.0) < 1e-4
            )
            if unchanged:
                placed.append({
                    "page": idx + 1,
                    "targetSizePt": [round(tw, 2), round(th, 2)],
                    "scale": round(scale, 4),
                    "offsetPt": [round(dx, 2), round(dy, 2)],
                    "userUnit": uu,
                    "sourceRotate": rot,
                    "changed": False,
                })
                continue
            any_page_changed = True

            clip_cmd = f"q {_fmt_mat(mat)} cm {raw_cb_x0:.4f} {raw_cb_y0:.4f} {(raw_cb_x1 - raw_cb_x0):.4f} {(raw_cb_y1 - raw_cb_y0):.4f} re W n\n"
            old_c = page.obj.get("/Contents")
            new_c = Array([pdf.make_stream(clip_cmd.encode("ascii"))])
            if isinstance(old_c, Array):
                for s in old_c:
                    new_c.append(s)
            elif isinstance(old_c, pikepdf.Stream):
                new_c.append(old_c)
            new_c.append(pdf.make_stream(b"\nQ\n"))
            page.obj[Name("/Contents")] = new_c

            page.obj[Name("/MediaBox")] = Array([0, 0, round(raw_tw, 3), round(raw_th, 3)])
            if "/CropBox" in page.obj:
                del page.obj["/CropBox"]
            if "/UserUnit" in page.obj:
                del page.obj["/UserUnit"]
            if rot != 0:
                page.obj[Name("/Rotate")] = rot

            # Transform all annotations IN PLACE — keeps /Parent, radio groups, nested names & /Link targets intact!
            annots = page.obj.get("/Annots")
            if isinstance(annots, Array):
                for a in annots:
                    if isinstance(a, Dictionary):
                        _transform_annot_in_place(a, mat, preserve_size_rotate=False)

            placed.append({
                "page": idx + 1,
                "targetSizePt": [round(tw, 2), round(th, 2)],
                "scale": round(scale, 4),
                "offsetPt": [round(dx, 2), round(dy, 2)],
                "userUnit": uu,
                "sourceRotate": rot,
                "changed": True,
            })

        session_dropped = bool(had_session and any_page_changed)
        if session_dropped:
            session_store.strip_embedded_session(pdf)
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "pagesNormalized": len(placed),
        "targetSize": target_size,
        "unpreservedLinks": [],
        "unpreservedBookmarks": [],
        "sessionPreserved": (not had_session) or (not any_page_changed),
        "sessionDropped": session_dropped,
        "sessionNotice": SESSION_DROPPED_MESSAGE if session_dropped else None,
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
    """Milestone 26 / A6: Deskew ONLY skewed full-page scanned images via their placement matrix in place.

    Preserves native image resolution, /AcroForm, attachments, /Rotate, boxes, bookmarks & labels.
    Never rasterizes native-text, drawn, partial-coverage, or straight pages.
    """
    import math as _math
    from .cleanup import _inspect_full_page_scan_image, _page_visible_box

    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Deskew scanned pages")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "deskewing")
        had_session = has_embedded_session(pdf)
        reports: list[dict[str, Any]] = []
        for idx, page in enumerate(pdf.pages):
            if _page_has_native_text(page, data, idx):
                reports.append({"page": idx + 1, "applied": False, "angleDeg": 0.0, "confidence": 1.0, "needsReview": False, "preservedNative": True})
                continue
            xo_name, im_obj, _placed_sz, skip_reason = _inspect_full_page_scan_image(page)
            if skip_reason is not None or im_obj is None or xo_name is None:
                reports.append({"page": idx + 1, "applied": False, "angleDeg": 0.0, "confidence": 0.0, "needsReview": False, "preservedNative": True, "skippedReason": skip_reason or "unsupported_layout"})
                continue
            try:
                img = pikepdf.PdfImage(im_obj).as_pil_image().convert("RGB")
            except Exception:
                reports.append({"page": idx + 1, "applied": False, "angleDeg": 0.0, "confidence": 0.0, "needsReview": False, "preservedNative": True, "skippedReason": "image_decode_failed"})
                continue
            skew = detect_skew_angle(img)
            angle = skew["angleDeg"]
            if abs(angle) < min_angle_deg:
                reports.append({"page": idx + 1, "applied": False, "preservedNative": True, **skew})
                continue
            # Rotate around visible page center using placement matrix (keeps original image XObject at FULL native pixels!)
            vx0, vy0, vx1, vy1 = _page_visible_box(page)
            cx = (vx0 + vx1) / 2.0
            cy = (vy0 + vy1) / 2.0
            rad = _math.radians(angle)
            cos_a = _math.cos(rad)
            sin_a = _math.sin(rad)
            e = cx - cos_a * cx + sin_a * cy
            f = cy - sin_a * cx - cos_a * cy
            rot_prefix = f"q {cos_a:.6f} {sin_a:.6f} {-sin_a:.6f} {cos_a:.6f} {e:.4f} {f:.4f} cm\n".encode("ascii")
            old_c = page.obj.get("/Contents")
            new_c = pikepdf.Array([pdf.make_stream(rot_prefix)])
            if isinstance(old_c, pikepdf.Array):
                new_c.extend(old_c)
            elif isinstance(old_c, pikepdf.Stream):
                new_c.append(old_c)
            new_c.append(pdf.make_stream(b"\nQ\n"))
            page.obj[Name("/Contents")] = new_c
            rot_mat = (cos_a, sin_a, -sin_a, cos_a, e, f)
            moved_annots = 0
            unmoved_annots: list[str] = []
            annots = page.obj.get("/Annots")
            if isinstance(annots, pikepdf.Array):
                for a in annots:
                    if isinstance(a, Dictionary):
                        if _transform_annot_in_place(a, rot_mat, preserve_size_rotate=True):
                            moved_annots += 1
                        else:
                            unmoved_annots.append(str(a.get("/Subtype", "/Annot")).lstrip("/"))
            reports.append({
                "page": idx + 1,
                "applied": True,
                "preservedNative": False,
                "inPlace": True,
                "movedAnnotations": moved_annots,
                "unmovedAnnotations": unmoved_annots,
                **skew,
            })
        any_page_changed = any(r.get("applied") for r in reports)
        session_dropped = bool(had_session and any_page_changed)
        if session_dropped:
            session_store.strip_embedded_session(pdf)
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "pages": reports,
        "sessionPreserved": (not had_session) or (not any_page_changed),
        "sessionDropped": session_dropped,
        "sessionNotice": SESSION_DROPPED_MESSAGE if session_dropped else None,
        **pub,
    }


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
    with open_pdf_bytes(data) as chk_sig:
        refuse_if_signed(chk_sig, "N-up imposition")
        _refuse_if_hidden_layers(chk_sig, "N-up imposition")
    # P1/P2/P3/P7: Flatten comments, stamps & form values using PDFium before imposing (no form refusal!)
    flat_data, preserved_links, unflattened = _flatten_pdf_bytes_with_pdfium(data)
    if unflattened:
        raise ProductionRefusal("FLATTEN_INCOMPLETE", f"Flattening left visible annotation(s) behind: {', '.join(unflattened[:6])}")

    with open_pdf_bytes(flat_data) as src_pdf:
        per_sheet = cols * rows
        cell_w = (sw - 2 * margin_pt - (cols - 1) * gutter_pt) / cols
        cell_h = (sh - 2 * margin_pt - (rows - 1) * gutter_pt) / rows
        out_pdf = pikepdf.new()
        n = len(src_pdf.pages)
        page_to_sheet: dict[int, int] = {}
        page_mats: dict[int, tuple[int, tuple[float, float, float, float, float, float]]] = {}

        for start in range(0, n, per_sheet):
            sheet_idx = len(out_pdf.pages)
            sheet = out_pdf.add_blank_page(page_size=(sw, sh))
            xobjs: dict[str, Any] = {}
            cmds: list[str] = []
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
                page_to_sheet[pi] = sheet_idx
                page_mats[pi] = (sheet_idx, mat)
            sheet.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
            sheet.obj[Name("/Contents")] = out_pdf.make_stream("\n".join(cmds).encode("ascii"))

        # P5: Remap internal /Link annotations onto placed sheets
        unpreserved_links: list[str] = []
        for lk in preserved_links:
            sp_i, tg_i = lk["srcPage"], lk["tgtPage"]
            if sp_i not in page_mats or tg_i not in page_to_sheet:
                unpreserved_links.append(f"page {sp_i + 1} -> {tg_i + 1}")
                continue
            s_idx, mat = page_mats[sp_i]
            rx0, ry0, rx1, ry1 = lk["rect"]
            pts = [_transform_pt(mat, rx0, ry0), _transform_pt(mat, rx1, ry0), _transform_pt(mat, rx0, ry1), _transform_pt(mat, rx1, ry1)]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            sheet_obj = out_pdf.pages[s_idx].obj
            annots = sheet_obj.get("/Annots") or Array()
            sheet_obj[Name("/Annots")] = annots
            annots.append(out_pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Link"),
                Rect=Array([round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]),
                Border=Array([0, 0, 0]),
                Contents=pikepdf.String(lk["contents"] or f"Go to sheet {page_to_sheet[tg_i] + 1}"),
                A=Dictionary(S=Name("/GoTo"), D=Array([out_pdf.pages[page_to_sheet[tg_i]].obj, Name("/Fit")])),
                P=sheet_obj,
            )))
        unpreserved_bms = _remap_outlines(src_pdf, out_pdf, page_to_sheet) if "/Outlines" in src_pdf.Root else []
        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "sourcePages": n,
        "outputSheets": math.ceil(n / (cols * rows)),
        "layout": f"{cols}x{rows}",
        "sheetSizePt": [round(sw, 2), round(sh, 2)],
        "unpreservedLinks": unpreserved_links,
        "unpreservedBookmarks": unpreserved_bms,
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
    with open_pdf_bytes(data) as chk_sig:
        refuse_if_signed(chk_sig, "booklet imposition")
        _refuse_if_hidden_layers(chk_sig, "booklet imposition")
    flat_data, preserved_links, unflattened = _flatten_pdf_bytes_with_pdfium(data)
    if unflattened:
        raise ProductionRefusal("FLATTEN_INCOMPLETE", f"Flattening left visible annotation(s) behind: {', '.join(unflattened[:6])}")

    with open_pdf_bytes(flat_data) as src_pdf:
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
        page_to_sheet: dict[int, int] = {}
        page_mats: dict[int, tuple[int, tuple[float, float, float, float, float, float]]] = {}
        for left_i, right_i in spreads:
            sheet_idx = len(out_pdf.pages)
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
                page_to_sheet[src_i] = sheet_idx
                page_mats[src_i] = (sheet_idx, mat)
            if xobjs:
                sheet.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
            sheet.obj[Name("/Contents")] = out_pdf.make_stream("\n".join(cmds).encode("ascii"))

        unpreserved_links: list[str] = []
        for lk in preserved_links:
            sp_i, tg_i = lk["srcPage"], lk["tgtPage"]
            if sp_i not in page_mats or tg_i not in page_to_sheet:
                unpreserved_links.append(f"page {sp_i + 1} -> {tg_i + 1}")
                continue
            s_idx, mat = page_mats[sp_i]
            rx0, ry0, rx1, ry1 = lk["rect"]
            pts = [_transform_pt(mat, rx0, ry0), _transform_pt(mat, rx1, ry0), _transform_pt(mat, rx0, ry1), _transform_pt(mat, rx1, ry1)]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            sheet_obj = out_pdf.pages[s_idx].obj
            annots = sheet_obj.get("/Annots") or Array()
            sheet_obj[Name("/Annots")] = annots
            annots.append(out_pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Link"),
                Rect=Array([round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]),
                Border=Array([0, 0, 0]),
                Contents=pikepdf.String(lk["contents"] or f"Go to spread {page_to_sheet[tg_i] + 1}"),
                A=Dictionary(S=Name("/GoTo"), D=Array([out_pdf.pages[page_to_sheet[tg_i]].obj, Name("/Fit")])),
                P=sheet_obj,
            )))
        unpreserved_bms = _remap_outlines(src_pdf, out_pdf, page_to_sheet) if "/Outlines" in src_pdf.Root else []
        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "sourcePages": n,
        "paddedPages": padded,
        "outputSides": len(spreads),
        "bindingEdge": binding_edge,
        "spreadOrder": [[(a + 1) if a is not None else None, (b + 1) if b is not None else None] for a, b in spreads],
        "unpreservedLinks": unpreserved_links,
        "unpreservedBookmarks": unpreserved_bms,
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
    with open_pdf_bytes(data) as chk_sig:
        refuse_if_signed(chk_sig, "poster tiling")
        _refuse_if_hidden_layers(chk_sig, "poster tiling")
    flat_data, _preserved_links, unflattened = _flatten_pdf_bytes_with_pdfium(data)
    if unflattened:
        raise ProductionRefusal("FLATTEN_INCOMPLETE", f"Flattening left visible annotation(s) behind: {', '.join(unflattened[:6])}")

    with open_pdf_bytes(flat_data) as src_pdf:
        indices = parse_page_ranges(page_range, len(src_pdf.pages))
        out_pdf = pikepdf.new()
        tiles_written = 0
        page_to_first_tile: dict[int, int] = {}
        for idx in indices:
            fx, cb, rot, uu = _make_crop_form_xobject(out_pdf, src_pdf.pages[idx])
            pw = (cb[2] - cb[0]) * uu
            ph = (cb[3] - cb[1]) * uu
            disp_w, disp_h = (ph, pw) if rot in (90, 270) else (pw, ph)
            tile_w = disp_w / cols + overlap_pt
            tile_h = disp_h / rows + overlap_pt
            page_to_first_tile[idx] = len(out_pdf.pages)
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
                    tpage.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(xobjs))
                    tpage.obj[Name("/Contents")] = out_pdf.make_stream(("\n".join(cmds) + "\n").encode("ascii"))
                    tiles_written += 1
        unpreserved_bms = _remap_outlines(src_pdf, out_pdf, page_to_first_tile) if "/Outlines" in src_pdf.Root else []
        out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "sourcePages": len(indices),
        "sourcePageIndices": list(indices),
        "tilesWritten": tiles_written,
        "grid": f"{cols}x{rows}",
        "overlapPt": overlap_pt,
        "unpreservedBookmarks": unpreserved_bms,
        **pub,
    }
