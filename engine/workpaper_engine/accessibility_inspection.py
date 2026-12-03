"""Bounded, read-only probes of PDF accessibility metadata and extractable text.

These states report only static evidence. They do not validate tag semantics,
reading order, visible text, or the accessibility of a document.
"""

from __future__ import annotations

from io import BytesIO
import re
import unicodedata

import pikepdf
from pikepdf import Name

from .inspection_guard import MAX_PEAK_RSS_BYTES, _check_peak_memory, _memory_guard
from .pdf_snapshot import read_pdf_snapshot


MAX_PAGES = 10_000
MAX_TEXT_CHARS = 8192
MAX_IMMEDIATE_KIDS = 1000
SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")


class AccessibilitySourceChanged(ValueError):
    """Known, safe source-currency refusal for the scalar CLI boundary."""


def _read_snapshot(path: str) -> tuple[bytes, str]:
    try:
        return read_pdf_snapshot(path, operation="Accessibility inspection")
    except ValueError as exc:
        if str(exc) == "The PDF changed while it was being read. Select it again.":
            raise AccessibilitySourceChanged(str(exc)) from None
        raise


def _index(value: object, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}.")
    return value


def _sha(value: object) -> str:
    if not isinstance(value, str) or SHA256.fullmatch(value) is None:
        raise ValueError("source_sha256 must be a 64-character SHA-256 hex digest.")
    return value.lower()


def _string_state(value: object, *, missing: bool = False) -> str:
    if missing:
        return "absent"
    if not isinstance(value, pikepdf.String):
        return "unknown"
    try:
        # A malformed PDFDocEncoding/UTF-16 string must not count as metadata.
        text = str(value)
        if len(text) > 4096 or "\ufffd" in text or "\x00" in text:
            return "unknown"
        return "present" if text.strip() else "absent"
    except (UnicodeError, ValueError):
        return "unknown"


def _title_state(pdf: pikepdf.Pdf) -> str:
    key = Name("/Info")
    if key not in pdf.trailer:
        return "absent"
    info = pdf.trailer.get(key)
    if not isinstance(info, pikepdf.Dictionary):
        return "unknown"
    key = Name("/Title")
    return _string_state(info.get(key), missing=key not in info)


def _language_state(root: pikepdf.Object) -> str:
    key = Name("/Lang")
    return _string_state(root.get(key), missing=key not in root)


def _marked_state(root: pikepdf.Object) -> str:
    key = Name("/MarkInfo")
    if key not in root:
        return "absent"
    info = root.get(key)
    if not isinstance(info, pikepdf.Dictionary):
        return "unknown"
    marked_key = Name("/Marked")
    if marked_key not in info:
        return "absent"
    value = info.get(marked_key)
    return "marked" if value is True else "unmarked" if value is False else "unknown"


def _structure_tree_state(root: pikepdf.Object) -> str:
    key = Name("/StructTreeRoot")
    if key not in root:
        return "absent"
    tree = root.get(key)
    if not isinstance(tree, pikepdf.Dictionary) or tree.get(Name("/Type")) != Name("/StructTreeRoot"):
        return "unknown"
    tree_id = tree.objgen
    if tree_id == (0, 0):
        return "unknown"  # A structure tree root is an indirect PDF object.
    kid_key = Name("/K")
    if kid_key not in tree:
        return "empty"
    kids = tree.get(kid_key)
    if isinstance(kids, pikepdf.Array) and len(kids) == 0:
        return "empty"
    items = kids if isinstance(kids, pikepdf.Array) else [kids]
    if len(items) > MAX_IMMEDIATE_KIDS:
        return "unknown"
    for child in items:
        if not isinstance(child, pikepdf.Dictionary):
            return "unknown"
        if ((Name("/Type") in child and child.get(Name("/Type")) != Name("/StructElem")) or
                not isinstance(child.get(Name("/S")), pikepdf.Name)):
            return "unknown"
        parent = child.get(Name("/P"))
        if not isinstance(parent, pikepdf.Dictionary) or parent.objgen != tree_id:
            return "unknown"
    return "present"


