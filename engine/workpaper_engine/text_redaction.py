"""Vector search-and-redact for literal and patterned sensitive text (PRIV-04).

Key guarantees:
- When a match is part of a picture, such as a scanned page, or cannot be shown to
  be gone, the whole copy is built as a new file of page pictures with the words
  painted out, and those pages are read again. See picture_redaction.py.
- Otherwise every page keeps its vector text; excises only approved target character spans from
  PDF text-showing operators (`Tj`, `TJ`, `'`, `"`) while preserving unrelated
  vector text, paths, fonts, and neighboring near matches.
- Supports literal terms, built-in SSN/EIN/account patterns, and bounded custom
  regexes across split `TJ`/`Tj` runs, duplicate numbers, rotated pages, and
  cross-line matches.
- Rebuilds a fresh PDF without prior incremental revisions and scrubs matching
  strings from `/Info`, XMP `/Metadata`, `/Outlines`, `/Annots` (`/Contents` &
  `/AP`), and `/StructTreeRoot` (`/ActualText` & `/Alt`).
- Refuses uncertain/unsupported cases (encrypted, signed, attachments carrying
  matches, unmapped fonts, stale source, or post-apply leak detection) with zero
  output mutation.
- Verifies removal with TWO independent extractors (`pypdfium2` + Poppler
  `pdftotext` or `pypdf`) plus raw stream/metadata byte checks before publishing.
"""

from __future__ import annotations

from base64 import a85decode
from collections import Counter
from hashlib import sha256
from io import BytesIO
import ctypes
from functools import lru_cache
import html
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any
from xml.etree import ElementTree
import unicodedata
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from pypdf import PdfReader

from . import picture_redaction
from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot

_ACCOUNT = r"\b(?:ACCOUNT|ACCT|ACC|A/C)\.?\s*(?:NUMBER|NUM|NBR|NO)?[-.#:\s]*"
#: The number itself: in one piece or with dashes, or in groups as on a statement. It may start with letters, as Z12-345678.
_SEP = r"(?: ?- ?| )"
_ACCOUNT_NUMBER = (rf"(?:[A-Z]{{1,3}}-?(?=\d))?(?:(?=(?:{_SEP}?\d){{8,20}}(?!\d))\d{{6,12}}(?:{_SEP}(?!(?:19|20)\d\d(?!\d)|{picture_redaction.DATE})\d{{2,8}})+(?![.,/]?\d)|"
                   r"(?=(?:-?\d){6,20}(?!\d|-\d|\.\d|,\d{1,3}(?!\d)))\d+(?:-\d+)*|"
                   rf"(?=(?:{_SEP}?\d){{6,20}})\d{{2,5}}(?:{_SEP}(?!{picture_redaction.DATE})\d{{2,12}})+(?![.,/]?\d)|"
                   r"(?=(?:\.?\d){6,20}(?!\.?\d))\d{2,8}(?:\.\d{2,8}){2,}|"
                   # One digit at a time, as in printed boxes, also in groups.
                   rf"\d(?:{_SEP}\d){{5,19}}(?!{_SEP}?\d|[.,/]\d)|"
                   # Any other grouping, as long as every group is near the next.
                   rf"\d(?:{_SEP}?(?!{picture_redaction.DATE})\d){{5,19}}(?![.,/]?\d))")
#: Words that say what a number is.
_LABELS = {"pattern:ssn": r"\bS\.?S\.?N\b|\bSOCIAL\s+SECURITY\b", "pattern:ein": r"\bF?\.?E\.?I\.?N\b|\bT\.?I\.?N\b|\b(?:TAX|TAXPAYER|EMPLOYER)\s+I\.?D",
           "pattern:account": r"\b(?:ACCOUNT|ACCT|ACC|A/C)S?\b"}
BUILTIN_PATTERNS: dict[str, re.Pattern[str]] = {
    # Also one digit to a box, as tax forms print them.
    # With both dashes it counts whatever letter or comma is beside it, as in an old Medicare number or a list. Without
    # them, a number after a comma or point is more likely the end of an amount.
    "ssn": re.compile(r"(?<![0-9])\d{3}\s?-\s?\d{2}\s?-\s?\d{4}(?![0-9])|(?<![0-9A-Za-z])(?<![0-9]\.)\d{9}(?![0-9A-Za-z])|(?<![0-9A-Za-z])(?:(?<![0-9][.,])|(?<=[0-9]{4},))(?:\d{3}(?:\s?[-.]\s?|\s)?\d{2}(?:\s?[-.]\s?|\s)?\d{4}|\d(?:\s\d){2}\s?-?\s?\d\s\d\s?-?\s?\d(?:\s\d){3})(?![0-9A-Za-z])"),
    "ein": re.compile(r"(?<![0-9])(?<![0-9][.])\d{2}\s?-\s?\d{7}(?![0-9])|(?<![0-9A-Za-z])(?<![0-9]\.)\d{9}(?![0-9A-Za-z])|(?<![0-9A-Za-z])(?:(?<![0-9][.,])|(?<=[0-9]{4},))(?:\d{2}(?:\s?-\s*|\s)?\d{7}|\d\s\d\s?-?\s?\d(?:\s\d){6})(?![0-9A-Za-z])"),
    "account": re.compile(_ACCOUNT + _ACCOUNT_NUMBER, re.IGNORECASE),
    "email": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
}
#: The two without their labels.
_PLAIN = {f"pattern:{_kind}": BUILTIN_PATTERNS[_kind].pattern for _kind in ("ssn", "ein")}
for _kind in ("ssn", "ein"):
    # With its label, nine digits in any other groups.
    BUILTIN_PATTERNS[_kind] = re.compile(
        rf"{BUILTIN_PATTERNS[_kind].pattern}|(?i:{_LABELS['pattern:' + _kind]})(?i:\s*(?:NUMBER|NUM|NO)\b)?[ .:#]*"
        rf"(?!{BUILTIN_PATTERNS[_kind].pattern})\d(?:(?: ?[-.] ?| )?\d){{8}}(?! ?[-.]? ?\d)")
#: What a scan reader makes of a digit it is unsure of, such as a slash for a 7. At least six of the nine must be digits.
_D = r"[0-9OoQDIil|/!\]SsBZzGgTqA?]"
MISREAD_PATTERNS = {
    "ssn": re.compile(rf"(?<![0-9A-Za-z])(?<![0-9][.,])(?=(?:[^\d\n]{{0,3}}\d){{6}}){_D}{{3}}\s?[-.~_]\s?{_D}{{2}}\s?[-.~_\s]\s?{_D}{{4}}(?![0-9A-Za-z])"
                      rf"|(?<![0-9A-Za-z])(?<![0-9][.,])(?=(?:[^\d\n]{{0,3}}\d){{6}}){_D}{{3}}\s{_D}{{2}}\s?[-.~_\s]\s?{_D}{{4}}(?![0-9A-Za-z])"),
    "ein": re.compile(rf"(?<![0-9A-Za-z])(?<![0-9][.,])(?=(?:[^\d\n]{{0,3}}\d){{6}}){_D}{{2}}\s?[-.~_]\s?{_D}{{7}}(?![0-9A-Za-z])"),
}
#: An account number split over form boxes.
SPLIT_ACCOUNT = re.compile(_ACCOUNT + rf"\d(?:[\s-]?(?!{picture_redaction.DATE})\d){{5,19}}\b(?![.,/]\d)", re.IGNORECASE)
#: The same without its label, in a column of a table.
ACCOUNT_ALONE = re.compile(_ACCOUNT_NUMBER, re.IGNORECASE)
#: How long to spend reading pages of typed text once more, as a last look for matches the search missed.
LAST_LOOK_SECONDS = 40
MAX_TERM_LEN = 200
MAX_PATTERN_LEN = 200
#: More than this is refused: stopping early would leave the rest in place without a word.
MAX_MATCHES = 5000
LOOKALIKES = picture_redaction.LOOKALIKES
#: Building and reading a long scan must end before the app stops waiting for the engine (300 seconds).
REBUILD_SECONDS = 180
CHECK_SECONDS = 260
MAX_ATTACHMENT_DEPTH = 4
MAX_ATTACHMENT_BYTES = 16 * 1024 * 1024
MAX_ATTACHMENT_SCAN_BYTES = 64 * 1024 * 1024
MAX_ATTACHMENT_PDF_OBJECTS = 20_000


class TextRedactionRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"REDACT_{code}: {message}")


class _AttachmentScanLimit(ValueError):
    """A stream exceeded the attachment scan budget."""


def _mask_preview(text: str) -> str:
    if len(text) <= 4:
        return "*" * len(text)
    return "*" * (len(text) - 4) + text[-4:]


#: The words each search was made from.
_TERMS: dict[str, str] = {}


class _Words:
    """A search a person wrote, without matches that hold no words, such as the end of a line."""

    def __init__(self, rx: re.Pattern[str]):
        self.rx, self.pattern = rx, rx.pattern

    def finditer(self, text: str, *at: int) -> Any:
        return (m for m in self.rx.finditer(text, *at) if m.group(0).strip())

    def search(self, text: str, *at: int) -> Any:
        return next(self.finditer(text, *at), None)

    def match(self, text: str, *at: int) -> Any:
        m = self.rx.match(text, *at)
        return m if m and m.group(0).strip() else None

    def subn(self, new: str, text: str) -> tuple[str, int]:
        found = list(self.finditer(text))
        for m in reversed(found):
            text = text[:m.start()] + new + text[m.end():]
        return text, len(found)


