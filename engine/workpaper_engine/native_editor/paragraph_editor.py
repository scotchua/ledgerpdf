"""Native paragraph editing, word wrapping, alignment, reflow, and non-overlap enforcement."""

from __future__ import annotations

from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from io import BytesIO
from itertools import groupby
import math
import re
from typing import Any

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String
import pypdfium2 as pdfium

from ..geometry import PageGeom, visual_to_user
from .content_parser import (
    SEVERAL_PARAGRAPHS,
    _clip_contains_box,
    _mat_mul,
    _num,
    _transform_pt,
    inspect_page,
    resolve_page_geometry,
)
from .fonts import FontResolutionPlan, resolve_text_fonts, substitute_origins
from .layout import (
    InlineStyleSpan,
    _rect_encloses,
    collect_enclosing_vectors,
    collect_page_obstacles,
    extract_paragraph_spans,
)
from .models import NativeEditRefusal, PageModel, Paragraph, Rect, TextRun, VectorObject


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


def _ensure_own_resources(page_obj: Dictionary) -> Dictionary:
    """Return page_obj's unshared /Resources dict, cloning inherited entries if needed."""
    local_res = page_obj.get(Name("/Resources")) if Name("/Resources") in page_obj else None
    if isinstance(local_res, Dictionary):
        return local_res
    res = Dictionary()
    cur: Any = page_obj.get(Name("/Parent"))
    seen: set[tuple[int, int]] = set()
    chain: list[Dictionary] = []
    while isinstance(cur, Dictionary):
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        pres = cur.get(Name("/Resources"))
        if isinstance(pres, Dictionary):
            chain.append(pres)
        cur = cur.get(Name("/Parent"))
    for pres in reversed(chain):
        for k, v in pres.items():
            if k not in res:
                res[k] = v
    page_obj[Name("/Resources")] = res
    return res


def _is_contents_array_shared(pdf: pikepdf.Pdf, page_obj: Dictionary, contents_obj: Any) -> bool:
    if not isinstance(contents_obj, Array) or contents_obj.objgen == (0, 0):
        return False
    target_og = contents_obj.objgen
    page_og = page_obj.objgen
    for pg in pdf.pages:
        if pg.obj.objgen == page_og:
            continue
        c = pg.obj.get(Name("/Contents"))
        if isinstance(c, Array) and c.objgen == target_og:
            return True
    return False


def _is_stream_shared_across_pages(pdf: pikepdf.Pdf, page_obj: Dictionary, stream: Stream) -> bool:
    """Return True if another page references the same indirect /Contents stream objgen."""
    if stream.objgen == (0, 0):
        return False
    target_og = stream.objgen
    page_og = page_obj.objgen
    for pg in pdf.pages:
        if pg.obj.objgen == page_og:
            continue
        c = pg.obj.get(Name("/Contents"))
        if isinstance(c, Stream) and c.objgen == target_og:
            return True
        if isinstance(c, Array):
            if any(isinstance(s, Stream) and s.objgen == target_og for s in c):
                return True
    return False


_SAFE_OPACITY_EXTGSTATE_KEYS = frozenset({"/Type", "/ca", "/CA"})


def _is_safe_opacity_extgstate(gs: Any, a_val: float) -> bool:
    """Return True only if gs is an opacity-only /ExtGState matching a_val with no extra properties."""
    if not isinstance(gs, Dictionary):
        return False
    keys = {str(key) for key in gs.keys()}
    if not keys <= _SAFE_OPACITY_EXTGSTATE_KEYS:
        return False
    if "/ca" not in keys or "/CA" not in keys:
        return False
    if "/Type" in keys and gs.get(Name("/Type")) != Name("/ExtGState"):
        return False
    ca_val = gs.get(Name("/ca"))
    stroke_ca_val = gs.get(Name("/CA"))
    if isinstance(ca_val, bool) or isinstance(stroke_ca_val, bool):
        return False
    try:
        return abs(float(ca_val) - a_val) < 0.0005 and abs(float(stroke_ca_val) - a_val) < 0.0005
    except (TypeError, ValueError):
        return False


def _ensure_alpha_extgstate(page_obj: Dictionary, alpha: float) -> str:
    """Resolve or create an opacity-only /ExtGState entry for exact alpha (including 1.0)."""
    a_val = round(max(0.0, min(1.0, float(alpha))), 3)
    resources = _ensure_own_resources(page_obj)
    existing_ext = resources.get(Name("/ExtGState"))
    ext_table = Dictionary()
    if isinstance(existing_ext, Dictionary):
        for k, v in existing_ext.items():
            ext_table[k] = v
    resources[Name("/ExtGState")] = ext_table

    for k, v in ext_table.items():
        if _is_safe_opacity_extgstate(v, a_val):
            return str(k).lstrip("/")

    idx = 1
    while Name(f"/GS_NE{idx}") in ext_table:
        idx += 1
    gs_name = f"GS_NE{idx}"
    ext_table[Name("/" + gs_name)] = Dictionary(Type=Name("/ExtGState"), ca=a_val, CA=a_val)
    return gs_name


_AMOUNT_WITH_CENTS_RE = re.compile(r"[(\-\u2212]?\s*[$\u20ac\u00a3\u00a5]?\s*[(\-\u2212]?[\d,]*\.\d\d\s*\)?")
_NUMERIC_TOKEN_RE = re.compile(r"^[(\[\-\+\u2212\$€£¥]*\d[\d,\.]*[%\)\]]*$")


@dataclass
class _StyledSegment:
    text: str
    plan: FontResolutionPlan
    font_size_pt: float
    color_rgb: tuple[float, float, float]
    alpha: float
    color_ops: tuple[tuple[str, tuple[Any, ...]], ...] = ()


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
    *,
    right_indent: float = 0.0,
    slack: float = 0.0,
    center_x: float | None = None,
) -> list[_WrappedLine]:
    """Wrap one logical paragraph into _WrappedLine objects with exact font advances."""
    lines_tokens: list[list[tuple[str, _StyledSegment]]] = []
    cur_line: list[tuple[str, _StyledSegment]] = []
    cur_w = 0.0
    eff_right_margin = max(left_margin_x + 12.0, right_margin_x - max(0.0, right_indent))

    def avail_for_line(line_idx: int) -> float:
        indent = (left_indent + first_line_indent) if line_idx == 0 else left_indent
        return max(12.0, (eff_right_margin - left_margin_x) - indent) + slack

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
            joined_word = "".join(t_text for t_text, _ in grp)
            is_numeric_word = bool(_NUMERIC_TOKEN_RE.fullmatch(joined_word.strip()))
            # If single non-numeric word exceeds max_w on an empty line, split by character; never split numeric figures!
            if grp_w > max_w + 0.01 and not is_numeric_word:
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
                and merged_segs[-1].color_ops == seg.color_ops
                and abs(merged_segs[-1].alpha - seg.alpha) < 0.01
            ):
                merged_segs[-1] = _StyledSegment(
                    text=merged_segs[-1].text + tok,
                    plan=seg.plan,
                    font_size_pt=seg.font_size_pt,
                    color_rgb=seg.color_rgb,
                    alpha=seg.alpha,
                    color_ops=seg.color_ops,
                )
            else:
                merged_segs.append(
                    _StyledSegment(tok, seg.plan, seg.font_size_pt, seg.color_rgb, seg.alpha, seg.color_ops)
                )

        line_w = sum(_measure_token(s.text, s) for s in merged_segs)
        max_fs = max((s.font_size_pt for s in merged_segs), default=default_seg.font_size_pt)
        ascent = max_fs * 0.78
        descent = max_fs * 0.24
        indent = (left_indent + first_line_indent) if l_idx == 0 else left_indent
        avail = max(12.0, (eff_right_margin - left_margin_x) - indent)
        base_left = left_margin_x + indent

        is_last = l_idx == len(lines_tokens) - 1
        justify_extra = 0.0
        if alignment == "right":
            x_start = eff_right_margin - line_w
        elif alignment == "center":
            x_start = (center_x if center_x is not None else (left_margin_x + right_margin_x) / 2.0) - line_w / 2.0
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
    mcid_language: str | None = None,
    edit_object_id: str | None = None,
) -> list[tuple[list[Any], Operator]]:
    """Build PDF content-stream operators for wrapped lines inside q ... BT ... ET ... Q."""
    ops: list[tuple[list[Any], Operator]] = []
    basis = _rotation_basis(geom.rotate)

    if mcid is not None:
        props = Dictionary(MCID=mcid)
        if mcid_language is not None:
            props[Name("/Lang")] = String(mcid_language)
        ops.append(([Name("/" + mcid_tag), props], Operator("BDC")))
    elif edit_object_id is not None:
        ops.append(([Name("/LedgerPDFObj"), Dictionary(Id=String(edit_object_id))], Operator("BDC")))

    ops.append(([], Operator("q")))
    ops.append(([], Operator("BT")))
    ops.append(([0], Operator("Tc")))
    ops.append(([0], Operator("Tw")))
    ops.append(([100], Operator("Tz")))
    ops.append(([0], Operator("Ts")))
    ops.append(([0], Operator("Tr")))

    last_font: str | None = None
    last_fs: float | None = None
    last_color_key: Any = None
    last_gs: str | None = None

    for wline in lines:
        if not wline.segments:
            continue
        ux, uy = _visual_pt_to_user(geom, user_unit, wline.left_x, wline.baseline_y)
        tm_dec = max(4, int(math.ceil(math.log10(max(user_unit, 1.0)))) + 3)
        tf_dec = max(3, int(math.ceil(math.log10(max(user_unit, 1.0)))) + 3)
        ops.append(([basis[0], basis[1], basis[2], basis[3], round(ux, tm_dec), round(uy, tm_dec)], Operator("Tm")))

        for seg in wline.segments:
            if not seg.text:
                continue
            if seg.plan.font_resource != last_font or abs(seg.font_size_pt - (last_fs or 0.0)) > 0.005:
                ops.append(([Name("/" + seg.plan.font_resource), round(seg.font_size_pt / user_unit, tf_dec)], Operator("Tf")))
                last_font = seg.plan.font_resource
                last_fs = seg.font_size_pt
            color_key = seg.color_ops if seg.color_ops else ("rg", seg.color_rgb)
            if color_key != last_color_key:
                if seg.color_ops:
                    for c_op, c_args in seg.color_ops:
                        pdf_args = [Name(a) if isinstance(a, str) and a.startswith("/") else round(float(a), 5) for a in c_args]
                        ops.append((pdf_args, Operator(c_op)))
                else:
                    ops.append(([round(seg.color_rgb[0], 4), round(seg.color_rgb[1], 4), round(seg.color_rgb[2], 4)], Operator("rg")))
                last_color_key = color_key
            gs_name = _ensure_alpha_extgstate(page_obj, seg.alpha)
            if gs_name != last_gs:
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


_PERSISTENT_STATE_OPS = frozenset({
    "Tf", "Tc", "Tw", "Tz", "TL", "Tr", "Ts",
    "rg", "RG", "g", "G", "k", "K", "cs", "CS", "sc", "scn", "SC", "SCN", "gs", "w",
})

