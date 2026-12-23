"""Editable PDF text boxes with rich typography, lists, tabs, rotation, and round-trip persistence."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import math
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String

from ..accessibility_inspection import _marked_state
from ..geometry import PageGeom
from .content_parser import inspect_page, resolve_page_geometry
from .fonts import (
    FontResolutionPlan,
    embed_type0_truetype,
    get_bundled_font_face,
)
from .layout import collect_page_obstacles
from .models import NativeEditRefusal, PageModel, Rect
from .paragraph_editor import (
    _ensure_alpha_extgstate,
    _rotation_basis,
    _visual_pt_to_user,
    verify_edit_pixels,
)

SUPPORTED_TEXTBOX_FAMILIES = ("Liberation Sans", "Bitstream Vera Sans")


def read_page_edit_objects(page_obj: Dictionary) -> dict[str, dict[str, Any]]:
    raw_stream = page_obj.get(Name("/WPT_EditObjects"))
    if not isinstance(raw_stream, Stream):
        return {}
    try:
        parsed = json.loads(raw_stream.read_bytes().decode("utf-8"))
        if isinstance(parsed, dict):
            return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def write_page_edit_objects(pdf: pikepdf.Pdf, page_obj: Dictionary, objects: dict[str, dict[str, Any]]) -> None:
    if not objects:
        if Name("/WPT_EditObjects") in page_obj:
            del page_obj[Name("/WPT_EditObjects")]
        if Name("/WPT_EditObjectsDigest") in page_obj:
            del page_obj[Name("/WPT_EditObjectsDigest")]
        return
    payload = json.dumps(objects, separators=(",", ":"), sort_keys=True).encode("utf-8")
    page_obj[Name("/WPT_EditObjects")] = pdf.make_indirect(Stream(pdf, payload))
    if Name("/WPT_EditObjectsDigest") in page_obj:
        page_obj[Name("/WPT_EditObjectsDigest")] = String(sha256(payload).hexdigest())


def resolve_inherited_resources(page_obj: Dictionary) -> Dictionary | None:
    """Walk /Parent chain to find effective /Resources without mutating the page."""
    cur: Any = page_obj
    seen: set[tuple[int, int]] = set()
    while isinstance(cur, Dictionary):
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        res = cur.get(Name("/Resources"))
        if isinstance(res, Dictionary):
            return res
        cur = cur.get(Name("/Parent"))
    return None


def _clone_dict(src: Dictionary) -> Dictionary:
    """Shallow-copy a pikepdf Dictionary into a new unshared direct Dictionary."""
    cloned = Dictionary()
    for k, v in src.items():
        cloned[k] = v
    return cloned


def ensure_own_resources(pdf: pikepdf.Pdf, page_obj: Dictionary) -> Dictionary:
    """Clone nearest effective /Resources and nested resource tables onto page_obj before mutation."""
    effective = resolve_inherited_resources(page_obj)
    own = Dictionary()
    if isinstance(effective, Dictionary):
        for k, v in effective.items():
            if isinstance(v, Dictionary) and not isinstance(v, Stream):
                own[k] = _clone_dict(v)
            elif isinstance(v, Array):
                own[k] = Array(list(v))
            else:
                own[k] = v
    page_obj[Name("/Resources")] = own
    return own


def is_stream_shared_across_pages(pdf: pikepdf.Pdf, target_stream: Stream) -> bool:
    tog = target_stream.objgen
    if tog == (0, 0):
        return False
    refs = 0
    for pg in pdf.pages:
        c = pg.obj.get(Name("/Contents"))
        if isinstance(c, Stream) and c.objgen == tog:
            refs += 1
        elif isinstance(c, Array) and any(isinstance(s, Stream) and s.objgen == tog for s in c):
            refs += 1
        if refs > 1:
            return True
    return False


def strip_ledger_object_block(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    object_id: str,
    append_ops: list[tuple[list[Any], Operator]] | None = None,
    *,
    mcid: int | None = None,
    replacement_ops: list[tuple[list[Any], Operator]] | None = None,
) -> bool:
    """Remove or replace a /LedgerPDFObj or /LedgerPDFId marked block from page /Contents."""
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        streams: list[Stream] = []
    elif isinstance(contents_obj, Array):
        streams = [s for s in contents_obj if isinstance(s, Stream)]
    elif isinstance(contents_obj, Stream):
        streams = [contents_obj]
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Invalid page /Contents.")

    removed = False
    for stream in streams:
        ops = pikepdf.parse_content_stream(stream)
        new_ops: list[tuple[list[Any], Operator]] = []
        skip_depth = 0
        matched_in_stream = False
        for args, operator in ops:
            oname = str(operator)
            if skip_depth > 0:
                if oname in ("BDC", "BMC"):
                    skip_depth += 1
                elif oname == "EMC":
                    skip_depth -= 1
                    if skip_depth == 0 and replacement_ops is not None:
                        new_ops.extend(replacement_ops)
                continue
            if oname == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                props = args[1]
                is_obj = str(args[0]) == "/LedgerPDFObj" and str(props.get(Name("/Id"), "")) == object_id
                is_tagged_obj = Name("/LedgerPDFId") in props and str(props.get(Name("/LedgerPDFId"), "")) == object_id
                is_mcid_fallback = False
                if mcid is not None and Name("/MCID") in props and Name("/LedgerPDFId") not in props:
                    try:
                        is_mcid_fallback = int(props[Name("/MCID")]) == mcid
                    except (TypeError, ValueError):
                        is_mcid_fallback = False
                if is_obj or is_tagged_obj or is_mcid_fallback:
                    skip_depth = 1
                    removed = True
                    matched_in_stream = True
                    continue
            new_ops.append((args, operator))
        if matched_in_stream:
            if is_stream_shared_across_pages(pdf, stream):
                raise NativeEditRefusal(
                    "SHARED_CONTENT_STREAM_UNSUPPORTED",
                    "Cannot mutate a content stream shared across multiple pages.",
                )
            if append_ops and replacement_ops is None:
                new_ops.extend(append_ops)
                append_ops = None
            stream.write(pikepdf.unparse_content_stream(new_ops))
            break

    if append_ops and replacement_ops is None and removed:
        append_ops_to_page(pdf, page_obj, append_ops)
    return removed


_STATE_MUTATING_OPS = frozenset(
    {
        "cm",
        "W",
        "W*",
        "gs",
        "g",
        "G",
        "rg",
        "RG",
        "k",
        "K",
        "cs",
        "CS",
        "sc",
        "SC",
        "scn",
        "SCN",
        "Tr",
        "Tz",
        "Tc",
        "Tw",
        "Ts",
        "Tf",
        "TL",
        "w",
        "J",
        "j",
        "M",
        "d",
        "ri",
        "i",
    }
)


def append_ops_to_page(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    ops_to_add: list[tuple[list[Any], Operator]],
) -> None:
    """Append operators in a fresh stream, isolating any dirty/unbalanced prior graphics state in q/Q."""
    new_stream = pdf.make_stream(pikepdf.unparse_content_stream(ops_to_add))
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        page_obj[Name("/Contents")] = new_stream
        return
    if isinstance(contents_obj, Stream):
        existing_streams: list[Any] = [contents_obj]
    elif isinstance(contents_obj, Array):
        existing_streams = list(contents_obj)
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Invalid page /Contents.")

    leading_q = 0
    trailing_q = 0
    needs_et = False
    try:
        raw_ops = pikepdf.parse_content_stream(page_obj)
        depth = 0
        min_depth = 0
        in_text = False
        dirty_at_zero = False
        for _args, op in raw_ops:
            oname = str(op)
            if oname == "q":
                depth += 1
            elif oname == "Q":
                depth -= 1
                if depth < min_depth:
                    min_depth = depth
            elif oname == "BT":
                in_text = True
            elif oname == "ET":
                in_text = False
            elif depth <= 0 and oname in _STATE_MUTATING_OPS:
                dirty_at_zero = True
        if dirty_at_zero or depth != 0 or min_depth < 0 or in_text:
            extra_q = max(0, -min_depth)
            leading_q = 1 + extra_q
            trailing_q = max(1, leading_q + depth)
            needs_et = in_text
    except Exception:
        leading_q = 1
        trailing_q = 1
        needs_et = False

    arr = Array()
    if leading_q > 0:
        arr.append(pdf.make_stream(b"q\n" * leading_q))
    for s in existing_streams:
        arr.append(s)
    if trailing_q > 0 or needs_et:
        close_bytes = (b"ET\n" if needs_et else b"") + (b"Q\n" * trailing_q)
        arr.append(pdf.make_stream(close_bytes))
    arr.append(new_stream)
    page_obj[Name("/Contents")] = arr


def _finite_float(val: Any, code: str, label: str) -> float:
    try:
        out = float(val)
    except (TypeError, ValueError) as exc:
        raise NativeEditRefusal(code, f"Invalid numeric value for {label}.") from exc
    if not math.isfinite(out):
        raise NativeEditRefusal(code, f"Non-finite numeric value for {label}.")
    return out


def merge_textbox_patch(existing: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Merge a textbox update patch while inheriting omitted coordinate dimensions from existing['bbox']."""
    merged_spec = {**existing, **patch}
    coord_keys = ("xPt", "yPt", "widthPt", "heightPt")
    has_coord_patch = any(k in patch for k in coord_keys)
    if "bbox" in patch:
        if patch["bbox"] is None:
            if not has_coord_patch:
                raise NativeEditRefusal("INVALID_BOX_DIMENSIONS", "bbox cannot be null without replacement coordinates.")
            merged_spec.pop("bbox", None)
        else:
            for k in coord_keys:
                merged_spec.pop(k, None)
            return merged_spec
    if has_coord_patch:
        raw_existing_box = existing.get("bbox")
        if not isinstance(raw_existing_box, (list, tuple)) or len(raw_existing_box) != 4:
            raise NativeEditRefusal("INVALID_BOX_DIMENSIONS", "Existing text box is missing a valid bbox.")
        old_l, old_t, old_r, old_b = [float(v) for v in raw_existing_box]
        x = _finite_float(patch["xPt"], "INVALID_BOX_DIMENSIONS", "xPt") if "xPt" in patch else old_l
        y = _finite_float(patch["yPt"], "INVALID_BOX_DIMENSIONS", "yPt") if "yPt" in patch else old_t
        w = _finite_float(patch["widthPt"], "INVALID_BOX_DIMENSIONS", "widthPt") if "widthPt" in patch else (old_r - old_l)
        h = _finite_float(patch["heightPt"], "INVALID_BOX_DIMENSIONS", "heightPt") if "heightPt" in patch else (old_b - old_t)
        merged_spec.pop("bbox", None)
        merged_spec["xPt"] = x
        merged_spec["yPt"] = y
        merged_spec["widthPt"] = w
        merged_spec["heightPt"] = h
    return merged_spec


