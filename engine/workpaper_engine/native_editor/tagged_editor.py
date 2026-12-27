"""Tagged PDF structure-tree inspection, MCID-preserving edits, accessible insertions, and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from itertools import chain
import json
import math
import re
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String

from ..accessibility_inspection import _marked_state, _structure_tree_state
from ..geometry import PageGeom
from .content_parser import inspect_page, resolve_page_geometry
from .models import ImageObject, NativeEditRefusal, Rect, TextRun
from .object_editor import _rotated_rect, insert_image_bytes
from .paragraph_editor import (
    _state_ops_of_empty_block,
    _visual_pt_to_user,
    replace_paragraph_bytes,
    verify_edit_pixels,
)
from .textbox_editor import (
    _clone_dict,
    _rotated_bbox,
    _validate_textbox_spec,
    insert_text_box_bytes,
    is_stream_shared_across_pages,
    merge_textbox_patch,
    read_page_edit_objects,
    resolve_inherited_resources,
    strip_ledger_object_block,
    write_page_edit_objects,
)

MAX_STRUCT_NODES = 10_000
_INLINE_IMAGE_CLS = getattr(pikepdf, "ContentStreamInlineImage", None)
_NON_TEXT_PAINTING_OPS = frozenset({
    "Do", "sh",
    "S", "s", "f", "F", "f*", "B", "B*", "b", "b*",
    "BI", "ID", "EI", "INLINE IMAGE",
})
_PAINTING_OPS = _NON_TEXT_PAINTING_OPS | frozenset({"Tj", "TJ", "'", '"'})
_TEXT_OVERRIDE_KEYS = (Name('/ActualText'), Name('/Alt'), Name('/E'))
_LANGUAGE_KEY = Name('/Lang')
_LANGUAGE_TAG = re.compile(r'[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*')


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


def _parse_number_tree(node: Dictionary, out: dict[int, Any], seen: set[tuple[int, int]]) -> None:
    og = node.objgen
    if og != (0, 0):
        if og in seen:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Cyclic /ParentTree detected.")
        seen.add(og)
    nums = node.get(Name("/Nums"))
    if isinstance(nums, Array):
        for i in range(0, len(nums) - 1, 2):
            key = int(nums[i])
            out[key] = nums[i + 1]
    kids = node.get(Name("/Kids"))
    if isinstance(kids, Array):
        for kid in kids:
            if isinstance(kid, Dictionary):
                _parse_number_tree(kid, out, seen)


def _page_mcids_in_streams(page_obj: Dictionary) -> list[tuple[int, str]]:
    """Return [(mcid, tag), ...] found in a page's content stream(s)."""
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        return []
    page_resources = resolve_inherited_resources(page_obj)
    streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj) if isinstance(contents_obj, Array) else []
    found: list[tuple[int, str]] = []
    for s in streams:
        if not isinstance(s, Stream):
            continue
        ops = pikepdf.parse_content_stream(s)
        for args, operator in ops:
            if str(operator) == "BDC":
                props = _bdc_props_dict(args, page_resources)
                if props is not None and Name("/MCID") in props:
                    try:
                        found.append((int(props[Name("/MCID")]), str(args[0]).lstrip("/")))
                    except (TypeError, ValueError):
                        pass
    return found


def _mcid_ledger_ids_in_streams(page_obj: Dictionary) -> dict[int, str]:
    """Return {mcid: LedgerPDFId} for marked content blocks on page_obj."""
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        return {}
    page_resources = resolve_inherited_resources(page_obj)
    streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj) if isinstance(contents_obj, Array) else []
    mapping: dict[int, str] = {}
    for s in streams:
        if not isinstance(s, Stream):
            continue
        ops = pikepdf.parse_content_stream(s)
        for args, operator in ops:
            if str(operator) == "BDC":
                props = _bdc_props_dict(args, page_resources)
                if props is not None and Name("/MCID") in props and Name("/LedgerPDFId") in props:
                    try:
                        mapping[int(props[Name("/MCID")])] = str(props[Name("/LedgerPDFId")])
                    except (TypeError, ValueError):
                        pass
    return mapping


def _form_contains_mcid(
    form_obj: Stream,
    target_mcid: int,
    fallback_res: Dictionary | None,
    seen: set[tuple[int, int]],
    depth: int = 0,
) -> bool:
    if depth > 16:
        return True
    og = form_obj.objgen
    if og != (0, 0):
        if og in seen:
            return False
        seen.add(og)
    fres = form_obj.get(Name("/Resources"))
    eff_res = fres if isinstance(fres, Dictionary) else fallback_res
    ops = pikepdf.parse_content_stream(form_obj)
    xtable = eff_res.get(Name("/XObject")) if isinstance(eff_res, Dictionary) else None
    for args, operator in ops:
        oname = str(operator)
        if oname == "BDC":
            props = _bdc_props_dict(args, eff_res)
            if props is not None and Name("/MCID") in props:
                try:
                    if int(props[Name("/MCID")]) == target_mcid:
                        return True
                except (TypeError, ValueError):
                    pass
        elif oname == "Do" and len(args) == 1 and isinstance(xtable, Dictionary):
            xobj = xtable.get(Name("/" + str(args[0]).lstrip("/")))
            if isinstance(xobj, Stream) and xobj.get(Name("/Subtype")) == Name("/Form"):
                if _form_contains_mcid(xobj, target_mcid, eff_res, seen, depth + 1):
                    return True
    return False


@dataclass(frozen=True)
class _ParagraphMarkedScope:
    language: Any = None
    text_override: bool = False
    unresolved_properties: bool = False
    has_mcid: bool = False
    artifact: bool = False


def _marked_language(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, String):
        try:
            language = str(value)
        except (UnicodeError, ValueError):
            pass
        else:
            # The empty PDF language string explicitly identifies an unknown language.
            if not language or _LANGUAGE_TAG.fullmatch(language):
                return language
    raise NativeEditRefusal("TAGGED_LANGUAGE_CONFLICT", "The paragraph has an invalid marked-content language override.")


def _validate_mcid_exclusively_target_runs(
    page_obj: Dictionary,
    mcid: int,
    target_runs: list[TextRun],
) -> str | None:
    """Validate exclusive MCID ownership and return the language shared by its selected text."""
    if any(r.form_chain for r in target_runs):
        raise NativeEditRefusal("UNSUPPORTED_FORM_XOBJECT", "Text inside nested Form XObjects cannot be rewritten directly.")
    target_op_keys = {(r.stream_index, r.op_start) for r in target_runs}
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"Page has no /Contents for MCID {mcid}.")
    streams = [contents_obj] if isinstance(contents_obj, Stream) else [s for s in contents_obj if isinstance(s, Stream)] if isinstance(contents_obj, Array) else []
    page_resources = resolve_inherited_resources(page_obj)
    xtable = page_resources.get(Name("/XObject")) if isinstance(page_resources, Dictionary) else None

    found_target_block = False
    # Page content streams are concatenated, so an enclosing sequence can cross stream boundaries.
    root_scope = _ParagraphMarkedScope()
    scopes = [root_scope]
    languages: dict[str | None, str | None] = {}
    append_stream = max((stream_index for stream_index, _ in target_op_keys), default=-1)
    append_scope = root_scope
    for s_idx, stream in enumerate(streams):
        ops = pikepdf.parse_content_stream(stream)
        active_depth = 0
        for op_idx, (args, operator) in enumerate(ops):
            oname = str(operator)
            props = _bdc_props_dict(args, page_resources) if oname == "BDC" else None
            has_override = props is not None and any(key in props for key in _TEXT_OVERRIDE_KEYS)
            has_mcid = props is not None and Name("/MCID") in props
            if oname in ("BDC", "BMC"):
                parent = scopes[-1]
                scopes.append(_ParagraphMarkedScope(
                    language=props[_LANGUAGE_KEY] if props is not None and _LANGUAGE_KEY in props else parent.language,
                    text_override=has_override or parent.text_override,
                    unresolved_properties=parent.unresolved_properties or (oname == "BDC" and props is None),
                    has_mcid=has_mcid or parent.has_mcid,
                    artifact=parent.artifact or (bool(args) and str(args[0]) == "/Artifact"),
                ))
            elif oname == "EMC" and len(scopes) > 1:
                scopes.pop()

            if active_depth == 0:
                if props is not None and has_mcid:
                    try:
                        matches_mcid = int(props[Name("/MCID")]) == mcid
                    except (TypeError, ValueError):
                        matches_mcid = False
                    if matches_mcid:
                        if scopes[-1].artifact:
                            raise NativeEditRefusal(
                                "TAGGED_STRUCTURE_UNSAFE",
                                "The paragraph's marked content is nested inside an /Artifact sequence.",
                            )
                        if scopes[-1].text_override:
                            raise NativeEditRefusal(
                                "TAGGED_ACTUAL_TEXT_CONFLICT",
                                "Marked content for the paragraph or an enclosing sequence carries /ActualText, /Alt, or /E.",
                            )
                        active_depth = 1
                        found_target_block = True
                elif oname == "Do" and len(args) == 1 and isinstance(xtable, Dictionary):
                    xobj = xtable.get(Name("/" + str(args[0]).lstrip("/")))
                    if isinstance(xobj, Stream) and xobj.get(Name("/Subtype")) == Name("/Form"):
                        if _form_contains_mcid(xobj, mcid, page_resources, set()):
                            raise NativeEditRefusal(
                                "TAGGED_SHARED_MCID_UNSUPPORTED",
                                f"MCID {mcid} is shared with a nested Form XObject and cannot be safely edited.",
                            )
            else:
                if oname in ("BDC", "BMC"):
                    active_depth += 1
                    if has_mcid or has_override:
                        raise NativeEditRefusal(
                            "TAGGED_SHARED_MCID_UNSUPPORTED",
                            f"MCID {mcid} contains nested marked content metadata that cannot be safely rewritten.",
                        )
                elif oname == "EMC":
                    active_depth -= 1
                elif _is_painting_op(args, operator):
                    if (s_idx, op_idx) not in target_op_keys:
                        raise NativeEditRefusal(
                            "TAGGED_SHARED_MCID_UNSUPPORTED",
                            f"MCID {mcid} is shared with sibling, inline, or nested painted content outside this paragraph and cannot be safely edited.",
                        )
                    scope = scopes[-1]
                    # Reflow re-emits this text as real content, so nested artifact scope would be lost.
                    if scope.artifact:
                        raise NativeEditRefusal(
                            "TAGGED_STRUCTURE_UNSAFE",
                            "Painted text in the paragraph is nested inside an /Artifact sequence within its marked content.",
                        )
                    if scope.unresolved_properties:
                        raise NativeEditRefusal("TAGGED_LANGUAGE_CONFLICT", "The paragraph's marked-content properties could not be resolved.")
                    language = _marked_language(scope.language)
                    languages.setdefault(language.lower() if language is not None else None, language)
        if active_depth != 0:
            raise NativeEditRefusal(
                "TAGGED_STRUCTURE_UNSAFE",
                f"MCID {mcid} marked content block is unclosed or spans multiple content streams.",
            )
        if s_idx == append_stream:
            append_scope = scopes[-1]
    if not found_target_block:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"MCID {mcid} was not found in page content streams.")
    if len(languages) > 1:
        raise NativeEditRefusal("TAGGED_LANGUAGE_CONFLICT", "The paragraph uses more than one marked-content language.")
    language = next(iter(languages.values()), None)
    # Reflow appends to the edited stream. A wrapper opened later in it can still be active there.
    if append_scope.artifact:
        raise NativeEditRefusal(
            "TAGGED_STRUCTURE_UNSAFE",
            "The reflow would place real tagged text inside an unclosed /Artifact sequence.",
        )
    if append_scope.has_mcid or append_scope.text_override or append_scope.unresolved_properties:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "The reflow would enter unrelated marked content.")
    if language is None and append_scope.language is not None:
        raise NativeEditRefusal("TAGGED_LANGUAGE_CONFLICT", "The reflow would inherit a different marked-content language.")
    return language


def _read_parent_tree_map(pdf: pikepdf.Pdf) -> dict[int, Any]:
    root = pdf.Root
    st = root.get(Name("/StructTreeRoot"))
    if not isinstance(st, Dictionary):
        raise NativeEditRefusal("NOT_TAGGED_PDF", "Document has no /StructTreeRoot.")
    pt = st.get(Name("/ParentTree"))
    if not isinstance(pt, Dictionary):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Tagged PDF is missing /ParentTree.")
    out: dict[int, Any] = {}
    _parse_number_tree(pt, out, set())
    return out