_INLINE_IMAGE_CLS = getattr(pikepdf, "ContentStreamInlineImage", None)
_NON_TEXT_PAINTING_OPS = frozenset({
    "Do", "sh",
    "S", "s", "f", "F", "f*", "B", "B*", "b", "b*",
    "BI", "ID", "EI", "INLINE IMAGE",
})
_TEXT_DRAW_OPS = frozenset({"Tj", "TJ", "'", '"'})
_TEXT_POSITION_OPS = frozenset({"Tm", "Td", "TD", "T*"})
_SPLITTABLE_TEXT_OPS = _PERSISTENT_STATE_OPS | _TEXT_POSITION_OPS | _TEXT_DRAW_OPS | {"BDC", "BMC", "EMC"}
# Paragraph replacement emits fill-only text. Inspection already refuses stroked text.
_SAFE_INHERITED_GS_KEYS = frozenset({
    "/Type", "/ca", "/CA", "/SA", "/AIS", "/TK", "/BM", "/SMask", "/LC", "/LJ", "/LW", "/ML",
})


def _resolve_inherited_resources_readonly(page_obj: Dictionary) -> Dictionary:
    """Return page_obj's /Resources dict, merging inherited entries without mutating page_obj."""
    local_res = page_obj.get(Name("/Resources")) if Name("/Resources") in page_obj else None
    if isinstance(local_res, Dictionary):
        return local_res
    res = Dictionary()
    cur: Any = page_obj.get(Name("/Parent"))
    seen: set[tuple[int, int]] = set()
    chain: list[Dictionary] = []
    while isinstance(cur, Dictionary):
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        pres = cur.get(Name("/Resources"))
        if isinstance(pres, Dictionary):
            chain.append(pres)
        cur = cur.get(Name("/Parent"))
    for pres in reversed(chain):
        for k, v in pres.items():
            if k not in res:
                res[k] = v
    return res


def _bdc_props_dict(args: Any, page_resources: Dictionary | None) -> Dictionary | None:
    if len(args) < 2:
        return None
    if isinstance(args[1], Dictionary):
        return args[1]
    if isinstance(args[1], Name) and isinstance(page_resources, Dictionary):
        ptbl = page_resources.get(Name("/Properties"))
        if isinstance(ptbl, Dictionary):
            resolved = ptbl.get(args[1])
            if isinstance(resolved, Dictionary):
                return resolved
    return None


def _is_painting_op(args: Any, operator: Any) -> bool:
    """Return True if a content-stream instruction paints text, vector, shading, XObject, or inline image."""
    oname = str(operator)
    if oname in _NON_TEXT_PAINTING_OPS:
        return True
    if _INLINE_IMAGE_CLS is not None and any(isinstance(a, _INLINE_IMAGE_CLS) for a in args):
        return True
    if oname in ("Tj", "'"):
        return bool(args and isinstance(args[0], (bytes, String)) and len(bytes(args[0])) > 0)
    if oname == '"':
        return bool(len(args) >= 3 and isinstance(args[2], (bytes, String)) and len(bytes(args[2])) > 0)
    if oname == "TJ":
        return bool(
            args
            and isinstance(args[0], Array)
            and any(isinstance(it, (bytes, String)) and len(bytes(it)) > 0 for it in args[0])
        )
    return False


def _is_identity_ctm(ctm: list[float] | tuple[float, ...]) -> bool:
    return (
        abs(ctm[0] - 1.0) <= 1e-6
        and abs(ctm[1]) <= 1e-6
        and abs(ctm[2]) <= 1e-6
        and abs(ctm[3] - 1.0) <= 1e-6
        and abs(ctm[4]) <= 1e-4
        and abs(ctm[5]) <= 1e-4
    )


def _is_safe_inherited_gs(gs_name_obj: Any, page_resources: Dictionary | None) -> bool:
    """Return True if gs sets no non-default blend mode, soft mask, or unknown state that would affect replacement text."""
    if not isinstance(gs_name_obj, Name) or not isinstance(page_resources, Dictionary):
        return False
    ext = page_resources.get(Name("/ExtGState"))
    if not isinstance(ext, Dictionary):
        return False
    gs = ext.get(gs_name_obj)
    if not isinstance(gs, Dictionary):
        return False
    for key, val in gs.items():
        kstr = str(key)
        if kstr not in _SAFE_INHERITED_GS_KEYS:
            return False
        if kstr == "/BM" and val not in (Name("/Normal"), Name("/Compatible")):
            return False
        if kstr == "/SMask" and val != Name("/None"):
            return False
    return True


@dataclass
class _StreamExecState:
    ctm: list[float]
    clip_rects_user: list[list[tuple[float, float]]]
    nonrect_clip: bool
    pending_clip: bool
    pending_rect: list[tuple[float, float]] | None
    pending_complex: bool
    unsafe_gs: bool
    leading: float
    line_width: float
    q_stack: list[tuple[list[float], list[list[tuple[float, float]]], bool, bool, float, float]]
    mc_stack: list[tuple[str, int | None, str | None]]
    in_bt: bool
    tlm: list[float]
    tlm_known: bool
    tm_known: bool


@dataclass(frozen=True)
class _OpStateSnap:
    ctm: tuple[float, ...]
    clip_rects_user: tuple[tuple[tuple[float, float], ...], ...]
    nonrect_clip: bool
    pending_clip: bool
    unsafe_gs: bool
    mc_stack: tuple[tuple[str, int | None, str | None], ...]
    in_bt: bool
    tlm: tuple[float, ...]
    tlm_known: bool
    tm_known: bool


