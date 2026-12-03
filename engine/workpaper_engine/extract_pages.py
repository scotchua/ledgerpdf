"""Extract an ordered selection from one immutable ordinary PDF into a new file."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import math

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pypdfium2 as pdfium

from .edit_copy_io import publish_new_pdf
from .extract_bookmark_sections import bookmark_sections
from .extract_navigation import navigation_matches, read_navigation, write_navigation
from .extract_resources import RESOURCE_TYPES, audit_resources, remove_private_resource_metadata
from .ocr_provenance import PAGE_MARKER, saved_ocr_backend
from .page_labels import explicit_page_labels, write_page_labels
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot

MAX_PAGES = 500
MAX_SELECTION = 100
BOXES = ("/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox")
PAGE_CONTENT = (*BOXES, "/Resources", "/Contents", "/Rotate", "/Group", "/UserUnit", "/Dur", "/Tabs")
# Omit page/document metadata and thumbnails in the new document. Navigation
# is rebuilt against the final page tree; no source page parent is imported.
PAGE_KEYS = {*PAGE_CONTENT, "/Type", "/Parent", "/Annots", "/Metadata", "/Thumb",
             "/LastModified", "/Trans", PAGE_MARKER}
UNSUPPORTED_ROOT = {"/AcroForm", "/Perms", "/StructTreeRoot", "/OCProperties", "/AA",
                    "/OpenAction", "/OutputIntents", "/Collection", "/AF", "/Threads",
                    "/Requirements", "/Extensions", "/SpiderInfo", "/DPartRoot", "/Legal",
                    "/URI", "/NeedsRendering", "/WPT_EditCopy"}


class ExtractRefusal(ValueError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")


def _unsupported(detail):
    raise ExtractRefusal("EXTRACT_UNSUPPORTED_PDF", detail)


def _snapshot(path, expected=None):
    try:
        data, digest = read_pdf_snapshot(path, operation="Extract pages")
    except OSError:
        raise ExtractRefusal("EXTRACT_SOURCE_CHANGED", "The saved source is no longer available.") from None
    except ValueError as exc:
        _unsupported(str(exc))
    if expected is not None and digest != expected:
        raise ExtractRefusal("EXTRACT_SOURCE_CHANGED", "The source changed. Choose it and preview the pages again.")
    return data, digest


def _open(data):
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False, inherit_page_attributes=True)
    except (pikepdf.PdfError, pikepdf.PasswordError):
        _unsupported("Choose a readable, unencrypted ordinary PDF.")
    if pdf.is_encrypted:
        pdf.close()
        _unsupported("Encrypted PDFs cannot be extracted.")
    return pdf


def _labels(pdf):
    warnings = []
    labels = explicit_page_labels(pdf, warnings)
    if warnings:
        _unsupported("The PDF's page labels could not be read reliably.")
    return [labels.get(index, str(index + 1)) for index in range(len(pdf.pages))]


@contextmanager
def _inspect(code="EXTRACT_UNSUPPORTED_PDF"):
    try:
        yield
    except ExtractRefusal:
        raise
    except (pikepdf.PdfError, pdfium.PdfiumError, ValueError, TypeError, AttributeError,
            IndexError, KeyError, OSError, OverflowError, RecursionError, RuntimeError):
        details = ("The selected PDF structure could not be preserved." if code == "EXTRACT_UNSUPPORTED_PDF"
                   else "The completed copy's contents could not be verified.")
        raise ExtractRefusal(code, details) from None


def _preflight(pdf):
    if not 1 <= len(pdf.pages) <= MAX_PAGES:
        _unsupported("Choose a PDF with 1 to 500 pages.")
    root = pdf.Root
    names = root.get("/Names")
    if names is not None and (not isinstance(names, Dictionary) or set(names.keys()) - {"/Dests"}):
        _unsupported("This PDF contains attachments or another unsupported name tree. For a working binder, export a send-out copy first.")
    mark_info = root.get("/MarkInfo", Dictionary())
    if not isinstance(mark_info, Dictionary):
        _unsupported("The PDF's document structure is unreadable.")
    if UNSUPPORTED_ROOT.intersection(root.keys()) or mark_info.get("/Marked", False):
        _unsupported("Signed, interactive, tagged, layered, color-managed or private PDFs are unsupported. For a working binder, export a send-out copy first.")
    if len({page.obj.objgen for page in pdf.pages}) != len(pdf.pages):
        _unsupported("The PDF reuses a page object and cannot be extracted reliably.")
    for obj in pdf.objects:
        if not isinstance(obj, (Dictionary, Stream)):
            continue
        if (obj.get("/Type") in (Name.Sig, Name.EmbeddedFile, Name.Filespec, Name.OCG, Name.OCMD)
                or obj.get("/Subtype") == Name.Widget
                or any(key in obj for key in ("/ByteRange", "/JS", "/JavaScript", "/WPT_Data",
                                               "/WPT_SourceData", "/StructParents", "/StructParent",
                                               "/AA", "/OC", "/EF"))):
            _unsupported("The PDF contains digital signatures, private review data, attachments, or interactive content.")
    return _labels(pdf)


def _selection(command, count):
    indices = command.get("page_indices")
    if (not isinstance(indices, list) or not 1 <= len(indices) <= MAX_SELECTION
            or any(type(i) is not int or not 0 <= i < count for i in indices)
            or len(set(indices)) != len(indices)):
        raise ExtractRefusal("EXTRACT_INVALID_PAGES", "Choose 1 to 100 distinct physical pages in the desired order.")
    return indices


def _geometry(page):
    numbers = []
    for key in BOXES:
        box = page.obj.get(key)
        if box is None:
            numbers.append(None)
            continue
        if not isinstance(box, Array) or len(box) != 4:
            _unsupported("A selected page has invalid geometry.")
        values = tuple(float(number) for number in box)
        if not all(math.isfinite(v) for v in values) or values[0] >= values[2] or values[1] >= values[3]:
            _unsupported("A selected page has an invalid page box.")
        numbers.append(values)
    rotate = page.obj.get("/Rotate", 0)
    unit = float(page.obj.get("/UserUnit", 1))
    if numbers[0] is None or type(rotate) is not int or rotate % 90 or not math.isfinite(unit) or unit <= 0:
        _unsupported("A selected page has unsupported dimensions or rotation.")
    return (*numbers, rotate, unit)


def _signature(page):
    contents = page.obj.get("/Contents", [])
    streams = [contents] if isinstance(contents, Stream) else contents
    if not isinstance(streams, (Array, list)) or any(not isinstance(stream, Stream) for stream in streams):
        _unsupported("A selected page has an unreadable content stream.")
    return _geometry(page), tuple(sha256(stream.read_bytes()).digest() for stream in streams)


def _render_digest(document, index):
    page = document[index]
    try:
        size = page.get_size()
        if not all(math.isfinite(value) and value > 0 for value in size):
            _unsupported("A selected page cannot be rendered at its declared size.")
        bitmap = page.render(scale=min(2, 1400 / max(size)), draw_annots=True)
        try:
            return size, bitmap.width, bitmap.height, sha256(bitmap.buffer).digest()
        finally:
            bitmap.close()
    finally:
        page.close()


def extract_info(command):
    data, digest = _snapshot(command.get("path"))
    with _inspect(), _open(data) as pdf:
        labels = _preflight(pdf)
        return {"source_sha256": digest, "page_count": len(labels), "labels": labels,
                **bookmark_sections(pdf, digest)}


def _assemble(pdf, indices, labels):
    plan = read_navigation(pdf, indices)
    with pikepdf.Pdf.new() as out:
        for index in indices:
            original = pdf.pages[index].obj
            if set(original.keys()) - PAGE_KEYS or original.get("/Trans", {}):
                _unsupported("A selected page uses an unsupported page feature.")
            resources = original.get("/Resources", Dictionary())
            if not isinstance(resources, Dictionary) or set(resources.keys()) - RESOURCE_TYPES:
                _unsupported("A selected page has an unknown type of page resource.")
            page = Dictionary(Type=Name.Page)
            for key in PAGE_CONTENT:
                if key in original:
                    page[key] = original[key]
            if PAGE_MARKER in original:
                # A selected page must keep its OCR attribution. Recreate
                # the classification without importing source-level metadata.
                estimate = Dictionary(Version=1)
                backend = saved_ocr_backend(original)
                if backend:
                    estimate.Backend = pikepdf.String(backend)
                page[PAGE_MARKER] = estimate
            out.pages.append(pikepdf.Page(pdf.make_indirect(page)))
        if pdf.Root.get("/WPT_Flattened") is True:
            out.Root["/WPT_Flattened"] = True
        if "/Lang" in pdf.Root:
            out.Root.Lang = pikepdf.String(str(pdf.Root.Lang))
        write_page_labels(out, labels)
        write_navigation(out, plan)
        out.remove_unreferenced_resources()
        remove_private_resource_metadata(out)
        buffer = BytesIO()
        out.save(buffer, min_version=pdf.pdf_version, deterministic_id=True)
        if buffer.tell() > MAX_SOURCE_BYTES:
            _unsupported("The extracted copy exceeds 128 MiB.")
        data = buffer.getvalue()
    return plan, data


def _verify(source, data, indices, labels, signatures, plan):
    with _open(data) as copy:
        audit_resources(copy)
        # A destination or a resource referring to an omitted page must never
        # cause a second, hidden page tree to travel in the output.
        page_objects = {obj.objgen for obj in copy.objects if isinstance(obj, Dictionary)
                        and obj.get("/Type") == Name.Page}
        page_trees = {obj.objgen for obj in copy.objects if isinstance(obj, Dictionary)
                      and obj.get("/Type") == Name.Pages}
        if (len(copy.pages) != len(indices) or _preflight(copy) != labels
                or page_objects != {p.obj.objgen for p in copy.pages}
                or page_trees != {copy.Root.Pages.objgen}
                or [_signature(page) for page in copy.pages] != signatures
                or not navigation_matches(copy, plan)):
            raise ExtractRefusal("EXTRACT_VERIFY_FAILED", "The copy's native pages, labels or navigation differ.")
    with pdfium.PdfDocument(source) as before, pdfium.PdfDocument(data) as after:
        for output_index, source_index in enumerate(indices):
            if _render_digest(before, source_index) != _render_digest(after, output_index):
                raise ExtractRefusal("EXTRACT_VERIFY_FAILED", "A selected page renders differently in the extracted copy.")


def extract_selection(command, *, apply):
    expected = command.get("source_sha256")
    if not isinstance(expected, str) or len(expected) != 64:
        raise ExtractRefusal("EXTRACT_SOURCE_CHANGED", "Select the saved source revision before extracting.")
    path = command.get("path")
    source, digest = _snapshot(path, expected)
    with _inspect(), _open(source) as pdf:
        all_labels = _preflight(pdf)
        indices = _selection(command, len(all_labels))
        labels = [all_labels[i] for i in indices]
        token_parts = ["extract-v1", digest, indices]
        if "section_id" in command:
            section_id = command["section_id"]
            if (not isinstance(section_id, str) or len(section_id) != 64
                    or any(char not in "0123456789abcdef" for char in section_id)):
                raise ExtractRefusal("EXTRACT_SOURCE_CHANGED", "Inspect the current bookmark section again.")
            discovery = bookmark_sections(pdf, digest)
            selected = next((item for item in discovery.get("bookmark_sections", [])
                             if item["section_id"] == section_id), None)
            if discovery["bookmark_sections_status"] != "available" or selected is None:
                raise ExtractRefusal("EXTRACT_SOURCE_CHANGED", "The bookmark section changed. Inspect it again.")
            first, last = selected["first_page"], selected["last_page"]
            if last - first + 1 > MAX_SELECTION or indices != list(range(first - 1, last)):
                raise ExtractRefusal("EXTRACT_INVALID_PAGES", "Select the exact eligible bookmark section pages.")
            token_parts.append(section_id)
        # Keep the original three-element digest for manual selections, including
        # when an outline cannot establish reliable section boundaries.
        token = sha256(json.dumps(token_parts, separators=(",", ":")).encode()).hexdigest()
        if apply and token != command.get("preview_id"):
            raise ExtractRefusal("EXTRACT_SOURCE_CHANGED", "Preview this exact page selection before saving.")
        signatures = [_signature(pdf.pages[i]) for i in indices]
        plan, data = _assemble(pdf, indices, labels)
    with _inspect("EXTRACT_VERIFY_FAILED"):
        _verify(source, data, indices, labels, signatures, plan)
    result = {"source_sha256": digest, "page_count": len(all_labels), "page_indices": indices,
              "labels": labels, "preview_id": token, "omitted_bookmarks": plan.omitted_bookmarks,
              "omitted_links": plan.omitted_links}
    if apply:
        try:
            result["output_path"] = publish_new_pdf(command.get("output_path"), data,
                                                    before_publish=lambda: _snapshot(path, digest))
        except FileExistsError:
            raise ExtractRefusal("EXTRACT_OUTPUT_EXISTS", "Choose a new destination filename.") from None
        result["output_sha256"] = sha256(data).hexdigest()
    return result