def _write_flat_parent_tree(pdf: pikepdf.Pdf, st_root: Dictionary, mapping: dict[int, Any]) -> None:
    nums_arr: list[Any] = []
    for key in sorted(mapping):
        nums_arr.append(key)
        nums_arr.append(mapping[key])
    st_root[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=Array(nums_arr)))
    st_root[Name("/ParentTreeNextKey")] = (max(mapping) + 1) if mapping else 0


def _traverse_struct_tree(
    pdf: pikepdf.Pdf,
    st_root: Dictionary,
) -> tuple[list[dict[str, Any]], dict[tuple[int, int], tuple[Dictionary, str, str | None]]]:
    """Traverse /StructTreeRoot cleanly, verifying /P back-pointers and cycle freedom.

    Returns (reading_order_nodes, {(page_index, mcid): (elem_dict, role, alt_text)}).
    """
    page_objgen_to_idx = {page.obj.objgen: idx for idx, page in enumerate(pdf.pages)}
    role_map = st_root.get(Name("/RoleMap"))
    rm_dict = {str(k).lstrip("/"): str(v).lstrip("/") for k, v in role_map.items()} if isinstance(role_map, Dictionary) else {}

    nodes: list[dict[str, Any]] = []
    mcid_owners: dict[tuple[int, int], tuple[Dictionary, str, str | None]] = {}
    seen_elems: set[tuple[int, int]] = set()

    def walk(node: Dictionary, expected_parent: Dictionary, inherited_page_idx: int | None) -> None:
        if len(nodes) > MAX_STRUCT_NODES:
            raise NativeEditRefusal("TAGGED_STRUCTURE_TOO_LARGE", "Structure tree exceeds safety limit.")
        og = node.objgen
        if og != (0, 0):
            if og in seen_elems:
                raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Cyclic /StructElem reference detected.")
            seen_elems.add(og)

        # Verify /P parent back-pointer on every StructElem
        if node is not st_root:
            parent_ref = node.get(Name("/P"))
            if not isinstance(parent_ref, Dictionary) or parent_ref.objgen != expected_parent.objgen:
                raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Structure element /P parent pointer does not match its parent.")

        pg_ref = node.get(Name("/Pg"))
        cur_page_idx = page_objgen_to_idx.get(pg_ref.objgen, inherited_page_idx) if isinstance(pg_ref, Dictionary) else inherited_page_idx

        role = str(node.get(Name("/S"), "")).lstrip("/") if node is not st_root else "StructTreeRoot"
        mapped_role = rm_dict.get(role, role)
        alt_text = str(node[Name("/Alt")]) if Name("/Alt") in node else None
        actual_text = str(node[Name("/ActualText")]) if Name("/ActualText") in node else None
        lang = str(node[Name("/Lang")]) if Name("/Lang") in node else None

        direct_mcids: list[int] = []
        node_idx: int | None = None
        if node is not st_root:
            node_idx = len(nodes)
            nodes.append({
                "nodeId": f"se_{og[0]}_{og[1]}",
                "role": role,
                "mappedRole": mapped_role,
                "pageIndex": cur_page_idx,
                "mcids": direct_mcids,
                "altText": alt_text,
                "actualText": actual_text,
                "lang": lang,
            })

        kids = node.get(Name("/K"))
        kid_items = list(kids) if isinstance(kids, Array) else ([kids] if kids is not None else [])
        for item in kid_items:
            if isinstance(item, Dictionary):
                itype = item.get(Name("/Type"))
                if itype == Name("/MCR"):
                    m_pg = item.get(Name("/Pg"))
                    m_pidx = page_objgen_to_idx.get(m_pg.objgen, cur_page_idx) if isinstance(m_pg, Dictionary) else cur_page_idx
                    if Name("/MCID") in item and m_pidx is not None:
                        raw_mcid = item[Name("/MCID")]
                        if not _is_strict_int(raw_mcid) or raw_mcid < 0:
                            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Invalid /MCID in structure /MCR entry.")
                        mcid_val = int(raw_mcid)
                        if (m_pidx, mcid_val) in mcid_owners:
                            raise NativeEditRefusal(
                                "TAGGED_STRUCTURE_UNSAFE",
                                f"Duplicate StructElem ownership for page {m_pidx} MCID {mcid_val}.",
                            )
                        direct_mcids.append(mcid_val)
                        mcid_owners[(m_pidx, mcid_val)] = (node, role, alt_text)
                elif itype == Name("/OBJR"):
                    pass
                else:
                    if Name("/S") not in item:
                        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Child StructElem missing required /S role.")
                    walk(item, node, cur_page_idx)
            else:
                if not _is_strict_int(item) or item < 0:
                    raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Unsupported entry in structure /K array.")
                mcid_val = int(item)
                if cur_page_idx is None:
                    raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "MCID reference lacks an owning /Pg page.")
                if (cur_page_idx, mcid_val) in mcid_owners:
                    raise NativeEditRefusal(
                        "TAGGED_STRUCTURE_UNSAFE",
                        f"Duplicate StructElem ownership for page {cur_page_idx} MCID {mcid_val}.",
                    )
                direct_mcids.append(mcid_val)
                mcid_owners[(cur_page_idx, mcid_val)] = (node, role, alt_text)

        if node_idx is not None:
            nodes[node_idx]["mcids"] = direct_mcids

    walk(st_root, st_root, None)
    return nodes, mcid_owners


def inspect_structure_tree(pdf: pikepdf.Pdf) -> dict[str, Any]:
    """Inspect a tagged PDF's /StructTreeRoot, /ParentTree, MCIDs, and reading order."""
    root = pdf.Root
    if _marked_state(root) != "marked" or _structure_tree_state(root) != "present":
        raise NativeEditRefusal("NOT_TAGGED_PDF", "Document is not a valid marked tagged PDF.")
    st_root = root[Name("/StructTreeRoot")]
    parent_tree = _read_parent_tree_map(pdf)
    nodes, mcid_owners = _traverse_struct_tree(pdf, st_root)

    # Map MCID -> extracted text per page
    page_mcid_text: dict[tuple[int, int], str] = {}
    stream_mcids_by_page: dict[int, list[tuple[int, str]]] = {}
    for p_idx in range(len(pdf.pages)):
        page_obj = pdf.pages[p_idx].obj
        stream_mcids_by_page[p_idx] = _page_mcids_in_streams(page_obj)
        model = inspect_page(pdf, p_idx)
        for r in model.runs:
            if r.mcid is not None:
                key = (p_idx, r.mcid)
                prev = page_mcid_text.get(key, "")
                page_mcid_text[key] = (prev + " " + r.text).strip() if prev else r.text

    reading_order = []
    for n in nodes:
        p_idx = n["pageIndex"]
        texts = [page_mcid_text.get((p_idx, m), "") for m in n["mcids"] if p_idx is not None]
        item = dict(n)
        item["text"] = " ".join(t for t in texts if t).strip()
        reading_order.append(item)

    return {
        "marked": True,
        "structureTreePresent": True,
        "nodeCount": len(nodes),
        "mcidCount": len(mcid_owners),
        "readingOrder": reading_order,
        "parentTreeKeys": sorted(parent_tree.keys()),
        "streamMcidsByPage": {str(k): v for k, v in stream_mcids_by_page.items()},
    }


def validate_tagged_consistency(pdf_bytes: bytes) -> dict[str, Any]:
    """Validate before/after tagged PDF structure consistency, MCID pairing, ParentTree, and Alt text.

    Does NOT claim full PDF/UA certification (which requires an external PDF/UA validator).
    """
    issues: list[str] = []
    warnings: list[str] = []
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        root = pdf.Root
        marked = _marked_state(root)
        st_state = _structure_tree_state(root)
        if marked != "marked":
            issues.append(f"Document /MarkInfo /Marked is '{marked}' (expected 'marked').")
        if st_state != "present":
            issues.append(f"Document /StructTreeRoot state is '{st_state}' (expected 'present').")
        if issues:
            return {
                "valid": False,
                "issues": issues,
                "warnings": warnings,
                "pdfUaClaimed": False,
                "scope": "Structural MCID, ParentTree, /P back-pointer, and /Figure /Alt consistency check.",
            }

        try:
            info = inspect_structure_tree(pdf)
            parent_tree = _read_parent_tree_map(pdf)
            st_root = root[Name("/StructTreeRoot")]
            nodes, mcid_owners = _traverse_struct_tree(pdf, st_root)
        except (NativeEditRefusal, ValueError, TypeError) as exc:
            issues.append(str(getattr(exc, "message", exc)))
            return {
                "valid": False,
                "issues": issues,
                "warnings": warnings,
                "pdfUaClaimed": False,
                "scope": "Structural MCID, ParentTree, /P back-pointer, and /Figure /Alt consistency check.",
            }

        # Check every page's stream MCIDs vs ParentTree & StructTreeRoot (including cross-stream duplicates)
        stream_sets: dict[int, set[int]] = {}
        for p_idx in range(len(pdf.pages)):
            page_obj = pdf.pages[p_idx].obj
            stream_mcids = _page_mcids_in_streams(page_obj)
            seen_on_page: set[int] = set()
            dup_mcids: set[int] = set()
            for mcid_val, _tag in stream_mcids:
                if mcid_val in seen_on_page:
                    dup_mcids.add(mcid_val)
                seen_on_page.add(mcid_val)
            stream_sets[p_idx] = seen_on_page
            for d_mcid in sorted(dup_mcids):
                issues.append(f"Page {p_idx} contains duplicate BDC entries for MCID {d_mcid}.")

            sp_key = page_obj.get(Name("/StructParents"))
            if stream_mcids and sp_key is None:
                issues.append(f"Page {p_idx} uses marked content MCIDs but lacks /StructParents.")
                continue
            if sp_key is not None:
                try:
                    sp_id = int(sp_key)
                except (TypeError, ValueError):
                    issues.append(f"Page {p_idx} has non-integer /StructParents.")
                    continue
                pt_entry = parent_tree.get(sp_id)
                if not isinstance(pt_entry, Array):
                    issues.append(f"Page {p_idx} /StructParents={sp_id} missing Array entry in /ParentTree.")
                    continue
                for mcid_val, _tag in stream_mcids:
                    if not (0 <= mcid_val < len(pt_entry)) or not isinstance(pt_entry[mcid_val], Dictionary):
                        issues.append(f"Page {p_idx} stream MCID {mcid_val} has no /ParentTree StructElem target.")
                    if (p_idx, mcid_val) not in mcid_owners:
                        issues.append(f"Page {p_idx} stream MCID {mcid_val} is orphaned from /StructTreeRoot.")

        # Check every StructTreeRoot MCID exists in its page's stream and ParentTree
        for (p_idx, mcid_val), (elem, role, alt_text) in mcid_owners.items():
            if mcid_val not in stream_sets.get(p_idx, set()):
                issues.append(f"StructElem /{role} references MCID {mcid_val} missing from page {p_idx} stream.")
            sp_key = pdf.pages[p_idx].obj.get(Name("/StructParents"))
            if sp_key is not None:
                try:
                    pt_arr = parent_tree.get(int(sp_key))
                except (TypeError, ValueError):
                    pt_arr = None
                if not isinstance(pt_arr, Array) or not (0 <= mcid_val < len(pt_arr)) or not isinstance(pt_arr[mcid_val], Dictionary) or pt_arr[mcid_val].objgen != elem.objgen:
                    issues.append(f"ParentTree mismatch for page {p_idx} MCID {mcid_val}.")
            if role == "Figure" and not (alt_text and alt_text.strip()):
                warnings.append(f"Figure on page {p_idx} (MCID {mcid_val}) is missing /Alt alternative text.")

        return {
            "valid": len(issues) == 0,
            "issues": issues,
            "warnings": warnings,
            "nodeCount": info["nodeCount"],
            "mcidCount": info["mcidCount"],
            "readingOrder": info["readingOrder"],
            "pdfUaClaimed": False,
            "scope": "Structural MCID, ParentTree, /P back-pointer, and /Figure /Alt consistency check.",
        }