def _new_stream_exec_state() -> _StreamExecState:
    return _StreamExecState(
        ctm=[1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        clip_rects_user=[],
        nonrect_clip=False,
        pending_clip=False,
        pending_rect=None,
        pending_complex=False,
        unsafe_gs=False,
        leading=0.0,
        line_width=1.0,
        q_stack=[],
        mc_stack=[],
        in_bt=False,
        tlm=[1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        tlm_known=True,
        tm_known=True,
    )


def _snap_state(st: _StreamExecState) -> _OpStateSnap:
    return _OpStateSnap(
        ctm=tuple(st.ctm),
        clip_rects_user=tuple(tuple(rect) for rect in st.clip_rects_user),
        nonrect_clip=st.nonrect_clip,
        pending_clip=st.pending_clip,
        unsafe_gs=st.unsafe_gs,
        mc_stack=tuple(st.mc_stack),
        in_bt=st.in_bt,
        tlm=tuple(st.tlm),
        tlm_known=st.tlm_known,
        tm_known=st.tm_known,
    )


def _step_stream_state(
    st: _StreamExecState,
    args: Any,
    operator: Any,
    page_resources: Dictionary | None,
) -> None:
    oname = str(operator)
    if oname in ("m", "l", "c", "v", "y") or (oname == "re" and len(args) != 4):
        st.pending_complex = True

    if oname == "q":
        st.q_stack.append((list(st.ctm), list(st.clip_rects_user), st.nonrect_clip, st.unsafe_gs, st.leading, st.line_width))
    elif oname == "Q":
        if st.q_stack:
            st.ctm, st.clip_rects_user, st.nonrect_clip, st.unsafe_gs, st.leading, st.line_width = st.q_stack.pop()
    elif oname == "cm" and len(args) == 6:
        st.ctm = _mat_mul([_num(x) for x in args], st.ctm)
    elif oname == "re" and len(args) == 4:
        if st.pending_rect is not None or st.pending_clip:
            st.pending_complex = True
        rx, ry, rw, rh = (_num(args[0]), _num(args[1]), _num(args[2]), _num(args[3]))
        st.pending_rect = [
            _transform_pt(st.ctm, px, py)
            for px, py in ((rx, ry), (rx + rw, ry), (rx + rw, ry + rh), (rx, ry + rh))
        ]
    elif oname in ("W", "W*"):
        st.pending_clip = True
    elif oname in ("n", "S", "s", "f", "F", "f*", "B", "B*", "b", "b*"):
        if st.pending_clip:
            if st.pending_complex or st.pending_rect is None:
                st.nonrect_clip = True
            else:
                st.clip_rects_user.append(st.pending_rect)
        st.pending_clip = False
        st.pending_rect = None
        st.pending_complex = False
    elif oname == "gs" and len(args) == 1:
        if not _is_safe_inherited_gs(args[0], page_resources):
            st.unsafe_gs = True
        ext = page_resources.get(Name("/ExtGState")) if page_resources is not None else None
        gs = ext.get(args[0]) if isinstance(ext, Dictionary) and isinstance(args[0], Name) else None
        if isinstance(gs, Dictionary) and Name("/LW") in gs:
            st.line_width = _num(gs[Name("/LW")], st.line_width)
    elif oname == "w" and len(args) == 1:
        st.line_width = _num(args[0], st.line_width)
    elif oname == "BMC":
        tag = str(args[0]).lstrip("/") if args else ""
        st.mc_stack.append((tag, None, None))
    elif oname == "BDC":
        tag = str(args[0]).lstrip("/") if args else ""
        props = _bdc_props_dict(args, page_resources)
        mcid_val: int | None = None
        ledger_id: str | None = None
        if props is not None:
            if Name("/MCID") in props:
                raw_m = props[Name("/MCID")]
                if isinstance(raw_m, int) and not isinstance(raw_m, bool) and raw_m >= 0:
                    mcid_val = int(raw_m)
            if tag == "LedgerPDFObj" and Name("/Id") in props:
                ledger_id = str(props[Name("/Id")])
        st.mc_stack.append((tag, mcid_val, ledger_id))
    elif oname == "EMC":
        if st.mc_stack:
            st.mc_stack.pop()
    elif oname == "TL" and len(args) == 1:
        st.leading = _num(args[0], 0.0)
    elif oname == "BT":
        st.in_bt = True
        st.tlm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        st.tlm_known = True
        st.tm_known = True
    elif oname == "ET":
        st.in_bt = False
    elif oname == "Tm" and len(args) == 6:
        st.tlm = [_num(x) for x in args]
        st.tlm_known = True
        st.tm_known = True
    elif oname == "Td" and len(args) == 2:
        st.tlm = _mat_mul([1.0, 0.0, 0.0, 1.0, _num(args[0]), _num(args[1])], st.tlm)
        st.tm_known = st.tlm_known
    elif oname == "TD" and len(args) == 2:
        tx, ty = _num(args[0]), _num(args[1])
        st.leading = -ty
        st.tlm = _mat_mul([1.0, 0.0, 0.0, 1.0, tx, ty], st.tlm)
        st.tm_known = st.tlm_known
    elif oname == "T*":
        st.tlm = _mat_mul([1.0, 0.0, 0.0, 1.0, 0.0, -st.leading], st.tlm)
        st.tm_known = st.tlm_known
    elif oname in ("'", '"'):
        st.tlm = _mat_mul([1.0, 0.0, 0.0, 1.0, 0.0, -st.leading], st.tlm)
        st.tm_known = False
    elif oname in ("Tj", "TJ"):
        st.tm_known = False


def _is_safe_insert_state(
    snap: _OpStateSnap,
    target_urect: tuple[float, float, float, float] | None,
) -> bool:
    """Return True if replacement operators emitted in page user space can safely be inserted at snap."""
    if not _is_identity_ctm(snap.ctm):
        return False
    if snap.unsafe_gs or snap.pending_clip or snap.nonrect_clip:
        return False
    if snap.clip_rects_user:
        if target_urect is None:
            return False
        if not all(_clip_contains_box(list(rect), target_urect) for rect in snap.clip_rects_user):
            return False
    for tag, mcid_val, _ledger_id in snap.mc_stack:
        if mcid_val is not None or tag in ("Artifact", "LedgerPDFObj"):
            return False
    return True


def _undo_transform(
    snap: _OpStateSnap, target_urect: tuple[float, float, float, float] | None
) -> list[float] | None:
    """The transform back to page coordinates, when that is all that keeps snap from being a safe place."""
    a, b, c, d, e, f = snap.ctm
    det = a * d - b * c
    if abs(det) < 1e-8 or not _is_safe_insert_state(replace(snap, ctm=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)), target_urect):
        return None
    matrix = (d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det)
    inverse = [round(value, 8) for value in matrix]
    return inverse if _is_identity_ctm(_mat_mul(inverse, snap.ctm)) else None


def _covered_later(model: PageModel, target_runs: list[TextRun], area: Rect) -> bool:
    """Whether anything drawn after the text may touch the area."""
    if model.unlisted_drawing:
        return True
    last = max((run.stream_index, run.op_start) for run in target_runs)
    return any(
        (item.stream_index, item.form_chain[0][0] if item.form_chain else item.op_start) > last
        and item.bbox_visual.intersects(area)
        for item in (*model.images, *model.vectors)
    )


def _stroke_interiors(
    page_obj: Dictionary, vectors: list[VectorObject], geom: PageGeom, user_unit: float
) -> dict[str, Rect]:
    """Find the unpainted interiors of single, axis-aligned stroked rectangles."""
    candidates = {
        (item.stream_index, item.op_end - 1): item for item in vectors
        if item.paint_op in ("S", "s") and not item.form_chain
    }
    if not candidates:
        return {}
    contents = page_obj.get(Name("/Contents"))
    streams = [contents] if isinstance(contents, Stream) else [s for s in contents if isinstance(s, Stream)]
    resources = _resolve_inherited_resources_readonly(page_obj)
    state = _new_stream_exec_state()
    interiors: dict[str, Rect] = {}
    last_paint = max(candidates)
    for stream_index, stream in enumerate(streams[: last_paint[0] + 1]):
        for op_index, (args, operator) in enumerate(pikepdf.parse_content_stream(stream)):
            key = (stream_index, op_index)
            if key > last_paint:
                break
            item = candidates.get(key)
            corners = state.pending_rect
            if item is not None and corners is not None and not state.pending_complex:
                (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
                if (x0 == x1 and y1 == y2 and x2 == x3 and y3 == y0) or (
                    y0 == y1 and x1 == x2 and y2 == y3 and x3 == x0
                ):
                    a, b, c, d, *_ = state.ctm
                    half_width = user_unit * abs(state.line_width) / 2
                    dx, dy = half_width * math.hypot(a, c), half_width * math.hypot(b, d)
                    if geom.rotate % 180:
                        dx, dy = dy, dx
                    # Leave room for hairlines and stroke adjustment.
                    dx, dy = max(0.5, dx), max(0.5, dy)
                    box = item.bbox_visual
                    if box.width > 2 * dx and box.height > 2 * dy:
                        interiors[item.id] = Rect(box.left + dx, box.top + dy, box.right - dx, box.bottom - dy)
            _step_stream_state(state, args, operator, resources)
    return interiors


def _state_ops_of_empty_block(ops: list[tuple[list[Any], Operator]]) -> list[tuple[list[Any], Operator]]:
    """What a marked block without content must leave behind: colors, transforms and q/Q for later text."""
    out: list[tuple[list[Any], Operator]] = []
    in_text = False
    for args, operator in ops:
        name = str(operator)
        if name in ("BT", "ET"):
            in_text = name == "BT"
        elif name in ("BDC", "BMC", "EMC") or (in_text and name not in _PERSISTENT_STATE_OPS):
            continue
        elif name == "Q" and out and str(out[-1][1]) == "q":
            out.pop()
        else:
            out.append((args, operator))
    return out


def _tightened_by(para: Paragraph) -> float:
    """How far kerning pulls in the widest line. New text is laid out without it and needs that room."""
    widest = max(para.lines, key=lambda line: line.bbox_visual.width)
    glyphs = [glyph for run in widest.runs for glyph in run.glyphs]
    while glyphs and glyphs[-1].char.isspace():
        glyphs.pop()
    if not glyphs:
        return 0.0
    drawn = glyphs[-1].origin_visual[0] + glyphs[-1].advance_visual - glyphs[0].origin_visual[0]
    return min(max(0.0, sum(glyph.advance_visual for glyph in glyphs) - drawn), para.font_size_pt)


def _figure_in_right_edge_column(para: Paragraph, model: PageModel) -> bool:
    """Recognize right alignment for amounts on pages with an open transform."""
    # Inspection sets center_x on paragraphs affected by an open stream transform.
    if len(para.lines) != 1 or para.center_x is None or not _AMOUNT_WITH_CENTS_RE.fullmatch(para.text.strip()):
        return False
    box = para.bbox_visual
    others = [line for line in model.lines if line.id != para.lines[0].id]
    return any(
        abs(other.bbox_visual.right - box.right) <= 1.0
        and abs(other.bbox_visual.left - box.left) > 1.0
        and _AMOUNT_WITH_CENTS_RE.fullmatch(other.text.strip())
        for other in others
    ) and not any(
        abs(other.bbox_visual.left - box.left) <= 1.0 and abs(other.bbox_visual.right - box.right) > 1.0
        for other in others
    )


def _extract_persistent_ops(
    ops: list[tuple[list[Any], Operator]],
    start: int,
    end: int,
    *,
    rel_q_only: bool = False,
) -> list[tuple[list[Any], Operator]]:
    """Extract graphics/text-state operators in [start, end] that persist past the removed block."""
    out: list[tuple[list[Any], Operator]] = []
    rel_q = 0
    for idx in range(start, end + 1):
        args, operator = ops[idx]
        oname = str(operator)
        if oname == "q":
            rel_q += 1
            continue
        if oname == "Q":
            rel_q -= 1
            continue
        if rel_q_only and rel_q != 0:
            continue
        if oname in _PERSISTENT_STATE_OPS:
            out.append((args, operator))
        elif oname == "TD" and len(args) == 2:
            out.append(([-_num(args[1])], Operator("TL")))
        elif oname == '"' and len(args) >= 2:
            out.append(([args[0]], Operator("Tw")))
            out.append(([args[1]], Operator("Tc")))
    return out


def _neutralize_single_target_op(
    args: Any,
    oname: str,
    run: TextRun,
) -> list[tuple[list[Any], Operator]]:
    """Return neutral advance/state ops replacing one target text-showing op inside a shared BT..ET."""
    out: list[tuple[list[Any], Operator]] = []
    adv_pt = sum(g.advance_visual for g in run.glyphs)
    scale = max(1e-4, run.font_size_pt * max(0.01, run.horiz_scale))
    tj_adv = round(-adv_pt * 1000.0 / scale, 2)
    if oname in ("Tj", "TJ"):
        if abs(tj_adv) > 0.01:
            out.append(([Array([tj_adv])], Operator("TJ")))
    elif oname == "'":
        out.append(([], Operator("T*")))
        if abs(tj_adv) > 0.01:
            out.append(([Array([tj_adv])], Operator("TJ")))
    elif oname == '"':
        out.append(([args[0]], Operator("Tw")))
        out.append(([args[1]], Operator("Tc")))
        out.append(([], Operator("T*")))
        if abs(tj_adv) > 0.01:
            out.append(([Array([tj_adv])], Operator("TJ")))
    return out


def _find_exclusive_mcid_blocks(
    ops: list[tuple[list[Any], Operator]],
    page_resources: Dictionary | None,
    target_mcid: int,
    target_op_indices: dict[int, TextRun],
) -> list[tuple[int, int, bool]]:
    """Return [(mc_start, mc_end, inside_bt), ...] for balanced, exclusively-target BDC..EMC blocks of target_mcid."""
    results: list[tuple[int, int, bool]] = []
    in_bt = False
    active_start: int | None = None
    active_depth = 0
    active_inside_bt = False
    active_rel_q = 0
    active_min_q = 0
    active_bt_depth = 0
    active_bt_crossed = False
    active_has_foreign_paint = False

    for idx, (args, operator) in enumerate(ops):
        oname = str(operator)
        if active_start is None:
            if oname == "BT":
                in_bt = True
            elif oname == "ET":
                in_bt = False
            elif oname == "BDC":
                props = _bdc_props_dict(args, page_resources)
                if props is not None and Name("/MCID") in props:
                    raw_m = props[Name("/MCID")]
                    if isinstance(raw_m, int) and not isinstance(raw_m, bool) and int(raw_m) == target_mcid:
                        active_start = idx
                        active_depth = 1
                        active_inside_bt = in_bt
                        active_rel_q = 0
                        active_min_q = 0
                        active_bt_depth = 0
                        active_bt_crossed = False
                        active_has_foreign_paint = False
        else:
            if oname in ("BDC", "BMC"):
                active_depth += 1
            elif oname == "EMC":
                active_depth -= 1
                if active_depth == 0:
                    q_balanced = active_rel_q == 0 and active_min_q >= 0
                    bt_balanced = (not active_bt_crossed) and active_bt_depth == 0
                    if q_balanced and bt_balanced and not active_has_foreign_paint:
                        results.append((active_start, idx, active_inside_bt))
                    active_start = None
            elif oname == "q":
                active_rel_q += 1
            elif oname == "Q":
                active_rel_q -= 1
                if active_rel_q < active_min_q:
                    active_min_q = active_rel_q
            elif oname == "BT":
                if active_inside_bt:
                    active_bt_crossed = True
                active_bt_depth += 1
                in_bt = True
            elif oname == "ET":
                if active_bt_depth == 0:
                    active_bt_crossed = True
                else:
                    active_bt_depth -= 1
                in_bt = False
            elif _is_painting_op(args, operator) and idx not in target_op_indices:
                active_has_foreign_paint = True

    return results


def _find_deferred_safe_q(
    ops: list[tuple[list[Any], Operator]],
    snaps_after: list[_OpStateSnap],
    start_idx: int,
    target_op_indices: dict[int, TextRun],
    target_urect: tuple[float, float, float, float] | None,
) -> int | None:
    """Find the first Q at or after start_idx that restores a safe insert state with no intervening non-target paint."""
    for idx in range(start_idx, len(ops)):
        args, operator = ops[idx]
        oname = str(operator)
        if oname == "Q":
            if not snaps_after[idx].in_bt and _is_safe_insert_state(snaps_after[idx], target_urect):
                return idx
        elif _is_painting_op(args, operator) and idx not in target_op_indices:
            return None
    return None


def neutralize_runs_in_page_streams(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    target_runs: list[TextRun],
    append_ops: list[tuple[list[Any], Operator]] | None = None,
    *,
    preserve_marked_content: bool = False,
    target_mcid: int | None = None,
    target_urect: tuple[float, float, float, float] | None = None,
    artifact_urect: tuple[float, float, float, float] | None = None,
    covered_later: bool = False,
) -> None:
    """Surgically remove or neutralize target runs' operators while keeping all other runs identical.

    When append_ops is supplied and a graphics-state-safe in-place position exists at the first
    target run's location, replacement operators are spliced in place to preserve paint and logical
    extraction order across PDFium, raw Poppler, and tagged marked-content sequences.
    """
    by_stream: dict[int, list[TextRun]] = {}
    for r in target_runs:
        if r.form_chain:
            raise NativeEditRefusal("UNSUPPORTED_FORM_XOBJECT", "Text inside nested Form XObjects cannot be rewritten directly.")
        if not r.editable:
            reason = r.refusal_reason or "Text run cannot be edited safely."
            if "multiple content streams" in reason:
                raise NativeEditRefusal("CROSS_STREAM_TEXT_UNSUPPORTED", reason)
            raise NativeEditRefusal("PARAGRAPH_UNEDITABLE", reason)
        by_stream.setdefault(r.stream_index, []).append(r)

    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        streams: list[Stream] = []
    elif isinstance(contents_obj, Array):
        if _is_contents_array_shared(pdf, page_obj, contents_obj):
            contents_obj = Array(list(contents_obj))
            page_obj[Name("/Contents")] = contents_obj
        streams = [s for s in contents_obj if isinstance(s, Stream)]
    elif isinstance(contents_obj, Stream):
        streams = [contents_obj]
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Page /Contents is invalid.")

    if not streams and append_ops:
        s = pdf.make_stream(pikepdf.unparse_content_stream(append_ops))
        page_obj[Name("/Contents")] = s
        return

    page_resources = _resolve_inherited_resources_readonly(page_obj)
    insert_stream_idx = min(by_stream.keys()) if (append_ops and by_stream) else -1
    max_stream_idx = max(by_stream.keys()) if by_stream else -1

    # Advance execution state across streams preceding insert_stream_idx so CTM/clip/MCID state is exact.
    exec_state = _new_stream_exec_state()
    if insert_stream_idx > 0:
        for pre_idx in range(min(insert_stream_idx, len(streams))):
            pre_ops = pikepdf.parse_content_stream(streams[pre_idx])
            for args, operator in pre_ops:
                _step_stream_state(exec_state, args, operator, page_resources)

    # Browsers scale the whole page once and never undo it. New text is in page coordinates, so
    # adding it after such a transform would scale it again.
    leaves_transform = False
    if append_ops:
        end_state = _new_stream_exec_state()
        for stream in streams[: max_stream_idx + 1]:
            for args, operator in pikepdf.parse_content_stream(stream):
                _step_stream_state(end_state, args, operator, page_resources)
        leaves_transform = not _is_identity_ctm(end_state.ctm)

    for s_idx in sorted(by_stream.keys()):
        s_runs = by_stream[s_idx]
        if not 0 <= s_idx < len(streams):
            continue
        stream = streams[s_idx]
        if _is_stream_shared_across_pages(pdf, page_obj, stream):
            cloned = pdf.make_stream(stream.read_bytes())
            streams[s_idx] = cloned
            if isinstance(contents_obj, Array):
                contents_obj[s_idx] = cloned
            else:
                page_obj[Name("/Contents")] = cloned
            stream = cloned

        ops = pikepdf.parse_content_stream(stream)
        target_op_indices = {r.op_start: r for r in s_runs}

        # Group by BT..ET blocks to drop drawing/positioning ops when all drawing ops in it are target runs,
        # while retaining persistent graphics/text-state operators so subsequent BT blocks are never corrupted.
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
                if str(ops[idx][1]) in _TEXT_DRAW_OPS
            ]
            if draw_ops and all(idx in target_op_indices for idx in draw_ops):
                drop_ranges.append((b_start, b_end))

        # Plan in-place splice for the first stream containing target runs.
        replace_mc_range: tuple[int, int] | None = None
        suppress_mc_ranges: list[tuple[int, int]] = []
        insert_after_idx: int | None = None
        insert_at_dropped_bt: tuple[int, int] | None = None
        split_bt_plan: dict[str, Any] | None = None
        in_place_planned = False

        if append_ops is not None and s_idx == insert_stream_idx and target_op_indices:
            snaps_before: list[_OpStateSnap] = []
            snaps_after: list[_OpStateSnap] = []
            cur_st = exec_state
            for args, operator in ops:
                snaps_before.append(_snap_state(cur_st))
                _step_stream_state(cur_st, args, operator, page_resources)
                snaps_after.append(_snap_state(cur_st))

            first_target_idx = min(target_op_indices.keys())
            target_mc_blocks = (
                _find_exclusive_mcid_blocks(ops, page_resources, target_mcid, target_op_indices)
                if target_mcid is not None
                else []
            )
            enclosing_mc = next(
                ((ms, me, in_bt) for ms, me, in_bt in target_mc_blocks if ms <= first_target_idx <= me),
                None,
            )
            enclosing_bt = next(
                ((bs, be) for bs, be in bt_blocks if bs <= first_target_idx <= be),
                None,
            )
            enclosing_drop_bt = next(
                ((bs, be) for bs, be in drop_ranges if bs <= first_target_idx <= be),
                None,
            )

            # Case 1: Tagged edit with exclusively-target BDC..EMC outside BT..ET.
            if enclosing_mc is not None and not enclosing_mc[2]:
                mc_start, mc_end, _ = enclosing_mc
                if _is_safe_insert_state(snaps_before[mc_start], target_urect):
                    replace_mc_range = (mc_start, mc_end)
                    in_place_planned = True
                elif (undo := _undo_transform(snaps_before[mc_start], target_urect)) and all(
                    str(operator) in _PERSISTENT_STATE_OPS
                    for _args, operator in _state_ops_of_empty_block(ops[mc_start : mc_end + 1])
                ):
                    append_ops = [([], Operator("q")), (undo, Operator("cm")), *append_ops, ([], Operator("Q"))]
                    replace_mc_range = (mc_start, mc_end)
                    in_place_planned = True
                else:
                    q_idx = _find_deferred_safe_q(ops, snaps_after, mc_end + 1, target_op_indices, target_urect)
                    if q_idx is not None:
                        suppress_mc_ranges.append((mc_start, mc_end))
                        insert_after_idx = q_idx
                        in_place_planned = True

            # Case 2: First target run is inside a completely dropped BT..ET block.
            elif enclosing_drop_bt is not None:
                b_start, b_end = enclosing_drop_bt
                st_b = snaps_before[b_start]
                # Chromium can close enclosing graphics states before closing its marked block.
                # Replace only the text object and keep the original BDC, EMC, and Q operators.
                keep_nonstruct = (
                    preserve_marked_content and enclosing_mc is None and target_mcid is not None
                    and st_b.mc_stack == (("NonStruct", target_mcid, None),)
                )
                keep_artifact = (
                    target_mcid is None and artifact_urect is not None
                    and st_b.mc_stack == (("Artifact", None, None),)
                )
                undo = None
                if (
                    leaves_transform
                    and (keep_nonstruct or keep_artifact)
                    and not snaps_after[b_end].unsafe_gs
                    and len(by_stream) == 1
                    and all(b_start < idx < b_end for idx in target_op_indices)
                    and all(
                        str(operator) in _PERSISTENT_STATE_OPS | _TEXT_POSITION_OPS | _TEXT_DRAW_OPS
                        for _args, operator in ops[b_start + 1 : b_end]
                    )
                ):
                    # An artifact stays in the exact clip already checked during layout.
                    undo = _undo_transform(replace(st_b, mc_stack=()), artifact_urect if keep_artifact else target_urect)
                if undo is not None:
                    replacement = append_ops[1:-1] if keep_nonstruct else append_ops
                    append_ops = [([], Operator("q")), (undo, Operator("cm")), *replacement, ([], Operator("Q"))]
                    insert_at_dropped_bt = (b_start, b_end)
                    in_place_planned = True
                elif _is_safe_insert_state(st_b, target_urect):
                    insert_at_dropped_bt = (b_start, b_end)
                    if enclosing_mc is not None and b_start <= enclosing_mc[0] and enclosing_mc[1] <= b_end:
                        suppress_mc_ranges.append((enclosing_mc[0], enclosing_mc[1]))
                    in_place_planned = True
                else:
                    # EDR-18: If inside an invertible scaled q <cm> block with no clip/unsafe gs,
                    # splice in-place using q <inv_ctm> cm ... Q so reading order is preserved!
                    a, b_, c, d, e, f = st_b.ctm
                    det = a * d - b_ * c
                    clip_ok = (not st_b.nonrect_clip) and (not st_b.pending_clip) and (
                        target_urect is None or all(_clip_contains_box(cr, target_urect) for cr in st_b.clip_rects_user)
                    )
                    if (not st_b.unsafe_gs) and clip_ok and abs(det) > 1e-8 and len(st_b.mc_stack) == 0:
                        inv = [d / det, -b_ / det, -c / det, a / det, (c * f - d * e) / det, (b_ * e - a * f) / det]
                        wrapped = [([], Operator("q")), ([round(v, 8) for v in inv], Operator("cm"))] + list(append_ops) + [([], Operator("Q"))]
                        append_ops = wrapped
                        insert_at_dropped_bt = (b_start, b_end)
                        if enclosing_mc is not None and b_start <= enclosing_mc[0] and enclosing_mc[1] <= b_end:
                            suppress_mc_ranges.append((enclosing_mc[0], enclosing_mc[1]))
                        in_place_planned = True
                    else:
                        q_idx = _find_deferred_safe_q(ops, snaps_after, b_end + 1, target_op_indices, target_urect)
                        if q_idx is not None:
                            insert_after_idx = q_idx
                            if enclosing_mc is not None and b_start <= enclosing_mc[0] and enclosing_mc[1] <= b_end:
                                suppress_mc_ranges.append((enclosing_mc[0], enclosing_mc[1]))
                            in_place_planned = True

            # Case 3: First target run is inside a shared BT..ET block.
            elif enclosing_bt is not None:
                b_start, b_end = enclosing_bt
                bt_mc_depth = len(snaps_before[b_start].mc_stack)
                undo = None
                if leaves_transform and not _is_identity_ctm(snaps_before[b_start].ctm) and all(
                    str(operator) in _SPLITTABLE_TEXT_OPS for _args, operator in ops[b_start + 1 : b_end]
                ):
                    undo = _undo_transform(snaps_before[b_start], target_urect)
                if undo is not None or _is_safe_insert_state(snaps_before[b_start], target_urect):
                    split_start: int | None = None
                    split_end: int | None = None
                    if enclosing_mc is not None and b_start < enclosing_mc[0] and enclosing_mc[1] < b_end:
                        # Subcase 3a: Tagged BDC..EMC inside a shared BT..ET.
                        if (
                            len(snaps_before[enclosing_mc[0]].mc_stack) == bt_mc_depth
                            and len(snaps_after[enclosing_mc[1]].mc_stack) == bt_mc_depth
                            and (undo is not None or _is_safe_insert_state(snaps_before[enclosing_mc[0]], target_urect))
                        ):
                            split_start, split_end = enclosing_mc[0], enclosing_mc[1]
                    elif target_mcid is None:
                        # Subcase 3b: Untagged contiguous target run(s) inside a shared BT..ET.
                        if (
                            len(snaps_before[first_target_idx].mc_stack) == bt_mc_depth
                            and (undo is not None or _is_safe_insert_state(snaps_before[first_target_idx], target_urect))
                        ):
                            split_start = first_target_idx
                            split_end = first_target_idx
                            # Extend split_end across contiguous target runs (and intervening positioning/state ops).
                            scan = first_target_idx + 1
                            while scan < b_end:
                                scan_name = str(ops[scan][1])
                                if scan in target_op_indices:
                                    split_end = scan
                                    scan += 1
                                    continue
                                if scan_name in ("BDC", "BMC", "EMC") or scan_name in _TEXT_DRAW_OPS:
                                    break
                                # Look ahead for another target op before any non-target draw or MC op.
                                nxt_target = None
                                for look in range(scan + 1, b_end):
                                    lname = str(ops[look][1])
                                    if look in target_op_indices:
                                        nxt_target = look
                                        break
                                    if lname in ("BDC", "BMC", "EMC") or lname in _TEXT_DRAW_OPS:
                                        break
                                if nxt_target is not None:
                                    split_end = nxt_target
                                    scan = nxt_target + 1
                                else:
                                    break

                    if split_start is not None and split_end is not None:
                        has_prefix_draw = any(
                            str(ops[i][1]) in _TEXT_DRAW_OPS and i not in target_op_indices
                            for i in range(b_start + 1, split_start)
                        )
                        has_suffix_draw = any(
                            str(ops[i][1]) in _TEXT_DRAW_OPS and i not in target_op_indices
                            for i in range(split_end + 1, b_end)
                        )
                        can_split = undo is None or (
                            _undo_transform(snaps_after[split_end], target_urect) is not None
                            and not any(split_end < i < b_end for i in target_op_indices)
                        )
                        restore_ops: list[tuple[list[Any], Operator]] = []
                        if has_suffix_draw:
                            first_suffix_op = next(
                                (
                                    k
                                    for k in range(split_end + 1, b_end)
                                    if str(ops[k][1]) in ("Tm", "Td", "TD", "T*", "Tj", "TJ", "'", '"')
                                ),
                                None,
                            )
                            if first_suffix_op is not None:
                                fs_name = str(ops[first_suffix_op][1])
                                if fs_name == "Tm":
                                    pass
                                elif fs_name in ("Td", "TD", "T*", "'", '"'):
                                    if snaps_after[split_end].tlm_known:
                                        restore_ops.append(
                                            ([round(v, 6) for v in snaps_after[split_end].tlm], Operator("Tm"))
                                        )
                                    else:
                                        can_split = False
                                else:
                                    # A shared line under an open transform needs explicit suffix positioning.
                                    if undo is None and snaps_before[split_start].tm_known and snaps_after[split_end].tlm_known:
                                        restore_ops.append(
                                            ([round(v, 6) for v in snaps_after[split_end].tlm], Operator("Tm"))
                                        )
                                        last_tlm_pos = split_start
                                        for k in range(split_start, split_end + 1):
                                            if str(ops[k][1]) in ("Tm", "Td", "TD", "T*", "'", '"'):
                                                last_tlm_pos = k
                                        for k in range(last_tlm_pos, split_end + 1):
                                            if k in target_op_indices:
                                                run_k = target_op_indices[k]
                                                adv_pt = sum(g.advance_visual for g in run_k.glyphs)
                                                scale = max(1e-4, run_k.font_size_pt * max(0.01, run_k.horiz_scale))
                                                tj_adv = round(-adv_pt * 1000.0 / scale, 2)
                                                if abs(tj_adv) > 0.01:
                                                    restore_ops.append(([Array([tj_adv])], Operator("TJ")))
                                    else:
                                        can_split = False

                        if can_split:
                            if undo is not None:
                                append_ops = [([], Operator("q")), (undo, Operator("cm")), *append_ops, ([], Operator("Q"))]
                            split_bt_plan = {
                                "b_start": b_start,
                                "b_end": b_end,
                                "split_start": split_start,
                                "split_end": split_end,
                                "has_prefix_draw": has_prefix_draw,
                                "has_suffix_draw": has_suffix_draw,
                                "restore_ops": restore_ops,
                            }
                            in_place_planned = True

                # Retain the existing fallback for pages that restore the transform.
                if not in_place_planned and not leaves_transform:
                    if _is_safe_insert_state(snaps_after[b_end], target_urect):
                        insert_after_idx = b_end
                        in_place_planned = True
                    else:
                        q_idx = _find_deferred_safe_q(ops, snaps_after, b_end + 1, target_op_indices, target_urect)
                        if q_idx is not None:
                            insert_after_idx = q_idx
                            in_place_planned = True

        def in_dropped_bt(idx: int) -> bool:
            return any(a <= idx <= b for a, b in drop_ranges)

        def in_suppressed_mc(idx: int) -> bool:
            return any(a <= idx <= b for a, b in suppress_mc_ranges)

        new_ops: list[tuple[list[Any], Operator]] = []
        idx = 0
        n_ops = len(ops)
        while idx < n_ops:
            if replace_mc_range is not None and idx == replace_mc_range[0]:
                mc_start, mc_end = replace_mc_range
                new_ops.extend(_extract_persistent_ops(ops, mc_start, mc_end, rel_q_only=True))
                if append_ops is not None:
                    new_ops.extend(append_ops)
                    append_ops = None
                idx = mc_end + 1
                continue

            if split_bt_plan is not None and idx == split_bt_plan["b_start"]:
                b_start = split_bt_plan["b_start"]
                b_end = split_bt_plan["b_end"]
                sp_start = split_bt_plan["split_start"]
                sp_end = split_bt_plan["split_end"]
                if split_bt_plan["has_prefix_draw"]:
                    new_ops.append(([], Operator("BT")))
                    new_ops.extend(ops[b_start + 1 : sp_start])
                    new_ops.append(([], Operator("ET")))
                else:
                    new_ops.extend(_extract_persistent_ops(ops, b_start + 1, sp_start - 1))

                new_ops.extend(_extract_persistent_ops(ops, sp_start, sp_end))
                if append_ops is not None:
                    new_ops.extend(append_ops)
                    append_ops = None

                if split_bt_plan["has_suffix_draw"]:
                    new_ops.append(([], Operator("BT")))
                    new_ops.extend(split_bt_plan["restore_ops"])
                    for s_op_idx in range(sp_end + 1, b_end):
                        s_args, s_op = ops[s_op_idx]
                        if s_op_idx in target_op_indices:
                            new_ops.extend(_neutralize_single_target_op(s_args, str(s_op), target_op_indices[s_op_idx]))
                        else:
                            new_ops.append((s_args, s_op))
                    new_ops.append(([], Operator("ET")))
                else:
                    new_ops.extend(_extract_persistent_ops(ops, sp_end + 1, b_end - 1))

                idx = b_end + 1
                continue

            args, operator = ops[idx]
            oname = str(operator)

            if in_suppressed_mc(idx) and not in_dropped_bt(idx):
                # Suppressing an outer target BDC..EMC shell whose replacement is deferred to after Q.
                if oname in ("BDC", "BMC", "EMC"):
                    idx += 1
                    continue

            if in_dropped_bt(idx):
                if oname in _PERSISTENT_STATE_OPS:
                    new_ops.append((args, operator))
                elif oname == "TD" and len(args) == 2:
                    new_ops.append(([-_num(args[1])], Operator("TL")))
                elif oname == '"' and len(args) >= 2:
                    new_ops.append(([args[0]], Operator("Tw")))
                    new_ops.append(([args[1]], Operator("Tc")))
                elif preserve_marked_content and oname in ("BMC", "BDC", "EMC") and not in_suppressed_mc(idx):
                    new_ops.append((args, operator))
                if insert_at_dropped_bt is not None and idx == insert_at_dropped_bt[1] and append_ops is not None:
                    new_ops.extend(append_ops)
                    append_ops = None
                idx += 1
                continue

            if idx in target_op_indices:
                new_ops.extend(_neutralize_single_target_op(args, oname, target_op_indices[idx]))
            else:
                new_ops.append((args, operator))

            if insert_after_idx is not None and idx == insert_after_idx and append_ops is not None:
                new_ops.extend(append_ops)
                append_ops = None

            idx += 1

        if append_ops and s_idx == max_stream_idx and not leaves_transform:
            new_ops.extend(append_ops)
            append_ops = None

        stream.write(pikepdf.unparse_content_stream(new_ops))

    if append_ops and leaves_transform:
        if covered_later:
            raise NativeEditRefusal(
                "PARAGRAPH_UNEDITABLE", "Something is drawn over this text, and the edited text would end up on top of it."
            )
        raise NativeEditRefusal(
            "PARAGRAPH_UNEDITABLE", "The active page transform prevents replacing this text safely in its original order."
        )
    elif append_ops:
        app_stream = pdf.make_stream(pikepdf.unparse_content_stream(append_ops))
        if isinstance(contents_obj, Array):
            contents_obj.append(app_stream)
        elif isinstance(contents_obj, Stream):
            page_obj[Name("/Contents")] = Array([streams[0], app_stream])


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


def _validate_style_span(span: InlineStyleSpan) -> InlineStyleSpan:
    if not math.isfinite(span.font_size_pt) or span.font_size_pt <= 0 or span.font_size_pt > 500:
        raise NativeEditRefusal("INVALID_STYLE", f"Invalid fontSizePt {span.font_size_pt}.")
    if len(span.color_rgb) != 3 or any((not math.isfinite(c) or c < 0.0 or c > 1.0) for c in span.color_rgb):
        raise NativeEditRefusal("INVALID_STYLE", f"colorRgb values must be finite in [0, 1], got {span.color_rgb}.")
    if not math.isfinite(span.alpha) or span.alpha < 0.0 or span.alpha > 1.0:
        raise NativeEditRefusal("INVALID_STYLE", f"alpha must be finite in [0, 1], got {span.alpha}.")
    return span


def _diff_new_text_onto_spans(
    para: Paragraph, new_text: str, origins: dict[str, str | None]
) -> list[InlineStyleSpan] | None:
    """When a paragraph has mixed inline styles, preserve untouched styled spans across plain new_text edits.

    Untouched characters keep an approved substitute font. New characters go back to the font it stood
    in for (origins), so each edit asks again.
    """
    orig_spans = extract_paragraph_spans(para)
    distinct = {
        (sp.font_resource, round(sp.font_size_pt, 2), sp.color_rgb, sp.color_ops, round(sp.alpha, 3))
        for sp in orig_spans
    }
    if len(distinct) <= 1 and not any(sp.font_resource in origins for sp in orig_spans):
        return None
    orig_full = "".join(sp.text for sp in orig_spans)
    if not orig_full:
        return None
    char_styles: list[InlineStyleSpan] = []
    for sp in orig_spans:
        for _ in sp.text:
            char_styles.append(sp)
    sm = SequenceMatcher(None, orig_full, new_text, autojunk=False)
    out: list[InlineStyleSpan] = []

    def _push(txt: str, st: InlineStyleSpan) -> None:
        if not txt:
            return
        if (
            out
            and out[-1].font_resource == st.font_resource
            and out[-1].require_substitution == st.require_substitution
            and abs(out[-1].font_size_pt - st.font_size_pt) < 0.01
            and out[-1].color_rgb == st.color_rgb
            and out[-1].color_ops == st.color_ops
            and abs(out[-1].alpha - st.alpha) < 0.005
        ):
            out[-1] = replace(st, text=out[-1].text + txt)
        else:
            out.append(replace(st, text=txt))

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i1, i2):
                _push(orig_full[k], char_styles[k])
        elif tag in ("replace", "insert"):
            style_ref = char_styles[min(i1, len(char_styles) - 1)]
            added = new_text[j1:j2]
            if added.strip() and style_ref.font_resource in origins:
                origin = origins[style_ref.font_resource]
                style_ref = replace(style_ref, font_resource=origin or style_ref.font_resource, require_substitution=origin is None)
            _push(added, style_ref)
    return out


