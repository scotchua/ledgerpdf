"""Native paragraph editing, word wrapping, alignment, reflow, and non-overlap enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import math
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String
import pypdfium2 as pdfium

from ..geometry import PageGeom, visual_to_user
from .content_parser import inspect_page, resolve_page_geometry
from .fonts import FontResolutionPlan, resolve_font_plan
from .layout import InlineStyleSpan, collect_page_obstacles, extract_paragraph_spans
from .models import NativeEditRefusal, PageModel, Paragraph, Rect, TextRun


def _rotation_basis(rotate: int) -> tuple[float, float, float, float]:
    """2x2 linear part of Tm so local +x is visual-right and local +y is visual-up."""
    r = rotate % 360
    if r == 0:
        return (1.0, 0.0, 0.0, 1.0)
    if r == 90:
        return (0.0, 1.0, -1.0, 0.0)
    if r == 180:
        return (-1.0, 0.0, 0.0, -1.0)
    if r == 270:
        return (0.0, -1.0, 1.0, 0.0)
    raise NativeEditRefusal("UNSUPPORTED_ROTATION", f"Unsupported page rotation {rotate}")


def _visual_pt_to_user(geom: PageGeom, user_unit: float, vx: float, vy: float) -> tuple[float, float]:
    dw, dh = geom.display_size
    nx = vx / (dw * user_unit)
    ny = vy / (dh * user_unit)
    return visual_to_user(geom, nx, ny)


def _ensure_alpha_extgstate(page_obj: Dictionary, alpha: float) -> str | None:
    if alpha >= 0.999:
        return None
    resources = page_obj.get(Name("/Resources"))
    if not isinstance(resources, Dictionary):
        resources = Dictionary()
        page_obj[Name("/Resources")] = resources
    ext_table = resources.get(Name("/ExtGState"))
    if not isinstance(ext_table, Dictionary):
        ext_table = Dictionary()
        resources[Name("/ExtGState")] = ext_table
    idx = 1
    while Name(f"/GS_NE{idx}") in ext_table:
        idx += 1
    gs_name = f"GS_NE{idx}"
    ext_table[Name("/" + gs_name)] = Dictionary(Type=Name("/ExtGState"), ca=round(alpha, 3), CA=round(alpha, 3))
    return gs_name


@dataclass
class _StyledSegment:
    text: str
    plan: FontResolutionPlan
    font_size_pt: float
    color_rgb: tuple[float, float, float]
    alpha: float


@dataclass
class _WrappedLine:
    segments: list[_StyledSegment]
    width_pt: float
    height_pt: float
    ascent_pt: float
    descent_pt: float
    left_x: float
    baseline_y: float
    justify_extra_per_space_pt: float = 0.0
    is_last_in_para: bool = False


def _tokenize_spans(spans: list[_StyledSegment]) -> list[list[tuple[str, _StyledSegment]]]:
    """Split styled spans into paragraph blocks -> tokens (words & spaces preserving style)."""
    para_blocks: list[list[tuple[str, _StyledSegment]]] = [[]]
    for seg in spans:
        parts = seg.text.split("\n")
        for p_idx, part in enumerate(parts):
            if p_idx > 0:
                para_blocks.append([])
            if not part:
                continue
            # Split into whitespace vs non-whitespace runs while keeping punctuation attached to words
            i = 0
            n = len(part)
            while i < n:
                is_ws = part[i] == " "
                j = i + 1
                while j < n and (part[j] == " ") == is_ws:
                    j += 1
                tok = part[i:j]
                para_blocks[-1].append((tok, seg))
                i = j
    return para_blocks


def _measure_token(tok: str, seg: _StyledSegment) -> float:
    return seg.plan.measure_width(tok, seg.font_size_pt)


def _wrap_paragraph_block(
    tokens: list[tuple[str, _StyledSegment]],
    default_seg: _StyledSegment,
    left_margin_x: float,
    right_margin_x: float,
    first_line_indent: float,
    left_indent: float,
    alignment: str,
    leading_pt: float,
    start_baseline_y: float,
) -> list[_WrappedLine]:
    """Wrap one logical paragraph into _WrappedLine objects with exact font advances."""
    lines_tokens: list[list[tuple[str, _StyledSegment]]] = []
    cur_line: list[tuple[str, _StyledSegment]] = []
    cur_w = 0.0

    def avail_for_line(line_idx: int) -> float:
        indent = (left_indent + first_line_indent) if line_idx == 0 else left_indent
        return max(12.0, (right_margin_x - left_margin_x) - indent)

    max_w = avail_for_line(0)
    # Build atomic word groups (consecutive non-space tokens stay attached unless oversized)
    word_groups: list[tuple[bool, list[tuple[str, _StyledSegment]]]] = []
    for tok, seg in tokens:
        if tok.strip() == "":
            word_groups.append((True, [(tok, seg)]))
        else:
            if word_groups and not word_groups[-1][0]:
                word_groups[-1][1].append((tok, seg))
            else:
                word_groups.append((False, [(tok, seg)]))

    for is_space, grp in word_groups:
        grp_w = sum(_measure_token(t, s) for t, s in grp)
        if is_space:
            if not cur_line:
                continue
            if cur_w + grp_w <= max_w + 0.01:
                cur_line.extend(grp)
                cur_w += grp_w
            else:
                lines_tokens.append(cur_line)
                cur_line = []
                cur_w = 0.0
                max_w = avail_for_line(len(lines_tokens))
            continue

        if cur_line and cur_w + grp_w > max_w + 0.01:
            # Strip trailing space from finished line
            while cur_line and cur_line[-1][0].strip() == "":
                cur_w -= _measure_token(*cur_line.pop())
            lines_tokens.append(cur_line)
            cur_line = []
            cur_w = 0.0
            max_w = avail_for_line(len(lines_tokens))

        if grp_w <= max_w + 0.01 or not cur_line:
            # If single word still exceeds max_w on an empty line, split by character
            if grp_w > max_w + 0.01:
                for t_text, t_seg in grp:
                    for ch in t_text:
                        ch_w = _measure_token(ch, t_seg)
                        if cur_line and cur_w + ch_w > max_w + 0.01:
                            lines_tokens.append(cur_line)
                            cur_line = []
                            cur_w = 0.0
                            max_w = avail_for_line(len(lines_tokens))
                        cur_line.append((ch, t_seg))
                        cur_w += ch_w
            else:
                cur_line.extend(grp)
                cur_w += grp_w

    while cur_line and cur_line[-1][0].strip() == "":
        cur_line.pop()
    if cur_line or not lines_tokens:
        lines_tokens.append(cur_line)

    wrapped: list[_WrappedLine] = []
    for l_idx, ltoks in enumerate(lines_tokens):
        while ltoks and ltoks[-1][0].strip() == "":
            ltoks.pop()
        # Coalesce adjacent tokens with identical style
        merged_segs: list[_StyledSegment] = []
        for tok, seg in ltoks:
            if (
                merged_segs
                and merged_segs[-1].plan.font_resource == seg.plan.font_resource
                and abs(merged_segs[-1].font_size_pt - seg.font_size_pt) < 0.01
                and merged_segs[-1].color_rgb == seg.color_rgb
                and abs(merged_segs[-1].alpha - seg.alpha) < 0.01
            ):
                merged_segs[-1] = _StyledSegment(
                    text=merged_segs[-1].text + tok,
                    plan=seg.plan,
                    font_size_pt=seg.font_size_pt,
                    color_rgb=seg.color_rgb,
                    alpha=seg.alpha,
                )
            else:
                merged_segs.append(_StyledSegment(tok, seg.plan, seg.font_size_pt, seg.color_rgb, seg.alpha))

        line_w = sum(_measure_token(s.text, s) for s in merged_segs)
        max_fs = max((s.font_size_pt for s in merged_segs), default=default_seg.font_size_pt)
        ascent = max_fs * 0.78
        descent = max_fs * 0.24
        indent = (left_indent + first_line_indent) if l_idx == 0 else left_indent
        avail = max(12.0, (right_margin_x - left_margin_x) - indent)
        base_left = left_margin_x + indent

        is_last = l_idx == len(lines_tokens) - 1
        justify_extra = 0.0
        if alignment == "right":
            x_start = right_margin_x - line_w
        elif alignment == "center":
            x_start = base_left + (avail - line_w) / 2.0
        elif alignment == "justify" and not is_last:
            spaces = sum(s.text.count(" ") for s in merged_segs)
            if spaces > 0 and avail > line_w:
                justify_extra = (avail - line_w) / spaces
            x_start = base_left
        else:
            x_start = base_left

        wrapped.append(
            _WrappedLine(
                segments=merged_segs,
                width_pt=line_w + (justify_extra * sum(s.text.count(" ") for s in merged_segs)),
                height_pt=ascent + descent,
                ascent_pt=ascent,
                descent_pt=descent,
                left_x=x_start,
                baseline_y=start_baseline_y + l_idx * leading_pt,
                justify_extra_per_space_pt=justify_extra,
                is_last_in_para=is_last,
            )
        )
    return wrapped


def _emit_paragraph_operators(
    lines: list[_WrappedLine],
    geom: PageGeom,
    user_unit: float,
    page_obj: Dictionary,
    *,
    mcid: int | None = None,
    mcid_tag: str = "P",
    edit_object_id: str | None = None,
) -> list[tuple[list[Any], Operator]]:
    """Build PDF content-stream operators for wrapped lines inside q ... BT ... ET ... Q."""
    ops: list[tuple[list[Any], Operator]] = []
    basis = _rotation_basis(geom.rotate)

    if mcid is not None:
        ops.append(([Name("/" + mcid_tag), Dictionary(MCID=mcid)], Operator("BDC")))
    elif edit_object_id is not None:
        ops.append(([Name("/LedgerPDFObj"), Dictionary(Id=String(edit_object_id))], Operator("BDC")))

    ops.append(([], Operator("q")))
    ops.append(([], Operator("BT")))

    last_font: str | None = None
    last_fs: float | None = None
    last_rgb: tuple[float, float, float] | None = None
    last_gs: str | None = None

    for wline in lines:
        if not wline.segments:
            continue
        ux, uy = _visual_pt_to_user(geom, user_unit, wline.left_x, wline.baseline_y)
        ops.append(([basis[0], basis[1], basis[2], basis[3], round(ux, 4), round(uy, 4)], Operator("Tm")))

        for seg in wline.segments:
            if not seg.text:
                continue
            if seg.plan.font_resource != last_font or abs(seg.font_size_pt - (last_fs or 0.0)) > 0.005:
                ops.append(([Name("/" + seg.plan.font_resource), round(seg.font_size_pt, 3)], Operator("Tf")))
                last_font = seg.plan.font_resource
                last_fs = seg.font_size_pt
            if seg.color_rgb != last_rgb:
                ops.append(([round(seg.color_rgb[0], 4), round(seg.color_rgb[1], 4), round(seg.color_rgb[2], 4)], Operator("rg")))
                last_rgb = seg.color_rgb
            gs_name = _ensure_alpha_extgstate(page_obj, seg.alpha)
            if gs_name and gs_name != last_gs:
                ops.append(([Name("/" + gs_name)], Operator("gs")))
                last_gs = gs_name

            if wline.justify_extra_per_space_pt > 0.001 and " " in seg.text:
                # Emit TJ array with explicit spacing adjustments after each space
                adj = round(-wline.justify_extra_per_space_pt * 1000.0 / seg.font_size_pt, 2)
                arr: list[Any] = []
                parts = seg.text.split(" ")
                for idx, chunk in enumerate(parts):
                    if idx < len(parts) - 1:
                        encoded = seg.plan.encode_text(chunk + " ")
                        arr.append(String(encoded))
                        arr.append(adj)
                    elif chunk:
                        arr.append(String(seg.plan.encode_text(chunk)))
                ops.append(([Array(arr)], Operator("TJ")))
            else:
                encoded = seg.plan.encode_text(seg.text)
                ops.append(([String(encoded)], Operator("Tj")))

    ops.append(([], Operator("ET")))
    ops.append(([], Operator("Q")))
    if mcid is not None or edit_object_id is not None:
        ops.append(([], Operator("EMC")))
    return ops


def neutralize_runs_in_page_streams(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    target_runs: list[TextRun],
    append_ops: list[tuple[list[Any], Operator]] | None = None,
) -> None:
    """Surgically remove or neutralize target runs' operators while keeping all other runs identical."""
    by_stream: dict[int, list[TextRun]] = {}
    for r in target_runs:
        if r.form_chain:
            raise NativeEditRefusal("UNSUPPORTED_FORM_XOBJECT", "Text inside nested Form XObjects cannot be rewritten directly.")
        by_stream.setdefault(r.stream_index, []).append(r)

    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        streams: list[Stream] = []
    elif isinstance(contents_obj, Array):
        streams = [s for s in contents_obj if isinstance(s, Stream)]
    elif isinstance(contents_obj, Stream):
        streams = [contents_obj]
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Page /Contents is invalid.")

    if not streams and append_ops:
        s = pdf.make_stream(pikepdf.unparse_content_stream(append_ops))
        page_obj[Name("/Contents")] = s
        return

    for s_idx, s_runs in by_stream.items():
        if not 0 <= s_idx < len(streams):
            continue
        stream = streams[s_idx]
        ops = pikepdf.parse_content_stream(stream)
        target_op_indices = {r.op_start: r for r in s_runs}

        # Group by BT..ET blocks to drop entire BT..ET when all drawing ops in it are target runs
        bt_blocks: list[tuple[int, int]] = []
        bt_open: int | None = None
        for idx, (_args, operator) in enumerate(ops):
            oname = str(operator)
            if oname == "BT":
                bt_open = idx
            elif oname == "ET" and bt_open is not None:
                bt_blocks.append((bt_open, idx))
                bt_open = None

        drop_ranges: list[tuple[int, int]] = []
        for b_start, b_end in bt_blocks:
            draw_ops = [
                idx
                for idx in range(b_start, b_end + 1)
                if str(ops[idx][1]) in ("Tj", "TJ", "'", '"')
            ]
            if draw_ops and all(idx in target_op_indices for idx in draw_ops):
                drop_ranges.append((b_start, b_end))

        def in_dropped_bt(idx: int) -> bool:
            return any(a <= idx <= b for a, b in drop_ranges)

        new_ops: list[tuple[list[Any], Operator]] = []
        for idx, (args, operator) in enumerate(ops):
            if in_dropped_bt(idx):
                continue
            if idx in target_op_indices:
                run = target_op_indices[idx]
                oname = str(operator)
                # Compute text-space horizontal advance so subsequent runs in the same BT..ET do not shift!
                adv_pt = sum(g.advance_visual for g in run.glyphs)
                scale = max(1e-4, run.font_size_pt * max(0.01, run.horiz_scale))
                tj_adv = round(-adv_pt * 1000.0 / scale, 2)
                if oname in ("Tj", "TJ"):
                    if abs(tj_adv) > 0.01:
                        new_ops.append(([Array([tj_adv])], Operator("TJ")))
                elif oname == "'":
                    new_ops.append(([], Operator("T*")))
                    if abs(tj_adv) > 0.01:
                        new_ops.append(([Array([tj_adv])], Operator("TJ")))
                elif oname == '"':
                    new_ops.append(([args[0]], Operator("Tw")))
                    new_ops.append(([args[1]], Operator("Tc")))
                    new_ops.append(([], Operator("T*")))
                    if abs(tj_adv) > 0.01:
                        new_ops.append(([Array([tj_adv])], Operator("TJ")))
                continue
            new_ops.append((args, operator))

        if append_ops and s_idx == max(by_stream.keys()):
            new_ops.extend(append_ops)
            append_ops = None

        stream.write(pikepdf.unparse_content_stream(new_ops))

    if append_ops:
        last_stream = streams[-1]
        ops = pikepdf.parse_content_stream(last_stream)
        ops.extend(append_ops)
        last_stream.write(pikepdf.unparse_content_stream(ops))