def _visual_rect_to_user_bbox(geom: PageGeom, user_unit: float, rect: Rect) -> list[float]:
    pts = [
        _visual_pt_to_user(geom, user_unit, rect.left, rect.top),
        _visual_pt_to_user(geom, user_unit, rect.right, rect.top),
        _visual_pt_to_user(geom, user_unit, rect.right, rect.bottom),
        _visual_pt_to_user(geom, user_unit, rect.left, rect.bottom),
    ]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]


def _elem_is_single_mcid_owner(elem: Dictionary, page_obj: Dictionary, mcid: int) -> bool:
    ck = elem.get(Name("/K"))
    if ck is None:
        return False
    items = list(ck) if isinstance(ck, Array) else [ck]
    if len(items) != 1:
        return False
    item = items[0]
    if isinstance(item, Dictionary):
        if item.get(Name("/Type")) != Name("/MCR") or Name("/MCID") not in item:
            return False
        m_pg = item.get(Name("/Pg"))
        eff_pg = m_pg if isinstance(m_pg, Dictionary) else elem.get(Name("/Pg"))
        if not isinstance(eff_pg, Dictionary) or eff_pg.objgen != page_obj.objgen:
            return False
        try:
            return int(item[Name("/MCID")]) == mcid
        except (TypeError, ValueError):
            return False
    eff_pg = elem.get(Name("/Pg"))
    if not isinstance(eff_pg, Dictionary) or eff_pg.objgen != page_obj.objgen:
        return False
    try:
        return int(item) == mcid
    except (TypeError, ValueError):
        return False


def _attr_dict_has_layout_bbox(attr: Any) -> bool:
    return isinstance(attr, Dictionary) and attr.get(Name("/O")) == Name("/Layout") and Name("/BBox") in attr


def _class_names_have_layout_bbox(st_root: Dictionary, elem: Dictionary) -> bool:
    c_obj = elem.get(Name("/C"))
    if c_obj is None:
        return False
    class_map = st_root.get(Name("/ClassMap"))
    if not isinstance(class_map, Dictionary):
        return False
    names = list(c_obj) if isinstance(c_obj, Array) else [c_obj]
    for cname in names:
        if not isinstance(cname, Name):
            continue
        centry = class_map.get(cname)
        if isinstance(centry, Dictionary):
            if _attr_dict_has_layout_bbox(centry):
                return True
        elif isinstance(centry, Array):
            if any(_attr_dict_has_layout_bbox(sub) for sub in centry):
                return True
    return False


def _elem_has_layout_bbox_in_a(elem: Dictionary) -> tuple[bool, bool]:
    """Return (has_layout_bbox, is_safe_to_update) for elem's /A entry."""
    if Name("/A") not in elem:
        return False, True
    a_obj = elem.get(Name("/A"))
    if isinstance(a_obj, Dictionary):
        if _attr_dict_has_layout_bbox(a_obj):
            bbox = a_obj.get(Name("/BBox"))
            return True, isinstance(bbox, Array) and len(bbox) == 4
        return False, True
    if isinstance(a_obj, Array):
        bbox_items = []
        has_unexpected = False
        for item in a_obj:
            if isinstance(item, Dictionary):
                if _attr_dict_has_layout_bbox(item):
                    bbox_items.append(item)
            elif isinstance(item, int) and not isinstance(item, bool):
                continue
            else:
                has_unexpected = True
        if not bbox_items:
            return False, True
        if len(bbox_items) != 1 or has_unexpected:
            return True, False
        bbox = bbox_items[0].get(Name("/BBox"))
        return True, isinstance(bbox, Array) and len(bbox) == 4
    return True, False


def _ancestor_has_layout_bbox(st_root: Dictionary, elem: Dictionary) -> bool:
    cur: Any = elem.get(Name("/P"))
    seen: set[tuple[int, int]] = set()
    while isinstance(cur, Dictionary) and cur is not st_root:
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        if _elem_has_layout_bbox_in_a(cur)[0] or _class_names_have_layout_bbox(st_root, cur):
            return True
        cur = cur.get(Name("/P"))
    return False


def _maintain_or_refuse_layout_bbox(
    pdf: pikepdf.Pdf,
    st_root: Dictionary,
    elem: Dictionary,
    page_obj: Dictionary,
    mcid: int,
    old_rect: Rect,
    new_rect: Rect,
    new_bbox_user: list[float],
) -> bool:
    """Update elem's /Layout /BBox safely on geometry change, or refuse if unsafe. Returns True if updated."""
    has_a_bbox, a_safe = _elem_has_layout_bbox_in_a(elem)
    has_c_bbox = _class_names_have_layout_bbox(st_root, elem)
    has_anc_bbox = _ancestor_has_layout_bbox(st_root, elem)
    if not (has_a_bbox or has_c_bbox or has_anc_bbox):
        return False

    geometry_changed = any(abs(a - b) > 0.01 for a, b in zip(old_rect.to_list(), new_rect.to_list()))
    if not geometry_changed:
        return False

    if has_anc_bbox:
        raise NativeEditRefusal(
            "TAGGED_LAYOUT_BBOX_UNSAFE",
            "An ancestor structure element defines a /Layout /BBox that cannot be safely updated on geometry change.",
        )
    if has_c_bbox:
        raise NativeEditRefusal(
            "TAGGED_LAYOUT_BBOX_UNSAFE",
            "Structure element inherits a /Layout /BBox from /ClassMap that cannot be safely updated.",
        )
    if not _elem_is_single_mcid_owner(elem, page_obj, mcid):
        raise NativeEditRefusal(
            "TAGGED_LAYOUT_BBOX_UNSAFE",
            "Structure element owns multiple content items and its /Layout /BBox cannot be safely updated.",
        )
    if not a_safe:
        raise NativeEditRefusal(
            "TAGGED_LAYOUT_BBOX_UNSAFE",
            "Structure element /A /Layout /BBox is ambiguous or malformed and cannot be safely updated.",
        )

    new_bbox_arr = Array([round(v, 2) for v in new_bbox_user])
    a_obj = elem.get(Name("/A"))
    if isinstance(a_obj, Dictionary):
        cloned = _clone_dict(a_obj)
        cloned[Name("/BBox")] = new_bbox_arr
        elem[Name("/A")] = pdf.make_indirect(cloned) if a_obj.objgen != (0, 0) else cloned
        return True
    if isinstance(a_obj, Array):
        rebuilt: list[Any] = []
        for item in a_obj:
            if _attr_dict_has_layout_bbox(item):
                cloned = _clone_dict(item)
                cloned[Name("/BBox")] = new_bbox_arr
                rebuilt.append(pdf.make_indirect(cloned) if item.objgen != (0, 0) else cloned)
            else:
                rebuilt.append(item)
        elem[Name("/A")] = Array(rebuilt)
        return True
    return False


def _allocate_mcid_and_register(
    pdf: pikepdf.Pdf,
    page_index: int,
    role: str,
    *,
    alt_text: str | None = None,
    bbox_user: list[float] | None = None,
    reading_order_index: int | None = None,
) -> tuple[int, Dictionary]:
    """Allocate next unused MCID on page_index, create a StructElem, insert in reading order, and update ParentTree."""
    st_root = pdf.Root[Name("/StructTreeRoot")]
    page_obj = pdf.pages[page_index].obj
    parent_tree = _read_parent_tree_map(pdf)

    # Find container parent (/Document via RoleMap if present, else /StructTreeRoot)
    role_map = st_root.get(Name("/RoleMap"))
    rm_dict = {str(k).lstrip("/"): str(v).lstrip("/") for k, v in role_map.items()} if isinstance(role_map, Dictionary) else {}
    container = st_root
    top_k = st_root.get(Name("/K"))
    top_list = [top_k] if isinstance(top_k, Dictionary) else (list(top_k) if isinstance(top_k, Array) else [])
    if len(top_list) == 1 and isinstance(top_list[0], Dictionary):
        top_role = str(top_list[0].get(Name("/S"), "")).lstrip("/")
        if rm_dict.get(top_role, top_role) == "Document":
            container = top_list[0]

    # Compute unambiguous page-ordered insertion position BEFORE mutating PDF objects
    page_objgen_to_idx = {pg.obj.objgen: idx for idx, pg in enumerate(pdf.pages)}
    container_pg_ref = container.get(Name("/Pg"))
    container_pg = page_objgen_to_idx.get(container_pg_ref.objgen) if isinstance(container_pg_ref, Dictionary) else None

    def _item_page_indices(item: Any, inherited_pg: int | None, seen: set[tuple[int, int]]) -> set[int]:
        if isinstance(item, Dictionary):
            og = item.objgen
            if og != (0, 0):
                if og in seen:
                    return set()
                seen = seen | {og}
            itype = item.get(Name("/Type"))
            if itype in (Name("/MCR"), Name("/OBJR")):
                m_pg = item.get(Name("/Pg"))
                pidx = page_objgen_to_idx.get(m_pg.objgen, inherited_pg) if isinstance(m_pg, Dictionary) else inherited_pg
                return {pidx} if pidx is not None else set()
            pg_ref = item.get(Name("/Pg"))
            cur_pg = page_objgen_to_idx.get(pg_ref.objgen, inherited_pg) if isinstance(pg_ref, Dictionary) else inherited_pg
            sub_k = item.get(Name("/K"))
            sub_list = list(sub_k) if isinstance(sub_k, Array) else ([sub_k] if sub_k is not None else [])
            pages: set[int] = set()
            for sk in sub_list:
                pages.update(_item_page_indices(sk, cur_pg, seen))
            if not pages and cur_pg is not None:
                pages.add(cur_pg)
            return pages
        try:
            int(item)
            return {inherited_pg} if inherited_pg is not None else set()
        except (TypeError, ValueError):
            return set()

    ck = container.get(Name("/K"))
    arr = Array([]) if ck is None else (Array(list(ck)) if isinstance(ck, Array) else Array([ck]))
    if reading_order_index is None:
        item_pages = [_item_page_indices(item, container_pg, set()) for item in arr]
        for pages_i in item_pages:
            if any(p <= page_index for p in pages_i) and any(p > page_index for p in pages_i):
                raise NativeEditRefusal(
                    "TAGGED_READING_ORDER_AMBIGUOUS",
                    "Cannot determine unambiguous reading-order slot because a structure child spans across page boundaries.",
                )
        le_indices = [i for i, ps in enumerate(item_pages) if ps and max(ps) <= page_index]
        gt_indices = [i for i, ps in enumerate(item_pages) if ps and min(ps) > page_index]
        last_le = max(le_indices) if le_indices else -1
        first_gt = min(gt_indices) if gt_indices else len(arr)
        if last_le >= first_gt:
            raise NativeEditRefusal(
                "TAGGED_READING_ORDER_AMBIGUOUS",
                "Cannot determine unambiguous reading-order slot because structure children are non-monotonic across pages.",
            )
        if last_le + 1 != first_gt:
            raise NativeEditRefusal(
                "TAGGED_READING_ORDER_AMBIGUOUS",
                "Cannot determine unambiguous reading-order slot around structure elements without page association.",
            )
        pos = first_gt
    else:
        pos = max(0, min(len(arr), reading_order_index))

    sp_obj = page_obj.get(Name("/StructParents"))
    if sp_obj is None:
        sp_id = (max(parent_tree) + 1) if parent_tree else 0
        page_obj[Name("/StructParents")] = sp_id
        pt_arr = Array([])
    else:
        sp_id = int(sp_obj)
        existing = parent_tree.get(sp_id)
        pt_arr = Array(list(existing)) if isinstance(existing, Array) else Array([])

    used_stream = {m for m, _t in _page_mcids_in_streams(page_obj)}
    next_mcid = max(len(pt_arr), (max(used_stream) + 1) if used_stream else 0)
    while len(pt_arr) <= next_mcid:
        pt_arr.append(pikepdf.Object.parse(b"null"))

    elem_dict = Dictionary(
        Type=Name("/StructElem"),
        S=Name("/" + role),
        P=container,
        Pg=page_obj,
        K=next_mcid,
    )
    if alt_text is not None:
        elem_dict[Name("/Alt")] = String(alt_text)
    if bbox_user is not None:
        elem_dict[Name("/A")] = Dictionary(O=Name("/Layout"), BBox=Array([round(v, 2) for v in bbox_user]))
    elem_ref = pdf.make_indirect(elem_dict)

    arr.insert(pos, elem_ref)
    container[Name("/K")] = arr

    pt_arr[next_mcid] = elem_ref
    parent_tree[sp_id] = pt_arr
    _write_flat_parent_tree(pdf, st_root, parent_tree)
    return next_mcid, elem_ref