def _validate_textbox_spec(spec: dict[str, Any], display_w: float, display_h: float) -> dict[str, Any]:
    text = str(spec.get("text", ""))
    if not text.strip():
        raise NativeEditRefusal("EMPTY_TEXTBOX", "Text box cannot be empty.")
    family = str(spec.get("fontFamily") or "Liberation Sans")
    if family not in SUPPORTED_TEXTBOX_FAMILIES:
        raise NativeEditRefusal("UNSUPPORTED_FONT_FAMILY", f"Choose a supported font family: {', '.join(SUPPORTED_TEXTBOX_FAMILIES)}.")
    font_size = _finite_float(spec.get("fontSizePt", 11.0), "INVALID_FONT_SIZE", "fontSizePt")
    if not 4.0 <= font_size <= 288.0:
        raise NativeEditRefusal("INVALID_FONT_SIZE", "Font size must be between 4 and 288 pt.")
    bold = bool(spec.get("bold", False))
    italic = bool(spec.get("italic", False))
    underline = bool(spec.get("underline", False))
    strikethrough = bool(spec.get("strikethrough", False))
    color_raw = spec.get("colorRgb", [0.0, 0.0, 0.0])
    if not isinstance(color_raw, (list, tuple)) or len(color_raw) != 3:
        raise NativeEditRefusal("INVALID_COLOR", "colorRgb must be a 3-element [r, g, b] list.")
    color_rgb = tuple(max(0.0, min(1.0, _finite_float(c, "INVALID_COLOR", "colorRgb"))) for c in color_raw)
    alpha = max(0.05, min(1.0, _finite_float(spec.get("alpha", 1.0), "INVALID_COLOR", "alpha")))
    alignment = str(spec.get("alignment") or "left")
    if alignment not in ("left", "center", "right", "justify"):
        raise NativeEditRefusal("INVALID_ALIGNMENT", "Alignment must be left, center, right, or justify.")
    line_spacing = max(0.8, min(3.0, _finite_float(spec.get("lineSpacing", 1.25), "INVALID_FONT_SIZE", "lineSpacing")))
    para_spacing = max(0.0, min(72.0, _finite_float(spec.get("paragraphSpacingPt", 4.0), "INVALID_FONT_SIZE", "paragraphSpacingPt")))
    list_style = str(spec.get("listStyle") or "none")
    if list_style not in ("none", "bullet", "numbered"):
        raise NativeEditRefusal("INVALID_LIST_STYLE", "listStyle must be none, bullet, or numbered.")
    indent_pt = max(0.0, min(180.0, _finite_float(spec.get("indentPt", 0.0), "INVALID_BOX_DIMENSIONS", "indentPt")))
    raw_tabs = spec.get("tabStopsPt", [])
    if not isinstance(raw_tabs, (list, tuple)):
        raise NativeEditRefusal("INVALID_BOX_DIMENSIONS", "tabStopsPt must be a list of numbers.")
    tab_stops = [t for t in (_finite_float(x, "INVALID_BOX_DIMENSIONS", "tabStopsPt") for x in raw_tabs) if t > 0]
    tab_stops.sort()
    rotation_deg = _finite_float(spec.get("rotationDeg", 0.0), "INVALID_BOX_DIMENSIONS", "rotationDeg") % 360.0

    if "bbox" in spec and spec["bbox"] is not None:
        raw_box = spec["bbox"]
        if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
            raise NativeEditRefusal("INVALID_BOX_DIMENSIONS", "bbox must have 4 coordinates.")
        left, top, right, bottom = [_finite_float(v, "INVALID_BOX_DIMENSIONS", "bbox") for v in raw_box]
    else:
        left = _finite_float(spec.get("xPt", 72.0), "INVALID_BOX_DIMENSIONS", "xPt")
        top = _finite_float(spec.get("yPt", 72.0), "INVALID_BOX_DIMENSIONS", "yPt")
        width = _finite_float(spec.get("widthPt", 220.0), "INVALID_BOX_DIMENSIONS", "widthPt")
        height = _finite_float(spec.get("heightPt", max(36.0, font_size * line_spacing * 2.5)), "INVALID_BOX_DIMENSIONS", "heightPt")
        right = left + width
        bottom = top + height

    if left >= right or top >= bottom:
        raise NativeEditRefusal("INVALID_BOX_DIMENSIONS", "Text box must have positive width and height.")
    eff_rect = _rotated_bbox([left, top, right, bottom], rotation_deg)
    if eff_rect.left < 2.0 or eff_rect.top < 2.0 or eff_rect.right > display_w - 2.0 or eff_rect.bottom > display_h - 2.0:
        raise NativeEditRefusal("OUT_OF_PAGE_BOUNDS", "Text box must fit inside the visible page CropBox.")

    return {
        "text": text,
        "fontFamily": family,
        "fontSizePt": font_size,
        "bold": bold,
        "italic": italic,
        "underline": underline,
        "strikethrough": strikethrough,
        "colorRgb": list(color_rgb),
        "alpha": alpha,
        "alignment": alignment,
        "lineSpacing": line_spacing,
        "paragraphSpacingPt": para_spacing,
        "listStyle": list_style,
        "indentPt": indent_pt,
        "tabStopsPt": tab_stops,
        "rotationDeg": rotation_deg,
        "bbox": [round(left, 3), round(top, 3), round(right, 3), round(bottom, 3)],
    }


