"""Binder export: the internal model materialized to a single portable PDF.

The load-bearing design (canonical spec): the working session is JSON + the
untouched source files; a PDF exists only at export. Every page has a stable
id; bookmarks, marks, tapes, and links reference page ids — visible page
numbers are computed only here.

Binder spec (JSON-friendly dict):
{
  "sources":  {"A": "/abs/path/a.pdf", ...},
  "pages":    [{"id": "pg1", "source": "A", "index": 0}, ...]   # final order
  "annotations": [
      {"kind": "tick", "page": "pg1", "nx": 0.75, "ny": 0.25,
       "author": "CB", "note": "Agreed to source"},
      {"kind": "tape", "page": "pg3", "nx": 0.6, "ny": 0.62,
       "lines": ["  100.00", ...], "tape": {...structured...}, "author": "CB"}
  ],
  "links":    [{"page": "pg1", "rect_n": [x0,y0,x1,y1], "target_page": "pg3",
                "target_point_n": [nx,ny]}],  # optional exact visual target; absent => /Fit
  "bookmarks":[{"title": "...", "page": "pg1", "children": [...],
                "dest": {"mode": "XYZ", "args": [72, null, null]}}],  # optional native view; absent => /Fit
  "flatten":  false,   # true = paint marks into page content, not annotations
  "session":  {...},   # the editable session, embedded in the binder (issue #3).
                       #   Ignored when flatten is true — see step 6.
  "output":   "/abs/path/out.pdf"
}
"""

from __future__ import annotations

import errno
import os
import math
import re
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pikepdf
from pikepdf import Array, Dictionary, Name, OutlineItem

from . import appearance, documents, graphic_stamps, images, native_links, outline_dest, session_store, sheets, shapes, status
from .edit_copy_io import _publish_exclusively
from .bookmark_index import append_bookmark_index, plan_index
from .form_carry import FormSource, carry_form_settings
from .page_labels import write_page_labels
from .geometry import (PageGeom, center_on_page, crop_page_object, drop_crop_off_the_paper, is_page_crop, page_geom,
                       page_rotation, visual_to_user)
from .probe import fingerprint_file, sanitize_text


def _page_geom(page_obj: pikepdf.Object) -> PageGeom:
    return page_geom(page_obj)


_DEFAULT_ACCESSIBLE_LANG = "en-US"
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8}){0,12}")


def _declared_language(pdf: pikepdf.Pdf) -> str | None:
    """The natural language a source catalog declares in /Lang, or None if absent or unusable."""
    try:
        value = pdf.Root.get("/Lang")
        if not isinstance(value, pikepdf.String):
            return None
        text = str(value).strip()
    except (pikepdf.PdfError, ValueError, RuntimeError, UnicodeError):
        return None
    return text if _LANGUAGE_TAG.fullmatch(text) else None


def _accessible_languages(
    declared: dict[str, str | None], entries: list[dict], override: str | None
) -> tuple[str, list[str | None] | None]:
    """Resolve (document language, per-page languages) for an accessible export.

    An explicit user language wins for the whole document and no per-page language is written.
    Otherwise each output page keeps the language its source catalog declared, following
    reordering and repeats; the document language is the first output page's. Pages whose
    source declares nothing take the default only when some other page declares a language.
    """
    if override:
        return override, None
    page_langs = [declared.get(entry["source"]) for entry in entries]
    if not any(page_langs):
        return _DEFAULT_ACCESSIBLE_LANG, None
    resolved = [lang or _DEFAULT_ACCESSIBLE_LANG for lang in page_langs]
    return resolved[0], resolved


def _fit_dest(out: pikepdf.Pdf, page_index: int) -> Array:
    """Explicit /Fit destination to a page in the output document."""
    return Array([out.pages[page_index].obj, Name.Fit])


def _connector_dest(out: pikepdf.Pdf, page_index: int, link: dict) -> Array:
    """Frame a paired connector with nearby ink on its final target page.

    Absent points retain the historical whole-page jump. A present malformed
    point fails export instead of silently making a plausible but wrong link.
    /FitR uses a bounded visual CropBox window instead of /XYZ, whose chosen
    point lands at the viewer's top-left edge. The point remains exact in the
    public connector metadata. /UserUnit scales the raw destination coordinates
    on display and must not be applied a second time here.
    """
    if "target_point_n" not in link:
        return _fit_dest(out, page_index)
    point = link["target_point_n"]
    if (not isinstance(point, (list, tuple)) or len(point) != 2 or
            any(type(value) not in (float, int) or not math.isfinite(value) or
                not 0 <= value <= 1 for value in point)):
        raise ValueError("invalid connector target point")
    target = out.pages[page_index].obj
    geom = _page_geom(target)
    dw, dh = geom.display_size
    # At least one full 72-unit supported connector plus 24 units of context,
    # and roughly half the displayed page in either dimension. Tiny pages use
    # their entire CropBox. All dimensions are raw PDF user units, matching the
    # review mark appearance; /UserUnit is applied by the viewer.
    def visual_window(center: float, extent: float) -> tuple[float, float]:
        span = min(extent, max(extent * .55, 96.0))
        start = min(max(center * extent - span / 2, 0.0), extent - span)
        return start / extent, (start + span) / extent

    left, right = visual_window(float(point[0]), dw)
    top, bottom = visual_window(float(point[1]), dh)
    corners = [visual_to_user(geom, x, y) for x, y in
               ((left, top), (right, top), (left, bottom), (right, bottom))]
    return Array([target, Name.FitR,
                  min(x for x, _ in corners), min(y for _, y in corners),
                  max(x for x, _ in corners), max(y for _, y in corners)])