def _has_text_override_in_lineage(st_root: Dictionary, target_elem: Dictionary) -> bool:
    cur: Any = target_elem
    seen: set[tuple[int, int]] = set()
    while isinstance(cur, Dictionary) and cur is not st_root:
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        if any(key in cur for key in _TEXT_OVERRIDE_KEYS):
            return True
        cur = cur.get(Name("/P"))
    return False


def _remove_mcid_from_struct_and_parent_tree(pdf: pikepdf.Pdf, page_index: int, mcid: int) -> None:
    """Remove an owned MCID from /StructTreeRoot and /ParentTree, pruning empty StructElem nodes."""
    st_root = pdf.Root.get(Name("/StructTreeRoot"))
    if not isinstance(st_root, Dictionary):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Document has no /StructTreeRoot.")
    page_obj = pdf.pages[page_index].obj
    _, mcid_owners = _traverse_struct_tree(pdf, st_root)
    owner_info = mcid_owners.get((page_index, mcid))
    if owner_info is None:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"MCID {mcid} on page {page_index} has no owning StructElem.")
    owner_elem = owner_info[0]

    def _matches_target_kid(item: Any) -> bool:
        if isinstance(item, Dictionary):
            if item.get(Name("/Type")) == Name("/MCR") and Name("/MCID") in item:
                m_pg = item.get(Name("/Pg"))
                item_pg_og = m_pg.objgen if isinstance(m_pg, Dictionary) else owner_elem.get(Name("/Pg"), page_obj).objgen
                return item_pg_og == page_obj.objgen and int(item[Name("/MCID")]) == mcid
            return False
        try:
            return int(item) == mcid
        except (TypeError, ValueError):
            return False

    ck = owner_elem.get(Name("/K"))
    if isinstance(ck, Array):
        kept = Array([k for k in ck if not _matches_target_kid(k)])
        if len(kept) == 0:
            del owner_elem[Name("/K")]
        else:
            owner_elem[Name("/K")] = kept
    elif ck is not None and _matches_target_kid(ck):
        del owner_elem[Name("/K")]

    # Prune owner_elem from parent /K if it has no remaining children
    if Name("/K") not in owner_elem:
        parent = owner_elem.get(Name("/P"))
        if isinstance(parent, Dictionary):
            pk = parent.get(Name("/K"))
            if isinstance(pk, Array):
                parent[Name("/K")] = Array([k for k in pk if not (isinstance(k, Dictionary) and k.objgen == owner_elem.objgen)])
            elif isinstance(pk, Dictionary) and pk.objgen == owner_elem.objgen:
                parent[Name("/K")] = Array([])

    # Clear ParentTree entry
    sp_obj = page_obj.get(Name("/StructParents"))
    if sp_obj is not None:
        sp_id = int(sp_obj)
        pt_map = _read_parent_tree_map(pdf)
        pt_arr = pt_map.get(sp_id)
        if isinstance(pt_arr, Array) and 0 <= mcid < len(pt_arr):
            pt_arr[mcid] = pikepdf.Object.parse(b"null")
            pt_map[sp_id] = pt_arr
            _write_flat_parent_tree(pdf, st_root, pt_map)


def replace_tagged_paragraph_bytes(
    src_bytes: bytes,
    page_index: int,
    paragraph_id: str,
    new_text: str,
    *,
    approved_substitution: str | None = None,
    allow_expand_into_clear_space: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    """Edit a tagged PDF paragraph while preserving MCID, StructElem, ParentTree, and reading order."""
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal(
            "TAGGED_STRUCTURE_UNSAFE",
            "Source tagged PDF structure is inconsistent and cannot be edited safely.",
            {"beforeValidation": before_report},
        )

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        st_root = pdf.Root[Name("/StructTreeRoot")]
        _, mcid_owners = _traverse_struct_tree(pdf, st_root)
        model = inspect_page(pdf, page_index)
        para = next((p for p in model.paragraphs if p.id == paragraph_id), None)
        if para is None:
            raise NativeEditRefusal("PARAGRAPH_NOT_FOUND", f"Paragraph '{paragraph_id}' not found on page {page_index}.")
        if len(para.mcids) != 1:
            raise NativeEditRefusal(
                "TAGGED_MULTI_MCID_UNSUPPORTED",
                "Paragraph spans multiple or zero MCIDs; only single-MCID tagged paragraphs can be safely edited.",
                {"mcids": para.mcids},
            )
        mcid = para.mcids[0]
        owner = mcid_owners.get((page_index, mcid))
        if owner is None:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"MCID {mcid} has no owning StructElem.")
        elem, role, _alt = owner
        if _has_text_override_in_lineage(st_root, elem):
            raise NativeEditRefusal(
                "TAGGED_ACTUAL_TEXT_CONFLICT",
                "StructElem or ancestor carries /ActualText, /Alt, or /E that cannot be silently kept stale on edit.",
            )
        page_obj = pdf.pages[page_index].obj
        target_runs = [r for ln in para.lines for r in ln.runs]
        language = _validate_mcid_exclusively_target_runs(page_obj, mcid, target_runs)
        orig_bbox_visual = para.bbox_visual
        display_w = model.display_width_pt
        display_h = model.display_height_pt

    # Perform the paragraph reflow preserving the exact MCID and role tag!
    out_bytes, edit_meta = replace_paragraph_bytes(
        src_bytes,
        page_index,
        paragraph_id,
        new_text,
        approved_substitution=approved_substitution,
        allow_expand_into_clear_space=allow_expand_into_clear_space,
        target_mcid=mcid,
        target_mcid_tag=role,
        target_mcid_language=language,
        verify_pixels=False,
    )

    # Remove ONLY empty old BDC..EMC shells across all /Contents streams; refuse if any other painting ops share the MCID!
    with pikepdf.open(BytesIO(out_bytes)) as pdf_clean:
        p_obj = pdf_clean.pages[page_index].obj
        page_resources = resolve_inherited_resources(p_obj)
        c_obj = p_obj.get(Name("/Contents"))
        streams = [c_obj] if isinstance(c_obj, Stream) else [s for s in (c_obj or []) if isinstance(s, Stream)]
        mutated_clean = False

        # Collect all BDC..EMC occurrences of this mcid across all streams
        occurrences: list[tuple[int, int, int, bool]] = []
        for s_idx, s in enumerate(streams):
            ops = pikepdf.parse_content_stream(s)
            depth = 0
            cur_start = -1
            has_paint = False
            for idx, (args, operator) in enumerate(ops):
                oname = str(operator)
                if cur_start < 0:
                    if oname == "BDC":
                        props = _bdc_props_dict(args, page_resources)
                        if props is not None and Name("/MCID") in props:
                            try:
                                if int(props[Name("/MCID")]) == mcid:
                                    cur_start = idx
                                    depth = 1
                                    has_paint = False
                            except (TypeError, ValueError):
                                pass
                else:
                    if oname in ("BDC", "BMC"):
                        depth += 1
                    elif oname == "EMC":
                        depth -= 1
                        if depth == 0:
                            occurrences.append((s_idx, cur_start, idx + 1, has_paint))
                            cur_start = -1
                    elif _is_painting_op(args, operator):
                        has_paint = True

        if len(occurrences) > 1:
            # Keep only the final newly appended occurrence; every earlier occurrence must have zero remaining painting ops
            for s_idx, start_i, end_i, has_paint in occurrences[:-1]:
                if has_paint:
                    raise NativeEditRefusal(
                        "TAGGED_SHARED_MCID_UNSUPPORTED",
                        f"MCID {mcid} is shared with sibling painted content outside this paragraph and cannot be safely edited.",
                    )
            # Strip empty earlier shells in reverse index order without relocating the appended block
            for s_idx in sorted({o[0] for o in occurrences[:-1]}):
                s = streams[s_idx]
                ops = pikepdf.parse_content_stream(s)
                ranges = sorted([(o[1], o[2]) for o in occurrences[:-1] if o[0] == s_idx], reverse=True)
                for rs, re_idx in ranges:
                    ops = ops[:rs] + _state_ops_of_empty_block(ops[rs:re_idx]) + ops[re_idx:]
                s.write(pikepdf.unparse_content_stream(ops))
            mutated_clean = True

        geom_c, _media_c, user_unit_c = resolve_page_geometry(p_obj)
        st_clean = pdf_clean.Root[Name("/StructTreeRoot")]
        _, clean_owners = _traverse_struct_tree(pdf_clean, st_clean)
        clean_owner = clean_owners.get((page_index, mcid))
        if clean_owner is not None:
            after_rect = Rect(*edit_meta["afterRect"])
            new_bbox_user = _visual_rect_to_user_bbox(geom_c, user_unit_c, after_rect)
            if _maintain_or_refuse_layout_bbox(
                pdf_clean,
                st_clean,
                clean_owner[0],
                p_obj,
                mcid,
                orig_bbox_visual,
                after_rect,
                new_bbox_user,
            ):
                mutated_clean = True

        if mutated_clean:
            buf_c = BytesIO()
            pdf_clean.save(buf_c, deterministic_id=True)
            out_bytes = buf_c.getvalue()

    auth_rect = Rect(*edit_meta["afterRect"]).union(orig_bbox_visual)
    pixel_report = verify_edit_pixels(src_bytes, out_bytes, page_index, auth_rect, display_w, display_h, pad_pt=6.0)
    if pixel_report["unauthorizedChangedPixels"] > 0:
        raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Tagged paragraph reflow modified unauthorized pixels.", {"pixelReport": pixel_report})
    edit_meta["pixelReport"] = pixel_report

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal(
            "TAGGED_POST_VALIDATION_FAILED",
            "Post-edit accessibility consistency check failed; edit refused.",
            {"beforeValidation": before_report, "afterValidation": after_report},
        )

    edit_meta["beforeValidation"] = before_report
    edit_meta["afterValidation"] = after_report
    edit_meta["preservedMcid"] = mcid
    edit_meta["preservedRole"] = role
    return out_bytes, edit_meta


