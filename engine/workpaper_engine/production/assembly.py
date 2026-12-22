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

from .common import (
    ProductionRefusal,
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
    """Extract nested bookmarks remapped to assembled 0-based page indices + broken-destination report."""
    src_pages = {p.obj.objgen: i for i, p in enumerate(src_pdf.pages)}
    broken: list[dict[str, Any]] = []

    def _walk(items: list[Any], depth: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for it in items:
            dest = it.destination
            local_idx = None
            if isinstance(dest, Array) and len(dest) > 0:
                try:
                    local_idx = src_pages.get(dest[0].objgen)
                except Exception:
                    local_idx = None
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

    def _add_group(nodes: list[dict[str, Any]], depth: int) -> int:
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
                grp_outline = {"title": grp_title, "targetPageIndex": start_pg - 1, "depth": depth, "children": []}
                outline_nodes.append(grp_outline)
                generated_bookmark_count += 1
                child_docs = _add_group(list(node.get("items") or []), depth + 1)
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
                outline_nodes.append({"title": div_title, "targetPageIndex": start_pg - 1, "depth": depth, "children": []})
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
                    start_pg = len(out_pdf.pages) + 1
                    idx_map: dict[int, int] = {}
                    placed_indices: list[int] = []
                    for local_i in chosen:
                        out_idx = len(out_pdf.pages)
                        idx_map[local_i] = out_idx
                        placed_indices.append(out_idx)
                        out_pdf.pages.append(spdf.pages[local_i])
                    src_bms, src_broken = _collect_source_bookmarks(spdf, idx_map)
                    for b in src_broken:
                        broken_destinations.append({"document": disp_name, **b})
                    toc_entries.append({
                        "title": doc_label, "targetPage": start_pg, "depth": depth,
                        "isGroup": False, "pageLabel": str(start_pg),
                    })
                    outline_nodes.append({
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

    _add_group(items, 0)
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
    """Milestone 83: Automatically regenerate clickable TOC from document bookmarks."""
    data, digest = read_snapshot(source_path, expected_sha256=expected_sha256, operation="Regenerate TOC")
    with open_pdf_bytes(data) as pdf:
        refuse_if_signed(pdf, "TOC regeneration")
        old_toc_info = pdf.Root.get("/LPAssemblyTOC")
        old_toc_pages = int(old_toc_info.get("/Pages", 0)) if isinstance(old_toc_info, Dictionary) else 0
        page_to_idx = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
        entries: list[dict[str, Any]] = []
        with pdf.open_outline() as ol:
            def _walk(its: list[Any], depth: int) -> None:
                for it in its:
                    if str(it.title) == toc_heading:
                        continue
                    dest = it.destination
                    if isinstance(dest, Array) and len(dest) > 0:
                        idx = page_to_idx.get(dest[0].objgen)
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
        pdf.Root[Name("/LPAssemblyTOC")] = Dictionary(Pages=new_toc_count, Heading=pikepdf.String(toc_heading))
        out_bytes = save_pdf_bytes(pdf)
    pub = publish_output_pdf(output_path, out_bytes, expected_source_path=source_path, expected_source_sha256=digest)
    return {
        "sourceSha256": digest,
        "tocPages": new_toc_count,
        "entries": len(entries),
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

        for raw_name, target in planned_writes:
            fbytes = pdf.attachments[raw_name].get_file().read_bytes()
            published = publish_new_bytes(target, fbytes)
            extracted.append({"name": Path(published).name, "path": published, "bytes": len(fbytes), "sha256": sha256(fbytes).hexdigest()})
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