def _source_dest(out: pikepdf.Pdf, page_index: int, rect_n: list[float]) -> Array:
    """Fit the chosen source figure tightly, preserving duplicate-row identity."""
    geom = _page_geom(out.pages[page_index].obj)
    dw, dh = geom.display_size
    x0, y0, x1, y1 = (float(v) for v in rect_n)
    if not all(0 <= v <= 1 for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        raise ValueError("invalid tape source rectangle")
    # A broad /FitR can show a comparative figure with the same amount and
    # make a link look ambiguous. Keep only a small margin around the exact
    # selected box. The receiver can zoom out for page context after landing.
    margin = 2.0
    left = max(0.0, x0 - margin / dw)
    top = max(0.0, y0 - margin / dh)
    right = min(1.0, x1 + margin / dw)
    bottom = min(1.0, y1 + margin / dh)
    corners = (visual_to_user(geom, x, y) for x, y in ((left, top), (right, bottom)))
    a, b = corners
    return Array([out.pages[page_index].obj, Name.FitR,
                  min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])])


def _tape_row_rect(geom: PageGeom, spec: dict, line_index: int) -> tuple[float, float, float, float]:
    """Normalized visual rectangle covering one printed tape line."""
    from .appearance import tape_metrics, tape_size

    w, h = tape_size(spec["lines"], spec.get("size"))
    _, line_h, pad = tape_metrics(spec.get("size"))
    dw, dh = geom.display_size
    nx, ny = center_on_page(geom, float(spec["nx"]), float(spec["ny"]), w, h)
    left = nx * dw - w / 2
    top = ny * dh - h / 2
    return ((left + pad / 2) / dw,
            (top + pad + line_index * line_h) / dh,
            (left + w - pad / 2) / dw,
            (top + pad + (line_index + 1) * line_h) / dh)


def _refuse_cut_off(geom: PageGeom, spec: dict, page_number: int) -> None:
    """Stop a sent copy that would lose figures or words off the page edge.

    An editable save is never stopped: the binder keeps the full content.
    """
    if spec["kind"] == "tape" and appearance.tape_exceeds_page(geom, spec["lines"], spec.get("size")):
        raise ValueError(
            f"The calculator tape on page {page_number} is larger than the page, so amounts would be "
            "cut off. Make its text smaller or split it into shorter tapes, then try again.")
    if spec["kind"] == "textbox" and shapes.note_exceeds_page(geom, spec):
        raise ValueError(
            f"The text note on page {page_number} has more words than the page can hold. "
            "Shorten it or split it into two notes, then try again.")


def _placement_matrix(form: pikepdf.Stream, rect: list[float]) -> tuple[float, ...]:
    """The matrix a viewer would use to fit an appearance stream into /Rect.

    This is PDF 2.0 12.5.5 (appearance streams) done by hand: transform the
    form's /BBox by its /Matrix, take the bounding box of the result, and map
    that onto /Rect. Deriving it rather than assuming identity is what keeps a
    flattened mark pixel-identical to the annotation it replaces on rotated
    pages, where /Matrix carries the rotation compensation.
    """
    a, b, c, d, e, f = (
        float(v) for v in form.get(Name.Matrix, Array([1, 0, 0, 1, 0, 0]))
    )
    bx0, by0, bx1, by1 = (float(v) for v in form.BBox)
    corners = ((bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1))
    xs = [a * x + c * y + e for x, y in corners]
    ys = [b * x + d * y + f for x, y in corners]
    tx0, tx1, ty0, ty1 = min(xs), max(xs), min(ys), max(ys)

    rx0, rx1 = min(rect[0], rect[2]), max(rect[0], rect[2])
    ry0, ry1 = min(rect[1], rect[3]), max(rect[1], rect[3])
    sx = (rx1 - rx0) / (tx1 - tx0) if tx1 > tx0 else 1.0
    sy = (ry1 - ry0) / (ty1 - ty0) if ty1 > ty0 else 1.0
    return (sx, 0.0, 0.0, sy, rx0 - tx0 * sx, ry0 - ty0 * sy)


def _flatten_op(page: pikepdf.Page, annot: pikepdf.Object) -> bytes:
    """Content-stream operators that paint an annotation's normal appearance
    onto the page itself. Returns the ops; the caller appends them.

    The appearance Form XObject is reused verbatim, so a flattened mark is the
    same drawing the annotation would have shown — only now it is page content
    that no viewer can select, drag, or delete.
    """
    form = annot.AP.N
    rect = [float(v) for v in annot.Rect]
    name = page.add_resource(form, Name.XObject, prefix="WptM")
    m = " ".join(f"{v:.6f}".rstrip("0").rstrip(".") or "0" for v in _placement_matrix(form, rect))
    return f"q {m} cm {name} Do Q".encode("ascii")


_NO_OBJECT = (0, 0)


def _has_indirect(value) -> bool:
    """Whether a direct container holds an indirect reference anywhere inside."""
    if not isinstance(value, pikepdf.Object):
        return False
    if value.objgen != _NO_OBJECT:
        return True
    if isinstance(value, Dictionary):
        return any(_has_indirect(value[key]) for key in value.keys())
    if isinstance(value, Array):
        return any(_has_indirect(item) for item in value)
    return False


def _detach(value):
    """A value safe to store in a new dictionary without sharing direct state.

    Indirect objects (streams, other annotations, pages) stay references. A
    direct dictionary or array is rebuilt so a later in-place edit of one
    occurrence cannot reach the other. A container with no references inside is
    copied through its exact serialization, which keeps every number as written.
    """
    if not isinstance(value, pikepdf.Object) or value.objgen != _NO_OBJECT:
        return value
    if isinstance(value, (Dictionary, Array)):
        if not _has_indirect(value):
            return pikepdf.Object.parse(value.unparse())
        if isinstance(value, Dictionary):
            copy = Dictionary()
            for key in value.keys():
                copy[key] = _detach(value[key])
            return copy
        return Array([_detach(item) for item in value])
    return value


def _clone_annotation(out: pikepdf.Pdf, annot: pikepdf.Object) -> pikepdf.Object:
    """An independent indirect copy of one annotation dictionary.

    Content, author, rectangle and appearance are carried over unchanged. The
    appearance streams themselves are shared read-only resources; only the
    dictionaries that name them are separate.
    """
    clone = Dictionary()
    for key in annot.keys():
        value = annot[key]
        if (key == "/AP" and isinstance(value, Dictionary)
                and value.objgen != _NO_OBJECT):
            appearance_copy = Dictionary()
            for state in value.keys():
                appearance_copy[state] = _detach(value[state])
            value = appearance_copy
        clone[key] = _detach(value)
    return out.make_indirect(clone)