def insert_tagged_textbox_bytes(
    src_bytes: bytes,
    page_index: int,
    spec: dict[str, Any],
    *,
    role: str = "P",
    reading_order_index: int | None = None,
    refuse_overlap: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Insert a new accessible text block into a tagged PDF with a new MCID and StructElem."""
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Source tagged PDF structure is invalid.", {"beforeValidation": before_report})

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        m0 = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        norm = _validate_textbox_spec(spec, m0.display_width_pt, m0.display_height_pt)
        eff_rect_pre = _rotated_bbox(norm["bbox"], norm["rotationDeg"])
        bbox_user = _visual_rect_to_user_bbox(geom, user_unit, eff_rect_pre)
        mcid, _elem = _allocate_mcid_and_register(
            pdf,
            page_index,
            role,
            bbox_user=bbox_user,
            reading_order_index=reading_order_index,
        )
        mid_buf = BytesIO()
        pdf.save(mid_buf, deterministic_id=True)
        mid_bytes = mid_buf.getvalue()

    out_bytes, meta = insert_text_box_bytes(
        mid_bytes,
        page_index,
        spec,
        refuse_overlap=refuse_overlap,
        verify_pixels=False,
        target_mcid=mcid,
        target_mcid_tag=role,
    )

    with pikepdf.open(BytesIO(src_bytes)) as p0:
        m0 = inspect_page(p0, page_index)
    eff_rect = Rect(*(meta.get("effectiveBbox") or meta["bbox"]))
    pixel_report = verify_edit_pixels(
        src_bytes, out_bytes, page_index, eff_rect, m0.display_width_pt, m0.display_height_pt, pad_pt=6.0
    )
    if pixel_report["unauthorizedChangedPixels"] > 0:
        raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Accessible text box affected outside pixels.", {"pixelReport": pixel_report})

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal("TAGGED_POST_VALIDATION_FAILED", "Post-insert structure validation failed.", {"afterValidation": after_report})

    meta["pixelReport"] = pixel_report
    meta["beforeValidation"] = before_report
    meta["afterValidation"] = after_report
    meta["role"] = role
    return out_bytes, meta


def update_tagged_textbox_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    patch: dict[str, Any],
    *,
    refuse_overlap: bool = True,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Update a tagged editable text box while preserving its exact MCID, StructElem role, ParentTree, and reading order."""
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Source tagged PDF structure is invalid.", {"beforeValidation": before_report})

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        edit_objects = read_page_edit_objects(page_obj)
        existing = edit_objects.get(object_id)
        if not existing or existing.get("kind") != "textbox":
            raise NativeEditRefusal("TEXTBOX_NOT_FOUND", f"Editable text box '{object_id}' not found on page {page_index}.")
        mcid = existing.get("mcid")
        if mcid is None:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"Text box '{object_id}' lacks a tagged MCID.")
        mcid_int = int(mcid)
        st_root = pdf.Root[Name("/StructTreeRoot")]
        _, mcid_owners = _traverse_struct_tree(pdf, st_root)
        owner = mcid_owners.get((page_index, mcid_int))
        if owner is None:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"MCID {mcid_int} on page {page_index} has no owning StructElem.")
        elem, actual_role, _old_alt = owner
        if not actual_role:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"StructElem for MCID {mcid_int} lacks a valid /S role.")
        role = actual_role

        old_rect = _rotated_bbox(existing["bbox"], float(existing.get("rotationDeg", 0.0)))
        merged_spec = merge_textbox_patch(existing, patch)
        norm_new = _validate_textbox_spec(merged_spec, model.display_width_pt, model.display_height_pt)
        new_eff_rect = _rotated_bbox(norm_new["bbox"], norm_new["rotationDeg"])
        new_bbox_user = _visual_rect_to_user_bbox(geom, user_unit, new_eff_rect)
        _maintain_or_refuse_layout_bbox(
            pdf,
            st_root,
            elem,
            page_obj,
            mcid_int,
            old_rect,
            new_eff_rect,
            new_bbox_user,
        )

        if not strip_ledger_object_block(pdf, page_obj, object_id, mcid=mcid_int):
            raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", f"Tagged content stream block for '{object_id}' not found.")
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
        target_mcid=mcid_int,
        target_mcid_tag=role,
    )
    new_rect = Rect(*(meta.get("effectiveBbox") or meta["bbox"]))
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, old_rect.union(new_rect), model.display_width_pt, model.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Tagged text box update affected outside pixels.", {"pixelReport": pixel_report})
        meta["pixelReport"] = pixel_report

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal("TAGGED_POST_VALIDATION_FAILED", "Post-update structure validation failed.", {"afterValidation": after_report})
    meta["beforeRect"] = old_rect.to_list()
    meta["afterRect"] = new_rect.to_list()
    meta["beforeValidation"] = before_report
    meta["afterValidation"] = after_report
    return out_bytes, meta


def delete_tagged_textbox_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    *,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Delete an inserted tagged text box: purge content stream, StructElem, ParentTree, and /WPT_EditObjects."""
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Source tagged PDF structure is invalid.", {"beforeValidation": before_report})

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, page_index)
        page_obj = pdf.pages[page_index].obj
        edit_objects = read_page_edit_objects(page_obj)
        existing = edit_objects.get(object_id)
        if not existing or existing.get("kind") != "textbox":
            raise NativeEditRefusal("TEXTBOX_NOT_FOUND", f"Editable text box '{object_id}' not found on page {page_index}.")
        mcid = existing.get("mcid")
        if mcid is None:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"Text box '{object_id}' lacks a tagged MCID.")
        old_rect = _rotated_bbox(existing["bbox"], float(existing.get("rotationDeg", 0.0)))

        if not strip_ledger_object_block(pdf, page_obj, object_id, mcid=int(mcid)):
            raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", f"Tagged content stream block for '{object_id}' could not be removed.")
        _remove_mcid_from_struct_and_parent_tree(pdf, page_index, int(mcid))
        del edit_objects[object_id]
        write_page_edit_objects(pdf, page_obj, edit_objects)

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, old_rect, model.display_width_pt, model.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Deleting tagged text box affected outside pixels.", {"pixelReport": pixel_report})

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal("TAGGED_POST_VALIDATION_FAILED", "Post-delete structure validation failed.", {"afterValidation": after_report})

    return out_bytes, {
        "pageIndex": page_index,
        "deletedObjectId": object_id,
        "deletedMcid": int(mcid),
        "beforeRect": old_rect.to_list(),
        "pixelReport": pixel_report,
        "beforeValidation": before_report,
        "afterValidation": after_report,
    }


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _resolve_mapped_role(role: str, rm_dict: dict[str, str]) -> str:
    cur = role
    seen: set[str] = set()
    while cur in rm_dict and cur not in seen:
        seen.add(cur)
        cur = rm_dict[cur]
    return cur


def _read_page_edit_objects_strict(page_obj: Dictionary) -> dict[str, dict[str, Any]]:
    raw_obj = page_obj.get(Name("/WPT_EditObjects"))
    digest_obj = page_obj.get(Name("/WPT_EditObjectsDigest"))
    if raw_obj is None:
        if digest_obj is not None:
            raise NativeEditRefusal(
                "TAGGED_STRUCTURE_UNSAFE",
                "Page has /WPT_EditObjectsDigest without /WPT_EditObjects.",
            )
        return {}
    if not isinstance(raw_obj, Stream):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page /WPT_EditObjects is not a valid stream.")
    try:
        raw_bytes = raw_obj.read_bytes()
    except Exception as exc:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page /WPT_EditObjects stream could not be read.") from exc
    if digest_obj is not None and sha256(raw_bytes).hexdigest() != str(digest_obj):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page /WPT_EditObjects digest mismatch.")
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page /WPT_EditObjects contains invalid JSON.") from exc
    if not isinstance(parsed, dict):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page /WPT_EditObjects root must be a JSON object.")
    out: dict[str, dict[str, Any]] = {}
    for k, v in parsed.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, dict):
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page /WPT_EditObjects contains a malformed entry.")
        out[k] = v
    return out


def _validate_native_image_entry(stable_id: str, entry: dict[str, Any]) -> tuple[int, str, list[float], float]:
    """Strictly validate a native image entry from /WPT_EditObjects."""
    if entry.get("kind") != "image":
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Metadata entry '{stable_id}' is not an image object.",
        )
    if "id" in entry and (not isinstance(entry["id"], str) or entry["id"] != stable_id):
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Metadata entry '{stable_id}' has mismatched or malformed 'id' field.",
        )
    raw_mcid = entry.get("mcid")
    if not _is_strict_int(raw_mcid) or raw_mcid < 0:
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Native image '{stable_id}' has missing or malformed mcid metadata.",
        )
    raw_xname = entry.get("xobjectName")
    if not isinstance(raw_xname, str) or not raw_xname or raw_xname != raw_xname.strip() or raw_xname.startswith("/"):
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Native image '{stable_id}' has missing or malformed xobjectName metadata.",
        )
    raw_bbox = entry.get("bbox")
    if not isinstance(raw_bbox, list) or len(raw_bbox) != 4:
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Native image '{stable_id}' has missing or malformed bbox metadata.",
        )
    parsed_bbox: list[float] = []
    for coord in raw_bbox:
        fval = _as_finite_float(coord)
        if fval is None:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' has non-finite or non-numeric bbox coordinate.",
            )
        parsed_bbox.append(fval)
    if parsed_bbox[0] >= parsed_bbox[2] or parsed_bbox[1] >= parsed_bbox[3]:
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Native image '{stable_id}' has inverted or degenerate bbox metadata.",
        )
    raw_rot = entry.get("rotationDeg", 0.0)
    if raw_rot is None:
        rot_deg = 0.0
    else:
        rot_val = _as_finite_float(raw_rot)
        if rot_val is None:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' has malformed rotationDeg metadata.",
            )
        rot_deg = rot_val % 360.0
    if "altText" in entry and not isinstance(entry["altText"], str):
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Native image '{stable_id}' has malformed altText metadata.",
        )
    return int(raw_mcid), raw_xname, parsed_bbox, rot_deg


@dataclass
class _MCBlock:
    stream_index: int
    op_start: int
    op_end: int
    op_name: str
    tag: str
    mcid: int | None
    ledger_id: str | None
    ledger_obj_id: str | None
    props_via_name: bool = False
    malformed_mcid: bool = False
    malformed_marker: bool = False
    nested_mc_ops: int = 0
    nested_mcids: list[int] = field(default_factory=list)
    nested_marker_ids: list[str] = field(default_factory=list)
    do_ops: list[tuple[int, str, str, tuple[int, int]]] = field(default_factory=list)
    other_painting_ops: int = 0
    q_balanced: bool = True
    unclosed: bool = False


def _scan_page_marked_blocks(
    page_obj: Dictionary,
) -> tuple[list[_MCBlock], dict[tuple[int, int], list[_MCBlock]], bool]:
    """Scan all content streams on page_obj and record exact marked-content blocks and Do ownership."""
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        streams: list[Stream] = []
    elif isinstance(contents_obj, Stream):
        streams = [contents_obj]
    elif isinstance(contents_obj, Array):
        streams = [s for s in contents_obj if isinstance(s, Stream)]
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Invalid page /Contents.")

    page_resources = resolve_inherited_resources(page_obj)
    xtable = page_resources.get(Name("/XObject")) if isinstance(page_resources, Dictionary) else None

    all_blocks: list[_MCBlock] = []
    enclosing_by_do: dict[tuple[int, int], list[_MCBlock]] = {}
    unbalanced_emc = False

    for s_idx, stream in enumerate(streams):
        ops = pikepdf.parse_content_stream(stream)
        stack: list[list[Any]] = []  # [block, q_start, min_q]
        q_depth = 0
        for op_idx, (args, operator) in enumerate(ops):
            oname = str(operator)
            if oname == "q":
                q_depth += 1
            elif oname == "Q":
                q_depth -= 1
                for item in stack:
                    if q_depth < item[2]:
                        item[2] = q_depth
            elif oname == "BMC":
                for item in stack:
                    item[0].nested_mc_ops += 1
                tag = str(args[0]).lstrip("/") if args else ""
                blk = _MCBlock(
                    stream_index=s_idx,
                    op_start=op_idx,
                    op_end=-1,
                    op_name="BMC",
                    tag=tag,
                    mcid=None,
                    ledger_id=None,
                    ledger_obj_id=None,
                )
                stack.append([blk, q_depth, q_depth])
            elif oname == "BDC":
                for item in stack:
                    item[0].nested_mc_ops += 1
                tag = str(args[0]).lstrip("/") if args else ""
                props_via_name = len(args) >= 2 and isinstance(args[1], Name)
                props = _bdc_props_dict(args, page_resources)
                mcid_val: int | None = None
                bad_mcid = False
                lid_val: str | None = None
                lobj_val: str | None = None
                bad_marker = False
                if props is not None:
                    if Name("/MCID") in props:
                        raw_m = props[Name("/MCID")]
                        if _is_strict_int(raw_m) and raw_m >= 0:
                            mcid_val = int(raw_m)
                        else:
                            bad_mcid = True
                    if Name("/LedgerPDFId") in props:
                        raw_lid = props[Name("/LedgerPDFId")]
                        if isinstance(raw_lid, String):
                            s_lid = str(raw_lid)
                            if s_lid and s_lid == s_lid.strip():
                                lid_val = s_lid
                            else:
                                bad_marker = True
                        else:
                            bad_marker = True
                    if tag == "LedgerPDFObj":
                        if Name("/Id") in props:
                            raw_oid = props[Name("/Id")]
                            if isinstance(raw_oid, String):
                                s_oid = str(raw_oid)
                                if s_oid and s_oid == s_oid.strip():
                                    lobj_val = s_oid
                                else:
                                    bad_marker = True
                            else:
                                bad_marker = True
                        else:
                            bad_marker = True
                elif tag == "LedgerPDFObj":
                    bad_marker = True

                for item in stack:
                    if mcid_val is not None:
                        item[0].nested_mcids.append(mcid_val)
                    if lid_val is not None:
                        item[0].nested_marker_ids.append(lid_val)
                    if lobj_val is not None:
                        item[0].nested_marker_ids.append(lobj_val)
                    if bad_mcid:
                        item[0].malformed_mcid = True
                    if bad_marker:
                        item[0].malformed_marker = True

                blk = _MCBlock(
                    stream_index=s_idx,
                    op_start=op_idx,
                    op_end=-1,
                    op_name="BDC",
                    tag=tag,
                    mcid=mcid_val,
                    ledger_id=lid_val,
                    ledger_obj_id=lobj_val,
                    props_via_name=props_via_name,
                    malformed_mcid=bad_mcid,
                    malformed_marker=bad_marker,
                )
                stack.append([blk, q_depth, q_depth])
            elif oname == "EMC":
                if stack:
                    blk, q_start, min_q = stack.pop()
                    blk.op_end = op_idx + 1
                    blk.q_balanced = (q_depth == q_start and min_q >= q_start)
                    all_blocks.append(blk)
                else:
                    unbalanced_emc = True
            elif oname == "Do" and len(args) == 1:
                xname = str(args[0]).lstrip("/")
                xobj = xtable.get(Name("/" + xname)) if isinstance(xtable, Dictionary) else None
                if isinstance(xobj, Stream):
                    sub = xobj.get(Name("/Subtype"))
                    xkind = "image" if sub == Name("/Image") else ("form" if sub == Name("/Form") else "other")
                    xog = xobj.objgen
                else:
                    xkind = "other"
                    xog = (0, 0)
                for item in stack:
                    item[0].do_ops.append((op_idx, xname, xkind, xog))
                enclosing_by_do[(s_idx, op_idx)] = [item[0] for item in stack]
            elif _is_painting_op(args, operator):
                for item in stack:
                    item[0].other_painting_ops += 1

        while stack:
            blk, _q_start, _min_q = stack.pop()
            blk.op_end = len(ops)
            blk.unclosed = True
            blk.q_balanced = False
            all_blocks.append(blk)

    return all_blocks, enclosing_by_do, unbalanced_emc


def _page_forms_contain_mcid(page_obj: Dictionary, target_mcid: int) -> bool:
    contents_obj = page_obj.get(Name("/Contents"))
    if contents_obj is None:
        return False
    page_resources = resolve_inherited_resources(page_obj)
    xtable = page_resources.get(Name("/XObject")) if isinstance(page_resources, Dictionary) else None
    if not isinstance(xtable, Dictionary):
        return False
    streams = (
        [contents_obj]
        if isinstance(contents_obj, Stream)
        else ([s for s in contents_obj if isinstance(s, Stream)] if isinstance(contents_obj, Array) else [])
    )
    for stream in streams:
        ops = pikepdf.parse_content_stream(stream)
        for args, operator in ops:
            if str(operator) == "Do" and len(args) == 1:
                xobj = xtable.get(Name("/" + str(args[0]).lstrip("/")))
                if isinstance(xobj, Stream) and xobj.get(Name("/Subtype")) == Name("/Form"):
                    if _form_contains_mcid(xobj, target_mcid, page_resources, set()):
                        return True
    return False


def _elem_exclusively_owns_page_mcid(
    elem: Dictionary,
    page_obj: Dictionary,
    mcid: int,
    st_root: Dictionary,
) -> bool:
    """Return True iff elem owns ONLY (page_obj, mcid) with no other kids, honoring inherited /Pg."""
    eff_elem_pg: tuple[int, int] | None = None
    cur: Any = elem
    seen: set[tuple[int, int]] = set()
    while isinstance(cur, Dictionary) and cur is not st_root:
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        pg_ref = cur.get(Name("/Pg"))
        if isinstance(pg_ref, Dictionary):
            eff_elem_pg = pg_ref.objgen
            break
        cur = cur.get(Name("/P"))

    ck = elem.get(Name("/K"))
    if ck is None:
        return False
    items = list(ck) if isinstance(ck, Array) else [ck]
    if len(items) != 1:
        return False
    item = items[0]
    if isinstance(item, Dictionary):
        if item.get(Name("/Type")) != Name("/MCR") or Name("/MCID") not in item or Name("/Stm") in item:
            return False
        raw_m = item[Name("/MCID")]
        if not _is_strict_int(raw_m) or int(raw_m) != mcid:
            return False
        m_pg = item.get(Name("/Pg"))
        eff_pg = m_pg.objgen if isinstance(m_pg, Dictionary) else eff_elem_pg
        return eff_pg == page_obj.objgen
    if not _is_strict_int(item) or int(item) != mcid:
        return False
    return eff_elem_pg == page_obj.objgen


def _parse_layout_bbox_array(bbox_obj: Any) -> list[float] | None:
    if not isinstance(bbox_obj, Array) or len(bbox_obj) != 4:
        return None
    vals: list[float] = []
    for v in bbox_obj:
        fv = _as_finite_float(v)
        if fv is None:
            return None
        vals.append(fv)
    if vals[0] >= vals[2] or vals[1] >= vals[3]:
        return None
    return vals


def _extract_elem_layout_bboxes(st_root: Dictionary, elem: Dictionary) -> tuple[list[list[float]], bool]:
    """Extract all /Layout /BBox entries from elem's /A and /C (/ClassMap). Returns (bboxes, malformed)."""
    bboxes: list[list[float]] = []
    malformed = False

    if Name("/A") in elem:
        a_obj = elem.get(Name("/A"))
        if isinstance(a_obj, Dictionary):
            if _attr_dict_has_layout_bbox(a_obj):
                parsed = _parse_layout_bbox_array(a_obj.get(Name("/BBox")))
                if parsed is None:
                    malformed = True
                else:
                    bboxes.append(parsed)
        elif isinstance(a_obj, Array):
            for item in a_obj:
                if isinstance(item, Dictionary):
                    if _attr_dict_has_layout_bbox(item):
                        parsed = _parse_layout_bbox_array(item.get(Name("/BBox")))
                        if parsed is None:
                            malformed = True
                        else:
                            bboxes.append(parsed)
                elif _is_strict_int(item):
                    continue
                else:
                    malformed = True
        else:
            malformed = True

    c_obj = elem.get(Name("/C"))
    if c_obj is not None:
        class_map = st_root.get(Name("/ClassMap"))
        if isinstance(class_map, Dictionary):
            names = list(c_obj) if isinstance(c_obj, Array) else [c_obj]
            for cname in names:
                if not isinstance(cname, Name):
                    continue
                centry = class_map.get(cname)
                entries = list(centry) if isinstance(centry, Array) else ([centry] if isinstance(centry, Dictionary) else [])
                for sub in entries:
                    if _attr_dict_has_layout_bbox(sub):
                        parsed = _parse_layout_bbox_array(sub.get(Name("/BBox")))
                        if parsed is None:
                            malformed = True
                        else:
                            bboxes.append(parsed)

    if len(bboxes) > 1:
        malformed = True
    return bboxes, malformed


