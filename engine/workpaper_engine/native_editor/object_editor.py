"""Native image (PNG/RGBA SMask, JPEG pass-through) and vector object insertion, crop, rotate, flip, align, distribute, and z-order."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
from typing import Any
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String
from PIL import Image

from ..accessibility_inspection import _marked_state
from ..geometry import PageGeom
from .content_parser import inspect_page, resolve_page_geometry
from .layout import collect_page_obstacles
from .models import ImageObject, NativeEditRefusal, Rect
from .paragraph_editor import _ensure_alpha_extgstate, _visual_pt_to_user, verify_edit_pixels
from .textbox_editor import (
    _finite_float,
    append_ops_to_page,
    ensure_own_resources,
    is_stream_shared_across_pages,
    read_page_edit_objects,
    strip_ledger_object_block,
    update_text_box_bytes,
    write_page_edit_objects,
)

MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_IMAGE_SIDE = 8192
MAX_IMAGE_PIXELS = 16_000_000
_BEZIER_K = 0.5522847498


def _next_xobject_name(pdf: pikepdf.Pdf, page_obj: Dictionary, prefix: str = "ImNE") -> str:
    resources = ensure_own_resources(pdf, page_obj)
    xtable = resources.get(Name("/XObject"))
    if not isinstance(xtable, Dictionary):
        xtable = Dictionary()
        resources[Name("/XObject")] = xtable
    idx = 1
    while Name(f"/{prefix}{idx}") in xtable:
        idx += 1
    return f"{prefix}{idx}"


def _decode_and_embed_image(pdf: pikepdf.Pdf, image_bytes: bytes) -> tuple[pikepdf.Object, int, int, str, bool]:
    """Validate and embed PNG (preserving RGBA/LA/palette transparency) or JPEG (raw DCTDecode pass-through)."""
    if not 16 <= len(image_bytes) <= MAX_IMAGE_BYTES:
        raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image file size must be between 16 bytes and 16 MiB.")

    is_png = image_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    is_jpeg = image_bytes[:3] == b"\xff\xd8\xff"
    if not is_png and not is_jpeg:
        raise NativeEditRefusal("UNSUPPORTED_IMAGE_FORMAT", "Only PNG and JPEG images are supported.")

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or w > MAX_IMAGE_SIDE or h > MAX_IMAGE_SIDE or w * h > MAX_IMAGE_PIXELS:
                raise NativeEditRefusal("IMAGE_DIMENSIONS_EXCEEDED", "Image exceeds maximum allowed dimensions (8192px, 16MP).")
            if int(getattr(img, "n_frames", 1)) != 1:
                raise NativeEditRefusal("MULTIFRAME_IMAGE_UNSUPPORTED", "Animated or multi-frame images are not supported.")
            img.load()

            if is_jpeg:
                # EDR-24: Transpose EXIF-rotated JPEGs cleanly; add Adobe APP14 CMYK /Decode [1 0 1 0 1 0 1 0].
                mode = img.mode
                exif_orient = 1
                try:
                    exif_orient = int(img.getexif().get(0x112, 1))
                except Exception:
                    exif_orient = 1
                if exif_orient != 1:
                    from PIL import ImageOps
                    fixed = ImageOps.exif_transpose(img)
                    w, h = fixed.size
                    rebuf = BytesIO()
                    if fixed.mode == "L":
                        fixed.save(rebuf, format="JPEG", quality=95)
                        cs = Name("/DeviceGray")
                        cs_label = "DeviceGray"
                    elif fixed.mode == "CMYK":
                        fixed.save(rebuf, format="JPEG", quality=95)
                        cs = Name("/DeviceCMYK")
                        cs_label = "DeviceCMYK"
                    else:
                        fixed.convert("RGB").save(rebuf, format="JPEG", quality=95)
                        cs = Name("/DeviceRGB")
                        cs_label = "DeviceRGB"
                    jpeg_bytes = rebuf.getvalue()
                    is_adobe_cmyk = cs == Name("/DeviceCMYK") and (b"Adobe" in jpeg_bytes[:2048])
                else:
                    if mode == "L":
                        cs = Name("/DeviceGray")
                        cs_label = "DeviceGray"
                    elif mode == "CMYK":
                        cs = Name("/DeviceCMYK")
                        cs_label = "DeviceCMYK"
                    else:
                        cs = Name("/DeviceRGB")
                        cs_label = "DeviceRGB"
                    jpeg_bytes = image_bytes
                    is_adobe_cmyk = mode == "CMYK" and (bool(img.info.get("adobe")) or b"Adobe" in image_bytes[:2048])
                xobj_ref = pdf.make_indirect(Stream(pdf, b""))
                xobj_ref.write(jpeg_bytes, filter=Name("/DCTDecode"))
                xobj_ref[Name("/Type")] = Name("/XObject")
                xobj_ref[Name("/Subtype")] = Name("/Image")
                xobj_ref[Name("/Width")] = w
                xobj_ref[Name("/Height")] = h
                xobj_ref[Name("/ColorSpace")] = cs
                xobj_ref[Name("/BitsPerComponent")] = 8
                if is_adobe_cmyk:
                    xobj_ref[Name("/Decode")] = Array([1, 0, 1, 0, 1, 0, 1, 0])
                return xobj_ref, w, h, cs_label, False

            # PNG handling (with alpha SMask extraction when RGBA, LA, or palette transparency)
            has_alpha = img.mode in ("RGBA", "LA") or "transparency" in img.info
            smask_ref = None
            if has_alpha:
                rgba = img.convert("RGBA")
                rgb_bytes = rgba.convert("RGB").tobytes()
                alpha_bytes = rgba.getchannel("A").tobytes()
                smask = Stream(pdf, b"")
                smask.write(zlib.compress(alpha_bytes), filter=Name("/FlateDecode"))
                smask[Name("/Type")] = Name("/XObject")
                smask[Name("/Subtype")] = Name("/Image")
                smask[Name("/Width")] = w
                smask[Name("/Height")] = h
                smask[Name("/ColorSpace")] = Name("/DeviceGray")
                smask[Name("/BitsPerComponent")] = 8
                smask_ref = pdf.make_indirect(smask)
                cs = Name("/DeviceRGB")
                cs_label = "DeviceRGB"
                raw_pixels = rgb_bytes
            elif img.mode in ("I;16", "I;16B", "I;16L", "I"):
                import numpy as np
                arr16 = np.asarray(img, dtype=np.uint32)
                raw_pixels = np.clip(arr16 >> 8, 0, 255).astype(np.uint8).tobytes()
                cs = Name("/DeviceGray")
                cs_label = "DeviceGray"
            elif img.mode == "L":
                cs = Name("/DeviceGray")
                cs_label = "DeviceGray"
                raw_pixels = img.tobytes()
            else:
                cs = Name("/DeviceRGB")
                cs_label = "DeviceRGB"
                raw_pixels = img.convert("RGB").tobytes()

            im_stream = Stream(pdf, b"")
            im_stream.write(zlib.compress(raw_pixels), filter=Name("/FlateDecode"))
            im_stream[Name("/Type")] = Name("/XObject")
            im_stream[Name("/Subtype")] = Name("/Image")
            im_stream[Name("/Width")] = w
            im_stream[Name("/Height")] = h
            im_stream[Name("/ColorSpace")] = cs
            im_stream[Name("/BitsPerComponent")] = 8
            if smask_ref is not None:
                im_stream[Name("/SMask")] = smask_ref
            return pdf.make_indirect(im_stream), w, h, cs_label, has_alpha
    except NativeEditRefusal:
        raise
    except (OSError, Image.DecompressionBombError, ValueError) as exc:
        raise NativeEditRefusal("CORRUPT_IMAGE", f"Image could not be decoded safely: {exc}") from exc


def _placement_rect(spec: dict[str, Any], px_w: int, px_h: int) -> list[float]:
    if "bbox" in spec and spec["bbox"] is not None:
        raw_box = spec["bbox"]
        if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
            raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image bbox must contain 4 numbers.")
        l, t, r, b = [_finite_float(v, "INVALID_IMAGE_SIZE", "bbox") for v in raw_box]
        if spec.get("keepAspectRatio") and px_w > 0 and px_h > 0:
            w = r - l
            h = w * (px_h / px_w)
            b = t + h
        return [round(l, 3), round(t, 3), round(r, 3), round(b, 3)]
    x = _finite_float(spec.get("xPt", 72.0), "INVALID_IMAGE_SIZE", "xPt")
    y = _finite_float(spec.get("yPt", 72.0), "INVALID_IMAGE_SIZE", "yPt")
    w = spec.get("widthPt")
    h = spec.get("heightPt")
    aspect = (px_w / px_h) if (px_w > 0 and px_h > 0) else 1.0
    if w is None and h is None:
        w = min(200.0, float(px_w))
        h = w / aspect
    elif w is not None and (h is None or spec.get("keepAspectRatio")):
        w = _finite_float(w, "INVALID_IMAGE_SIZE", "widthPt")
        h = w / aspect
    elif h is not None and w is None:
        h = _finite_float(h, "INVALID_IMAGE_SIZE", "heightPt")
        w = h * aspect
    else:
        w = _finite_float(w, "INVALID_IMAGE_SIZE", "widthPt")
        h = _finite_float(h, "INVALID_IMAGE_SIZE", "heightPt")
    return [round(x, 3), round(y, 3), round(x + w, 3), round(y + h, 3)]


def _image_placement_ops(
    page_obj: Dictionary,
    geom: PageGeom,
    user_unit: float,
    xobj_name: str,
    bbox: list[float],
    *,
    object_id: str | None = None,
    crop: list[float] | None = None,
    rotation_deg: float = 0.0,
    flip_h: bool = False,
    flip_v: bool = False,
    alpha: float = 1.0,
    mcid: int | None = None,
    mcid_tag: str = "Figure",
) -> list[tuple[list[Any], Operator]]:
    """Build isolated q ... cm ... Do Q operators for an image occurrence (handling rotation/crop/flip)."""
    left, top, right, bottom = bbox
    w = right - left
    h = bottom - top
    cx, cy = (left + right) / 2.0, (top + bottom) / 2.0

    ops: list[tuple[list[Any], Operator]] = []
    if mcid is not None:
        props = Dictionary(MCID=mcid)
        if object_id is not None:
            props[Name("/LedgerPDFId")] = String(object_id)
        ops.append(([Name("/" + mcid_tag), props], Operator("BDC")))
    elif object_id is not None:
        ops.append(([Name("/LedgerPDFObj"), Dictionary(Id=String(object_id))], Operator("BDC")))

    ops.append(([], Operator("q")))
    gs_name = _ensure_alpha_extgstate(page_obj, alpha)
    if gs_name:
        ops.append(([Name("/" + gs_name)], Operator("gs")))

    # Rotate around center in user space
    if abs(rotation_deg % 360.0) > 0.01:
        ux_c, uy_c = _visual_pt_to_user(geom, user_unit, cx, cy)
        rad = math.radians(-rotation_deg)
        cv, sv = math.cos(rad), math.sin(rad)
        ops.append(([1, 0, 0, 1, round(ux_c, 4), round(uy_c, 4)], Operator("cm")))
        ops.append(([round(cv, 6), round(sv, 6), round(-sv, 6), round(cv, 6), 0, 0], Operator("cm")))
        ops.append(([1, 0, 0, 1, round(-ux_c, 4), round(-uy_c, 4)], Operator("cm")))

    # Optional normalized crop clip in visual bbox [0..1]: [cl, ct, cr, cb]
    # Applied after rotation so the crop frame rotates with the image.
    # For non-axis-aligned rotations with no explicit crop, also clip to the exact
    # image frame [0,0,1,1] so PDFium's unclipped rotated image rasterizer does
    # not expand opaque edges ~0.7px beyond the geometric boundary (mismatching
    # Poppler and clipped crops).
    effective_crop = crop
    if crop is not None:
        if not isinstance(crop, (list, tuple)) or len(crop) != 4:
            raise NativeEditRefusal("INVALID_CROP_RECT", "Image crop must have 4 coordinates.")
        cl, ct, cr, cb = [_finite_float(v, "INVALID_CROP_RECT", "crop") for v in crop]
        if not (0.0 <= cl < cr <= 1.0 and 0.0 <= ct < cb <= 1.0):
            raise NativeEditRefusal("INVALID_CROP_RECT", "Image crop must satisfy 0 <= left < right <= 1 and 0 <= top < bottom <= 1.")
        effective_crop = (cl, ct, cr, cb)
    elif abs(rotation_deg % 90.0) > 0.01:
        effective_crop = (0.0, 0.0, 1.0, 1.0)
    if effective_crop is not None:
        cl, ct, cr, cb = effective_crop
        vx0 = left + cl * w
        vx1 = left + cr * w
        vy0 = top + ct * h
        vy1 = top + cb * h
        u_pts = [
            _visual_pt_to_user(geom, user_unit, vx0, vy1),
            _visual_pt_to_user(geom, user_unit, vx1, vy1),
            _visual_pt_to_user(geom, user_unit, vx1, vy0),
            _visual_pt_to_user(geom, user_unit, vx0, vy0),
        ]
        uxs = [p[0] for p in u_pts]
        uys = [p[1] for p in u_pts]
        ops.append(([round(min(uxs), 4), round(min(uys), 4), round(max(uxs) - min(uxs), 4), round(max(uys) - min(uys), 4)], Operator("re")))
        ops.append(([], Operator("W")))
        ops.append(([], Operator("n")))

    # Map unit square (0,0)->bottom-left of visual image, (1,0)->bottom-right, (0,1)->top-left
    # taking flip_h / flip_v into account
    u0 = 1.0 if flip_h else 0.0
    u1 = 0.0 if flip_h else 1.0
    v0 = 1.0 if flip_v else 0.0
    v1 = 0.0 if flip_v else 1.0

    # visual bottom-left -> unit (0,0); visual bottom-right -> unit (1,0); visual top-left -> unit (0,1)
    vx_bl = left + u0 * w
    vx_br = left + u1 * w
    vy_b = top + (1.0 - v0) * h
    vy_t = top + (1.0 - v1) * h

    p_origin = _visual_pt_to_user(geom, user_unit, vx_bl, vy_b)
    p_x = _visual_pt_to_user(geom, user_unit, vx_br, vy_b)
    p_y = _visual_pt_to_user(geom, user_unit, vx_bl, vy_t)

    cm = [
        round(p_x[0] - p_origin[0], 4),
        round(p_x[1] - p_origin[1], 4),
        round(p_y[0] - p_origin[0], 4),
        round(p_y[1] - p_origin[1], 4),
        round(p_origin[0], 4),
        round(p_origin[1], 4),
    ]
    ops.append((cm, Operator("cm")))
    ops.append(([Name("/" + xobj_name)], Operator("Do")))
    ops.append(([], Operator("Q")))
    if mcid is not None or object_id is not None:
        ops.append(([], Operator("EMC")))
    return ops


def _rotated_rect(bbox: list[float], rot_deg: float) -> Rect:
    l, t, r, b = bbox
    if abs(rot_deg % 360.0) < 0.01:
        return Rect(l, t, r, b)
    cx, cy = (l + r) / 2.0, (t + b) / 2.0
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    pts = [(cx + (x - cx) * c - (y - cy) * s, cy + (x - cx) * s + (y - cy) * c) for x, y in ((l, t), (r, t), (r, b), (l, b))]
    return Rect(min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def _check_bounds_and_overlap(
    model,
    geom: PageGeom,
    page_obj: Dictionary,
    rect: Rect,
    *,
    exclude_object_ids: set[str] | None = None,
    refuse_overlap: bool = True,
) -> None:
    if rect.left < 1.0 or rect.top < 1.0 or rect.right > model.display_width_pt - 1.0 or rect.bottom > model.display_height_pt - 1.0:
        raise NativeEditRefusal(
            "OUT_OF_PAGE_BOUNDS",
            "Object placement extends outside the visible page CropBox.",
            {"rect": rect.to_list(), "pageSize": [model.display_width_pt, model.display_height_pt]},
        )
    if refuse_overlap:
        obstacles = collect_page_obstacles(model, geom, page_obj, set(), exclude_object_ids=exclude_object_ids)
        collisions = [
            {"id": oid, "kind": okind, "bbox": orect.to_list()}
            for oid, okind, orect in obstacles
            if rect.intersects(orect, margin=1.5)
        ]
        if collisions:
            raise NativeEditRefusal(
                "OBJECT_OVERLAP_REFUSED",
                "Object placement overlaps existing page content or annotations.",
                {"collidingObjects": collisions[:10]},
            )


def insert_image_bytes(
    src_bytes: bytes,
    page_index: int,
    image_bytes: bytes,
    spec: dict[str, Any],
    *,
    object_id: str | None = None,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
    target_mcid: int | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Insert a PNG or JPEG image into a new PDF copy with overlap & pixel guarantees."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)

        xobj_ref, px_w, px_h, cs_label, has_alpha = _decode_and_embed_image(pdf, image_bytes)
        bbox = _placement_rect(spec, px_w, px_h)
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image dimensions must be positive.")

        rot_deg = _finite_float(spec.get("rotationDeg", 0.0), "INVALID_COORDINATES", "rotationDeg") % 360.0
        eff_rect = _rotated_rect(bbox, rot_deg)
        _check_bounds_and_overlap(model, geom, page_obj, eff_rect, refuse_overlap=refuse_overlap)

        xname = _next_xobject_name(pdf, page_obj, "ImNE")
        page_obj[Name("/Resources")][Name("/XObject")][Name("/" + xname)] = xobj_ref

        edit_objects = read_page_edit_objects(page_obj)
        if object_id is None:
            seed = f"im:{page_index}:{','.join(sorted(edit_objects.keys()))}:{model.streams_count}:{bbox}:{sha256(image_bytes).hexdigest()[:16]}"
            seq = 0
            object_id = f"im_{sha256(f'{seed}:{seq}'.encode('utf-8')).hexdigest()[:12]}"
            while object_id in edit_objects:
                seq += 1
                object_id = f"im_{sha256(f'{seed}:{seq}'.encode('utf-8')).hexdigest()[:12]}"

        crop = spec.get("crop")
        flip_h = bool(spec.get("flipH", False))
        flip_v = bool(spec.get("flipV", False))
        alpha = max(0.05, min(1.0, _finite_float(spec.get("alpha", 1.0), "INVALID_COORDINATES", "alpha")))
        raw_alt = spec.get("altText")
        if raw_alt is None:
            alt_text = None
        elif isinstance(raw_alt, str):
            alt_text = raw_alt.strip() or None
        else:
            raise NativeEditRefusal("INVALID_ALT_TEXT", "altText must be a string or null.")

        ops = _image_placement_ops(
            page_obj,
            geom,
            user_unit,
            xname,
            bbox,
            object_id=object_id,
            crop=crop,
            rotation_deg=rot_deg,
            flip_h=flip_h,
            flip_v=flip_v,
            alpha=alpha,
            mcid=target_mcid,
            mcid_tag="Figure",
        )
        append_ops_to_page(pdf, page_obj, ops)

        entry: dict[str, Any] = {
            "id": object_id,
            "kind": "image",
            "xobjectName": xname,
            "bbox": bbox,
            "pixelWidth": px_w,
            "pixelHeight": px_h,
            "colorSpace": cs_label,
            "hasAlpha": has_alpha,
            "crop": crop,
            "rotationDeg": rot_deg,
            "flipH": flip_h,
            "flipV": flip_v,
            "alpha": alpha,
            "keepAspectRatio": bool(spec.get("keepAspectRatio", True)),
        }
        if alt_text:
            entry["altText"] = alt_text
        if target_mcid is not None:
            entry["mcid"] = target_mcid
        edit_objects[object_id] = entry
        write_page_edit_objects(pdf, page_obj, edit_objects)

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, eff_rect, model.display_width_pt, model.display_height_pt, pad_pt=5.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Image insert changed pixels outside its footprint.", {"pixelReport": pixel_report})

    return out_bytes, {
        "pageIndex": page_index,
        "objectId": object_id,
        "xobjectName": xname,
        "bbox": bbox,
        "pixelWidth": px_w,
        "pixelHeight": px_h,
        "hasAlpha": has_alpha,
        "mcid": target_mcid,
        "pixelReport": pixel_report,
    }


def _find_native_image(
    model,
    image_id: str,
    edit_objects: dict[str, dict[str, Any]] | None = None,
) -> ImageObject:
    for im in model.images:
        if im.id == image_id or im.editable_object_id == image_id:
            return im
    if edit_objects and image_id in edit_objects and edit_objects[image_id].get("kind") == "image":
        entry = edit_objects[image_id]
        entry_mcid = entry.get("mcid")
        entry_xname = entry.get("xobjectName")
        candidates = list(model.images)
        if entry_mcid is not None:
            by_mcid = [im for im in candidates if im.mcid == int(entry_mcid)]
            if len(by_mcid) == 1:
                return by_mcid[0]
            if by_mcid:
                candidates = by_mcid
        if entry_xname:
            by_xname = [im for im in candidates if im.resource_name == entry_xname]
            if len(by_xname) == 1:
                return by_xname[0]
            if by_xname:
                candidates = by_xname
        raw_box = entry.get("bbox")
        if isinstance(raw_box, list) and len(raw_box) == 4 and candidates:
            target_l, target_t = float(raw_box[0]), float(raw_box[1])
            best = min(
                candidates,
                key=lambda im: abs(im.bbox_visual.left - target_l) + abs(im.bbox_visual.top - target_t),
            )
            if abs(best.bbox_visual.left - target_l) <= 4.0 and abs(best.bbox_visual.top - target_t) <= 4.0:
                return best
    raise NativeEditRefusal("IMAGE_NOT_FOUND", f"Image '{image_id}' not found on page {model.page_index}.")


def transform_image_bytes(
    src_bytes: bytes,
    page_index: int,
    image_id: str,
    patch: dict[str, Any],
    *,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Move, resize, crop, rotate, or flip one image occurrence without altering shared XObjects or siblings."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        if _marked_state(pdf.Root) == "marked":
            if set(patch.keys()) == {"altText"}:
                from .tagged_editor import update_tagged_image_alt_bytes
                return update_tagged_image_alt_bytes(src_bytes, page_index, image_id, patch["altText"])
            raise NativeEditRefusal(
                "TAGGED_OP_UNSUPPORTED",
                "Image geometry transforms on tagged PDFs are not supported safely without /Figure BBox structure updates.",
            )
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        edit_objects = read_page_edit_objects(page_obj)
        im = _find_native_image(model, image_id, edit_objects=edit_objects)
        if im.form_chain:
            raise NativeEditRefusal("UNSUPPORTED_FORM_XOBJECT", "Images inside nested Form XObjects cannot be transformed directly.")

        existing_meta = edit_objects.get(im.editable_object_id or "") if im.editable_object_id else None
        if existing_meta is None and image_id in edit_objects and edit_objects[image_id].get("kind") == "image":
            existing_meta = edit_objects[image_id]
        native_translate_only = (
            existing_meta is None
            and ("dxPt" in patch or "dyPt" in patch)
            and not any(k in patch for k in ("bbox", "xPt", "yPt", "widthPt", "heightPt", "scalePct", "rotationDeg", "flipH", "flipV", "crop"))
        )
        if existing_meta:
            orig_bbox = list(existing_meta["bbox"])
            old_rot = float(existing_meta.get("rotationDeg", 0.0))
            crop = patch.get("crop", existing_meta.get("crop"))
            rot_deg = float(patch.get("rotationDeg", old_rot)) % 360.0
            flip_h = bool(patch.get("flipH", existing_meta.get("flipH", False)))
            flip_v = bool(patch.get("flipV", existing_meta.get("flipV", False)))
            alpha = float(patch.get("alpha", existing_meta.get("alpha", 1.0)))
            xname = existing_meta["xobjectName"]
            obj_id = existing_meta["id"]
        else:
            # EDR-11: Preserve original orientation, mirror, clip, and opacity when moving a native image.
            if im.special_effect:
                raise NativeEditRefusal("UNSUPPORTED_NATIVE_IMAGE_TRANSFORM", "This image uses a soft mask or blend mode that moving it would lose, so it cannot be changed safely.")
            if im.nonrect_clip:
                raise NativeEditRefusal("UNSUPPORTED_NATIVE_IMAGE_TRANSFORM", "Native images with non-rectangular clipping cannot be moved safely.")
            if not native_translate_only and (im.clipped or abs(im.ctm[1]) > 1e-4 or abs(im.ctm[2]) > 1e-4 or im.ctm[0] < 0 or im.ctm[3] < 0):
                raise NativeEditRefusal("UNSUPPORTED_NATIVE_IMAGE_TRANSFORM", "Rotated, mirrored, or clipped native images only support pure translation (dxPt/dyPt) without losing orientation or clip.")
            orig_bbox = im.bbox_visual.to_list()
            old_rot = 0.0
            crop = patch.get("crop")
            rot_deg = float(patch.get("rotationDeg", 0.0)) % 360.0
            flip_h = bool(patch.get("flipH", False))
            flip_v = bool(patch.get("flipV", False))
            alpha = float(patch.get("alpha", im.alpha))
            xname = im.resource_name
            obj_id = im.id

        old_rect = _rotated_rect(orig_bbox, old_rot)
        coord_keys = ("xPt", "yPt", "widthPt", "heightPt")
        if "bbox" in patch and patch["bbox"] is not None:
            raw_box = patch["bbox"]
            if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
                raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image bbox must contain 4 numbers.")
            new_bbox = [_finite_float(v, "INVALID_IMAGE_SIZE", "bbox") for v in raw_box]
        elif any(k in patch for k in coord_keys):
            x = _finite_float(patch["xPt"], "INVALID_IMAGE_SIZE", "xPt") if "xPt" in patch else float(orig_bbox[0])
            y = _finite_float(patch["yPt"], "INVALID_IMAGE_SIZE", "yPt") if "yPt" in patch else float(orig_bbox[1])
            orig_w = float(orig_bbox[2]) - float(orig_bbox[0])
            orig_h = float(orig_bbox[3]) - float(orig_bbox[1])
            if "widthPt" in patch and "heightPt" not in patch and patch.get("keepAspectRatio") and im.pixel_width > 0 and im.pixel_height > 0:
                w = _finite_float(patch["widthPt"], "INVALID_IMAGE_SIZE", "widthPt")
                h = w * (im.pixel_height / im.pixel_width)
            elif "heightPt" in patch and "widthPt" not in patch and patch.get("keepAspectRatio") and im.pixel_width > 0 and im.pixel_height > 0:
                h = _finite_float(patch["heightPt"], "INVALID_IMAGE_SIZE", "heightPt")
                w = h * (im.pixel_width / im.pixel_height)
            else:
                w = _finite_float(patch["widthPt"], "INVALID_IMAGE_SIZE", "widthPt") if "widthPt" in patch else orig_w
                h = _finite_float(patch["heightPt"], "INVALID_IMAGE_SIZE", "heightPt") if "heightPt" in patch else orig_h
            new_bbox = [x, y, x + w, y + h]
        elif "bbox" in patch and patch["bbox"] is None:
            raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image bbox cannot be null without replacement coordinates.")
        elif "dxPt" in patch or "dyPt" in patch:
            dx = _finite_float(patch.get("dxPt", 0.0), "INVALID_IMAGE_SIZE", "dxPt")
            dy = _finite_float(patch.get("dyPt", 0.0), "INVALID_IMAGE_SIZE", "dyPt")
            new_bbox = [orig_bbox[0] + dx, orig_bbox[1] + dy, orig_bbox[2] + dx, orig_bbox[3] + dy]
        elif "scalePct" in patch:
            sc = _finite_float(patch["scalePct"], "INVALID_SCALE", "scalePct") / 100.0
            if not 0.1 <= sc <= 4.0:
                raise NativeEditRefusal("INVALID_SCALE", "scalePct must be between 10 and 400.")
            cx, cy = (orig_bbox[0] + orig_bbox[2]) / 2.0, (orig_bbox[1] + orig_bbox[3]) / 2.0
            hw = (orig_bbox[2] - orig_bbox[0]) * sc / 2.0
            hh = (orig_bbox[3] - orig_bbox[1]) * sc / 2.0
            new_bbox = [cx - hw, cy - hh, cx + hw, cy + hh]
        else:
            new_bbox = list(orig_bbox)

        if patch.get("keepAspectRatio") and im.pixel_width > 0 and im.pixel_height > 0 and "bbox" in patch and patch["bbox"] is not None:
            w = new_bbox[2] - new_bbox[0]
            new_bbox[3] = new_bbox[1] + w * (im.pixel_height / im.pixel_width)

        if new_bbox[2] <= new_bbox[0] or new_bbox[3] <= new_bbox[1]:
            raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image dimensions must be positive.")

        new_rect = _rotated_rect(new_bbox, rot_deg)
        _check_bounds_and_overlap(
            model, geom, page_obj, new_rect, exclude_object_ids={im.id, obj_id}, refuse_overlap=refuse_overlap
        )

        ensure_own_resources(pdf, page_obj)
        if native_translate_only:
            dx_v = _finite_float(patch.get("dxPt", 0.0), "INVALID_IMAGE_SIZE", "dxPt")
            dy_v = _finite_float(patch.get("dyPt", 0.0), "INVALID_IMAGE_SIZE", "dyPt")
            u0 = _visual_pt_to_user(geom, user_unit, 0.0, 0.0)
            u1 = _visual_pt_to_user(geom, user_unit, dx_v, dy_v)
            dx_u, dy_u = u1[0] - u0[0], u1[1] - u0[1]
            a, b_, c, d, e, f = im.ctm
            new_ctm = [round(a, 6), round(b_, 6), round(c, 6), round(d, 6), round(e + dx_u, 6), round(f + dy_u, 6)]
            new_ops: list[tuple[list[Any], Operator]] = [
                ([Name("/LedgerPDFObj"), Dictionary(Id=pikepdf.String(obj_id), Kind=Name("/Image"))], Operator("BDC")),
                ([], Operator("q")),
            ]
            if alpha < 0.999:
                gs_name = _ensure_alpha_extgstate(page_obj, alpha)
                new_ops.append(([Name("/" + gs_name)], Operator("gs")))
            for cr in im.clip_rects_user:
                xs = [pt[0] + dx_u for pt in cr]
                ys = [pt[1] + dy_u for pt in cr]
                new_ops.append(([round(min(xs), 4), round(min(ys), 4), round(max(xs) - min(xs), 4), round(max(ys) - min(ys), 4)], Operator("re")))
                new_ops.append(([], Operator("W")))
                new_ops.append(([], Operator("n")))
            new_ops.append((new_ctm, Operator("cm")))
            new_ops.append(([Name("/" + xname)], Operator("Do")))
            new_ops.append(([], Operator("Q")))
            new_ops.append(([], Operator("EMC")))
        else:
            new_ops = _image_placement_ops(
                page_obj,
                geom,
                user_unit,
                xname,
                new_bbox,
                object_id=obj_id,
                crop=crop,
                rotation_deg=rot_deg,
                flip_h=flip_h,
                flip_v=flip_v,
                alpha=alpha,
                mcid=im.mcid,
                mcid_tag="Figure",
            )

        if existing_meta:
            if not strip_ledger_object_block(pdf, page_obj, obj_id, mcid=existing_meta.get("mcid"), replacement_ops=new_ops):
                raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", f"Content stream block for image '{obj_id}' not found.")
        else:
            # Remove ONLY the single Do operator (not its enclosing q/cm if other content shares it)
            contents_obj = page_obj.get(Name("/Contents"))
            streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj)
            s = streams[im.stream_index]
            if is_stream_shared_across_pages(pdf, s):
                raise NativeEditRefusal("SHARED_CONTENT_STREAM_UNSUPPORTED", "Cannot modify an image in a content stream shared across pages.")
            ops = pikepdf.parse_content_stream(s)
            filtered = [op for idx, op in enumerate(ops) if idx != im.op_start]
            s.write(pikepdf.unparse_content_stream(filtered))
            append_ops_to_page(pdf, page_obj, new_ops)

        new_entry = {
            "id": obj_id,
            "kind": "image",
            "xobjectName": xname,
            "bbox": [round(v, 3) for v in new_bbox],
            "pixelWidth": im.pixel_width,
            "pixelHeight": im.pixel_height,
            "colorSpace": im.color_space,
            "hasAlpha": im.has_alpha,
            "crop": crop,
            "rotationDeg": rot_deg,
            "flipH": flip_h,
            "flipV": flip_v,
            "alpha": alpha,
        }
        if "altText" in patch:
            raw_alt = patch["altText"]
            if raw_alt is None:
                pass
            elif isinstance(raw_alt, str):
                cleaned_alt = raw_alt.strip()
                if cleaned_alt:
                    new_entry["altText"] = cleaned_alt
            else:
                raise NativeEditRefusal("INVALID_ALT_TEXT", "altText must be a string or null.")
        elif existing_meta and existing_meta.get("altText"):
            new_entry["altText"] = existing_meta["altText"]
        if im.mcid is not None:
            new_entry["mcid"] = im.mcid
        edit_objects[obj_id] = new_entry
        write_page_edit_objects(pdf, page_obj, edit_objects)

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    pixel_report = None
    if verify_pixels:
        auth_rect = old_rect.union(new_rect)
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, auth_rect, model.display_width_pt, model.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Image edit affected outside pixels.", {"pixelReport": pixel_report})

    return out_bytes, {
        "pageIndex": page_index,
        "objectId": obj_id,
        "beforeRect": old_rect.to_list(),
        "afterRect": new_rect.to_list(),
        "sharedCount": im.shared_count,
        "pixelReport": pixel_report,
    }


def _vector_bbox_and_ops(
    page_obj: Dictionary,
    geom: PageGeom,
    user_unit: float,
    spec: dict[str, Any],
    object_id: str,
) -> tuple[Rect, list[tuple[list[Any], Operator]]]:
    shape = str(spec.get("shape") or "rectangle")
    if shape not in ("rectangle", "rounded_rectangle", "circle", "ellipse", "line", "polyline", "polygon", "path"):
        raise NativeEditRefusal("UNSUPPORTED_VECTOR_SHAPE", f"Unsupported vector shape '{shape}'.")

    stroke_rgb = spec.get("strokeRgb")
    fill_rgb = spec.get("fillRgb")
    if stroke_rgb is None and fill_rgb is None:
        stroke_rgb = [0.1, 0.25, 0.5]
    raw_lw = spec.get("lineWidth")
    if raw_lw is None:
        raw_lw = spec.get("strokeWidthPt", 1.5)
    line_width = max(0.25, min(36.0, float(raw_lw)))
    alpha = max(0.05, min(1.0, float(spec.get("alpha", 1.0))))
    dash_array = spec.get("dashArray")
    rot_deg = float(spec.get("rotationDeg", 0.0)) % 360.0

    # Collect visual control points to compute bounding box and emit user-space path
    path_ops: list[tuple[list[Any], Operator]] = []
    pts_visual: list[tuple[float, float]] = []

    def u_pt(vx: float, vy: float) -> tuple[float, float]:
        pts_visual.append((vx, vy))
        return _visual_pt_to_user(geom, user_unit, vx, vy)

    if shape in ("rectangle", "rounded_rectangle", "circle", "ellipse"):
        bbox = spec.get("shapeBbox") or spec.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            x, y = float(spec.get("xPt", 72.0)), float(spec.get("yPt", 72.0))
            w, h = float(spec.get("widthPt", 120.0)), float(spec.get("heightPt", 80.0))
            l, t, r, b = x, y, x + w, y + h
        else:
            l, t, r, b = [float(v) for v in bbox]
        if l >= r or t >= b:
            raise NativeEditRefusal("INVALID_VECTOR_BOUNDS", "Shape must have positive width and height.")
        if shape == "rectangle":
            p0 = u_pt(l, t)
            p1 = u_pt(r, t)
            p2 = u_pt(r, b)
            p3 = u_pt(l, b)
            path_ops.append(([round(p0[0], 4), round(p0[1], 4)], Operator("m")))
            for px, py in (p1, p2, p3):
                path_ops.append(([round(px, 4), round(py, 4)], Operator("l")))
            path_ops.append(([], Operator("h")))
        elif shape == "rounded_rectangle":
            rad = min((r - l) * 0.45, (b - t) * 0.45, max(2.0, float(spec.get("cornerRadiusPt", 10.0))))
            k = rad * _BEZIER_K
            def mv(vx: float, vy: float) -> None:
                ux, uy = u_pt(vx, vy)
                path_ops.append(([round(ux, 4), round(uy, 4)], Operator("m")))
            def ln(vx: float, vy: float) -> None:
                ux, uy = u_pt(vx, vy)
                path_ops.append(([round(ux, 4), round(uy, 4)], Operator("l")))
            def cv(x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> None:
                u1 = u_pt(x1, y1); u2 = u_pt(x2, y2); u3 = u_pt(x3, y3)
                path_ops.append(([round(u1[0], 4), round(u1[1], 4), round(u2[0], 4), round(u2[1], 4), round(u3[0], 4), round(u3[1], 4)], Operator("c")))
            mv(l + rad, t)
            ln(r - rad, t); cv(r - rad + k, t, r, t + rad - k, r, t + rad)
            ln(r, b - rad); cv(r, b - rad + k, r - rad + k, b, r - rad, b)
            ln(l + rad, b); cv(l + rad - k, b, l, b - rad + k, l, b - rad)
            ln(l, t + rad); cv(l, t + rad - k, l + rad - k, t, l + rad, t)
            path_ops.append(([], Operator("h")))
        else:
            cx, cy = (l + r) / 2.0, (t + b) / 2.0
            rx, ry = (r - l) / 2.0, (b - t) / 2.0
            kx, ky = rx * _BEZIER_K, ry * _BEZIER_K
            start = u_pt(cx + rx, cy)
            path_ops.append(([round(start[0], 4), round(start[1], 4)], Operator("m")))
            arcs = [
                (cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry),
                (cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
                (cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry),
                (cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy),
            ]
            for a1, a2, a3, a4, a5, a6 in arcs:
                u1 = u_pt(a1, a2); u2 = u_pt(a3, a4); u3 = u_pt(a5, a6)
                path_ops.append(([round(u1[0], 4), round(u1[1], 4), round(u2[0], 4), round(u2[1], 4), round(u3[0], 4), round(u3[1], 4)], Operator("c")))
            path_ops.append(([], Operator("h")))
    elif shape == "line":
        x1, y1 = float(spec.get("x1Pt", 72.0)), float(spec.get("y1Pt", 72.0))
        x2, y2 = float(spec.get("x2Pt", 200.0)), float(spec.get("y2Pt", 72.0))
        u1, u2 = u_pt(x1, y1), u_pt(x2, y2)
        path_ops.append(([round(u1[0], 4), round(u1[1], 4)], Operator("m")))
        path_ops.append(([round(u2[0], 4), round(u2[1], 4)], Operator("l")))
        fill_rgb = None
    elif shape in ("polyline", "polygon"):
        raw_pts = spec.get("points") or []
        if len(raw_pts) < 2:
            raise NativeEditRefusal("INVALID_VECTOR_PATH", "Polyline/polygon needs at least 2 points.")
        p0 = u_pt(float(raw_pts[0][0]), float(raw_pts[0][1]))
        path_ops.append(([round(p0[0], 4), round(p0[1], 4)], Operator("m")))
        for px, py in raw_pts[1:]:
            up = u_pt(float(px), float(py))
            path_ops.append(([round(up[0], 4), round(up[1], 4)], Operator("l")))
        if shape == "polygon":
            path_ops.append(([], Operator("h")))
        else:
            fill_rgb = None
    else:  # custom path commands [["M", x, y], ["L", x, y], ["C", ...], ["Z"]]
        cmds = spec.get("commands") or []
        if not cmds:
            raise NativeEditRefusal("INVALID_VECTOR_PATH", "Custom path requires path commands.")
        for cmd in cmds:
            op = str(cmd[0]).upper()
            if op == "M" and len(cmd) == 3:
                up = u_pt(float(cmd[1]), float(cmd[2]))
                path_ops.append(([round(up[0], 4), round(up[1], 4)], Operator("m")))
            elif op == "L" and len(cmd) == 3:
                up = u_pt(float(cmd[1]), float(cmd[2]))
                path_ops.append(([round(up[0], 4), round(up[1], 4)], Operator("l")))
            elif op == "C" and len(cmd) == 7:
                u1 = u_pt(float(cmd[1]), float(cmd[2]))
                u2 = u_pt(float(cmd[3]), float(cmd[4]))
                u3 = u_pt(float(cmd[5]), float(cmd[6]))
                path_ops.append(([round(u1[0], 4), round(u1[1], 4), round(u2[0], 4), round(u2[1], 4), round(u3[0], 4), round(u3[1], 4)], Operator("c")))
            elif op == "Z":
                path_ops.append(([], Operator("h")))

    pad = line_width / 2.0 + 1.0
    raw_rect = Rect(
        min(p[0] for p in pts_visual) - pad,
        min(p[1] for p in pts_visual) - pad,
        max(p[0] for p in pts_visual) + pad,
        max(p[1] for p in pts_visual) + pad,
    )
    eff_rect = _rotated_rect([raw_rect.left, raw_rect.top, raw_rect.right, raw_rect.bottom], rot_deg)

    ops: list[tuple[list[Any], Operator]] = [
        ([Name("/LedgerPDFObj"), Dictionary(Id=String(object_id))], Operator("BDC")),
        ([], Operator("q")),
    ]
    gs_name = _ensure_alpha_extgstate(page_obj, alpha)
    if gs_name:
        ops.append(([Name("/" + gs_name)], Operator("gs")))
    if abs(rot_deg) > 0.01:
        cx, cy = raw_rect.center
        ux_c, uy_c = _visual_pt_to_user(geom, user_unit, cx, cy)
        rad = math.radians(-rot_deg)
        cv, sv = math.cos(rad), math.sin(rad)
        ops.append(([1, 0, 0, 1, round(ux_c, 4), round(uy_c, 4)], Operator("cm")))
        ops.append(([round(cv, 6), round(sv, 6), round(-sv, 6), round(cv, 6), 0, 0], Operator("cm")))
        ops.append(([1, 0, 0, 1, round(-ux_c, 4), round(-uy_c, 4)], Operator("cm")))

    if stroke_rgb is not None:
        ops.append(([round(float(c), 4) for c in stroke_rgb], Operator("RG")))
        ops.append(([round(line_width, 3)], Operator("w")))
    if fill_rgb is not None:
        ops.append(([round(float(c), 4) for c in fill_rgb], Operator("rg")))
    if isinstance(dash_array, list) and dash_array:
        ops.append(([Array([round(float(d), 2) for d in dash_array]), 0], Operator("d")))

    ops.extend(path_ops)
    paint = "B" if (stroke_rgb is not None and fill_rgb is not None) else "f" if fill_rgb is not None else "S"
    ops.append(([], Operator(paint)))
    ops.append(([], Operator("Q")))
    ops.append(([], Operator("EMC")))
    return eff_rect, ops


def insert_vector_bytes(
    src_bytes: bytes,
    page_index: int,
    spec: dict[str, Any],
    *,
    object_id: str | None = None,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Insert a vector shape or path onto a page into a new PDF copy."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        edit_objects = read_page_edit_objects(page_obj)
        if object_id is None:
            seed = f"vec:{page_index}:{sorted(edit_objects.keys())}:{spec.get('shape')}:{spec.get('bbox') or spec.get('points') or (spec.get('x1Pt'), spec.get('y1Pt'), spec.get('x2Pt'), spec.get('y2Pt'))}:{spec.get('commands')}"
            seq = 0
            object_id = f"vec_{sha256(f'{seed}:{seq}'.encode()).hexdigest()[:12]}"
            while object_id in edit_objects:
                seq += 1
                object_id = f"vec_{sha256(f'{seed}:{seq}'.encode()).hexdigest()[:12]}"

        ensure_own_resources(pdf, page_obj)
        eff_rect, ops = _vector_bbox_and_ops(page_obj, geom, user_unit, spec, object_id)
        _check_bounds_and_overlap(model, geom, page_obj, eff_rect, refuse_overlap=refuse_overlap)
        append_ops_to_page(pdf, page_obj, ops)

        entry = dict(spec)
        if "shapeBbox" not in entry:
            if isinstance(spec.get("bbox"), (list, tuple)) and len(spec["bbox"]) == 4:
                entry["shapeBbox"] = [float(v) for v in spec["bbox"]]
            elif all(k in spec for k in ("xPt", "yPt", "widthPt", "heightPt")):
                sx, sy, sw, sh = float(spec["xPt"]), float(spec["yPt"]), float(spec["widthPt"]), float(spec["heightPt"])
                entry["shapeBbox"] = [sx, sy, sx + sw, sy + sh]
        entry["id"] = object_id
        entry["kind"] = "vector"
        entry["bbox"] = eff_rect.to_list()
        edit_objects[object_id] = entry
        write_page_edit_objects(pdf, page_obj, edit_objects)

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, eff_rect, model.display_width_pt, model.display_height_pt, pad_pt=5.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Vector insert changed outside pixels.", {"pixelReport": pixel_report})

    return out_bytes, {
        "pageIndex": page_index,
        "objectId": object_id,
        "shape": spec.get("shape", "rectangle"),
        "bbox": eff_rect.to_list(),
        "pixelReport": pixel_report,
    }


def _move_spec_bbox(entry: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
    out = dict(entry)
    if "shapeBbox" in out and isinstance(out["shapeBbox"], list) and len(out["shapeBbox"]) == 4:
        sl, st, sr, sb = out["shapeBbox"]
        out["shapeBbox"] = [round(sl + dx, 3), round(st + dy, 3), round(sr + dx, 3), round(sb + dy, 3)]
    if "bbox" in out and isinstance(out["bbox"], list) and len(out["bbox"]) == 4:
        l, t, r, b = out["bbox"]
        out["bbox"] = [round(l + dx, 3), round(t + dy, 3), round(r + dx, 3), round(b + dy, 3)]
    if "xPt" in out:
        out["xPt"] = float(out["xPt"]) + dx
    if "yPt" in out:
        out["yPt"] = float(out["yPt"]) + dy
    if "x1Pt" in out:
        out["x1Pt"] = float(out["x1Pt"]) + dx
        out["y1Pt"] = float(out["y1Pt"]) + dy
        out["x2Pt"] = float(out["x2Pt"]) + dx
        out["y2Pt"] = float(out["y2Pt"]) + dy
    if "points" in out and isinstance(out["points"], list):
        out["points"] = [[float(px) + dx, float(py) + dy] for px, py in out["points"]]
    if "commands" in out and isinstance(out["commands"], list):
        moved_cmds = []
        for cmd in out["commands"]:
            if not isinstance(cmd, (list, tuple)) or not cmd:
                continue
            op = str(cmd[0]).upper()
            if op in ("M", "L", "T") and len(cmd) == 3:
                moved_cmds.append([cmd[0], float(cmd[1]) + dx, float(cmd[2]) + dy])
            elif op == "C" and len(cmd) == 7:
                moved_cmds.append([cmd[0], float(cmd[1]) + dx, float(cmd[2]) + dy, float(cmd[3]) + dx, float(cmd[4]) + dy, float(cmd[5]) + dx, float(cmd[6]) + dy])
            elif op == "Q" and len(cmd) == 5:
                moved_cmds.append([cmd[0], float(cmd[1]) + dx, float(cmd[2]) + dy, float(cmd[3]) + dx, float(cmd[4]) + dy])
            else:
                moved_cmds.append(list(cmd))
        out["commands"] = moved_cmds
    return out


def delete_object_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    *,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Delete an inserted or native image/vector/textbox occurrence safely."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        edit_objects = read_page_edit_objects(page_obj)
        entry = edit_objects.get(object_id)
        if entry:
            if entry.get("mcid") is not None:
                from .tagged_editor import delete_tagged_image_bytes, delete_tagged_textbox_bytes
                if entry.get("kind") == "textbox":
                    return delete_tagged_textbox_bytes(src_bytes, page_index, object_id, verify_pixels=verify_pixels)
                if entry.get("kind") == "image":
                    return delete_tagged_image_bytes(src_bytes, page_index, object_id, verify_pixels=verify_pixels)
            old_rect = _rotated_rect([float(v) for v in entry["bbox"]], float(entry.get("rotationDeg", 0.0)))
            if not strip_ledger_object_block(pdf, page_obj, object_id):
                raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", f"Content stream block for '{object_id}' could not be located.")
            del edit_objects[object_id]
            write_page_edit_objects(pdf, page_obj, edit_objects)
        else:
            im = next((x for x in model.images if x.id == object_id), None)
            if im is None or im.form_chain:
                raise NativeEditRefusal("OBJECT_NOT_FOUND", f"Editable object '{object_id}' not found on page.")
            old_rect = im.bbox_visual
            contents_obj = page_obj.get(Name("/Contents"))
            streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj)
            s = streams[im.stream_index]
            if is_stream_shared_across_pages(pdf, s):
                raise NativeEditRefusal("SHARED_CONTENT_STREAM_UNSUPPORTED", "Cannot delete an object from a content stream shared across pages.")
            ops = pikepdf.parse_content_stream(s)
            s.write(pikepdf.unparse_content_stream([op for idx, op in enumerate(ops) if idx != im.op_start]))
        buf = BytesIO()
        pdf.save(buf, deterministic_id=True)
        out_bytes = buf.getvalue()

    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, old_rect, model.display_width_pt, model.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Delete modified outside pixels.", {"pixelReport": pixel_report})
    return out_bytes, {
        "pageIndex": page_index,
        "deletedObjectId": object_id,
        "beforeRect": old_rect.to_list(),
        "pixelReport": pixel_report,
    }


def duplicate_object_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    *,
    dx_pt: float = 18.0,
    dy_pt: float = 18.0,
    refuse_overlap: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        edit_objects = read_page_edit_objects(page_obj)
        entry = edit_objects.get(object_id)
        if not entry:
            raise NativeEditRefusal("OBJECT_NOT_FOUND", f"Editable object '{object_id}' not found in page metadata.")

        kind = entry.get("kind")
        if kind == "textbox":
            from .textbox_editor import duplicate_text_box_bytes
            return duplicate_text_box_bytes(src_bytes, page_index, object_id, dx_pt=dx_pt, dy_pt=dy_pt, refuse_overlap=refuse_overlap)
        moved = _move_spec_bbox(entry, dx_pt, dy_pt)
        new_id = f"{object_id.split('_')[0]}_{sha256(f'{object_id}:dup:{len(edit_objects)}:{dx_pt}:{dy_pt}'.encode()).hexdigest()[:12]}"
        moved["id"] = new_id
        if kind == "vector":
            return insert_vector_bytes(src_bytes, page_index, moved, object_id=new_id, refuse_overlap=refuse_overlap)
        if kind == "image":
            new_rect = _rotated_rect(moved["bbox"], float(moved.get("rotationDeg", 0.0)))
            _check_bounds_and_overlap(model, geom, page_obj, new_rect, refuse_overlap=refuse_overlap)
            ensure_own_resources(pdf, page_obj)
            ops = _image_placement_ops(
                page_obj,
                geom,
                user_unit,
                moved["xobjectName"],
                moved["bbox"],
                object_id=new_id,
                crop=moved.get("crop"),
                rotation_deg=float(moved.get("rotationDeg", 0.0)),
                flip_h=bool(moved.get("flipH", False)),
                flip_v=bool(moved.get("flipV", False)),
                alpha=float(moved.get("alpha", 1.0)),
            )
            append_ops_to_page(pdf, page_obj, ops)
            edit_objects[new_id] = moved
            write_page_edit_objects(pdf, page_obj, edit_objects)
            buf = BytesIO()
            pdf.save(buf, deterministic_id=True)
            out_bytes = buf.getvalue()
            pixel_report = verify_edit_pixels(
                src_bytes, out_bytes, page_index, new_rect, model.display_width_pt, model.display_height_pt, pad_pt=5.0
            )
            return out_bytes, {"pageIndex": page_index, "objectId": new_id, "bbox": moved["bbox"], "pixelReport": pixel_report}
    raise NativeEditRefusal("UNSUPPORTED_OBJECT_KIND", f"Cannot duplicate object kind '{kind}'.")


def _apply_object_delta(
    src_bytes: bytes,
    page_index: int,
    deltas: dict[str, tuple[float, float]],
    *,
    refuse_overlap: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    cur = src_bytes
    updated: dict[str, list[float]] = {}
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        edit_objects = read_page_edit_objects(pdf.pages[page_index].obj)
    edited_rects: list[list[float]] = []
    for oid, (dx, dy) in deltas.items():
        if abs(dx) < 0.01 and abs(dy) < 0.01:
            updated[oid] = edit_objects[oid]["bbox"]
            continue
        entry = edit_objects.get(oid)
        if not entry:
            raise NativeEditRefusal("OBJECT_NOT_FOUND", f"Object '{oid}' not found.")
        before_box = _rotated_rect([float(v) for v in entry["bbox"]], float(entry.get("rotationDeg", 0.0))).to_list()
        edited_rects.append(before_box)
        kind = entry.get("kind")
        if kind == "textbox":
            l, t, r, b = entry["bbox"]
            cur, m = update_text_box_bytes(cur, page_index, oid, {"bbox": [l + dx, t + dy, r + dx, b + dy]}, refuse_overlap=refuse_overlap)
            updated[oid] = m["bbox"]
            edited_rects.append(list(m.get("afterRect") or m["bbox"]))
        elif kind == "image":
            cur, m = transform_image_bytes(cur, page_index, oid, {"dxPt": dx, "dyPt": dy}, refuse_overlap=refuse_overlap)
            updated[oid] = m["afterRect"]
            edited_rects.append(list(m["afterRect"]))
        elif kind == "vector":
            moved = _move_spec_bbox(entry, dx, dy)
            with pikepdf.open(BytesIO(cur)) as p2:
                po = p2.pages[page_index].obj
                eo = read_page_edit_objects(po)
                strip_ledger_object_block(p2, po, oid)
                del eo[oid]
                write_page_edit_objects(p2, po, eo)
                b2 = BytesIO()
                p2.save(b2, deterministic_id=True)
                mid = b2.getvalue()
            cur, m = insert_vector_bytes(mid, page_index, moved, object_id=oid, refuse_overlap=refuse_overlap, verify_pixels=False)
            updated[oid] = m["bbox"]
            edited_rects.append(list(m["bbox"]))
    return cur, {"pageIndex": page_index, "updated": updated, "editedRects": edited_rects}


def align_objects_bytes(
    src_bytes: bytes,
    page_index: int,
    object_ids: list[str],
    alignment: str,
) -> tuple[bytes, dict[str, Any]]:
    """Align 2+ selected editable objects (left, center, right, top, middle, bottom)."""
    unique_ids = list(dict.fromkeys(object_ids))
    if len(unique_ids) < 2:
        raise NativeEditRefusal("INSUFFICIENT_SELECTION", "Select at least 2 distinct objects to align.")
    if alignment not in ("left", "center", "right", "top", "middle", "bottom"):
        raise NativeEditRefusal("INVALID_ALIGNMENT", f"Unsupported alignment '{alignment}'.")
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        edit_objects = read_page_edit_objects(pdf.pages[page_index].obj)
    boxes = {}
    for oid in unique_ids:
        entry = edit_objects.get(oid)
        if not entry:
            raise NativeEditRefusal("OBJECT_NOT_FOUND", f"Object '{oid}' not found.")
        boxes[oid] = _rotated_rect([float(v) for v in entry["bbox"]], float(entry.get("rotationDeg", 0.0)))

    ref_left = min(r.left for r in boxes.values())
    ref_right = max(r.right for r in boxes.values())
    ref_top = min(r.top for r in boxes.values())
    ref_bottom = max(r.bottom for r in boxes.values())
    ref_cx = (ref_left + ref_right) / 2.0
    ref_cy = (ref_top + ref_bottom) / 2.0

    deltas: dict[str, tuple[float, float]] = {}
    for oid, r in boxes.items():
        if alignment == "left":
            deltas[oid] = (ref_left - r.left, 0.0)
        elif alignment == "right":
            deltas[oid] = (ref_right - r.right, 0.0)
        elif alignment == "center":
            deltas[oid] = (ref_cx - r.center[0], 0.0)
        elif alignment == "top":
            deltas[oid] = (0.0, ref_top - r.top)
        elif alignment == "bottom":
            deltas[oid] = (0.0, ref_bottom - r.bottom)
        elif alignment == "middle":
            deltas[oid] = (0.0, ref_cy - r.center[1])
    return _apply_object_delta(src_bytes, page_index, deltas, refuse_overlap=False)


def distribute_objects_bytes(
    src_bytes: bytes,
    page_index: int,
    object_ids: list[str],
    axis: str,
) -> tuple[bytes, dict[str, Any]]:
    """Evenly distribute 3+ selected editable objects horizontally or vertically."""
    unique_ids = list(dict.fromkeys(object_ids))
    if len(unique_ids) < 3:
        raise NativeEditRefusal("INSUFFICIENT_SELECTION", "Select at least 3 distinct objects to distribute.")
    if axis not in ("horizontal", "vertical"):
        raise NativeEditRefusal("INVALID_AXIS", "Distribute axis must be horizontal or vertical.")
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        edit_objects = read_page_edit_objects(pdf.pages[page_index].obj)
    items = []
    for oid in unique_ids:
        entry = edit_objects.get(oid)
        if not entry:
            raise NativeEditRefusal("OBJECT_NOT_FOUND", f"Object '{oid}' not found.")
        items.append((oid, _rotated_rect([float(v) for v in entry["bbox"]], float(entry.get("rotationDeg", 0.0)))))

    deltas: dict[str, tuple[float, float]] = {}
    if axis == "horizontal":
        items.sort(key=lambda x: x[1].left)
        total_w = sum(r.width for _, r in items)
        span = items[-1][1].right - items[0][1].left
        gap = (span - total_w) / (len(items) - 1)
        cursor = items[0][1].left
        for oid, r in items:
            deltas[oid] = (cursor - r.left, 0.0)
            cursor += r.width + gap
    else:
        items.sort(key=lambda x: x[1].top)
        total_h = sum(r.height for _, r in items)
        span = items[-1][1].bottom - items[0][1].top
        gap = (span - total_h) / (len(items) - 1)
        cursor = items[0][1].top
        for oid, r in items:
            deltas[oid] = (0.0, cursor - r.top)
            cursor += r.height + gap
    return _apply_object_delta(src_bytes, page_index, deltas, refuse_overlap=False)


def reorder_objects_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    action: str,
) -> tuple[bytes, dict[str, Any]]:
    """Change z-order stacking (bring_forward, send_backward, bring_to_front, send_to_back) for /LedgerPDFObj blocks."""
    if action not in ("bring_forward", "send_backward", "bring_to_front", "send_to_back"):
        raise NativeEditRefusal("INVALID_ZORDER_ACTION", f"Unsupported z-order action '{action}'.")
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        page_obj = pdf.pages[page_index].obj
        edit_objects = read_page_edit_objects(page_obj)
        contents_obj = page_obj.get(Name("/Contents"))
        if isinstance(contents_obj, Array) and contents_obj.is_indirect:
            contents_obj = Array(list(contents_obj))
            page_obj[Name("/Contents")] = contents_obj
        streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj or [])
        if not streams:
            raise NativeEditRefusal("OBJECT_NOT_FOUND", "Page has no content streams.")

        # EDR-21: Scan ALL content streams for top-level /LedgerPDFObj blocks so z-order works across separate inserts!
        all_blocks: list[tuple[int, str, int, int, list[Any]]] = []
        stream_ops_list: list[list[Any]] = []
        for s_idx, stream in enumerate(streams):
            ops = pikepdf.parse_content_stream(stream)
            stream_ops_list.append(ops)
            depth = 0
            cur_id: str | None = None
            cur_start = 0
            for idx, (args, operator) in enumerate(ops):
                oname = str(operator)
                if cur_id is None:
                    if oname == "BDC" and len(args) >= 2 and str(args[0]) == "/LedgerPDFObj" and isinstance(args[1], Dictionary):
                        cur_id = str(args[1].get(Name("/Id"), ""))
                        cur_start = idx
                        depth = 1
                else:
                    if oname in ("BDC", "BMC"):
                        depth += 1
                    elif oname == "EMC":
                        depth -= 1
                        if depth == 0:
                            all_blocks.append((s_idx, cur_id, cur_start, idx + 1, ops[cur_start : idx + 1]))
                            cur_id = None

        pos = next((i for i, b in enumerate(all_blocks) if b[1] == object_id), None)
        if pos is None:
            raise NativeEditRefusal("OBJECT_NOT_FOUND", f"Editable object '{object_id}' not found on page.")

        order = [b[1] for b in all_blocks]
        new_pos = pos
        if action == "bring_forward" and pos < len(order) - 1:
            order[pos], order[pos + 1] = order[pos + 1], order[pos]
            new_pos = pos + 1
        elif action == "send_backward" and pos > 0:
            order[pos], order[pos - 1] = order[pos - 1], order[pos]
            new_pos = pos - 1
        elif action == "bring_to_front":
            order.append(order.pop(pos))
            new_pos = len(order) - 1
        elif action == "send_to_back":
            order.insert(0, order.pop(pos))
            new_pos = 0

        block_slices = {b[1]: b[4] for b in all_blocks}
        by_stream: dict[int, list[tuple[int, int, int]]] = {}
        for slot_idx, (s_idx, _bid, b_start, b_end, _ops) in enumerate(all_blocks):
            by_stream.setdefault(s_idx, []).append((slot_idx, b_start, b_end))

        for s_idx, slots in by_stream.items():
            stream = streams[s_idx]
            if is_stream_shared_across_pages(pdf, stream):
                cloned = pdf.make_stream(stream.read_bytes())
                streams[s_idx] = cloned
                if isinstance(contents_obj, Array):
                    contents_obj[s_idx] = cloned
                else:
                    page_obj[Name("/Contents")] = cloned
                stream = cloned
            ops = stream_ops_list[s_idx]
            out_ops: list[Any] = []
            cursor = 0
            for slot_idx, b_start, b_end in slots:
                if cursor < b_start:
                    out_ops.extend(ops[cursor:b_start])
                out_ops.extend(block_slices[order[slot_idx]])
                cursor = b_end
            if cursor < len(ops):
                out_ops.extend(ops[cursor:])
            stream.write(pikepdf.unparse_content_stream(out_ops))

        target_entry = edit_objects.get(object_id)
        t_rect = _rotated_rect([float(v) for v in target_entry["bbox"]], float(target_entry.get("rotationDeg", 0.0))).to_list() if target_entry and "bbox" in target_entry else None
        buf = BytesIO()
        pdf.save(buf, deterministic_id=True)
        res_meta: dict[str, Any] = {"pageIndex": page_index, "objectId": object_id, "order": order, "newIndex": new_pos}
        if t_rect is not None:
            res_meta["beforeRect"] = t_rect
            res_meta["afterRect"] = t_rect
        return buf.getvalue(), res_meta