def _color_ops_for_span(
    para: Paragraph,
    span_spec: dict[str, Any],
    rgb: tuple[float, float, float],
) -> tuple[tuple[str, tuple[Any, ...]], ...]:
    """Return the page's own color operators when a span keeps a color the paragraph already uses.

    `_colorOps` is set only by this module, always as a tuple. A JSON request can carry lists
    but never a tuple, so a caller cannot use it to write operators into the page.
    """
    internal = span_spec.get("_colorOps")
    if isinstance(internal, tuple):
        return internal
    if "colorRgb" not in span_spec:
        return para.color_ops
    # Public color values are rounded to four places, so allow for that rounding.
    for sp in extract_paragraph_spans(para):
        if sp.color_ops and all(abs(a - b) <= 0.0001 for a, b in zip(sp.color_rgb, rgb)):
            return sp.color_ops
    return ()


def _normalized_color_ops(
    color_ops: tuple[tuple[str, tuple[Any, ...]], ...],
    rgb: tuple[float, float, float],
) -> tuple[tuple[str, tuple[Any, ...]], ...]:
    source = color_ops or (("rg", tuple(rgb)),)
    return tuple((op, tuple(a if isinstance(a, str) else float(a) for a in args)) for op, args in source)


def _same_color_ops(
    a: tuple[tuple[str, tuple[Any, ...]], ...],
    b: tuple[tuple[str, tuple[Any, ...]], ...],
) -> bool:
    """Operands are rounded when they are written, so numbers match within that rounding."""
    return len(a) == len(b) and all(
        op_a == op_b and len(args_a) == len(args_b) and all(
            x == y if isinstance(x, str) or isinstance(y, str) else abs(x - y) <= 0.0001
            for x, y in zip(args_a, args_b)
        )
        for (op_a, args_a), (op_b, args_b) in zip(a, b)
    )