def _rects_match_within(r1: Rect, r2: Rect, tol: float = 2.0) -> bool:
    return (
        abs(r1.left - r2.left) <= tol
        and abs(r1.top - r2.top) <= tol
        and abs(r1.right - r2.right) <= tol
        and abs(r1.bottom - r2.bottom) <= tol
    )


@dataclass
class _ResolvedTaggedFigure:
    occurrence: ImageObject
    block: _MCBlock
    mcid: int
    owner_elem: Dictionary
    owner_role: str
    stable_id: str | None
    edit_objects: dict[str, dict[str, Any]]
    meta_bbox: list[float] | None
    meta_rotation_deg: float
    display_width_pt: float
    display_height_pt: float


def _resolve_tagged_figure_target(
    pdf: pikepdf.Pdf,
    page_index: int,
    object_id: str,
    *,
    operation: str,
) -> _ResolvedTaggedFigure:
    """Resolve and strictly verify unique consistent identity across occurrence, marker, metadata, MCID, owner, and resource."""
    if not isinstance(object_id, str) or not object_id or object_id != object_id.strip():
        raise NativeEditRefusal("IMAGE_NOT_FOUND", f"Invalid image identifier on page {page_index}.")

    model = inspect_page(pdf, page_index)
    if model.truncated:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Page content exceeded safety cap and cannot be edited safely.")

    page_obj = pdf.pages[page_index].obj
    geom, _media, user_unit = resolve_page_geometry(page_obj)
    st_root = pdf.Root.get(Name("/StructTreeRoot"))
    if not isinstance(st_root, Dictionary):
        raise NativeEditRefusal("NOT_TAGGED_PDF", "Document has no /StructTreeRoot.")
    role_map = st_root.get(Name("/RoleMap"))
    rm_dict = {str(k).lstrip("/"): str(v).lstrip("/") for k, v in role_map.items()} if isinstance(role_map, Dictionary) else {}

    _, mcid_owners = _traverse_struct_tree(pdf, st_root)
    parent_tree = _read_parent_tree_map(pdf)
    edit_objects = _read_page_edit_objects_strict(page_obj)
    all_blocks, enclosing_by_do, _unbalanced_emc = _scan_page_marked_blocks(page_obj)

    blocks_by_mcid: dict[int, list[_MCBlock]] = {}
    blocks_by_marker: dict[str, list[_MCBlock]] = {}
    for blk in all_blocks:
        if blk.mcid is not None:
            blocks_by_mcid.setdefault(blk.mcid, []).append(blk)
        if blk.ledger_id is not None:
            blocks_by_marker.setdefault(blk.ledger_id, []).append(blk)
        if blk.ledger_obj_id is not None:
            blocks_by_marker.setdefault(blk.ledger_obj_id, []).append(blk)

    meta_ids_by_mcid: dict[int, list[str]] = {}
    for k, v in edit_objects.items():
        raw_m = v.get("mcid")
        if _is_strict_int(raw_m) and raw_m >= 0:
            meta_ids_by_mcid.setdefault(int(raw_m), []).append(k)

    occ_matches = [im for im in model.images if im.id == object_id]
    marker_blocks = blocks_by_marker.get(object_id, [])
    direct_meta = edit_objects.get(object_id)

    if direct_meta is not None and direct_meta.get("kind") != "image":
        raise NativeEditRefusal("IMAGE_NOT_FOUND", f"Object '{object_id}' on page {page_index} is not an image.")
    if not occ_matches and not marker_blocks and direct_meta is None:
        raise NativeEditRefusal("IMAGE_NOT_FOUND", f"Image '{object_id}' not found on page {page_index}.")
    if len(occ_matches) > 1:
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            f"Multiple image occurrences on page {page_index} share inspect ID '{object_id}'.",
        )

    def _verify_native_binding(
        stable_id: str,
        expected_occ: ImageObject | None = None,
    ) -> tuple[ImageObject, _MCBlock, int, list[float], float]:
        entry = edit_objects.get(stable_id)
        if entry is None:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Placement marker '{stable_id}' has no matching entry in /WPT_EditObjects.",
            )
        meta_mcid, meta_xname, meta_bbox, meta_rot = _validate_native_image_entry(stable_id, entry)

        m_blocks = blocks_by_marker.get(stable_id, [])
        if len(m_blocks) == 0:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' is missing its /LedgerPDFId placement marker in page content streams.",
            )
        if len(m_blocks) > 1:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Duplicate /LedgerPDFId placement markers found for '{stable_id}' on page {page_index}.",
            )
        blk = m_blocks[0]
        if blk.malformed_marker or blk.malformed_mcid or blk.unclosed:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Placement block for native image '{stable_id}' has malformed or unclosed marked content.",
            )
        if blk.ledger_id != stable_id or blk.ledger_obj_id is not None:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Placement marker for '{stable_id}' is not a valid tagged /LedgerPDFId marker.",
            )
        if blk.mcid is None or blk.mcid != meta_mcid:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' metadata MCID {meta_mcid} conflicts with placement block MCID {blk.mcid}.",
            )
        mcid_blks = blocks_by_mcid.get(meta_mcid, [])
        if len(mcid_blks) != 1 or mcid_blks[0] is not blk:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"MCID {meta_mcid} is not uniquely bound to placement block for '{stable_id}'.",
            )
        claiming_meta = meta_ids_by_mcid.get(meta_mcid, [])
        if claiming_meta != [stable_id]:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Duplicate or conflicting /WPT_EditObjects ownership for MCID {meta_mcid}: {claiming_meta}.",
            )
        if blk.nested_mc_ops > 0 or blk.other_painting_ops > 0 or not blk.q_balanced:
            raise NativeEditRefusal(
                "TAGGED_SHARED_MCID_UNSUPPORTED",
                f"MCID {meta_mcid} for '{stable_id}' contains extra marks, non-image painted content, or unbalanced graphics state.",
            )
        if len(blk.do_ops) != 1:
            raise NativeEditRefusal(
                "TAGGED_SHARED_MCID_UNSUPPORTED",
                f"Placement block for '{stable_id}' must paint exactly one image XObject.",
            )
        do_op_idx, do_xname, do_kind, _do_og = blk.do_ops[0]
        if do_kind != "image" or do_xname != meta_xname:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' metadata resource '{meta_xname}' conflicts with painted resource '{do_xname}'.",
            )
        im_matches = [
            x
            for x in model.images
            if not x.form_chain and x.stream_index == blk.stream_index and x.op_start == do_op_idx
        ]
        if len(im_matches) != 1:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Could not uniquely match painted image occurrence for '{stable_id}'.",
            )
        im = im_matches[0]
        if expected_occ is not None and im is not expected_occ:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Inspected image occurrence conflicts with placement marker '{stable_id}'.",
            )
        enclosing = enclosing_by_do.get((im.stream_index, im.op_start), [])
        if enclosing != [blk]:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' is enclosed by unexpected nested marked-content blocks.",
            )
        if im.mcid != meta_mcid or im.resource_name != meta_xname:
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Inspected image occurrence for '{stable_id}' disagrees with metadata MCID or resource.",
            )
        expected_rect = _rotated_rect(meta_bbox, meta_rot)
        if not _rects_match_within(expected_rect, im.bbox_visual, tol=2.0):
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Native image '{stable_id}' metadata coordinates do not match placed image geometry.",
            )
        return im, blk, meta_mcid, meta_bbox, meta_rot

    stable_id: str | None = None
    meta_bbox: list[float] | None = None
    meta_rot = 0.0

    if direct_meta is not None or marker_blocks:
        # Addressed by stable native ID (insertion ID / placement marker)
        stable_id = object_id
        expected_occ = occ_matches[0] if occ_matches else None
        im, blk, mcid, meta_bbox, meta_rot = _verify_native_binding(stable_id, expected_occ=expected_occ)
    else:
        # Addressed by public inspect ID ("img_...")
        im = occ_matches[0]
        if im.form_chain:
            if operation == "delete":
                raise NativeEditRefusal(
                    "TAGGED_OP_UNSUPPORTED",
                    "Deleting images inside Form XObjects is not supported on tagged PDFs.",
                )
            top_do_key = (im.stream_index, im.form_chain[0][0])
            enclosing = enclosing_by_do.get(top_do_key, [])
        else:
            enclosing = enclosing_by_do.get((im.stream_index, im.op_start), [])

        if any(b.malformed_mcid or b.malformed_marker or b.unclosed for b in enclosing):
            raise NativeEditRefusal(
                "TAGGED_STRUCTURE_UNSAFE",
                f"Image '{object_id}' is enclosed by malformed or unclosed marked content.",
            )
        mcid_enclosing = [b for b in enclosing if b.mcid is not None]
        marker_enclosing = [b for b in enclosing if b.ledger_id is not None or b.ledger_obj_id is not None]

        if len(mcid_enclosing) == 0:
            raise NativeEditRefusal("TAGGED_OP_UNSUPPORTED", "Image does not belong to a tagged StructElem MCID.")
        if len(mcid_enclosing) > 1:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Image is enclosed by nested MCID blocks.")

        blk = mcid_enclosing[0]
        assert blk.mcid is not None
        mcid = blk.mcid
        if im.mcid is not None and im.mcid != mcid:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Image occurrence MCID conflicts with stream BDC MCID.")
        if im.mcid is None and not blk.props_via_name:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Image occurrence lacks a resolved MCID.")

        mcid_blks = blocks_by_mcid.get(mcid, [])
        if len(mcid_blks) != 1 or mcid_blks[0] is not blk:
            raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"MCID {mcid} is not uniquely defined on page {page_index}.")

        if marker_enclosing:
            if len(marker_enclosing) != 1 or marker_enclosing[0] is not blk or blk.ledger_id is None or blk.ledger_obj_id is not None:
                raise NativeEditRefusal(
                    "TAGGED_FIGURE_IDENTITY_CONFLICT",
                    f"Image '{object_id}' has conflicting or malformed native placement markers.",
                )
            if im.form_chain:
                raise NativeEditRefusal(
                    "TAGGED_FIGURE_IDENTITY_CONFLICT",
                    f"Native placement marker '{blk.ledger_id}' cannot wrap a Form XObject.",
                )
            stable_id = blk.ledger_id
            im, blk, mcid, meta_bbox, meta_rot = _verify_native_binding(stable_id, expected_occ=im)
        else:
            # No placement marker on this occurrence
            if operation == "delete":
                raise NativeEditRefusal(
                    "TAGGED_OP_UNSUPPORTED",
                    f"Deleting '{object_id}' safely on a tagged PDF requires a genuine native image with a placement marker.",
                )
            # Potential third-party Figure alt edit: refuse if ANY native metadata conflicts with this occurrence/MCID!
            if meta_ids_by_mcid.get(mcid):
                raise NativeEditRefusal(
                    "TAGGED_FIGURE_IDENTITY_CONFLICT",
                    f"MCID {mcid} is claimed by /WPT_EditObjects without a matching /LedgerPDFId placement marker.",
                )
            for eid, edata in edit_objects.items():
                if edata.get("kind") != "image":
                    continue
                eid_blks = blocks_by_marker.get(eid, [])
                cleanly_bound_elsewhere = (
                    len(eid_blks) == 1
                    and eid_blks[0].ledger_id == eid
                    and _is_strict_int(edata.get("mcid"))
                    and eid_blks[0].mcid == int(edata["mcid"])
                    and meta_ids_by_mcid.get(int(edata["mcid"]), []) == [eid]
                    and len(eid_blks[0].do_ops) == 1
                    and eid_blks[0].do_ops[0][2] == "image"
                    and eid_blks[0].do_ops[0][1] == edata.get("xobjectName")
                )
                if not cleanly_bound_elsewhere:
                    raise NativeEditRefusal(
                        "TAGGED_FIGURE_IDENTITY_CONFLICT",
                        f"Page {page_index} contains unmarked or conflicting native image metadata ('{eid}'); cannot safely treat unmarked image '{object_id}' as third-party.",
                    )
            if blk.nested_mcids or blk.nested_marker_ids:
                raise NativeEditRefusal(
                    "TAGGED_FIGURE_IDENTITY_CONFLICT",
                    f"Figure MCID {mcid} contains nested MCID or native marker blocks.",
                )
            if im.form_chain:
                if len(im.form_chain) != 1 or len(blk.do_ops) != 1 or blk.do_ops[0][2] != "form":
                    raise NativeEditRefusal(
                        "TAGGED_OP_UNSUPPORTED",
                        f"Image '{object_id}' inside nested or shared Form XObject cannot be safely updated.",
                    )
            else:
                img_dos = [d for d in blk.do_ops if d[2] == "image"]
                form_dos = [d for d in blk.do_ops if d[2] == "form"]
                if len(img_dos) != 1 or form_dos or img_dos[0][0] != im.op_start or img_dos[0][1] != im.resource_name:
                    raise NativeEditRefusal(
                        "TAGGED_SHARED_MCID_UNSUPPORTED",
                        f"Figure MCID {mcid} does not map uniquely to image occurrence '{object_id}'.",
                    )

    # Common uniqueness, structure-owner, ParentTree, resource, and Layout /BBox verification
    if any(r.mcid == mcid for r in model.runs):
        raise NativeEditRefusal(
            "TAGGED_SHARED_MCID_UNSUPPORTED",
            f"MCID {mcid} is shared with text content and cannot be mutated as a standalone Figure.",
        )

    def _occ_effective_mcid(occ: ImageObject) -> int | None:
        if occ.mcid is not None:
            return occ.mcid
        key = (occ.stream_index, occ.form_chain[0][0]) if occ.form_chain else (occ.stream_index, occ.op_start)
        for eb in reversed(enclosing_by_do.get(key, [])):
            if eb.mcid is not None:
                return eb.mcid
        return None

    same_mcid_images = [x for x in model.images if _occ_effective_mcid(x) == mcid]
    if len(same_mcid_images) != 1 or same_mcid_images[0] is not im:
        raise NativeEditRefusal(
            "TAGGED_SHARED_MCID_UNSUPPORTED",
            f"MCID {mcid} is shared across multiple image occurrences.",
        )
    if _page_forms_contain_mcid(page_obj, mcid):
        raise NativeEditRefusal(
            "TAGGED_SHARED_MCID_UNSUPPORTED",
            f"MCID {mcid} is referenced inside a Form XObject and cannot be mutated safely.",
        )

    if not im.form_chain:
        page_resources = resolve_inherited_resources(page_obj)
        xtable = page_resources.get(Name("/XObject")) if isinstance(page_resources, Dictionary) else None
        xobj = xtable.get(Name("/" + im.resource_name)) if isinstance(xtable, Dictionary) else None
        if (
            not isinstance(xobj, Stream)
            or xobj.get(Name("/Subtype")) != Name("/Image")
            or xobj.objgen != im.xobject_objgen
        ):
            raise NativeEditRefusal(
                "TAGGED_FIGURE_IDENTITY_CONFLICT",
                f"Image resource '/{im.resource_name}' is missing or does not match placed XObject.",
            )

    owner = mcid_owners.get((page_index, mcid))
    if owner is None:
        raise NativeEditRefusal("TAGGED_OP_UNSUPPORTED", "Image does not belong to a tagged StructElem MCID.")
    owner_elem, owner_role, _old_alt = owner
    mapped_owner_role = _resolve_mapped_role(owner_role, rm_dict)
    if mapped_owner_role != "Figure":
        raise NativeEditRefusal(
            "TAGGED_STRUCTURE_UNSAFE",
            f"StructElem owning image MCID {mcid} has role '/{owner_role}' (expected '/Figure').",
        )
    mapped_block_tag = _resolve_mapped_role(blk.tag, rm_dict)
    if blk.tag != owner_role and mapped_block_tag != "Figure":
        raise NativeEditRefusal(
            "TAGGED_STRUCTURE_UNSAFE",
            f"Marked content tag '/{blk.tag}' for MCID {mcid} conflicts with StructElem role '/{owner_role}'.",
        )
    if not _elem_exclusively_owns_page_mcid(owner_elem, page_obj, mcid, st_root):
        raise NativeEditRefusal(
            "TAGGED_STRUCTURE_UNSAFE",
            f"Figure StructElem for MCID {mcid} owns multiple or non-matching content items.",
        )

    sp_obj = page_obj.get(Name("/StructParents"))
    if not _is_strict_int(sp_obj):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"Page {page_index} lacks a valid integer /StructParents.")
    pt_arr = parent_tree.get(int(sp_obj))
    if (
        not isinstance(pt_arr, Array)
        or not (0 <= mcid < len(pt_arr))
        or not isinstance(pt_arr[mcid], Dictionary)
        or pt_arr[mcid].objgen != owner_elem.objgen
    ):
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"ParentTree entry for page {page_index} MCID {mcid} does not match owning /Figure.")

    layout_bboxes, layout_malformed = _extract_elem_layout_bboxes(st_root, owner_elem)
    if layout_malformed:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", f"Figure StructElem for MCID {mcid} has malformed or ambiguous /Layout /BBox.")
    if layout_bboxes:
        expected_user = _visual_rect_to_user_bbox(geom, user_unit, im.bbox_visual)
        lb = layout_bboxes[0]
        if stable_id is not None:
            if any(abs(a - b) > 2.5 for a, b in zip(lb, expected_user)):
                raise NativeEditRefusal(
                    "TAGGED_FIGURE_IDENTITY_CONFLICT",
                    f"Figure StructElem /Layout /BBox for '{stable_id}' does not match placed image geometry.",
                )
        else:
            overlaps = (
                lb[0] < expected_user[2] + 1.0
                and lb[2] > expected_user[0] - 1.0
                and lb[1] < expected_user[3] + 1.0
                and lb[3] > expected_user[1] - 1.0
            )
            if not overlaps:
                raise NativeEditRefusal(
                    "TAGGED_FIGURE_IDENTITY_CONFLICT",
                    f"Figure StructElem /Layout /BBox for MCID {mcid} is disjoint from placed image geometry.",
                )

    return _ResolvedTaggedFigure(
        occurrence=im,
        block=blk,
        mcid=mcid,
        owner_elem=owner_elem,
        owner_role=owner_role,
        stable_id=stable_id,
        edit_objects=edit_objects,
        meta_bbox=meta_bbox,
        meta_rotation_deg=meta_rot,
        display_width_pt=model.display_width_pt,
        display_height_pt=model.display_height_pt,
    )