def _compile_matchers(literals: list[str], pattern_names: list[str], custom_regexes: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for lit in literals or []:
        if not isinstance(lit, str) or not lit or len(lit) > MAX_TERM_LEN:
            raise TextRedactionRefusal("INVALID_QUERY", "Literal redaction terms must be 1 to 200 characters.")
        # Accents do not count, and a word may be hyphenated at the end of a line.
        plain = "".join(ch for ch in unicodedata.normalize("NFKD", lit.translate(LOOKALIKES)) if not unicodedata.combining(ch))
        words = [picture_redaction.letters(w, r"(?:-\s*)?" if w.isalpha() else "") for w in plain.split()]
        if not words:
            raise TextRedactionRefusal("INVALID_QUERY", "Literal redaction terms must be 1 to 200 characters.")
        term = " ".join(plain.split())
        pattern = r"\s+".join(words)
        if len(term) >= 4 and term.replace(" ", "").isalpha():
            # Or spaced out, as in a letterhead.
            pattern += r"|(?<!\S)" + r"\s+".join(r"\s".join(re.escape(ch) for ch in w) for w in plain.split()) + r"(?!\S)"
        rx = re.compile(pattern, re.IGNORECASE)
        _TERMS[rx.pattern] = term
        compiled.append((f"literal:{lit[:24]}", rx))
    for pname in pattern_names or []:
        pat = BUILTIN_PATTERNS.get(pname)
        if pat is None:
            raise TextRedactionRefusal("INVALID_QUERY", f"Unknown built-in pattern: {pname}")
        compiled.append((f"pattern:{pname}", pat))
    for rx in custom_regexes or []:
        if not isinstance(rx, str) or not rx or len(rx) > MAX_PATTERN_LEN:
            raise TextRedactionRefusal("INVALID_QUERY", "Custom regex must be 1 to 200 characters.")
        try:
            compiled.append(("custom", _Words(re.compile(rx.translate(str.maketrans(picture_redaction.ACCENTS))))))
        except re.error as exc:
            raise TextRedactionRefusal("INVALID_QUERY", f"Invalid regex: {exc}") from None
    if not compiled:
        raise TextRedactionRefusal("INVALID_QUERY", "Provide at least one literal term, pattern name, or regex.")
    return compiled


def _in_lines(matchers: list[tuple[str, re.Pattern[str]]]) -> list[tuple[str, re.Pattern[str]]]:
    """The same search for words in lines, where a number may be split over form boxes: its dashes may not be there."""
    out = []
    for label, rx in matchers:
        term = _TERMS.get(rx.pattern, "") if label.startswith("literal:") else ""
        out.append((label, picture_redaction.loose(term) if sum(ch.isdigit() for ch in term) >= 4 else rx))
    return out


def _misread(matchers: list[tuple[str, re.Pattern[str]]]) -> list[tuple[str, re.Pattern[str]]]:
    """The same patterns for words a scan reader may have got slightly wrong."""
    return [(label, MISREAD_PATTERNS[name]) for label, _ in matchers if (name := label.removeprefix("pattern:")) in MISREAD_PATTERNS]


def _is_signed(pdf: pikepdf.Pdf) -> bool:
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return False
    fields = acro.get("/Fields")
    if not isinstance(fields, Array):
        return False
    for f in fields:
        if isinstance(f, Dictionary) and f.get("/FT") == Name("/Sig") and "/V" in f:
            return True
    return False


def _match_id(source_sha: str, page_index: int, start: int, end: int, label: str, text: str) -> str:
    payload = json.dumps([source_sha, page_index, start, end, label, text], separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()[:24]


def _read_attachment_stream(stream: Stream, limit: int) -> bytes:
    """Bound stream expansion before asking a PDF parser to extract text."""
    length = stream.get("/Length")
    if type(length) is not int or not 0 <= length <= limit:
        raise _AttachmentScanLimit
    data = stream.read_raw_bytes()
    if len(data) > limit:
        raise _AttachmentScanLimit
    if not data:
        return data
    filters = stream.get("/Filter")
    filters = list(filters) if isinstance(filters, Array) else [filters] if filters else []
    for filter_name in filters:
        if filter_name == Name.FlateDecode:
            decoder = zlib.decompressobj()
            data = decoder.decompress(data, limit + 1)
            if len(data) > limit or decoder.unconsumed_tail:
                raise _AttachmentScanLimit
            if not decoder.eof:
                raise ValueError("Truncated Flate stream.")
        elif filter_name == Name.ASCII85Decode:
            if data.count(b"z") * 4 > limit:
                raise _AttachmentScanLimit
            data = a85decode(data.strip(), adobe=True, ignorechars=b" \t\n\r\v\f\0")
        elif filter_name == Name.ASCIIHexDecode:
            data = b"".join(data.partition(b">")[0].split())
            data = bytes.fromhex((data + (b"0" if len(data) % 2 else b"")).decode("ascii"))
        else:
            raise ValueError("Unsupported stream encoding.")
        if len(data) > limit:
            raise _AttachmentScanLimit
    parms = stream.get("/DecodeParms")
    if parms is not None:
        # Undo predictors after validating each filter's expansion above.
        for options in parms if isinstance(parms, Array) else [parms]:
            if isinstance(options, Dictionary):
                dimensions = [options.get(key, 1) for key in ("/Columns", "/Colors", "/BitsPerComponent")]
                if any(type(value) is not int or not 0 < value <= limit for value in dimensions):
                    raise _AttachmentScanLimit
                if dimensions[0] * dimensions[1] * dimensions[2] > limit * 8:
                    raise _AttachmentScanLimit
        data = stream.read_bytes()
        if len(data) > limit:
            raise _AttachmentScanLimit
    return data


def _attachment_specs(pdf: pikepdf.Pdf):
    """Find name-tree attachments and file specifications on pages and annotations."""
    seen: set[tuple[int, int]] = set()
    for name in pdf.attachments:
        try:
            spec = pdf.attachments[name].obj
        except (pikepdf.PdfError, ValueError, RuntimeError):
            yield str(name), None
            continue
        if spec.is_indirect:
            seen.add(spec.objgen)
        yield str(name), spec
    for owner in (pdf.Root, *[page.obj for page in pdf.pages]):
        associated = owner.get("/AF")
        specs = list(associated) if isinstance(associated, Array) else []
        annots = owner.get("/Annots")
        if isinstance(annots, Array):
            for annot in annots:
                if not isinstance(annot, Dictionary):
                    continue
                if "/FS" in annot:
                    specs.append(annot["/FS"])
                if isinstance(annot.get("/AF"), Array):
                    specs.extend(annot["/AF"])
        for spec in specs:
            if not isinstance(spec, Dictionary) or spec.objgen in seen:
                continue
            if spec.is_indirect:
                seen.add(spec.objgen)
            yield str(spec.get("/UF") or spec.get("/F") or "unnamed attachment"), spec
    for spec in pdf.objects:
        if isinstance(spec, Dictionary) and "/EF" in spec and spec.objgen not in seen:
            yield str(spec.get("/UF") or spec.get("/F") or "unnamed attachment"), spec


def _attachment_stream_ids(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    ids = set()
    try:
        for _, spec in _attachment_specs(pdf):
            files = spec.get("/EF") if isinstance(spec, Dictionary) else None
            if isinstance(files, Dictionary):
                ids.update(stream.objgen for stream in files.values() if isinstance(stream, Stream))
    except (pikepdf.PdfError, ValueError, RuntimeError):
        pass
    return ids


def _scan_attachments(pdf: pikepdf.Pdf, matchers, hits: dict[str, list[str]]) -> None:
    remaining = MAX_ATTACHMENT_SCAN_BYTES

    def record(bucket: str, name: str) -> None:
        if name not in hits[bucket]:
            hits[bucket].append(name)

    def matches(text: str) -> bool:
        return any(rx.search(text) for _, rx in matchers)

    def matches_bytes(data: bytes) -> bool:
        if matches(data.decode("utf-8", errors="replace")) or matches(data.decode("latin1")):
            return True
        if b"\0" in data:
            return any(matches(data[offset:].decode(encoding, errors="replace"))
                       for encoding in ("utf-16-be", "utf-16-le") for offset in (0, 1))
        return False

    def read(stream: Stream) -> bytes:
        nonlocal remaining
        data = _read_attachment_stream(stream, min(remaining, MAX_ATTACHMENT_BYTES))
        remaining -= len(data)
        return data

    def scan_pdf(data: bytes, name: str, depth: int) -> None:
        with pikepdf.open(BytesIO(data), attempt_recovery=False) as nested:
            if nested.is_encrypted or len(nested.objects) > MAX_ATTACHMENT_PDF_OBJECTS:
                raise ValueError("Encrypted or oversized attachment.")
            walk(nested, name, depth + 1)
            # Embedded-file payloads are checked separately under their own paths.
            embedded = _attachment_stream_ids(nested)
            too_large = False
            for obj in nested.objects:
                if not isinstance(obj, Stream) or obj.objgen in embedded or obj.get("/Type") == Name.EmbeddedFile:
                    continue
                try:
                    if matches_bytes(read(obj)):
                        record("attachments", name)
                except _AttachmentScanLimit:
                    too_large = True
                    record("attachmentsNotChecked", name)
                except (pikepdf.PdfError, ValueError, zlib.error, RuntimeError):
                    record("attachmentsNotChecked", name)
            if not too_large:
                with pdfium.PdfDocument(data) as document:
                    for page in document:
                        text_page = page.get_textpage()
                        try:
                            count = text_page.count_chars()
                            text = text_page.get_text_range(0, count).replace("\r\n", "\n") if count else ""
                            if matches(text) or matches(" ".join(text.split())):
                                record("attachments", name)
                        finally:
                            text_page.close()
                            page.close()
            # Scan parsed strings as well as bytes, since dictionaries can be compressed
            # in object streams or encode text using PDF string escapes.
            def check_strings(obj: Any, depth: int = 0) -> None:
                if depth > 32:
                    record("attachmentsNotChecked", name)
                elif isinstance(obj, pikepdf.String):
                    if matches(str(obj)):
                        record("attachments", name)
                elif isinstance(obj, (Dictionary, Array, Stream)):
                    values = obj if isinstance(obj, Array) else (obj[key] for key in obj.keys())
                    for value in values:
                        if not isinstance(value, (Dictionary, Array, Stream)) or not value.is_indirect:
                            check_strings(value, depth + 1)

            for obj in nested.objects:
                check_strings(obj)
            if nested.get_warnings():
                record("attachmentsNotChecked", name)

    def walk(document: pikepdf.Pdf, parent: str = "", depth: int = 1) -> None:
        try:
            specs = list(_attachment_specs(document))
        except (pikepdf.PdfError, ValueError, RuntimeError):
            record("attachmentsNotChecked", parent or "embedded file name tree")
            return
        for filename, spec in specs:
            name = f"{parent}/{filename}" if parent else filename
            files = spec.get("/EF") if isinstance(spec, Dictionary) else None
            if depth > MAX_ATTACHMENT_DEPTH or not isinstance(files, Dictionary) or not files:
                record("attachmentsNotChecked", name)
                continue
            seen_streams: set[tuple[int, int]] = set()
            for stream in files.values():
                if not isinstance(stream, Stream):
                    record("attachmentsNotChecked", name)
                    continue
                if stream.objgen in seen_streams:
                    continue
                seen_streams.add(stream.objgen)
                try:
                    data = read(stream)
                    extension = Path(filename).suffix.lower()
                    mime = str(stream.get("/Subtype", ""))
                    if extension == ".pdf" or mime == "/application/pdf" or b"%PDF-" in data[:1024]:
                        hits_before = len(hits["attachments"])
                        try:
                            scan_pdf(data, name, depth)
                        finally:
                            if len(hits["attachments"]) == hits_before and matches_bytes(data):
                                record("attachments", name)
                    else:
                        if matches_bytes(data):
                            record("attachments", name)
                        if (data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\xd0\xcf\x11\xe0",
                                             b"\x1f\x8b", b"7z\xbc\xaf", b"Rar!", b"BZh", b"\xfd7zXZ"))
                                or extension in {".zip", ".7z", ".rar", ".gz", ".tar", ".doc", ".docx",
                                                 ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp"}
                                or b"\0" in data and not data.startswith((b"\xff\xfe", b"\xfe\xff"))):
                            record("attachmentsNotChecked", name)
                except (pikepdf.PdfError, pdfium.PdfiumError, ValueError, zlib.error, RuntimeError):
                    record("attachmentsNotChecked", name)

    walk(pdf)


def _inline_words(drawing: Any) -> list[tuple[str, str]] | None:
    """Words for screen readers that the drawing steps hold, or name, in order, and what each is for.
    None when the steps cannot be read."""
    out: list[tuple[str, str]] = []
    held = (drawing.obj if isinstance(drawing, pikepdf.Page) else drawing).get("/Resources")
    if held is None and isinstance(drawing, pikepdf.Page):
        held = picture_redaction._inherited(drawing.obj, "/Resources")
    named = held.get("/Properties") if isinstance(held, Dictionary) else None
    try:
        for operands, _ in pikepdf.parse_content_stream(drawing, "BDC DP"):
            for o in operands:
                if isinstance(o, Name) and isinstance(named, Dictionary):
                    o = named.get(str(o))
                if isinstance(o, Dictionary):
                    out += [(str(k), str(v)) for k, v in o.items() if isinstance(v, pikepdf.String)]
    except (pikepdf.PdfError, ValueError, RuntimeError, TypeError):
        return None
    return out


def _in_pieces(texts: list[str], wanted: str) -> bool:
    """Whether words for screen readers could hold a removed number in pieces. They may be stored in any order."""
    digits = "".join(ch for ch in wanted if ch.isdigit())
    if len(digits) < 6:
        return False
    parts = [run for text in texts for run in re.findall(r"\d+", picture_redaction.squeezed(text))]
    if any(digits[i:i + 4] in part for part in parts for i in range(len(digits) - 3)):
        return True
    return not Counter(digits) - Counter("".join(part for part in parts if part in digits))


def _says(words: list[tuple[str, str]], gone: set[str]) -> bool:
    """Whether words for screen readers hold one of these, whole or in pieces."""
    wanted = {picture_redaction.squeezed(w) for w in gone} - {""}
    return any(w in picture_redaction.squeezed(text) for text in _spoken(words) for w in wanted) or any(
        _in_pieces([text for _, text in words], w) for w in wanted)


def _spoken(words: list[tuple[str, str]]) -> list[str]:
    """Each piece, and the pieces of one kind end to end, as a screen reader says them."""
    return [text for _, text in words] + ["".join(text for kind, text in words if kind == one) for one in dict.fromkeys(kind for kind, _ in words)]


def _all_text(one: Any) -> str:
    out = one.text or ""
    for kid in one:
        name = kid.tag.rsplit("}", 1)[-1].lower() if isinstance(kid.tag, str) else ""
        out += (" " if name in ("p", "div", "li", "br") and out else "") + (_all_text(kid) if name else "") + (kid.tail or "")
    return out


def _shown_words(text: str) -> str:
    """Formatted words without their formatting."""
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", lambda m: html.escape(m.group(1)), text, flags=re.DOTALL)
    try:
        # Read as a program that shows it would. One with its own definitions is only searched.
        if "<!" not in re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL):
            return _all_text(ElementTree.fromstring(text.strip()))
    except (ElementTree.ParseError, ValueError):
        pass
    return html.unescape(re.sub(r"<[^>]*>", "", re.sub(r"</(?:p|div|li)>|<br[^>]*>", " ", text, flags=re.IGNORECASE)))


def _scan_non_stream_targets(pdf: pikepdf.Pdf, matchers: list[tuple[str, re.Pattern[str]]]) -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {
        "metadata": [],
        "xmp": [],
        "outlines": [],
        "annotations": [],
        "tags": [],
        "attachments": [],
        "attachmentsNotChecked": [],
    }

    def check(bucket: str, text: str, where: str) -> None:
        if not text:
            return
        for _, rx in matchers:
            if rx.search(text.translate(LOOKALIKES)):
                hits[bucket].append(where)
                return

    for p_idx, page in enumerate(pdf.pages):
        kept = _inline_words(page)
        for text in _spoken(kept or []):
            check("tags", text, f"p{p_idx + 1}:words for screen readers")

    for k, v in pdf.docinfo.items():
        if isinstance(v, pikepdf.String):
            check("metadata", str(v), f"/Info{k}")

    meta = pdf.Root.get("/Metadata")
    if isinstance(meta, Stream):
        check("xmp", bytes(meta.read_bytes()).decode("utf-8", errors="replace"), "/Metadata")

    def walk_outline(node: Any) -> None:
        seen: set[tuple[int, int]] = set()
        curr = node
        while isinstance(curr, Dictionary):
            if curr.objgen != (0, 0):
                if curr.objgen in seen:
                    break
                seen.add(curr.objgen)
            title = curr.get("/Title")
            if isinstance(title, pikepdf.String):
                check("outlines", str(title), f"/Outline:{curr.objgen}")
            if "/First" in curr:
                walk_outline(curr["/First"])
            curr = curr.get("/Next")

    if "/Outlines" in pdf.Root:
        walk_outline(pdf.Root["/Outlines"])

    for p_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for a_idx, annot in enumerate(annots):
            if not isinstance(annot, Dictionary):
                continue
            for key in ("/Contents", "/T", "/Subj"):
                if key in annot and isinstance(annot[key], pikepdf.String):
                    check("annotations", str(annot[key]), f"p{p_idx + 1}:annot{a_idx}{key}")
            ap = annot.get("/AP")
            if isinstance(ap, Dictionary) and isinstance(ap.get("/N"), Stream):
                raw_ap = bytes(ap["/N"].read_bytes()).decode("latin1", errors="replace")
                check("annotations", raw_ap, f"p{p_idx + 1}:annot{a_idx}/AP/N")

    if "/StructTreeRoot" in pdf.Root:
        visited: set[tuple[int, int]] = set()

        def walk_struct(node: Any) -> None:
            if not isinstance(node, Dictionary):
                return
            if node.objgen != (0, 0):
                if node.objgen in visited:
                    return
                visited.add(node.objgen)
            for key in ("/ActualText", "/Alt", "/T"):
                if key in node and isinstance(node[key], pikepdf.String):
                    check("tags", str(node[key]), f"/Struct:{node.objgen}{key}")
            kids = node.get("/K")
            if isinstance(kids, Array):
                for k in kids:
                    walk_struct(k)
            elif isinstance(kids, Dictionary):
                walk_struct(kids)

        walk_struct(pdf.Root["/StructTreeRoot"])

    _scan_attachments(pdf, matchers, hits)
    return hits


def _page_matches_pdfium(data: bytes, source_sha: str, matchers: list[tuple[str, re.Pattern[str]]], scanned: list[int], columns: set) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    with pdfium.PdfDocument(data) as doc:
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            tp = page.get_textpage()
            try:
                count = tp.count_chars()
                full = picture_redaction.characters(tp)
                # Normalize CRLF/LF for cross-line search while keeping char index mapping
                norm_chars: list[str] = []
                idx_map: list[int] = []
                i = 0
                while i < len(full):
                    ch = full[i]
                    if ch == "\r":
                        if i + 1 < len(full) and full[i + 1] == "\n":
                            i += 1
                        norm_chars.append(" ")
                        idx_map.append(i)
                    elif ch == "\n":
                        norm_chars.append(" ")
                        idx_map.append(i)
                    else:
                        norm_chars.append(ch)
                        idx_map.append(i)
                    i += 1
                raw_text = "".join(norm_chars)
                norm_text = raw_text.translate(LOOKALIKES)

                seen_spans: set[tuple[int, int]] = set()
                for label, rx, sure in [(*one, True) for one in matchers] + (
                        [(*one, False) for one in _misread(matchers)] if p_idx + 1 in scanned else []):
                    def letters(start: int, end: int) -> list[tuple[int, int, list[float]]]:
                        return [(k - start, 1, list(tp.get_charbox(idx_map[k]))) for k in range(start, end)
                                if idx_map[k] < count and not norm_text[k].isspace()]

                    for first, last, together in picture_redaction.held_matches(rx, norm_text, letters):
                        if not together:
                            # Numbers of three columns, not one number.
                            columns.add((p_idx, re.sub(r"\s+", "", raw_text[first:last])))
                            continue
                        span = (first, last)
                        if span in seen_spans or (not sure and any(span[0] < b and a < span[1] for a, b in seen_spans)):
                            continue
                        seen_spans.add(span)
                        raw_start = idx_map[first]
                        raw_end = idx_map[last - 1] + 1
                        matched_str = raw_text[first:last]
                        rects: list[list[float]] = []
                        for ci in range(raw_start, raw_end):
                            if ci < count and full[ci] not in ("\r", "\n", " "):
                                try:
                                    l, b, r, t = tp.get_charbox(ci)
                                    if all(math.isfinite(v) for v in (l, b, r, t)) and (r > l or t > b):
                                        rects.append([round(min(l, r), 2), round(min(b, t), 2), round(max(l, r), 2), round(max(b, t), 2)])
                                except pdfium.PdfiumError:
                                    pass
                        if not rects:
                            continue
                        # Group into line boxes so cross-line matches draw clean per-line boxes
                        merged = _merge_char_boxes(rects, picture_redaction.sideways(tp, raw_start))
                        mid = _match_id(source_sha, p_idx, raw_start, raw_end, label, matched_str)
                        matches.append({
                            "matchId": mid,
                            "pageIndex": p_idx,
                            "pageNumber": p_idx + 1,
                            "matcher": label,
                            "text": matched_str,
                            "maskedText": _mask_preview(matched_str),
                            "charRange": [raw_start, raw_end],
                            "boxesPdfPt": merged,
                        })
                        if len(matches) > MAX_MATCHES:
                            raise _too_many()
            finally:
                tp.close()
                page.close()
    return matches


def _merge_char_boxes(boxes: list[list[float]], sideways: bool = False) -> list[list[float]]:
    """One box for each line. A box for each letter would show how wide the letter was."""
    if not boxes:
        return []
    if sideways:
        return [[y0, x0, y1, x1] for x0, y0, x1, y1 in _merge_char_boxes([[y0, x0, y1, x1] for x0, y0, x1, y1 in boxes])]
    groups: list[list[float]] = [list(boxes[0])]
    for bx in boxes[1:]:
        cur = groups[-1]
        # Same line if vertical overlap is substantial and horizontal gap is modest
        y_overlap = min(cur[3], bx[3]) - max(cur[1], bx[1])
        h_min = max(1.0, min(cur[3] - cur[1], bx[3] - bx[1]))
        if y_overlap > 0.3 * h_min and min(abs(bx[0] - cur[2]), abs(cur[0] - bx[2])) < 24.0:
            cur[0] = min(cur[0], bx[0])
            cur[1] = min(cur[1], bx[1])
            cur[2] = max(cur[2], bx[2])
            cur[3] = max(cur[3], bx[3])
        else:
            groups.append(list(bx))
    return [[round(v, 2) for v in g] for g in groups]


def _extract_tounicode_map(font_obj: Any) -> dict[int, str]:
    cmap: dict[int, str] = {}
    if not isinstance(font_obj, Dictionary):
        return cmap
    tu = font_obj.get("/ToUnicode")
    if not isinstance(tu, Stream):
        return cmap
    raw = bytes(tu.read_bytes()).decode("latin1", errors="replace")
    for m in re.finditer(r"beginbfchar(.*?)endbfchar", raw, re.S):
        for line in m.group(1).splitlines():
            pair = re.findall(r"<([0-9A-Fa-f]+)>", line)
            if len(pair) == 2:
                src = int(pair[0], 16)
                dst = bytes.fromhex(pair[1]).decode("utf-16-be", errors="replace")
                cmap[src] = dst
    for m in re.finditer(r"beginbfrange(.*?)endbfrange", raw, re.S):
        for line in m.group(1).splitlines():
            arr_m = re.match(r"\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]", line)
            if arr_m:
                start = int(arr_m.group(1), 16)
                for offset, hx in enumerate(re.findall(r"<([0-9A-Fa-f]+)>", arr_m.group(3))):
                    cmap[start + offset] = bytes.fromhex(hx).decode("utf-16-be", errors="replace")
                continue
            vals = re.findall(r"<([0-9A-Fa-f]+)>", line)
            if len(vals) == 3:
                start, end, dst0 = int(vals[0], 16), int(vals[1], 16), int(vals[2], 16)
                width = len(vals[2]) // 2
                for code in range(start, min(end + 1, start + 1024)):
                    d = dst0 + (code - start)
                    cmap[code] = d.to_bytes(max(2, width), "big").decode("utf-16-be", errors="replace")
    return cmap


def _decode_pdf_bytes(raw: bytes, font_obj: Any, cmap: dict[int, str]) -> list[tuple[int, int, str]]:
    """Return list of (byte_start, byte_end, unicode_char)."""
    subtype = str(font_obj.get("/Subtype", "")) if isinstance(font_obj, Dictionary) else ""
    out: list[tuple[int, int, str]] = []
    if subtype == "/Type0" and len(raw) % 2 == 0:
        for i in range(0, len(raw), 2):
            code = int.from_bytes(raw[i:i + 2], "big")
            ch = cmap.get(code, "")
            if not ch:
                try:
                    ch = raw[i:i + 2].decode("utf-16-be")
                except UnicodeDecodeError:
                    ch = "\ufffd"
            out.append((i, i + 2, ch))
    else:
        for i, b in enumerate(raw):
            ch = cmap.get(b)
            if ch is None:
                ch = bytes([b]).decode("cp1252", errors="replace")
            out.append((i, i + 1, ch))
    return out


def _parse_cid_widths(cid_font: Dictionary) -> tuple[dict[int, float], float]:
    try:
        dw = float(cid_font.get("/DW", 1000))
    except (TypeError, ValueError):
        dw = 1000.0
    width_map: dict[int, float] = {}
    w_arr = cid_font.get("/W")
    if isinstance(w_arr, Array):
        i = 0
        n = len(w_arr)
        while i + 1 < n:
            try:
                c_first = int(w_arr[i])
            except (TypeError, ValueError):
                break
            nxt = w_arr[i + 1]
            if isinstance(nxt, Array):
                for offset, w_val in enumerate(nxt):
                    try:
                        width_map[c_first + offset] = float(w_val)
                    except (TypeError, ValueError):
                        pass
                i += 2
            elif i + 2 < n:
                try:
                    c_last = int(nxt)
                    w_val = float(w_arr[i + 2])
                    for cid in range(c_first, min(c_last + 1, c_first + 65536)):
                        width_map[cid] = w_val
                except (TypeError, ValueError):
                    pass
                i += 3
            else:
                break
    return width_map, dw


@lru_cache(maxsize=None)
def _standard_widths(name: str) -> dict[str, float]:
    """Letter widths of a font every PDF reader has built in, which a file need not list."""
    plain = name.lstrip("/").replace(" ", "")
    family = next((f for k, f in (("arial", "Helvetica"), ("helvetica", "Helvetica"), ("courier", "Courier"), ("times", "Times"),
                                  ("symbol", "Symbol"), ("zapf", "ZapfDingbats")) if plain.lower().startswith(k)), None)
    if family is None:
        return {}
    bold, slant = "bold" in plain.lower(), "italic" in plain.lower() or "oblique" in plain.lower()
    if family == "Times":
        family += {(False, False): "-Roman", (True, False): "-Bold", (False, True): "-Italic", (True, True): "-BoldItalic"}[bold, slant]
    elif family in ("Helvetica", "Courier"):
        family += {(False, False): "", (True, False): "-Bold", (False, True): "-Oblique", (True, True): "-BoldOblique"}[bold, slant]
    out: dict[str, float] = {}
    with pdfium.PdfDocument.new() as doc:
        font = pdfium_c.FPDFText_LoadStandardFont(doc, family.encode())
        if not font:
            return {}
        width = ctypes.c_float()
        for code in range(32, 256):
            ch = bytes([code]).decode("cp1252", errors="ignore")
            if ch and pdfium_c.FPDFFont_GetGlyphWidth(font, ord(ch), 1000.0, width):
                out[ch] = width.value
        pdfium_c.FPDFFont_Close(font)
    return out


def _get_font_width_1000(
    font_obj: Any,
    code: int,
    cid_cache: dict[int, tuple[dict[int, float], float]] | None = None,
) -> float:
    if not isinstance(font_obj, Dictionary):
        return 500.0
    if font_obj.get("/Subtype") == Name("/Type0"):
        descendants = font_obj.get("/DescendantFonts")
        if isinstance(descendants, Array) and len(descendants) > 0 and isinstance(descendants[0], Dictionary):
            cid_font = descendants[0]
            cache_key = id(cid_font)
            if cid_cache is not None and cache_key in cid_cache:
                width_map, dw = cid_cache[cache_key]
            else:
                width_map, dw = _parse_cid_widths(cid_font)
                if cid_cache is not None:
                    cid_cache[cache_key] = (width_map, dw)
            return width_map.get(code, dw)
        return 1000.0
    widths = font_obj.get("/Widths")
    first = int(font_obj.get("/FirstChar", 0) or 0)
    if isinstance(widths, Array):
        idx = code - first
        if 0 <= idx < len(widths):
            try:
                return float(widths[idx])
            except (TypeError, ValueError):
                pass
    fd = font_obj.get("/FontDescriptor")
    if isinstance(fd, Dictionary) and "/MissingWidth" in fd:
        try:
            return float(fd["/MissingWidth"])
        except (TypeError, ValueError):
            pass
    ch = bytes([code]).decode("cp1252", errors="ignore") if 0 <= code < 256 else ""
    return _standard_widths(str(font_obj.get("/BaseFont", ""))).get(ch, 500.0)


def _mat_mul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _point_to_box_dist(px: float, py: float, box: list[float]) -> float:
    dx = max(box[0] - px, 0.0, px - box[2])
    dy = max(box[1] - py, 0.0, py - box[3])
    return math.hypot(dx, dy)


def _excise_text_from_page(
    pdf: pikepdf.Pdf,
    page: Any,
    target_strings: set[str],
    matchers: list[tuple[str, re.Pattern[str]]],
    draw_boxes: list[list[float]],
    approved_matches: list[dict[str, Any]] | None = None,
    unselected_texts: set[str] | None = None,
) -> int:
    """Excise target characters from content stream `Tj`/`TJ`/`'`/`"` ops without rasterizing.

    Returns the count of character slots excised.
    """
    resources = page.obj.get("/Resources")
    font_dict = resources.get("/Font") if isinstance(resources, Dictionary) else Dictionary()
    cmaps: dict[str, dict[int, str]] = {}
    cid_cache: dict[int, tuple[dict[int, float], float]] = {}

    def get_font(fname: str) -> tuple[Any, dict[int, str]]:
        fobj = font_dict.get(fname) if isinstance(font_dict, Dictionary) else None
        if fname not in cmaps:
            cmaps[fname] = _extract_tounicode_map(fobj)
        return fobj, cmaps[fname]

    instructions = list(pikepdf.parse_content_stream(page))
    # Pass 1: collect every decoded character occurrence with tracked text/CTM geometry and Tc/Tw/Tfs
    identity = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    ctm = identity
    tm = identity
    tlm = identity
    current_font = ""
    font_size = 12.0
    tc = 0.0
    tw = 0.0
    tz = 1.0
    tl = 0.0
    gs_stack: list[tuple[tuple[float, ...], str, float, float, float, float, float]] = []

    char_stream: list[dict[str, Any]] = []
    op_strings: dict[tuple[int, int], tuple[bytes, Any, list[tuple[int, int, str]], float, float, float]] = {}

    def _record_string(op_idx: int, elem_idx: int, raw: bytes) -> None:
        nonlocal tm
        fobj, cmap = get_font(current_font)
        decoded = _decode_pdf_bytes(raw, fobj, cmap)
        op_strings[(op_idx, elem_idx)] = (raw, fobj, decoded, font_size, tc, tw)
        for cpos, (b0, b1, ch) in enumerate(decoded):
            trm = _mat_mul(tm, ctm)
            gx, gy = trm[4], trm[5]
            char_stream.append({
                "ch": ch,
                "op_idx": op_idx,
                "elem_idx": elem_idx,
                "char_pos": cpos,
                "x": gx,
                "y": gy,
                "font_size": font_size,
            })
            code = int.from_bytes(raw[b0:b1], "big")
            w0 = _get_font_width_1000(fobj, code, cid_cache)
            tw_add = tw if (b1 - b0 == 1 and code == 32) else 0.0
            tx = ((w0 / 1000.0) * font_size + tc + tw_add) * tz
            tm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx, 0.0), tm)

    for op_idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op == "q":
            gs_stack.append((ctm, current_font, font_size, tc, tw, tz, tl))
        elif op == "Q" and gs_stack:
            ctm, current_font, font_size, tc, tw, tz, tl = gs_stack.pop()
        elif op == "cm" and len(operands) >= 6:
            try:
                m_op = tuple(float(operands[i]) for i in range(6))
                ctm = _mat_mul(m_op, ctm)
            except (TypeError, ValueError):
                pass
        elif op in ("BT", "ET"):
            tm = identity
            tlm = identity
        elif op == "Tf" and len(operands) >= 2:
            current_font = str(operands[0])
            try:
                font_size = float(operands[1])
            except (TypeError, ValueError):
                pass
        elif op == "Tc" and operands:
            try:
                tc = float(operands[0])
            except (TypeError, ValueError):
                pass
        elif op == "Tw" and operands:
            try:
                tw = float(operands[0])
            except (TypeError, ValueError):
                pass
        elif op == "Tz" and operands:
            try:
                tz = float(operands[0]) / 100.0
            except (TypeError, ValueError):
                pass
        elif op == "TL" and operands:
            try:
                tl = float(operands[0])
            except (TypeError, ValueError):
                pass
        elif op == "Tm" and len(operands) >= 6:
            try:
                tm = tlm = tuple(float(operands[i]) for i in range(6))
            except (TypeError, ValueError):
                pass
            char_stream.append({"ch": " ", "op_idx": -1, "elem_idx": -1, "char_pos": -1, "x": 0.0, "y": 0.0, "font_size": font_size})
        elif op in ("Td", "TD") and len(operands) >= 2:
            try:
                tx_d, ty_d = float(operands[0]), float(operands[1])
                if op == "TD":
                    tl = -ty_d
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx_d, ty_d), tlm)
                tm = tlm
            except (TypeError, ValueError):
                pass
            char_stream.append({"ch": " ", "op_idx": -1, "elem_idx": -1, "char_pos": -1, "x": 0.0, "y": 0.0, "font_size": font_size})
        elif op == "T*":
            tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
            tm = tlm
            char_stream.append({"ch": " ", "op_idx": -1, "elem_idx": -1, "char_pos": -1, "x": 0.0, "y": 0.0, "font_size": font_size})
        elif op in ("Tj", "'", '"') and operands:
            if op == "'":
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                tm = tlm
            elif op == '"' and len(operands) >= 3:
                try:
                    tw = float(operands[0])
                    tc = float(operands[1])
                except (TypeError, ValueError):
                    pass
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                tm = tlm
            s_obj = operands[-1]
            if isinstance(s_obj, pikepdf.String):
                _record_string(op_idx, -1, bytes(s_obj))
        elif op == "TJ" and operands and isinstance(operands[0], Array):
            for el_idx, el in enumerate(operands[0]):
                if isinstance(el, pikepdf.String):
                    _record_string(op_idx, el_idx, bytes(el))
                else:
                    try:
                        adj = float(el)
                        tx_adj = (-adj / 1000.0) * font_size * tz
                        tm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx_adj, 0.0), tm)
                    except (TypeError, ValueError):
                        pass

    joined = "".join(c["ch"] for c in char_stream)
    excise_slots: set[tuple[int, int, int]] = set()

    # Build patterns that tolerate cross-line single whitespace introduced by Td/TD/T*/Tm
    def _flexible_literal(s: str) -> re.Pattern[str]:
        parts = [re.escape(part) for part in s.split()]
        return re.compile(r"\s*".join(parts)) if len(parts) > 1 else re.compile(re.escape(s))

    # Map approved matches to content-stream positions by geometry or char position (never per-text ordinal)
    if approved_matches is not None:
        unselected_set = unselected_texts or set()
        for am in approved_matches:
            t = am["text"]
            rx = re.compile(re.escape(t.translate(LOOKALIKES)).replace(r"\-", r"-\s*").replace(r"\ ", r"\s+"))
            cands = list(rx.finditer(joined.translate(LOOKALIKES)))
            if not cands:
                if t in unselected_set:
                    raise TextRedactionRefusal(
                        "PARTIAL_SELECTION_UNMAPPABLE",
                        "Approved partial match could not be located in page content stream.",
                    )
                continue
            boxes = am.get("boxesPdfPt") or []
            chosen: re.Match[str] | None = None
            if boxes:
                scored: list[tuple[float, float, re.Match[str]]] = []
                for cand in cands:
                    pts = [
                        (char_stream[pos]["x"], char_stream[pos]["y"], char_stream[pos]["font_size"])
                        for pos in range(cand.start(), cand.end())
                        if char_stream[pos]["op_idx"] >= 0 and char_stream[pos]["ch"].strip()
                    ]
                    if not pts:
                        continue
                    hits = 0
                    total_dist = 0.0
                    for gx, gy, gfs in pts:
                        tol = max(6.0, abs(gfs) * 0.75)
                        d = min(_point_to_box_dist(gx, gy, bx) for bx in boxes)
                        total_dist += d
                        if d <= tol:
                            hits += 1
                    hit_ratio = hits / len(pts)
                    if hit_ratio >= 0.5:
                        scored.append((hit_ratio, total_dist / len(pts), cand))
                if len(scored) == 1:
                    chosen = scored[0][2]
                elif len(scored) > 1:
                    scored.sort(key=lambda item: (-item[0], item[1]))
                    if scored[0][1] <= 4.0 and scored[1][1] >= 8.0:
                        chosen = scored[0][2]
                    else:
                        raise TextRedactionRefusal(
                            "PARTIAL_SELECTION_UNMAPPABLE",
                            "Approved partial match geometry overlaps multiple content-stream candidates.",
                        )
                elif len(cands) == 1 and t not in unselected_set:
                    chosen = cands[0]
                else:
                    raise TextRedactionRefusal(
                        "PARTIAL_SELECTION_UNMAPPABLE",
                        "Approved partial match could not be reliably mapped by geometry to a content-stream position.",
                    )
            else:
                if len(cands) == 1:
                    chosen = cands[0]
                else:
                    cr = am.get("charRange")
                    if isinstance(cr, list) and len(cr) == 2:
                        exact = [c for c in cands if c.start() == cr[0] and c.end() == cr[1]]
                        if len(exact) == 1:
                            chosen = exact[0]
                    if chosen is None:
                        raise TextRedactionRefusal(
                            "PARTIAL_SELECTION_UNMAPPABLE",
                            "Stream-only partial match has no geometry and cannot be uniquely mapped.",
                        )
            for pos in range(chosen.start(), chosen.end()):
                info = char_stream[pos]
                if info["op_idx"] >= 0:
                    excise_slots.add((info["op_idx"], info["elem_idx"], info["char_pos"]))
    else:
        plain = joined.translate(LOOKALIKES)
        active_patterns = [_flexible_literal(t.translate(LOOKALIKES)) for t in target_strings] + [rx for _, rx in matchers]
        for rx in active_patterns:
            for m in rx.finditer(plain):
                for pos in range(m.start(), m.end()):
                    info = char_stream[pos]
                    if info["op_idx"] >= 0:
                        excise_slots.add((info["op_idx"], info["elem_idx"], info["char_pos"]))

    if not excise_slots:
        return 0

    # Pass 2: rebuild instructions, replacing excised glyphs with TJ horizontal advance gaps
    new_instructions: list[tuple[list[Any], Operator]] = []
    for op_idx, (operands, operator) in enumerate(instructions):
        op = str(operator)
        if op in ("Tj", "'", '"') and (op_idx, -1) in op_strings:
            raw, fobj, decoded, op_fs, op_tc, op_tw = op_strings[(op_idx, -1)]
            if any((op_idx, -1, cp) in excise_slots for cp in range(len(decoded))):
                tj_items = _rebuild_as_tj_items(
                    raw, fobj, decoded, op_idx, -1, excise_slots,
                    font_size=op_fs, tc=op_tc, tw=op_tw, cid_cache=cid_cache,
                )
                if op == "'":
                    new_instructions.append(([], Operator("T*")))
                elif op == '"' and len(operands) >= 3:
                    new_instructions.append(([operands[0]], Operator("Tw")))
                    new_instructions.append(([operands[1]], Operator("Tc")))
                    new_instructions.append(([], Operator("T*")))
                new_instructions.append(([Array(tj_items)], Operator("TJ")))
                continue
        elif op == "TJ" and operands and isinstance(operands[0], Array):
            changed = False
            new_arr: list[Any] = []
            for el_idx, el in enumerate(operands[0]):
                key = (op_idx, el_idx)
                if key in op_strings and any(
                    (op_idx, el_idx, cp) in excise_slots for cp in range(len(op_strings[key][2]))
                ):
                    changed = True
                    raw, fobj, decoded, op_fs, op_tc, op_tw = op_strings[key]
                    new_arr.extend(_rebuild_as_tj_items(
                        raw, fobj, decoded, op_idx, el_idx, excise_slots,
                        font_size=op_fs, tc=op_tc, tw=op_tw, cid_cache=cid_cache,
                    ))
                else:
                    new_arr.append(el)
            if changed:
                new_instructions.append(([Array(new_arr)], Operator("TJ")))
                continue
        new_instructions.append((list(operands), operator))

    # The page may leave its own scale, position or clipping behind. Shut it in, so the boxes land where they belong.
    depth = lowest = 0
    for _, operator in new_instructions:
        depth += {"q": 1, "Q": -1}.get(str(operator), 0)
        lowest = min(lowest, depth)
    before, after = 1 - lowest, 1 - lowest + depth
    new_instructions = [([], Operator("q"))] * before + new_instructions + [([], Operator("Q"))] * after
    # Append solid black vector redaction rectangles strictly over excised glyph bounds
    if draw_boxes:
        new_instructions.append(([], Operator("q")))
        new_instructions.append(([0.0, 0.0, 0.0], Operator("rg")))
        for x0, y0, x1, y1 in draw_boxes:
            w = max(1.0, x1 - x0)
            h = max(1.0, y1 - y0)
            new_instructions.append(([round(x0 - 0.5, 2), round(y0 - 0.5, 2), round(w + 1.0, 2), round(h + 1.0, 2)], Operator("re")))
            new_instructions.append(([], Operator("f")))
        new_instructions.append(([], Operator("Q")))

    new_stream_bytes = pikepdf.unparse_content_stream(new_instructions)
    page.obj[Name("/Contents")] = pdf.make_indirect(Stream(pdf, new_stream_bytes))
    return len(excise_slots)