def _next_font_res(pdf: pikepdf.Pdf, page_obj: Dictionary, prefix: str = "FTB") -> str:
    resources = ensure_own_resources(pdf, page_obj)
    ftable = resources.get(Name("/Font"))
    if not isinstance(ftable, Dictionary):
        ftable = Dictionary()
        resources[Name("/Font")] = ftable
    idx = 1
    while Name(f"/{prefix}{idx}") in ftable:
        idx += 1
    return f"{prefix}{idx}"


def _wrap_textbox_lines(
    norm_spec: dict[str, Any],
    plan: FontResolutionPlan,
) -> list[dict[str, Any]]:
    """Wrap text box paragraphs respecting list prefixes, indents, tab stops, and alignment."""
    left, top, right, bottom = norm_spec["bbox"]
    fs = norm_spec["fontSizePt"]
    leading = fs * norm_spec["lineSpacing"]
    para_gap = norm_spec["paragraphSpacingPt"]
    indent = norm_spec["indentPt"]
    list_style = norm_spec["listStyle"]
    tab_stops: list[float] = norm_spec["tabStopsPt"]
    alignment = norm_spec["alignment"]

    box_w = right - left
    raw_paras = norm_spec["text"].splitlines() or [norm_spec["text"]]

    lines_out: list[dict[str, Any]] = []
    cur_y = top + fs * 0.85

    for p_idx, raw_p in enumerate(raw_paras):
        prefix = ""
        if list_style == "bullet":
            prefix = "\u2022 "
        elif list_style == "numbered":
            prefix = f"{p_idx + 1}. "
        full_p = prefix + raw_p
        avail = max(12.0, box_w - indent)

        # Handle explicit tab stops per line if tabs exist
        if "\t" in full_p:
            segments_tabs = full_p.split("\t")
            rendered_segs: list[tuple[float, str]] = []
            x_cursor = indent
            for t_i, seg_txt in enumerate(segments_tabs):
                if t_i > 0:
                    nxt_stop = next((ts for ts in tab_stops if ts > x_cursor + 2.0), None)
                    if nxt_stop is None:
                        step = 36.0
                        nxt_stop = (math.floor(x_cursor / step) + 1) * step
                    if nxt_stop >= box_w - 4.0:
                        raise NativeEditRefusal(
                            "TEXTBOX_OVERFLOW",
                            "Tab stop exceeds text box width. Enlarge the text box or adjust tab stops.",
                        )
                    x_cursor = nxt_stop
                seg_w = plan.measure_width(seg_txt, fs)
                if x_cursor + seg_w > box_w + 0.5:
                    raise NativeEditRefusal(
                        "TEXTBOX_OVERFLOW",
                        "Tabbed text overflows the text box width. Enlarge the text box or reduce font size.",
                    )
                rendered_segs.append((x_cursor, seg_txt))
                x_cursor += seg_w
            lines_out.append({
                "segments": [(left + sx, txt) for sx, txt in rendered_segs],
                "y": cur_y,
                "width": max(0.0, x_cursor - indent),
                "justifyExtra": 0.0,
            })
            cur_y += leading + para_gap
            continue

        words = full_p.split(" ")
        wrapped_strings: list[str] = []
        cur_words: list[str] = []
        for w in words:
            cand = " ".join(cur_words + [w]) if cur_words else w
            if cur_words and plan.measure_width(cand, fs) > avail + 0.01:
                wrapped_strings.append(" ".join(cur_words))
                cur_words = [w]
            else:
                cur_words.append(w)
        if cur_words or not wrapped_strings:
            wrapped_strings.append(" ".join(cur_words))

        for l_idx, l_str in enumerate(wrapped_strings):
            w_pt = plan.measure_width(l_str, fs)
            is_last = l_idx == len(wrapped_strings) - 1
            j_extra = 0.0
            if alignment == "right":
                lx = right - w_pt
            elif alignment == "center":
                lx = left + indent + (avail - w_pt) / 2.0
            elif alignment == "justify" and not is_last and " " in l_str and avail > w_pt:
                spaces = l_str.count(" ")
                j_extra = (avail - w_pt) / spaces
                lx = left + indent
            else:
                lx = left + indent
            lines_out.append({
                "segments": [(lx, l_str)],
                "y": cur_y,
                "width": w_pt + j_extra * l_str.count(" "),
                "justifyExtra": j_extra,
            })
            cur_y += leading
        if p_idx < len(raw_paras) - 1:
            cur_y += para_gap

    # Check vertical overflow inside the requested box height
    if lines_out and lines_out[-1]["y"] + fs * 0.25 > bottom + 1.0:
        raise NativeEditRefusal(
            "TEXTBOX_OVERFLOW",
            "Text overflows the text box height. Enlarge the text box or reduce font size.",
            {"requiredBottomPt": round(lines_out[-1]["y"] + fs * 0.25, 2), "boxBottomPt": bottom},
        )
    return lines_out


