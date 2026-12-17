"""Tagged PDF structure-tree inspection, MCID-preserving edits, accessible insertions, and validation."""

from __future__ import annotations

from io import BytesIO
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream, String

from ..accessibility_inspection import _marked_state, _structure_tree_state
from .content_parser import inspect_page, resolve_page_geometry
from .models import NativeEditRefusal, Rect
from .object_editor import insert_image_bytes
from .paragraph_editor import replace_paragraph_bytes, verify_edit_pixels
from .textbox_editor import insert_text_box_bytes

MAX_STRUCT_NODES = 10_000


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
    streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj) if isinstance(contents_obj, Array) else []
    found: list[tuple[int, str]] = []
    for s in streams:
        if not isinstance(s, Stream):
            continue
        ops = pikepdf.parse_content_stream(s)
        for args, operator in ops:
            if str(operator) == "BDC" and len(args) >= 2 and isinstance(args[1], Dictionary):
                if Name("/MCID") in args[1]:
                    try:
                        found.append((int(args[1][Name("/MCID")]), str(args[0]).lstrip("/")))
                    except (TypeError, ValueError):
                        pass
    return found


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
                        mcid_val = int(item[Name("/MCID")])
                        direct_mcids.append(mcid_val)
                        mcid_owners[(m_pidx, mcid_val)] = (node, role, alt_text)
                elif itype == Name("/OBJR"):
                    pass
                else:
                    if Name("/S") not in item:
                        raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Child StructElem missing required /S role.")
                    walk(item, node, cur_page_idx)
            else:
                try:
                    mcid_val = int(item)
                except (TypeError, ValueError) as exc:
                    raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Unsupported entry in structure /K array.") from exc
                if cur_page_idx is None:
                    raise NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "MCID reference lacks an owning /Pg page.")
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

        info = inspect_structure_tree(pdf)
        parent_tree = _read_parent_tree_map(pdf)
        st_root = root[Name("/StructTreeRoot")]
        nodes, mcid_owners = _traverse_struct_tree(pdf, st_root)

        # Check every page's stream MCIDs vs ParentTree & StructTreeRoot
        for p_idx in range(len(pdf.pages)):
            page_obj = pdf.pages[p_idx].obj
            stream_mcids = _page_mcids_in_streams(page_obj)
            sp_key = page_obj.get(Name("/StructParents"))
            if stream_mcids and sp_key is None:
                issues.append(f"Page {p_idx} uses marked content MCIDs but lacks /StructParents.")
                continue
            if sp_key is not None:
                sp_id = int(sp_key)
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
        stream_sets = {
            p_idx: {m for m, _t in _page_mcids_in_streams(pdf.pages[p_idx].obj)}
            for p_idx in range(len(pdf.pages))
        }
        for (p_idx, mcid_val), (elem, role, alt_text) in mcid_owners.items():
            if mcid_val not in stream_sets.get(p_idx, set()):
                issues.append(f"StructElem /{role} references MCID {mcid_val} missing from page {p_idx} stream.")
            sp_key = pdf.pages[p_idx].obj.get(Name("/StructParents"))
            if sp_key is not None:
                pt_arr = parent_tree.get(int(sp_key))
                if not isinstance(pt_arr, Array) or not (0 <= mcid_val < len(pt_arr)) or pt_arr[mcid_val].objgen != elem.objgen:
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

    # Find container parent (/Document if top child is /Document, else /StructTreeRoot)
    container = st_root
    top_k = st_root.get(Name("/K"))
    if isinstance(top_k, Dictionary) and top_k.get(Name("/S")) == Name("/Document"):
        container = top_k
    elif isinstance(top_k, Array) and len(top_k) == 1 and isinstance(top_k[0], Dictionary) and top_k[0].get(Name("/S")) == Name("/Document"):
        container = top_k[0]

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

    # Insert into container /K at requested position
    ck = container.get(Name("/K"))
    if ck is None:
        container[Name("/K")] = Array([elem_ref])
    elif isinstance(ck, Array):
        pos = len(ck) if reading_order_index is None else max(0, min(len(ck), reading_order_index))
        ck.insert(pos, elem_ref)
    else:
        arr = Array([ck])
        pos = len(arr) if reading_order_index is None else max(0, min(len(arr), reading_order_index))
        arr.insert(pos, elem_ref)
        container[Name("/K")] = arr

    pt_arr[next_mcid] = elem_ref
    parent_tree[sp_id] = pt_arr
    _write_flat_parent_tree(pdf, st_root, parent_tree)
    return next_mcid, elem_ref