def _is_separable(annot) -> bool:
    """Annotations this step may duplicate. Widgets belong to the form-field
    tree, which assembly (add_pages_from) already copies and renames; they are
    never cloned here."""
    return isinstance(annot, Dictionary) and annot.get(Name.Subtype) != Name.Widget


def _separate_repeated_annotations(out: pikepdf.Pdf, entries: list[dict]) -> None:
    """Give every reused source page its own annotations in the output.

    Copying one source page into the binder twice yields two page objects that
    still share the same indirect annotation objects (and often the same /Annots
    array). One edit, or one later /P repair, would then change both pages.

    The first output page that lists an annotation keeps it. Each later page
    gets an independent indirect copy in a fresh /Annots array, in the same
    order. Related references are then re-pointed per occurrence:

    * /Popup, a Popup's /Parent and /IRT resolve to the copy on the same page.
      Equal bodies are irrelevant; identity is the object number only.
    * A reference to an annotation on another output page goes to the matching
      occurrence there (the n-th copy of this source page links to the n-th
      copy of the target page, clamped to the last), as native links do.
    * A reference whose target is not on any output page is left as written.
    * A Popup that is not listed in /Annots is copied on demand.

    Occurrences are identified by the binder's own source key and page index,
    never by file name or content, so same-named PDFs stay separate. Widgets,
    pages without annotations, and inputs are not touched.
    """
    ordinals: list[int] = []
    seen: dict[tuple, int] = {}
    for entry in entries:
        key = (entry["source"], entry["index"])
        ordinals.append(seen.get(key, 0))
        seen[key] = ordinals[-1] + 1
    pages = [out.pages[position].obj for position in range(len(entries))]

    owners: dict[tuple, list[int]] = {}
    for position, page_obj in enumerate(pages):
        annots = page_obj.get(Name.Annots)
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if _is_separable(annot) and annot.objgen != _NO_OBJECT:
                listed = owners.setdefault(annot.objgen, [])
                if not listed or listed[-1] != position:
                    listed.append(position)

    claimed: set[tuple] = set()
    claimed_arrays: set[tuple] = set()
    clones: set[tuple] = set()
    local: dict[int, dict[tuple, pikepdf.Object]] = {}
    plans: dict[int, list] = {}
    for position, page_obj in enumerate(pages):
        annots = page_obj.get(Name.Annots)
        if not isinstance(annots, Array):
            continue
        later = ordinals[position] > 0
        array_id = annots.objgen
        rebuild = (array_id != _NO_OBJECT and array_id in claimed_arrays) or (
            later and array_id == _NO_OBJECT)
        mine: dict[tuple, pikepdf.Object] = {}
        members: list = []
        kept: set[tuple] = set()
        cloned = False
        for annot in annots:
            if not _is_separable(annot):
                members.append(annot)
                continue
            ident = annot.objgen
            if ident != _NO_OBJECT and ident in mine:
                members.append(mine[ident])
            elif (ident != _NO_OBJECT and ident in claimed) or (
                    ident == _NO_OBJECT and later):
                clone = _clone_annotation(out, annot)
                clones.add(clone.objgen)
                if ident != _NO_OBJECT:
                    mine[ident] = clone
                members.append(clone)
                cloned = True
            else:
                members.append(annot)
                if ident != _NO_OBJECT:
                    mine[ident] = annot
                    kept.add(ident)
        claimed |= kept
        if array_id != _NO_OBJECT:
            claimed_arrays.add(array_id)
        local[position] = mine
        if rebuild or cloned:
            page_obj[Name.Annots] = out.make_indirect(Array(members))
            plans[position] = members

    def target_for(position: int, ref):
        ident = ref.objgen
        if ident == _NO_OBJECT:
            return None
        own = local.get(position, {}).get(ident)
        if own is not None:
            return own
        positions = owners.get(ident)
        if not positions:
            return None
        return local.get(positions[min(ordinals[position], len(positions) - 1)],
                         {}).get(ident)

    for position, members in plans.items():
        page_obj = pages[position]
        done: set[tuple] = set()
        for annot in members:
            if not _is_separable(annot):
                continue
            if annot.objgen != _NO_OBJECT:
                if annot.objgen in done:
                    continue
                done.add(annot.objgen)
            is_clone = annot.objgen in clones
            keys = ["/Popup", "/IRT"]
            if annot.get(Name.Subtype) == Name("/Popup"):
                keys.append("/Parent")
            for key in keys:
                ref = annot.get(key)
                if not isinstance(ref, Dictionary) or ref.objgen == _NO_OBJECT:
                    continue
                new = target_for(position, ref)
                if (new is None and is_clone and key == "/Popup"
                        and ref.objgen not in owners
                        and ref.get(Name.Subtype) == Name("/Popup")):
                    # A Popup that /Annots never listed: the copy of its note
                    # needs its own, tied back to that copy only.
                    new = _clone_annotation(out, ref)
                    clones.add(new.objgen)
                    local[position][ref.objgen] = new
                    if Name("/P") in new:
                        new[Name("/P")] = page_obj
                    if isinstance(new.get("/Parent"), Dictionary):
                        new[Name("/Parent")] = annot
                if new is not None and new.objgen != ref.objgen:
                    annot[key] = new
            if is_clone and Name("/P") in annot:
                annot[Name("/P")] = page_obj


_REFERENCE_KEYS = ("/Popup", "/IRT", "/Parent")


def _subtype_of(annot) -> str | None:
    value = annot.get(Name.Subtype)
    return str(value) if isinstance(value, Name) else None


def _rect_of(annot) -> tuple | None:
    try:
        return tuple(float(value) for value in annot.get(Name("/Rect")))
    except (TypeError, ValueError, pikepdf.PdfError):
        return None


