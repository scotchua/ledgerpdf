"""Column, paragraph, alignment, indentation, inline-style, and obstacle layout analysis."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import math
import re
import statistics
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name

from ..geometry import PageGeom, user_to_visual
from .models import (
    Column,
    ImageObject,
    PageModel,
    Paragraph,
    Rect,
    TextLine,
    TextRun,
    VectorObject,
)

_LIST_PREFIX_RE = re.compile(r"^(?:[\u2022\u2023\u25E6\-\*]|\d{1,3}[.)]|\([a-zA-Z0-9]{1,3}\))\s+")
_NUMERIC_TABULAR_RE = re.compile(r"^[\s\(\)\[\]\+\-\u2212\$€£¥,\.%0-9/]+$")


def _is_numeric_tabular_line(text: str) -> bool:
    s = text.strip()
    if not s or not any(ch.isdigit() for ch in s):
        return False
    return bool(_NUMERIC_TABULAR_RE.fullmatch(s))


def _expected_horizontal_angle(rotate: int) -> float:
    return {0: 0.0, 90: 90.0, 180: 180.0, 270: -90.0}.get(rotate % 360, 0.0)


def _angle_diff_deg(a: float, b: float) -> float:
    return abs(((a - b + 180.0) % 360.0) - 180.0)


@dataclass(frozen=True)
class InlineStyleSpan:
    """Styled text segment inside a paragraph."""

    text: str
    font_resource: str
    font_base: str
    font_size_pt: float
    color_rgb: tuple[float, float, float]
    alpha: float
    color_ops: tuple[tuple[str, tuple[Any, ...]], ...] = ()


def _make_line(page_index: int, idx: int, group: list[TextRun]) -> TextLine:
    group_sorted = sorted(group, key=lambda r: r.bbox_visual.left)
    bbox = group_sorted[0].bbox_visual
    joined = [group_sorted[0].text]
    for prev, cur in zip(group_sorted, group_sorted[1:]):
        bbox = bbox.union(cur.bbox_visual)
        gap = cur.bbox_visual.left - prev.bbox_visual.right
        if gap > max(1.2, 0.18 * prev.font_size_pt) and not (joined[-1].endswith(" ") or cur.text.startswith(" ")):
            joined.append(" ")
        joined.append(cur.text)
    lid = sha256(f"line:{page_index}:{idx}:{'|'.join(r.id for r in group_sorted)}".encode()).hexdigest()[:16]
    return TextLine(
        id=f"ln_{lid}",
        text="".join(joined),
        runs=group_sorted,
        bbox_visual=bbox,
        baseline_y=sum(r.baseline_visual[1] for r in group_sorted) / len(group_sorted),
        left_x=bbox.left,
        right_x=bbox.right,
        font_size_pt=max(r.font_size_pt for r in group_sorted),
    )


def _split_runs_into_segments(page_index: int, runs: list[TextRun]) -> list[TextLine]:
    """Group runs on matching baselines while splitting across horizontal column gutters."""
    if not runs:
        return []
    ordered = sorted(runs, key=lambda r: (round(r.baseline_visual[1], 1), r.bbox_visual.left))
    baseline_groups: list[list[TextRun]] = []
    for run in ordered:
        placed = False
        for grp in reversed(baseline_groups):
            ref = grp[0]
            tol = max(1.5, 0.28 * max(ref.font_size_pt, run.font_size_pt))
            if abs(run.baseline_visual[1] - ref.baseline_visual[1]) <= tol and abs(run.angle_deg - ref.angle_deg) < 5.0:
                grp.append(run)
                placed = True
                break
        if not placed:
            baseline_groups.append([run])

    segments: list[TextLine] = []
    for grp in baseline_groups:
        grp_sorted = sorted(grp, key=lambda r: r.bbox_visual.left)
        cur_seg: list[TextRun] = [grp_sorted[0]]
        for nxt in grp_sorted[1:]:
            prev = cur_seg[-1]
            gap = nxt.bbox_visual.left - prev.bbox_visual.right
            # Split across clear horizontal column gutters (>= 14pt and > 1.35 * font size)
            gutter_thresh = max(14.0, 1.35 * max(prev.font_size_pt, nxt.font_size_pt))
            if gap > gutter_thresh:
                segments.append(_make_line(page_index, len(segments), cur_seg))
                cur_seg = [nxt]
            else:
                cur_seg.append(nxt)
        segments.append(_make_line(page_index, len(segments), cur_seg))
    return segments


def _assign_columns(segments: list[TextLine]) -> list[tuple[Rect, list[TextLine]]]:
    """Cluster line segments into non-overlapping columns respecting vertical whitespace gutters."""
    if not segments:
        return []

    # Sort top-to-bottom, left-to-right
    segs = sorted(segments, key=lambda s: (s.bbox_visual.top, s.left_x))
    clusters: list[dict[str, Any]] = []

    for seg in segs:
        best_idx: int | None = None
        best_score = -1.0
        for idx, cl in enumerate(clusters):
            cb: Rect = cl["bbox"]
            overlap_x = min(seg.right_x, cb.right) - max(seg.left_x, cb.left)
            if overlap_x > 0:
                ratio_seg = overlap_x / max(1.0, seg.bbox_visual.width)
                ratio_cb = overlap_x / max(1.0, cb.width)
                vert_gap = seg.bbox_visual.top - cb.bottom
                # A line belongs to this column if it fits mostly inside cb (ratio_seg >= 0.55)
                # or cb fits inside it (e.g. short heading above wider body lines) with aligned margin/center,
                # as long as it does not bridge across multiple side-by-side clusters.
                aligned_edge = (
                    abs(seg.left_x - cb.left) <= 24.0
                    or abs(seg.right_x - cb.right) <= 24.0
                    or abs((seg.left_x + seg.right_x) / 2.0 - (cb.left + cb.right) / 2.0) <= 24.0
                )
                fits_column = (ratio_seg >= 0.55) or (
                    ratio_cb >= 0.65 and (aligned_edge or seg.bbox_visual.width <= cb.width * 1.6)
                )
                if fits_column and vert_gap <= max(36.0, seg.font_size_pt * 3.2):
                    # Avoid bridging across a vertical gutter into multiple side-by-side clusters
                    # occupying the same vertical band as the cluster or new segment.
                    band_top = min(cb.top, seg.bbox_visual.top)
                    band_bottom = max(cb.bottom, seg.bbox_visual.bottom)
                    other_overlaps = sum(
                        1
                        for o_idx, o_cl in enumerate(clusters)
                        if o_idx != idx
                        and min(band_bottom, o_cl["bbox"].bottom) > max(band_top, o_cl["bbox"].top) - 2.0
                        and (min(seg.right_x, o_cl["bbox"].right) - max(seg.left_x, o_cl["bbox"].left)) > 6.0
                    )
                    if other_overlaps == 0:
                        score = overlap_x - max(0.0, vert_gap) * 0.5
                        if score > best_score:
                            best_score = score
                            best_idx = idx
            else:
                # Near-aligned left or right edge with close vertical proximity (e.g., short last line)
                edge_aligned = (
                    abs(seg.left_x - cb.left) <= 18.0
                    or abs(seg.right_x - cb.right) <= 18.0
                    or abs((seg.left_x + seg.right_x) / 2.0 - (cb.left + cb.right) / 2.0) <= 12.0
                )
                vert_gap = seg.bbox_visual.top - cb.bottom
                if edge_aligned and -4.0 <= vert_gap <= max(28.0, seg.font_size_pt * 2.5):
                    # Ensure it doesn't cross into another cluster's x-range
                    if seg.right_x <= cb.right + 12.0 and seg.left_x >= cb.left - 12.0:
                        score = 10.0 - abs(vert_gap)
                        if score > best_score:
                            best_score = score
                            best_idx = idx

        if best_idx is not None:
            cl = clusters[best_idx]
            cl["lines"].append(seg)
            cl["bbox"] = cl["bbox"].union(seg.bbox_visual)
        else:
            clusters.append({"bbox": seg.bbox_visual, "lines": [seg]})

    # Merge vertically adjacent clusters with tightly matching X columns and no other cluster between them
    merged = True
    while merged:
        merged = False
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                b1: Rect = clusters[i]["bbox"]
                b2: Rect = clusters[j]["bbox"]
                overlap_x = min(b1.right, b2.right) - max(b1.left, b2.left)
                if overlap_x <= 0:
                    continue
                if overlap_x / max(b1.width, b2.width, 1.0) >= 0.65:
                    # Also verify vertical overlap is not two side-by-side columns
                    overlap_y = min(b1.bottom, b2.bottom) - max(b1.top, b2.top)
                    if overlap_y <= 2.0:
                        clusters[i]["lines"].extend(clusters[j]["lines"])
                        clusters[i]["bbox"] = b1.union(b2)
                        clusters.pop(j)
                        merged = True
                        break
            if merged:
                break

    out: list[tuple[Rect, list[TextLine]]] = []
    for cl in clusters:
        cl_lines = sorted(cl["lines"], key=lambda ln: (ln.baseline_y, ln.left_x))
        for k in range(1, len(cl_lines)):
            dy = cl_lines[k].baseline_y - cl_lines[k - 1].baseline_y
            if dy > 0:
                cl_lines[k].leading_pt = dy
        out.append((cl["bbox"], cl_lines))

    out.sort(key=lambda item: (round(item[0].left / 24.0), item[0].top))
    return out


def _infer_alignment(lines: list[TextLine], col_bbox: Rect) -> str:
    if len(lines) == 1:
        ln = lines[0]
        col_w = col_bbox.width
        if col_w > 0 and ln.bbox_visual.width < col_w * 0.92:
            col_cx = (col_bbox.left + col_bbox.right) / 2.0
            ln_cx = (ln.left_x + ln.right_x) / 2.0
            if abs(ln_cx - col_cx) <= 4.0 and (ln.left_x - col_bbox.left) > 8.0:
                return "center"
            if abs(ln.right_x - col_bbox.right) <= 3.5 and (ln.left_x - col_bbox.left) > 12.0:
                return "right"
        return "left"

    body = lines[:-1]
    lefts = [ln.left_x for ln in body]
    rights = [ln.right_x for ln in body]
    centers = [(ln.left_x + ln.right_x) / 2.0 for ln in lines]

    left_spread = max(lefts) - min(lefts)
    right_spread = max(rights) - min(rights)
    center_spread = max(centers) - min(centers)

    # Justified: non-final lines align on BOTH left and right edges (within 3pt) and span most of column
    if len(body) >= 2 and left_spread <= 3.5 and right_spread <= 3.5:
        avg_w = sum(ln.bbox_visual.width for ln in body) / len(body)
        if avg_w >= col_bbox.width * 0.75:
            return "justify"
    if right_spread <= 3.0 and left_spread > 5.0 and abs(max(rights) - col_bbox.right) <= 6.0:
        return "right"
    if center_spread <= 3.5 and left_spread > 4.0 and right_spread > 4.0:
        return "center"
    return "left"


def extract_paragraph_spans(para: Paragraph) -> list[InlineStyleSpan]:
    """Extract ordered inline style spans (font, size, color, alpha) from a paragraph."""
    spans: list[InlineStyleSpan] = []
    for l_idx, ln in enumerate(para.lines):
        for r_idx, run in enumerate(ln.runs):
            text = run.text
            if r_idx > 0:
                prev_r = ln.runs[r_idx - 1]
                gap = run.bbox_visual.left - prev_r.bbox_visual.right
                if gap > max(1.2, 0.18 * prev_r.font_size_pt) and not (
                    (spans and spans[-1].text.endswith(" ")) or text.startswith(" ")
                ):
                    text = " " + text
            if (
                spans
                and spans[-1].font_resource == run.font_resource
                and abs(spans[-1].font_size_pt - run.font_size_pt) < 0.05
                and spans[-1].color_rgb == run.color_rgb
                and spans[-1].color_ops == run.color_ops
                and abs(spans[-1].alpha - run.alpha) < 0.01
            ):
                last = spans[-1]
                spacer = " " if (l_idx > 0 and r_idx == 0 and not last.text.endswith((" ", "-")) and not text.startswith(" ")) else ""
                spans[-1] = InlineStyleSpan(
                    text=last.text + spacer + text,
                    font_resource=last.font_resource,
                    font_base=last.font_base,
                    font_size_pt=last.font_size_pt,
                    color_rgb=last.color_rgb,
                    alpha=last.alpha,
                    color_ops=last.color_ops,
                )
            else:
                if l_idx > 0 and r_idx == 0 and spans and not spans[-1].text.endswith((" ", "-")) and not text.startswith(" "):
                    text = " " + text
                spans.append(
                    InlineStyleSpan(
                        text=text,
                        font_resource=run.font_resource,
                        font_base=run.font_base,
                        font_size_pt=run.font_size_pt,
                        color_rgb=run.color_rgb,
                        alpha=run.alpha,
                        color_ops=run.color_ops,
                    )
                )
    return spans


def has_uneven_line_gaps(para: Paragraph) -> bool:
    gaps = [below.baseline_y - line.baseline_y for line, below in zip(para.lines, para.lines[1:])]
    return bool(gaps) and max(gaps) > max(min(gaps) * 1.25, min(gaps) + 2.0)


def _word_gaps(line: TextLine) -> list[float]:
    """The space between each two words, from the letters on either side of it."""
    gaps: list[float] = []
    before: float | None = None
    spaced = False
    for glyph in (g for run in line.runs for g in run.glyphs):
        if not glyph.char.strip():
            spaced = True
            continue
        gap = glyph.bbox_visual.left - before if before is not None else 0.0
        if before is not None and (spaced or gap > line.font_size_pt * 0.15):
            gaps.append(gap)
        before, spaced = glyph.bbox_visual.right, False
    return gaps


def stretched_lines(para: Paragraph) -> list[int]:
    """The lines a browser stretched to justify them: every word gap is about as wide, and wider than a space."""
    found = []
    for i, line in enumerate(para.lines[:-1]):
        gaps = _word_gaps(line)
        spaces = [g.advance_visual for run in line.runs for g in run.glyphs if g.char == " "]
        if not spaces and len(para.lines) > 2:
            spaces = _word_gaps(para.lines[-1])
        # One wide gap may be a column, and a slightly wider one may come from the font or its size.
        if len(gaps) < 2 or not spaces or max(gaps) - min(gaps) > line.font_size_pt * 0.15:
            continue
        if statistics.median(gaps) > statistics.median(spaces) + line.font_size_pt * 0.01:
            found.append(i)
    return found


def _text_right(line: TextLine) -> float:
    """Where the last letter ends. A space after it does not count."""
    return max((g.bbox_visual.right for run in line.runs for g in run.glyphs if g.char.strip()), default=line.right_x)


def justified_right_edge(para: Paragraph) -> float | None:
    """The right edge of a block whose lines end there, all but the last, and start together, all but the first."""
    rights = [_text_right(line) for line in para.lines[:-1]]
    lefts = [line.left_x for line in para.lines[1:]]
    return max(rights) if max(rights) - min(rights) <= 1.5 and max(lefts) - min(lefts) <= 1.5 else None


def exact_alignment(para: Paragraph) -> str:
    """The alignment of lines that nothing stretched, where the program that wrote them placed them exactly."""
    lefts = [line.left_x for line in para.lines]
    rights = [line.right_x for line in para.lines]
    centers = [(left + right) / 2.0 for left, right in zip(lefts, rights)]
    spread, name = min((max(at) - min(at), name) for name, at in (("left", lefts), ("center", centers), ("right", rights)))
    if spread <= 1.0:
        return name
    # Only the first line is indented.
    if len(lefts) > 2 and max(lefts[1:]) - min(lefts[1:]) <= 1.0:
        return "left"
    return para.alignment


def may_hold_several_texts(para: Paragraph) -> bool:
    """Whether any line break may be one that wrapping did not make, as between two short paragraphs or address lines.

    A break counts as made by wrapping only when the text clearly runs on in the next line.
    """
    widest = max(line.bbox_visual.width for line in para.lines)
    for line, below in zip(para.lines, para.lines[1:]):
        text, before = below.text.strip(), line.text.strip()
        if not text or not before:
            return True
        first_word = text.split()[0]
        if not text[0].islower() or before[-1] in ".!?:;" or "@" in first_word or "://" in first_word or first_word.startswith("www."):
            return True
        if before[-1].isdigit() and text[-1].isdigit():
            return True
        # The next word would have fit. Its width is an estimate, so ask for some room to spare.
        next_word = below.bbox_visual.width * (len(first_word) + 1) / len(text)
        if not before.endswith("-") and line.bbox_visual.width + next_word * 1.25 + line.font_size_pt * 0.5 < widest:
            return True
    return False


def build_page_layout(
    page_index: int,
    runs: list[TextRun],
    _images: list[ImageObject],
    _vectors: list[VectorObject],
    editable_objects: dict[str, dict[str, Any]],
    *,
    page_rotate: int = 0,
) -> tuple[list[TextLine], list[Paragraph], list[Column]]:
    """Reconstruct lines, multi-column layout, paragraph boundaries, alignment, and indentation."""
    if not runs:
        return [], [], []

    segments = _split_runs_into_segments(page_index, runs)
    col_clusters = _assign_columns(segments)

    all_lines: list[TextLine] = []
    all_paragraphs: list[Paragraph] = []
    columns: list[Column] = []

    for c_idx, (col_bbox, col_lines) in enumerate(col_clusters):
        all_lines.extend(col_lines)
        col_id = f"col_{page_index}_{c_idx}"
        col_w = max(1.0, col_bbox.width)

        positive_leadings = [
            col_lines[i].baseline_y - col_lines[i - 1].baseline_y
            for i in range(1, len(col_lines))
            if 2.0 < (col_lines[i].baseline_y - col_lines[i - 1].baseline_y) < col_lines[i].font_size_pt * 3.0
        ]
        tight_leadings = [
            col_lines[i].baseline_y - col_lines[i - 1].baseline_y
            for i in range(1, len(col_lines))
            if 2.0 < (col_lines[i].baseline_y - col_lines[i - 1].baseline_y) <= col_lines[i - 1].font_size_pt * 1.65
        ]
        if tight_leadings:
            median_lead = statistics.median(tight_leadings)
        elif positive_leadings:
            median_lead = min(min(positive_leadings), col_lines[0].font_size_pt * 1.25)
        else:
            median_lead = col_lines[0].font_size_pt * 1.25

        para_groups: list[list[TextLine]] = [[col_lines[0]]]
        for ln in col_lines[1:]:
            prev = para_groups[-1][-1]
            dy = ln.baseline_y - prev.baseline_y
            lead_ref = median_lead if median_lead > 0 else prev.font_size_pt * 1.25

            # Paragraph break heuristics
            big_gap = dy > max(lead_ref * 1.35, prev.font_size_pt * 1.75) or dy < 0
            font_change = (
                abs(ln.font_size_pt - prev.font_size_pt) > 1.2
                or (
                    len(para_groups[-1]) == 1
                    and prev.runs[0].font_base != ln.runs[0].font_base
                    and ("Bold" in prev.runs[0].font_base and "Bold" not in ln.runs[0].font_base)
                )
            )
            # Keep centered or nested-centered lines, or non-tabular right-aligned lines, together
            prev_cx = (prev.left_x + prev.right_x) / 2.0
            ln_cx = (ln.left_x + ln.right_x) / 2.0
            symmetrically_nested = (
                ln.left_x - prev.left_x >= 6.0
                and prev.right_x - ln.right_x >= 6.0
                and abs(ln_cx - prev_cx) <= 22.0
            )
            shared_center = (
                abs(ln_cx - prev_cx) <= 6.0 and abs(ln.left_x - prev.left_x) > 4.0 and abs(ln.right_x - prev.right_x) > 4.0
            ) or symmetrically_nested
            shared_right = abs(ln.right_x - prev.right_x) <= 4.0 and abs(ln.left_x - prev.left_x) > 4.0

            short_prev = (
                not shared_center
                and not shared_right
                and prev.bbox_visual.width < 0.62 * col_w
                and abs(ln.left_x - col_bbox.left) <= max(14.0, ln.font_size_pt * 1.5)
                and col_w > 120.0
            )
            first_line_indented = (
                not shared_center
                and not shared_right
                and (ln.left_x - col_bbox.left) >= max(8.0, ln.font_size_pt * 0.7)
                and abs(prev.left_x - col_bbox.left) <= 4.0
                and len(para_groups[-1]) >= 1
            )
            list_start = bool(_LIST_PREFIX_RE.match(ln.text))
            tabular_num = _is_numeric_tabular_line(prev.text) or _is_numeric_tabular_line(ln.text)

            if big_gap or font_change or short_prev or first_line_indented or list_start or tabular_num:
                para_groups.append([ln])
            else:
                para_groups[-1].append(ln)

        col_para_ids: list[str] = []
        for grp in para_groups:
            p_bbox = grp[0].bbox_visual
            for ln in grp[1:]:
                p_bbox = p_bbox.union(ln.bbox_visual)
            p_leads = [
                grp[i].baseline_y - grp[i - 1].baseline_y
                for i in range(1, len(grp))
                if grp[i].baseline_y > grp[i - 1].baseline_y
            ]
            first_run = grp[0].runs[0]
            leading = statistics.median(p_leads) if p_leads else max(median_lead, first_run.font_size_pt * 1.25)
            alignment = _infer_alignment(grp, col_bbox)

            if len(grp) >= 2:
                body_left = statistics.median([ln.left_x for ln in grp[1:]])
                left_indent = max(0.0, body_left - col_bbox.left)
                first_indent = grp[0].left_x - (col_bbox.left + left_indent)
            else:
                left_indent = max(0.0, grp[0].left_x - col_bbox.left)
                first_indent = 0.0
            right_indent = max(0.0, col_bbox.right - max(ln.right_x for ln in grp))

            mcids = sorted({r.mcid for ln in grp for r in ln.runs if r.mcid is not None})
            pid = sha256(f"para:{page_index}:{len(all_paragraphs)}:{'|'.join(ln.id for ln in grp)}".encode()).hexdigest()[:16]
            para_id = f"para_{pid}"

            clipped = any(r.clipped for ln in grp for r in ln.runs)
            in_form = any(bool(r.form_chain) for ln in grp for r in ln.runs)
            exp_angle = _expected_horizontal_angle(page_rotate)
            non_horizontal = any(_angle_diff_deg(r.angle_deg, exp_angle) > 1.5 for ln in grp for r in ln.runs)
            uneditable_reasons = [r.refusal_reason for ln in grp for r in ln.runs if not r.editable and r.refusal_reason]
            refusal = None
            if clipped:
                refusal = "Paragraph contains clipped text operators."
            elif in_form:
                refusal = "Paragraph is inside a nested Form XObject."
            elif non_horizontal:
                refusal = "Rotated or non-horizontal text paragraphs cannot be reflowed automatically."
            elif uneditable_reasons:
                refusal = uneditable_reasons[0]

            edit_obj_ids = {r.editable_object_id for ln in grp for r in ln.runs if r.editable_object_id}
            edit_obj_id = next(iter(edit_obj_ids)) if len(edit_obj_ids) == 1 else None

            all_runs = [r for ln in grp for r in ln.runs]
            para_clips = tuple(dict.fromkeys(c for r in all_runs for c in r.clip_rects_user))
            para_nonrect = any(r.nonrect_clip for r in all_runs)
            flow_parts: list[str] = []
            for li, ln in enumerate(grp):
                t = ln.text.strip()
                if not t:
                    continue
                if li > 0 and flow_parts and flow_parts[-1].endswith("-") and len(flow_parts[-1]) > 1 and t[0].islower():
                    flow_parts[-1] = flow_parts[-1] + t
                else:
                    flow_parts.append(t)
            para_flow_text = " ".join(flow_parts)

            para = Paragraph(
                id=para_id,
                text="\n".join(ln.text for ln in grp),
                lines=grp,
                bbox_visual=p_bbox,
                column_id=col_id,
                column_bbox=col_bbox,
                alignment=alignment,
                leading_pt=round(leading, 3),
                font_size_pt=first_run.font_size_pt,
                primary_font_resource=first_run.font_resource,
                primary_font_base=first_run.font_base,
                first_line_indent_pt=round(first_indent, 3),
                left_indent_pt=round(left_indent, 3),
                right_indent_pt=round(right_indent, 3),
                color_rgb=first_run.color_rgb,
                alpha=first_run.alpha,
                editable=(refusal is None),
                refusal_reason=refusal,
                mcids=mcids,
                editable_object_id=edit_obj_id,
                flow_text=para_flow_text,
                color_ops=first_run.color_ops,
                clip_rects_user=para_clips,
                nonrect_clip=para_nonrect,
            )
            all_paragraphs.append(para)
            col_para_ids.append(para_id)

        columns.append(Column(id=col_id, bbox_visual=col_bbox, paragraph_ids=col_para_ids))

    all_lines.sort(key=lambda ln: (ln.baseline_y, ln.left_x))
    return all_lines, all_paragraphs, columns


def _rect_encloses(outer: Rect, inner: Rect, slack: float = 1.0) -> bool:
    return (
        outer.left <= inner.left + slack
        and outer.top <= inner.top + slack
        and outer.right >= inner.right - slack
        and outer.bottom >= inner.bottom - slack
    )


def collect_enclosing_vectors(
    model: PageModel,
    target_rect: Rect,
    exclude_object_ids: set[str] | None = None,
) -> list[tuple[str, str, Rect]]:
    """Return [(id, kind, visual_rect)] for non-excluded vectors that enclose target_rect."""
    excl_obj = exclude_object_ids or set()
    enclosing: list[tuple[str, str, Rect]] = []
    for vec in model.vectors:
        if vec.id in excl_obj or (vec.editable_object_id and vec.editable_object_id in excl_obj):
            continue
        if _rect_encloses(vec.bbox_visual, target_rect):
            enclosing.append((vec.id, "vector", vec.bbox_visual))
    return enclosing


def collect_page_obstacles(
    model: PageModel,
    geom: PageGeom,
    page_obj: Dictionary,
    exclude_run_ids: set[str],
    exclude_object_ids: set[str] | None = None,
    target_rect: Rect | None = None,
) -> list[tuple[str, str, Rect]]:
    """Collect [(id, kind, visual_rect)] for every non-target object and annotation on the page."""
    excl_obj = exclude_object_ids or set()
    obstacles: list[tuple[str, str, Rect]] = []
    for run in model.runs:
        if run.id in exclude_run_ids:
            continue
        if run.editable_object_id and run.editable_object_id in excl_obj:
            continue
        obstacles.append((run.id, "text", run.bbox_visual))
    for im in model.images:
        if im.id in excl_obj or (im.editable_object_id and im.editable_object_id in excl_obj):
            continue
        obstacles.append((im.id, "image", im.bbox_visual))
    for vec in model.vectors:
        if vec.id in excl_obj or (vec.editable_object_id and vec.editable_object_id in excl_obj):
            continue
        # Background frames / shaded cards that enclose the target edit region are containers, not collisions.
        if target_rect is not None and _rect_encloses(vec.bbox_visual, target_rect):
            continue
        obstacles.append((vec.id, "vector", vec.bbox_visual))

    dw = model.display_width_pt
    dh = model.display_height_pt
    annots = page_obj.get(Name("/Annots"))
    if isinstance(annots, Array):
        for idx, annot in enumerate(annots):
            if not isinstance(annot, Dictionary):
                continue
            rect_arr = annot.get(Name("/Rect"))
            if isinstance(rect_arr, Array) and len(rect_arr) == 4:
                x0, y0, x1, y1 = [float(v) for v in rect_arr]
                corners = [user_to_visual(geom, x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
                xs = [c[0] * dw for c in corners]
                ys = [c[1] * dh for c in corners]
                obstacles.append((f"annot_{idx}", "annotation", Rect(min(xs), min(ys), max(xs), max(ys))))
    return obstacles