def _strip_mcid_block_in_place(page_obj: Dictionary, mcid: int, new_ops: list[tuple[list[Any], Operator]]) -> bool:
    """Replace an existing /Tag << /MCID mcid >> BDC ... EMC block in-place inside its content stream."""
    contents_obj = page_obj.get(Name("/Contents"))
    streams = [contents_obj] if isinstance(contents_obj, Stream) else list(contents_obj or [])
    for stream in streams:
        if not isinstance(stream, Stream):
            continue
        ops = pikepdf.parse_content_stream(stream)
        out_ops: list[tuple[list[Any], Operator]] = []
        skip_depth = 0
        replaced = False
        for args, operator in ops:
            oname = str(operator)
            if skip_depth > 0:
                if oname in ("BDC", "BMC"):
                    skip_depth += 1
                elif oname == "EMC":
                    skip_depth -= 1
                    if skip_depth == 0:
                        out_ops.extend(new_ops)
                continue
            if (
                not replaced
                and oname == "BDC"
                and len(args) >= 2
                and isinstance(args[1], Dictionary)
                and Name("/MCID") in args[1]
                and int(args[1][Name("/MCID")]) == mcid
            ):
                skip_depth = 1
                replaced = True
                continue
            out_ops.append((args, operator))
        if replaced:
            stream.write(pikepdf.unparse_content_stream(out_ops))
            return True
    return False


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
        _elem, role, _alt = owner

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
    )

    # Deduplicate empty legacy BDC..EMC shell for this MCID so MCID appears once in stream order
    with pikepdf.open(BytesIO(out_bytes)) as pdf_clean:
        p_obj = pdf_clean.pages[page_index].obj
        c_obj = p_obj.get(Name("/Contents"))
        streams = [c_obj] if isinstance(c_obj, Stream) else list(c_obj or [])
        extracted_new: list[tuple[list[Any], Operator]] | None = None
        for s in reversed(streams):
            if not isinstance(s, Stream):
                continue
            ops = pikepdf.parse_content_stream(s)
            # Find last BDC << /MCID mcid >> ... EMC (newly appended block)
            matches: list[tuple[int, int]] = []
            depth = 0
            cur_start = -1
            for idx, (args, operator) in enumerate(ops):
                oname = str(operator)
                if cur_start < 0:
                    if (
                        oname == "BDC"
                        and len(args) >= 2
                        and isinstance(args[1], Dictionary)
                        and Name("/MCID") in args[1]
                        and int(args[1][Name("/MCID")]) == mcid
                    ):
                        cur_start = idx
                        depth = 1
                else:
                    if oname in ("BDC", "BMC"):
                        depth += 1
                    elif oname == "EMC":
                        depth -= 1
                        if depth == 0:
                            matches.append((cur_start, idx + 1))
                            cur_start = -1
            if len(matches) >= 2:
                first_s, first_e = matches[0]
                last_s, last_e = matches[-1]
                extracted_new = ops[last_s:last_e]
                new_ops = ops[:first_s] + extracted_new + ops[first_e:last_s] + ops[last_e:]
                s.write(pikepdf.unparse_content_stream(new_ops))
                break
        if extracted_new is not None:
            buf_c = BytesIO()
            pdf_clean.save(buf_c)
            out_bytes = buf_c.getvalue()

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
        mcid, _elem = _allocate_mcid_and_register(
            pdf, page_index, role, reading_order_index=reading_order_index
        )
        mid_buf = BytesIO()
        pdf.save(mid_buf)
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
    pixel_report = verify_edit_pixels(
        src_bytes,
        out_bytes,
        page_index,
        Rect(*meta["bbox"]),
        612.0,
        792.0,
        pad_pt=6.0,
    ) if False else None  # verified against exact page geometry below

    with pikepdf.open(BytesIO(src_bytes)) as p0:
        m0 = inspect_page(p0, page_index)
    pixel_report = verify_edit_pixels(
        src_bytes, out_bytes, page_index, Rect(*meta["bbox"]), m0.display_width_pt, m0.display_height_pt, pad_pt=6.0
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
    alt_text = str(spec.get("altText") or "").strip()
    if not alt_text:
        raise NativeEditRefusal(
            "ALT_TEXT_REQUIRED",
            "Inserting an image into a tagged PDF requires non-empty alternative text (altText).",
        )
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
        pdf.save(mid_buf)
        mid_bytes = mid_buf.getvalue()

    out_bytes, meta = insert_image_bytes(
        mid_bytes,
        page_index,
        image_bytes,
        spec,
        refuse_overlap=refuse_overlap,
        verify_pixels=False,
        target_mcid=mcid,
    )
    pixel_report = verify_edit_pixels(
        src_bytes, out_bytes, page_index, Rect(*meta["bbox"]), m0.display_width_pt, m0.display_height_pt, pad_pt=6.0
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