def _slot_facts(annot) -> tuple | None:
    """Plain-Python facts about one source annotation slot.

    ``(object id, subtype, rect, {key: target object id}, popup's parent id)``.
    Object ids are source-document ids; they mean nothing in the output and are
    only ever compared with other ids of the same source key. Nothing here keeps
    a pikepdf object, so the facts survive whatever assembly does to the source.
    """
    if not isinstance(annot, Dictionary):
        return None
    links: dict[str, tuple] = {}
    for key in _REFERENCE_KEYS:
        ref = annot.get(key)
        if isinstance(ref, Dictionary) and ref.objgen != _NO_OBJECT:
            links[key] = ref.objgen
    popup_parent = None
    popup = annot.get("/Popup")
    if isinstance(popup, Dictionary) and popup.objgen != _NO_OBJECT:
        parent = popup.get("/Parent")
        if isinstance(parent, Dictionary) and parent.objgen != _NO_OBJECT:
            popup_parent = parent.objgen
    return (annot.objgen, _subtype_of(annot), _rect_of(annot), links, popup_parent)


def _capture_annotation_graph(sources: dict, entries: list[dict]) -> dict[tuple, list | None]:
    """Annotation identity of every included source page, before any copy.

    Call before the first ``add_pages_from``. Keyed by ``(source key, page
    index)``; the value lists one fact tuple per original /Annots slot (``None``
    for a slot that is not a dictionary), or is ``None`` when the page has no
    usable /Annots array. Assembly with an AcroForm may replace annotation
    objects with copies, so output object numbers cannot be compared with the
    source's afterwards; the source slot is what stays stable.
    """
    graph: dict[tuple, list | None] = {}
    for entry in entries:
        ident = (entry["source"], entry["index"])
        if ident in graph:
            continue
        graph[ident] = None
        index = entry["index"]
        if type(index) is not int or index < 0:
            continue
        try:
            annots = sources[entry["source"]].pages[index].obj.get(Name.Annots)
            if isinstance(annots, Array):
                graph[ident] = [_slot_facts(annot) for annot in annots]
        except (IndexError, TypeError, ValueError, pikepdf.PdfError):
            graph[ident] = None
    return graph


def _rebind_imported_references(out: pikepdf.Pdf, entries: list[dict],
                                graph: dict[tuple, list | None]) -> None:
    """Point /Popup, a Popup's /Parent and /IRT at the annotations each output
    page actually lists.

    When a source has an AcroForm, assembly copies the page's annotations, and
    a copied note's /Popup (or reply's /IRT) can still name the uncopied object
    that no page lists. Object numbers cannot tell which listed object that was,
    so the pre-import ``graph`` does: an output annotation is paired with its
    source annotation by (source key, original page index, original /Annots
    slot), and each reference is re-pointed at the listed object in the slot
    its source target occupied. A target on another included page goes to the
    matching occurrence (the n-th copy of this page uses the n-th copy of the
    target page, clamped to the last), as in ``_separate_repeated_annotations``.

    Nothing is inferred from text, names or rectangles beyond a check that the
    output page still lines up with its source page. A page is left alone when
    the slot count, a subtype or a rectangle differs; an annotation is left
    alone when it is not uniquely listed; a target is left alone when its source
    object is listed more than once or not at all (except that a note's
    reciprocal Popup nobody lists gets its own copy rather than a stale one).
    Widgets and form fields are never modified.
    """
    occurrences: dict[tuple, list[int]] = {}
    ordinals: list[int] = []
    for position, entry in enumerate(entries):
        seen = occurrences.setdefault((entry["source"], entry["index"]), [])
        ordinals.append(len(seen))
        seen.append(position)
    pages = [out.pages[position].obj for position in range(len(entries))]

    listings: dict[tuple, int] = {}
    for page_obj in pages:
        annots = page_obj.get(Name.Annots)
        if isinstance(annots, Array):
            for annot in annots:
                if isinstance(annot, Dictionary) and annot.objgen != _NO_OBJECT:
                    listings[annot.objgen] = listings.get(annot.objgen, 0) + 1

    def lines_up(item, fact) -> bool:
        if fact is None:
            return not isinstance(item, Dictionary)
        return (isinstance(item, Dictionary) and _subtype_of(item) == fact[1]
                and _rect_of(item) == fact[2])

    aligned: dict[int, list] = {}
    for position, entry in enumerate(entries):
        facts = graph.get((entry["source"], entry["index"]))
        annots = pages[position].get(Name.Annots)
        if facts is None or not isinstance(annots, Array) or len(annots) != len(facts):
            continue
        items = list(annots)
        if all(lines_up(item, fact) for item, fact in zip(items, facts)):
            aligned[position] = items

    # (source key, source object id) -> (page index, slot); None when that
    # object is listed more than once, so it cannot name a single slot.
    homes: dict[tuple, tuple | None] = {}
    for (source_key, index), facts in graph.items():
        for slot, fact in enumerate(facts or ()):
            if fact is None or fact[0] == _NO_OBJECT:
                continue
            home_key = (source_key, fact[0])
            homes[home_key] = None if home_key in homes else (index, slot)

    def resolve(position: int, wanted: tuple):
        entry = entries[position]
        home = homes.get((entry["source"], wanted))
        if home is None:
            return None
        index, slot = home
        if index == entry["index"]:
            target_position = position
        else:
            candidates = occurrences.get((entry["source"], index))
            if not candidates:
                return None
            target_position = candidates[min(ordinals[position], len(candidates) - 1)]
        items = aligned.get(target_position)
        return items[slot] if items is not None else None

    used_popups: set[tuple] = set()
    for position, items in aligned.items():
        entry = entries[position]
        source_key = entry["source"]
        facts = graph[(source_key, entry["index"])]
        for annot, fact in zip(items, facts):
            if (fact is None or not _is_separable(annot) or annot.objgen == _NO_OBJECT
                    or listings.get(annot.objgen) != 1):
                continue
            ident, subtype, _, links, popup_parent = fact
            keys = ["/Popup", "/IRT"]
            if subtype == "/Popup":
                keys.append("/Parent")
            for key in keys:
                wanted = links.get(key)
                current = annot.get(key)
                if wanted is None or not isinstance(current, Dictionary):
                    continue
                target = resolve(position, wanted)
                if target is not None and target.objgen != _NO_OBJECT:
                    if target.objgen != current.objgen:
                        annot[key] = target
                    if key == "/Popup":
                        used_popups.add(target.objgen)
                    continue
                if (key == "/Popup" and (source_key, wanted) not in homes
                        and ident != _NO_OBJECT and popup_parent == ident
                        and current.objgen != _NO_OBJECT
                        and current.get(Name.Subtype) == Name("/Popup")):
                    # The source's own unlisted Popup. Keep it only when it is
                    # this note's alone; otherwise this note gets its own copy.
                    parent = current.get("/Parent")
                    if (isinstance(parent, Dictionary) and parent.objgen == annot.objgen
                            and current.objgen not in used_popups):
                        used_popups.add(current.objgen)
                        if Name("/P") in current and (
                                not isinstance(current.get("/P"), Dictionary)
                                or current["/P"].objgen != pages[position].objgen):
                            current[Name("/P")] = pages[position]
                        continue
                    copy = _clone_annotation(out, current)
                    copy[Name("/Parent")] = annot
                    if Name("/P") in copy:
                        copy[Name("/P")] = pages[position]
                    annot[key] = copy
                    used_popups.add(copy.objgen)


