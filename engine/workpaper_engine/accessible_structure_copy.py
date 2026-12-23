"""Rebuild page-local text structure when assembling a new accessible binder.

Page occurrences follow the requested binder order. Within each occurrence we
retain the source's /K order, even when it differs from paint order. No source
structure object is copied into the output. Blank and artifact-only separator
pages stay as they are, with no structure parent key. Cross-page semantic elements,
structure-linked annotations, object/stream content items and alternate text
are outside this subset because projecting them can change what readers say.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re

import pikepdf
from pikepdf import Array, Dictionary, Name, String

from .accessible_export import (
    AccessibleExportRefusal,
    _is_int,
    _OTHER_PAINT_OPS,
    _PATH_PAINT_OPS,
    _STANDARD_PDF17_STRUCT_TYPES,
    _TEXT_SHOW_OPS,
    _inherited,
)

Objgen = tuple[int, int]
_GROUP_ROLES = {"/Document", "/Part", "/Art", "/Sect", "/Div"}
_NON_TEXT_ROLES = {
    "/Private", "/NonStruct", "/Link", "/Annot", "/Figure", "/Formula", "/Form",
}
_ELEMENT_KEYS = {"/Type", "/S", "/P", "/Pg", "/K", "/Lang", "/A", "/T"}
_PAGE_KEYS = {
    "/Type", "/Parent", "/MediaBox", "/CropBox", "/BleedBox", "/TrimBox",
    "/ArtBox", "/Rotate", "/UserUnit", "/Resources", "/Contents", "/StructParents",
    "/Tabs", "/Trans",
}


@dataclass
class Element:
    role: str
    language: str | None
    table_attributes: dict[str, str | int]
    kids: list[Element | int]


def _refuse(reason: str) -> None:
    raise AccessibleExportRefusal(
        "UNSUPPORTED_SOURCE_STRUCTURE",
        f"Cannot preserve the selected PDF text tags: {reason} No output was written.",
    )


def _language(value, *, allow_unknown: bool = False) -> str | None:
    if value is None:
        return None
    if isinstance(value, String):
        language = str(value)
        # The native editor uses an explicit empty PDF string for unknown.
        if (allow_unknown and language == "") or re.fullmatch(
            r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8}){0,12}", language
        ):
            return language
    _refuse("a structure language is invalid or unsupported.")


def _identity(obj) -> Objgen:
    return obj.objgen if isinstance(obj, Dictionary) else (0, 0)


def _items(value) -> list:
    if isinstance(value, Array):
        return list(value)
    return [] if value is None else [value]


def _parent_tree(node, seen: set[Objgen], depth: int = 0) -> dict:
    if not isinstance(node, Dictionary) or depth > 128:
        _refuse("the source ParentTree is invalid.")
    identity = _identity(node)
    if identity != (0, 0):
        if identity in seen:
            _refuse("the source ParentTree repeats a node.")
        seen.add(identity)
    result = {}
    nums = node.get("/Nums")
    kids = node.get("/Kids")
    if nums is not None and kids is None and isinstance(nums, Array) and len(nums) % 2 == 0:
        for index in range(0, len(nums), 2):
            key = nums[index]
            if not _is_int(key) or key < 0 or key in result:
                _refuse("the source ParentTree has invalid or duplicate keys.")
            result[key] = nums[index + 1]
    elif kids is not None and nums is None and isinstance(kids, Array):
        for child in kids:
            children = _parent_tree(child, seen, depth + 1)
            if result.keys() & children.keys():
                _refuse("the source ParentTree has duplicate keys.")
            result.update(children)
    else:
        _refuse("the source ParentTree is not a supported number tree.")
    return result


def _scan_page_content(page: pikepdf.Page) -> tuple[list[int], set[int]]:
    """Return a page's MCIDs in stream order and the subset that paint text.

    Blank pages and pages whose only marked content is a plain Artifact scan
    cleanly with no MCIDs. Any unmarked paint, nested or non-MCID marked
    content, XObject, or property list refuses, so nothing hidden can pass as
    a separator. The same scan runs on source pages and on assembled output.
    """
    resources = _inherited(page.obj, "/Resources")
    if isinstance(resources, Dictionary) and any(k in resources for k in ("/Properties", "/XObject")):
        _refuse("a tagged page has named marked-content properties or external content objects.")
    contents = page.obj.get("/Contents")
    for stream in _items(contents):
        if not isinstance(stream, pikepdf.Stream) or set(stream.keys()) - {"/Length", "/Filter", "/DecodeParms"}:
            _refuse("a tagged content stream has unsupported properties.")

    mcids: list[int] = []
    seen: set[int] = set()
    text_mcids: set[int] = set()
    marked: int | str | None = None
    if not _items(contents):
        instructions = []
    else:
        try:
            instructions = pikepdf.parse_content_stream(page)
        except (ValueError, RuntimeError, pikepdf.PdfError):
            _refuse("a tagged page's content stream cannot be parsed.")
    for instruction in instructions:
        if not isinstance(instruction, pikepdf.ContentStreamInstruction):
            _refuse("inline images in tagged pages are unsupported.")
        operands, operator = instruction
        op = str(operator)
        if op in {"BMC", "BDC"}:
            if marked is not None:
                _refuse("nested source marked content is unsupported.")
            if op == "BMC" and len(operands) == 1 and operands[0] == Name.Artifact:
                marked = "artifact"
                continue
            if (op != "BDC" or len(operands) != 2 or not isinstance(operands[0], Name)
                    or operands[0] == Name.Artifact or not isinstance(operands[1], Dictionary)):
                _refuse("marked content may carry only a direct page MCID with optional language, or a plain Artifact.")
            properties = operands[1]
            if "/MCID" not in properties or set(properties.keys()) - {"/MCID", "/Lang"}:
                _refuse("marked content may carry only a direct page MCID with optional language, or a plain Artifact.")
            _language(properties.get("/Lang"), allow_unknown=True)
            mcid = properties["/MCID"]
            if not _is_int(mcid) or mcid < 0 or mcid in seen:
                _refuse("a tagged page has an invalid or repeated MCID.")
            marked = mcid
            seen.add(mcid)
            mcids.append(mcid)
        elif op == "EMC":
            if marked is None:
                _refuse("marked content is unbalanced.")
            marked = None
        elif op in _TEXT_SHOW_OPS:
            if marked is None:
                _refuse("a tagged page contains unassociated text.")
            if isinstance(marked, int):
                text_mcids.add(marked)
        elif op in _OTHER_PAINT_OPS or op in {"MP", "DP"}:
            _refuse("only page-level marked text and plain artifacts are supported.")
        elif op in _PATH_PAINT_OPS and marked != "artifact":
            _refuse("non-artifact vector content is unsupported in a tagged text page.")
    if marked is not None:
        _refuse("marked content is unbalanced.")
    if seen != text_mcids:
        _refuse("every preserved MCID must identify a real text operation.")
    return mcids, text_mcids


def _source_page_mcids(page: pikepdf.Page) -> set[int]:
    if set(page.obj.keys()) - _PAGE_KEYS or page.obj.get("/Trans"):
        _refuse("a tagged page contains annotations, private metadata or unsupported page entries.")
    return set(_scan_page_content(page)[0])


def _role(node, role_map) -> str:
    role = node.get("/S")
    if not isinstance(role, Name):
        _refuse("a selected structure element has no valid role.")
    if str(role)[1:] in _STANDARD_PDF17_STRUCT_TYPES:
        if role in role_map:
            _refuse("the source redefines a standard structure role.")
    else:
        role = role_map.get(role)
    if (not isinstance(role, Name) or str(role)[1:] not in _STANDARD_PDF17_STRUCT_TYPES
            or str(role) in _NON_TEXT_ROLES):
        _refuse("a selected structure role does not map directly to a supported text role.")
    return str(role)


def _table_attributes(node, role: str) -> dict[str, str | int]:
    attributes = node.get("/A")
    if attributes is None:
        return {}
    if (role not in {"/TH", "/TD"} or not isinstance(attributes, Dictionary)
            or attributes.get("/O") != Name.Table
            or set(attributes.keys()) - {"/O", "/Scope", "/RowSpan", "/ColSpan"}):
        _refuse("a selected tag has unsupported attributes or header references.")
    safe = {"/O": "/Table"}
    if "/Scope" in attributes:
        scope = attributes["/Scope"]
        if scope not in (Name.Row, Name.Column, Name.Both):
            _refuse("a table cell has invalid header scope.")
        safe["/Scope"] = str(scope)
    for key in ("/RowSpan", "/ColSpan"):
        if key in attributes:
            value = attributes[key]
            if not _is_int(value) or value < 1:
                _refuse("a table cell has an invalid span.")
            safe[key] = value
    return safe


def _project_source(pdf: pikepdf.Pdf, pages: dict[Objgen, pikepdf.Page]) -> dict[Objgen, list[Element]]:
    root = pdf.Root.get("/StructTreeRoot")
    if _identity(root) == (0, 0) or root.get("/Type") != Name.StructTreeRoot:
        _refuse("a selected page has no valid source structure root.")
    role_map = root.get("/RoleMap", Dictionary())
    if not isinstance(role_map, Dictionary):
        _refuse("the source RoleMap is invalid.")
    parent_tree = _parent_tree(root.get("/ParentTree"), set())
    original_pages = {p.obj.objgen for p in pdf.pages}
    seen_elements: set[Objgen] = set()
    owners: dict[Objgen, dict[int, Objgen]] = {page: {} for page in pages}

    def project(node, parent, inherited_page, depth):
        if (not isinstance(node, Dictionary) or _identity(node) == (0, 0)
                or node.objgen in seen_elements or depth > 128):
            _refuse("structure elements are invalid, recursive or shared.")
        seen_elements.add(node.objgen)
        current_page = page_reference(node, inherited_page)
        by_page = defaultdict(list)
        used_pages = set()
        for item in _items(node.get("/K")):
            item_page = current_page
            if isinstance(item, Dictionary) and item.get("/Type") == Name.OBJR:
                item_page = page_reference(item, current_page)
                if item_page is None or item_page in pages:
                    _refuse("object/annotation structure references are unsupported.")
                used_pages.add(item_page)
                continue
            if isinstance(item, Dictionary) and item.get("/Type") != Name.MCR:
                child, child_pages = project(item, node, current_page, depth + 1)
                used_pages.update(child_pages)
                for page, branch in child.items():
                    by_page[page].append(branch)
                continue
            mcid = item
            if isinstance(item, Dictionary):
                item_page = page_reference(item, current_page)
                mcid = item.get("/MCID")
            if item_page is None:
                _refuse("a marked-content reference has no source page.")
            used_pages.add(item_page)
            if item_page not in pages:
                continue
            if isinstance(item, Dictionary) and set(item.keys()) - {"/Type", "/Pg", "/MCID"}:
                _refuse("a marked-content reference points outside the selected page stream.")
            if not _is_int(mcid) or mcid < 0 or mcid in owners[item_page]:
                _refuse("a selected structure element has an invalid or repeated MCID.")
            owners[item_page][mcid] = node.objgen
            by_page[item_page].append(mcid)

        if not by_page:
            return {}, used_pages
        if (node.get("/Type", Name.StructElem) != Name.StructElem
                or _identity(node.get("/P")) != parent.objgen
                or set(node.keys()) - _ELEMENT_KEYS):
            _refuse("a selected element has unsupported properties or an inconsistent parent.")
        role = _role(node, role_map)
        if len(used_pages) > 1 and role not in _GROUP_ROLES:
            _refuse("a semantic element spans multiple source pages.")
        if role == "/Document" and parent.objgen != root.objgen:
            _refuse("nested source Document elements are unsupported.")
        attributes = _table_attributes(node, role)
        lang = _language(node.get("/Lang"))
        return {
            page: Element(role, lang, attributes, kids) for page, kids in by_page.items()
        }, used_pages

    def page_reference(node, inherited_page):
        if "/Pg" not in node:
            return inherited_page
        page = _identity(node.get("/Pg"))
        if page not in original_pages:
            _refuse("a structure item refers to a missing source page.")
        return page

    source_lang = _language(pdf.Root.get("/Lang"))
    result = {page: [] for page in pages}
    for top in _items(root.get("/K")):
        projected, _ = project(top, root, None, 0)
        for page, branch in projected.items():
            branch.language = branch.language or source_lang
            # The binder supplies one Document root. Reuse it for source
            # Document containers so re-exporting never adds another wrapper.
            if branch.role == "/Document" and all(isinstance(kid, Element) for kid in branch.kids):
                for kid in branch.kids:
                    kid.language = kid.language or branch.language
                    result[page].append(kid)
            else:
                result[page].append(branch)

    page_parent_usage: dict[int, int] = defaultdict(int)
    for page in pdf.pages:
        key = page.obj.get("/StructParents")
        if _is_int(key):
            page_parent_usage[key] += 1
    for index, page in pages.items():
        text_mcids = _source_page_mcids(page)
        key = page.obj.get("/StructParents")
        usable_key = _is_int(key) and key >= 0 and page_parent_usage[key] == 1
        if text_mcids != owners[index].keys():
            _refuse("selected text, structure and page parents do not agree.")
        if not text_mcids:
            # A blank or artifact-only separator owns nothing. It may omit a
            # parent key, or carry one that maps to no owners; anything else
            # is a stale or shared key and cannot be carried safely.
            if key is not None:
                entry = parent_tree.get(key) if usable_key else None
                if not usable_key or not (
                    entry is None
                    or (isinstance(entry, Array) and all(owner is None for owner in entry))
                ):
                    _refuse("a separator page carries invalid or stale structure parents.")
            continue
        entry = parent_tree.get(key) if usable_key else None
        if not isinstance(entry, Array):
            _refuse("selected text, structure and page parents do not agree.")
        mapped = {i: _identity(owner) for i, owner in enumerate(entry) if owner is not None}
        if mapped != owners[index]:
            _refuse("a selected page's ParentTree does not point to the actual MCID owners.")
    return result


def prepare_source_structure(sources: dict[str, pikepdf.Pdf], entries: list[dict]) -> list[list[Element]] | None:
    """Extract source-owned facts before importing pages; retain no PDF object references."""
    by_source: dict[str, dict[Objgen, pikepdf.Page]] = defaultdict(dict)
    occurrences = []
    tagged = []
    for entry in entries:
        key = entry["source"]
        pdf = sources[key]
        page = pdf.pages[entry["index"]]
        page_id = page.obj.objgen
        occurrences.append((key, page_id))
        by_source[key][page_id] = page
        tagged.append("/StructTreeRoot" in pdf.Root or "/StructParents" in page.obj)
    if not any(tagged):
        return None
    if not all(tagged):
        _refuse("tagged and untagged source pages cannot yet be combined in one accessible export.")
    projected = {key: _project_source(sources[key], pages) for key, pages in by_source.items()}
    result = [projected[key][page] for key, page in occurrences]
    if not any(result):
        # Separators are allowed alongside tagged text, never in place of it.
        _refuse("the selection has no tagged text page to preserve.")
    return result


def _element_mcids(elements: list[Element]) -> list[int]:
    found: list[int] = []
    for element in elements:
        for item in element.kids:
            if isinstance(item, int):
                found.append(item)
            else:
                found.extend(_element_mcids([item]))
    return found


def install_source_structure(out: pikepdf.Pdf, occurrences: list[list[Element]]) -> None:
    """Build new page dependencies and one MCID parent array per imported occurrence.

    Pages with no MCIDs (blank or artifact-only separators) receive no
    StructParents key and no ParentTree entry. Nothing is written to `out`
    until the assembled content and every owner have been rechecked.
    """
    if len(out.pages) != len(occurrences) or any(page.obj.get("/Annots") for page in out.pages):
        _refuse("the output contains added pages or annotations without source structure associations.")

    # Recheck what was actually assembled, not what was planned. Any change to
    # the marked content (new marks, lost text, unmarked paint) fails closed.
    expected: list[list[int]] = []
    for page, elements in zip(out.pages, occurrences, strict=True):
        planned = _element_mcids(elements)
        found, text = _scan_page_content(page)
        if len(planned) != len(set(planned)) or set(found) != set(planned) or text != set(found):
            _refuse("the assembled output's marked content no longer matches the preserved tags.")
        expected.append(planned)

    root = out.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    document = out.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root, K=Array()))
    numbers = Array()
    keys: dict[int, int | None] = {}

    def build_element(element, parent, page, owners):
        role = Name.Part if element.role == "/Document" else Name(element.role)
        result = out.make_indirect(Dictionary(Type=Name.StructElem, S=role, P=parent, Pg=page.obj))
        if element.language is not None:
            result.Lang = String(element.language)
        if element.table_attributes:
            result.A = Dictionary({
                key: Name(value) if isinstance(value, str) else value
                for key, value in element.table_attributes.items()
            })
        kids = Array()
        for item in element.kids:
            if isinstance(item, int):
                if item in owners:
                    _refuse("an MCID has more than one structure owner.")
                owners[item] = result
                kids.append(item)
            else:
                kids.append(build_element(item, result, page, owners))
        result.K = kids[0] if len(kids) == 1 else kids
        return result

    for index, (page, elements) in enumerate(zip(out.pages, occurrences, strict=True)):
        owners = {}
        for element in elements:
            document.K.append(build_element(element, document, page, owners))
        if set(owners) != set(expected[index]):
            _refuse("the structure owners do not cover exactly the page's marked content.")
        if owners:
            keys[index] = index
            numbers.append(index)
            numbers.append(Array([owners.get(i) for i in range(max(owners) + 1)]))
        else:
            keys[index] = None
    if not numbers:
        _refuse("the selection has no tagged text page to preserve.")

    # Commit. A separator never keeps a source key that would dangle here.
    for index, page in enumerate(out.pages):
        if keys[index] is None:
            if "/StructParents" in page.obj:
                del page.obj.StructParents
        else:
            page.obj.StructParents = keys[index]
    root.K = document
    root.ParentTree = out.make_indirect(Dictionary(Nums=numbers))
    root.ParentTreeNextKey = len(occurrences)
    out.Root.StructTreeRoot = root