def _require_saved_styles(lines: list[_WrappedLine], check_model: PageModel, user_unit: float = 1.0) -> None:
    """Refuse when saved runs do not match edited segments in position, order, color, and size (CLF-3).

    - Tolerances derive from the writer's Tm (4+ decimals) and Tf (3+ decimals) rounding scaled by user_unit.
    - Each saved run is consumed at most once, in reading order per line, with exact normalized text equality.
    """
    eff_unit = max(float(user_unit), 1.0)
    pos_tol = max(0.05, 0.5e-4 * eff_unit * 2.0 + 0.01)
    size_tol = max(0.05, 0.5e-3 * eff_unit * 1.1 + 0.01)
    x_tol = max(1.0, pos_tol * 2.0)

    used_run_indices: set[int] = set()
    for wline in lines:
        line_runs = [
            (idx, r)
            for idx, r in enumerate(check_model.runs)
            if idx not in used_run_indices
            and abs(r.baseline_visual[1] - wline.baseline_y) <= pos_tol
            and r.bbox_visual.right >= wline.left_x - x_tol
            and r.bbox_visual.left <= wline.left_x + wline.width_pt + x_tol
        ]
        line_runs.sort(key=lambda pair: (pair[1].bbox_visual.left, abs(pair[1].baseline_visual[1] - wline.baseline_y), pair[0]))

        cursor = 0
        for seg in wline.segments:
            want = "".join(seg.text.split())
            if not want:
                continue
            color = _normalized_color_ops(seg.color_ops, seg.color_rgb)
            matched_slice: list[tuple[int, TextRun]] | None = None
            matched_end = cursor

            for start in range(cursor, len(line_runs)):
                acc = ""
                for end in range(start + 1, len(line_runs) + 1):
                    acc += "".join(line_runs[end - 1][1].text.split())
                    if len(acc) > len(want):
                        break
                    if acc == want:
                        candidate = line_runs[start:end]
                        if all(
                            _same_color_ops(color, _normalized_color_ops(r.color_ops, r.color_rgb))
                            and abs(r.font_size_pt - seg.font_size_pt) <= size_tol
                            for _, r in candidate
                        ):
                            matched_slice = candidate
                            matched_end = end
                        break
                if matched_slice is not None:
                    break

            if matched_slice is None:
                raise NativeEditRefusal(
                    "TEXT_STYLE_CHANGED",
                    "The saved text did not keep its expected color and size, so nothing was written.",
                )
            for idx, _ in matched_slice:
                used_run_indices.add(idx)
            cursor = matched_end


