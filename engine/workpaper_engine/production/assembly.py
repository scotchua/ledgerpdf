"""Phase 6: Multi-document assembly, nested groups, separators, clickable TOC, index, bookmarks, attachments, PDF portfolios, manifests (Milestones 76-90)."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from .. import session_store
from ..form_carry import FormSource, carry_form_settings
from .common import (
    ProductionRefusal,
    has_embedded_session,
    open_pdf_bytes,
    parse_page_ranges,
    publish_new_bytes,
    publish_output_pdf,
    read_authorized_file_bytes,
    read_snapshot,
    refuse_if_signed,
    safe_output_dir,
    save_pdf_bytes,
    validate_safe_filename,
)
from .page_production import SESSION_DROPPED_MESSAGE


def _make_divider_page_bytes(title: str, subtitle: str = "", page_size: tuple[float, float] = letter) -> bytes:
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=page_size, invariant=1)
    w, h = page_size
    c.setFillColorRGB(0.11, 0.22, 0.36)
    c.rect(54, h * 0.56, w - 108, 6, fill=1, stroke=0)
    c.setFillColorRGB(0.08, 0.14, 0.24)
    c.setFont("Helvetica-Bold", 24)
    c.drawString(54, h * 0.60, title[:70])
    if subtitle:
        c.setFont("Helvetica", 12)
        c.setFillColorRGB(0.32, 0.36, 0.42)
        c.drawString(54, h * 0.52, subtitle[:100])
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_toc_pages(entries: list[dict[str, Any]], *, heading: str = "Table of Contents", page_size: tuple[float, float] = letter) -> tuple[bytes, list[dict[str, Any]]]:
    """Build printable TOC / Document Index pages returning exact link rectangles for clickable /GoTo annotations."""
    buf = BytesIO()
    w, h = page_size
    c = canvas.Canvas(buf, pagesize=page_size, invariant=1)
    link_specs: list[dict[str, Any]] = []
    per_page = 34
    pages_needed = max(1, (len(entries) + per_page - 1) // per_page)
    for pg_i in range(pages_needed):
        c.setFont("Helvetica-Bold", 18)
        c.setFillColorRGB(0.08, 0.14, 0.24)
        c.drawString(54, h - 64, heading if pg_i == 0 else f"{heading} (cont.)")
        c.setStrokeColorRGB(0.75, 0.78, 0.82)
        c.line(54, h - 74, w - 54, h - 74)
        y = h - 100
        chunk = entries[pg_i * per_page : (pg_i + 1) * per_page]
        for ent in chunk:
            indent = int(ent.get("depth", 0)) * 16
            title = str(ent["title"])[:70]
            label = str(ent.get("pageLabel", ent["targetPage"]))
            c.setFont("Helvetica-Bold" if ent.get("isGroup") else "Helvetica", 10)
            c.setFillColorRGB(0.10, 0.16, 0.26)
            c.drawString(54 + indent, y, title)
            c.drawRightString(w - 54, y, label)
            link_specs.append({
                "tocPageIndex": pg_i,
                "targetPageIndex": int(ent["targetPage"]) - 1,
                "rect": [54.0, round(y - 3, 2), round(w - 54, 2), round(y + 11, 2)],
                "title": title,
            })
            y -= 19
        c.showPage()
    c.save()
    return buf.getvalue(), link_specs


def _collect_source_bookmarks(src_pdf: pikepdf.Pdf, src_idx_map: dict[int, int]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract nested bookmarks (including named dests and /A /GoTo actions — A8) remapped to assembled indices."""
    from .page_production import resolve_outline_target_page

    src_pages = {p.obj.objgen: i for i, p in enumerate(src_pdf.pages)}
    broken: list[dict[str, Any]] = []

    def _walk(items: list[Any], depth: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for it in items:
            local_idx = resolve_outline_target_page(src_pdf, it, src_pages)
            if local_idx is None or local_idx not in src_idx_map:
                broken.append({"title": str(it.title), "reason": "destination_missing_or_excluded"})
                children = _walk(list(it.children), depth + 1) if it.children else []
                out.extend(children)
                continue
            out.append({
                "title": str(it.title),
                "targetPageIndex": src_idx_map[local_idx],
                "depth": depth,
                "children": _walk(list(it.children), depth + 1) if it.children else [],
            })
        return out

    with src_pdf.open_outline() as outline:
        return _walk(list(outline.root), 0), broken


def _copy_pdf_obj(out_pdf: pikepdf.Pdf, obj: Any) -> Any:
    """U3: Safely copy either indirect or direct PDF objects (including ReportLab direct /DR dicts)."""
    if isinstance(obj, (Dictionary, Array, Stream)):
        if obj.is_indirect:
            return out_pdf.copy_foreign(obj)
        if isinstance(obj, Dictionary):
            d = Dictionary()
            for k, v in obj.items():
                d[k] = _copy_pdf_obj(out_pdf, v)
            return d
        if isinstance(obj, Array):
            return Array([_copy_pdf_obj(out_pdf, v) for v in obj])
    return obj


def _collect_named_dest_map(
    src_pdf: pikepdf.Pdf, src_pages: dict[tuple[int, int], int],
) -> dict[tuple[bool, str], tuple[int, list[Any]]]:
    """Resolve named destinations to source page indices and their original views."""
    dest_map: dict[tuple[bool, str], tuple[int, list[Any]]] = {}
    seen: set[tuple[int, int]] = set()

    def _destination(val: Any) -> tuple[int, list[Any]] | None:
        if isinstance(val, Dictionary) and "/D" in val:
            val = val["/D"]
        if isinstance(val, Array) and len(val) >= 2 and isinstance(val[0], Dictionary):
            index = src_pages.get(val[0].objgen)
            if index is not None:
                return index, list(val)[1:]
        return None

    def _walk_name_tree(node: Any, depth: int = 0) -> None:
        if depth > 24 or not isinstance(node, Dictionary):
            return
        if node.is_indirect:
            if node.objgen in seen:
                return
            seen.add(node.objgen)
        names = node.get("/Names")
        if isinstance(names, Array):
            for i in range(0, len(names) - 1, 2):
                k = str(names[i])
                destination = _destination(names[i + 1])
                if destination is not None:
                    dest_map[False, k] = destination
        kids = node.get("/Kids")
        if isinstance(kids, Array):
            for kd in kids:
                _walk_name_tree(kd, depth + 1)

    names_root = src_pdf.Root.get("/Names")
    if isinstance(names_root, Dictionary) and "/Dests" in names_root:
        _walk_name_tree(names_root["/Dests"])
    old_dests = src_pdf.Root.get("/Dests")
    if isinstance(old_dests, Dictionary):
        for k, v in old_dests.items():
            destination = _destination(v)
            if destination is not None:
                dest_map[True, str(k).lstrip("/")] = destination
    return dest_map


def _page_label_ranges(root: Any) -> list[tuple[int, Dictionary]]:
    ranges: dict[int, Dictionary] = {}
    seen: set[tuple[int, int]] = set()

    def walk(node: Any, depth: int) -> None:
        if depth > 24 or not isinstance(node, Dictionary):
            return
        if node.is_indirect:
            if node.objgen in seen:
                return
            seen.add(node.objgen)
        nums = node.get("/Nums")
        if isinstance(nums, Array):
            for index in range(0, len(nums) - 1, 2):
                start, definition = nums[index], nums[index + 1]
                if type(start) is int and start >= 0 and isinstance(definition, Dictionary):
                    ranges[start] = definition
        kids = node.get("/Kids")
        if isinstance(kids, Array):
            for kid in kids:
                walk(kid, depth + 1)

    walk(root, 0)
    return sorted(ranges.items())


def assemble_documents(
    items: list[dict[str, Any]],
    output_path: str | Path,
    *,
    title: str = "Assembled Document Package",
    include_toc: bool = True,
    include_index: bool = False,
    toc_heading: str = "Table of Contents",
) -> dict[str, Any]:
    """Milestones 76-84: Assemble nested groups/docs (100+), separators, dividers, clickable TOC, index & bookmarks."""
    if not items:
        raise ProductionRefusal("EMPTY_ASSEMBLY", "Provide at least one document or group to assemble.")

    out_pdf = pikepdf.new()
    toc_entries: list[dict[str, Any]] = []
    outline_nodes: list[dict[str, Any]] = []
    broken_destinations: list[dict[str, Any]] = []
    seen_filenames: dict[str, int] = {}
    disambiguated_docs: list[dict[str, Any]] = []
    missing_sources: list[str] = []
    empty_groups: list[dict[str, Any]] = []
    zero_page_documents: list[dict[str, Any]] = []
    warnings: list[str] = []
    generated_page_indices_raw: list[int] = []
    generated_bookmark_count = 0
    generated_link_count = 0
    source_provenance_raw: list[dict[str, Any]] = []
    source_counter = 0
    # B9: Preserve attachments, page labels, and AcroForm fields/widgets across sources
    seen_att_names: set[str] = set()
    carried_attachments: list[str] = []
    renamed_attachments: list[dict[str, str]] = []
    seen_field_names: set[str] = set()
    collected_form_fields: list[Any] = []
    renamed_form_fields: list[dict[str, str]] = []
    acro_defaults: dict[str, Any] = {}
    form_pages: list[tuple[FormSource, int, pikepdf.Page]] = []
    page_label_entries_raw: list[tuple[int, Dictionary]] = []
    has_any_page_labels = False
    source_label_spans: list[tuple[int, bool]] = []
    collected_ocgs: list[Any] = []
    collected_off_ocgs: list[Any] = []

    def _extract_source_label_entries(spdf: pikepdf.Pdf, chosen_indices: list[int], out_start: int) -> None:
        nonlocal has_any_page_labels
        ranges = _page_label_ranges(spdf.Root.get("/PageLabels"))
        if not ranges:
            source_label_spans.append((out_start, False))
            return
        has_any_page_labels = True
        source_label_spans.append((out_start, True))
        for offset, local_i in enumerate(chosen_indices):
            matched_dict: Dictionary | None = None
            base_idx = 0
            for r_idx, r_dict in ranges:
                if r_idx <= local_i:
                    matched_dict = r_dict
                    base_idx = r_idx
                else:
                    break
            if matched_dict is None:
                new_d = Dictionary(S=Name.D, St=local_i + 1)
            else:
                new_d = Dictionary({key: _copy_pdf_obj(out_pdf, value)
                                    for key, value in matched_dict.items()})
                if "/S" in matched_dict:
                    orig_st = matched_dict.get("/St", 1)
                    new_d[Name("/St")] = (orig_st if type(orig_st) is int and orig_st > 0 else 1) + local_i - base_idx
            page_label_entries_raw.append((out_start + offset, new_d))

    def _add_group(nodes: list[dict[str, Any]], depth: int, target_outlines: list[dict[str, Any]]) -> int:
        nonlocal generated_bookmark_count, source_counter
        docs_added = 0
        for node in nodes:
            if not isinstance(node, dict):
                raise ProductionRefusal("INVALID_ASSEMBLY_ITEM", "Assembly entry must be an object.")
            if "children" in node:
                raise ProductionRefusal(
                    "INVALID_ASSEMBLY_ITEM",
                    "Assembly groups use 'items', not 'children'. Update the assembly definition.",
                )
            nkind = str(node.get("kind", "document"))
            if nkind == "group":
                grp_title = str(node.get("title", "Section"))
                start_pg = len(out_pdf.pages) + 1
                if node.get("divider", True):
                    generated_page_indices_raw.append(len(out_pdf.pages))
                    div_bytes = _make_divider_page_bytes(grp_title, str(node.get("subtitle", "")))
                    with pikepdf.open(BytesIO(div_bytes)) as dpdf:
                        out_pdf.pages.append(dpdf.pages[0])
                toc_entries.append({"title": grp_title, "targetPage": start_pg, "depth": depth, "isGroup": True, "pageLabel": str(start_pg)})
                grp_outline: dict[str, Any] = {"title": grp_title, "targetPageIndex": start_pg - 1, "depth": depth, "children": []}
                # B21: Append group to its parent outline list (not always root!)
                target_outlines.append(grp_outline)
                generated_bookmark_count += 1
                child_docs = _add_group(list(node.get("items") or []), depth + 1, grp_outline["children"])
                if child_docs == 0:
                    empty_groups.append({"title": grp_title, "depth": depth})
                    warnings.append(f"empty_group: {grp_title}")
                docs_added += child_docs
            elif nkind == "blank":
                generated_page_indices_raw.append(len(out_pdf.pages))
                out_pdf.add_blank_page(page_size=letter)
            elif nkind == "divider":
                div_title = str(node.get("title", "Section"))
                start_pg = len(out_pdf.pages) + 1
                generated_page_indices_raw.append(len(out_pdf.pages))
                div_bytes = _make_divider_page_bytes(div_title, str(node.get("subtitle", "")))
                with pikepdf.open(BytesIO(div_bytes)) as dpdf:
                    out_pdf.pages.append(dpdf.pages[0])
                toc_entries.append({"title": div_title, "targetPage": start_pg, "depth": depth, "isGroup": True, "pageLabel": str(start_pg)})
                target_outlines.append({"title": div_title, "targetPageIndex": start_pg - 1, "depth": depth, "children": []})
                generated_bookmark_count += 1
            else:
                src_raw = node.get("sourcePath")
                if not isinstance(src_raw, str) or not src_raw:
                    raise ProductionRefusal("INVALID_ASSEMBLY_ITEM", "Document item requires sourcePath.")
                src_p = Path(src_raw)
                if not src_p.is_file():
                    missing_sources.append(str(src_p))
                    raise ProductionRefusal("MISSING_SOURCE", f"Source document not found: {src_p.name}")
                sdata, ssha = read_snapshot(src_p, expected_sha256=node.get("expectedSha256"), operation="Assemble document")
                seen_filenames[src_p.name] = seen_filenames.get(src_p.name, 0) + 1
                disp_name = src_p.name if seen_filenames[src_p.name] == 1 else f"{src_p.stem} ({seen_filenames[src_p.name]}){src_p.suffix}"
                doc_label = str(node.get("title") or disp_name)

                with open_pdf_bytes(sdata) as spdf:
                    refuse_if_signed(spdf, "document assembly")
                    chosen = parse_page_ranges(node.get("pageRange"), len(spdf.pages))
                    if "pageOrder" in node and node["pageOrder"] is not None:
                        po = node["pageOrder"]
                        if not isinstance(po, list) or not po:
                            raise ProductionRefusal("INVALID_PAGE_RANGE", "pageOrder must be a non-empty list of 1-based page numbers.")
                        validated_order: list[int] = []
                        for pnum in po:
                            if isinstance(pnum, bool) or not isinstance(pnum, int):
                                raise ProductionRefusal("INVALID_PAGE_RANGE", f"Invalid pageOrder entry: {pnum!r}")
                            if not 1 <= pnum <= len(spdf.pages):
                                raise ProductionRefusal("INVALID_PAGE_RANGE", f"pageOrder page {pnum} is out of range (1..{len(spdf.pages)}).")
                            validated_order.append(pnum - 1)
                        chosen = validated_order
                    if not chosen:
                        zero_page_documents.append({"displayName": disp_name, "sourceName": src_p.name, "title": doc_label})
                        warnings.append(f"zero_page_document: {doc_label}")
                        continue
                    start_idx = len(out_pdf.pages)
                    start_pg = start_idx + 1
                    form_source = FormSource(spdf, disp_name)
                    idx_map: dict[int, int] = {}
                    placed_indices: list[int] = []
                    for local_i in chosen:
                        out_idx = len(out_pdf.pages)
                        repeated = local_i in idx_map
                        idx_map[local_i] = out_idx
                        placed_indices.append(out_idx)
                        out_pdf.pages.append(spdf.pages[local_i])
                        page = out_pdf.pages[out_idx]
                        if repeated and local_i in form_source.widgets:
                            out_pdf.acroform.fix_copied_annotations(page, spdf.pages[local_i], spdf.acroform)
                        form_pages.append((form_source, local_i, page))
                    # B9: Preserve source attachments (disambiguating duplicate names cleanly without overwriting)
                    for raw_att_name in list(spdf.attachments.keys()):
                        att_name = str(raw_att_name)
                        if att_name == "workpaper.session.json":
                            warnings.append(f"session_not_merged: {disp_name}")
                            continue
                        try:
                            fs = spdf.attachments[raw_att_name]
                            att_bytes = fs.get_file().read_bytes()
                        except Exception:
                            warnings.append(f"attachment_copy_failed: {disp_name}/{att_name}")
                            continue
                        target_att_name = att_name
                        if target_att_name.lower() in seen_att_names:
                            ap = Path(att_name)
                            n_idx = 2
                            while f"{ap.stem} ({n_idx}){ap.suffix}".lower() in seen_att_names:
                                n_idx += 1
                            target_att_name = f"{ap.stem} ({n_idx}){ap.suffix}"
                            renamed_attachments.append({"document": disp_name, "original": att_name, "renamed": target_att_name})
                            warnings.append(f"attachment_renamed: {att_name} -> {target_att_name}")
                        seen_att_names.add(target_att_name.lower())
                        out_pdf.attachments[target_att_name] = att_bytes
                        carried_attachments.append(target_att_name)
                    # U4: Convert named links (/GoTo /D as Name/String or /Dest) into explicit page links!
                    spdf_pages_map = {p.obj.objgen: i for i, p in enumerate(spdf.pages)}
                    named_dest_map = _collect_named_dest_map(spdf, spdf_pages_map)
                    for p_out_idx in placed_indices:
                        annots = out_pdf.pages[p_out_idx].obj.get("/Annots")
                        if not isinstance(annots, Array):
                            continue
                        for a in annots:
                            if not isinstance(a, Dictionary) or a.get("/Subtype") != Name("/Link"):
                                continue
                            act = a.get("/A")
                            raw_d = None
                            if isinstance(act, Dictionary) and act.get("/S") == Name("/GoTo"):
                                raw_d = act.get("/D")
                            elif "/Dest" in a:
                                raw_d = a.get("/Dest")
                            if isinstance(raw_d, (Name, pikepdf.String)):
                                legacy = isinstance(raw_d, Name)
                                key_d = str(raw_d).lstrip("/") if legacy else str(raw_d)
                                destination = named_dest_map.get((legacy, key_d)) or named_dest_map.get((not legacy, key_d))
                                if destination is not None and destination[0] in idx_map:
                                    local_tgt, view = destination
                                    out_tgt_page = out_pdf.pages[idx_map[local_tgt]].obj
                                    explicit = Array([out_tgt_page, *view])
                                    if isinstance(act, Dictionary) and act.get("/S") == Name.GoTo:
                                        act[Name.D] = explicit
                                    else:
                                        a[Name.A] = Dictionary(S=Name.GoTo, D=explicit)
                                    if "/Dest" in a:
                                        del a["/Dest"]
                                else:
                                    broken_destinations.append({"document": disp_name, "title": f"Link '{key_d}'", "reason": "named_destination_unresolved"})
                    # Normalize each source's initial layer state to an explicit /OFF list.
                    spdf_ocp = spdf.Root.get("/OCProperties")
                    if isinstance(spdf_ocp, Dictionary):
                        ocg_remap: dict[tuple[int, int], Any] = {}
                        for ocg in (spdf_ocp.get("/OCGs") or []):
                            if isinstance(ocg, Dictionary):
                                copied_ocg = _copy_pdf_obj(out_pdf, ocg)
                                if not copied_ocg.is_indirect:
                                    copied_ocg = out_pdf.make_indirect(copied_ocg)
                                if ocg.objgen != (0, 0):
                                    ocg_remap[ocg.objgen] = copied_ocg
                                collected_ocgs.append(copied_ocg)
                        d_cfg = spdf_ocp.get("/D")
                        if isinstance(d_cfg, Dictionary):
                            on = {item.objgen for item in (d_cfg.get("/ON") or [])
                                  if isinstance(item, Dictionary)}
                            off = set()
                            for off_item in (d_cfg.get("/OFF") or []):
                                if isinstance(off_item, Dictionary):
                                    off.add(off_item.objgen)
                                if isinstance(off_item, Dictionary) and off_item.objgen not in ocg_remap:
                                    c_off = _copy_pdf_obj(out_pdf, off_item)
                                    if not c_off.is_indirect:
                                        c_off = out_pdf.make_indirect(c_off)
                                    collected_off_ocgs.append(c_off)
                            base_off = d_cfg.get("/BaseState") == Name.OFF
                            collected_off_ocgs.extend(
                                copied for key, copied in ocg_remap.items()
                                if key in off or (base_off and key not in on)
                            )
                    # B9: Extract source page labels mapped to output positions
                    _extract_source_label_entries(spdf, chosen, start_idx)
                    # B9/U3: Register copied /Widget annotations into merged /AcroForm /Fields (handling direct /DR!)
                    spdf_acro = spdf.Root.get("/AcroForm")
                    if isinstance(spdf_acro, Dictionary):
                        for dk in ("/DR", "/DA", "/NeedAppearances"):
                            if dk not in acro_defaults and dk in spdf_acro:
                                acro_defaults[dk] = _copy_pdf_obj(out_pdf, spdf_acro[dk]) if dk == "/DR" else spdf_acro[dk]
                    seen_doc_fields: set[tuple[int, int] | int] = set()
                    for p_out_idx in placed_indices:
                        annots = out_pdf.pages[p_out_idx].obj.get("/Annots")
                        if not isinstance(annots, Array):
                            continue
                        for a in annots:
                            if not isinstance(a, Dictionary) or a.get("/Subtype") != Name("/Widget"):
                                continue
                            # Walk up to root field if widget has a separate /Parent
                            root_f = a
                            depth_guard = 0
                            while isinstance(root_f.get("/Parent"), Dictionary) and depth_guard < 16:
                                root_f = root_f["/Parent"]
                                depth_guard += 1
                            fkey = root_f.objgen if root_f.objgen != (0, 0) else id(root_f)
                            if fkey in seen_doc_fields:
                                continue
                            seen_doc_fields.add(fkey)
                            orig_t = str(root_f.get("/T", "")).strip() if "/T" in root_f else ""
                            if orig_t:
                                if orig_t.lower() in seen_field_names:
                                    suffix = f"__doc{source_counter + 1}"
                                    stem = orig_t[:120 - len(suffix)] if form_source.widgets else orig_t
                                    new_t = stem + suffix
                                    suff = 2
                                    while new_t.lower() in seen_field_names:
                                        tail = f"{suffix}_{suff}"
                                        stem = orig_t[:120 - len(tail)] if form_source.widgets else orig_t
                                        new_t = stem + tail
                                        suff += 1
                                    root_f[Name("/T")] = pikepdf.String(new_t)
                                    renamed_form_fields.append({"document": disp_name, "original": orig_t, "renamed": new_t})
                                    warnings.append(f"form_field_renamed: {orig_t} -> {new_t}")
                                    seen_field_names.add(new_t.lower())
                                else:
                                    seen_field_names.add(orig_t.lower())
                            collected_form_fields.append(root_f)
                    src_bms, src_broken = _collect_source_bookmarks(spdf, idx_map)
                    for b in src_broken:
                        broken_destinations.append({"document": disp_name, **b})
                    toc_entries.append({
                        "title": doc_label, "targetPage": start_pg, "depth": depth,
                        "isGroup": False, "pageLabel": str(start_pg),
                    })
                    target_outlines.append({
                        "title": doc_label, "targetPageIndex": start_pg - 1, "depth": depth, "children": src_bms,
                    })
                    generated_bookmark_count += 1
                    disambiguated_docs.append({
                        "displayName": disp_name, "sourceName": src_p.name,
                        "sourcePath": str(src_p.resolve()),
                        "sourceSha256": ssha, "startPage": start_pg, "pagesAdded": len(chosen),
                    })
                    source_provenance_raw.append({
                        "sourceIndex": source_counter,
                        "sourcePath": str(src_p.resolve()),
                        "sourceSha256": ssha,
                        "sourcePages": list(chosen),
                        "outputPageIndices": placed_indices,
                    })
                    source_counter += 1
                    docs_added += 1
                if node.get("separatorAfter"):
                    generated_page_indices_raw.append(len(out_pdf.pages))
                    out_pdf.add_blank_page(page_size=letter)
        return docs_added

    _add_group(items, 0, outline_nodes)
    if len(out_pdf.pages) == 0:
        raise ProductionRefusal("EMPTY_ASSEMBLY", "Assembly produced zero pages.")

    # Prepend clickable Table of Contents (shifting all target page indices by toc_page_count)
    toc_page_count = 0
    if include_toc:
        per_page = 34
        toc_page_count = max(1, (len(toc_entries) + per_page - 1) // per_page)
        shifted_entries = [{**e, "targetPage": int(e["targetPage"]) + toc_page_count, "pageLabel": str(int(e["targetPage"]) + toc_page_count)} for e in toc_entries]
        toc_bytes, toc_links = _make_toc_pages(shifted_entries, heading=toc_heading)
        with pikepdf.open(BytesIO(toc_bytes)) as tpdf:
            for ti in range(len(tpdf.pages) - 1, -1, -1):
                out_pdf.pages.insert(0, tpdf.pages[ti])
                out_pdf.pages[0].obj[Name("/LPGeneratedPage")] = Name("/TOC")
        # Attach clickable /GoTo link annotations
        for lk in toc_links:
            tp = out_pdf.pages[lk["tocPageIndex"]]
            annots = tp.obj.get("/Annots")
            if annots is None:
                annots = Array()
                tp.obj[Name("/Annots")] = annots
            target_p = out_pdf.pages[lk["targetPageIndex"]].obj
            annot = out_pdf.make_indirect(Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/Link"),
                Rect=Array(lk["rect"]),
                Border=Array([0, 0, 0]),
                Contents=pikepdf.String(f"Go to {lk['title']}"),
                A=Dictionary(S=Name("/GoTo"), D=Array([target_p, Name("/Fit")])),
            ))
            annots.append(annot)
            generated_link_count += 1

    # Append printed Document Index page if requested
    index_page_indices: list[int] = []
    if include_index:
        idx_entries = [
            {**e, "targetPage": int(e["targetPage"]) + toc_page_count, "pageLabel": f"p.{int(e['targetPage']) + toc_page_count}"}
            for e in sorted(toc_entries, key=lambda x: str(x["title"]).lower())
        ]
        idx_bytes, _ = _make_toc_pages(idx_entries, heading="Document Index")
        with pikepdf.open(BytesIO(idx_bytes)) as ipdf:
            for p in ipdf.pages:
                index_page_indices.append(len(out_pdf.pages))
                out_pdf.pages.append(p)

    # Write nested bookmarks shifted by toc_page_count
    def _shift_and_build(nodes: list[dict[str, Any]], target_list: list[Any], shift: int) -> None:
        for nd in nodes:
            tgt = int(nd["targetPageIndex"]) + shift
            if 0 <= tgt < len(out_pdf.pages):
                oi = pikepdf.OutlineItem(nd["title"], tgt)
                target_list.append(oi)
                if nd.get("children"):
                    _shift_and_build(nd["children"], oi.children, shift)

    with out_pdf.open_outline() as outline:
        if include_toc:
            outline.root.append(pikepdf.OutlineItem(toc_heading, 0))
            generated_bookmark_count += 1
        _shift_and_build(outline_nodes, outline.root, toc_page_count)

    # B9: Attach collected /AcroForm /Fields & remapped /PageLabels to out_pdf
    if collected_form_fields:
        acro_out = Dictionary(Fields=Array(collected_form_fields))
        for dk, dv in acro_defaults.items():
            acro_out[Name(dk)] = dv
        out_pdf.Root[Name("/AcroForm")] = acro_out
        carry_form_settings(out_pdf, form_pages, warnings)
    # U5: Write merged /OCProperties preserving hidden (/OFF) layers!
    if collected_ocgs:
        oc_d = Dictionary(Order=Array(collected_ocgs))
        if collected_off_ocgs:
            oc_d[Name("/OFF")] = Array(collected_off_ocgs)
        out_pdf.Root[Name("/OCProperties")] = Dictionary(OCGs=Array(collected_ocgs), D=oc_d)
    # U14: Restart page labels at 1 for any document without its own /PageLabels!
    if has_any_page_labels:
        for span_start, had_labels in source_label_spans:
            if not had_labels:
                page_label_entries_raw.append((span_start, Dictionary(S=Name("/D"), St=1)))
    if has_any_page_labels and page_label_entries_raw:
        nums_arr = Array()
        if toc_page_count > 0:
            nums_arr.append(0)
            nums_arr.append(Dictionary(S=Name("/r")))
        for raw_idx, lbl_dict in sorted(page_label_entries_raw, key=lambda x: x[0]):
            nums_arr.append(raw_idx + toc_page_count)
            nums_arr.append(lbl_dict)
        out_pdf.Root[Name("/PageLabels")] = Dictionary(Nums=nums_arr)

    # Record Title + Mark assembly TOC count in PieceInfo for future TOC regeneration
    out_pdf.trailer[Name("/Info")] = out_pdf.make_indirect(Dictionary(Title=pikepdf.String(title), Producer=pikepdf.String("LedgerPDF Assembly Engine")))
    out_pdf.Root[Name("/LPAssemblyTOC")] = Dictionary(Pages=toc_page_count, Heading=pikepdf.String(toc_heading))

    out_bytes = save_pdf_bytes(out_pdf)
    pub = publish_output_pdf(output_path, out_bytes)
    shifted_generated_pages = sorted(
        list(range(toc_page_count))
        + [i + toc_page_count for i in generated_page_indices_raw]
        + index_page_indices
    )
    provenance = {
        "generatedPageIndices": shifted_generated_pages,
        "generatedBookmarkCount": generated_bookmark_count,
        "generatedLinkCount": generated_link_count,
        "sources": [
            {
                **sp,
                "outputPageIndices": [i + toc_page_count for i in sp["outputPageIndices"]],
            }
            for sp in source_provenance_raw
        ],
    }
    return {
        "title": title,
        "documentsAssembled": len(disambiguated_docs),
        "documents": disambiguated_docs,
        "tocPages": toc_page_count,
        "totalPages": len(out_pdf.pages),
        "brokenDestinations": broken_destinations,
        "missingSources": missing_sources,
        "emptyGroups": empty_groups,
        "zeroPageDocuments": zero_page_documents,
        "carriedAttachments": carried_attachments,
        "renamedAttachments": renamed_attachments,
        "renamedFormFields": renamed_form_fields,
        "warnings": warnings,
        "provenance": provenance,
        **pub,
    }


def regenerate_toc(
    source_path: str | Path,
    output_path: str | Path,
    *,
    toc_heading: str = "Table of Contents",
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 83 / B11: Automatically regenerate clickable TOC from document bookmarks, verifying TOC page markers."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Regenerate TOC")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "TOC regeneration")
        had_session = has_embedded_session(pdf)
        orig_page_count = len(pdf.pages)
        old_toc_info = pdf.Root.get("/LPAssemblyTOC")
        old_toc_pages = int(old_toc_info.get("/Pages", 0)) if isinstance(old_toc_info, Dictionary) else 0
        # B11: Verify EVERY claimed TOC page actually carries /LPGeneratedPage /TOC before deleting anything!
        if old_toc_pages < 0 or old_toc_pages > len(pdf.pages):
            raise ProductionRefusal(
                "TOC_MARKER_MISMATCH",
                f"Stored TOC page count ({old_toc_pages}) is invalid for a {len(pdf.pages)}-page document.",
            )
        for ti_chk in range(old_toc_pages):
            marker = pdf.pages[ti_chk].obj.get("/LPGeneratedPage")
            if marker != Name("/TOC"):
                raise ProductionRefusal(
                    "TOC_MARKER_MISMATCH",
                    f"Page {ti_chk + 1} is not marked as a LedgerPDF-generated TOC page; refusing to delete unmarked pages.",
                )
        page_to_idx = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
        # U9: Inspect old TOC pages for any non-Link comments BEFORE deleting them!
        dropped_toc_comments: list[dict[str, Any]] = []
        toc_warnings: list[str] = []
        for ti_chk in range(old_toc_pages):
            annots = pdf.pages[ti_chk].obj.get("/Annots")
            if isinstance(annots, Array):
                for a in annots:
                    if isinstance(a, Dictionary) and a.get("/Subtype") != Name("/Link"):
                        sub = str(a.get("/Subtype", "/Annot")).lstrip("/")
                        txt = str(a.get("/Contents", "")).strip() if a.get("/Contents") else ""
                        dropped_toc_comments.append({"page": ti_chk + 1, "subtype": sub, "contents": txt})
                        toc_warnings.append(f"comment_on_old_toc_page: p.{ti_chk + 1} {sub}")
        from .page_production import resolve_outline_target_page
        entries: list[dict[str, Any]] = []
        with pdf.open_outline() as ol:
            def _walk(its: list[Any], depth: int) -> None:
                for it in its:
                    if str(it.title) == toc_heading:
                        continue
                    idx = resolve_outline_target_page(pdf, it, page_to_idx)
                    if idx is not None and idx >= old_toc_pages:
                        entries.append({"title": str(it.title), "targetPage": (idx - old_toc_pages) + 1, "depth": depth, "isGroup": depth == 0})
                    if it.children:
                        _walk(list(it.children), depth + 1)
            _walk(list(ol.root), 0)
        for _ in range(old_toc_pages):
            if len(pdf.pages) > 1:
                del pdf.pages[0]
        new_toc_count = max(1, (len(entries) + 33) // 34)
        shifted = [{**e, "targetPage": int(e["targetPage"]) + new_toc_count, "pageLabel": str(int(e["targetPage"]) + new_toc_count)} for e in entries]
        toc_bytes, toc_links = _make_toc_pages(shifted, heading=toc_heading)
        with pikepdf.open(BytesIO(toc_bytes)) as tpdf:
            for ti in range(len(tpdf.pages) - 1, -1, -1):
                pdf.pages.insert(0, tpdf.pages[ti])
                pdf.pages[0].obj[Name("/LPGeneratedPage")] = Name("/TOC")
        for lk in toc_links:
            tp = pdf.pages[lk["tocPageIndex"]]
            annots = tp.obj.get("/Annots") or Array()
            tp.obj[Name("/Annots")] = annots
            target_p = pdf.pages[lk["targetPageIndex"]].obj
            annots.append(pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array(lk["rect"]),
                Border=Array([0, 0, 0]), Contents=pikepdf.String(f"Go to {lk['title']}"),
                A=Dictionary(S=Name("/GoTo"), D=Array([target_p, Name("/Fit")])),
            )))
        # U9: Keep the TOC bookmark pointing at page 0!
        with pdf.open_outline() as ol:
            toc_bm = next((it for it in ol.root if str(it.title) == toc_heading), None)
            if toc_bm is not None:
                toc_bm.destination = Array([pdf.pages[0].obj, Name("/Fit")])
            else:
                ol.root.insert(0, pikepdf.OutlineItem(toc_heading, 0))
        # U9: Shift /PageLabels cleanly so every original body page keeps its exact label!
        pl = pdf.Root.get("/PageLabels")
        if isinstance(pl, Dictionary) and isinstance(pl.get("/Nums"), Array):
            old_nums = list(pl["/Nums"])
            delta = new_toc_count - old_toc_pages
            new_nums = Array([0, Dictionary(S=Name("/r"))])
            for k in range(0, len(old_nums) - 1, 2):
                try:
                    p_idx = int(old_nums[k])
                except Exception:
                    continue
                if p_idx >= old_toc_pages:
                    new_nums.append(p_idx + delta)
                    new_nums.append(old_nums[k + 1])
            pdf.Root[Name("/PageLabels")] = Dictionary(Nums=new_nums)
        pdf.Root[Name("/LPAssemblyTOC")] = Dictionary(Pages=new_toc_count, Heading=pikepdf.String(toc_heading))
        # N6: Strip embedded session when rebuilt TOC changes page count.
        session_dropped = bool(had_session and len(pdf.pages) != orig_page_count)
        if session_dropped:
            session_store.strip_embedded_session(pdf)
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "tocPages": new_toc_count,
        "entries": len(entries),
        "droppedTocComments": dropped_toc_comments,
        "warnings": toc_warnings,
        "sessionPreserved": (not had_session) or (not session_dropped),
        "sessionDropped": session_dropped,
        "sessionNotice": SESSION_DROPPED_MESSAGE if session_dropped else None,
        "provenance": {
            "oldTocPages": old_toc_pages,
            "newTocPages": new_toc_count,
            "generatedPageIndices": list(range(new_toc_count)),
            "generatedLinkCount": len(toc_links),
        },
        **pub,
    }


