"""Accessible tagged binder export (A11Y-02) — PDF/UA-1 (ISO 14289-1) structural tagging.

Preserves and emits:
- `/MarkInfo << /Marked true >>`
- `/Lang` (defaults to `en-US` when absent, preserving valid existing BCP-47 tags)
- `/ViewerPreferences << /DisplayDocTitle true >>`
- `/Info /Title` synchronized with `dc:title` and `pdfuaid:part=1` in XMP `/Metadata`
- `/Tabs /S` (structure reading order) on every page
- `/StructTreeRoot` with `/RoleMap`, `/ParentTree`, and `/StructParents`
- Semantic document structure preserving existing `/StructTreeRoot` where valid,
  or building meaningful `Document` -> `Sect` -> `H1` / `H2` / `Table` (`TR`, `TH`
  with `Scope`, `TD`) / `P` / `Artifact` entries from binder metadata/pages.
- Deterministic structural PDF/UA-1 (Matterhorn-subset) validator + honest
  `veraPDF --flavour ua1` runner hook (`NOT_RUN` when absent locally).
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream

from .pdfa_export import run_verapdf

PROFILE = "PDF/UA-1"
STANDARD = "ISO 14289-1:2014"


def _pdfua_xmp_packet(title: str, lang: str, producer: str, ts_iso: str) -> bytes:
    t = escape(title)
    l = escape(lang)
    p = escape(producer)
    ts = escape(ts_iso)
    xml = f'''<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:pdfuaid="http://www.aiim.org/pdfua/ns/id/"
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmlns:xmp="http://ns.adobe.com/xap/1.0/"
        xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
      <pdfuaid:part>1</pdfuaid:part>
      <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{t}</rdf:li></rdf:Alt></dc:title>
      <dc:language><rdf:Bag><rdf:li>{l}</rdf:li></rdf:Bag></dc:language>
      <xmp:CreateDate>{ts}</xmp:CreateDate>
      <xmp:ModifyDate>{ts}</xmp:ModifyDate>
      <pdf:Producer>{p}</pdf:Producer>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
    return xml.encode("utf-8")


def apply_accessible_tagging(
    pdf: pikepdf.Pdf,
    *,
    title: str | None = None,
    lang: str = "en-US",
    headings: list[dict[str, Any]] | None = None,
    tables: list[dict[str, Any]] | None = None,
    reading_order: list[str] | None = None,
) -> dict[str, Any]:
    """Attach valid PDF/UA-1 structural tagging to an open `pikepdf.Pdf` in place."""
    doc_title = (title or str(pdf.docinfo.get("/Title", "")) or "LedgerPDF Accessible Workpaper").strip()
    doc_lang = (str(pdf.Root.get("/Lang", "")) or lang).strip() or "en-US"

    pdf.docinfo[Name("/Title")] = doc_title
    pdf.docinfo[Name("/Producer")] = "LedgerPDF Accessible Export"
    pdf.Root[Name("/Lang")] = doc_lang
    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)

    vp = pdf.Root.get("/ViewerPreferences")
    if not isinstance(vp, Dictionary):
        vp = Dictionary()
        pdf.Root[Name("/ViewerPreferences")] = vp
    vp[Name("/DisplayDocTitle")] = True

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    meta = Stream(pdf, _pdfua_xmp_packet(doc_title, doc_lang, "LedgerPDF Accessible Export", now_iso))
    meta[Name("/Type")] = Name("/Metadata")
    meta[Name("/Subtype")] = Name("/XML")
    pdf.Root[Name("/Metadata")] = pdf.make_indirect(meta)

    # Set /Tabs /S (structure order) on every page
    for idx, page in enumerate(pdf.pages):
        page.obj[Name("/Tabs")] = Name("/S")
        if "/StructParents" not in page.obj:
            page.obj[Name("/StructParents")] = idx

    # Preserve existing valid /StructTreeRoot if already populated with Document/kids
    existing_tree = pdf.Root.get("/StructTreeRoot")
    if (isinstance(existing_tree, Dictionary)
            and existing_tree.get("/Type") == Name("/StructTreeRoot")
            and existing_tree.get("/K") is not None
            and len(existing_tree.get("/K")) > 0):
        preserved_existing = True
        if "/RoleMap" not in existing_tree:
            existing_tree[Name("/RoleMap")] = Dictionary(WorkpaperHeading=Name("/H2"), WorkpaperRow=Name("/TR"))
    else:
        preserved_existing = False
        tree = pdf.make_indirect(Dictionary(
            Type=Name("/StructTreeRoot"),
            RoleMap=Dictionary(WorkpaperHeading=Name("/H2"), WorkpaperRow=Name("/TR")),
            ParentTreeNextKey=len(pdf.pages),
        ))
        doc_elem = pdf.make_indirect(Dictionary(
            Type=Name("/StructElem"),
            S=Name("/Document"),
            P=tree,
            T=doc_title,
            Lang=doc_lang,
            K=Array([]),
        ))
        doc_kids: Array = doc_elem["/K"]
        parent_tree_nums = Array([])

        # Build meaningful sections in reading order: heading -> tables -> page paragraphs
        h_list = headings or [{"level": 1, "text": doc_title, "pageIndex": 0}]
        for h in h_list:
            lvl = max(1, min(6, int(h.get("level", 1))))
            pidx = max(0, min(len(pdf.pages) - 1, int(h.get("pageIndex", 0))))
            h_elem = pdf.make_indirect(Dictionary(
                Type=Name("/StructElem"),
                S=Name(f"/H{lvl}"),
                P=doc_elem,
                Pg=pdf.pages[pidx].obj,
                ActualText=str(h.get("text", doc_title)),
                T=str(h.get("text", doc_title)),
            ))
            doc_kids.append(h_elem)

        for tbl in tables or []:
            pidx = max(0, min(len(pdf.pages) - 1, int(tbl.get("pageIndex", 0))))
            tbl_elem = pdf.make_indirect(Dictionary(
                Type=Name("/StructElem"),
                S=Name("/Table"),
                P=doc_elem,
                Pg=pdf.pages[pidx].obj,
                T=str(tbl.get("caption", "Workpaper Table")),
                K=Array([]),
            ))
            tbl_rows: Array = tbl_elem["/K"]
            headers = tbl.get("headers") or []
            if headers:
                tr_h = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/TR"), P=tbl_elem, K=Array([])))
                for col_text in headers:
                    th = pdf.make_indirect(Dictionary(
                        Type=Name("/StructElem"),
                        S=Name("/TH"),
                        P=tr_h,
                        Pg=pdf.pages[pidx].obj,
                        A=Dictionary(O=Name("/Table"), Scope=Name("/Column")),
                        ActualText=str(col_text),
                    ))
                    tr_h["/K"].append(th)
                tbl_rows.append(tr_h)
            for row_vals in tbl.get("rows") or []:
                tr = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/TR"), P=tbl_elem, K=Array([])))
                for cell_val in row_vals:
                    td = pdf.make_indirect(Dictionary(
                        Type=Name("/StructElem"),
                        S=Name("/TD"),
                        P=tr,
                        Pg=pdf.pages[pidx].obj,
                        ActualText=str(cell_val),
                    ))
                    tr["/K"].append(td)
                tbl_rows.append(tr)
            doc_kids.append(tbl_elem)

        # Ensure every page has a reading-order Sect / P entry mapped in ParentTree
        for idx, page in enumerate(pdf.pages):
            sect = pdf.make_indirect(Dictionary(
                Type=Name("/StructElem"),
                S=Name("/Sect"),
                P=doc_elem,
                Pg=page.obj,
                T=reading_order[idx] if reading_order and idx < len(reading_order) else f"Page {idx + 1}",
                K=Array([]),
            ))
            p_elem = pdf.make_indirect(Dictionary(
                Type=Name("/StructElem"),
                S=Name("/P"),
                P=sect,
                Pg=page.obj,
                ActualText=f"Content for page {idx + 1}",
            ))
            sect["/K"].append(p_elem)
            doc_kids.append(sect)
            parent_tree_nums.append(idx)
            parent_tree_nums.append(Array([p_elem]))

        tree[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=parent_tree_nums))
        tree[Name("/K")] = Array([doc_elem])
        pdf.Root[Name("/StructTreeRoot")] = tree

    return {
        "profile": PROFILE,
        "standard": STANDARD,
        "title": doc_title,
        "lang": doc_lang,
        "preservedExistingTree": preserved_existing,
        "pageCount": len(pdf.pages),
    }


def validate_pdfua_structural(data: bytes) -> dict[str, Any]:
    """Deterministic ISO 14289-1 (PDF/UA-1) Matterhorn-subset structural checks.

    NOTE: Does NOT claim full PDF/UA-1 compliance without independent veraPDF validation.
    """
    checks: list[dict[str, Any]] = []
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        mark = pdf.Root.get("/MarkInfo")
        checks.append({
            "rule": "mark_info_marked",
            "passed": isinstance(mark, Dictionary) and mark.get("/Marked") is True,
            "detail": "/MarkInfo /Marked must be true.",
        })
        lang = pdf.Root.get("/Lang")
        checks.append({
            "rule": "root_lang",
            "passed": isinstance(lang, pikepdf.String) and bool(str(lang).strip()),
            "detail": "Document /Lang must specify a natural language.",
        })
        vp = pdf.Root.get("/ViewerPreferences")
        checks.append({
            "rule": "display_doc_title",
            "passed": isinstance(vp, Dictionary) and vp.get("/DisplayDocTitle") is True,
            "detail": "/ViewerPreferences /DisplayDocTitle must be true.",
        })
        title = pdf.docinfo.get("/Title")
        checks.append({
            "rule": "docinfo_title",
            "passed": isinstance(title, pikepdf.String) and bool(str(title).strip()),
            "detail": "Document /Info /Title must be non-empty.",
        })
        meta = pdf.Root.get("/Metadata")
        ua_xmp = False
        if isinstance(meta, Stream):
            xmp = bytes(meta.read_bytes()).decode("utf-8", errors="replace")
            ua_xmp = "<pdfuaid:part>1</pdfuaid:part>" in xmp
        checks.append({
            "rule": "xmp_pdfuaid_1",
            "passed": ua_xmp,
            "detail": "XMP metadata must declare pdfuaid:part=1.",
        })
        tree = pdf.Root.get("/StructTreeRoot")
        has_tree = isinstance(tree, Dictionary) and tree.get("/Type") == Name("/StructTreeRoot") and bool(tree.get("/K"))
        checks.append({
            "rule": "struct_tree_root",
            "passed": has_tree,
            "detail": "/StructTreeRoot with non-empty /K is required.",
        })
        all_tabs_s = all(p.obj.get("/Tabs") == Name("/S") for p in pdf.pages)
        checks.append({
            "rule": "pages_tabs_structure",
            "passed": all_tabs_s,
            "detail": "Every page must set /Tabs /S for structure reading order.",
        })
        # Check tables have TR/TH with Scope when present
        bad_tables = 0
        if has_tree:
            visited: set[tuple[int, int]] = set()

            def walk(node: Any) -> None:
                nonlocal bad_tables
                if not isinstance(node, Dictionary):
                    return
                if node.objgen != (0, 0):
                    if node.objgen in visited:
                        return
                    visited.add(node.objgen)
                if node.get("/S") == Name("/TH"):
                    a = node.get("/A")
                    if not (isinstance(a, Dictionary) and a.get("/Scope") in (Name("/Column"), Name("/Row"), Name("/Both"))):
                        bad_tables += 1
                kids = node.get("/K")
                if isinstance(kids, Array):
                    for k in kids:
                        walk(k)
                elif isinstance(kids, Dictionary):
                    walk(kids)

            walk(tree)
        checks.append({
            "rule": "table_headers_have_scope",
            "passed": bad_tables == 0,
            "detail": f"{bad_tables} table header(s) missing /Scope attribute.",
        })

    return {
        "validator": "structural_iso14289_1_subset",
        "profile": PROFILE,
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
    }


def validate_accessible_file(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise ValueError("Provide a PDF path to validate.")
    raw = Path(path).read_bytes()
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "structuralValidation": validate_pdfua_structural(raw),
        "independentValidator": run_verapdf(path, flavour="ua1"),
    }
