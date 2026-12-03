"""Conservative whole-page sections from an ordinary PDF's raw outline tree.

This is discovery only. It never changes the existing manual page selection or
navigation writer. One ambiguous boundary or descendant hides the entire
automatic list, rather than offering a plausible but incomplete section.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import unicodedata
from types import SimpleNamespace

import pikepdf
from pikepdf import Array, Dictionary, Name, String

from .extract_navigation import MAX_BOOKMARKS, MAX_DEPTH, MAX_TEXT, _outline_dest


class _Ambiguous(ValueError):
    pass


@dataclass(frozen=True)
class _Node:
    title: str
    page: int
    mode: str
    children: tuple["_Node", ...]


def _identity(value) -> tuple[int, int]:
    if not isinstance(value, Dictionary):
        raise _Ambiguous("A bookmark pointer is not a dictionary.")
    key = value.objgen
    if (not isinstance(key, tuple) or len(key) != 2 or
            type(key[0]) is not int or key[0] <= 0 or type(key[1]) is not int):
        raise _Ambiguous("A bookmark has no stable indirect identity.")
    return key


def _title(value) -> str:
    if not isinstance(value, String):
        raise _Ambiguous("A bookmark has no literal title.")
    title = str(value)
    if (not title.strip() or len(title) > MAX_TEXT or
            any(unicodedata.category(char).startswith("C") for char in title)):
        raise _Ambiguous("A bookmark title is empty, overlong or unsafe.")
    return title


def _style(node) -> None:
    color = node.get(Name("/C"))
    if color is not None:
        if not isinstance(color, Array) or len(color) != 3:
            raise _Ambiguous("An outline style is not supported by extraction.")
        for part in color:
            if isinstance(part, bool) or not isinstance(part, (int, Decimal)):
                raise _Ambiguous("An outline style is not supported by extraction.")
            try:
                number = Decimal(str(part))
                if not number.is_finite() or not 0 <= number <= 1:
                    raise _Ambiguous("An outline style is not supported by extraction.")
            except InvalidOperation as exc:
                raise _Ambiguous("An outline style is not supported by extraction.") from exc
    flags = node.get(Name("/F"), 0)
    if type(flags) is not int or not 0 <= flags <= 3:
        raise _Ambiguous("An outline style is not supported by extraction.")
    count = node.get(Name("/Count"), 0)
    if type(count) is not int or abs(count) > MAX_BOOKMARKS:
        raise _Ambiguous("An outline count exceeds the bounded reader.")


def _read(pdf: pikepdf.Pdf) -> tuple[_Node, ...]:
    root = pdf.Root.get(Name("/Outlines"))
    if root is None:
        return ()
    if not isinstance(root, Dictionary) or set(root) - {"/Type", "/First", "/Last", "/Count"}:
        raise _Ambiguous("The outline root is unsupported.")
    if Name("/Type") in root and root[Name("/Type")] != Name("/Outlines"):
        raise _Ambiguous("The outline root has an unknown type.")
    _style(root)
    first, last = root.get(Name("/First")), root.get(Name("/Last"))
    if first is None and last is None:
        if root.get(Name("/Count"), 0) != 0:
            raise _Ambiguous("The outline root reports missing entries.")
        return ()
    if first is None or last is None:
        raise _Ambiguous("The outline root has an incomplete sibling chain.")
    source_pages = {page.obj.objgen: index for index, page in enumerate(pdf.pages)}
    if len(source_pages) != len(pdf.pages):
        raise _Ambiguous("The source reuses a page object.")
    selected = {index: index for index in range(len(pdf.pages))}
    seen: set[tuple[int, int]] = set()

    def siblings(start, end, parent, depth: int) -> tuple[_Node, ...]:
        if depth >= MAX_DEPTH:
            raise _Ambiguous("The outline tree is too deep.")
        expected_end = _identity(end)
        parent_id = _identity(parent)
        output = []
        node = start
        previous = None
        while node is not None:
            key = _identity(node)
            if key in seen or len(seen) >= MAX_BOOKMARKS:
                raise _Ambiguous("The outline cycles or exceeds the node limit.")
            seen.add(key)
            if _identity(node.get(Name("/Parent"))) != parent_id:
                raise _Ambiguous("A bookmark has a displaced parent.")
            before = node.get(Name("/Prev"))
            if (before is not None) != (previous is not None) or \
                    (previous is not None and _identity(before) != previous):
                raise _Ambiguous("A bookmark has an inconsistent previous pointer.")
            title = _title(node.get(Name("/Title")))
            _style(node)
            try:
                destination = _outline_dest(SimpleNamespace(obj=node), source_pages, selected,
                                            require_page_reference=True)
            except ValueError as exc:
                raise _Ambiguous("An outline destination cannot be verified.") from exc
            if destination is None:
                raise _Ambiguous("An outline destination is missing.")
            child_first, child_last = node.get(Name("/First")), node.get(Name("/Last"))
            if (child_first is None) != (child_last is None):
                raise _Ambiguous("A bookmark has an incomplete child chain.")
            children = siblings(child_first, child_last, node, depth + 1) if child_first is not None else ()
            output.append(_Node(title, destination.page, destination.mode, children))
            following = node.get(Name("/Next"))
            if key == expected_end:
                if following is not None:
                    raise _Ambiguous("The declared last bookmark has a successor.")
                return tuple(output)
            if following is None:
                raise _Ambiguous("The outline ended before its declared last bookmark.")
            previous, node = key, following
        raise _Ambiguous("The outline ended without a last bookmark.")

    return siblings(first, last, root, 0)


def bookmark_sections(pdf: pikepdf.Pdf, source_sha256: str) -> dict:
    """Return status and a complete source-bound list, or no automatic range."""
    try:
        nodes = _read(pdf)
        if not nodes:
            return {"bookmark_sections_status": "none"}
        starts = [node.page for node in nodes]
        if any(node.mode not in ("/Fit", "/FitB") for node in nodes):
            raise _Ambiguous("A top-level bookmark begins inside a page.")
        if any(first >= second for first, second in zip(starts, starts[1:])):
            raise _Ambiguous("Top-level section starts overlap or move backward.")
        rows = []
        for index, node in enumerate(nodes):
            first_page = node.page + 1
            last_page = starts[index + 1] if index + 1 < len(starts) else len(pdf.pages)
            if not 1 <= first_page <= last_page <= len(pdf.pages):
                raise _Ambiguous("A section has no complete physical page range.")

            def descendants(children: tuple[_Node, ...]) -> None:
                for child in children:
                    if not first_page <= child.page + 1 <= last_page:
                        raise _Ambiguous("A nested bookmark falls outside its top-level section.")
                    descendants(child.children)

            descendants(node.children)
            ordinal = index + 1  # raw top-level ordinal; no inconvenient entry was skipped
            identity = sha256(json.dumps(["extract-bookmark-section-v1", source_sha256,
                ordinal, first_page, last_page], separators=(",", ":")).encode()).hexdigest()
            rows.append({"section_id": identity, "ordinal": ordinal,
                         "title": node.title, "first_page": first_page, "last_page": last_page})
        return {"bookmark_sections_status": "available", "bookmark_sections": rows}
    except (_Ambiguous, pikepdf.PdfError, pikepdf.DeletedObjectError, ValueError, IndexError,
            TypeError, KeyError, AttributeError, OverflowError, RuntimeError):
        return {"bookmark_sections_status": "ambiguous"}