def _combined_font_refusal(refusals: list[NativeEditRefusal]) -> NativeEditRefusal:
    """One refusal naming every font that needs a substitute, so one approval never hides another."""
    first = refusals[0]
    details = dict(first.details)
    details["substitutions"] = [
        {
            "fontBase": r.details.get("fontBase"),
            "characters": list(
                (r.details.get("missingChars") if r.details.get("substitutionScope") == "all" else None)
                or r.details.get("substituteChars") or []
            ),
            "scope": r.details.get("substitutionScope"),
        }
        for r in refusals
    ]
    candidates = [
        name
        for name in first.details.get("substituteCandidates") or []
        if all(name in (r.details.get("substituteCandidates") or []) for r in refusals)
    ]
    details["substituteCandidates"] = candidates
    details["canSubstitute"] = bool(candidates)
    message = first.message
    if len(refusals) > 1:
        names = ", ".join(str(r.details.get("fontBase")) for r in refusals[1:])
        message += f" The same edit also needs a substitute for: {names}."
    return NativeEditRefusal(first.code, message, details)


def _apply_spans_or_text(
    para: Paragraph,
    new_text: str | None,
    spans_spec: list[dict[str, Any]] | None,
    origins: dict[str, str | None],
) -> list[InlineStyleSpan]:
    if spans_spec:
        out: list[InlineStyleSpan] = []
        prior_resources: list[str | None] = []
        if any(origin is None for origin in origins.values()) and any(
            not isinstance(sp.get("_colorOps"), tuple) for sp in spans_spec
        ):
            original = extract_paragraph_spans(para)
            old_text = "".join(sp.text for sp in original)
            old_resources = [sp.font_resource for sp in original for _ in sp.text]
            text = "".join(str(sp.get("text", "")) for sp in spans_spec)
            prior_resources = [None] * len(text)
            for old, new, size in SequenceMatcher(None, old_text, text, autojunk=False).get_matching_blocks():
                prior_resources[new:new + size] = old_resources[old:old + size]
        offset = 0
        for sp in spans_spec:
            raw_rgb = sp.get("colorRgb", para.color_rgb)
            if not isinstance(raw_rgb, (list, tuple)) or len(raw_rgb) != 3:
                raise NativeEditRefusal("INVALID_STYLE", "colorRgb must be a 3-element [r, g, b] array.")
            fs = float(sp.get("fontSizePt") if sp.get("fontSizePt") is not None else para.font_size_pt)
            al = float(sp.get("alpha") if sp.get("alpha") is not None else para.alpha)
            rgb = (float(raw_rgb[0]), float(raw_rgb[1]), float(raw_rgb[2]))
            resource = str(sp.get("fontResource") or para.primary_font_resource)
            internal = isinstance(sp.get("_colorOps"), tuple)
            require_substitution = bool(sp.get("_requireSubstitution")) if internal else False
            resource_key = resource.lstrip("/")
            if not internal and resource_key in origins:
                # A caller can't pick a substitute font by name. That takes an approval for this edit.
                origin = origins[resource_key]
                require_substitution = origin is None
                resource = origin or resource_key
            span = _validate_style_span(
                InlineStyleSpan(
                    text=str(sp.get("text", "")),
                    font_resource=resource,
                    font_base=para.primary_font_base,
                    font_size_pt=fs,
                    color_rgb=rgb,
                    alpha=al,
                    color_ops=_color_ops_for_span(para, sp, rgb),
                    require_substitution=require_substitution,
                )
            )
            if require_substitution and not internal and span.text:
                # Unchanged text can keep the legacy substitute it already uses.
                for keep, chars in groupby(enumerate(span.text, offset), key=lambda item: prior_resources[item[0]] == resource):
                    text = "".join(ch for _, ch in chars)
                    out.append(replace(span, text=text, require_substitution=not keep and bool(text.strip())))
            else:
                out.append(span)
            offset += len(span.text)
        return out
    assert new_text is not None
    diffed = _diff_new_text_onto_spans(para, new_text, origins)
    if diffed is not None:
        return [_validate_style_span(sp) for sp in diffed]
    return [
        _validate_style_span(
            InlineStyleSpan(
                text=new_text,
                font_resource=para.primary_font_resource,
                font_base=para.primary_font_base,
                font_size_pt=para.font_size_pt,
                color_rgb=para.color_rgb,
                alpha=para.alpha,
                color_ops=para.color_ops,
            )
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
    target_mcid_language: str | None = None,
    _paragraph_gap_multiplier: float = 1.0,
) -> tuple[bytes, dict[str, Any]]:
    """Edit/reflow one paragraph cleanly inside its column with non-overlap & font guarantees."""
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        if model.truncated:
            raise NativeEditRefusal("PAGE_TOO_COMPLEX", "Page exceeded safety operator limit and cannot be edited safely.")
        para = _find_paragraph(model, paragraph_id)
        if not para.editable:
            raise NativeEditRefusal("PARAGRAPH_UNEDITABLE", para.refusal_reason or "Paragraph cannot be edited safely.")

        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        style_spans = _apply_spans_or_text(para, new_text, spans, substitute_origins(page_obj))
        eff_alignment = alignment or para.alignment
        eff_leading = float(leading_pt) if leading_pt is not None else para.leading_pt
        if not math.isfinite(eff_leading) or eff_leading <= 0:
            raise NativeEditRefusal("INVALID_STYLE", f"Invalid leadingPt {eff_leading}.")

        # New text in a legacy substitute is resolved separately from its existing text.
        plans_cache: dict[tuple[str, bool], FontResolutionPlan] = {}
        styled_segments: list[_StyledSegment] = []
        # Only the reflowed spans are encoded. Existing font resources stay in place;
        # an extension or substitution adds a separate resource for the replacement.
        chars_by_font: dict[tuple[str, bool], str] = {}
        for sp in style_spans:
            key = (sp.font_resource, sp.require_substitution)
            chars_by_font[key] = chars_by_font.get(key, "") + sp.text
        substitutes: dict[tuple[str, bool], tuple[FontResolutionPlan, frozenset[str]]] = {}
        refusals: list[NativeEditRefusal] = []
        for (fres, require_substitution), ftext in chars_by_font.items():
            try:
                plan, substitute, sub_chars = resolve_text_fonts(
                    pdf, page_obj, fres, ftext, approved_substitution, require_substitution=require_substitution
                )
            except NativeEditRefusal as exc:
                if not exc.details.get("canSubstitute"):
                    raise
                refusals.append(exc)
                continue
            plans_cache[(fres, require_substitution)] = plan
            if substitute is not None:
                substitutes[(fres, require_substitution)] = (substitute, sub_chars)
        if refusals:
            raise _combined_font_refusal(refusals)
        for sp in style_spans:
            key = (sp.font_resource, sp.require_substitution)
            substitute, sub_chars = substitutes.get(key, (None, frozenset()))
            for in_substitute, chars in groupby(sp.text, key=sub_chars.__contains__):
                styled_segments.append(
                    _StyledSegment(
                        text="".join(chars),
                        plan=substitute if in_substitute and substitute else plans_cache[key],
                        font_size_pt=sp.font_size_pt,
                        color_rgb=sp.color_rgb,
                        alpha=sp.alpha,
                        color_ops=sp.color_ops,
                    )
                )

        para_blocks = _tokenize_spans(styled_segments)
        if para.keeps_line_breaks and sum(any(tok.strip() for tok, _ in block) for block in para_blocks) < len(para.lines):
            raise NativeEditRefusal("PARAGRAPH_UNEDITABLE", SEVERAL_PARAGRAPHS)
        left_margin = para.column_bbox.left
        right_margin = max(para.column_bbox.right, para.bbox_visual.right)
        # Preserve original first-line baseline Y
        first_baseline_y = para.lines[0].baseline_y
        default_seg = styled_segments[0] if styled_segments else _StyledSegment(
            "", plans_cache[(para.primary_font_resource, False)], para.font_size_pt, para.color_rgb, para.alpha, para.color_ops
        )

        alignment_changed = alignment is not None and alignment != para.alignment
        reset_indents_for_alignment = alignment_changed and (
            eff_alignment in ("right", "center")
            or (para.alignment in ("center", "right") and eff_alignment in ("left", "justify"))
        )
        eff_right_indent = 0.0 if (alignment_changed and eff_alignment in ("right", "center")) else para.right_indent_pt
        eff_left_indent = 0.0 if reset_indents_for_alignment else para.left_indent_pt
        eff_first_line_indent = 0.0 if reset_indents_for_alignment else para.first_line_indent_pt

        if not alignment_changed and eff_alignment in ("right", "center"):
            # These lines start wherever their length puts them. Only the widest one shows the room.
            eff_left_indent = max(0.0, min(ln.left_x for ln in para.lines) - left_margin)
            eff_first_line_indent = 0.0

        target_runs = [r for ln in para.lines for r in ln.runs]
        exclude_ids = {r.id for r in target_runs}
        obstacles = collect_page_obstacles(
            model, geom, page_obj, exclude_ids, target_rect=para.bbox_visual
        )
        enclosing_vectors = collect_enclosing_vectors(model, para.bbox_visual)

        def collisions_with(rect: Rect) -> list[dict[str, Any]]:
            return [
                {"id": obs_id, "kind": obs_kind, "bbox": obs_rect.to_list()}
                for obs_id, obs_kind, obs_rect in obstacles
                if rect.intersects(obs_rect, margin=1.5)
            ]

        def borders_crossed_by(rect: Rect) -> list[dict[str, Any]]:
            crossed = []
            for enc_id, enc_kind, enc_rect in enclosing_vectors:
                eff_enclosure = Rect(
                    min(enc_rect.left, para.bbox_visual.left),
                    min(enc_rect.top, para.bbox_visual.top),
                    max(enc_rect.right, para.bbox_visual.right),
                    max(enc_rect.bottom, para.bbox_visual.bottom),
                )
                if not _rect_encloses(eff_enclosure, rect, slack=0.0):
                    crossed.append({"id": enc_id, "kind": enc_kind, "bbox": enc_rect.to_list()})
            return crossed

        def clipped(rect: Rect) -> bool:
            if para.nonrect_clip:
                return True
            corners = [
                _visual_pt_to_user(geom, user_unit, x, y)
                for x, y in ((rect.left, rect.top), (rect.right, rect.top), (rect.right, rect.bottom), (rect.left, rect.bottom))
            ]
            xs, ys = zip(*corners)
            box = (min(xs), min(ys), max(xs), max(ys))
            return any(not _clip_contains_box(list(cr), box) for cr in para.clip_rects_user)

        placed_alignment = eff_alignment
        if alignment is None and eff_alignment == "left" and _figure_in_right_edge_column(para, model):
            placed_alignment = "right"

        # A single line has no wrapping width of its own. Let it grow while the space beside it is empty.
        if len(para.lines) == 1 and len(para_blocks) == 1 and not model.unlisted_drawing:
            needed = sum(_measure_token(tok, seg) for tok, seg in para_blocks[0])
            line = para.bbox_visual
            extra = needed - (right_margin - max(0.0, eff_right_indent) - left_margin - eff_left_indent) + 0.02
            grow_left = {"right": extra, "center": extra / 2.0}.get(placed_alignment, 0.0)
            grow_right = extra - grow_left
            beside = max(1.0, para.font_size_pt * 0.5)
            # Keep to the page's own margins: where its text starts and ends, or the same space on both sides.
            text_left = max(18.0, min(ln.bbox_visual.left for ln in model.lines))
            text_right = max(ln.bbox_visual.right for ln in model.lines)
            text_right = min(model.display_width_pt - 18.0, max(text_right, model.display_width_pt - text_left))
            grown = Rect(
                line.left - (grow_left + beside if grow_left else 0.0),
                line.top,
                line.right + (grow_right + beside if grow_right else 0.0),
                line.bottom,
            )
            if (
                extra > 0.02
                and not alignment_changed
                and line.left - grow_left >= min(text_left, line.left)
                and line.right + grow_right <= max(text_right, line.right)
                and not (collisions_with(grown) or borders_crossed_by(grown) or clipped(grown))
            ):
                left_margin -= grow_left
                right_margin += grow_right

        def lay_out(slack: float) -> list[_WrappedLine]:
            laid: list[_WrappedLine] = []
            cur_y = first_baseline_y
            for b_idx, block in enumerate(para_blocks):
                laid.extend(
                    _wrap_paragraph_block(
                        block,
                        default_seg,
                        left_margin,
                        right_margin,
                        eff_first_line_indent if (b_idx == 0 or _paragraph_gap_multiplier > 1.0) else 0.0,
                        eff_left_indent,
                        placed_alignment,
                        eff_leading,
                        cur_y,
                        right_indent=eff_right_indent,
                        slack=slack,
                        center_x=None if alignment_changed else para.center_x,
                    )
                )
                cur_y = laid[-1].baseline_y + eff_leading * _paragraph_gap_multiplier
            return laid

        def rect_of(lines: list[_WrappedLine]) -> Rect:
            return Rect(
                min(wl.left_x for wl in lines),
                min(wl.baseline_y - wl.ascent_pt for wl in lines),
                max(wl.left_x + max(wl.width_pt, 1.0) for wl in lines),
                max(wl.baseline_y + wl.descent_pt for wl in lines),
            )

        wrapped_lines = lay_out(0.0)
        if len(wrapped_lines) > len(para.lines) and not model.unlisted_drawing and (room := _tightened_by(para)):
            tighter = lay_out(room)
            area = rect_of(tighter)
            if len(tighter) <= len(para.lines) and not (collisions_with(area) or borders_crossed_by(area) or clipped(area)):
                wrapped_lines = tighter

        # Compute exact bounding box of wrapped output
        if not wrapped_lines or not any(wl.segments and any(s.text.strip() for s in wl.segments) for wl in wrapped_lines):
            raise NativeEditRefusal("EMPTY_PARAGRAPH_EDIT", "Paragraph text cannot be completely empty.")
        new_rect = rect_of(wrapped_lines)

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
        collisions = collisions_with(new_rect)
        # Inspection sets center_x when the paragraph's stream leaves its transform open.
        if para.center_x is not None and model.unlisted_drawing:
            last_line = para.lines[-1]
            # Use the same nominal descent as reflow when comparing the bottom of the text.
            original_bottom = max(
                para.bbox_visual.bottom, last_line.baseline_y + max(run.font_size_pt for run in last_line.runs) * 0.24
            )
            if new_rect.bottom > original_bottom + 0.01:
                collisions.append({"kind": "unlisted-drawing"})
        if para.center_x is not None and len(para.lines) > 1:
            first_run = min(target_runs, key=lambda run: (run.stream_index, run.op_start))
            later_runs = [
                run for run in target_runs
                if (run.stream_index, run.bt_op_start) > (first_run.stream_index, first_run.bt_op_start)
            ]
            new_line_rects = [rect_of([line]) for line in wrapped_lines if line.segments]
            # Reflow moves later text ahead of intervening paint. A partial
            # cover can erase a number even when the rest of its line is visible.
            for stream_idx, paint_op, bounds in model.unlisted_paints:
                paint_at = (stream_idx, paint_op)
                if paint_at <= (first_run.stream_index, first_run.op_start):
                    continue
                after = [run for run in later_runs if (run.stream_index, run.op_start) > paint_at]
                if after and any(bounds.intersects(rect) for rect in (*new_line_rects, *(r.bbox_visual for r in after))):
                    collisions.append({"kind": "intervening-drawing", "bbox": bounds.to_list()})
                    break
            enclosing_ids = {vec_id for vec_id, _, _ in enclosing_vectors}
            interiors = _stroke_interiors(
                page_obj, [vec for vec in model.vectors if vec.id in enclosing_ids], geom, user_unit
            )
            for item in (*model.images, *model.vectors):
                paint_op = item.form_chain[0][0] if item.form_chain else item.op_end - 1
                paint_at = (item.stream_index, paint_op)
                if paint_at <= (first_run.stream_index, first_run.op_start):
                    continue
                after = [run for run in later_runs if (run.stream_index, run.op_start) > paint_at]
                interior = interiors.get(item.id)
                if after and any(
                    item.bbox_visual.intersects(rect)
                    and (interior is None or not _rect_encloses(interior, rect, slack=0.0))
                    for rect in (*new_line_rects, *(run.bbox_visual for run in after))
                ):
                    collisions.append({"id": item.id, "kind": "intervening-drawing", "bbox": item.bbox_visual.to_list()})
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

        # Enclosing container check: text starting inside a shaded card or table cell may reflow within it,
        # but must be refused before writing a copy if the proposed bounds cross the enclosing border.
        enclosure_violations = borders_crossed_by(new_rect)
        if enclosure_violations:
            raise NativeEditRefusal(
                "PARAGRAPH_COLLISION",
                "Edited paragraph would cross the border of its enclosing container or table cell.",
                {
                    "overflowWarning": {
                        "reason": "enclosure-overflow",
                        "requiredHeightPt": round(new_rect.height, 2),
                        "availableHeightPt": round(para.bbox_visual.height, 2),
                        "collidingObjects": enclosure_violations[:10],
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

        # EDR-7: Refuse expansion outside active clipping region (would render invisible text).
        if clipped(new_rect):
            raise NativeEditRefusal(
                "PARAGRAPH_CLIPPED",
                "Reflowed paragraph extends outside its active clipping region and would be hidden.",
            )

        # EDR-8: Refuse editing text that is covered/occluded before the edit (e.g. white box overlay).
        if verify_pixels:
            from .verifier import verify_paragraph_visible_before_edit
            verify_paragraph_visible_before_edit(
                src_bytes, page_index, para.bbox_visual, model.display_width_pt, model.display_height_pt
            )

        mcid_to_emit = target_mcid if target_mcid is not None else (para.mcids[0] if len(para.mcids) == 1 else None)
        append_ops = _emit_paragraph_operators(
            wrapped_lines,
            geom,
            user_unit,
            page_obj,
            mcid=mcid_to_emit,
            mcid_tag=target_mcid_tag,
            mcid_language=target_mcid_language,
            edit_object_id=para.editable_object_id,
        )
        u_pts = [
            _visual_pt_to_user(geom, user_unit, x, y)
            for x, y in ((new_rect.left, new_rect.top), (new_rect.right, new_rect.bottom),
                         (new_rect.right, new_rect.top), (new_rect.left, new_rect.bottom))
        ]
        xs, ys = zip(*u_pts)
        artifact_urect = (min(xs), min(ys), max(xs), max(ys))
        x0, y0, x1, y1 = artifact_urect
        pad_u = 2.0 / user_unit
        target_urect = (x0 - pad_u, y0 - pad_u, x1 + pad_u, y1 + pad_u)
        neutralize_runs_in_page_streams(
            pdf,
            page_obj,
            target_runs,
            append_ops=append_ops,
            preserve_marked_content=target_mcid is not None,
            target_mcid=mcid_to_emit,
            target_urect=target_urect,
            artifact_urect=artifact_urect,
            covered_later=_covered_later(model, target_runs, para.bbox_visual.union(new_rect)),
        )

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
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

    # Re-inspect saved PDF + common post-edit verifier (other pages, dual-reader text, visible ink)
    after_joined = " ".join("".join(s.text for s in wl.segments).strip() for wl in wrapped_lines).strip()
    if after_joined:
        from .verifier import verify_edit_result
        line_ink_rects = [
            Rect(wl.left_x, wl.baseline_y - wl.ascent_pt, wl.left_x + max(wl.width_pt, 1.0), wl.baseline_y + wl.descent_pt)
            for wl in wrapped_lines
            if any(s.text.strip() for s in wl.segments)
        ]
        verify_edit_result(
            src_bytes,
            out_bytes,
            page_index,
            model.display_width_pt,
            model.display_height_pt,
            expected_text=after_joined,
            require_ink_rects=line_ink_rects if verify_pixels else None,
            check_other_pages=True,
        )
        with pikepdf.open(BytesIO(out_bytes)) as check_pdf:
            check_model = inspect_page(check_pdf, page_index)
            _require_saved_styles(wrapped_lines, check_model, user_unit=user_unit)
            extracted_norm = " ".join(p.text for p in check_model.paragraphs).replace("\n", " ")
            for tok in after_joined.split():
                if len(tok) >= 2 and tok not in extracted_norm and tok not in " ".join(r.text for r in check_model.runs):
                    raise NativeEditRefusal(
                        "POST_COMMIT_EXTRACT_MISMATCH",
                        f"Saved PDF text extraction did not contain committed token {tok!r}.",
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
        "fontPlans": {v.font_resource if forced else res: v.to_dict() for (res, forced), v in plans_cache.items()},
        "fontSubstitutions": [
            {"substitutionFont": plan.substitution_font, "characters": "".join(sorted(chars))}
            for plan, chars in [
                *substitutes.values(),
                *((p, frozenset(chars_by_font[k]) - {"\n"}) for k, p in plans_cache.items() if p.substitution_font),
            ]
        ],
        "pixelReport": pixel_report,
    }


def _offset_to_span_edits(
    para: Paragraph, start: int, end: int, replacement: str, origins: dict[str, str | None]
) -> list[dict[str, Any]]:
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
                    "_colorOps": sp.color_ops,
                    "alpha": sp.alpha,
                })
        else:
            prefix = sp.text[: max(0, start - pos)] if pos <= start <= sp_end else ""
            suffix = sp.text[max(0, end - pos) :] if pos <= end <= sp_end else ""
            mid = replacement if (not inserted and pos <= start <= sp_end) else ""
            if mid:
                inserted = True
            if mid.strip() and sp.font_resource in origins:
                origin = origins[sp.font_resource]
                pieces = [(prefix, None, False), (mid, origin, origin is None), (suffix, None, False)]
            else:
                pieces = [(prefix + mid + suffix, None, False)]
            for piece, font, force in pieces:
                if piece:
                    out.append({
                        "text": piece,
                        "fontResource": font or sp.font_resource,
                        "fontSizePt": sp.font_size_pt,
                        "colorRgb": list(sp.color_rgb),
                        "_colorOps": sp.color_ops,
                        "_requireSubstitution": force,
                        "alpha": sp.alpha,
                    })
        pos = sp_end
    if not inserted and replacement:
        ref = spans[-1]
        out.append({
            "text": replacement,
            "fontResource": origins.get(ref.font_resource) or ref.font_resource,
            "fontSizePt": ref.font_size_pt,
            "colorRgb": list(ref.color_rgb),
            "_colorOps": ref.color_ops,
            "_requireSubstitution": ref.font_resource in origins and origins[ref.font_resource] is None,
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
        origins = substitute_origins(pdf.pages[page_index].obj)
    spans = _offset_to_span_edits(para, char_offset, char_offset, insert_text, origins)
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
        origins = substitute_origins(pdf.pages[page_index].obj)
    spans = _offset_to_span_edits(para, start_offset, end_offset, "", origins)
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
        origins = substitute_origins(pdf.pages[page_index].obj)
    spans = _offset_to_span_edits(para, char_offset, char_offset, "\n", origins)
    # Splitting adds one blank paragraph gap, so allow expanding downward if clear space exists
    kwargs.setdefault("allow_expand_into_clear_space", True)
    kwargs.setdefault("_paragraph_gap_multiplier", 1.85)
    return replace_paragraph_bytes(src_bytes, page_index, paragraph_id, spans=spans, **kwargs)


def join_paragraphs_bytes(
    src_bytes: bytes,
    page_index: int,
    first_paragraph_id: str,
    second_paragraph_id: str,
    **kwargs: Any,
) -> tuple[bytes, dict[str, Any]]:
    """Join two adjacent paragraphs in the same column into one continuous reflowed paragraph."""
    kwargs.pop("verify_pixels", None)
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        if model.truncated:
            raise NativeEditRefusal("PAGE_TOO_COMPLEX", "Page exceeded safety operator limit and cannot be edited safely.")
        p1 = _find_paragraph(model, first_paragraph_id)
        p2 = _find_paragraph(model, second_paragraph_id)
        if not p1.editable or not p2.editable:
            reason = next((p.refusal_reason for p in (p1, p2) if not p.editable and p.refusal_reason), None)
            raise NativeEditRefusal("PARAGRAPH_UNEDITABLE", reason or "One of the selected paragraphs cannot be edited.")
        if p1.column_id != p2.column_id:
            raise NativeEditRefusal("CROSS_COLUMN_JOIN_REFUSED", "Cannot join paragraphs from different columns.")
        if p1.id == p2.id:
            raise NativeEditRefusal("NON_ADJACENT_PARAGRAPHS", "Cannot join a paragraph with itself.")
        col_paras = [p for p in model.paragraphs if p.column_id == p1.column_id]
        col_paras.sort(key=lambda p: (p.bbox_visual.top, p.bbox_visual.left))
        try:
            idx1 = next(i for i, p in enumerate(col_paras) if p.id == p1.id)
            idx2 = next(i for i, p in enumerate(col_paras) if p.id == p2.id)
        except StopIteration as exc:
            raise NativeEditRefusal("PARAGRAPH_NOT_FOUND", "Paragraph not found in column.") from exc
        if idx2 != idx1 + 1:
            raise NativeEditRefusal("NON_ADJACENT_PARAGRAPHS", "Joined paragraphs must be immediately adjacent in top-to-bottom column order.")

        # Neutralize p2 runs first, then replace p1 with joined text
        p2_runs = [r for ln in p2.lines for r in ln.runs]
        neutralize_runs_in_page_streams(pdf, pdf.pages[page_index].obj, p2_runs, append_ops=None)
        mid_buf = BytesIO()
        pdf.save(mid_buf, deterministic_id=True)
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
            color_ops=joined_spans[-1].color_ops,
        )
    all_spans = [
        {
            "text": s.text,
            "fontResource": s.font_resource,
            "fontSizePt": s.font_size_pt,
            "colorRgb": list(s.color_rgb),
            "_colorOps": s.color_ops,
            "alpha": s.alpha,
        }
        for s in (joined_spans + p2_spans)
    ]

    with pikepdf.open(BytesIO(mid_bytes)) as pdf2:
        m2 = inspect_page(pdf2, page_index)
        new_p1 = next(
            (p for p in m2.paragraphs if p.text == p1.text and abs(p.bbox_visual.top - p1.bbox_visual.top) < 2.0 and p.column_id == p1.column_id),
            None,
        )
        if new_p1 is None:
            new_p1 = next(
                (p for p in m2.paragraphs if abs(p.bbox_visual.top - p1.bbox_visual.top) < 1.5 and p.column_id == p1.column_id),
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