def _build_textbox_ops(
    page_obj: Dictionary,
    geom: PageGeom,
    user_unit: float,
    norm_spec: dict[str, Any],
    plan: FontResolutionPlan,
    wrapped_lines: list[dict[str, Any]],
    object_id: str,
    *,
    mcid: int | None = None,
    mcid_tag: str = "P",
) -> list[tuple[list[Any], Operator]]:
    ops: list[tuple[list[Any], Operator]] = []
    if mcid is not None:
        ops.append(([Name("/" + mcid_tag), Dictionary(MCID=mcid, LedgerPDFId=String(object_id))], Operator("BDC")))
    else:
        ops.append(([Name("/LedgerPDFObj"), Dictionary(Id=String(object_id))], Operator("BDC")))

    ops.append(([], Operator("q")))
    rot_deg = norm_spec["rotationDeg"]
    left, top, right, bottom = norm_spec["bbox"]
    cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
    if abs(rot_deg) > 0.01:
        ux_c, uy_c = _visual_pt_to_user(geom, user_unit, cx, cy)
        rad = math.radians(-rot_deg)
        c_v, s_v = math.cos(rad), math.sin(rad)
        # Rotate around (ux_c, uy_c) in user space
        ops.append(([1, 0, 0, 1, round(ux_c, 4), round(uy_c, 4)], Operator("cm")))
        ops.append(([round(c_v, 6), round(s_v, 6), round(-s_v, 6), round(c_v, 6), 0, 0], Operator("cm")))
        ops.append(([1, 0, 0, 1, round(-ux_c, 4), round(-uy_c, 4)], Operator("cm")))

    gs_name = _ensure_alpha_extgstate(page_obj, norm_spec["alpha"])
    if gs_name:
        ops.append(([Name("/" + gs_name)], Operator("gs")))

    r, g, b = [round(c, 4) for c in norm_spec["colorRgb"]]
    fs = norm_spec["fontSizePt"]
    basis = _rotation_basis(geom.rotate)

    ops.append(([], Operator("BT")))
    # Reset inherited text state explicitly (EDR-10) so prior Tr/Tz/Tc/Tw/Ts cannot corrupt inserted text.
    ops.append(([0], Operator("Tr")))
    ops.append(([100], Operator("Tz")))
    ops.append(([0], Operator("Tc")))
    ops.append(([0], Operator("Tw")))
    ops.append(([0], Operator("Ts")))
    # Layout is in visual points; /UserUnit scales user space, so physical sizes divide by it.
    ops.append(([Name("/" + plan.font_resource), round(fs / user_unit, 3)], Operator("Tf")))
    ops.append(([r, g, b], Operator("rg")))

    for ln in wrapped_lines:
        j_extra = ln["justifyExtra"]
        for sx, seg_txt in ln["segments"]:
            if not seg_txt:
                continue
            ux, uy = _visual_pt_to_user(geom, user_unit, sx, ln["y"])
            ops.append(([basis[0], basis[1], basis[2], basis[3], round(ux, 4), round(uy, 4)], Operator("Tm")))
            if j_extra > 0.001 and " " in seg_txt:
                adj = round(-j_extra * 1000.0 / fs, 2)
                arr: list[Any] = []
                parts = seg_txt.split(" ")
                for idx, chunk in enumerate(parts):
                    if idx < len(parts) - 1:
                        arr.append(String(plan.encode_text(chunk + " ")))
                        arr.append(adj)
                    elif chunk:
                        arr.append(String(plan.encode_text(chunk)))
                ops.append(([Array(arr)], Operator("TJ")))
            else:
                ops.append(([String(plan.encode_text(seg_txt))], Operator("Tj")))
    ops.append(([], Operator("ET")))

    # Underline / Strikethrough vector strokes
    if norm_spec["underline"] or norm_spec["strikethrough"]:
        ops.append(([r, g, b], Operator("RG")))
        ops.append(([round(max(0.5, fs * 0.065) / user_unit, 3)], Operator("w")))
        for ln in wrapped_lines:
            sx = ln["segments"][0][0]
            w_pt = ln["width"]
            if w_pt <= 0:
                continue
            if norm_spec["underline"]:
                uy_v = ln["y"] + fs * 0.14
                x0, y0 = _visual_pt_to_user(geom, user_unit, sx, uy_v)
                x1, y1 = _visual_pt_to_user(geom, user_unit, sx + w_pt, uy_v)
                ops.append(([round(x0, 4), round(y0, 4)], Operator("m")))
                ops.append(([round(x1, 4), round(y1, 4)], Operator("l")))
                ops.append(([], Operator("S")))
            if norm_spec["strikethrough"]:
                sy_v = ln["y"] - fs * 0.28
                x0, y0 = _visual_pt_to_user(geom, user_unit, sx, sy_v)
                x1, y1 = _visual_pt_to_user(geom, user_unit, sx + w_pt, sy_v)
                ops.append(([round(x0, 4), round(y0, 4)], Operator("m")))
                ops.append(([round(x1, 4), round(y1, 4)], Operator("l")))
                ops.append(([], Operator("S")))

    ops.append(([], Operator("Q")))
    ops.append(([], Operator("EMC")))
    return ops