_PLACEMENT_OPERAND_COUNTS = {"q": 0, "gs": 1, "re": 4, "W": 0, "n": 0, "cm": 6, "Do": 1, "Q": 0}
_PATH_CONSTRUCTION_OR_CLIP_OPS = {"m", "l", "c", "v", "y", "h", "re", "W", "W*"}
_PATH_ENDING_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}


def _has_pending_path_before_placement(preceding_ops: list[Any], preceding_streams: list[Stream]) -> bool:
    """Check the current path across page streams. q/Q do not save or restore it."""
    groups = chain(
        (preceding_ops,),
        (pikepdf.parse_content_stream(stream) for stream in reversed(preceding_streams)),
    )
    for ops in groups:
        for args, operator in reversed(ops):
            name = str(operator)
            if name in _PATH_CONSTRUCTION_OR_CLIP_OPS:
                return True
            if name in _PATH_ENDING_OPS:
                return bool(args)
    return False


def _verify_isolated_tagged_image_placement(
    operators: list[Any], preceding_ops: list[Any], preceding_streams: list[Stream], mcid: int,
) -> None:
    """Allow only the writer's placement grammar, including its optional local crop."""
    names = [str(operator) for _args, operator in operators]
    inner = names[1:-2]
    if inner[:1] == ["gs"]:
        inner = inner[1:]
    has_crop = inner[:3] == ["re", "W", "n"]
    valid_inner = False
    if has_crop:
        valid_inner = inner[3:] in (["cm"], ["cm"] * 4)
    elif inner[:3] == ["cm", "cm", "cm"] and inner[3:6] == ["re", "W", "n"]:
        has_crop = True
        valid_inner = inner[6:] == ["cm"]
    else:
        valid_inner = inner in (["cm"], ["cm"] * 4)
    if (
        names[:1] != ["q"]
        or names[-2:] != ["Do", "Q"]
        or not valid_inner
        or any(len(args) != _PLACEMENT_OPERAND_COUNTS[name] for (args, _op), name in zip(operators, names))
        or any(not isinstance(args[0], Name) for (args, _op), name in zip(operators, names) if name in {"gs", "Do"})
        or any(
            not isinstance(arg, (int, float, Decimal)) or _as_finite_float(arg) is None
            for (args, _op), name in zip(operators, names) if name in {"re", "cm"}
            for arg in args
        )
        or (has_crop and _has_pending_path_before_placement(preceding_ops, preceding_streams))
    ):
        raise NativeEditRefusal(
            "TAGGED_SHARED_MCID_UNSUPPORTED",
            f"MCID {mcid} is not an isolated native image placement and cannot be safely removed.",
        )