def _rebuild_as_tj_items(
    raw: bytes,
    fobj: Any,
    decoded: list[tuple[int, int, str]],
    op_idx: int,
    el_idx: int,
    excise_slots: set[tuple[int, int, int]],
    *,
    font_size: float = 12.0,
    tc: float = 0.0,
    tw: float = 0.0,
    cid_cache: dict[int, tuple[dict[int, float], float]] | None = None,
) -> list[Any]:
    items: list[Any] = []
    keep_buf = bytearray()
    skip_width = 0.0

    def flush_keep() -> None:
        if keep_buf:
            items.append(pikepdf.String(bytes(keep_buf)))
            keep_buf.clear()

    def flush_skip() -> None:
        nonlocal skip_width
        if skip_width != 0.0:
            # TJ negative displacement moves right in 1/1000 text space units
            items.append(round(-skip_width, 2))
            skip_width = 0.0

    for cpos, (b0, b1, _) in enumerate(decoded):
        if (op_idx, el_idx, cpos) in excise_slots:
            flush_keep()
            code = int.from_bytes(raw[b0:b1], "big")
            w0 = _get_font_width_1000(fobj, code, cid_cache)
            tw_add = tw if (b1 - b0 == 1 and code == 32) else 0.0
            extra_1000 = ((tc + tw_add) / font_size) * 1000.0 if font_size != 0.0 else 0.0
            skip_width += w0 + extra_1000
        else:
            flush_skip()
            keep_buf.extend(raw[b0:b1])
    flush_keep()
    flush_skip()
    return items