def _outline_dest(out: pikepdf.Pdf, node: dict, idx: int, warnings: list[str]) -> Array:
    """The bookmark's native view on its output page; /Fit when it has none.

    The page reference always comes from the final page order. A saved view
    that is not valid is replaced by /Fit and reported, never written as-is.
    """
    if node.get("dest") is None:
        return _fit_dest(out, idx)
    checked = outline_dest.view_from_wire(node["dest"])
    if checked is None:
        warnings.append(f"Bookmark \"{sanitize_text(str(node['title']))}\" has an invalid "
                        "saved destination; it opens the page fit to the window.")
        return _fit_dest(out, idx)
    return outline_dest.build_dest(out.pages[idx].obj, *checked)


def _build_outline_items(
    out: pikepdf.Pdf, nodes: list[dict], final_index: dict[str, int],
    warnings: list[str] | None = None,
) -> list[OutlineItem]:
    warnings = [] if warnings is None else warnings
    items: list[OutlineItem] = []
    for node in nodes:
        idx = final_index[node["page"]]
        item = OutlineItem(sanitize_text(str(node["title"])), _outline_dest(out, node, idx, warnings))
        for child in _build_outline_items(out, node.get("children", []), final_index, warnings):
            item.children.append(child)
        items.append(item)
    return items


def _drop_reservation(output: Path, reserved: os.stat_result) -> None:
    """Remove the empty file that held a name, unless another program has it now."""
    try:
        found = os.lstat(output)
        if os.path.samestat(found, reserved) and found.st_size == 0:
            os.unlink(output)
    except OSError:
        pass


def _publish_new(temporary: Path, output: Path) -> None:
    """Give a finished file its name only if nothing has that name yet."""
    try:
        try:
            _publish_exclusively(str(temporary), output)
        except ValueError:
            # This volume cannot do that in one step. Take the name, then fill it.
            descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                reserved = os.fstat(descriptor)
            finally:
                os.close(descriptor)
            try:
                # Fill only the reservation itself. If it is gone, or another program's
                # file (even an empty one) is there, the name is no longer ours.
                try:
                    found = os.lstat(output)
                except FileNotFoundError:
                    found = None
                if found is None or found.st_size or not os.path.samestat(found, reserved):
                    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(output))
                os.replace(temporary, output)
            except BaseException:
                _drop_reservation(output, reserved)
                raise
    except FileExistsError:
        raise ValueError("export destination appeared while the export was being prepared") from None


