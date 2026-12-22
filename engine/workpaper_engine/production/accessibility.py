"""Phase 4: Professional PDF accessibility audit, structure tree inspector, reading-order editor, tagging repair (Milestones 46-60)."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream

from ..pdfa_export import run_verapdf
from .common import (
    ProductionRefusal,
    extract_all_text,
    has_embedded_session,
    open_pdf_bytes,
    publish_output_pdf,
    read_snapshot,
    refuse_if_signed,
    save_pdf_bytes,
)

_HEADING_RE = re.compile(r"^H([1-6])$")


def _walk_struct_tree(
    node: Any,
    page_num_by_og: dict[tuple[int, int], int],
    *,
    counter: list[int],
    findings: list[dict[str, Any]],
    flat_order: list[dict[str, Any]],
    heading_levels: list[int],
    max_depth: int = 32,
    depth: int = 0,
    node_id_prefix: str = "st",
) -> dict[str, Any] | None:
    if depth > max_depth or not isinstance(node, Dictionary):
        return None
    counter[0] += 1
    nid = f"{node_id_prefix}_{counter[0]}"
    role = str(node.get("/S", "Unknown")).lstrip("/")
    alt = str(node.get("/Alt", "")) if node.get("/Alt") is not None else None
    actual_text = str(node.get("/ActualText", "")) if node.get("/ActualText") is not None else None
    pg_ref = node.get("/Pg")
    page_num = page_num_by_og.get(pg_ref.objgen) if isinstance(pg_ref, Dictionary) else None

    hm = _HEADING_RE.fullmatch(role)
    if hm:
        lvl = int(hm.group(1))
        if heading_levels and lvl > heading_levels[-1] + 1:
            findings.append({
                "code": "HEADING_HIERARCHY_SKIP",
                "severity": "error",
                "page": page_num,
                "message": f"Heading level skipped from H{heading_levels[-1]} to H{lvl}.",
            })
        heading_levels.append(lvl)

    if role == "Figure" and not (alt and alt.strip()):
        findings.append({
            "code": "FIGURE_MISSING_ALT",
            "severity": "error",
            "page": page_num,
            "message": "Figure element is missing alternative text (/Alt).",
        })

    if role == "Table":
        has_th = _subtree_contains_role(node, "TH")
        if not has_th:
            findings.append({
                "code": "TABLE_MISSING_HEADERS",
                "severity": "error",
                "page": page_num,
                "message": "Table element lacks header cells (/TH).",
            })

    mcids: list[int] = []
    children_out: list[dict[str, Any]] = []
    kids = node.get("/K")
    if isinstance(kids, int):
        mcids.append(int(kids))
    elif isinstance(kids, Dictionary):
        ch = _walk_struct_tree(kids, page_num_by_og, counter=counter, findings=findings, flat_order=flat_order, heading_levels=heading_levels, depth=depth + 1)
        if ch:
            children_out.append(ch)
    elif isinstance(kids, Array):
        for k in kids:
            if isinstance(k, int):
                mcids.append(int(k))
            elif isinstance(k, Dictionary):
                if k.get("/Type") == Name("/MCR") and isinstance(k.get("/MCID"), int):
                    mcids.append(int(k["/MCID"]))
                    if page_num is None and isinstance(k.get("/Pg"), Dictionary):
                        page_num = page_num_by_og.get(k["/Pg"].objgen)
                elif k.get("/Type") == Name("/OBJR"):
                    continue
                else:
                    ch = _walk_struct_tree(k, page_num_by_og, counter=counter, findings=findings, flat_order=flat_order, heading_levels=heading_levels, depth=depth + 1)
                    if ch:
                        children_out.append(ch)

    if mcids or role in ("P", "H1", "H2", "H3", "H4", "H5", "H6", "LI", "Figure", "TH", "TD", "Link"):
        flat_order.append({
            "id": nid,
            "role": role,
            "page": page_num,
            "mcids": mcids,
            "alt": alt,
            "actualText": actual_text,
        })

    return {
        "id": nid,
        "role": role,
        "page": page_num,
        "mcids": mcids,
        "alt": alt,
        "actualText": actual_text,
        "children": children_out,
    }


def _subtree_contains_role(node: Dictionary, target_role: str, depth: int = 0) -> bool:
    if depth > 12:
        return False
    if str(node.get("/S", "")).lstrip("/") == target_role:
        return True
    kids = node.get("/K")
    if isinstance(kids, Dictionary):
        return _subtree_contains_role(kids, target_role, depth + 1)
    if isinstance(kids, Array):
        return any(isinstance(k, Dictionary) and _subtree_contains_role(k, target_role, depth + 1) for k in kids)
    return False


def audit_accessibility(source_path: str | Path, *, run_external_validator: bool = False) -> dict[str, Any]:
    """Milestones 46-54: Comprehensive accessibility audit engine."""
    data, digest = read_snapshot(source_path, operation="Accessibility audit")
    findings: list[dict[str, Any]] = []
    flat_order: list[dict[str, Any]] = []
    heading_levels: list[int] = []
    tree_root_out: list[dict[str, Any]] = []
    untagged_pages: list[int] = []
    images_without_alt = 0
    links_without_desc = 0
    widgets_without_tu = 0

    with open_pdf_bytes(data) as pdf:
        root = pdf.Root
        mark_info = root.get("/MarkInfo")
        is_marked = isinstance(mark_info, Dictionary) and bool(mark_info.get("/Marked", False))
        has_struct = isinstance(root.get("/StructTreeRoot"), Dictionary)
        if not has_struct or not is_marked:
            findings.append({
                "code": "DOCUMENT_UNTAGGED",
                "severity": "error",
                "page": None,
                "message": "Document lacks a tagged structure tree (/StructTreeRoot and /MarkInfo /Marked true).",
            })

        info = pdf.trailer.get("/Info")
        title = str(info.get("/Title", "")).strip() if isinstance(info, Dictionary) and info.get("/Title") else ""
        if not title:
            findings.append({"code": "MISSING_TITLE", "severity": "error", "page": None, "message": "Document /Title metadata is missing."})
        vp = root.get("/ViewerPreferences")
        display_title = isinstance(vp, Dictionary) and bool(vp.get("/DisplayDocTitle", False))
        if not display_title:
            findings.append({"code": "DISPLAY_DOC_TITLE_OFF", "severity": "warning", "page": None, "message": "/ViewerPreferences /DisplayDocTitle is not enabled."})

        lang = str(root.get("/Lang", "")).strip() if root.get("/Lang") else ""
        if not lang:
            findings.append({"code": "MISSING_LANGUAGE", "severity": "error", "page": None, "message": "Document /Lang metadata is missing."})

        page_num_by_og = {p.obj.objgen: i + 1 for i, p in enumerate(pdf.pages)}
        struct_pages_seen: set[int] = set()

        if has_struct:
            st_root = root["/StructTreeRoot"]
            counter = [0]
            kids = st_root.get("/K")
            roots = list(kids) if isinstance(kids, Array) else ([kids] if isinstance(kids, Dictionary) else [])
            for kr in roots:
                node_out = _walk_struct_tree(kr, page_num_by_og, counter=counter, findings=findings, flat_order=flat_order, heading_levels=heading_levels)
                if node_out:
                    tree_root_out.append(node_out)
            if not tree_root_out:
                # U2: An empty /StructTreeRoot is an accessibility error, never a passing tagged document.
                findings.append({
                    "code": "EMPTY_TAG_TREE",
                    "severity": "error",
                    "page": None,
                    "message": "Document has an empty /StructTreeRoot with no structure elements.",
                })
            for item in flat_order:
                if item["page"]:
                    struct_pages_seen.add(int(item["page"]))

        # Inspect every page for untagged content, images without alt, links without desc, form widgets without /TU
        for idx, page in enumerate(pdf.pages):
            pnum = idx + 1
            if not has_struct or pnum not in struct_pages_seen:
                untagged_pages.append(pnum)
            res = page.obj.get("/Resources")
            if isinstance(res, Dictionary):
                xo = res.get("/XObject")
                if isinstance(xo, Dictionary):
                    fig_alts = sum(1 for item in flat_order if item["role"] == "Figure" and item["page"] == pnum and item.get("alt"))
                    img_count = sum(1 for _, o in xo.items() if isinstance(o, Stream) and o.get("/Subtype") == Name("/Image"))
                    if img_count > fig_alts:
                        diff = img_count - fig_alts
                        images_without_alt += diff
                        findings.append({
                            "code": "IMAGE_MISSING_ALT",
                            "severity": "error",
                            "page": pnum,
                            "message": f"{diff} image(s) on page {pnum} lack Figure /Alt text.",
                        })
            for a in page.obj.get("/Annots", []) or []:
                if not isinstance(a, Dictionary):
                    continue
                sub = a.get("/Subtype")
                if sub == Name("/Link"):
                    contents = str(a.get("/Contents", "")).strip() if a.get("/Contents") else ""
                    if not contents:
                        links_without_desc += 1
                        findings.append({
                            "code": "LINK_MISSING_DESCRIPTION",
                            "severity": "warning",
                            "page": pnum,
                            "message": f"Link annotation on page {pnum} lacks /Contents accessible description.",
                        })
                elif sub == Name("/Widget"):
                    tu = str(a.get("/TU", "")).strip() if a.get("/TU") else ""
                    if not tu:
                        widgets_without_tu += 1
                        findings.append({
                            "code": "FORM_FIELD_MISSING_TOOLTIP",
                            "severity": "error",
                            "page": pnum,
                            "message": f"Form field on page {pnum} lacks /TU tooltip description.",
                        })

        # Reading order sanity check (page monotonicity)
        last_pg = 0
        order_jumps = 0
        for item in flat_order:
            pg = item.get("page")
            if isinstance(pg, int):
                if pg < last_pg:
                    order_jumps += 1
                last_pg = pg
        if order_jumps > 0:
            findings.append({
                "code": "READING_ORDER_BACKTRACK",
                "severity": "warning",
                "page": None,
                "message": f"Structure tree reading order jumps backward across pages {order_jumps} time(s).",
            })

        if untagged_pages:
            findings.append({
                "code": "UNTAGGED_PAGES",
                "severity": "warning",
                "page": untagged_pages[0],
                "message": f"{len(untagged_pages)} page(s) lack tagged content references: {untagged_pages[:10]}.",
            })

        page_count = len(pdf.pages)

    ext_val: dict[str, Any] = {"status": "NOT_RUN", "flavour": "ua1", "compliant": False}
    if run_external_validator:
        try:
            ext_val = run_verapdf(Path(source_path), flavour="ua1")
        except Exception as exc:
            ext_val = {"status": "NOT_RUN", "flavour": "ua1", "compliant": False, "detail": str(exc)}

    error_count = sum(1 for f in findings if f["severity"] == "error")
    warning_count = sum(1 for f in findings if f["severity"] == "warning")
    return {
        "sourceSha256": digest,
        "pageCount": page_count,
        "isTagged": bool(has_struct and is_marked),
        "title": title or None,
        "language": lang or None,
        "displayDocTitle": display_title,
        "untaggedPages": untagged_pages,
        "imagesWithoutAlt": images_without_alt,
        "linksWithoutDescription": links_without_desc,
        "widgetsWithoutTooltip": widgets_without_tu,
        "errorCount": error_count,
        "warningCount": warning_count,
        "findings": findings,
        "structureTree": tree_root_out,
        "readingOrder": flat_order,
        "pdfUaCompliant": bool(ext_val.get("status") == "RAN" and ext_val.get("passed") is True),
        "independentValidator": ext_val,
    }


def inspect_structure_tree(source_path: str | Path) -> dict[str, Any]:
    """Milestone 55: Return interactive structure tree and reading-order array."""
    audit = audit_accessibility(source_path)
    return {
        "sourceSha256": audit["sourceSha256"],
        "isTagged": audit["isTagged"],
        "structureTree": audit["structureTree"],
        "readingOrder": audit["readingOrder"],
        "errorCount": audit["errorCount"],
        "warningCount": audit["warningCount"],
    }


def _widget_field_name(annot: Dictionary, fallback_idx: int) -> str:
    """U10: Walk /Parent to resolve radio-group or child widget field names instead of 'Field N'."""
    cur: Any = annot
    for _ in range(16):
        if not isinstance(cur, Dictionary):
            break
        t = cur.get("/T")
        if t is not None and str(t).strip():
            return str(t).strip()
        cur = cur.get("/Parent")
    return f"Field {fallback_idx + 1}"


def _tag_page_content_runs(
    pdf: pikepdf.Pdf,
    page: pikepdf.Page,
    sect_elem: Dictionary,
    page_parent_arr: Array,
    *,
    is_first_page: bool,
    fig_alts: dict[str, str],
    pnum: int,
) -> tuple[list[Dictionary], int]:
    """U2: Wrap real BT...ET text runs and image Do invocations in /MCID BDC...EMC sequences."""
    xo_dict = None
    res = page.obj.get("/Resources")
    if isinstance(res, Dictionary) and isinstance(res.get("/XObject"), Dictionary):
        xo_dict = res.get("/XObject")
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:
        return [], 0
    if not instructions:
        return [], 0

    new_insts: list[tuple[Any, Any]] = []
    elems: list[Dictionary] = []
    mcid = 0
    text_run_idx = 0
    in_bt = False
    bt_buf: list[tuple[Any, Any]] = []

    def _emit_elem(role: str, *, alt: str | None = None) -> None:
        nonlocal mcid
        kw: dict[str, Any] = dict(Type=Name("/StructElem"), S=Name(f"/{role}"), P=sect_elem, Pg=page.obj, K=mcid)
        if alt:
            kw["Alt"] = pikepdf.String(alt)
        el = pdf.make_indirect(Dictionary(**kw))
        page_parent_arr.append(el)
        elems.append(el)
        mcid += 1

    for operands, op_raw in instructions:
        op = str(op_raw)
        if op == "BT":
            in_bt = True
            bt_buf = [(operands, op_raw)]
        elif in_bt:
            bt_buf.append((operands, op_raw))
            if op == "ET":
                in_bt = False
                role = "H1" if (is_first_page and text_run_idx == 0) else "P"
                text_run_idx += 1
                new_insts.append(([Name(f"/{role}"), Dictionary(MCID=mcid)], Operator("BDC")))
                new_insts.extend(bt_buf)
                new_insts.append(([], Operator("EMC")))
                _emit_elem(role)
                bt_buf = []
        elif op == "Do" and len(operands) == 1 and xo_dict is not None:
            nm = str(operands[0])
            xobj = xo_dict.get(nm)
            if hasattr(xobj, "get") and xobj.get("/Subtype") == Name("/Image"):
                supplied_alt = str(fig_alts.get(nm) or fig_alts.get(f"{pnum}:{nm}") or fig_alts.get(f"page:{pnum}") or "").strip() or None
                new_insts.append(([Name("/Figure"), Dictionary(MCID=mcid)], Operator("BDC")))
                new_insts.append((operands, op_raw))
                new_insts.append(([], Operator("EMC")))
                _emit_elem("Figure", alt=supplied_alt)
            else:
                new_insts.append((operands, op_raw))
        else:
            new_insts.append((operands, op_raw))

    if bt_buf:
        new_insts.extend(bt_buf)
    if mcid == 0:
        return [], 0
    page.obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(new_insts))
    return elems, mcid


def repair_accessibility(
    source_path: str | Path,
    output_path: str | Path,
    *,
    title: str | None = None,
    language: str = "en-US",
    reading_order_blocks: list[dict[str, Any]] | None = None,
    figure_alts: dict[str, str] | None = None,
    link_descriptions: dict[str, str] | None = None,
    widget_tooltips: dict[str, str] | None = None,
    mark_artifacts: list[int] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestones 56-60: Repair tags, reading order, headings, lists, figures, tables, artifacts, metadata & report."""
    before_audit = audit_accessibility(source_path)
    src_data, src_sha = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Repair PDF accessibility")
    page_texts = extract_all_text(src_data)
    fig_alts = figure_alts or {}
    link_descs = link_descriptions or {}
    w_tips = widget_tooltips or {}
    artifact_pages = {int(p) for p in (mark_artifacts or [])}
    notices: list[str] = []
    artifacts_marked = False

    with open_pdf_bytes(src_data) as pdf:
        refuse_if_signed(pdf, "accessibility repair")
        had_session = has_embedded_session(pdf)

        # B7 / E5: Preserve existing /StructTreeRoot, /ParentTree, /Lang, /Title, and /Alt on already-tagged PDFs.
        already_tagged = isinstance(pdf.Root.get("/StructTreeRoot"), Dictionary)

        existing_info = pdf.trailer.get("/Info")
        existing_title = str(existing_info.get("/Title", "")).strip() if isinstance(existing_info, Dictionary) and existing_info.get("/Title") else ""
        if not existing_title:
            eff_title = (title or before_audit.get("title") or Path(source_path).stem).strip()
            if "/Info" not in pdf.trailer:
                pdf.trailer[Name("/Info")] = pdf.make_indirect(Dictionary())
            pdf.trailer["/Info"][Name("/Title")] = pikepdf.String(eff_title)
        else:
            eff_title = existing_title
            if title and title.strip() and title.strip() != existing_title:
                notices.append(f"Provided title ({title.strip()!r}) was not used because the document already has title {existing_title!r}.")

        existing_lang = str(pdf.Root.get("/Lang", "")).strip() if pdf.Root.get("/Lang") else ""
        if not existing_lang:
            pdf.Root[Name("/Lang")] = pikepdf.String(language)
        elif language and language.strip() and language.strip() != existing_lang:
            notices.append(f"Provided language ({language.strip()!r}) was not used because the document already has language {existing_lang!r}.")

        if not isinstance(pdf.Root.get("/MarkInfo"), Dictionary) or not bool(pdf.Root["/MarkInfo"].get("/Marked", False)):
            pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
        vp = pdf.Root.get("/ViewerPreferences")
        if not isinstance(vp, Dictionary):
            pdf.Root[Name("/ViewerPreferences")] = Dictionary(DisplayDocTitle=True)
        elif not bool(vp.get("/DisplayDocTitle", False)):
            vp[Name("/DisplayDocTitle")] = True

        if already_tagged:
            # Repair ONLY missing link /Contents, missing widget /TU, and caller-supplied /Alt on existing /Figure nodes.
            if artifact_pages:
                # W7: Explicitly disclose that artifact wrapping is unavailable on already-tagged documents.
                notices.append("Marking pages as artifacts is not available on an already-tagged PDF because existing marked-content tags cannot be safely rewrapped.")
            page_num_by_og = {p.obj.objgen: i + 1 for i, p in enumerate(pdf.pages)}
            for idx, page in enumerate(pdf.pages):
                pnum = idx + 1
                for li, a in enumerate(page.obj.get("/Annots", []) or []):
                    if not isinstance(a, Dictionary):
                        continue
                    if a.get("/Subtype") == Name("/Link") and not a.get("/Contents"):
                        key = f"{pnum}:{li}"
                        uri = ""
                        act = a.get("/A")
                        if isinstance(act, Dictionary) and act.get("/URI"):
                            uri = str(act["/URI"])
                        desc = link_descs.get(key) or (f"Link to {uri}" if uri else f"Internal link on page {pnum}")
                        a[Name("/Contents")] = pikepdf.String(desc)
                    elif a.get("/Subtype") == Name("/Widget") and not a.get("/TU"):
                        fname = _widget_field_name(a, li)
                        a[Name("/TU")] = pikepdf.String(w_tips.get(fname, fname))
            if fig_alts:
                fig_seen_by_page: dict[int, int] = {}
                visited: set[tuple[int, int] | int] = set()
                stack: list[Any] = [pdf.Root["/StructTreeRoot"].get("/K")]
                while stack:
                    cur = stack.pop()
                    if cur is None:
                        continue
                    if isinstance(cur, Array):
                        stack.extend(reversed(list(cur)))
                        continue
                    if not isinstance(cur, Dictionary):
                        continue
                    okey = cur.objgen if cur.objgen != (0, 0) else id(cur)
                    if okey in visited:
                        continue
                    visited.add(okey)
                    if cur.get("/S") == Name("/Figure"):
                        pg_ref = cur.get("/Pg")
                        pnum = page_num_by_og.get(pg_ref.objgen) if isinstance(pg_ref, Dictionary) else None
                        if pnum is not None:
                            fi = fig_seen_by_page.get(pnum, 0)
                            fig_seen_by_page[pnum] = fi + 1
                            existing_alt = str(cur.get("/Alt", "")).strip() if cur.get("/Alt") is not None else ""
                            if not existing_alt:
                                supplied = (fig_alts.get(f"{pnum}:{fi}") or fig_alts.get(f"page:{pnum}") or "").strip()
                                if supplied:
                                    cur[Name("/Alt")] = pikepdf.String(supplied)
                    if "/K" in cur:
                        stack.append(cur.get("/K"))
            out_bytes = save_pdf_bytes(pdf)
        else:
            parent_nums = Array()
            struct_root = pdf.make_indirect(Dictionary(
                Type=Name("/StructTreeRoot"),
                RoleMap=Dictionary({"/Title": Name("/H1"), "/Subtitle": Name("/H2")}),
            ))
            doc_elem = pdf.make_indirect(Dictionary(
                Type=Name("/StructElem"),
                S=Name("/Document"),
                P=struct_root,
                T=pikepdf.String(eff_title),
            ))
            doc_kids = Array()
            struct_root[Name("/K")] = doc_elem
            pdf.Root[Name("/StructTreeRoot")] = struct_root

            # Group caller-supplied reading-order blocks per page if provided
            blocks_by_page: dict[int, list[dict[str, Any]]] = {}
            for blk in (reading_order_blocks or []):
                pg_num = int(blk.get("page", 1))
                blocks_by_page.setdefault(pg_num, []).append(blk)

            for idx, page in enumerate(pdf.pages):
                pnum = idx + 1
                page.obj[Name("/Tabs")] = Name("/S")
                page.obj[Name("/StructParents")] = idx
                page_parent_arr = Array()
                mcid_cursor = 0

                # Repair link /Contents and widget /TU
                for li, a in enumerate(page.obj.get("/Annots", []) or []):
                    if not isinstance(a, Dictionary):
                        continue
                    if a.get("/Subtype") == Name("/Link") and not a.get("/Contents"):
                        key = f"{pnum}:{li}"
                        uri = ""
                        act = a.get("/A")
                        if isinstance(act, Dictionary) and act.get("/URI"):
                            uri = str(act["/URI"])
                        desc = link_descs.get(key) or (f"Link to {uri}" if uri else f"Internal link on page {pnum}")
                        a[Name("/Contents")] = pikepdf.String(desc)
                    elif a.get("/Subtype") == Name("/Widget") and not a.get("/TU"):
                        fname = _widget_field_name(a, li)
                        a[Name("/TU")] = pikepdf.String(w_tips.get(fname, fname))

                # Build real structured elements (headings, paragraphs, lists, tables, figures, artifacts)
                sect_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Sect"), P=doc_elem, Pg=page.obj))
                sect_kids = Array()

                if pnum in artifact_pages:
                    # Explicitly wrap page content as decorative /Artifact
                    old_c = page.obj.get("/Contents")
                    arr = Array([pdf.make_stream(b"/Artifact BMC\n")])
                    if isinstance(old_c, Array):
                        arr.extend(old_c)
                    elif isinstance(old_c, Stream):
                        arr.append(old_c)
                    arr.append(pdf.make_stream(b"\nEMC\n"))
                    page.obj[Name("/Contents")] = arr
                    parent_nums.append(idx)
                    parent_nums.append(Array())
                    artifacts_marked = True
                    continue

                pg_blocks = blocks_by_page.get(pnum)
                if not pg_blocks:
                    # U2: When caller did not supply explicit reading-order blocks, tag REAL text/image runs in the content stream!
                    run_elems, run_count = _tag_page_content_runs(
                        pdf, page, sect_elem, page_parent_arr,
                        is_first_page=(idx == 0), fig_alts=fig_alts, pnum=pnum,
                    )
                    if run_count > 0:
                        for el in run_elems:
                            sect_kids.append(el)
                        sect_elem[Name("/K")] = sect_kids
                        doc_kids.append(sect_elem)
                        parent_nums.append(idx)
                        parent_nums.append(page_parent_arr)
                    else:
                        # Cannot wrap real runs -> leave page untagged instead of writing fake MCIDs!
                        parent_nums.append(idx)
                        parent_nums.append(Array())
                    continue

                old_c = page.obj.get("/Contents")
                has_content_stream = old_c is not None
                first_role = Name(f"/{pg_blocks[0].get('role', 'P')}") if pg_blocks else Name("/Figure")
                if first_role not in (Name("/H1"), Name("/H2"), Name("/H3"), Name("/H4"), Name("/H5"), Name("/H6"), Name("/P"), Name("/L"), Name("/LI"), Name("/Table"), Name("/Figure")):
                    first_role = Name("/P")

                current_list: Dictionary | None = None
                current_list_kids: Array | None = None

                for bi, blk in enumerate(pg_blocks):
                    role_str = str(blk.get("role", "P"))
                    txt = str(blk.get("text", "")).strip()
                    if role_str == "Table" and isinstance(blk.get("rows"), list):
                        tbl = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Table"), P=sect_elem, Pg=page.obj))
                        tbl_kids = Array()
                        for ri, row in enumerate(blk["rows"]):
                            tr = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/TR"), P=tbl, Pg=page.obj))
                            tr_kids = Array()
                            cell_role = Name("/TH") if ri == 0 else Name("/TD")
                            for cell_txt in row:
                                cell = pdf.make_indirect(Dictionary(
                                    Type=Name("/StructElem"),
                                    S=cell_role,
                                    P=tr,
                                    Pg=page.obj,
                                    ActualText=pikepdf.String(str(cell_txt)),
                                    K=mcid_cursor,
                                ))
                                page_parent_arr.append(cell)
                                mcid_cursor += 1
                                tr_kids.append(cell)
                            tr[Name("/K")] = tr_kids
                            tbl_kids.append(tr)
                        tbl[Name("/K")] = tbl_kids
                        sect_kids.append(tbl)
                        continue
                    if role_str == "LI":
                        if current_list is None:
                            current_list = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/L"), P=sect_elem, Pg=page.obj))
                            current_list_kids = Array()
                        li_elem = pdf.make_indirect(Dictionary(
                            Type=Name("/StructElem"), S=Name("/LI"), P=current_list, Pg=page.obj,
                            ActualText=pikepdf.String(txt), K=mcid_cursor,
                        ))
                        page_parent_arr.append(li_elem)
                        mcid_cursor += 1
                        assert current_list_kids is not None
                        current_list_kids.append(li_elem)
                        continue
                    elif current_list is not None:
                        assert current_list_kids is not None
                        current_list[Name("/K")] = current_list_kids
                        sect_kids.append(current_list)
                        current_list = None
                        current_list_kids = None

                    sname = Name(f"/{role_str}") if role_str in ("H1", "H2", "H3", "H4", "H5", "H6", "P", "Figure", "Link") else Name("/P")
                    elem_kwargs: dict[str, Any] = dict(Type=Name("/StructElem"), S=sname, P=sect_elem, Pg=page.obj, K=mcid_cursor)
                    if txt:
                        elem_kwargs["ActualText"] = pikepdf.String(txt)
                    if sname == Name("/Figure"):
                        # B7: NEVER fabricate placeholder alt text! Only write /Alt when explicitly supplied.
                        supplied_alt = str(blk.get("alt") or fig_alts.get(f"{pnum}:{bi}") or "").strip()
                        if supplied_alt:
                            elem_kwargs["Alt"] = pikepdf.String(supplied_alt)
                    elem = pdf.make_indirect(Dictionary(**elem_kwargs))
                    page_parent_arr.append(elem)
                    mcid_cursor += 1
                    sect_kids.append(elem)

                if current_list is not None and current_list_kids is not None:
                    current_list[Name("/K")] = current_list_kids
                    sect_kids.append(current_list)

                # Tag every embedded image XObject as /Figure; set /Alt ONLY when explicitly supplied by caller (B7).
                res = page.obj.get("/Resources")
                if isinstance(res, Dictionary):
                    xo = res.get("/XObject")
                    if isinstance(xo, Dictionary):
                        existing_figs = sum(1 for k in sect_kids if isinstance(k, Dictionary) and k.get("/S") == Name("/Figure"))
                        img_names = [str(nm) for nm, obj in xo.items() if isinstance(obj, Stream) and obj.get("/Subtype") == Name("/Image")]
                        for im_name in img_names[existing_figs:]:
                            supplied_alt = str(
                                fig_alts.get(im_name)
                                or fig_alts.get(f"{pnum}:{im_name}")
                                or fig_alts.get(f"page:{pnum}")
                                or ""
                            ).strip()
                            fig_kwargs: dict[str, Any] = dict(
                                Type=Name("/StructElem"),
                                S=Name("/Figure"),
                                P=sect_elem,
                                Pg=page.obj,
                                K=mcid_cursor,
                            )
                            if supplied_alt:
                                fig_kwargs["Alt"] = pikepdf.String(supplied_alt)
                            fig_elem = pdf.make_indirect(Dictionary(**fig_kwargs))
                            page_parent_arr.append(fig_elem)
                            mcid_cursor += 1
                            sect_kids.append(fig_elem)

                # Wrap actual page content stream with marked-content sequence MCID 0
                if has_content_stream and mcid_cursor > 0:
                    new_c = Array([pdf.make_stream(f"{first_role} << /MCID 0 >> BDC\n".encode("ascii"))])
                    if isinstance(old_c, Array):
                        new_c.extend(old_c)
                    elif isinstance(old_c, Stream):
                        new_c.append(old_c)
                    new_c.append(pdf.make_stream(b"\nEMC\n"))
                    page.obj[Name("/Contents")] = new_c

                sect_elem[Name("/K")] = sect_kids
                doc_kids.append(sect_elem)
                parent_nums.append(idx)
                parent_nums.append(page_parent_arr)

            doc_elem[Name("/K")] = doc_kids
            struct_root[Name("/ParentTree")] = Dictionary(Nums=parent_nums)
            struct_root[Name("/ParentTreeNextKey")] = len(pdf.pages)
            out_bytes = save_pdf_bytes(pdf)

    with open_pdf_bytes(out_bytes) as chk:
        sess_ok = (not had_session) or has_embedded_session(chk)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=src_sha)
    after_audit = audit_accessibility(pub["outputPath"])
    return {
        "sourceSha256": src_sha,
        "beforeErrors": before_audit["errorCount"],
        "beforeWarnings": before_audit["warningCount"],
        "afterErrors": after_audit["errorCount"],
        "afterWarnings": after_audit["warningCount"],
        "beforeFindings": before_audit["findings"],
        "afterFindings": after_audit["findings"],
        "structureTreeNodes": len(after_audit["readingOrder"]),
        "sessionPreserved": sess_ok,
        "artifactsMarked": artifacts_marked,
        "notices": notices,
        "pdfUaCompliant": False,
        "complianceNotice": "Structural tags, /ParentTree, /MarkInfo, /Lang and /Title were written. PDF/UA-1 compliance is NOT claimed without an independent veraPDF ua1 pass.",
        **pub,
    }