def inspect_attachments(source_path: str | Path) -> dict[str, Any]:
    """Milestone 85: Inspect embedded PDF attachments."""
    data, digest = read_snapshot(source_path, operation="Inspect attachments")
    items: list[dict[str, Any]] = []
    with open_pdf_bytes(data) as pdf:
        for name in pdf.attachments.keys():
            fs = pdf.attachments[name]
            try:
                fbytes = fs.get_file().read_bytes()
                size = len(fbytes)
                fsha = sha256(fbytes).hexdigest()
            except Exception:
                size, fsha = 0, ""
            desc = str(fs.obj.get("/Desc", "")) if fs.obj.get("/Desc") else ""
            items.append({"name": str(name), "bytes": size, "sha256": fsha, "description": desc})
    return {"sourceSha256": digest, "count": len(items), "attachments": items}


def add_attachment(
    source_path: str | Path,
    output_path: str | Path,
    *,
    attachment_path: str | Path,
    name: str | None = None,
    description: str = "",
    expected_sha256: str | None = None,
    attachment_expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 86: Add an attachment safely, refusing duplicate names without override."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Add attachment")
    att_bytes, _ = read_authorized_file_bytes(
        attachment_path,
        expected_sha256=attachment_expected_sha256,
        is_pdf=False,
        operation="Read attachment",
    )
    att_name = validate_safe_filename(name if name is not None else Path(str(attachment_path)).name, label="attachment name")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "adding attachments")
        if att_name in pdf.attachments:
            raise ProductionRefusal("ATTACHMENT_EXISTS", f"Attachment already exists: {att_name}")
        pdf.attachments[att_name] = att_bytes
        if description:
            pdf.attachments[att_name].obj[Name("/Desc")] = pikepdf.String(description)
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {"sourceSha256": digest, "addedName": att_name, "addedBytes": len(att_bytes), **pub}