def _rotated_bbox(bbox: list[float], rotation_deg: float) -> Rect:
    left, top, right, bottom = bbox
    if abs(rotation_deg % 360.0) < 0.01:
        return Rect(left, top, right, bottom)
    cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
    rad = math.radians(rotation_deg)
    c, s = math.cos(rad), math.sin(rad)
    pts = []
    for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
        dx, dy = x - cx, y - cy
        pts.append((cx + dx * c - dy * s, cy + dx * s + dy * c))
    return Rect(min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def insert_text_box_bytes(
    src_bytes: bytes,
    page_index: int,
    spec: dict[str, Any],
    *,
    object_id: str | None = None,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
    target_mcid: int | None = None,
    target_mcid_tag: str = "P",
) -> tuple[bytes, dict[str, Any]]:
    """Insert a new editable text box with genuine embedded font and ToUnicode."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        if target_mcid is None and _marked_state(pdf.Root) == "marked":
            raise NativeEditRefusal(
                "TAGGED_UNMARKED_INSERT_FORBIDDEN",
                "Cannot insert an unmarked text box into a tagged PDF; use tagged textbox insertion.",
            )
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        norm = _validate_textbox_spec(spec, model.display_width_pt, model.display_height_pt)

        eff_rect = _rotated_bbox(norm["bbox"], norm["rotationDeg"])
        if refuse_overlap:
            obstacles = collect_page_obstacles(model, geom, page_obj, set())
            collisions = [
                {"id": oid, "kind": okind, "bbox": orect.to_list()}
                for oid, okind, orect in obstacles
                if eff_rect.intersects(orect, margin=1.5)
            ]
            if collisions:
                raise NativeEditRefusal(
                    "OBJECT_OVERLAP_REFUSED",
                    "Text box overlaps existing page content or annotations.",
                    {"collidingObjects": collisions[:10]},
                )

        face = get_bundled_font_face(norm["fontFamily"], bold=norm["bold"], italic=norm["italic"])
        chars = set(norm["text"])
        if norm["listStyle"] == "bullet":
            chars.add("\u2022")
        elif norm["listStyle"] == "numbered":
            chars.update("0123456789.")
        chars.add(" ")
        chars.discard("\n")
        chars.discard("\r")
        chars.discard("\t")

        type0, char_to_gid, widths_1000 = embed_type0_truetype(pdf, face, chars)
        font_res = _next_font_res(pdf, page_obj, "FTB")
        page_obj[Name("/Resources")][Name("/Font")][Name("/" + font_res)] = type0
        plan = FontResolutionPlan(
            tier="exact-preservation",
            font_resource=font_res,
            base_font=str(type0.get(Name("/BaseFont"))).lstrip("/"),
            is_cid=True,
            char_to_code=char_to_gid,
            widths_1000=widths_1000,
            missing_width=widths_1000.get(0, 500.0),
            code_lengths=(2,),
        )

        wrapped = _wrap_textbox_lines(norm, plan)
        edit_objects = read_page_edit_objects(page_obj)
        if object_id is None:
            seed_json = json.dumps(
                {
                    "page": page_index,
                    "keys": sorted(edit_objects.keys()),
                    "streams": model.streams_count,
                    "bbox": norm["bbox"],
                    "text": norm["text"],
                },
                sort_keys=True,
                ensure_ascii=False,
            )
            seq = 0
            object_id = f"tb_{sha256(f'{seed_json}:{seq}'.encode('utf-8')).hexdigest()[:12]}"
            while object_id in edit_objects:
                seq += 1
                object_id = f"tb_{sha256(f'{seed_json}:{seq}'.encode('utf-8')).hexdigest()[:12]}"

        ops = _build_textbox_ops(
            page_obj,
            geom,
            user_unit,
            norm,
            plan,
            wrapped,
            object_id,
            mcid=target_mcid,
            mcid_tag=target_mcid_tag,
        )
        append_ops_to_page(pdf, page_obj, ops)

        meta_entry = {**norm, "id": object_id, "kind": "textbox"}
        if target_mcid is not None:
            meta_entry["mcid"] = target_mcid
            meta_entry["role"] = target_mcid_tag
        edit_objects[object_id] = meta_entry
        write_page_edit_objects(pdf, page_obj, edit_objects)

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    pixel_report = None
    if verify_pixels:
        from .verifier import verify_edit_result, verify_text_present_dual_readers

        require_ink = [eff_rect] if min(norm["colorRgb"]) <= 0.95 else None
        verify_edit_result(
            src_bytes,
            out_bytes,
            page_index,
            model.display_width_pt,
            model.display_height_pt,
            expected_text=None,
            require_ink_rects=require_ink,
            check_other_pages=True,
        )
        for raw_line in norm["text"].splitlines():
            if raw_line.strip():
                verify_text_present_dual_readers(out_bytes, page_index, raw_line)
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, eff_rect, model.display_width_pt, model.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Text box modified pixels outside its bounds.", {"pixelReport": pixel_report})

    return out_bytes, {
        "pageIndex": page_index,
        "objectId": object_id,
        "bbox": norm["bbox"],
        "effectiveBbox": eff_rect.to_list(),
        "text": norm["text"],
        "fontBase": plan.base_font,
        "mcid": target_mcid,
        "role": target_mcid_tag if target_mcid is not None else None,
        "pixelReport": pixel_report,
    }


def update_text_box_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    patch: dict[str, Any],
    *,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Update an existing inserted text box (text, position, size, rotation, formatting) cleanly."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        edit_objects = read_page_edit_objects(page_obj)
        existing = edit_objects.get(object_id)
        if not existing or existing.get("kind") != "textbox":
            raise NativeEditRefusal("TEXTBOX_NOT_FOUND", f"Editable text box '{object_id}' not found on page {page_index}.")

        if existing.get("mcid") is not None and _marked_state(pdf.Root) == "marked":
            from .tagged_editor import update_tagged_textbox_bytes
            return update_tagged_textbox_bytes(
                src_bytes,
                page_index,
                object_id,
                patch,
                refuse_overlap=refuse_overlap,
                verify_pixels=verify_pixels,
            )

        old_rect = _rotated_bbox(existing["bbox"], float(existing.get("rotationDeg", 0.0)))
        merged_spec = merge_textbox_patch(existing, patch)
        if not strip_ledger_object_block(pdf, page_obj, object_id, mcid=existing.get("mcid")):
            raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", f"Content stream block for '{object_id}' could not be located.")
        del edit_objects[object_id]
        write_page_edit_objects(pdf, page_obj, edit_objects)

        mid_buf = BytesIO()
        pdf.save(mid_buf, deterministic_id=True)
        mid_bytes = mid_buf.getvalue()

    out_bytes, meta = insert_text_box_bytes(
        mid_bytes,
        page_index,
        merged_spec,
        object_id=object_id,
        refuse_overlap=refuse_overlap,
        verify_pixels=False,
        target_mcid=existing.get("mcid"),
        target_mcid_tag=str(existing.get("role") or "P"),
    )
    new_rect = _rotated_bbox(meta["bbox"], float(merged_spec.get("rotationDeg", 0.0)))
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes,
            out_bytes,
            page_index,
            old_rect.union(new_rect),
            model.display_width_pt,
            model.display_height_pt,
            pad_pt=6.0,
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Text box update modified unauthorized pixels.", {"pixelReport": pixel_report})
        meta["pixelReport"] = pixel_report
    meta["beforeRect"] = old_rect.to_list()
    meta["afterRect"] = new_rect.to_list()
    return out_bytes, meta


def delete_text_box_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    *,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        edit_objects = read_page_edit_objects(page_obj)
        existing = edit_objects.get(object_id)
        if not existing or existing.get("kind") != "textbox":
            raise NativeEditRefusal("TEXTBOX_NOT_FOUND", f"Editable text box '{object_id}' not found on page {page_index}.")
        if existing.get("mcid") is not None and _marked_state(pdf.Root) == "marked":
            from .tagged_editor import delete_tagged_textbox_bytes
            return delete_tagged_textbox_bytes(
                src_bytes,
                page_index,
                object_id,
                verify_pixels=verify_pixels,
            )
        old_rect = _rotated_bbox(existing["bbox"], float(existing.get("rotationDeg", 0.0)))
        if not strip_ledger_object_block(pdf, page_obj, object_id, mcid=existing.get("mcid")):
            raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", f"Content stream block for '{object_id}' could not be located.")
        del edit_objects[object_id]
        write_page_edit_objects(pdf, page_obj, edit_objects)
        buf = BytesIO()
        pdf.save(buf, deterministic_id=True)
        out_bytes = buf.getvalue()

    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, old_rect, model.display_width_pt, model.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Deleting text box affected outside pixels.", {"pixelReport": pixel_report})
    return out_bytes, {
        "pageIndex": page_index,
        "deletedObjectId": object_id,
        "beforeRect": old_rect.to_list(),
        "pixelReport": pixel_report,
    }


def duplicate_text_box_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    *,
    dx_pt: float = 18.0,
    dy_pt: float = 18.0,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        if _marked_state(pdf.Root) == "marked":
            raise NativeEditRefusal("TAGGED_OP_UNSUPPORTED", "Untagged duplication is not allowed on tagged PDFs; insert an accessible text box.")
        page_obj = pdf.pages[page_index].obj
        edit_objects = read_page_edit_objects(page_obj)
        existing = edit_objects.get(object_id)
        if not existing or existing.get("kind") != "textbox":
            raise NativeEditRefusal("TEXTBOX_NOT_FOUND", f"Editable text box '{object_id}' not found on page {page_index}.")
        l, t, r, b = existing["bbox"]
        new_spec = {**existing, "bbox": [l + dx_pt, t + dy_pt, r + dx_pt, b + dy_pt]}
        seed_json = json.dumps(
            {
                "dupOf": object_id,
                "page": page_index,
                "keys": sorted(edit_objects.keys()),
                "dx": dx_pt,
                "dy": dy_pt,
            },
            sort_keys=True,
        )
        seq = 0
        new_id = f"tb_{sha256(f'{seed_json}:{seq}'.encode('utf-8')).hexdigest()[:12]}"
        while new_id in edit_objects:
            seq += 1
            new_id = f"tb_{sha256(f'{seed_json}:{seq}'.encode('utf-8')).hexdigest()[:12]}"
    return insert_text_box_bytes(
        src_bytes, page_index, new_spec, object_id=new_id, refuse_overlap=refuse_overlap, verify_pixels=verify_pixels
    )


def compute_alignment_guides(model: PageModel, candidate_rect: Rect, tolerance_pt: float = 4.0) -> list[dict[str, Any]]:
    """Compute smart alignment guides against existing page paragraphs, text boxes, images, and vectors."""
    guides: list[dict[str, Any]] = []
    cx = (candidate_rect.left + candidate_rect.right) / 2.0
    cy = (candidate_rect.top + candidate_rect.bottom) / 2.0
    targets: list[tuple[str, Rect]] = []
    for p in model.paragraphs:
        targets.append((p.id, p.bbox_visual))
    for tb in model.text_boxes:
        targets.append((tb.id, tb.bbox_visual))
    for im in model.images:
        targets.append((im.id, im.bbox_visual))
    for vec in model.vectors:
        targets.append((vec.id, vec.bbox_visual))

    for tid, rect in targets:
        tcx = (rect.left + rect.right) / 2.0
        tcy = (rect.top + rect.bottom) / 2.0
        for label, val_a, val_b in (
            ("left", candidate_rect.left, rect.left),
            ("right", candidate_rect.right, rect.right),
            ("centerX", cx, tcx),
        ):
            if abs(val_a - val_b) <= tolerance_pt:
                guides.append({"axis": "vertical", "kind": label, "posPt": round(val_b, 2), "targetId": tid})
        for label, val_a, val_b in (
            ("top", candidate_rect.top, rect.top),
            ("bottom", candidate_rect.bottom, rect.bottom),
            ("centerY", cy, tcy),
        ):
            if abs(val_a - val_b) <= tolerance_pt:
                guides.append({"axis": "horizontal", "kind": label, "posPt": round(val_b, 2), "targetId": tid})
    return guides