def _text_state(doc, index: int) -> str:
    import pypdfium2 as pdfium
    page = None
    text_page = None
    try:
        page = doc[index]
        text_page = page.get_textpage()
        count = text_page.count_chars()
        if count < 0:
            return "unknown"
        sample = text_page.get_text_range(0, min(count, MAX_TEXT_CHARS))
        uncertain = False
        for char in sample:
            category = unicodedata.category(char)
            if char == "\ufffd" or category in ("Co", "Cs", "Cn", "Cf"):
                uncertain = True  # Replacement, private, surrogate, unassigned, or format-only.
            elif not char.isspace() and category != "Cc" and category[0] != "Z":
                return "present"
        # PDFium can omit unsupported characters from a range; an incomplete
        # range is not evidence that the full page lacks extractable text.
        return "unknown" if count > MAX_TEXT_CHARS or len(sample) < count or uncertain else "none"
    except (pdfium.PdfiumError, RuntimeError, ValueError, UnicodeError):
        # A bad page is unknown; do not reveal its text or fail other pages.
        return "unknown"
    finally:
        if text_page is not None:
            text_page.close()
        if page is not None:
            page.close()


def inspect_pdf_accessibility(command: dict) -> dict:
    start = _index(command.get("start_page_index", 0), "start_page_index", 0, MAX_PAGES - 1)
    limit = _index(command.get("limit", 10), "limit", 1, 20)
    expected_raw = command.get("source_sha256")
    expected = _sha(expected_raw) if expected_raw is not None else None
    if start > 0 and expected is None:
        raise ValueError("A source_sha256 is required to continue inspecting pages.")
    path = command["path"]
    try:
        data, digest = _read_snapshot(path)
    except OSError:
        raise ValueError("The PDF cannot be inspected.") from None
    if expected is not None and expected != digest:
        raise AccessibilitySourceChanged("The PDF changed. Inspect it again from the first page.")
    _check_peak_memory()
    with _memory_guard():
        return _inspect_snapshot(path, data, digest, start, limit)


def _inspect_snapshot(path: str, data: bytes, digest: str, start: int, limit: int) -> dict:
    try:
        with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
            if pdf.is_encrypted:
                raise ValueError("The PDF cannot be inspected.")
            count = len(pdf.pages)
            if count < 1 or count > MAX_PAGES:
                raise ValueError("Accessibility inspection supports PDFs with 1 to 10,000 pages.")
            if start >= count:
                raise ValueError("start_page_index is outside this PDF.")
            title = _title_state(pdf)
            root = pdf.Root
            language = _language_state(root)
            marked = _marked_state(root)
            structure = _structure_tree_state(root)
        _check_peak_memory()
    except (pikepdf.PasswordError, pikepdf.PdfError, MemoryError):
        raise ValueError("The PDF cannot be inspected.") from None
    stop = min(count, start + limit)
    # PDFium is loaded only after the bounded snapshot and strict structural
    # admission; malformed inputs do not incur a second native parser load.
    import pypdfium2 as pdfium
    from pypdfium2 import raw as pdfium_raw
    try:
        with pdfium.PdfDocument(data) as doc:
            if not pdfium_raw.FPDF_DocumentHasValidCrossReferenceTable(doc.raw):
                raise ValueError("The PDF cross-reference table is invalid.")
            if len(doc) != count:
                raise ValueError("PDF readers disagree about the page count.")
            pages = []
            for i in range(start, stop):
                pages.append({"page_index": i, "text_state": _text_state(doc, i)})
                _check_peak_memory()
    except (pdfium.PdfiumError, OSError, MemoryError):
        raise ValueError("The PDF cannot be inspected.") from None
    try:
        latest = _read_snapshot(path)[1]
    except OSError:
        raise ValueError("The PDF cannot be inspected.") from None
    if latest != digest:
        raise AccessibilitySourceChanged("The PDF changed while it was inspected. Select it again.")
    return {"source_sha256": digest, "page_count": count,
            "start_page_index": start, "limit": limit,
            "next_page_index": stop if stop < count else None,
            "title_state": title, "language_state": language,
            "marked_state": marked, "structure_tree_state": structure,
            "pages": pages}