def remove_attachment(
    source_path: str | Path,
    output_path: str | Path,
    *,
    name: str,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 86: Remove a named PDF attachment."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Remove attachment")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "removing attachments")
        if name not in pdf.attachments:
            raise ProductionRefusal("ATTACHMENT_NOT_FOUND", f"Attachment not found: {name}")
        del pdf.attachments[name]
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {"sourceSha256": digest, "removedName": name, **pub}


def extract_attachments(
    source_path: str | Path,
    output_dir: str | Path,
    *,
    collision_policy: str = "refuse",
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Milestone 87: Extract PDF attachments safely into an approved directory (traversal- and symlink-safe, S10: allowed on signed PDFs)."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Extract attachments")
    # R6: resolve an existing output_dir symlink in full and allow it when target is inside approved roots
    dest_dir = safe_output_dir(output_dir, create=True, allow_existing_symlink=True)
    extracted: list[dict[str, Any]] = []
    with open_pdf_bytes(data) as pdf:
        # E6: preflight ALL planned attachment destinations BEFORE writing the first file
        planned_writes: list[tuple[str, Path]] = []
        seen_names: set[str] = set()
        for raw_name in pdf.attachments.keys():
            safe_name = Path(str(raw_name)).name
            if not safe_name or safe_name in (".", ".."):
                continue
            target = dest_dir / safe_name
            if os.path.islink(target):
                raise ProductionRefusal("SYMLINK_REFUSED", f"Refusing to overwrite symlink: {safe_name}")
            fold = os.path.normcase(safe_name)
            if os.path.lexists(target):
                if collision_policy == "refuse":
                    raise ProductionRefusal("ATTACHMENT_COLLISION", f"File already exists: {safe_name}")
                elif collision_policy == "skip":
                    continue
                elif collision_policy == "suffix":
                    idx = 2
                    while os.path.lexists(dest_dir / f"{target.stem}_{idx}{target.suffix}") or os.path.normcase(f"{target.stem}_{idx}{target.suffix}") in seen_names:
                        idx += 1
                    target = dest_dir / f"{target.stem}_{idx}{target.suffix}"
                    fold = os.path.normcase(target.name)
            elif fold in seen_names:
                if collision_policy == "refuse":
                    raise ProductionRefusal("ATTACHMENT_COLLISION", f"Duplicate attachment filename: {safe_name}")
                elif collision_policy == "skip":
                    continue
                elif collision_policy == "suffix":
                    idx = 2
                    while os.path.lexists(dest_dir / f"{target.stem}_{idx}{target.suffix}") or os.path.normcase(f"{target.stem}_{idx}{target.suffix}") in seen_names:
                        idx += 1
                    target = dest_dir / f"{target.stem}_{idx}{target.suffix}"
                    fold = os.path.normcase(target.name)
            seen_names.add(fold)
            planned_writes.append((raw_name, target))

        written_paths: list[Path] = []
        try:
            for raw_name, target in planned_writes:
                fbytes = pdf.attachments[raw_name].get_file().read_bytes()
                published = publish_new_bytes(target, fbytes)
                written_paths.append(Path(published))
                extracted.append({"name": Path(published).name, "path": published, "bytes": len(fbytes), "sha256": sha256(fbytes).hexdigest()})
        except BaseException:
            # Y5: Roll back extracted files on any exit including SystemExit(143).
            for wp in written_paths:
                wp.unlink(missing_ok=True)
            raise
    return {"sourceSha256": digest, "extractedCount": len(extracted), "files": extracted}


