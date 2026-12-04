"""Correct a PDF's title and/or language in a separate, verified ordinary copy.

This deliberately edits only the Info title and catalog language. It refuses
documents whose other metadata or interactive structure might need coordinated
updates, rather than silently making a contradictory accessibility claim.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import base64
import json
import re
import unicodedata
import zlib

import pikepdf
from pikepdf import Dictionary, Name, Stream, String

from .edit_copy_io import publish_new_pdf, require_current_snapshot
from .pdf_snapshot import read_pdf_snapshot


MAX_PAGES = 10_000
MAX_OBJECTS = 100_000
MAX_CONTENT_STREAM_RAW = 16 * 1024 * 1024
MAX_CONTENT_STREAM_DECODED = 64 * 1024 * 1024
MAX_TOTAL_CONTENT_DECODED = 128 * 1024 * 1024
MAX_SCAN_NODES = 200_000
MAX_SCAN_DEPTH = 32
SHA = re.compile(r"[0-9a-fA-F]{64}\Z")
LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-(?:[A-Z]{2}|[0-9]{3}))?\Z")
FIELDS = ("title", "language")
UNSAFE_ROOT = {
    "/AcroForm", "/Perms", "/StructTreeRoot", "/OCProperties", "/AA",
    "/OpenAction", "/OutputIntents", "/Collection", "/AF", "/Threads",
    "/Requirements", "/Extensions", "/SpiderInfo", "/DPartRoot",
    "/Legal", "/NeedsRendering", "/Metadata", "/URI", "/UR", "/UR3", "/Outlines",
    "/WPT_EditCopy",
    "/WPT_Data", "/WPT_SourceData", "/WPT_Session", "/Names",
}
UNSAFE_OBJECT_KEYS = {
    "/Metadata", "/AA", "/A", "/JS", "/JavaScript", "/EF", "/AF", "/UR", "/UR3",
    "/ByteRange", "/WPT_Data", "/WPT_SourceData", "/WPT_Session",
    "/StructParent", "/StructParents", "/OC", "/XFA", "/3D",
}
UNSAFE_TYPES = {"/Sig", "/EmbeddedFile", "/Filespec", "/OCG", "/OCMD", "/Metadata"}
UNSAFE_SUBTYPES = {"/Widget", "/FileAttachment", "/Movie", "/Sound", "/Screen",
                   "/RichMedia", "/3D", "/XML"}
UNSAFE_ACTIONS = {"/GoToR", "/GoToE", "/Launch", "/URI", "/JavaScript",
                  "/SubmitForm", "/ResetForm", "/ImportData", "/Rendition",
                  "/Sound", "/Movie", "/Hide", "/Named", "/SetOCGState"}


class DocumentPropertiesRefusal(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"DOC_PROPERTIES_{code}: {detail}")


def _refuse(code: str, detail: str) -> None:
    raise DocumentPropertiesRefusal(code, detail) from None


@contextmanager
def _inspect():
    try:
        yield
    except DocumentPropertiesRefusal:
        raise
    except (pikepdf.PdfError, RuntimeError, OSError, TypeError, ValueError,
            OverflowError, RecursionError):
        _refuse("UNSUPPORTED_PDF", "The PDF structure could not be inspected reliably.")


def _digest(value: object, name: str) -> str:
    if not isinstance(value, str) or SHA.fullmatch(value) is None:
        _refuse("INVALID_VALUE", f"{name} must be a SHA-256 digest.")
    return value.lower()


def _snapshot(path: object, expected: str | None = None) -> tuple[bytes, str]:
    try:
        data, digest = read_pdf_snapshot(path, operation="Document properties copy")
    except (OSError, ValueError, TypeError) as exc:
        if expected is not None and (isinstance(exc, OSError) or "changed" in str(exc).lower()):
            _refuse("SOURCE_CHANGED", "The selected PDF changed or is no longer available.")
        _refuse("UNSUPPORTED_PDF", "Choose a readable, regular PDF up to 128 MiB.")
    if expected is not None and digest != expected:
        _refuse("SOURCE_CHANGED", "The selected PDF changed. Inspect it again.")
    return data, digest


def _require_current(path: object, digest: str) -> None:
    try:
        require_current_snapshot(path, digest)
    except (OSError, TypeError, ValueError):
        _refuse("SOURCE_CHANGED", "The selected PDF changed or is no longer available.")


def _open(data: bytes) -> pikepdf.Pdf:
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except (pikepdf.PdfError, pikepdf.PasswordError):
        _refuse("UNSUPPORTED_PDF", "Choose a readable, unencrypted ordinary PDF.")
    if pdf.is_encrypted:
        pdf.close()
        _refuse("UNSUPPORTED_PDF", "Encrypted PDFs are unsupported.")
    return pdf


def _read_string(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, String):
        _refuse("UNSUPPORTED_PDF", f"The existing {label} is ambiguous.")
    try:
        text = str(value)
    except (UnicodeError, ValueError):
        _refuse("UNSUPPORTED_PDF", f"The existing {label} cannot be read reliably.")
    if len(text) > 256 or any(_unsafe_character(char) for char in text):
        _refuse("UNSUPPORTED_PDF", f"The existing {label} cannot be read reliably.")
    return text if text.strip() else None


def _unsafe_character(char: str) -> bool:
    return char == "\ufffd" or unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp")


def _properties(pdf: pikepdf.Pdf) -> tuple[str | None, str | None, bool | None]:
    info = pdf.trailer.get(Name("/Info"))
    if info is not None and not isinstance(info, Dictionary):
        _refuse("UNSUPPORTED_PDF", "The document information dictionary is ambiguous.")
    title = _read_string(info.get(Name("/Title")) if info is not None else None, "title")
    language = _read_string(pdf.Root.get(Name("/Lang")), "language")
    preferences = pdf.Root.get(Name("/ViewerPreferences"))
    if preferences is not None and not isinstance(preferences, Dictionary):
        _refuse("UNSUPPORTED_PDF", "Viewer preferences are ambiguous.")
    display = preferences.get(Name("/DisplayDocTitle")) if preferences is not None else None
    if display is not None and display is not True and display is not False:
        _refuse("UNSUPPORTED_PDF", "DisplayDocTitle is ambiguous.")
    return title, language, display


def _metadata_value(value: object, *, allow_containers: bool, depth: int = 0,
                    active: frozenset[tuple[int, int]] = frozenset()) -> tuple:
    """Compare referenced metadata by bounded typed value, never by obj number."""
    if depth > 8:
        _refuse("UNSUPPORTED_PDF", "Metadata nesting exceeds the supported limit.")
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("boolean", value)
    if isinstance(value, String):
        text = str(value)
        if len(text) > 16_384 or any(_unsafe_character(char) for char in text):
            _refuse("UNSUPPORTED_PDF", "An unrelated metadata string cannot be preserved reliably.")
        return ("string", text)
    if isinstance(value, Name):
        return ("name", str(value))
    if isinstance(value, (int, float, Decimal)):
        return ("number", str(value))
    if isinstance(value, Stream):
        _refuse("UNSUPPORTED_PDF", "Metadata streams are unsupported.")
    if isinstance(value, (Dictionary, pikepdf.Array)) and allow_containers:
        generation = value.objgen
        if generation != (0, 0):
            if generation in active:
                _refuse("UNSUPPORTED_PDF", "Cyclic metadata is unsupported.")
            active = active | frozenset((generation,))
        if (len(value.keys()) if isinstance(value, Dictionary) else len(value)) > 1_024:
            _refuse("UNSUPPORTED_PDF", "A metadata container exceeds the supported limit.")
        if isinstance(value, pikepdf.Array):
            return ("array", tuple(_metadata_value(item, allow_containers=True,
                                                    depth=depth + 1, active=active) for item in value))
        return ("dictionary", tuple(sorted(
            (str(key), _metadata_value(item, allow_containers=True, depth=depth + 1, active=active))
            for key, item in value.items())))
    _refuse("UNSUPPORTED_PDF", "An unrelated metadata value has an unsupported type.")


def _unselected_metadata(pdf: pikepdf.Pdf) -> tuple[tuple[tuple[str, tuple], ...], tuple | None]:
    info = pdf.trailer.get(Name("/Info"))
    values = []
    if info is not None:
        for key, value in info.items():
            if key == Name("/Title"):
                continue
            values.append((str(key), _metadata_value(value, allow_containers=False)))
    preferences = pdf.Root.get(Name("/ViewerPreferences"))
    canonical_preferences = (_metadata_value(preferences, allow_containers=True)
                             if preferences is not None else None)
    return tuple(sorted(values)), canonical_preferences


def _preflight(pdf: pikepdf.Pdf) -> tuple[str | None, str | None, bool | None]:
    if not 1 <= len(pdf.pages) <= MAX_PAGES or len(pdf.objects) > MAX_OBJECTS:
        _refuse("UNSUPPORTED_PDF", "The PDF exceeds the supported page or object limit.")
    if pdf.is_linearized or Name("/Prev") in pdf.trailer or Name("/XRefStm") in pdf.trailer:
        _refuse("UNSUPPORTED_PDF", "Linearized or historically revised PDFs are unsupported.")
    root = pdf.Root
    if any(key in root for key in UNSAFE_ROOT) or any(str(key).startswith("/WPT_") for key in root.keys()):
        _refuse("UNSUPPORTED_PDF", "Private, signed, interactive, tagged or ISO-claimed PDFs are unsupported.")
    mark_info = root.get(Name("/MarkInfo"))
    if mark_info is not None:
        if not isinstance(mark_info, Dictionary) or mark_info.get(Name("/Marked")) is not False:
            _refuse("UNSUPPORTED_PDF", "Marked or ambiguous document structure is unsupported.")
    _scan_structures(pdf)
    info = pdf.trailer.get(Name("/Info"))
    if info is not None and any(key in info for key in (Name("/GTS_PDFXVersion"),
                                                        Name("/PDFXVersion"), Name("/PDF/A"))):
        _refuse("UNSUPPORTED_PDF", "ISO-claimed PDFs are unsupported.")
    return _properties(pdf)


def _scan_structures(pdf: pikepdf.Pdf) -> None:
    """Inspect indirect objects and their direct children, including inline actions."""
    seen_indirect: set[tuple[int, int]] = set()
    visited = 0

    def visit(obj: object, depth: int) -> None:
        nonlocal visited
        if not isinstance(obj, (Dictionary, Stream, pikepdf.Array)):
            return
        visited += 1
        if visited > MAX_SCAN_NODES or depth > MAX_SCAN_DEPTH:
            _refuse("UNSUPPORTED_PDF", "The PDF object graph exceeds the supported inspection limit.")
        generation = obj.objgen
        if generation != (0, 0):
            if depth > 0:
                # Every indirect object is visited separately below. Its
                # references do not consume the direct-container depth budget.
                return
            if generation in seen_indirect:
                return
            seen_indirect.add(generation)
        if isinstance(obj, pikepdf.Array):
            if len(obj) > MAX_SCAN_NODES:
                _refuse("UNSUPPORTED_PDF", "A PDF array exceeds the supported inspection limit.")
            for child in obj:
                visit(child, depth + 1)
            return
        if len(obj.keys()) > MAX_SCAN_NODES:
            _refuse("UNSUPPORTED_PDF", "A PDF dictionary exceeds the supported inspection limit.")
        if (any(key in obj for key in UNSAFE_OBJECT_KEYS)
                or any(str(key).startswith("/WPT_") for key in obj.keys())
                or str(obj.get(Name("/Type"))) in UNSAFE_TYPES
                or str(obj.get(Name("/Subtype"))) in UNSAFE_SUBTYPES
                or str(obj.get(Name("/S"))) in UNSAFE_ACTIONS):
            _refuse("UNSUPPORTED_PDF", "The PDF contains private, interactive or unsupported metadata.")
        for child in obj.values():
            visit(child, depth + 1)

    visit(pdf.trailer, 0)
    for obj in pdf.objects:
        visit(obj, 0)


def _valid_title(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or value != value.strip():
        _refuse("INVALID_VALUE", "Enter a nonblank title of at most 256 characters without surrounding spaces.")
    if not value.strip() or any(_unsafe_character(char) for char in value):
        _refuse("INVALID_VALUE", "The title contains control or directional text.")
    return value


def _valid_language(value: object) -> str:
    if not isinstance(value, str) or LANGUAGE.fullmatch(value) is None:
        _refuse("INVALID_VALUE", "Enter a simple language tag such as en-US, zh-Hant-TW or fr.")
    return value


def _changes(command: dict, previous: tuple[str | None, str | None, bool | None]) -> list[tuple[str, str]]:
    raw = command.get("changes")
    if not isinstance(raw, dict) or not raw or set(raw) - set(FIELDS):
        _refuse("INVALID_VALUE", "Select title, language or both.")
    values = {"title": previous[0], "language": previous[1]}
    selected = []
    for field in FIELDS:
        if field not in raw:
            continue
        value = _valid_title(raw[field]) if field == "title" else _valid_language(raw[field])
        selected.append((field, value))
    if all(value == values[field] for field, value in selected):
        _refuse("NO_CHANGE", "The selected properties already have those values.")
    return selected


def _plan_digest(source_sha256: str, changes: list[tuple[str, str]]) -> str:
    encoded = json.dumps({"v": 1, "source_sha256": source_sha256, "changes": changes},
                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return sha256(b"ledgerpdf-document-properties-copy\0" + encoded).hexdigest()


def _prepared(command: dict) -> tuple[bytes, str, tuple[str | None, str | None, bool | None], list[tuple[str, str]]]:
    expected = _digest(command.get("source_sha256"), "source_sha256")
    data, digest = _snapshot(command.get("path"), expected)
    with _inspect(), _open(data) as pdf:
        previous = _preflight(pdf)
        _page_state(pdf)
        _unselected_metadata(pdf)
        selected = _changes(command, previous)
    _require_current(command.get("path"), digest)
    return data, digest, previous, selected


def document_properties_info(command: dict) -> dict:
    data, digest = _snapshot(command.get("path"))
    with _inspect(), _open(data) as pdf:
        title, language, display = _preflight(pdf)
        _page_state(pdf)
        _unselected_metadata(pdf)
        count = len(pdf.pages)
    _require_current(command.get("path"), digest)
    return {"source_sha256": digest, "page_count": count, "title": title,
            "language": language, "display_doc_title": display}


def document_properties_preview(command: dict) -> dict:
    data, digest, previous, selected = _prepared(command)
    with _inspect(), _open(data) as pdf:
        count = len(pdf.pages)
    _require_current(command.get("path"), digest)
    return {"source_sha256": digest, "page_count": count,
            "changed_fields": [field for field, value in selected
                               if value != previous[0 if field == "title" else 1]],
            "preview_sha256": _plan_digest(digest, selected),
            "display_doc_title": previous[2]}


def _stream_digest(stream: Stream) -> tuple[str, int]:
    length = stream.get(Name("/Length"))
    if isinstance(length, bool) or not isinstance(length, (int, pikepdf.Object)):
        _refuse("UNSUPPORTED_PDF", "The page content length is ambiguous.")
    try:
        if not 0 <= int(length) <= MAX_CONTENT_STREAM_RAW:
            _refuse("UNSUPPORTED_PDF", "A page content stream exceeds the supported encoded limit.")
    except (TypeError, ValueError, OverflowError):
        _refuse("UNSUPPORTED_PDF", "The page content length is ambiguous.")
    raw = stream.read_raw_bytes()
    if len(raw) > MAX_CONTENT_STREAM_RAW:
        _refuse("UNSUPPORTED_PDF", "A page content stream exceeds the supported encoded limit.")
    filters = stream.get(Name("/Filter"))
    if filters is None:
        chain = []
    elif isinstance(filters, Name):
        chain = [str(filters)]
    elif isinstance(filters, pikepdf.Array) and all(isinstance(item, Name) for item in filters):
        chain = [str(item) for item in filters]
    else:
        _refuse("UNSUPPORTED_PDF", "The page content filters are ambiguous.")
    if stream.get(Name("/DecodeParms")) is not None:
        _refuse("UNSUPPORTED_PDF", "Page content streams with decoding parameters are unsupported.")
    if chain not in ([], ["/ASCII85Decode"], ["/FlateDecode"],
                     ["/ASCII85Decode", "/FlateDecode"]):
        _refuse("UNSUPPORTED_PDF", "The page content uses an unsupported stream filter sequence.")
    if chain and chain[0] == "/ASCII85Decode":
        try:
            payload = raw.strip()
            if not payload.endswith(b"~>"):
                _refuse("UNSUPPORTED_PDF", "The page content ASCII85 terminator is missing.")
            raw = base64.a85decode(payload[:-2], adobe=False)
        except (ValueError, OverflowError):
            _refuse("UNSUPPORTED_PDF", "The page content ASCII85 data is unreadable.")
    if not chain or chain[-1] != "/FlateDecode":
        if len(raw) > MAX_CONTENT_STREAM_DECODED:
            _refuse("UNSUPPORTED_PDF", "A page content stream exceeds the decoded limit.")
        return sha256(raw).hexdigest(), len(raw)
    decompressor = zlib.decompressobj()
    digest = sha256()
    count = 0
    try:
        for offset in range(0, len(raw), 1024 * 1024):
            chunk = decompressor.decompress(raw[offset:offset + 1024 * 1024],
                                            MAX_CONTENT_STREAM_DECODED + 1 - count)
            digest.update(chunk)
            count += len(chunk)
            if count > MAX_CONTENT_STREAM_DECODED or decompressor.unconsumed_tail:
                _refuse("UNSUPPORTED_PDF", "A page content stream exceeds the decoded limit.")
        tail = decompressor.flush(MAX_CONTENT_STREAM_DECODED + 1 - count)
    except zlib.error:
        _refuse("UNSUPPORTED_PDF", "The page content compression is unreadable.")
    digest.update(tail)
    count += len(tail)
    if count > MAX_CONTENT_STREAM_DECODED or not decompressor.eof or decompressor.unused_data:
        _refuse("UNSUPPORTED_PDF", "The page content compression is incomplete or oversized.")
    return digest.hexdigest(), count


def _page_state(pdf: pikepdf.Pdf) -> list[tuple]:
    result = []
    decoded_total = 0
    for page in pdf.pages:
        contents = page.obj.get(Name("/Contents"))
        if contents is None:
            streams = ()
        elif isinstance(contents, Stream):
            streams = (contents,)
        elif isinstance(contents, pikepdf.Array) and all(isinstance(item, Stream) for item in contents):
            streams = tuple(contents)
        else:
            _refuse("UNSUPPORTED_PDF", "The page content structure is unsupported.")
        fingerprints = tuple(_stream_digest(stream) for stream in streams)
        decoded_total += sum(size for _, size in fingerprints)
        if decoded_total > MAX_TOTAL_CONTENT_DECODED:
            _refuse("UNSUPPORTED_PDF", "The PDF's decoded page content exceeds the supported limit.")
        boxes = tuple(tuple(str(number) for number in getattr(page, box))
                      for box in ("mediabox", "cropbox", "bleedbox", "trimbox", "artbox"))
        annotations = page.obj.get(Name("/Annots"))
        if annotations is not None and not isinstance(annotations, pikepdf.Array):
            _refuse("UNSUPPORTED_PDF", "The page annotations are ambiguous.")
        if annotations is not None and len(annotations) > 1_000:
            _refuse("UNSUPPORTED_PDF", "The page has too many annotations to verify.")
        result.append((fingerprints, boxes, int(page.rotation),
                       str(page.obj.get(Name("/UserUnit"), 1)),
                       len(annotations) if annotations is not None else None))
    return result


def _render_copy(data: bytes, selected: list[tuple[str, str]],
                 previous: tuple[str | None, str | None, bool | None]) -> tuple[bytes, int]:
    with _open(data) as pdf:
        _preflight(pdf)
        original_pages = _page_state(pdf)
        original_metadata = _unselected_metadata(pdf)
        page_count = len(pdf.pages)
        for field, value in selected:
            if value == previous[0 if field == "title" else 1]:
                continue
            if field == "title":
                pdf.docinfo[Name("/Title")] = String(value)
            else:
                pdf.Root[Name("/Lang")] = String(value)
        output = BytesIO()
        pdf.save(output, object_stream_mode=pikepdf.ObjectStreamMode.preserve)
    candidate = output.getvalue()
    with _open(candidate) as saved:
        actual = _properties(saved)
        expected = [previous[0], previous[1], previous[2]]
        for field, value in selected:
            expected[0 if field == "title" else 1] = value
        if (len(saved.pages) != page_count or actual != tuple(expected)
                or _unselected_metadata(saved) != original_metadata
                or _page_state(saved) != original_pages):
            _refuse("VERIFY_FAILED", "The corrected copy did not preserve the selected properties and page content.")
    return candidate, page_count


def document_properties_apply(command: dict) -> dict:
    data, digest, previous, selected = _prepared(command)
    expected_preview = _digest(command.get("preview_sha256"), "preview_sha256")
    if expected_preview != _plan_digest(digest, selected):
        _refuse("PREVIEW_CHANGED", "The selected correction differs from its preview.")
    try:
        candidate, page_count = _render_copy(data, selected, previous)
    except DocumentPropertiesRefusal:
        raise
    except (pikepdf.PdfError, RuntimeError, OSError, TypeError, ValueError,
            OverflowError, RecursionError):
        _refuse("VERIFY_FAILED", "The corrected copy could not be verified.")

    try:
        _require_current(command.get("path"), digest)
        output = publish_new_pdf(command.get("output"), candidate,
                                 before_publish=lambda: _require_current(command.get("path"), digest))
    except DocumentPropertiesRefusal:
        raise
    except FileExistsError:
        _refuse("OUTPUT_EXISTS", "Choose a new filename for the corrected PDF.")
    except (OSError, TypeError, ValueError):
        _refuse("WRITE_FAILED", "The corrected copy could not be published to a new filename.")
    return {"source_sha256": digest, "output_sha256": sha256(candidate).hexdigest(),
            "page_count": page_count,
            "changed_fields": [field for field, value in selected
                               if value != previous[0 if field == "title" else 1]]}