def _strip_verified_tagged_image_block(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    block: _MCBlock,
    stable_id: str,
    mcid: int,
) -> None:
    """Strip only the verified native tagged image BDC..EMC block without falling back to bare MCID matching."""
    contents_obj = page_obj.get(Name("/Contents"))
    if isinstance(contents_obj, Stream):
        contents = [contents_obj]
    elif isinstance(contents_obj, Array):
        contents = list(contents_obj)
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Invalid page /Contents.")
    stream_slots = [index for index, item in enumerate(contents) if isinstance(item, Stream)]
    if not 0 <= block.stream_index < len(stream_slots):
        raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", "Tagged image content stream index out of range.")
    target_slot = stream_slots[block.stream_index]
    target_stream = contents[target_slot]
    if is_stream_shared_across_pages(pdf, target_stream):
        raise NativeEditRefusal(
            "SHARED_CONTENT_STREAM_UNSUPPORTED",
            "Cannot mutate a content stream shared across multiple pages.",
        )
    page_resources = resolve_inherited_resources(page_obj)
    ops = pikepdf.parse_content_stream(target_stream)
    if not (0 <= block.op_start < block.op_end <= len(ops)):
        raise NativeEditRefusal("OBJECT_BLOCK_NOT_FOUND", "Tagged image operator range is invalid.")
    start_args, start_op = ops[block.op_start]
    end_args, end_op = ops[block.op_end - 1]
    if (
        str(start_op) != "BDC" or len(start_args) != 2 or not isinstance(start_args[0], Name)
        or str(end_op) != "EMC" or end_args
    ):
        raise NativeEditRefusal("TAGGED_FIGURE_IDENTITY_CONFLICT", "Target image block boundaries are not BDC..EMC.")
    props = _bdc_props_dict(start_args, page_resources)
    if (
        props is None
        or Name("/MCID") not in props
        or not _is_strict_int(props[Name("/MCID")])
        or int(props[Name("/MCID")]) != mcid
        or Name("/LedgerPDFId") not in props
        or not isinstance(props[Name("/LedgerPDFId")], String)
        or str(props[Name("/LedgerPDFId")]) != stable_id
    ):
        raise NativeEditRefusal(
            "TAGGED_FIGURE_IDENTITY_CONFLICT",
            "Target image placement marker does not match verified identity at strip time.",
        )
    _verify_isolated_tagged_image_placement(
        ops[block.op_start + 1 : block.op_end - 1],
        ops[: block.op_start],
        [contents[index] for index in stream_slots[: block.stream_index]],
        mcid,
    )
    new_ops = ops[: block.op_start] + ops[block.op_end :]
    # The original stream and array can also be reachable through other PDF objects.
    contents[target_slot] = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
    page_obj[Name("/Contents")] = Array(contents) if isinstance(contents_obj, Array) else contents[0]


def delete_tagged_image_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    *,
    verify_pixels: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Delete an inserted tagged /Figure image cleanly from content stream, StructTreeRoot, and ParentTree."""
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Source tagged PDF structure is invalid.", {"beforeValidation": before_report})

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        resolved = _resolve_tagged_figure_target(pdf, page_index, object_id, operation="delete")
        assert resolved.stable_id is not None and resolved.meta_bbox is not None
        page_obj = pdf.pages[page_index].obj
        stable_id = resolved.stable_id
        mcid = resolved.mcid
        old_rect = _rotated_rect(resolved.meta_bbox, resolved.meta_rotation_deg).union(resolved.occurrence.bbox_visual)

        _strip_verified_tagged_image_block(pdf, page_obj, resolved.block, stable_id, mcid)
        _remove_mcid_from_struct_and_parent_tree(pdf, page_index, mcid)
        del resolved.edit_objects[stable_id]
        write_page_edit_objects(pdf, page_obj, resolved.edit_objects)

        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    pixel_report = None
    if verify_pixels:
        pixel_report = verify_edit_pixels(
            src_bytes, out_bytes, page_index, old_rect, resolved.display_width_pt, resolved.display_height_pt, pad_pt=6.0
        )
        if pixel_report["unauthorizedChangedPixels"] > 0:
            raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Deleting tagged image affected outside pixels.", {"pixelReport": pixel_report})

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal("TAGGED_POST_VALIDATION_FAILED", "Post-delete structure validation failed.", {"afterValidation": after_report})

    return out_bytes, {
        "pageIndex": page_index,
        "deletedObjectId": stable_id,
        "deletedMcid": mcid,
        "beforeRect": old_rect.to_list(),
        "pixelReport": pixel_report,
        "beforeValidation": before_report,
        "afterValidation": after_report,
    }


def update_tagged_image_alt_bytes(
    src_bytes: bytes,
    page_index: int,
    object_id: str,
    alt_text: Any,
) -> tuple[bytes, dict[str, Any]]:
    """Update the /Alt text on a tagged image's StructElem and page metadata."""
    if alt_text is None or not isinstance(alt_text, str):
        raise NativeEditRefusal(
            "ALT_TEXT_REQUIRED",
            "Tagged images require non-empty string alternative text; null or non-string alt text is refused.",
        )
    clean_alt = alt_text.strip()
    if not clean_alt:
        raise NativeEditRefusal("ALT_TEXT_REQUIRED", "Tagged images require non-empty alternative text.")
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Source tagged PDF structure is invalid.", {"beforeValidation": before_report})

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        resolved = _resolve_tagged_figure_target(pdf, page_index, object_id, operation="update_alt")
        page_obj = pdf.pages[page_index].obj
        resolved.owner_elem[Name("/Alt")] = String(clean_alt)

        if resolved.stable_id is not None:
            resolved.edit_objects[resolved.stable_id]["altText"] = clean_alt
            write_page_edit_objects(pdf, page_obj, resolved.edit_objects)
        out_buf = BytesIO()
        pdf.save(out_buf, deterministic_id=True)
        out_bytes = out_buf.getvalue()

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal("TAGGED_POST_VALIDATION_FAILED", "Post-alt update structure validation failed.", {"afterValidation": after_report})
    return out_bytes, {
        "pageIndex": page_index,
        "objectId": resolved.stable_id or resolved.occurrence.id,
        "mcid": resolved.mcid,
        "altText": clean_alt,
        "beforeValidation": before_report,
        "afterValidation": after_report,
    }


def insert_tagged_image_bytes(
    src_bytes: bytes,
    page_index: int,
    image_bytes: bytes,
    spec: dict[str, Any],
    *,
    reading_order_index: int | None = None,
    refuse_overlap: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Insert a new accessible /Figure image with mandatory /Alt text into a tagged PDF."""
    raw_alt = spec.get("altText")
    if not isinstance(raw_alt, str) or not raw_alt.strip():
        raise NativeEditRefusal(
            "ALT_TEXT_REQUIRED",
            "Inserting an image into a tagged PDF requires non-empty alternative text (altText).",
        )
    alt_text = raw_alt.strip()
    before_report = validate_tagged_consistency(src_bytes)
    if not before_report["valid"]:
        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Source tagged PDF structure is invalid.", {"beforeValidation": before_report})

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        m0 = inspect_page(pdf, page_index)
        mcid, _elem = _allocate_mcid_and_register(
            pdf,
            page_index,
            "Figure",
            alt_text=alt_text,
            reading_order_index=reading_order_index,
        )
        mid_buf = BytesIO()
        pdf.save(mid_buf, deterministic_id=True)
        mid_bytes = mid_buf.getvalue()

    clean_spec = {**spec, "altText": alt_text}
    out_bytes, meta = insert_image_bytes(
        mid_bytes,
        page_index,
        image_bytes,
        clean_spec,
        refuse_overlap=refuse_overlap,
        verify_pixels=False,
        target_mcid=mcid,
    )
    rot_deg = float(clean_spec.get("rotationDeg", 0.0)) % 360.0
    eff_rect = _rotated_rect(meta["bbox"], rot_deg)
    with pikepdf.open(BytesIO(out_bytes)) as pdf_bbox:
        page_obj = pdf_bbox.pages[page_index].obj
        geom, _media, user_unit = resolve_page_geometry(page_obj)
        st_root = pdf_bbox.Root[Name("/StructTreeRoot")]
        _, owners = _traverse_struct_tree(pdf_bbox, st_root)
        owner = owners.get((page_index, mcid))
        if owner is not None:
            bbox_user = _visual_rect_to_user_bbox(geom, user_unit, eff_rect)
            owner[0][Name("/A")] = Dictionary(O=Name("/Layout"), BBox=Array([round(v, 2) for v in bbox_user]))
            b_buf = BytesIO()
            pdf_bbox.save(b_buf, deterministic_id=True)
            out_bytes = b_buf.getvalue()

    pixel_report = verify_edit_pixels(
        src_bytes, out_bytes, page_index, eff_rect, m0.display_width_pt, m0.display_height_pt, pad_pt=6.0
    )
    if pixel_report["unauthorizedChangedPixels"] > 0:
        raise NativeEditRefusal("UNAUTHORIZED_PIXEL_CHANGE", "Accessible image affected outside pixels.", {"pixelReport": pixel_report})

    after_report = validate_tagged_consistency(out_bytes)
    if not after_report["valid"]:
        raise NativeEditRefusal("TAGGED_POST_VALIDATION_FAILED", "Post-insert structure validation failed.", {"afterValidation": after_report})

    meta["pixelReport"] = pixel_report
    meta["beforeValidation"] = before_report
    meta["afterValidation"] = after_report
    meta["altText"] = alt_text
    return out_bytes, meta