def _scrub_metadata_and_tags(pdf: pikepdf.Pdf, target_strings: set[str], matchers: list[tuple[str, re.Pattern[str]]]) -> int:
    scrubbed = 0

    def scrub_str(text: str) -> str:
        nonlocal scrubbed
        out = text
        for t in target_strings:
            rx = re.compile((r"(?<![0-9])" if t[:1].isdigit() else "") + re.escape(t) + (r"(?![0-9])" if t[-1:].isdigit() else ""))
            if rx.search(out):
                out = rx.sub("[REDACTED]", out)
                scrubbed += 1
        for _, rx in matchers:
            new_out, n = rx.subn("[REDACTED]", out)
            if n:
                out = new_out
                scrubbed += n
        return out

    for k in list(pdf.docinfo.keys()):
        v = pdf.docinfo.get(k)
        if isinstance(v, pikepdf.String):
            new_v = scrub_str(str(v))
            if new_v != str(v):
                pdf.docinfo[k] = new_v

    meta = pdf.Root.get("/Metadata")
    if isinstance(meta, Stream):
        xmp = bytes(meta.read_bytes()).decode("utf-8", errors="replace")
        new_xmp = scrub_str(xmp)
        if new_xmp != xmp:
            pdf.Root[Name("/Metadata")] = pdf.make_indirect(Stream(pdf, new_xmp.encode("utf-8"), Type=Name("/Metadata"), Subtype=Name("/XML")))

    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if not isinstance(annot, Dictionary):
                continue
            for key in ("/Contents", "/T", "/Subj"):
                if key in annot and isinstance(annot[key], pikepdf.String):
                    old = str(annot[key])
                    new = scrub_str(old)
                    if new != old:
                        annot[key] = new
            ap = annot.get("/AP")
            if isinstance(ap, Dictionary) and isinstance(ap.get("/N"), Stream):
                old_ap = bytes(ap["/N"].read_bytes()).decode("latin1", errors="replace")
                new_ap = scrub_str(old_ap)
                if new_ap != old_ap:
                    preserved = {
                        k: v for k, v in ap["/N"].items()
                        if str(k) not in ("/Filter", "/DecodeParms", "/Length", "/DL", "/F", "/FFilter", "/FDecodeParms")
                    }
                    new_stream = Stream(pdf, new_ap.encode("latin1"))
                    for k, v in preserved.items():
                        new_stream[k] = v
                    ap[Name("/N")] = pdf.make_indirect(new_stream)

    if "/Outlines" in pdf.Root:
        def walk_o(node: Any) -> None:
            seen: set[tuple[int, int]] = set()
            curr = node
            while isinstance(curr, Dictionary):
                if curr.objgen != (0, 0):
                    if curr.objgen in seen:
                        break
                    seen.add(curr.objgen)
                if "/Title" in curr and isinstance(curr["/Title"], pikepdf.String):
                    old = str(curr["/Title"])
                    new = scrub_str(old)
                    if new != old:
                        curr[Name("/Title")] = new
                if "/First" in curr:
                    walk_o(curr["/First"])
                curr = curr.get("/Next")

        walk_o(pdf.Root["/Outlines"])

    if "/StructTreeRoot" in pdf.Root:
        visited: set[tuple[int, int]] = set()

        def walk_s(node: Any) -> None:
            if not isinstance(node, Dictionary):
                return
            if node.objgen != (0, 0):
                if node.objgen in visited:
                    return
                visited.add(node.objgen)
            for key in ("/ActualText", "/Alt", "/T"):
                if key in node and isinstance(node[key], pikepdf.String):
                    old = str(node[key])
                    new = scrub_str(old)
                    if new != old:
                        node[key] = new
            kids = node.get("/K")
            if isinstance(kids, Array):
                for k in kids:
                    walk_s(k)
            elif isinstance(kids, Dictionary):
                walk_s(kids)

        walk_s(pdf.Root["/StructTreeRoot"])

    return scrubbed


def _verify_removed_independent(candidate: bytes, targets: set[str]) -> dict[str, Any]:
    """Verify ZERO occurrences of approved target strings in two independent extractors + raw bytes."""
    results: dict[str, Any] = {"extractors": {}, "rawBytesClean": True}
    # 1. pypdfium2
    pdfium_text_parts: list[str] = []
    with pdfium.PdfDocument(candidate) as doc:
        for i in range(len(doc)):
            p = doc[i]
            tp = p.get_textpage()
            try:
                cnt = tp.count_chars()
                if cnt > 0:
                    pdfium_text_parts.append(tp.get_text_range(0, cnt))
            finally:
                tp.close()
                p.close()
    pdfium_text = " ".join("\n".join(pdfium_text_parts).split())
    pdfium_leaks = [t for t in targets if t in pdfium_text]
    results["extractors"]["pypdfium2"] = {"leaks": pdfium_leaks, "clean": len(pdfium_leaks) == 0}

    # 2. Poppler pdftotext if present, else pypdf
    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(candidate)
            tf_path = Path(tf.name)
        try:
            proc = subprocess.run(["pdftotext", str(tf_path), "-"], capture_output=True, text=True, check=True)
            pop_text = " ".join(proc.stdout.split())
            pop_leaks = [t for t in targets if t in pop_text]
            results["extractors"]["pdftotext"] = {"leaks": pop_leaks, "clean": len(pop_leaks) == 0}
        finally:
            tf_path.unlink(missing_ok=True)
    else:
        reader = PdfReader(BytesIO(candidate))
        pypdf_text = " ".join(" ".join(pg.extract_text() or "" for pg in reader.pages).split())
        pypdf_leaks = [t for t in targets if t in pypdf_text]
        results["extractors"]["pypdf"] = {"leaks": pypdf_leaks, "clean": len(pypdf_leaks) == 0}

    # 3. Raw decompressed content streams & file bytes (no old revisions, no hidden UTF-16BE)
    raw_leaks: list[str] = []
    for t in targets:
        if t.encode("utf-8") in candidate or t.encode("utf-16-be") in candidate:
            raw_leaks.append(t)
    with pikepdf.open(BytesIO(candidate), attempt_recovery=False) as pdf:
        embedded = _attachment_stream_ids(pdf)
        for obj in pdf.objects:
            if isinstance(obj, Stream) and obj.objgen not in embedded and obj.get("/Type") != Name.EmbeddedFile:
                try:
                    buf = bytes(obj.read_bytes())
                    for t in targets:
                        if t.encode("latin1", errors="ignore") in buf or t.encode("utf-16-be") in buf:
                            if t not in raw_leaks:
                                raw_leaks.append(t)
                except (pikepdf.PdfError, ValueError):
                    pass
    results["rawBytesClean"] = len(raw_leaks) == 0
    results["rawLeaks"] = raw_leaks
    results["verified"] = all(e["clean"] for e in results["extractors"].values()) and results["rawBytesClean"]
    return results