def export_binder(spec: dict) -> dict:
    """Materialize a binder spec to a single PDF. Returns a result summary.

    Source files are opened read-only and never modified.
    To resume an editable binder, callers first run clean_copy and use its
    pages as sources. Direct imports preserve all source annotations, including
    marks produced by LedgerPDF, regardless of any embedded source session.
    """
    index_plan = None
    if "bookmark_index_preview_id" in spec:
        token = spec["bookmark_index_preview_id"]
        if (spec.get("flatten") is not True or not isinstance(token, str) or
                len(token) != 64 or any(char not in "0123456789abcdef" for char in token)):
            raise ValueError("A printable index requires a flattened export and valid preview ID.")
        def public_tree(nodes):
            if not isinstance(nodes, list):
                return nodes
            return [({"title": node.get("title"), "page": node.get("page"),
                      "children": public_tree(node.get("children", []))}
                     if isinstance(node, dict) else node) for node in nodes]
        entries = spec.get("pages")
        index_plan = plan_index({
            "pages": [({key: entry[key] for key in ("id", "source", "index", "rotate", "crop", "label")
                       if key in entry} if isinstance(entry, dict) else entry)
                      for entry in entries] if isinstance(entries, list) else entries,
            "bookmarks": public_tree(spec.get("bookmarks")),
            "source_fingerprints": {
                key: {"sha256": value.get("sha256")} if isinstance(value, dict) else value
                for key, value in (spec.get("source_fingerprints") or {}).items()
            },
        })
        if index_plan.preview_id != token:
            raise ValueError("The workpaper index preview is stale; preview the current binder again.")
    output = Path(spec["output"])
    link_warnings = []
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_output = output.with_name(f".{output.name}.{os.getpid()}.{uuid4().hex}.tmp.pdf")

    source_paths = {Path(value).resolve() for value in spec["sources"].values()}
    if output.resolve() in source_paths:
        raise ValueError("export destination must not overwrite a source file")

    # A saved session points at external source files. Refuse to export if any
    # one of those paths now contains different bytes: silently attaching old
    # review marks to a replacement PDF is worse than failing loudly.
    expected_fingerprints = spec.get("source_fingerprints", {})
    for key, expected in expected_fingerprints.items():
        actual = fingerprint_file(spec["sources"][key])
        if actual["sha256"] != expected.get("sha256"):
            raise ValueError(
                f"source changed since import: {spec['sources'][key]} "
                f"(expected {expected.get('sha256', 'unknown')}, got {actual['sha256']})"
            )

    try:
        with ExitStack() as stack:
            # An image or spreadsheet source is turned into pages in memory here
            # and is then indistinguishable from any other source for the rest of
            # export. The file on disk is never touched.
            sources: dict[str, pikepdf.Pdf] = {
                key: stack.enter_context(
                    documents.doc_to_pdf(path)
                    if documents.is_doc(path)
                    else sheets.sheet_to_pdf(path)
                    if sheets.is_sheet(path)
                    else images.image_to_pdf(path)
                    if images.is_image(path)
                    else pikepdf.open(path)
                )
                for key, path in spec["sources"].items()
            }
            out = stack.enter_context(pikepdf.new())
            source_structure = None
            # Read each source's declared language before pages are copied: the fresh output
            # catalog carries none of it.
            source_languages = (
                {key: _declared_language(pdf) for key, pdf in sources.items()}
                if spec.get("accessible") is True else {}
            )
            if spec.get("accessible") is True:
                from .accessible_structure_copy import prepare_source_structure

                source_structure = prepare_source_structure(sources, spec["pages"])
                if source_structure is not None and (
                    spec.get("annotations") or spec.get("links") or index_plan is not None
                    or (spec.get("session") is not None and spec.get("flatten") is not True)
                ):
                    from .accessible_export import AccessibleExportRefusal

                    raise AccessibleExportRefusal(
                        "UNSUPPORTED_SOURCE_STRUCTURE",
                        "Accessible export of already tagged pages does not yet support new binder "
                        "marks, links, printable indexes or editable sessions. No output was written.",
                    )

            # 1. Assemble pages in final order; record page_id -> final index.
            #    `rotate` is the user's DELTA on top of the source page's own
            #    /Rotate, applied here so annotation geometry (step 3) sees the
            #    final displayed orientation.
            final_index: dict[str, int] = {}
            # Record link lookups first: add_pages_from rewrites the in-memory
            # source catalog (name trees), so names must be read before it.
            link_facts = native_links.preserve_native_links(sources, spec["pages"])
            # Likewise record which source annotation sits in which /Annots
            # slot of each included page; assembly may copy them.
            annotation_graph = _capture_annotation_graph(sources, spec["pages"])
            form_sources = {key: FormSource(pdf, Path(spec["sources"][key]).name)
                            for key, pdf in sources.items()}
            for i, entry in enumerate(spec["pages"]):
                src = sources[entry["source"]]
                # add_pages_from, not pages.append: append alone drops the
                # document-level /AcroForm, so a filled W-9 or 8879 renders
                # with blank boxes where the client's answers were. This
                # carries the form fields (renaming on collision, e.g. the
                # same source imported twice).
                out.add_pages_from(src, [entry["index"]])
                final_index[entry["id"]] = i
            carry_form_settings(
                out,
                [(form_sources[entry["source"]], entry["index"], page)
                 for entry, page in zip(spec["pages"], out.pages, strict=True)],
                link_warnings,
            )

            # Repeated imports can inherit mutations made to their first
            # imported occurrence. Apply crop and rotation once all copies exist.
            # The crop is measured on the page as its source displays it, so it
            # comes before the turn. Everything placed below then sees the final
            # visible page.
            for page, entry in zip(out.pages, spec["pages"], strict=True):
                if spec.get("accessible") is not True:  # that export refuses such a page and says why
                    drop_crop_off_the_paper(page.obj)
                if entry.get("crop") is not None:
                    if not is_page_crop(entry["crop"]):
                        raise ValueError("A page crop in this binder is not valid.")
                    crop_page_object(page.obj, entry["crop"])
                delta = int(entry.get("rotate", 0)) % 360
                if delta:
                    page.obj.Rotate = (page_rotation(page.obj) + delta) % 360

            # A page used more than once arrives with the same annotation
            # objects on every copy. Separate them before anything below
            # repairs /P, retargets links or appends marks to a page's /Annots.
            _separate_repeated_annotations(out, spec["pages"])
            # A source with form fields has its annotations copied during
            # assembly, which leaves notes, popups and replies pointing at
            # objects no page lists. Rebind them by source slot.
            _rebind_imported_references(out, spec["pages"], annotation_graph)

            # Page labels live in the document catalog, not on the copied page
            # objects. Source trees cannot survive assembly/reorder as-is.
            # Omit the tree for an old unlabeled binder with no output override;
            # its viewers already display physical 1-based page numbers.
            if any("label" in entry for entry in spec["pages"]):
                write_page_labels(out, [entry.get("label", str(i + 1))
                                        for i, entry in enumerate(spec["pages"])])
            elif Name.PageLabels in out.Root:
                del out.Root.PageLabels

            # 2a. Source annotations are part of the imported document, even
            #     when LedgerPDF originally produced them. Editable reopen
            #     already removes its own generation through clean_copy before
            #     rebinding sources. Move imported editable metadata to source
            #     provenance so even older clean_copy implementations preserve
            #     these annotations. Do this before
            #     adding the current editable generation in steps 3 and 4.
            session_store.preserve_source_annotations(out)

            #     A source binder also carries an embedded session, and the
            #     page-level copy of it rides along on the page dictionary. It
            #     must come off here or a flattened distribution copy would
            #     arrive at the client carrying the firm's editable working
            #     session inside it. Step 6 re-embeds a fresh one when the save
            #     is a working save.
            session_store.strip_embedded_session(out)
            session_store.stamp_page_ids(out, None)

            # 2b. Normalize pre-existing annotations on imported pages: repoint /P
            #    at the new page so no annotation references its old document.
            for page in out.pages:
                if Name.Annots in page.obj:
                    for annot in page.obj.Annots:
                        if isinstance(annot, pikepdf.Dictionary) or (
                            isinstance(annot, pikepdf.Object)
                            and annot.get(Name.Type, None) == Name.Annot
                        ):
                            annot[Name("/P")] = page.obj

            # 2c. Native named and explicit local links keep their own target
            #     page in the final order. Each name resolves in its own source.
            link_warnings.extend(
                native_links.remap_native_links(out, link_facts, spec["pages"]))

            def _annots_array(page_obj: pikepdf.Object) -> pikepdf.Object:
                if Name.Annots not in page_obj:
                    page_obj.Annots = out.make_indirect(Array([]))
                return page_obj.Annots

            # 3. Our annotations (ticks, tapes).
            #    With flatten=True the very same appearance is painted into the page
            #    content instead of being attached as an annotation — the binder
            #    leaves the building as a flat record. The trade is deliberate and
            #    one-way: flattened marks carry no /WPT_Data, so that PDF can no
            #    longer be re-edited. The session file remains the editable master.
            flatten = bool(spec.get("flatten"))
            n_marks = 0
            pending_flat: dict[int, list[bytes]] = {}
            graphic_images: dict[str, pikepdf.Stream] = {}
            for i, a in enumerate(spec.get("annotations", [])):
                idx = final_index[a["page"]]
                page = out.pages[idx]
                page_obj = page.obj
                geom = _page_geom(page_obj)
                nm = f"wpt-{a['kind']}-{i:04d}"
                if flatten:
                    _refuse_cut_off(geom, a, idx + 1)
                if a["kind"] in ("tick", "cross", "text", "note", "conn", "date"):
                    annot = appearance.make_mark(out, geom, a, nm)
                elif a["kind"] == "graphic":
                    asset_id = a.get("assetId")
                    assets = spec.get("graphicAssets", {})
                    if (not isinstance(asset_id, str) or not isinstance(assets, dict) or
                            not isinstance(assets.get(asset_id), dict)):
                        raise ValueError("graphic mark references an unavailable asset")
                    if asset_id not in graphic_images:
                        pixels = graphic_stamps.verified_pixels(asset_id, assets[asset_id])
                        graphic_images[asset_id] = appearance.graphic_image(out, pixels)
                    annot = appearance.make_graphic_mark(out, geom, a, nm, graphic_images[asset_id])
                elif a["kind"] in ("rect", "ellipse", "line", "arrow", "highlight", "textbox"):
                    annot = shapes.make_shape(out, geom, a, nm)
                elif a["kind"] == "statusstamp":
                    annot = status.make_status_stamp(out, geom, a, nm)
                elif a["kind"] == "pageborder":
                    annot = status.make_page_border(out, geom, a, nm)
                elif a["kind"] == "pagenumber":
                    annot = status.make_page_number(out, geom, a, nm)
                elif a["kind"] == "tape":
                    annot = appearance.make_tape(
                        out, geom, a["nx"], a["ny"], a["lines"], a.get("tape", {}),
                        nm, author=appearance._display_author(a),
                        agent=a.get("by") == "agent",
                        font=a.get("size"),
                    )
                else:
                    raise ValueError(f"unknown annotation kind: {a['kind']}")
                if flatten:
                    pending_flat.setdefault(idx, []).append(_flatten_op(page, annot))
                else:
                    _annots_array(page_obj).append(annot)
                n_marks += 1

            # Balance imported content with q/Q before painting on top of it, so
            # a dirty source graphics state cannot smear or clip our marks.
            for idx, ops in pending_flat.items():
                page = out.pages[idx]
                page.contents_add(b"q\n", prepend=True)
                page.contents_add(b"\nQ\n" + b"\n".join(ops) + b"\n")

            # 4. Internal links.
            for i, ln in enumerate(spec.get("links", [])):
                idx = final_index[ln["page"]]
                page_obj = out.pages[idx].obj
                geom = _page_geom(page_obj)
                dest = _connector_dest(out, final_index[ln["target_page"]], ln)
                annot = appearance.make_link(
                    out, geom, tuple(ln["rect_n"]), dest, nm=f"wpt-link-{i:04d}"
                )
                _annots_array(page_obj).append(annot)

            # A tape's entry rows remain clickable in both editable and
            # flattened exports. The latter burns the card into page content,
            # but PDF link annotations still provide navigation without an
            # editable tape or a private session in the recipient file.
            for tape_index, tape in enumerate(spec.get("annotations", [])):
                if tape.get("kind") != "tape" or tape["page"] not in final_index:
                    continue
                row_page = out.pages[final_index[tape["page"]]].obj
                row_geom = _page_geom(row_page)
                for link_index, source in enumerate(tape.get("source_links", [])):
                    target = source.get("target_page")
                    row = source.get("entry_index")
                    if target not in final_index or not isinstance(row, int) or isinstance(row, bool):
                        link_warnings.append(f"Tape link {link_index + 1} has no source page or entry.")
                        continue
                    if row < 0 or row >= len(tape.get("tape", {}).get("entries", [])):
                        link_warnings.append(f"Tape link {link_index + 1} has no matching entry.")
                        continue
                    line = source.get("line_index")
                    if type(line) is not int or not 0 <= line < len(tape["lines"]):
                        link_warnings.append(f"Tape link {link_index + 1} has no printed line.")
                        continue
                    try:
                        dest = _source_dest(out, final_index[target], source.get("rect_n"))
                    except (TypeError, ValueError):
                        link_warnings.append(f"Tape link {link_index + 1} has an unavailable source rectangle.")
                        continue
                    rect = _tape_row_rect(row_geom, tape, line)
                    annot = appearance.make_link(
                        out, row_geom, rect, dest,
                        nm=f"wpt-tape-link-{tape_index:04d}-{link_index:04d}"
                    )
                    _annots_array(row_page).append(annot)
                stated = tape.get("stated_source_link")
                if stated is not None:
                    if not isinstance(stated, dict) or set(stated) != {"line_index", "target_page", "rect_n"}:
                        raise ValueError("invalid stated-total source link")
                    target = stated["target_page"]
                    line = stated["line_index"]
                    if target not in final_index or type(line) is not int or not 0 <= line < len(tape["lines"]):
                        raise ValueError("unavailable stated-total source link")
                    if "Stated total" not in tape["lines"][line]:
                        raise ValueError("stated-total source link has no matching printed row")
                    dest = _source_dest(out, final_index[target], stated["rect_n"])
                    rect = _tape_row_rect(row_geom, tape, line)
                    annot = appearance.make_link(
                        out, row_geom, rect, dest,
                        nm=f"wpt-stated-link-{tape_index:04d}"
                    )
                    _annots_array(row_page).append(annot)

            # 5. Bookmarks (file-level + nested imported outlines, retargeted).
            if index_plan is not None:
                append_bookmark_index(out, index_plan)
            with out.open_outline() as outline:
                for item in _build_outline_items(out, spec.get("bookmarks", []), final_index,
                                                 link_warnings):
                    outline.root.append(item)
                if index_plan is not None:
                    outline.root.append(OutlineItem(index_plan.outline_title,
                        _fit_dest(out, index_plan.binder_page_count)))
            # Colour/bold has to wait until the outline exists — pikepdf's
            # OutlineItem has no object until it is written.
            status.style_outline(out, spec.get("bookmarks", []))

            # 6. The editable session, stored inside the binder (issue #3).
            #    Flattening and embedding are mutually exclusive by design:
            #    flattened marks are painted into the page content and can never
            #    be lifted back out, so a flattened binder is the copy that
            #    leaves the firm, not a file anyone can reopen and edit. Writing
            #    a session into one would promise an edit that cannot happen.
            session = spec.get("session")
            session_bytes = 0
            if session is not None and not flatten:
                graphic_stamps.match_editable_marks(spec.get("annotations", []), session)
                # The rebound working binder carries the text edit's source
                # revision. A new binder importing pages has no such lineage.
                if "binder" in sources:
                    from .edit_copy import read_edit_provenance, write_edit_provenance
                    edit = read_edit_provenance(sources["binder"])
                    if edit:
                        write_edit_provenance(out, edit)
                session_bytes = session_store.embed_session(out, session)

            # A flattened copy deliberately has no session, but the app still
            # needs to distinguish it from an ordinary source PDF. Otherwise it
            # opens the copy as a fresh binder and the permanent note icons look
            # like broken clickable comments. This boolean contains no client
            # data or source path. Older outputs are recognized by their WptM
            # appearance resources; see session_store.is_flattened_copy.
            if flatten:
                out.Root[session_store.WPT_FLATTENED] = True

            # A source that relies on /NeedAppearances ships filled values with
            # no appearance streams; generate them so the values render in
            # viewers that ignore that flag. Fields carrying their own
            # appearances are left untouched.
            if out.acroform.exists:
                out.acroform.generate_appearances_if_needed()

            accessible_info = None
            if spec.get("accessible") is True:
                from .accessible_export import AccessibleExportRefusal, apply_accessible_tagging
                a_meta = spec.get("accessible_meta") if isinstance(spec.get("accessible_meta"), dict) else {}
                if source_structure is not None:
                    from .accessible_structure_copy import install_source_structure

                    if any(a_meta.get(key) for key in ("headings", "tables", "reading_order")):
                        raise AccessibleExportRefusal(
                            "UNSUPPORTED_SOURCE_STRUCTURE",
                            "The selected pages already have tags. Export with their existing structure "
                            "without a new heading, table or reading-order map.",
                        )
                    install_source_structure(out, source_structure)
                explicit_lang = str(a_meta.get("lang") or "").strip() or None
                document_lang, page_langs = _accessible_languages(
                    source_languages, spec["pages"], explicit_lang
                )
                accessible_info = apply_accessible_tagging(
                    out,
                    title=a_meta.get("title"),
                    lang=document_lang,
                    headings=a_meta.get("headings"),
                    tables=a_meta.get("tables"),
                    reading_order=a_meta.get("reading_order"),
                    page_langs=page_langs,
                )

            if accessible_info is not None:
                out.save(temp_output, min_version="1.7")
            else:
                out.save(temp_output)

        # 6. Validate the temporary artifact before it can replace a prior good
        #    binder. Syntax warnings are treated as export failure for a record.
        with pikepdf.open(temp_output) as reopened:
            problems = reopened.check_pdf_syntax()
            n_pages = len(reopened.pages)
        if problems:
            raise ValueError(f"export validation failed: {'; '.join(str(p) for p in problems)}")

        # Recheck identity after materialization to catch a source changed while
        # qpdf was reading it. Only then durably replace the destination.
        for key, expected in expected_fingerprints.items():
            actual = fingerprint_file(spec["sources"][key])
            if actual["sha256"] != expected.get("sha256"):
                raise ValueError(f"source changed during export: {spec['sources'][key]}")

        # Windows requires a writable handle to fsync: _commit() on a
        # read-only fd raises EBADF, where POSIX is happy to flush one.
        with temp_output.open("rb+") as handle:
            os.fsync(handle.fileno())
        output_sha256 = fingerprint_file(str(temp_output))["sha256"]
        # MCP exports carry the destination state observed under their
        # cross-process lease. Recheck it at the last possible moment: another
        # program does not honor our lock and could save or create this path
        # while the new PDF is being materialized. The assertion turns that
        # race into a refusal rather than replacing a person's newer bytes.
        output_guard = spec.get("output_guard")
        new_name = False
        if output_guard:
            expected_output_sha256 = output_guard.get("sha256")
            if expected_output_sha256 is not None:
                if not output.exists():
                    raise ValueError(
                        "export destination changed while the replacement was being prepared"
                    )
                actual_output_sha256 = fingerprint_file(str(output))["sha256"]
                if actual_output_sha256 != expected_output_sha256:
                    raise ValueError(
                        "export destination changed while the replacement was being prepared"
                    )
            elif output_guard.get("must_not_exist"):
                new_name = True
            else:
                raise ValueError("invalid export output guard")
        if new_name:
            _publish_new(temp_output, output)
        else:
            os.replace(temp_output, output)
        try:
            directory_fd = os.open(output.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    finally:
        temp_output.unlink(missing_ok=True)

    return {
        "output": str(output),
        "output_sha256": output_sha256,
        "pages": n_pages,
        "marks": n_marks,
        "flattened": flatten,
        "session_bytes": session_bytes,
        "final_index": final_index,
        "check_problems": [],
        "link_warnings": link_warnings,
        **({"bookmark_index_pages": index_plan.index_page_count,
            "bookmark_index_preview_id": index_plan.preview_id} if index_plan else {}),
        **({"accessible": accessible_info} if accessible_info else {}),
    }