def verify_edit_pixels(
    before_bytes: bytes,
    after_bytes: bytes,
    page_index: int,
    authorized_rect: Rect,
    display_w: float,
    display_h: float,
    *,
    pad_pt: float = 5.0,
    scale: float = 2.0,
) -> dict[str, Any]:
    """Render before/after in PDFium and verify ZERO pixel changes outside authorized_rect."""
    doc_b = pdfium.PdfDocument(before_bytes)
    doc_a = pdfium.PdfDocument(after_bytes)
    try:
        img_b = np.asarray(doc_b[page_index].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
        img_a = np.asarray(doc_a[page_index].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)
    finally:
        doc_b.close()
        doc_a.close()

    if img_b.shape != img_a.shape:
        raise NativeEditRefusal("RENDER_DIMENSION_MISMATCH", "Edited page dimensions changed unexpectedly.")

    h_px, w_px, _ = img_a.shape
    diff = np.abs(img_a - img_b).max(axis=2) > 4
    total_changed = int(diff.sum())

    # Mask out authorized region (padded for anti-aliasing)
    sx = w_px / max(1.0, display_w)
    sy = h_px / max(1.0, display_h)
    x0 = max(0, int(math.floor((authorized_rect.left - pad_pt) * sx)))
    y0 = max(0, int(math.floor((authorized_rect.top - pad_pt) * sy)))
    x1 = min(w_px, int(math.ceil((authorized_rect.right + pad_pt) * sx)))
    y1 = min(h_px, int(math.ceil((authorized_rect.bottom + pad_pt) * sy)))

    outside = diff.copy()
    outside[y0:y1, x0:x1] = False
    unauthorized_changed = int(outside.sum())

    return {
        "totalChangedPixels": total_changed,
        "unauthorizedChangedPixels": unauthorized_changed,
        "authorizedRect": authorized_rect.to_list(),
    }


def _find_paragraph(model: PageModel, paragraph_id: str) -> Paragraph:
    for p in model.paragraphs:
        if p.id == paragraph_id:
            return p
    raise NativeEditRefusal("PARAGRAPH_NOT_FOUND", f"Paragraph '{paragraph_id}' not found on page {model.page_index}.")


def _apply_spans_or_text(
    para: Paragraph,
    new_text: str | None,
    spans_spec: list[dict[str, Any]] | None,
) -> list[InlineStyleSpan]:
    if spans_spec:
        out: list[InlineStyleSpan] = []
        for sp in spans_spec:
            out.append(
                InlineStyleSpan(
                    text=str(sp.get("text", "")),
                    font_resource=str(sp.get("fontResource") or para.primary_font_resource),
                    font_base=para.primary_font_base,
                    font_size_pt=float(sp.get("fontSizePt") or para.font_size_pt),
                    color_rgb=tuple(float(c) for c in sp.get("colorRgb", para.color_rgb)),  # type: ignore[arg-type]
                    alpha=float(sp.get("alpha", para.alpha)),
                )
            )
        return out
    assert new_text is not None
    return [
        InlineStyleSpan(
            text=new_text,
            font_resource=para.primary_font_resource,
            font_base=para.primary_font_base,
            font_size_pt=para.font_size_pt,
            color_rgb=para.color_rgb,
            alpha=para.alpha,
        )
    ]


def replace_paragraph_bytes(
    src_bytes: bytes,
    page_index: int,
    paragraph_id: str,
    new_text: str | None = None,
    *,
    spans: list[dict[str, Any]] | None = None,
    alignment: str | None = None,
    leading_pt: float | None = None,
    approved_substitution: str | None = None,
    allow_expand_into_clear_space: bool = False,
    verify_pixels: bool = True,
    target_mcid: int | None = None,
    target_mcid_tag: str = "P",
) -> tuple[bytes, dict[str, Any]]:
    """Edit/reflow one paragraph cleanly inside its column with non-overlap & font guarantees."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        para = _find_paragraph(model, paragraph_id)
        if not para.editable:
            raise NativeEditRefusal("PARAGRAPH_UNEDITABLE", para.refusal_reason or "Paragraph cannot be edited safely.")

        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        style_spans = _apply_spans_or_text(para, new_text, spans)
        eff_alignment = alignment or para.alignment
        eff_leading = float(leading_pt) if leading_pt is not None else para.leading_pt

        # Resolve fonts per distinct (font_resource, text)
        plans_cache: dict[str, FontResolutionPlan] = {}
        styled_segments: list[_StyledSegment] = []
        # Gather all characters needed per font resource
        chars_by_font: dict[str, str] = {}
        for sp in style_spans:
            chars_by_font[sp.font_resource] = chars_by_font.get(sp.font_resource, "") + sp.text
        for fres, ftext in chars_by_font.items():
            preserve = "".join(r.text for r in model.runs if r.font_resource == fres)
            plan, _added = resolve_font_plan(
                pdf,
                page_obj,
                fres,
                ftext,
                preserve_chars=preserve,
                approved_substitution=approved_substitution,
            )
            plans_cache[fres] = plan
        for sp in style_spans:
            styled_segments.append(
                _StyledSegment(
                    text=sp.text,
                    plan=plans_cache[sp.font_resource],
                    font_size_pt=sp.font_size_pt,
                    color_rgb=sp.color_rgb,
                    alpha=sp.alpha,
                )
            )

        para_blocks = _tokenize_spans(styled_segments)
        left_margin = para.column_bbox.left
        right_margin = max(para.column_bbox.right, para.bbox_visual.right)
        # Preserve original first-line baseline Y
        first_baseline_y = para.lines[0].baseline_y
        wrapped_lines: list[_WrappedLine] = []
        cur_y = first_baseline_y
        default_seg = styled_segments[0] if styled_segments else _StyledSegment(
            "", plans_cache[para.primary_font_resource], para.font_size_pt, para.color_rgb, para.alpha
        )

        for b_idx, block in enumerate(para_blocks):
            blk_lines = _wrap_paragraph_block(
                block,
                default_seg,
                left_margin,
                right_margin,
                para.first_line_indent_pt,
                para.left_indent_pt,
                eff_alignment,
                eff_leading,
                cur_y,
            )
            wrapped_lines.extend(blk_lines)
            if b_idx + 1 < len(para_blocks):
                cur_y = blk_lines[-1].baseline_y + eff_leading * 1.85

        # Compute exact bounding box of wrapped output
        if not wrapped_lines:
            raise NativeEditRefusal("EMPTY_PARAGRAPH_EDIT", "Paragraph text cannot be completely empty.")
        new_left = min(wl.left_x for wl in wrapped_lines)
        new_right = max(wl.left_x + max(wl.width_pt, 1.0) for wl in wrapped_lines)
        new_top = min(wl.baseline_y - wl.ascent_pt for wl in wrapped_lines)
        new_bottom = max(wl.baseline_y + wl.descent_pt for wl in wrapped_lines)
        new_rect = Rect(new_left, new_top, new_right, new_bottom)

        # Page boundary check
        margin = 2.0
        if (
            new_rect.left < margin
            or new_rect.top < margin
            or new_rect.right > model.display_width_pt - margin
            or new_rect.bottom > model.display_height_pt - margin
        ):
            raise NativeEditRefusal(
                "PARAGRAPH_OVERFLOW",
                "Reflowed paragraph exceeds visible page bounds.",
                {
                    "overflowWarning": {
                        "reason": "page-bounds",
                        "requiredRect": new_rect.to_list(),
                        "pageSize": [model.display_width_pt, model.display_height_pt],
                    }
                },
            )

        # Obstacle collision check (strict non-overlap with nearby text, schedules, figures, images, vectors, annots)
        target_runs = [r for ln in para.lines for r in ln.runs]
        exclude_ids = {r.id for r in target_runs}
        obstacles = collect_page_obstacles(model, geom, page_obj, exclude_ids)
        collisions: list[dict[str, Any]] = []
        for obs_id, obs_kind, obs_rect in obstacles:
            if new_rect.intersects(obs_rect, margin=1.5):
                collisions.append({"id": obs_id, "kind": obs_kind, "bbox": obs_rect.to_list()})

        if collisions:
            raise NativeEditRefusal(
                "PARAGRAPH_COLLISION",
                "Edited paragraph would overlap neighboring page content or schedule figures.",
                {
                    "overflowWarning": {
                        "reason": "obstacle-collision",
                        "requiredHeightPt": round(new_rect.height, 2),
                        "availableHeightPt": round(para.bbox_visual.height, 2),
                        "collidingObjects": collisions[:10],
                    }
                },
            )

        # Strict column-height overflow check unless explicit allow_expand_into_clear_space is set
        orig_bottom = para.bbox_visual.bottom
        if not allow_expand_into_clear_space and new_rect.bottom > orig_bottom + max(3.0, eff_leading * 0.35):
            raise NativeEditRefusal(
                "PARAGRAPH_OVERFLOW",
                f"Edited paragraph requires {len(wrapped_lines)} lines ({round(new_rect.height, 1)} pt), exceeding the original {len(para.lines)}-line box ({round(para.bbox_visual.height, 1)} pt). Approve expanding into clear space or shorten the text.",
                {
                    "overflowWarning": {
                        "reason": "vertical-overflow",
                        "originalLines": len(para.lines),
                        "requiredLines": len(wrapped_lines),
                        "requiredHeightPt": round(new_rect.height, 2),
                        "availableHeightPt": round(para.bbox_visual.height, 2),
                        "canExpandIntoClearSpace": True,
                    }
                },
            )

        mcid_to_emit = target_mcid if target_mcid is not None else (para.mcids[0] if len(para.mcids) == 1 else None)
        append_ops = _emit_paragraph_operators(
            wrapped_lines,
            geom,
            user_unit,
            page_obj,
            mcid=mcid_to_emit,
            mcid_tag=target_mcid_tag,
            edit_object_id=para.editable_object_id,
        )
        neutralize_runs_in_page_streams(pdf, page_obj, target_runs, append_ops=append_ops)

        out_buf = BytesIO()
        pdf.save(out_buf)
        out_bytes = out_buf.getvalue()

    auth_rect = para.bbox_visual.union(new_rect)
    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes,
            out_bytes,
            page_index,
            auth_rect,
            model.display_width_pt,
            model.display_height_pt,
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal(
                "UNAUTHORIZED_PIXEL_CHANGE",
                f"Refused edit because {pixel_report['unauthorizedChangedPixels']} pixels changed outside the authorized edit region.",
                {"pixelReport": pixel_report},
            )

    return out_bytes, {
        "pageIndex": page_index,
        "paragraphId": paragraph_id,
        "beforeText": para.text,
        "afterText": "\n".join("".join(s.text for s in wl.segments) for wl in wrapped_lines),
        "beforeRect": para.bbox_visual.to_list(),
        "afterRect": new_rect.to_list(),
        "lineCountBefore": len(para.lines),
        "lineCountAfter": len(wrapped_lines),
        "alignment": eff_alignment,
        "leadingPt": eff_leading,
        "fontPlans": {k: v.to_dict() for k, v in plans_cache.items()},
        "pixelReport": pixel_report,
    }


def _offset_to_span_edits(para: Paragraph, start: int, end: int, replacement: str) -> list[dict[str, Any]]:
    """Apply a character-range insert/delete onto extracted inline style spans cleanly."""
    spans = extract_paragraph_spans(para)
    full_text = "".join(s.text for s in spans)
    if not 0 <= start <= end <= len(full_text):
        raise NativeEditRefusal("INVALID_EDIT_RANGE", f"Character range [{start}, {end}) out of bounds (len={len(full_text)}).")

    out: list[dict[str, Any]] = []
    pos = 0
    inserted = False
    for sp in spans:
        sp_len = len(sp.text)
        sp_end = pos + sp_len
        if sp_end < start or pos > end:
            # Completely outside [start, end)
            if sp.text:
                out.append({
                    "text": sp.text,
                    "fontResource": sp.font_resource,
                    "fontSizePt": sp.font_size_pt,
                    "colorRgb": list(sp.color_rgb),
                    "alpha": sp.alpha,
                })
        else:
            prefix = sp.text[: max(0, start - pos)] if pos <= start <= sp_end else ""
            suffix = sp.text[max(0, end - pos) :] if pos <= end <= sp_end else ""
            mid = replacement if (not inserted and pos <= start <= sp_end) else ""
            if mid:
                inserted = True
            combined = prefix + mid + suffix
            if combined:
                out.append({
                    "text": combined,
                    "fontResource": sp.font_resource,
                    "fontSizePt": sp.font_size_pt,
                    "colorRgb": list(sp.color_rgb),
                    "alpha": sp.alpha,
                })
        pos = sp_end
    if not inserted and replacement:
        ref = spans[-1]
        out.append({
            "text": replacement,
            "fontResource": ref.font_resource,
            "fontSizePt": ref.font_size_pt,
            "colorRgb": list(ref.color_rgb),
            "alpha": ref.alpha,
        })
    return out


def insert_in_paragraph_bytes(
    src_bytes: bytes,
    page_index: int,
    paragraph_id: str,
    char_offset: int,
    insert_text: str,
    **kwargs: Any,
) -> tuple[bytes, dict[str, Any]]:
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        para = _find_paragraph(model, paragraph_id)
    spans = _offset_to_span_edits(para, char_offset, char_offset, insert_text)
    return replace_paragraph_bytes(src_bytes, page_index, paragraph_id, spans=spans, **kwargs)


def delete_in_paragraph_bytes(
    src_bytes: bytes,
    page_index: int,
    paragraph_id: str,
    start_offset: int,
    end_offset: int,
    **kwargs: Any,
) -> tuple[bytes, dict[str, Any]]:
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        para = _find_paragraph(model, paragraph_id)
    spans = _offset_to_span_edits(para, start_offset, end_offset, "")
    return replace_paragraph_bytes(src_bytes, page_index, paragraph_id, spans=spans, **kwargs)


def split_paragraph_bytes(
    src_bytes: bytes,
    page_index: int,
    paragraph_id: str,
    char_offset: int,
    **kwargs: Any,
) -> tuple[bytes, dict[str, Any]]:
    """Split one paragraph into two separated paragraphs at char_offset."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        para = _find_paragraph(model, paragraph_id)
    spans = _offset_to_span_edits(para, char_offset, char_offset, "\n")
    # Splitting adds one blank paragraph gap, so allow expanding downward if clear space exists
    kwargs.setdefault("allow_expand_into_clear_space", True)
    return replace_paragraph_bytes(src_bytes, page_index, paragraph_id, spans=spans, **kwargs)


def join_paragraphs_bytes(
    src_bytes: bytes,
    page_index: int,
    first_paragraph_id: str,
    second_paragraph_id: str,
    **kwargs: Any,
) -> tuple[bytes, dict[str, Any]]:
    """Join two paragraphs in the same column into one continuous reflowed paragraph."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        p1 = _find_paragraph(model, first_paragraph_id)
        p2 = _find_paragraph(model, second_paragraph_id)
        if not p1.editable or not p2.editable:
            raise NativeEditRefusal("PARAGRAPH_UNEDITABLE", "One of the selected paragraphs cannot be edited.")
        if p1.column_id != p2.column_id:
            raise NativeEditRefusal("CROSS_COLUMN_JOIN_REFUSED", "Cannot join paragraphs from different columns.")

        # Neutralize p2 runs first, then replace p1 with joined text
        p2_runs = [r for ln in p2.lines for r in ln.runs]
        neutralize_runs_in_page_streams(pdf, pdf.pages[page_index].obj, p2_runs, append_ops=None)
        mid_buf = BytesIO()
        pdf.save(mid_buf)
        mid_bytes = mid_buf.getvalue()

    joined_spans = extract_paragraph_spans(p1)
    p2_spans = extract_paragraph_spans(p2)
    if joined_spans and p2_spans:
        joined_spans[-1] = InlineStyleSpan(
            text=joined_spans[-1].text + " ",
            font_resource=joined_spans[-1].font_resource,
            font_base=joined_spans[-1].font_base,
            font_size_pt=joined_spans[-1].font_size_pt,
            color_rgb=joined_spans[-1].color_rgb,
            alpha=joined_spans[-1].alpha,
        )
    all_spans = [
        {
            "text": s.text,
            "fontResource": s.font_resource,
            "fontSizePt": s.font_size_pt,
            "colorRgb": list(s.color_rgb),
            "alpha": s.alpha,
        }
        for s in (joined_spans + p2_spans)
    ]

    # Note: after neutralizing p2, re-inspect p1's id (or find matching paragraph by first run)
    with pikepdf.open(BytesIO(mid_bytes)) as pdf2:
        m2 = inspect_page(pdf2, page_index)
        new_p1 = next(
            (p for p in m2.paragraphs if abs(p.bbox_visual.top - p1.bbox_visual.top) < 1.0 and p.column_id == p1.column_id),
            None,
        )
        if new_p1 is None:
            raise NativeEditRefusal("PARAGRAPH_NOT_FOUND", "Could not locate primary paragraph after join preparation.")

    kwargs.setdefault("allow_expand_into_clear_space", True)
    # Skip intermediate pixel diff inside replace_paragraph_bytes and run pixel diff against original src_bytes + union rect!
    out_bytes, meta = replace_paragraph_bytes(
        mid_bytes,
        page_index,
        new_p1.id,
        spans=all_spans,
        verify_pixels=False,
        **kwargs,
    )
    auth_rect = p1.bbox_visual.union(p2.bbox_visual).union(Rect(*meta["afterRect"]))
    pixel_report = verify_edit_pixels(
        src_bytes, out_bytes, page_index, auth_rect, model.display_width_pt, model.display_height_pt
    )
    if pixel_report["unauthorizedChangedPixels"] > 0:
        raise NativeEditRefusal(
            "UNAUTHORIZED_PIXEL_CHANGE",
            "Join modified pixels outside the authorized paragraphs.",
            {"pixelReport": pixel_report},
        )
    meta["pixelReport"] = pixel_report
    meta["joinedParagraphIds"] = [first_paragraph_id, second_paragraph_id]
    return out_bytes, meta