def _verify_partial_occurrences(
    candidate: bytes,
    partial_dup_selected: list[dict[str, Any]],
    all_selected_ids: set[str],
    all_matches: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify approved duplicate occurrences are gone at their exact locations and counts decreased."""
    leaks: list[dict[str, Any]] = []
    by_page: dict[int, list[dict[str, Any]]] = {}
    for m in partial_dup_selected:
        by_page.setdefault(m["pageIndex"], []).append(m)

    pdfium_full_parts: list[str] = []
    with pdfium.PdfDocument(candidate) as doc:
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            tp = page.get_textpage()
            try:
                cnt = tp.count_chars()
                full = picture_redaction.characters(tp)
                pdfium_full_parts.append(full)
                if p_idx not in by_page:
                    continue
                char_boxes: list[tuple[str, float, float, float, float]] = []
                for ci in range(cnt):
                    ch = full[ci]
                    if ch in ("\r", "\n"):
                        continue
                    try:
                        l, b, r, t = tp.get_charbox(ci)
                        if all(math.isfinite(v) for v in (l, b, r, t)):
                            char_boxes.append((ch, min(l, r), min(b, t), max(l, r), max(b, t)))
                    except pdfium.PdfiumError:
                        pass
                for m in by_page[p_idx]:
                    boxes = m.get("boxesPdfPt") or []
                    if not boxes:
                        leaks.append({"matchId": m["matchId"], "reason": "no_geometry_for_location_verify"})
                        continue
                    region_chars: list[str] = []
                    for ch, l, b, r, t in char_boxes:
                        cx = (l + r) / 2.0
                        cy = (b + t) / 2.0
                        if any(
                            (bx[0] - 2.0 <= cx <= bx[2] + 2.0 and bx[1] - 2.0 <= cy <= bx[3] + 2.0)
                            for bx in boxes
                        ):
                            region_chars.append(ch)
                    region_text = " ".join("".join(region_chars).split())
                    target_norm = " ".join(m["text"].split())
                    target_compact = re.sub(r"\s+", "", m["text"])
                    region_compact = re.sub(r"\s+", "", region_text)
                    if target_norm in region_text or (target_compact and target_compact in region_compact):
                        leaks.append({
                            "matchId": m["matchId"],
                            "pageIndex": p_idx,
                            "reason": "target_still_present_in_region",
                        })
            finally:
                tp.close()
                page.close()

    dup_texts = {m["text"] for m in partial_dup_selected}
    pdfium_joined = " ".join("\n".join(pdfium_full_parts).split())

    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(candidate)
            tf_path = Path(tf.name)
        try:
            proc = subprocess.run(["pdftotext", str(tf_path), "-"], capture_output=True, text=True, check=True)
            second_joined = " ".join(proc.stdout.split())
            second_name = "pdftotext"
        finally:
            tf_path.unlink(missing_ok=True)
    else:
        reader = PdfReader(BytesIO(candidate))
        second_joined = " ".join(" ".join(pg.extract_text() or "" for pg in reader.pages).split())
        second_name = "pypdf"

    for t in dup_texts:
        # Also where the same account number stays with its label.
        expected_remaining = sum(
            1 for m in all_matches if (m["text"] == t or t in m["text"]) and m["matchId"] not in all_selected_ids
        )
        t_norm = " ".join(t.split())
        c1 = pdfium_joined.count(t_norm)
        c2 = second_joined.count(t_norm)
        if c1 > expected_remaining:
            leaks.append({"text": _mask_preview(t), "extractor": "pypdfium2", "found": c1, "expectedMax": expected_remaining})
        if c2 > expected_remaining:
            leaks.append({"text": _mask_preview(t), "extractor": second_name, "found": c2, "expectedMax": expected_remaining})

    return {
        "verified": len(leaks) == 0,
        "checkedCount": len(partial_dup_selected),
        "leaks": leaks,
    }


def _stream_crossline_matches(data: bytes, source_sha: str, matchers: list[tuple[str, re.Pattern[str]]], existing: list[dict[str, Any]], columns: set) -> list[dict[str, Any]]:
    """Also scan content-stream reading order so rotated pages don't invert cross-line matches."""
    extra: list[dict[str, Any]] = []
    found_keys = {(m["pageIndex"], re.sub(r"\s+", "", m["text"])) for m in existing} | columns
    with pdfium.PdfDocument(data) as doc,  pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        for p_idx, page in enumerate(pdf.pages):
            resources = page.obj.get("/Resources")
            font_dict = resources.get("/Font") if isinstance(resources, Dictionary) else Dictionary()
            cmaps: dict[str, dict[int, str]] = {}
            parts: list[str] = []
            cur_font = ""
            try:
                instructions = list(pikepdf.parse_content_stream(page))
            except (pikepdf.PdfError, ValueError, RuntimeError):
                continue
            for operands, operator in instructions:
                op = str(operator)
                if op == "Tf" and len(operands) >= 2:
                    cur_font = str(operands[0])
                elif op in ("Td", "TD", "T*", "Tm"):
                    if not parts or parts[-1] != " ":
                        parts.append(" ")
                elif op in ("Tj", "'", '"') and operands and isinstance(operands[-1], pikepdf.String):
                    fobj = font_dict.get(cur_font) if isinstance(font_dict, Dictionary) else None
                    if cur_font not in cmaps:
                        cmaps[cur_font] = _extract_tounicode_map(fobj)
                    parts.append("".join(ch for _, _, ch in _decode_pdf_bytes(bytes(operands[-1]), fobj, cmaps[cur_font])))
                elif op == "TJ" and operands and isinstance(operands[0], Array):
                    fobj = font_dict.get(cur_font) if isinstance(font_dict, Dictionary) else None
                    if cur_font not in cmaps:
                        cmaps[cur_font] = _extract_tounicode_map(fobj)
                    for el in operands[0]:
                        if isinstance(el, pikepdf.String):
                            parts.append("".join(ch for _, _, ch in _decode_pdf_bytes(bytes(el), fobj, cmaps[cur_font])))
            joined = "".join(parts)
            for label, rx in matchers:
                for m in rx.finditer(joined.translate(LOOKALIKES)):
                    text = joined[m.start():m.end()]
                    key = (p_idx, re.sub(r"\s+", "", text))
                    if key in found_keys:
                        continue
                    found_keys.add(key)
                    mid = _match_id(source_sha, p_idx, m.start(), m.end(), f"stream:{label}", text)
                    span, boxes = _find_letters(doc[p_idx], text)
                    if boxes and any(m["pageIndex"] == p_idx and picture_redaction.squeezed(m["text"]) == picture_redaction.squeezed(text)
                                     and all(_covered(b, m["boxesPdfPt"]) for b in boxes) for m in existing):
                        # The same words in the same place, with joined letters or a line end written another way.
                        continue
                    extra.append({
                        "matchId": mid,
                        "pageIndex": p_idx,
                        "pageNumber": p_idx + 1,
                        "matcher": label,
                        "text": text,
                        "maskedText": _mask_preview(text),
                        "charRange": span or [m.start(), m.end()],
                        "boxesPdfPt": boxes,
                    })
    return extra


def _find_letters(page: Any, text: str) -> tuple[list[int] | None, list[list[float]]]:
    """Where the page's text has these letters in a row, whatever spaces or line ends are between them."""
    read = page.get_textpage()
    try:
        full = picture_redaction.characters(read)
        at = [i for i, ch in enumerate(full[:read.count_chars()]) if not ch.isspace()]
        plain = "".join(full[i] for i in at).translate(LOOKALIKES)
        wanted = re.sub(r"\s+", "", text).translate(LOOKALIKES)
        span, boxes, start = None, [], plain.find(wanted) if wanted else -1
        while start >= 0:
            chars = at[start:start + len(wanted)]
            span = span or [chars[0], chars[-1] + 1]
            boxes += _merge_char_boxes([[round(v, 2) for v in read.get_charbox(i)] for i in chars], picture_redaction.sideways(read, chars[0]))
            start = plain.find(wanted, start + len(wanted))
        return span, boxes
    finally:
        read.close()


def _mark_matches(marks: list[dict[str, Any]], source_sha: str, matchers: list[tuple[str, re.Pattern[str]]]) -> list[dict[str, Any]]:
    """Matches in form boxes, stamps and notes, which the page's own text does not hold. The whole mark is the place."""
    out: list[dict[str, Any]] = []

    def add(label: str, text: str, found: list[dict[str, Any]], at: tuple[int, int, int] | None) -> None:
        text, boxes = " ".join(text.split()), [m["box"] for m in found]
        page, key = found[0]["page"], picture_redaction.squeezed(text)
        same = next((o for o in out if o["pageIndex"] == page and picture_redaction.squeezed(o["text"]) == key and o["note"] == found[0]["note"]), None)
        if same is not None:
            same["noteSpans"] += [at] if at else []
            return
        if len(out) >= MAX_MATCHES:
            raise _too_many()
        out.append({
            "matchId": _match_id(source_sha, page, len(out), len(out) + 1, f"mark:{label}", text),
            "pageIndex": page, "pageNumber": page + 1, "matcher": label, "text": text, "maskedText": _mask_preview(text),
            "charRange": [0, 0], "boxesPdfPt": boxes, "inMark": True,
            # Only the words of a comment, which may have an icon: there is nothing on the page to black out.
            "noteOnly": not any(m["field"] or m["picture"] or m["letters"].strip() or m["text"].strip() for m in found),
            "note": found[0]["note"], "noteSpans": [at] if at else [],
        })

    shown = [m for m in marks if not m["hidden"]]
    for mark in shown:
        for which, text in enumerate((*mark["values"], mark["letters"], mark["text"], re.sub(r"\s+", "", mark["letters"] or mark["text"]))):
            for label, rx in matchers:
                for m in (m for m in rx.finditer(text.translate(LOOKALIKES)) if m.group(0).strip()):
                    add(label, m.group(0), [mark], (which, m.start(), m.end()) if which < len(mark["values"]) else None)
    return out


def _seen_matches(
    data: bytes, source_sha: str, matchers: list[tuple[str, re.Pattern[str]]], marks: list[dict[str, Any]], existing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Matches a person sees on one line that the file stores in pieces: over several form boxes, partly printed
    and partly typed in, or drawn out of order. Their places are blacked out whole."""
    out: list[dict[str, Any]] = []
    squeezed = picture_redaction.squeezed
    with pdfium.PdfDocument(data) as doc:
        for page in range(len(doc)):
            typed = [(m["letters"] or m["values"][0], m["box"]) for m in marks
                     if m["page"] == page and not m["hidden"] and (m["letters"] or (m["field"] and m["values"]))]
            # A tall stamp or a box of many words is not part of a line.
            typed = [(word, box) for word, box in typed if len(word) <= 24 or box[3] - box[1] < 40]
            known = [m for m in existing if m["pageIndex"] == page and m["boxesPdfPt"]]
            in_boxes = [box for _, box in typed]
            lines = picture_redaction.lines_seen(doc[page], typed)
            # Each line, and then all of them for a number that runs on to the next line.
            # A row of more boxes than the number has comes first: where the number starts in it is a guess.
            rows = picture_redaction.crowded(lines)
            for some in [[], *([line] for line in lines + picture_redaction.box_parts(lines)), lines]:
                for label, rx in _in_lines(matchers):
                    columns = picture_redaction.under_labels(lines, ACCOUNT_ALONE) if label == "pattern:account" and some is lines else []
                    crowded = rows if label in ("pattern:ssn", "pattern:ein") and not some else []
                    for text, boxes in picture_redaction.find_in_lines(some, [rx] if label != "pattern:account" else [rx, SPLIT_ACCOUNT]) + columns + crowded:
                        if label == "pattern:account" and (text, boxes) not in columns and not ((m := rx.search(text)) and m[0] == text) and not any(b in in_boxes for b in boxes):
                            continue
                        if some is lines and "-" not in text and not label.startswith("literal:") and label != "pattern:account" and not (
                                (m := rx.search(text)) and m.groupdict().get("known")):
                            continue
                        boxes = _solid(boxes, in_boxes)
                        # Found before, or the same boxes read upside down.
                        if any((squeezed(text) in squeezed(m["text"]) or m.get("inMark")) and all(_covered(b, m["boxesPdfPt"]) for b in boxes)
                               for m in known + [o for o in out if o["pageIndex"] == page]):
                            continue
                        if len(out) >= MAX_MATCHES:
                            raise _too_many()
                        match = {
                            "matchId": _match_id(source_sha, page, len(out), len(out) + 1, f"seen:{label}", text),
                            "pageIndex": page, "pageNumber": page + 1, "matcher": label, "text": text, "maskedText": _mask_preview(text),
                            "charRange": [0, 0], "boxesPdfPt": boxes, "inMark": True,
                            # The form boxes among the places. Any other place is where the file says the letters are.
                            "seen": True, "formBoxes": [b for b in boxes if any(_covered(b, [f]) for f in in_boxes)],
                        }
                        plain = None if match["formBoxes"] else _letters_at(doc[page], text, boxes)
                        if plain:
                            # Letters in a row after all, so they can be taken out like any other words.
                            match = {k: v for k, v in match.items() if k not in ("inMark", "seen", "formBoxes")} | plain
                        out.append(match)
    return out


def _letters_at(page: Any, text: str, boxes: list[list[float]]) -> dict[str, Any] | None:
    """The words as the file has them, when its letters there are in a row and upright."""
    read = page.get_textpage()
    try:
        full = picture_redaction.characters(read)
        at = [i for i, ch in enumerate(full) if not ch.isspace()]
        plain = "".join(full[i] for i in at).translate(LOOKALIKES)
        wanted = re.sub(r"\s+", "", text).translate(LOOKALIKES)
        start = plain.find(wanted) if wanted else -1
        while start >= 0:
            chars = at[start:start + len(wanted)]
            if all(_covered(list(read.get_charbox(i)), boxes) for i in chars):
                return {"charRange": [chars[0], chars[-1] + 1], "text": " ".join(full[chars[0]:chars[-1] + 1].split())}
            start = plain.find(wanted, start + 1)
        return None
    finally:
        read.close()


def _solid(boxes: list[list[float]], in_boxes: list[list[float]]) -> list[list[float]]:
    """Form boxes as they are, and letters of the page as one box for each line."""
    letters = [box for box in boxes if box not in in_boxes]
    upright = len(letters) < 2 or abs(letters[-1][0] - letters[0][0]) >= abs(letters[-1][1] - letters[0][1])
    return [[round(v, 2) for v in box] for box in boxes if box in in_boxes] + _merge_char_boxes(letters, not upright)


def _place_strays(data: bytes, matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Look on the page for words that only the drawing order told of, such as a number that runs on to the next line
    of a turned page. One that is a known match read a letter too early or late is left out."""
    squeezed, out = picture_redaction.squeezed, []
    strays = [m for m in matches if not m["boxesPdfPt"]]
    if not strays:
        return matches
    lines: dict[int, list[Any]] = {}
    with pdfium.PdfDocument(data) as doc:
        for m in matches:
            if m["boxesPdfPt"]:
                out.append(m)
                continue
            own, page = squeezed(m["text"]), m["pageIndex"]
            others = [squeezed(o["text"]) for o in matches if o["pageIndex"] == page and o["boxesPdfPt"]]
            if any(own.endswith(o[:n]) or own.startswith(o[-n:]) for o in others for n in range(6, min(len(own), len(o)))):
                continue
            if page not in lines:
                lines[page] = picture_redaction.lines_seen(doc[page], [])
            found = picture_redaction.find_in_lines(lines[page], [picture_redaction.loose(m["text"])])
            places = [box for _, boxes in found for box in _solid(boxes, [])]
            if places and all(any(o["pageIndex"] == page and squeezed(o["text"]) == own and _covered(b, o["boxesPdfPt"]) for o in matches) for b in places):
                continue
            out.append({**m, "boxesPdfPt": places})
    return out


def _covered(box: list[float], boxes: list[list[float]]) -> bool:
    """Whether one of the boxes covers this one, give or take a hair."""
    size = (box[2] - box[0]) * (box[3] - box[1])
    return any(max(0.0, min(b[2], box[2]) - max(b[0], box[0])) * max(0.0, min(b[3], box[3]) - max(b[1], box[1])) >= 0.95 * size for b in boxes)


def _bare(match: dict[str, Any]) -> str:
    """An account number without its label, or nothing when this is no account number."""
    if match["matcher"] != "pattern:account":
        return ""
    number = re.sub(r"^" + _ACCOUNT, "", match["text"].translate(LOOKALIKES), flags=re.IGNORECASE).strip()
    return number if sum(ch.isdigit() for ch in number) >= 6 else ""


def _on_two_lines(boxes: list[list[float]]) -> bool:
    """Whether these places are on more than one line. In a line that is turned, they stand one above the other."""
    pairs = [(a, b) for i, a in enumerate(boxes) for b in boxes[:i]]
    return any(min(a[3], b[3]) <= max(a[1], b[1]) for a, b in pairs) and (
        any(min(a[2], b[2]) <= max(a[0], b[0]) for a, b in pairs) or all(b[2] - b[0] > b[3] - b[1] for b in boxes))


def _every_match(
    data: bytes, digest: str, matchers: list[tuple[str, re.Pattern[str]]], scanned: list[int],
) -> tuple[list[dict[str, Any]], list[tuple[str, re.Pattern[str]]]]:
    """All matches, and the search that finds them. An account number is found by its label first, and then wherever
    else it stands without one, such as in the title of the file or on the next page. An SSN or EIN that was found is
    searched once more in whatever groups it may stand."""
    matches = _all_matches(data, digest, matchers, scanned)
    # Without its last groups too: those may be another number on the next line.
    parts = {"".join(groups[:k]) for groups, two in ((re.split(r"[\s.-]+", _bare(m)), _on_two_lines(m["boxesPdfPt"])) for m in matches)
             for k in range(1 if two and any(len(g) > 1 for g in groups) else len(groups), len(groups) + 1)}
    numbers = sorted({n for n in parts if sum(ch.isdigit() for ch in n) >= 6}, key=lambda n: (-len(n), n))
    wider = {}
    if numbers:
        alone = "|".join("[ .-]{0,3}".join(re.escape(ch) for ch in n) for n in numbers)
        wider["pattern:account"] = re.compile(rf"{_ACCOUNT}{_ACCOUNT_NUMBER}|(?<![0-9])(?<![0-9]\.)(?P<known>{alone})(?![0-9]|\.[0-9])", re.IGNORECASE)
    for label, rx in matchers:
        nine = {d for m in matches if m["matcher"] == label for d in [re.sub(r"\D", "", m["text"])] if len(d) == 9}
        if label in _PLAIN and nine:
            # Every number that was found with its label is one of these, so now the label can stay.
            alone = "|".join(r"[\s.-]{0,3}".join(d) for d in sorted(nine))
            wider[label] = re.compile(rf"(?<![0-9])(?P<known>{alone})(?![0-9])|{_PLAIN[label]}")
    if not wider:
        return matches, matchers
    matchers = [(label, wider.get(label, rx)) for label, rx in matchers]
    matches = _all_matches(data, digest, matchers, scanned)
    squeezed = picture_redaction.squeezed

    def twice(m: dict[str, Any]) -> bool:
        # The number of a match that is listed with its label.
        return m["matcher"] == "pattern:account" and not m.get("noteOnly") and bool(m["boxesPdfPt"]) and any(
            o is not m and o["pageIndex"] == m["pageIndex"] and len(o["text"]) > len(m["text"]) and squeezed(m["text"]) in squeezed(o["text"])
            and all(_covered(b, o["boxesPdfPt"]) for b in m["boxesPdfPt"]) for o in matches if o["matcher"] == "pattern:account")

    return [m for m in matches if not twice(m)], matchers


def _numbers_to_check(data: bytes, matches: list[dict[str, Any]], matchers: list[tuple[str, re.Pattern[str]]]) -> list[int]:
    """Pages with a number that the search did not list and that may be one: six digits or more in an account search,
    nine in a search for SSNs or EINs, in whatever groups. Only a person can say what it is."""
    labels = {label for label, _ in matchers} & set(_LABELS)
    least, most = (6, 99) if "pattern:account" in labels else (9, 9)
    if not labels:
        return []
    named = re.compile(rf"(?:{'|'.join(_LABELS[one] for one in sorted(labels))})[^\d]{{0,25}}(?P<number>\d(?:[\s./-]{{0,3}}\d)*)", re.IGNORECASE)
    every = _marks(data)
    marks = [m for m in every if m["field"] and m["values"] and not m["hidden"]]
    # What a comment says is not on the page.
    noted = set()
    for mark in (m for m in every if not m["field"]):
        spans = [s for m in matches if m["pageIndex"] == mark["page"] and m.get("note") == mark["note"] for s in m["noteSpans"]]
        if any(not any(s[0] == which and s[1] < end and start < s[2] for s in spans) for which, text in enumerate(mark["values"])
               for start, end in picture_redaction.odd_numbers(text.translate(LOOKALIKES), least, most, named)):
            noted.add(mark["page"])
    out = []
    with pdfium.PdfDocument(data) as doc:
        for page in range(len(doc)):
            listed = [b for m in matches if m["pageIndex"] == page for b in m["boxesPdfPt"]]
            lines = picture_redaction.lines_seen(doc[page], [(m["letters"] or m["values"][0], m["box"]) for m in marks if m["page"] == page])
            places = picture_redaction.long_numbers(lines, least, most, named) + [boxes for _, boxes in picture_redaction.crowded(lines, 99)]
            if page in noted or any(not all(_covered(b, listed) for b in boxes) for boxes in places):
                out.append(page + 1)
    return out


def _to_look_at(data: bytes, matches: list[dict[str, Any]], matchers: list[tuple[str, re.Pattern[str]]]) -> dict[str, list[int]]:
    """Pages with something the search could not decide about, for a person to look at."""
    return {"stampsNotSearched": sorted({m["page"] + 1 for m in _marks(data) if m["picture"] and not m["hidden"]}),
            "numbersToCheck": _numbers_to_check(data, matches, matchers)}


def _all_matches(data: bytes, digest: str, matchers: list[tuple[str, re.Pattern[str]]], scanned: list[int]) -> list[dict[str, Any]]:
    columns: set[tuple[int, str]] = set()
    matches = _page_matches_pdfium(data, digest, matchers, scanned, columns)
    matches.extend(_stream_crossline_matches(data, digest, matchers, matches, columns))
    # A search for the end of a page finds no words.
    matches = [m for m in matches if m["text"].strip()]
    marks = _marks(data)
    matches.extend(_mark_matches(marks, digest, matchers))
    seen = _seen_matches(data, digest, matchers, marks, matches)
    # Words whose place the drawing order does not say may have been seen on the page after all.
    placed = {(m["pageIndex"], picture_redaction.squeezed(m["text"])) for m in seen}
    return _place_strays(data, [m for m in matches if m["boxesPdfPt"] or (m["pageIndex"], picture_redaction.squeezed(m["text"])) not in placed] + seen)


def _too_many() -> TextRedactionRefusal:
    return TextRedactionRefusal(
        "TOO_MANY_MATCHES",
        f"This PDF has more than {MAX_MATCHES:,} matches. Split it into smaller files, or search for fewer things at a time.",
    )


def search_sensitive_text(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise TextRedactionRefusal("INVALID_PATH", "Provide a source PDF path.")
    literals = command.get("terms") or []
    patterns = command.get("patterns") or []
    regexes = command.get("regexes") or []
    matchers = _compile_matchers(literals, patterns, regexes)
    try:
        data, digest = read_pdf_snapshot(path, operation="Sensitive text search")
    except (OSError, ValueError):
        raise TextRedactionRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise TextRedactionRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before searching.")
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise TextRedactionRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise TextRedactionRefusal("SIGNED_PDF", "Signed PDFs cannot be redacted without breaking signatures.")
        scans = _scans(pdf, data)
        matches, matchers = _every_match(data, digest, matchers, scans["scannedPages"])
        scans |= _to_look_at(data, matches, matchers)
        extra = _scan_non_stream_targets(pdf, matchers)
    return {
        "source_sha256": digest,
        "matchCount": len(matches),
        "matches": matches,
        "nonStreamHits": extra,
        **scans,
    }


def _scans(pdf: pikepdf.Pdf, data: bytes) -> dict[str, list[int]]:
    """Page numbers a person has to look at: words read from a scan are estimates, and a scan nobody read was not searched."""
    read, unread, small = picture_redaction.picture_pages(pdf, data)
    return {"scannedPages": [i + 1 for i in read], "pagesNotSearched": [i + 1 for i in unread],
            "smallPicturesNotSearched": [i + 1 for i in small]}


def _unplaced(index: int) -> TextRedactionRefusal:
    return TextRedactionRefusal(
        "PICTURE_UNMAPPABLE",
        f"Text was found on page {index + 1}, but not where it is in the picture. Use Redact a copy to black out the area.",
    )


def _same_spot(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two matches overlap, or may."""
    if a["pageIndex"] != b["pageIndex"]:
        return False
    if a.get("noteOnly") and b.get("noteOnly") and a["note"] == b["note"]:
        return any(x[0] == y[0] and x[1] < y[2] and y[1] < x[2] for x in a["noteSpans"] for y in b["noteSpans"])
    if a.get("noteOnly") or b.get("noteOnly"):
        return False
    if a.get("inMark") or b.get("inMark"):
        # A box is blacked out whole.
        return any(picture_redaction._overlap(box, b["boxesPdfPt"]) for box in a["boxesPdfPt"])
    if bool(a["boxesPdfPt"]) == bool(b["boxesPdfPt"]):
        return a["charRange"][0] < b["charRange"][1] and b["charRange"][0] < a["charRange"][1]
    # One was found in the page text and one only in the drawing order, so their places cannot be compared.
    one, two = picture_redaction.squeezed(a["text"]), picture_redaction.squeezed(b["text"])
    return one in two or two in one or any(
        one.endswith(two[:n]) or two.endswith(one[:n]) for n in range(1, min(len(one), len(two))))


def _too_close() -> TextRedactionRefusal:
    return TextRedactionRefusal(
        "TOO_CLOSE",
        "Text you chose lies over text you left, so one cannot be taken out without the other. Choose both, or use Redact a copy to black out the area.",
    )


def _drawings(pdf: pikepdf.Pdf) -> list[Any]:
    """Pages, and everything else with drawing steps: forms, patterns and the letters of some fonts."""
    shapes = [s for d in pdf.objects if isinstance(d, Dictionary) and isinstance(d.get("/CharProcs"), Dictionary) for s in d["/CharProcs"].values() if isinstance(s, Stream)]
    return [*pdf.pages, *(s for s in pdf.objects if isinstance(s, Stream) and (s.get("/Subtype") == Name.Form or s.get("/PatternType") == 1)), *shapes]


def _quiet(pdf: pikepdf.Pdf, wanted: set[str]) -> None:
    """Take out what stands in for print when it is read aloud or copied: it repeats the words of the page, whole or in
    pieces. Descriptions of pictures stay unless they have digits or a piece of a removed word."""
    words = [picture_redaction.squeezed(w) for w in wanted]

    def drop(one: Any) -> bool:
        before = len(one.keys())
        for key in ("/ActualText", "/Alt", "/E"):
            text = picture_redaction.squeezed(str(one[key])) if isinstance(one.get(key), pikepdf.String) else ""
            if key in one and (key == "/ActualText" or any(ch.isdigit() for ch in text) or any(w and text and (w in text or text in w) for w in words)):
                del one[key]
        return len(one.keys()) < before

    todo, seen = [*pdf.objects, *(page.obj for page in pdf.pages)], 0
    while todo and seen < 2_000_000:
        one = todo.pop()
        seen += 1
        if isinstance(one, (Dictionary, Stream)):
            drop(one)
            todo.extend(v for v in one.values() if isinstance(v, (Dictionary, Array)) and not v.is_indirect)
        elif isinstance(one, Array):
            todo.extend(v for v in one if isinstance(v, (Dictionary, Array)) and not v.is_indirect)
    for drawing in _drawings(pdf):
        if not _inline_words(drawing):
            continue
        steps = list(pikepdf.parse_content_stream(drawing))
        # A list, not any(): every step counts.
        if any([drop(o) for operands, operator in steps if str(operator) in ("BDC", "DP") for o in operands if isinstance(o, Dictionary)]):
            fresh = pikepdf.unparse_content_stream(steps)
            if isinstance(drawing, pikepdf.Page):
                drawing.obj.Contents = pdf.make_stream(fresh)
            else:
                drawing.write(fresh)


def _strip(pdf: pikepdf.Pdf) -> None:
    """Take out what a copy does not need and nobody sees: attached files, small stored pictures of pages, and what
    other programs stored for themselves."""
    for page in pdf.pages:
        notes = page.obj.get("/Annots")
        if isinstance(notes, Array):
            page.obj["/Annots"] = Array([n for n in notes if not (isinstance(n, Dictionary) and n.get("/Subtype") == Name.FileAttachment)])
    names = pdf.Root.get("/Names")
    if isinstance(names, Dictionary) and "/EmbeddedFiles" in names:
        del names["/EmbeddedFiles"]
    if "/Collection" in pdf.Root:
        del pdf.Root["/Collection"]
    todo, seen = [*pdf.objects, *(page.obj for page in pdf.pages)], 0
    while todo and seen < 2_000_000:
        one = todo.pop()
        seen += 1
        if isinstance(one, (Dictionary, Stream)):
            for key in ("/Thumb", "/PieceInfo", "/AF", "/EF", "/RF"):
                if key in one:
                    del one[key]
            todo.extend(v for v in one.values() if isinstance(v, (Dictionary, Array)) and not v.is_indirect)
        elif isinstance(one, Array):
            todo.extend(v for v in one if isinstance(v, (Dictionary, Array)) and not v.is_indirect)
    pdf.remove_unreferenced_resources()


def _pages_to_redraw(
    pdf: pikepdf.Pdf, data: bytes, selected_by_page: dict[int, list[dict[str, Any]]],
) -> set[int]:
    """Pages where a match is, or may be, part of a picture."""
    out: set[int] = set()
    doc = pdfium.PdfDocument(data)
    for index, found in selected_by_page.items():
        art = picture_redaction.PageArt(pdf.pages[index]).measure_hidden(doc[index])
        if not (art.pictures or art.hidden_text or art.unreadable):
            continue
        for match in found:
            boxes = match["boxesPdfPt"]
            if not boxes and (art.hidden_text or art.large_picture() or art.unreadable):
                raise _unplaced(index)
            if boxes and (art.hidden_at(boxes) or art.under(boxes)):
                out.add(index)
    return out


def _look_text(look: Any, depth: int = 0) -> str:
    """The letters a mark's appearance draws, however they are split up."""
    if depth > picture_redaction.MAX_DEPTH or look.get("/Subtype") == Name.Image:
        return ""
    resources = look.get("/Resources")
    fonts = (resources.get("/Font") or {}) if isinstance(resources, Dictionary) else {}
    out, font, cmap = [], None, {}
    try:
        for operands, operator in pikepdf.parse_content_stream(look):
            op = str(operator)
            if op == "Tf" and len(operands) >= 2:
                font = fonts.get(str(operands[0]))
                cmap = _extract_tounicode_map(font)
            elif op in ("Tj", "TJ", "'", '"') and operands:
                items = operands[-1] if isinstance(operands[-1], Array) else [operands[-1]]
                for item in items:
                    if isinstance(item, pikepdf.String):
                        out.append("".join(ch for _, _, ch in _decode_pdf_bytes(bytes(item), font, cmap)))
            elif op in ("Td", "TD", "T*", "Tm", "ET"):
                out.append(" ")
            elif op == "Do" and operands and isinstance(resources, Dictionary):
                inner = (resources.get("/XObject") or {}).get(str(operands[0]))
                if isinstance(inner, Stream):
                    out.append(_look_text(inner, depth + 1))
    except (pikepdf.PdfError, ValueError, RuntimeError, TypeError):
        pass
    tiles = (resources.get("/Pattern") or {}).values() if isinstance(resources, Dictionary) else ()
    return "".join(out) + "".join(" " + _look_text(tile, depth + 1) for tile in tiles if isinstance(tile, Stream))


def _values(note: Any) -> list[str]:
    """What a form box holds, whether or not it is drawn that way."""
    out: list[str] = []
    for _ in range(8):
        for key in ("/V", "/DV", "/MK", "/RV", "/RC", "/Contents"):
            held = note.get(key)
            if key == "/MK" and isinstance(held, Dictionary):
                held = held.get("/CA")
            if isinstance(held, Stream):
                held = held.read_bytes().decode("utf-8", "replace")
            for one in held if isinstance(held, Array) else [held]:
                if isinstance(one, (str, pikepdf.String)):
                    out.append(_shown_words(str(one)) if key in ("/RC", "/RV") else str(one))
        if note.get("/Subtype") not in (None, Name.Widget):
            out += [str(note.get(k)) for k in ("/Subj", "/T") if isinstance(note.get(k), pikepdf.String)]
        note = note.get("/Parent") if note.get("/FT") is not None or note.get("/Subtype") == Name.Widget or note.get("/T") is not None else None
        if not isinstance(note, Dictionary):
            break
    return list(dict.fromkeys(v for v in out if v.strip()))


def _marks(data: bytes) -> list[dict[str, Any]]:
    """Every stamp, note and form box with its page, place, letters, and whether it holds a picture or is hidden."""
    out, every = [], []
    with pikepdf.open(BytesIO(data)) as pdf, pikepdf.Pdf.new() as sheet:
        for index, page in enumerate(pdf.pages):
            for place, note in enumerate(page.obj.get("/Annots") or []):
                looks = picture_redaction.looks(note) if isinstance(note, Dictionary) else []
                if not looks and not (isinstance(note, Dictionary) and _values(note)):
                    continue
                box = [float(v) for v in note.get("/Rect") or [0, 0, 0, 0]]
                out.append({
                    "page": index, "note": place, "letters": "", "text": " ".join(_look_text(look) for look in looks),
                    "box": [min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])],
                    "picture": any(picture_redaction._holds_picture(look, 0) for look in looks),
                    "drawn": bool(looks), "field": note.get("/Subtype") == Name.Widget,
                    "values": _values(note),
                    # Hidden, or not shown on screen.
                    "hidden": bool(int(note.get("/F") or 0) & (2 | 32)),
                })
                for look in looks:
                    if (look.get("/Resources") or {}).get("/Font") is None and not picture_redaction._listed(look.get("/Resources")):
                        continue
                    # Put each look on a sheet of its own, so the PDF reader says which letters it shows.
                    one = sheet.add_blank_page(page_size=(2000, 2000))
                    copy = sheet.copy_foreign(look if look.is_indirect else pdf.make_indirect(look))
                    copy.BBox, copy.Matrix = Array([-9000, -9000, 9000, 9000]), Array([1, 0, 0, 1, 500, 500])
                    copy.Type, copy.Subtype = Name.XObject, Name.Form
                    one.obj.Resources = Dictionary(XObject=Dictionary(L=copy))
                    one.obj.Contents = sheet.make_stream(b"/L Do")
                    every.append(out[-1])
        if every:
            stream = BytesIO()
            sheet.save(stream)
            with pdfium.PdfDocument(stream.getvalue()) as doc:
                for mark, one in zip(every, doc):
                    read = one.get_textpage().get_text_range()
                    mark["text"] += " \n " + read
                    mark["letters"] = mark["letters"] or " ".join(read.split())
    return out


def _kept_values(
    data: bytes, wanted: set[str], matchers: list[tuple[str, re.Pattern[str]]], staying: set[str], here: dict[int, set[str]],
) -> bool:
    """Whether a form value, bookmark, note, tag, script or other stored text still holds a removed word, however it
    is written, or a match nobody was shown. Forms often store an SSN without its dashes. Words removed here, on
    some pages, and staying elsewhere must be gone from what those pages say to a screen reader."""
    left = {picture_redaction.squeezed(w) for w in staying}
    short = {w for w in wanted if len(picture_redaction.squeezed(w)) < 4}
    long = {picture_redaction.squeezed(w) for w in wanted - short}

    # Nine digits in the middle of a longer number are another number.
    alone = [re.compile(rf"(?<![0-9]){picture_redaction.loose(w).pattern}(?![0-9])" if w.isdigit() else picture_redaction.loose(w).pattern, re.IGNORECASE)
             for w in long]

    def held(text: str, pieces: bool = False) -> bool:
        plain = text.translate(LOOKALIKES)
        if "<" in text and _shown_words(text) != text and held(_shown_words(text)):
            return True
        return any(w in text for w in short) or any(rx.search(plain) for rx in alone) or (
            pieces and any(w in picture_redaction.squeezed(text) for w in long)) or any(
            picture_redaction.squeezed(m.group(0)) not in left for _, rx in matchers for m in rx.finditer(plain))

    with pikepdf.open(BytesIO(data)) as pdf:
        spoken: list[tuple[str, str]] = []
        for item in pdf.objects:
            todo, seen = [item], 0
            while todo and seen < 200_000:
                one = todo.pop()
                seen += 1
                if isinstance(one, pikepdf.String):
                    if held(str(one)):
                        return True
                elif isinstance(one, (Dictionary, Stream)):
                    spoken += [(k, str(one.get(k))) for k in ("/ActualText", "/Alt", "/E") if isinstance(one.get(k), pikepdf.String)]
                    todo.extend(v for v in one.values() if not getattr(v, "is_indirect", False))
                elif isinstance(one, Array):
                    todo.extend(v for v in one if not getattr(v, "is_indirect", False))
        # Words written into the page's own drawing steps, for screen readers.
        # They may be in pieces, so also look at them end to end.
        tags = list(spoken)
        pages = len(pdf.pages)
        for index, drawing in enumerate(_drawings(pdf)):
            words = _inline_words(drawing)
            gone = here.get(index, set()) if index < pages else set().union(*here.values())
            if gone and words and _says(words, gone):
                return True
            if words is None or any(held(text, True) for text in _spoken(words)):
                return True
            spoken += words
        if here and _says(tags, set().union(*here.values())):
            return True
        if any(w in picture_redaction.squeezed(text) for text in _spoken(spoken) for w in long) or any(
                _in_pieces([text for _, text in spoken], w) for w in long):
            return True
        form = pdf.Root.get("/AcroForm")
        xfa = form.get("/XFA") if isinstance(form, Dictionary) else None
        parts = [p for p in (xfa if isinstance(xfa, Array) else [xfa]) if isinstance(p, Stream)]
        about = [s for s in pdf.objects if isinstance(s, Stream) and s.get("/Subtype") == Name.XML]
        scripts = [s for s in pdf.objects if isinstance(s, Dictionary) and isinstance(s.get("/JS"), Stream)]
        text = "".join(p.read_bytes().decode("utf-8", "replace") for p in [*parts, *about, *(s.get("/JS") for s in scripts)])
        return held(re.sub(r"<[^>]*>", " ", text)) or held(text) or any(w in picture_redaction.squeezed(_shown_words(text)) for w in long)


def _spells(mark: dict[str, Any], wanted: set[str]) -> bool:
    text = picture_redaction.squeezed(mark["text"])
    return any(w and w in text for w in map(picture_redaction.squeezed, wanted))


def _marks_to_look_at(marks: list[dict[str, Any]], matchers: list[tuple[str, re.Pattern[str]]]) -> list[int]:
    """Pages where a mark holds a picture, or letters that match however they are spaced."""
    return sorted({m["page"] + 1 for m in marks if m["picture"] or any(
        rx.search(text.translate(LOOKALIKES)) for _, rx in matchers for text in (m["text"], re.sub(r"\s+", "", m["text"])))})


def _clean_note(note: Any, spans: list[tuple[int, int, int]]) -> bool:
    """Take the chosen words out of one comment and leave the rest of it. Each place names one of its values, and the
    start and end there. False when a place is not in this comment."""
    values = _values(note)
    chosen: dict[str, list[tuple[int, int]]] = {}
    for which, start, end in spans:
        if which >= len(values):
            return False
        chosen.setdefault(values[which], []).append((start, end))
    done = set()
    for key in ("/Contents", "/RC", "/T", "/Subj"):
        held = note.get(key)
        if isinstance(held, Stream):
            held = held.read_bytes().decode("utf-8", "replace")
        if not isinstance(held, (str, pikepdf.String)):
            continue
        text = _shown_words(str(held)) if key == "/RC" else str(held)
        if text not in chosen:
            continue
        done.add(text)
        joined: list[list[int]] = []
        for start, end in sorted(chosen[text]):
            if joined and start < joined[-1][1]:
                joined[-1][1] = max(joined[-1][1], end)
            else:
                joined.append([start, end])
        for start, end in reversed(joined):
            text = f"{text[:start]}[REDACTED]{text[end:]}"
        # Formatted words lose their formatting: the number may be in several pieces of it.
        note[key] = pikepdf.String(f'<body xmlns="http://www.w3.org/1999/xhtml"><p>{html.escape(text)}</p></body>' if key == "/RC" else text)
    return done == set(chosen)


def _in_columns(lines: list[list[tuple]], matchers: list[tuple[str, re.Pattern[str]]], hits: list[tuple[str, list[list[float]]]]) -> list[tuple[str, list[list[float]]]]:
    """Account numbers below a heading that are not among these matches."""
    if not any(label == "pattern:account" for label, _ in matchers):
        return []
    return [(text, boxes) for text, boxes in picture_redaction.under_labels(lines, ACCOUNT_ALONE)
            if not any(picture_redaction.squeezed(text) in picture_redaction.squeezed(t) and all(_covered(b, bs) for b in boxes) for t, bs in hits)]


def _last_look(
    candidate: bytes, pages: list[int], unselected: list[dict[str, Any]], matchers: list[tuple[str, re.Pattern[str]]], deadline: float,
    ways: dict[int, int],
) -> tuple[list[int], list[int]]:
    """Read pages of typed text the way a person would, and search again. This is a second look: the file itself has
    already been checked. It finds what the search could not, such as letters the file calls something else.
    Also says which pages it could not look at."""
    found, skipped = [], []
    squeezed = picture_redaction.squeezed
    for index in dict.fromkeys(pages):
        lines = _read(candidate, index, ways) if time.monotonic() < deadline else None
        if lines is None:
            skipped.append(index + 1)
        staying = [squeezed(m["text"]) for m in unselected if m["pageIndex"] == index]
        hits: list[tuple[str, list[list[float]]]] = []
        for line in lines or []:
            hits += picture_redaction.find_in_lines([[w for w in line if w[2]]], [rx for _, rx in matchers])
        hits += _in_columns([[w for w in line if w[2]] for line in lines or []], matchers, hits)
        for text, _ in hits:
            own = next((s for s in staying if squeezed(text) in s), None)
            if own is not None:
                staying.remove(own)
            elif index + 1 not in found:
                found.append(index + 1)
    return found, sorted(skipped)


def _read(candidate: bytes, index: int, ways: dict[int, int]) -> list[list[tuple[str, list[float], bool]]] | None:
    return picture_redaction.read_page(candidate, index, **({"turned": ways[index]} if index in ways else {}))


def _check_pictures(
    candidate: bytes, selected_by_page: dict[int, list[dict[str, Any]]], unselected: list[dict[str, Any]],
    matchers: list[tuple[str, re.Pattern[str]]], black: dict[int, list[list[float]]], seen: dict[str, list[list[float]]],
    estimated: set[int], deadline: float, ways: dict[int, int],
) -> dict[str, list[int]]:
    """Read each page that had a match and each scan. Refuse if a removed word can still be read where it was,
    and report a page with another match, or with print the reader skipped.

    A match that is staying accounts for one reading near its own place. Any
    other reading of the same words means the wrong spot was blacked out.
    """
    not_read, more, skipped = [], [], []
    squeezed = picture_redaction.squeezed
    for index in sorted({*selected_by_page, *estimated}):
        lines = _read(candidate, index, ways) if time.monotonic() < deadline else None
        if lines is None:
            # Where the file itself gives the exact place, the black area is enough.
            (not_read if index in estimated else skipped).append(index + 1)
            continue
        removed = {squeezed(m["text"]): m["text"] for m in selected_by_page.get(index, []) if squeezed(m["text"])}
        staying = [m for m in unselected if m["pageIndex"] == index]
        left_over = []
        hits = picture_redaction.find_in_lines(
            # Where the file gives the exact place, only the search itself counts: other words may be spelled alike.
            lines, ([picture_redaction.loose(t) for t in removed.values()] if index in estimated else []) + [rx for _, rx in matchers + _misread(matchers)])
        for text, boxes in hits + _in_columns(lines, matchers, hits):
            near = [[b[0], b[1] - (b[3] - b[1]) / 2, b[2], b[3] + (b[3] - b[1]) / 2] for b in boxes]
            own = next((m for m in staying if squeezed(m["text"]) == squeezed(text)
                        and all(picture_redaction._overlap(b, seen.get(m["matchId"], m["boxesPdfPt"])) for b in near)), None)
            if own is None:
                left_over.append(squeezed(text))
            else:
                staying.remove(own)
        if any(wanted in left_over for wanted in removed):
            raise TextRedactionRefusal(
                "VERIFY_FAILED",
                f"The text could still be read on page {index + 1} of the redacted copy, so no copy was saved. Use Redact a copy to black out the area instead.",
            )
        if left_over:
            more.append(index + 1)
        if picture_redaction.scraps(lines, black.get(index, []), list(removed), index in estimated) or (index in estimated and any(
                not word[2] and picture_redaction._garbled(word[0]) and not _covered(word[1], black.get(index, [])) for line in lines for word in line)) or (
                index in estimated and picture_redaction.skipped_print(candidate, index, lines, black.get(index, []))):
            not_read.append(index + 1)
    return {"pictureNotRead": not_read, "pictureMoreFound": more, "secondLookSkipped": skipped}


def redact_sensitive_text(command: dict[str, Any], mode: str = "apply") -> dict[str, Any]:
    path = command.get("path")
    output_path = command.get("output_path")
    if not isinstance(path, str) or not path:
        raise TextRedactionRefusal("INVALID_PATH", "Provide a source PDF path.")
    literals = command.get("terms") or []
    patterns = command.get("patterns") or []
    regexes = command.get("regexes") or []
    matchers = _compile_matchers(literals, patterns, regexes)
    approved_ids = command.get("approved_match_ids")

    try:
        data, digest = read_pdf_snapshot(path, operation="Vector text redaction")
    except (OSError, ValueError):
        raise TextRedactionRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise TextRedactionRefusal("SOURCE_CHANGED", "Source PDF changed. Search and preview again.")

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise TextRedactionRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise TextRedactionRefusal("SIGNED_PDF", "Signed PDFs cannot be redacted without breaking signatures.")
        scans = _scans(pdf, data)
        all_matches, matchers = _every_match(data, digest, matchers, scans["scannedPages"])
        scans |= _to_look_at(data, all_matches, matchers)
        extra = _scan_non_stream_targets(pdf, matchers)
        page_count = len(pdf.pages)
        # Files attached to the PDF cannot be redacted here, so none go into the copy.
        attached = len(_attachment_stream_ids(pdf))

    if approved_ids is not None:
        id_set = set(approved_ids)
        selected = [m for m in all_matches if m["matchId"] in id_set]
        if len(selected) != len(id_set):
            raise TextRedactionRefusal("STALE_SELECTION", "One or more approved match IDs do not match the current PDF.")
    else:
        selected = all_matches

    selected_ids = {m["matchId"] for m in selected}
    unselected = [m for m in all_matches if m["matchId"] not in selected_ids]
    for m in selected:
        if any(_same_spot(m, u) for u in unselected):
            raise _too_close()

    plan_payload = json.dumps(
        [digest, sorted(m["matchId"] for m in selected), literals, patterns, regexes],
        separators=(",", ":"),
    )
    preview_id = sha256(plan_payload.encode("utf-8")).hexdigest()[:32]

    if mode == "preview":
        return {
            "source_sha256": digest,
            "preview_id": preview_id,
            "matchCount": len(selected),
            "matches": selected,
            "nonStreamHits": extra,
            **scans,
        }

    if not isinstance(output_path, str) or not output_path:
        raise TextRedactionRefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
    if Path(path).resolve() == Path(output_path).resolve():
        raise TextRedactionRefusal("OVERWRITE_REFUSED", "Redaction must write to a separate copy.")
    if command.get("preview_id") is not None and command.get("preview_id") != preview_id:
        raise TextRedactionRefusal("PREVIEW_MISMATCH", "Preview ID does not match the approved redaction plan.")

    target_strings = {m["text"] for m in selected}
    partial_selection = approved_ids is not None and len(selected) < len(all_matches)
    unselected_texts = {m["text"] for m in unselected}
    selected_pages = sorted({m["pageIndex"] for m in selected if not m.get("inMark")})
    selected_by_page: dict[int, list[dict[str, Any]]] = {}
    boxes_by_page: dict[int, list[list[float]]] = {}
    mark_boxes: dict[int, list[list[float]]] = {}
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        # Words put together by eye on a scan are where the page shows them, not where the text layer says.
        loose_seen: dict[int, list[dict[str, Any]]] = {}
        for m in all_matches:
            if m.get("seen") and len(m["formBoxes"]) < len(m["boxesPdfPt"]):
                loose_seen.setdefault(m["pageIndex"], []).append(m)
        on_scans = {m["matchId"] for i in _pages_to_redraw(pdf, data, loose_seen) for m in loose_seen[i]}
    selected_pages = sorted({*selected_pages, *(m["pageIndex"] for m in selected if m["matchId"] in on_scans)})
    in_marks = [m for m in selected if m.get("inMark") and not m.get("noteOnly") and m["matchId"] not in on_scans]
    notes = [m for m in selected if m.get("noteOnly")]
    for m in in_marks:
        mark_boxes.setdefault(m["pageIndex"], []).extend(m["boxesPdfPt"])
    for m in selected:
        if m["matchId"] in on_scans:
            mark_boxes.setdefault(m["pageIndex"], []).extend(m["formBoxes"])
        elif m.get("inMark"):
            continue
        selected_by_page.setdefault(m["pageIndex"], []).append(m)
        if m["boxesPdfPt"]:
            boxes_by_page.setdefault(m["pageIndex"], []).extend(m["boxesPdfPt"])

    started = time.monotonic()
    scanned = {n - 1 for n in scans["scannedPages"]}
    # Only scrub non-stream metadata/tags when all occurrences of that text are approved for removal
    # An account number counts as the same with and without its label.
    left = {picture_redaction.squeezed(_bare(m) or m["text"]) for m in unselected}
    staying = {m["matchId"] for m in selected if m["text"] in unselected_texts or picture_redaction.squeezed(_bare(m) or m["text"]) in left}
    scrub_targets = {m["text"] for m in selected if m["matchId"] not in staying}
    here: dict[int, set[str]] = {}
    for m in selected:
        if m["matchId"] in staying and not m.get("noteOnly"):
            here.setdefault(m["pageIndex"], set()).add(_bare(m) or m["text"])
    stored = scrub_targets | {_bare(m) for m in selected if _bare(m) and m["matchId"] not in staying}

    # Scans keep the turn they were read with before.
    ways = picture_redaction.upright(data, [i for i in range(page_count) if i not in scanned])

    def excise(pdf: pikepdf.Pdf, pages: list[int], boxes: dict[int, list[list[float]]]) -> int:
        return sum(_excise_text_from_page(
            pdf,
            pdf.pages[p_idx],
            target_strings,
            [],
            boxes.get(p_idx, []),
            approved_matches=selected_by_page.get(p_idx) if partial_selection else None,
            unselected_texts=unselected_texts if partial_selection else None,
        ) for p_idx in pages)

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        painted: set[int] = set()
        redraw = _pages_to_redraw(pdf, data, selected_by_page)
        # Without the black boxes: does taking the words out change what a person sees?
        rest = [i for i in selected_pages if i not in redraw]
        if rest:
            excise(pdf, rest, {})
            trial = BytesIO()
            pdf.save(trial)
            where = {i: boxes_by_page[i] for i in rest if boxes_by_page.get(i)}
            shown_still = picture_redaction.still_shown(data, trial.getvalue(), where)
            # Words that could not be taken out, such as those of a filled form saved as plain print, are where the file says.
            stuck = picture_redaction.untouched(data, trial.getvalue(), {i: where[i] for i in shown_still})
            redraw |= shown_still - stuck
            # Pages where the words do not come out cleanly are left whole, and blacked out in a picture of the page.
            painted = stuck |  picture_redaction.disturbed(data, trial.getvalue(), {
                i: boxes_by_page.get(i, []) for i in rest if i not in redraw | stuck},
                {i: "".join(m["text"] for m in selected_by_page[i] if not m["boxesPdfPt"]) for i in rest if i not in redraw | stuck})
    for index in sorted(redraw | painted):
        if any(not m["boxesPdfPt"] for m in selected_by_page[index]):
            raise _unplaced(index)

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        excised_chars = excise(pdf, [i for i in selected_pages if i not in redraw | painted], boxes_by_page)
        excised_chars += sum(len(m["text"]) for i in redraw | painted for m in selected_by_page[i]) + sum(len(m["text"]) for m in in_marks + notes)
        thumbs = set()
        for i in selected_pages:
            # A small stored picture of the page would still show the words.
            small = pdf.pages[i].obj.get("/Thumb")
            if isinstance(small, Stream):
                thumbs |= {picture_redaction.content_digest(small), f"{small.get('/Width')}x{small.get('/Height')}"}
        spans: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
        for m in notes:
            spans.setdefault((m["pageIndex"], m["note"]), []).extend(m["noteSpans"])
        notes_clean = all([_clean_note(pdf.pages[i].obj["/Annots"][n], [*dict.fromkeys(where)]) for (i, n), where in spans.items()])
        comments = sum(1 for page in pdf.pages for a in page.obj.get("/Annots") or []
                       if isinstance(a, Dictionary) and a.get("/Subtype") not in (Name.Widget, Name.Link, Name.Popup))
        _strip(pdf)
        _quiet(pdf, target_strings)
        scrubbed_count = _scrub_metadata_and_tags(pdf, stored, [] if partial_selection else matchers)
        buf = BytesIO()
        # Full fresh rewrite removes any previous incremental revisions!
        pdf.save(
            buf,
            linearize=False,
            object_stream_mode=pikepdf.ObjectStreamMode.disable,
            deterministic_id=True,
        )
        candidate = buf.getvalue()

    if selected and excised_chars == 0:
        raise TextRedactionRefusal("UNCERTAIN_EXCISION", "Matched text could not be cleanly located in vector content streams; refusing incomplete redaction.")

    marks = [m for m in _marks(candidate) if m["box"] not in mark_boxes.get(m["page"], [])]
    over = [m for m in marks if picture_redaction._overlap(m["box"], boxes_by_page.get(m["page"], []))]
    # Anything here that cannot be shown to be gone is left behind by building the copy from pictures.
    rebuild = bool(
        redraw or painted or in_marks or not notes_clean or any(m["picture"] or m["field"] or m["text"].strip() for m in over)
        or any(_spells(m, scrub_targets) for m in marks) or _kept_values(candidate, stored, matchers, unselected_texts | {_bare(m) for m in unselected if _bare(m)}, here) or picture_redaction.holds(candidate, thumbs)
        or picture_redaction.leftovers(candidate))
    if not rebuild:
        verify: dict[str, Any] = _verify_removed_independent(candidate, scrub_targets if partial_selection else target_strings)
        partial_dup_selected = [m for m in selected if m["matchId"] in staying] if partial_selection else []
        if partial_dup_selected:
            partial_verify = _verify_partial_occurrences(candidate, partial_dup_selected, selected_ids, all_matches)
            verify["partialLocations"] = partial_verify
            verify["verified"] = bool(verify["verified"] and partial_verify["verified"])
        # The same letters may stand elsewhere in the file, such as in a font's own notes. Only a new file is sure.
        rebuild = not verify["verified"]
    if rebuild:
        shown = next((m for m in marks if not m["hidden"] and _spells(m, target_strings if m in over else scrub_targets)), None)
        if shown is not None:
            raise TextRedactionRefusal(
                "MARK_HOLDS_MATCH",
                f"A stamp or mark on page {shown['page'] + 1} also holds the text you chose, so no copy was saved. Remove that mark first, then try again.",
            )
        staying_boxes: dict[int, list[list[float]]] = {}
        paint, unseen = dict(boxes_by_page), []
        places: dict[str, list[list[float]]] = {}
        for index in {m["pageIndex"] for m in unselected}:
            staying_boxes[index] = [b for m in unselected if m["pageIndex"] == index for b in m["boxesPdfPt"]]
        for index, boxes in mark_boxes.items():
            paint[index] = [*paint.get(index, []), *boxes]
        for index in sorted(redraw):
            # The text layer of a scan can sit beside the words. Read the page to see where they really are.
            here = selected_by_page[index]
            stay = [m for m in unselected if m["pageIndex"] == index and (not m.get("inMark") or m["matchId"] in on_scans)]
            lines = picture_redaction.read_page(candidate, index) if time.monotonic() < started + REBUILD_SECONDS / 2 else None
            seen, sure = picture_redaction.place(lines or [], here + stay)
            places.update(seen)
            paint[index] = [b for m in here for b in seen.get(m["matchId"], m["boxesPdfPt"])] + mark_boxes.get(index, [])
            staying_boxes[index] = [b for m in unselected if m["pageIndex"] == index for b in seen.get(m["matchId"], m["boxesPdfPt"])]
            if any(m["matchId"] not in sure for m in here):
                unseen.append(index + 1)
        try:
            candidate, black, unclear = picture_redaction.rebuild(
                candidate, paint, staying_boxes, {*selected_pages, *mark_boxes} - redraw, started + REBUILD_SECONDS)
        except picture_redaction.TooClose:
            raise _too_close() from None
        except picture_redaction.CannotRebuild:
            raise TextRedactionRefusal(
                "REBUILD_FAILED",
                "This PDF is too large or unusual to rebuild as pictures, so no copy was saved. Split it into smaller files and try again.",
            ) from None
        # The new file was checked to hold its own pictures and nothing else.
        verify = {"extractors": {"pypdfium2": {"leaks": [], "clean": True}},
                  "rawBytesClean": True, "rawLeaks": [], "verified": True}
        for m in in_marks:
            selected_by_page.setdefault(m["pageIndex"], []).append(m)
        verify.update(_check_pictures(candidate, selected_by_page, unselected, matchers, black, places, redraw | scanned, started + CHECK_SECONDS, ways))
        verify["pictureNotRead"] = sorted({*verify["pictureNotRead"], *(i + 1 for i in unclear), *unseen})
        marks = [m for m in marks if not m["hidden"]]
    else:
        verify.update(_check_pictures(candidate, {}, unselected, matchers, {}, {}, scanned, started + CHECK_SECONDS, ways))
    looked = scanned | redraw | ({*selected_by_page} if rebuild else set())
    more, skipped = _last_look(
        candidate, [i for i in [*selected_pages, *range(page_count)] if i not in looked], unselected, matchers, time.monotonic() + LAST_LOOK_SECONDS, ways)
    verify["pictureMoreFound"] = sorted({*verify["pictureMoreFound"], *more})
    verify["secondLookSkipped"] = sorted({*verify["secondLookSkipped"], *skipped})
    verify["stampsNotChecked"] = _marks_to_look_at(marks, matchers)
    verify["pagesNotSearched"] = scans["pagesNotSearched"]
    if any(verify.get(k) for k in ("pictureNotRead", "pictureMoreFound", "pagesNotSearched", "stampsNotChecked")):
        verify["verified"] = False

    def _recheck() -> None:
        _, cur = read_pdf_snapshot(path, operation="Vector text redaction recheck")
        if cur != digest:
            raise TextRedactionRefusal("SOURCE_CHANGED", "Source PDF changed during redaction.")

    try:
        published = publish_new_pdf(output_path, candidate, before_publish=_recheck)
    except FileExistsError:
        raise TextRedactionRefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
    except (OSError, ValueError):
        raise TextRedactionRefusal("WRITE_FAILED", "Could not save redacted copy.") from None

    return {
        "source_sha256": digest,
        "preview_id": preview_id,
        "output_path": published,
        "output_sha256": sha256(candidate).hexdigest(),
        "redactedMatchCount": len(selected),
        "excisedCharCount": excised_chars,
        "scrubbedMetadataCount": scrubbed_count,
        "rasterizedPages": page_count if rebuild else 0,
        "rebuilt": rebuild,
        "scannedPages": scans["scannedPages"],
        "smallPicturesNotSearched": scans["smallPicturesNotSearched"],
        "numbersToCheck": scans["numbersToCheck"],
        "attachmentsRemoved": attached,
        "commentsRemoved": comments if rebuild else 0,
        "verification": verify,
    }