def create_portfolio(
    items: list[dict[str, Any]],
    output_path: str | Path,
    *,
    title: str = "LedgerPDF Portfolio",
    cover_note: str = "Open the Attachments panel to view each document in this PDF Portfolio.",
) -> dict[str, Any]:
    """Milestones 88-89: Create a standards-based /Collection PDF portfolio with searchable descriptions & schema."""
    if not items:
        raise ProductionRefusal("EMPTY_PORTFOLIO", "Provide at least one file for the portfolio.")
    cover = _make_divider_page_bytes(title, cover_note)
    inventory: list[dict[str, Any]] = []
    with pikepdf.open(BytesIO(cover)) as pdf:
        pdf.Root[Name("/Collection")] = Dictionary(
            Type=Name("/Collection"),
            View=Name("/D"),
            Schema=Dictionary(
                Description=Dictionary(Type=Name("/CollectionField"), Subtype=Name("/S"), N=pikepdf.String("Description"), O=1),
                Category=Dictionary(Type=Name("/CollectionField"), Subtype=Name("/S"), N=pikepdf.String("Category"), O=2),
            ),
        )
        used_names: set[str] = set()
        for it in items:
            raw_src = str(it["sourcePath"])
            raw, raw_sha = read_authorized_file_bytes(
                raw_src,
                expected_sha256=it.get("expectedSha256"),
                is_pdf=False,
                operation="Read portfolio item",
            )
            p = Path(raw_src)
            fname = validate_safe_filename(str(it["name"]), label="portfolio item name") if it.get("name") else p.name
            if fname in used_names:
                stem, suf = Path(fname).stem, Path(fname).suffix
                n = 2
                while f"{stem}_{n}{suf}" in used_names:
                    n += 1
                fname = f"{stem}_{n}{suf}"
            used_names.add(fname)
            desc = str(it.get("description", ""))
            cat = str(it.get("category", "General"))
            pdf.attachments[fname] = raw
            fs = pdf.attachments[fname].obj
            fs[Name("/Desc")] = pikepdf.String(desc)
            fs[Name("/CI")] = Dictionary(Description=pikepdf.String(desc), Category=pikepdf.String(cat))
            inventory.append({"name": fname, "bytes": len(raw), "sha256": raw_sha, "description": desc, "category": cat})
        pdf.trailer[Name("/Info")] = pdf.make_indirect(Dictionary(Title=pikepdf.String(title), Producer=pikepdf.String("LedgerPDF Portfolio Engine")))
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes)
    return {"title": title, "isPortfolio": True, "itemCount": len(inventory), "inventory": inventory, **pub}


def inspect_portfolio(source_path: str | Path) -> dict[str, Any]:
    """Milestone 89: Inspect portfolio collection flag, schema, and searchable descriptions."""
    data, digest = read_snapshot(source_path, operation="Inspect portfolio")
    with open_pdf_bytes(data) as pdf:
        is_col = isinstance(pdf.Root.get("/Collection"), Dictionary)
    atts = inspect_attachments(source_path)
    return {"sourceSha256": digest, "isPortfolio": is_col, "itemCount": atts["count"], "inventory": atts["attachments"]}


def save_assembly_manifest(manifest: dict[str, Any], output_path: str | Path) -> dict[str, Any]:
    """Milestone 90: Save portable JSON manifest for reconstructing a document assembly."""
    payload = {"schemaVersion": 1, "kind": "ledgerpdf_assembly_manifest", **manifest}
    raw = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
    published = publish_new_bytes(output_path, raw)
    return {"manifestPath": published, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}


def load_assembly_manifest(manifest_path: str | Path) -> dict[str, Any]:
    raw = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if raw.get("kind") != "ledgerpdf_assembly_manifest":
        raise ProductionRefusal("INVALID_MANIFEST", "File is not a LedgerPDF assembly manifest.")
    return raw
