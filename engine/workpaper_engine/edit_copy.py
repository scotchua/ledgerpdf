"""Native, bounded PDFium text-object replacement in a new PDF copy.

This intentionally edits one page-level text object, not arbitrary PDF text.
It refuses structures for which a successful PDFium save would not establish
that the review record and unrelated content remain trustworthy.
"""
from __future__ import annotations

import base64
from collections import Counter
import ctypes
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import struct
import unicodedata
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import Image, ImageChops
import reportlab

from . import session_store
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf, read_source_snapshot, require_current_snapshot
from .geometry import page_geom, user_to_visual


EDIT_RECORD = Name("/WPT_EditCopy")
MAX_TARGETS = 500
MAX_PAGE_TEXT_OBJECTS = 5000
MAX_REPLACEMENT = 160
MAX_EVIDENCE_REVISIONS = 5000
SUBSTITUTE_VERA = "substitute-vera"
REPLACEMENT_FONT = "Bitstream Vera Sans"
REPLACEMENT_BOLD_FONT = "Bitstream Vera Sans Bold"
REPLACEMENT_ITALIC_FONT = "Bitstream Vera Sans Oblique"
REPLACEMENT_BOLD_ITALIC_FONT = "Bitstream Vera Sans Bold Oblique"
_SUBSET_NAME = re.compile(r"^[A-Z]{6}\+[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
MAX_SOURCE_FONT_BYTES = 2_000_000
MAX_SOURCE_FONT_TOTAL_BYTES = 8_000_000
MAX_SOURCE_FONT_PROGRAMS = 32


def _font_strategy(command: dict) -> bool:
    strategy = command.get("fontStrategy")
    if strategy is None:
        return False
    if strategy != SUBSTITUTE_VERA:
        raise ValueError("Choose a supported font replacement strategy.")
    return True


def _vera_font() -> tuple[Path, bytes, str]:
    path = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    content = path.read_bytes()
    if not 1000 <= len(content) <= 2_000_000:
        raise ValueError("The bundled replacement font is unavailable.")
    return path, content, sha256(content).hexdigest()


def _vera_bold_font() -> tuple[Path, bytes, str]:
    path = Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf"
    content = path.read_bytes()
    if not 1000 <= len(content) <= 2_000_000 or _truetype_face(content) != "bold":
        raise ValueError("The bundled bold replacement font is unavailable.")
    return path, content, sha256(content).hexdigest()


def _vera_italic_font() -> tuple[Path, bytes, str]:
    path = Path(reportlab.__file__).parent / "fonts" / "VeraIt.ttf"
    content = path.read_bytes()
    if (not 1000 <= len(content) <= 2_000_000 or _truetype_face(content) != "italic" or
            _truetype_names(content) != ("BitstreamVeraSans-Oblique", "Oblique")):
        raise ValueError("The bundled italic replacement font is unavailable.")
    return path, content, sha256(content).hexdigest()


def _vera_bold_italic_font() -> tuple[Path, bytes, str]:
    path = Path(reportlab.__file__).parent / "fonts" / "VeraBI.ttf"
    content = path.read_bytes()
    digest = sha256(content).hexdigest()
    if (digest != "fca0d4eeac1ced7e75e1b2274c869a351d2d83b5ed1f61d249e7bcc477c33ebe" or
            _truetype_face(content) != "bold-italic" or
            _truetype_names(content) != ("BitstreamVeraSans-BoldOblique", "Bold Oblique")):
        raise ValueError("The bundled bold italic replacement font is unavailable.")
    return path, content, digest


def _revision(parent: str, target: str, edited_at: str, page_id: str) -> str:
    return sha256(json.dumps([parent, target, edited_at, page_id],
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def next_evidence_revisions(pdf: pikepdf.Pdf, page_id: str, parent: str,
                            target: str, edited_at: str) -> dict[str, str]:
    """Carry all edited page revisions when the immediate edit record changes."""
    previous = read_edit_provenance(pdf)
    revisions = dict(previous.get("evidenceRevisions", {})) if previous else {}
    if previous and not revisions and previous.get("pageId"):
        # The first image-edit generation predates cumulative history.
        prior_page = previous["pageId"]
        revisions[prior_page] = _revision(previous["parentSha256"], previous["targetId"],
                                          previous["editedAt"], prior_page)
    if not isinstance(page_id, str) or not page_id:
        raise ValueError("The edited binder page has no stable identity.")
    revisions[page_id] = _revision(parent, target, edited_at, page_id)
    if len(revisions) > MAX_EVIDENCE_REVISIONS:
        raise ValueError("This binder has too many recorded page edits.")
    return revisions


def _validated_revisions(value) -> dict[str, str]:
    if (not isinstance(value, dict) or len(value) > MAX_EVIDENCE_REVISIONS or
            any(not isinstance(key, str) or not key or len(key) > 200 or not isinstance(digest, str) or
                len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                for key, digest in value.items())):
        raise ValueError("This PDF has damaged evidence edit history.")
    return value


def read_edit_provenance(pdf: pikepdf.Pdf) -> dict | None:
    """Return the immediate-parent edit record, or None for an ordinary PDF."""
    record = pdf.Root.get(EDIT_RECORD)
    if record is None:
        return None
    try:
        parent = str(record["/ParentSha256"])
        target = str(record["/TargetId"])
        page_index = int(record["/PageIndex"])
        before = str(record["/Before"])
        after = str(record["/After"])
        actor = str(record["/Actor"])
        edited_at = str(record["/EditedAt"])
        if len(parent) != 64 or any(c not in "0123456789abcdef" for c in parent):
            raise ValueError
        if actor not in ("user", "agent") or page_index < 0 or not target:
            raise ValueError
        result = {"parentSha256": parent, "pageIndex": page_index, "targetId": target,
                  "before": before, "after": after, "actor": actor, "editedAt": edited_at}
        if "/Who" in record:
            result["who"] = str(record["/Who"])
        if "/Kind" in record:
            kind = str(record["/Kind"])
            if kind != "image":
                raise ValueError
            result["kind"] = kind
        if "/PageId" in record:
            page_id = str(record["/PageId"])
            if not page_id:
                raise ValueError
            result["pageId"] = page_id
        if "/EvidenceRevisions" in record:
            encoded = str(record["/EvidenceRevisions"])
            if len(encoded) > 500_000:
                raise ValueError
            result["evidenceRevisions"] = _validated_revisions(json.loads(encoded))
        return result
    except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError) as exc:
        raise ValueError("This PDF has a damaged LedgerPDF edit record.") from exc


def write_edit_provenance(pdf: pikepdf.Pdf, record: dict) -> None:
    """Carry one verified immediate-parent record into an editable working save."""
    if (not isinstance(record, dict) or not isinstance(record.get("parentSha256"), str) or
            len(record["parentSha256"]) != 64 or
            any(c not in "0123456789abcdef" for c in record["parentSha256"]) or
            record.get("actor") not in ("user", "agent") or
            type(record.get("pageIndex")) is not int or record["pageIndex"] < 0):
        raise ValueError("Invalid LedgerPDF edit record.")
    fields = {"ParentSha256": String(record["parentSha256"]),
              "PageIndex": record["pageIndex"], "TargetId": String(record["targetId"]),
              "Before": String(record["before"]), "After": String(record["after"]),
              "Actor": String(record["actor"]), "EditedAt": String(record["editedAt"])}
    if record.get("who"):
        fields["Who"] = String(record["who"])
    if record.get("kind") is not None:
        if record["kind"] != "image":
            raise ValueError("Invalid image edit record.")
        fields["Kind"] = String("image")
    if "pageId" in record:
        if not isinstance(record["pageId"], str) or not record["pageId"]:
            raise ValueError("Invalid edited page identity.")
        fields["PageId"] = String(record["pageId"])
    if "evidenceRevisions" in record:
        revisions = _validated_revisions(record["evidenceRevisions"])
        fields["EvidenceRevisions"] = String(json.dumps(revisions, separators=(",", ":"), sort_keys=True))
    edit_record = Dictionary()
    for key, value in fields.items():
        edit_record[Name("/" + key)] = value
    pdf.Root[EDIT_RECORD] = edit_record


def _source(command: dict, require_hash: bool) -> tuple[bytes, str]:
    data, digest = read_source_snapshot(command["path"])
    expected = command.get("expectedSha256")
    if require_hash and (not isinstance(expected, str) or len(expected) != 64):
        raise ValueError("Open this source revision before editing it.")
    if expected is not None and expected != digest:
        raise ValueError("The source changed. Reopen it before editing a copy.")
    return data, digest


def _page_index(command: dict, count: int) -> int:
    index = command.get("pageIndex")
    if type(index) is not int or not 0 <= index < count:
        raise ValueError("Choose an existing source page.")
    return index


def _validated_pdf(data: bytes, *, for_edit: bool = False) -> tuple[int, dict | None]:
    try:
        with pikepdf.open(BytesIO(data)) as pdf:
            if pdf.is_encrypted:
                raise ValueError("Encrypted PDFs cannot be edited as a copy.")
            root = pdf.Root
            if any(key in root for key in (Name("/Perms"), Name("/AcroForm"), Name("/StructTreeRoot"))):
                raise ValueError("Signed, form, or tagged PDFs cannot be edited as a copy.")
            mark_info = root.get(Name("/MarkInfo"))
            if mark_info is not None and bool(mark_info.get(Name("/Marked"), False)):
                raise ValueError("Tagged PDFs cannot be edited as a copy.")
            for page in pdf.pages:
                if Name("/StructParents") in page.obj:
                    raise ValueError("Tagged PDFs cannot be edited as a copy.")
                for annot in page.obj.get(Name("/Annots"), []):
                    if annot.get(Name("/Subtype")) == Name("/Widget"):
                        raise ValueError("Form or signature widgets cannot be edited as a copy.")
            for obj in pdf.objects:
                if isinstance(obj, (Dictionary, pikepdf.Stream)) and (
                        Name("/ByteRange") in obj or obj.get(Name("/Type")) == Name("/Sig")):
                    raise ValueError("Signed PDFs cannot be edited as a copy.")
            saved = session_store.read_session(pdf)
            if saved.get("found") and (saved.get("payload_intact") is not True or
                                       saved.get("geometry_matches") is False or
                                       (for_edit and saved.get("changed_evidence_page_ids"))):
                raise ValueError("This binder has damaged or changed review evidence. Resolve it before editing a copy.")
            return len(pdf.pages), read_edit_provenance(pdf)
    except pikepdf.PasswordError as exc:
        raise ValueError("Encrypted PDFs cannot be edited as a copy.") from exc


def _text_of(obj, textpage) -> str:
    size = raw.FPDFTextObj_GetText(obj, textpage, None, 0)
    if not size or size > 4096:
        return ""
    buffer = ctypes.create_string_buffer(size)
    copied = raw.FPDFTextObj_GetText(obj, textpage, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ushort)), size)
    if copied < 2 or copied > size or copied % 2:
        return ""
    return buffer.raw[:copied].decode("utf-16-le", errors="replace").rstrip("\x00")


def _rect(geom, bounds) -> list[float]:
    left, bottom, right, top = bounds
    corners = [user_to_visual(geom, x, y) for x, y in
               ((left, bottom), (right, bottom), (right, top), (left, top))]
    xs, ys = zip(*corners)
    return [round(min(xs), 5), round(min(ys), 5), round(max(xs), 5), round(max(ys), 5)]


def _font_kind(obj) -> str | None:
    font = obj.get_font()
    raw_name = font.get_base_name()
    name = raw_name.split("+")[-1]
    # An embedded subset deliberately named "ABCDEF+Helvetica" is not the
    # standard Helvetica face and may lack the glyph it claims to have.
    if raw_name in pdfium.PdfFont.STANDARD_FONTS and not font.is_embedded:
        return "standard"
    if name == "BitstreamVeraSans-Roman" and font.is_embedded:
        return "vera"
    return None


def _normalized_font_name(value) -> str | None:
    if not isinstance(value, Name):
        return None
    name = str(value).lstrip("/")
    if _SUBSET_NAME.fullmatch(name):
        name = name.split("+", 1)[1]
    return name if 0 < len(name) <= 96 else None


def _resource_font_aliases(font: Dictionary) -> set[str] | None:
    """Names PDFium could report for one resource, including Type0 descendants."""
    dictionaries = [font]
    descendants = font.get(Name("/DescendantFonts"))
    if descendants is not None:
        if not isinstance(descendants, Array) or not 1 <= len(descendants) <= 8:
            return None
        dictionaries.extend(descendants)
    aliases = set()
    for item in dictionaries:
        if not isinstance(item, Dictionary):
            return None
        descriptor = item.get(Name("/FontDescriptor"))
        values = [item.get(Name("/BaseFont"))]
        if isinstance(descriptor, Dictionary):
            values.append(descriptor.get(Name("/FontName")))
        for value in values:
            if value is None:
                continue
            name = _normalized_font_name(value)
            if name is None:
                return None
            aliases.add(name)
    return aliases or None


def _truetype_style(content: bytes) -> tuple[str, float] | None:
    """Check the embedded program's own style bits, not only PDF metadata."""
    try:
        if len(content) < 12 or content[:4] != b"\x00\x01\x00\x00":
            return None
        count = struct.unpack_from(">H", content, 4)[0]
        if not 3 <= count <= 64 or 12 + 16 * count > len(content):
            return None
        tables = {}
        for index in range(count):
            tag, _, offset, length = struct.unpack_from(">4sIII", content, 12 + 16 * index)
            if tag in tables or offset > len(content) or length > len(content) - offset:
                return None
            tables[tag] = offset, length
        if any(tag not in tables for tag in (b"head", b"OS/2", b"post")):
            return None
        head, head_len = tables[b"head"]
        os2, os2_len = tables[b"OS/2"]
        post, post_len = tables[b"post"]
        if head_len < 46 or os2_len < 64 or post_len < 8:
            return None
        mac_style = struct.unpack_from(">H", content, head + 44)[0]
        weight = struct.unpack_from(">H", content, os2 + 4)[0]
        width_class = struct.unpack_from(">H", content, os2 + 6)[0]
        selection = struct.unpack_from(">H", content, os2 + 62)[0]
        italic = struct.unpack_from(">i", content, post + 4)[0]
        # Intrinsic weight, italic angle, macStyle and fsSelection must agree.
        if width_class != 5 or mac_style & ~0b11 or selection & 0x21E:
            return None
        if (mac_style & 0b11 == 0 and italic == 0 and 350 <= weight <= 450 and
                selection & 0b100001 == 0):
            return "regular", 0.
        if (mac_style & 0b11 == 1 and italic == 0 and weight == 700 and
                selection & 0b100000 and not selection & 0b1000001):
            return "bold", 0.
        slanted_face = ("italic" if mac_style == 2 and 350 <= weight <= 450 and
                        selection & 0x61 == 1 else
                        "bold-italic" if mac_style == 3 and weight == 700 and
                        selection & 0x61 == 0x21 else None)
        if slanted_face and -25 <= italic / 65536 <= -3 and post_len >= 16:
            # A producer may omit Serif and FixedPitch from the PDF descriptor.
            # Admit only proportional Latin text whose OS/2 family class and
            # PANOSE serif style both identify a sans-serif face.
            family_class = content[os2 + 30]
            family_type, serif_style, _, proportion = content[os2 + 32:os2 + 36]
            fixed_pitch = struct.unpack_from(">I", content, post + 12)[0]
            if (family_class == 8 and family_type == 2 and 11 <= serif_style <= 13 and
                    2 <= proportion <= 4 and fixed_pitch == 0):
                return slanted_face, italic / 65536
        return None
    except (struct.error, ValueError):
        return None


def _truetype_face(content: bytes) -> str | None:
    style = _truetype_style(content)
    return style[0] if style is not None else None


def _truetype_names(content: bytes) -> tuple[str | None, str | None] | None:
    """Return absent names, or refuse malformed/contradictory existing names."""
    try:
        count = struct.unpack_from(">H", content, 4)[0]
        for index in range(count):
            tag, _, offset, length = struct.unpack_from(">4sIII", content, 12 + 16 * index)
            if tag != b"name":
                continue
            if length < 6 or offset > len(content) or length > len(content) - offset:
                return None
            _, records, storage = struct.unpack_from(">HHH", content, offset)
            if records > 128 or 6 + 12 * records > length or storage > length:
                return None
            names: dict[int, set[str]] = {2: set(), 6: set()}
            for record in range(records):
                platform, _, _, name_id, size, start = struct.unpack_from(
                    ">HHHHHH", content, offset + 6 + 12 * record)
                if name_id not in names:
                    continue
                if size > 192 or start + size > length - storage:
                    return None
                encoded = content[offset + storage + start:offset + storage + start + size]
                value = encoded.decode("utf-16-be" if platform in (0, 3) else "latin-1")
                names[name_id].add(value)
            if len(names[6]) != 1 or len(names[2]) > 1:
                return None
            postscript = next(iter(names[6]))
            style = next(iter(names[2])) if names[2] else None
            return (postscript, style) if postscript and style != "" else None
        return None, None
    except (UnicodeError, struct.error, ValueError):
        return None


def _decoded_font_digest(stream: pikepdf.Stream) -> tuple[str, int, str, str | None, str | None, float] | None:
    """Hash only a bounded corroborated TrueType font program."""
    try:
        expected = int(stream.get(Name("/Length1")))
        compressed = int(stream.get(Name("/Length")))
        if not (1000 <= expected <= MAX_SOURCE_FONT_BYTES and
                1 <= compressed <= MAX_SOURCE_FONT_BYTES):
            return None
        filters = stream.get(Name("/Filter"))
        if isinstance(filters, Array):
            if len(filters) != 1:
                return None
            filters = filters[0]
        if filters not in (None, Name("/FlateDecode")):
            return None
        raw_bytes = stream.read_raw_bytes()
        if len(raw_bytes) != compressed:
            return None
        if filters is None:
            decoded = raw_bytes
        else:
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(raw_bytes, MAX_SOURCE_FONT_BYTES + 1)
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                return None
        style = _truetype_style(decoded) if len(decoded) == expected else None
        if style is None:
            return None
        face, intrinsic_angle = style
        names = _truetype_names(decoded)
        if names is None:
            return None
        intrinsic_name, style_name = names
        return sha256(decoded).hexdigest(), len(decoded), face, intrinsic_name, style_name, intrinsic_angle
    except (TypeError, ValueError, OverflowError, pikepdf.PdfError, zlib.error):
        return None


def _substitution_fonts(data: bytes, page_index: int) -> dict[str, tuple[str, str, str]]:
    """Admit simple unsheared regular, bold, italic, or bold italic subsets.

    PDFium supplies the drawing object's font program. Every page font
    resource contributes its normalized names, including unprefixed and Type0
    aliases, so an ambiguous name is refused even if only one is substitutable.
    """
    with pikepdf.open(BytesIO(data)) as pdf:
        resources = _effective_resources(pdf.pages[page_index].obj)
        fonts = resources.get(Name("/Font")) if isinstance(resources, Dictionary) else None
        if not isinstance(fonts, Dictionary) or len(fonts) > 512:
            return {}
        aliases: dict[str, int] = {}
        font_resources = []
        for font in fonts.values():
            if not isinstance(font, Dictionary):
                return {}
            names = _resource_font_aliases(font)
            if names is None:
                return {}
            font_resources.append(font)
            for name in names:
                aliases[name] = aliases.get(name, 0) + 1
        admitted: dict[str, tuple[str, str, str]] = {}
        total = 0
        programs = 0
        for font in font_resources:
            full_name = str(font.get(Name("/BaseFont"), "")).lstrip("/")
            if not _SUBSET_NAME.fullmatch(full_name):
                continue
            native_name = full_name.split("+", 1)[1]
            if aliases.get(native_name) != 1:
                continue
            # Mixed Type1/Type0 pages are ordinary. Inspect only an actual
            # simple TrueType subset with a real embedded FontFile2 stream.
            descriptor = font.get(Name("/FontDescriptor"))
            if (font.get(Name("/Subtype")) != Name("/TrueType") or
                    not isinstance(descriptor, Dictionary) or
                    not isinstance(descriptor.get(Name("/FontFile2")), pikepdf.Stream)):
                continue
            programs += 1
            if programs > MAX_SOURCE_FONT_PROGRAMS:
                return {}
            stream = descriptor[Name("/FontFile2")]
            try:
                claimed_length = int(stream.get(Name("/Length1")))
            except (TypeError, ValueError, OverflowError):
                continue
            if not 1000 <= claimed_length <= MAX_SOURCE_FONT_BYTES:
                continue
            # Charge every attempted program before decompression, including
            # malformed streams and fonts whose style will later be refused.
            total += claimed_length
            if total > MAX_SOURCE_FONT_TOTAL_BYTES:
                return {}
            program = _decoded_font_digest(stream)
            if program is None:
                continue
            digest, _, face, intrinsic_name, style_name, intrinsic_angle = program
            if (face in ("bold", "italic", "bold-italic") and intrinsic_name != native_name or
                    face == "regular" and intrinsic_name is not None and intrinsic_name != native_name):
                continue
            if (face == "bold" and style_name != "Bold" or
                    face == "italic" and style_name not in ("Italic", "Oblique") or
                    face == "bold-italic" and style_name not in ("Bold Italic", "Bold Oblique") or
                    face == "regular" and style_name is not None and
                    re.search(r"bold|italic|oblique|semi|demi|extra|ultra|narrow|condensed|"
                              r"compressed|wide|outline|negative", style_name, re.I)):
                continue
            if not _font_resource_matches_face(font, full_name, face, intrinsic_angle):
                continue
            admitted[native_name] = full_name, digest, face
        return admitted


def _pdfium_font_digest(font, cache: dict[int, str | None]) -> str | None:
    """Copy each actual PDFium font program at most once per page."""
    handle = getattr(font, "raw", font)
    pointer = ctypes.cast(handle, ctypes.c_void_p).value
    if pointer is None:
        return None
    if pointer in cache:
        return cache[pointer]
    if len(cache) >= MAX_SOURCE_FONT_PROGRAMS:
        return None
    cache[pointer] = None
    # FPDFFont_GetFontData takes size_t; c_ulong is only 32 bits on Windows x64.
    length = ctypes.c_size_t(0)
    if not raw.FPDFFont_GetFontData(handle, None, 0, ctypes.byref(length)):
        return None
    if not 1000 <= length.value <= MAX_SOURCE_FONT_BYTES:
        return None
    buffer = (ctypes.c_ubyte * length.value)()
    copied = ctypes.c_size_t(0)
    if not raw.FPDFFont_GetFontData(handle, buffer, length.value, ctypes.byref(copied)):
        return None
    if copied.value != length.value:
        return None
    cache[pointer] = sha256(bytes(buffer)).hexdigest()
    return cache[pointer]


def _verified_substitution_font(obj, candidates: dict[str, tuple[str, str, str]],
                                cache: dict[int, str | None]) -> tuple[str, str] | None:
    font = obj.get_font()
    candidate = candidates.get(font.get_base_name())
    if candidate is None or not font.is_embedded:
        return None
    return (candidate[0], candidate[2]) if _pdfium_font_digest(font, cache) == candidate[1] else None


def _font_resource_matches_face(font, name: str, face: str, intrinsic_angle: float) -> bool:
    try:
        desc = font.get(Name("/FontDescriptor"))
        if (font.get(Name("/Subtype")) != Name("/TrueType") or
                not isinstance(font.get(Name("/ToUnicode")), pikepdf.Stream) or
                not isinstance(desc, Dictionary) or
                str(desc.get(Name("/FontName"), "")).lstrip("/") != name or
                not isinstance(desc.get(Name("/FontFile2")), pikepdf.Stream)):
            return False
        flags = int(desc.get(Name("/Flags")))
        angle = float(desc.get(Name("/ItalicAngle")))
        stem = float(desc.get(Name("/StemV")))
        if not math.isfinite(angle) or not math.isfinite(stem) or abs(angle - intrinsic_angle) > .1:
            return False
        family = name.split("+", 1)[1]
        if face == "bold-italic":
            return (flags in (4 | 64, 32 | 64, 4 | 64 | 0x40000, 32 | 64 | 0x40000) and
                    80 <= stem <= 250 and
                    re.fullmatch(r"[A-Za-z0-9_.]+-Bold(?:Italic|Oblique)", family) is not None and
                    not re.search(r"serif|script|black|heavy|light|semi|demi|extra|ultra|"
                                  r"narrow|condensed|compressed|expanded|wide|outline|negative", family, re.I))
        if face == "italic":
            return (flags in (4 | 64, 32 | 64) and 35 <= stem <= 130 and
                    re.fullmatch(r"[A-Za-z0-9_.]+-(?:Italic|Oblique)", family) is not None and
                    not re.search(r"serif|script|black|heavy|light|semi|demi|extra|ultra|"
                                  r"narrow|condensed|compressed|expanded|wide|outline|negative", family, re.I))
        if angle != 0:
            return False
        if re.search(r"italic|oblique|serif|script|black|heavy|light|semi|demi|extra|ultra|"
                     r"narrow|condensed|compressed|expanded|wide|outline|negative", family, re.I):
            return False
        if face == "regular":
            return flags in (4, 32) and 35 <= stem <= 130 and not re.search(r"bold", family, re.I)
        return (face == "bold" and flags in (4, 32, 4 | 0x40000, 32 | 0x40000) and
                80 <= stem <= 250 and bool(re.search(r"bold", family, re.I)))
    except (TypeError, ValueError, OverflowError):
        return False


def _eligible(obj, geom, substitute_fonts: dict[str, tuple[str, str, str]],
              font_cache: dict[int, str | None]) -> tuple[bool, tuple[str, str] | None]:
    try:
        matrix = obj.get_matrix()
        if not (abs(matrix.b) < .0001 and abs(matrix.c) < .0001 and
                abs(matrix.a - 1) < .0001 and abs(matrix.d - 1) < .0001):
            return False, None
        size = obj.get_font_size()
        if not (4 <= size <= 72 and math.isfinite(size)):
            return False, None
        if raw.FPDFTextObj_GetTextRenderMode(obj) != raw.FPDF_TEXTRENDERMODE_FILL:
            return False, None
        box = _rect(geom, obj.get_bounds())
        kind = _font_kind(obj)
        source = (_verified_substitution_font(obj, substitute_fonts, font_cache)
                  if kind is None else None)
        return ((kind is not None or source is not None) and
                all(math.isfinite(v) for v in box) and
                0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1), source
    except (ValueError, RuntimeError):
        return False, None


def _objects(data: bytes, page_index: int, source_hash: str, *, substitute: bool = False):
    with pikepdf.open(BytesIO(data)) as pdf:
        geom = page_geom(pdf.pages[page_index].obj)
    substitution_fonts = _substitution_fonts(data, page_index) if substitute else {}
    doc = pdfium.PdfDocument(data)
    page = doc[page_index]
    textpage = page.get_textpage()
    found = []
    font_cache: dict[int, str | None] = {}
    try:
        candidates = []
        for ordinal, obj in enumerate(page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1)):
            if ordinal >= MAX_PAGE_TEXT_OBJECTS:
                raise ValueError("This page has too many individual text objects to edit safely.")
            value = _text_of(obj, textpage)
            if value.strip():
                candidates.append((value, obj.get_bounds()))
            if not value.strip() or len(value) > 256:
                continue
            eligible, source_font = _eligible(obj, geom, substitution_fonts, font_cache)
            if not eligible:
                continue
            bounds = obj.get_bounds()
            rect = _rect(geom, bounds)
            identity = [source_hash, page_index, ordinal, value,
                        [round(v, 4) for v in bounds],
                        [round(v, 4) for v in obj.get_matrix().get()]]
            identifier = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
            item = {"id": identifier, "text": value, "rect": rect}
            if source_font is not None:
                item.update(fontStrategy=SUBSTITUTE_VERA,
                            sourceFont=source_font[0],
                            replacementFont=(REPLACEMENT_BOLD_ITALIC_FONT if source_font[1] == "bold-italic"
                                             else REPLACEMENT_BOLD_FONT if source_font[1] == "bold"
                                             else REPLACEMENT_ITALIC_FONT if source_font[1] == "italic"
                                             else REPLACEMENT_FONT))
            found.append((item, obj, bounds))
        complete = []
        for item, obj, bounds in found:
            center = (bounds[1] + bounds[3]) / 2
            height = bounds[3] - bounds[1]
            nearby = [(value, box) for value, box in candidates
                      if abs((box[1] + box[3]) / 2 - center) <=
                      .6 * max(height, box[3] - box[1])]
            nearby.sort(key=lambda pair: pair[1][0])
            item["row"] = " ".join(" ".join(value.split()) for value, _ in nearby)[:200] or item["text"]
            complete.append((item, obj))
    except Exception:
        textpage.close()
        doc.close()
        raise
    return doc, page, textpage, complete


def _png(data: bytes, page_index: int, rect: list[float] | None = None) -> str:
    with pdfium.PdfDocument(data) as doc:
        page = doc[page_index]
        width, height = page.get_size()
        scale = min(2.0, (1600 if rect else 1000) / max(width, height))
        image = page.render(scale=scale).to_pil().convert("RGB")
    if rect is not None:
        w, h = image.size
        left = max(0, int(rect[0] * w - max(30, .04 * w)))
        top = max(0, int(rect[1] * h - max(30, .05 * h)))
        right = min(w, int(rect[2] * w + max(30, .04 * w)))
        bottom = min(h, int(rect[3] * h + max(30, .05 * h)))
        image = image.crop((left, top, right, bottom))
    if max(image.size) > 1000:
        image.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
    for _ in range(4):
        output = BytesIO()
        image.save(output, format="PNG", optimize=True)
        if output.tell() <= 2_000_000:
            return base64.b64encode(output.getvalue()).decode("ascii")
        image.thumbnail((max(1, image.width // 2), max(1, image.height // 2)), Image.Resampling.LANCZOS)
    raise ValueError("The preview image is too large to return safely.")


def edit_copy_targets(command: dict) -> dict:
    substitute = _font_strategy(command)
    data, digest = _source(command, False)
    count, provenance = _validated_pdf(data)
    index = _page_index(command, count)
    offset = command.get("targetOffset", 0)
    limit = command.get("targetLimit", 200)
    if type(offset) is not int or not 0 <= offset <= MAX_PAGE_TEXT_OBJECTS or type(limit) is not int or not 1 <= limit <= MAX_TARGETS:
        raise ValueError("Target page window is out of range.")
    doc, page, textpage, found = _objects(data, index, digest, substitute=substitute)
    try:
        targets = [item for item, _ in found[offset:offset + limit]]
        result = {"sha256": digest, "pageCount": count, "pageIndex": index,
                  "targets": targets, "targetCount": len(found),
                  "capped": offset + limit < len(found)}
        if result["capped"]:
            result["nextOffset"] = offset + len(targets)
        if command.get("includePageImage") is True:
            result["pageImage"] = _png(data, index)
        if provenance:
            result["provenance"] = provenance
            result["parentSha256"] = provenance["parentSha256"]
        return result
    finally:
        textpage.close()
        page.close()
        doc.close()


def _replacement(command: dict) -> str:
    operation = command.get("operation", "replace")
    if operation == "remove":
        if "replacement" in command:
            raise ValueError("Remove takes only a selected text target, without replacement text.")
        return ""
    if operation != "replace":
        raise ValueError("Choose Replace or Remove for this text edit.")
    value = command.get("replacement")
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_REPLACEMENT or
            value != value.strip() or any(ord(c) > 0xFFFF or
              unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value) or
            "\n" in value or "\r" in value):
        raise ValueError("Replacement must be 1–160 printable BMP characters on one line.")
    return value


def _new_text_object(doc, selected, replacement: str, *, vera_bytes: bytes | None = None):
    kind = "substitute" if vera_bytes is not None else _font_kind(selected)
    font = selected.get_font()
    loaded_font = None
    if kind in ("vera", "substitute"):
        font_bytes = vera_bytes if vera_bytes is not None else _vera_font()[1]
        buffer = (ctypes.c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)
        loaded_font = raw.FPDFText_LoadFont(doc, buffer, len(font_bytes), raw.FPDF_FONT_TRUETYPE, 1)
        if not loaded_font:
            raise ValueError("The supported replacement font could not be loaded.")
        if _pdfium_font_digest(loaded_font, {}) != sha256(font_bytes).hexdigest():
            raise ValueError("The loaded replacement font differs from the bundled Vera program.")
        font = loaded_font
    elif kind != "standard":
        raise ValueError("This text object uses an unsupported font.")
    try:
        if kind == "standard":
            try:
                replacement.encode("cp1252")
            except UnicodeEncodeError as exc:
                raise ValueError("The standard font cannot draw this Unicode character.") from exc
        else:
            from reportlab.pdfbase.ttfonts import TTFont
            coverage = TTFont("LedgerEditCoverage", BytesIO(font_bytes)).face.charToGlyph
        for char in replacement:
            if char.isspace():
                continue
            if kind in ("vera", "substitute") and not coverage.get(ord(char)):
                raise ValueError(f"The replacement font has no glyph for U+{ord(char):04X}.")
            if not raw.FPDFFont_GetGlyphPath(font, ord(char), selected.get_font_size()):
                raise ValueError(f"The replacement font cannot draw U+{ord(char):04X}.")
        raw_obj = raw.FPDFPageObj_CreateTextObj(doc, font, selected.get_font_size())
        if not raw_obj:
            raise ValueError("PDFium could not create replacement text.")
        encoded = (replacement + "\0").encode("utf-16-le")
        wide = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
        if not raw.FPDFText_SetText(raw_obj, wide):
            raise ValueError("PDFium could not encode replacement text.")
        new_obj = pdfium.PdfObject(raw_obj, pdf=doc)
        new_obj.set_matrix(selected.get_matrix())
        color = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
        if not raw.FPDFPageObj_GetFillColor(selected, *[ctypes.byref(c) for c in color]):
            raise ValueError("Cannot preserve the text color.")
        if not raw.FPDFPageObj_SetFillColor(new_obj, *[c.value for c in color]):
            raise ValueError("Cannot set the replacement text color.")
        return new_obj
    finally:
        if loaded_font:
            raw.FPDFFont_Close(loaded_font)


def _annotation_counts(pdf) -> list[int]:
    return [len(page.obj.get(Name("/Annots"), [])) for page in pdf.pages]


def _dest_index(annot, page_map: dict) -> int | None:
    dest = annot.get(Name("/Dest"))
    action = annot.get(Name("/A"))
    if dest is None and action is not None and action.get(Name("/S")) == Name("/GoTo"):
        dest = action.get(Name("/D"))
    if not isinstance(dest, Array) or not dest:
        return None
    first = dest[0]
    if isinstance(first, int):
        return first
    return page_map.get(getattr(first, "objgen", None))


def _intersects(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _remove_stale_links(pdf, index: int, bounds) -> int:
    page_map = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
    removed = 0
    for page_index, page in enumerate(pdf.pages):
        annots = page.obj.get(Name("/Annots"))
        if annots is None:
            continue
        kept = Array()
        page_removed = 0
        for annot in annots:
            if annot.get(Name("/Subtype")) != Name("/Link"):
                kept.append(annot)
                continue
            name = str(annot.get(Name("/NM"), ""))
            if not name.startswith("wpt-tape-link-"):
                kept.append(annot)
                continue
            dest_index = _dest_index(annot, page_map)
            rect = annot.get(Name("/Rect"))
            touching = (page_index == index and isinstance(rect, Array) and len(rect) == 4 and
                        _intersects([float(v) for v in rect], bounds))
            if dest_index is None and not touching:
                raise ValueError("A tape evidence link has an unverifiable destination.")
            # Only LedgerPDF's generated tape-row evidence jumps are stale.
            # Ordinary URI and intra-document links retain their exact meaning.
            if dest_index == index or touching:
                removed += 1
                page_removed += 1
            else:
                kept.append(annot)
        if page_removed:
            page.obj[Name("/Annots")] = kept
    return removed


def _logical_tape_links(session: dict | None, index: int) -> int:
    if not isinstance(session, dict) or index >= len(session.get("pages", [])):
        return 0
    page_id = session["pages"][index].get("id")
    return sum(1 for tape in session.get("tapes", []) if isinstance(tape, dict)
               for entry in tape.get("entries", []) if isinstance(entry, dict)
               and isinstance(entry.get("source"), dict)
               and entry["source"].get("page") == page_id)


def _assert_no_annotation_over_target(source: bytes, index: int, bounds) -> None:
    with pikepdf.open(BytesIO(source)) as pdf:
        for annot in pdf.pages[index].obj.get(Name("/Annots"), []):
            rect = annot.get(Name("/Rect"))
            if not isinstance(rect, Array) or len(rect) != 4:
                raise ValueError("An annotation has unknown bounds; edit refused.")
            x0, y0, x1, y1 = map(float, rect)
            if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
                raise ValueError("An annotation has unknown bounds; edit refused.")
            if _intersects((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), bounds):
                raise ValueError("An annotation overlaps the selected or replacement text; edit refused.")


def _assert_no_page_clipping(source: bytes, index: int) -> None:
    with pikepdf.open(BytesIO(source)) as pdf:
        try:
            operators = pikepdf.parse_content_stream(pdf.pages[index])
            for operands, operator in operators:
                name = str(operator)
                if name in ("W", "W*") or (name == "Tr" and int(operands[0]) in (4, 5, 6, 7)):
                    raise ValueError("Page clipping could change this text's appearance; edit refused.")
                if name in ("BMC", "BDC", "DP", "MP"):
                    raise ValueError("This page uses marked or layered content; edit refused.")
                if name in ("gs", "k", "scn") or (
                        name == "cs" and str(operands[0]) not in ("/DeviceRGB", "/DeviceGray")):
                    raise ValueError("This page uses a color space or graphics state the editor cannot preserve.")
                if name in ("Tc", "Tw", "Ts", "Tz") and float(operands[0]) != (100 if name == "Tz" else 0):
                    raise ValueError("This page uses custom text spacing or positioning; edit refused.")
                if name == '"' and (float(operands[0]) != 0 or float(operands[1]) != 0):
                    raise ValueError("This page uses custom text spacing; edit refused.")
        except (pikepdf.PdfError, IndexError, TypeError, OverflowError) as exc:
            raise ValueError("The page content stream could not be safely inspected.") from exc


def _later_paint_bounds(page, selected) -> list[tuple[float, float, float, float]]:
    chosen_pointer = ctypes.addressof(selected.raw.contents)
    seen = False
    later = []
    for obj in page.get_objects(max_depth=1):
        pointer = ctypes.addressof(obj.raw.contents)
        if pointer == chosen_pointer:
            seen = True
            continue
        if seen:
            try:
                later.append(obj.get_bounds())
            except Exception as exc:
                raise ValueError("A later drawing object has unknown bounds; edit refused.") from exc
    if not seen:
        raise ValueError("The selected text object is no longer on this page.")
    return later


def _session_and_anchors(pdf):
    result = session_store.read_session(pdf)
    return result, (session_store._read_catalog_attachment(pdf), session_store._read_page_attachment(pdf))


def _merged_resources(original, generated) -> Dictionary:
    """Keep opaque original resources while admitting PDFium's new text font."""
    merged = Dictionary()
    if original is not None:
        for key, value in original.items():
            merged[key] = value
    if generated is not None:
        for key, value in generated.items():
            old = merged.get(key)
            if isinstance(old, Dictionary) and isinstance(value, Dictionary):
                nested = Dictionary()
                for name, item in old.items():
                    nested[name] = item
                for name, item in value.items():
                    nested[name] = item
                merged[key] = nested
            else:
                merged[key] = value
    return merged


def _effective_resources(page_obj):
    current = page_obj
    for _ in range(32):
        resources = current.get(Name("/Resources"))
        if resources is not None:
            return resources
        current = current.get(Name("/Parent"))
        if current is None:
            break
    return None


def _render_open_page(page) -> Image.Image:
    width, height = page.get_size()
    if not 0 < width <= 4000 or not 0 < height <= 4000:
        raise ValueError("This page geometry is outside the supported edit range.")
    return page.render(scale=min(2.0, 1400 / max(width, height))).to_pil().convert("RGB")


def _render_page(data: bytes, index: int) -> Image.Image:
    with pdfium.PdfDocument(data) as doc:
        return _render_open_page(doc[index])


def _assert_original_text_visible(before: Image.Image, without: Image.Image,
                                  rect: list[float]) -> None:
    if before.size != without.size:
        raise ValueError("The original text's rendered page changed size.")
    delta = ImageChops.difference(before, without).convert("L").point(
        lambda value: 255 if value >= 12 else 0).getbbox()
    if delta is None:
        raise ValueError("The selected original text is not visibly printed.")
    width, height = before.size
    allowance = (int(rect[0] * width) - 8, int(rect[1] * height) - 8,
                 int(rect[2] * width) + 8, int(rect[3] * height) + 8)
    if not (allowance[0] <= delta[0] and allowance[1] <= delta[1] and
            delta[2] <= allowance[2] and delta[3] <= allowance[3]):
        raise ValueError("The selected original text has unverified visible geometry.")


def _verify_render_region(source: bytes, final: bytes, index: int,
                          before_rect: list[float], after_rect: list[float],
                          expected_render: Image.Image | None = None) -> None:
    before = _render_page(source, index)
    after = _render_page(final, index)
    if before.size != after.size:
        raise ValueError("The edited page changed its rendered dimensions.")
    if expected_render is not None and (expected_render.size != after.size or
            ImageChops.difference(expected_render, after).getbbox() is not None):
        raise ValueError("The saved page does not match the drawing with only the selected text removed.")
    delta = ImageChops.difference(before, after).getbbox()
    if delta is None:
        raise ValueError("The replacement did not visibly change the page.")
    width, height = before.size
    allowance = (max(0, int(min(before_rect[0], after_rect[0]) * width) - 8),
                 max(0, int(min(before_rect[1], after_rect[1]) * height) - 8),
                 min(width, int(max(before_rect[2], after_rect[2]) * width) + 8),
                 min(height, int(max(before_rect[3], after_rect[3]) * height) + 8))
    if not (allowance[0] <= delta[0] and allowance[1] <= delta[1] and
            delta[2] <= allowance[2] and delta[3] <= allowance[3]):
        raise ValueError("The PDF renderer changed content outside the selected text object.")


def _final_text_objects(data: bytes, index: int) -> list[tuple[str, list[float]]]:
    with pikepdf.open(BytesIO(data)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    with pdfium.PdfDocument(data) as doc:
        page = doc[index]
        textpage = page.get_textpage()
        try:
            return [(" ".join(_text_of(obj, textpage).split()), _rect(geom, obj.get_bounds()))
                    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1)]
        finally:
            textpage.close()


def _verify_final_text(source: bytes, final: bytes, index: int,
                       before: str, after: str, after_rect: list[float]) -> None:
    original = _final_text_objects(source, index)
    saved = _final_text_objects(final, index)
    if not after:
        # PDFium enumerates top-level text objects in paint order. A removal
        # must leave the other runs, including duplicate text, in place.
        def close_rect(left, right):
            return all(abs(a - b) <= .0001 for a, b in zip(left, right))
        selected = [i for i, (value, rect) in enumerate(original)
                    if value == " ".join(before.split()) and close_rect(rect, after_rect)]
        if len(selected) != 1:
            raise ValueError("Cannot identify one printed text run at the selected bounds.")
        del original[selected[0]]
        if len(original) != len(saved) or any(a != b or not close_rect(ar, br)
                                               for (a, ar), (b, br) in zip(original, saved)):
            raise ValueError("Text removal changed another printed run or its position.")
        return
    counts = Counter(value for value, _ in original)
    old = " ".join(before.split())
    new = " ".join(after.split())
    counts[old] -= 1
    if counts[old] == 0:
        del counts[old]
    counts[new] += 1
    if Counter(value for value, _ in saved) != counts:
        raise ValueError("The final PDF lost or changed non-target text.")
    if not any(value == new and max(abs(a - b) for a, b in zip(rect, after_rect)) <= .005
               for value, rect in saved):
        raise ValueError("The final PDF did not place the replacement at the selected bounds.")


def _verify_substitution_text_positions(source: bytes, final: bytes, index: int,
                                        before: str, before_rect: list[float],
                                        after: str, after_rect: list[float]) -> None:
    """Keep every other physical text occurrence fixed, including duplicates."""
    def key(value, rect):
        return (" ".join(value.split()), tuple(round(v, 3) for v in rect))

    original = Counter(key(value, rect) for value, rect in _final_text_objects(source, index))
    saved = Counter(key(value, rect) for value, rect in _final_text_objects(final, index))
    old = key(before, before_rect)
    new = key(after, after_rect)
    if original[old] != 1 or saved[new] < 1:
        raise ValueError("The selected font-substitution occurrence is ambiguous after saving.")
    original[old] -= 1
    saved[new] -= 1
    if not original[old]:
        del original[old]
    if not saved[new]:
        del saved[new]
    if original != saved:
        raise ValueError("Font substitution moved or changed another printed text occurrence.")


def _verify_substitution_output_font(final: bytes, index: int, after: str,
                                     after_rect: list[float], expected_digest: str) -> None:
    """Reopen the completed PDF and prove the selected ink uses bundled Vera."""
    with pikepdf.open(BytesIO(final)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    with pdfium.PdfDocument(final) as document:
        page = document[index]
        textpage = page.get_textpage()
        try:
            matches = [obj for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1)
                       if _text_of(obj, textpage) == after and
                       max(abs(a - b) for a, b in zip(_rect(geom, obj.get_bounds()), after_rect)) <= .005]
            if len(matches) != 1 or _pdfium_font_digest(matches[0].get_font(), {}) != expected_digest:
                raise ValueError("The saved replacement does not use the bundled Vera font.")
        finally:
            textpage.close()


def _finish_pdf(source: bytes, changed: bytes, index: int, bounds,
                before_rect: list[float], after_rect: list[float], record: dict,
                *, empty_after_removal: bool, expected_render: Image.Image | None) -> tuple[bytes, int]:
    with pikepdf.open(BytesIO(source)) as output, pikepdf.open(BytesIO(changed)) as generated:
        if len(output.pages) != len(generated.pages) or _annotation_counts(output) != _annotation_counts(generated):
            raise ValueError("PDFium changed page or annotation structure; edit refused.")
        if session_store.page_geometry_fingerprint(output) != session_store.page_geometry_fingerprint(generated):
            raise ValueError("PDFium changed page geometry; edit refused.")
        prior, anchors = _session_and_anchors(output)
        # Copy only the regenerated page's native drawing streams and resources.
        # All original catalog entries, other pages, annotations, attachments,
        # bookmarks, and opaque resources stay on the original pikepdf document.
        generated_page = output.copy_foreign(generated.pages[index].obj)
        original_page = output.pages[index].obj
        if "/Contents" in generated_page:
            original_page[Name("/Contents")] = generated_page[Name("/Contents")]
        elif empty_after_removal:
            # PDFium omits Contents when the last drawing object is removed.
            del original_page[Name("/Contents")]
        else:
            raise ValueError("PDFium did not provide the edited page content.")
        if Name("/Thumb") in original_page:
            del original_page[Name("/Thumb")]
        generated_resources = _effective_resources(generated_page)
        if generated_resources is None and record["after"]:
            raise ValueError("PDFium did not provide the replacement page resources.")
        original_page[Name("/Resources")] = output.make_indirect(_merged_resources(
            _effective_resources(original_page), generated_resources))
        removed = _remove_stale_links(output, index, bounds)
        affected = max(removed, _logical_tape_links(prior.get("session"), index))
        write_edit_provenance(output, record)
        final = BytesIO()
        output.save(final)
        if final.tell() > MAX_SOURCE_BYTES:
            raise ValueError("The edited copy exceeds the supported 128 MiB file size.")
        data = final.getvalue()
    with pikepdf.open(BytesIO(data)) as reopened:
        if read_edit_provenance(reopened) != record:
            raise ValueError("The edit record did not survive saving.")
        saved, saved_anchors = _session_and_anchors(reopened)
        if saved_anchors != anchors or saved.get("found") != prior.get("found"):
            raise ValueError("The editable session did not survive saving.")
        if prior.get("found") and (saved.get("payload_intact") is not True or
                                   saved.get("session") != prior.get("session")):
            raise ValueError("The review record changed while saving.")
        if prior.get("found"):
            session = prior.get("session", {})
            linked = session_store._linked_page_ids(session)
            if index < len(session.get("pages", [])):
                page_id = session["pages"][index].get("id")
                if page_id in linked and page_id not in saved.get("changed_evidence_page_ids", []):
                    raise ValueError("The edited evidence page was not invalidated on reopen.")
    _verify_render_region(source, data, index, before_rect, after_rect, expected_render)
    _verify_final_text(source, data, index, record["before"], record["after"], after_rect)
    return data, affected


def _edit(command: dict, apply: bool) -> dict:
    substitute = _font_strategy(command)
    if substitute and command.get("operation", "replace") == "remove":
        raise ValueError("Font substitution is available only for replacement, not removal.")
    source, digest = _source(command, True)
    count, _ = _validated_pdf(source, for_edit=True)
    index = _page_index(command, count)
    target_id = command.get("targetId")
    if not isinstance(target_id, str) or len(target_id) != 32:
        raise ValueError("Choose a current text target.")
    replacement = _replacement(command)
    doc, page, textpage, found = _objects(source, index, digest, substitute=substitute)
    new_obj = None
    try:
        chosen = next(((item, obj) for item, obj in found if item["id"] == target_id), None)
        if chosen is None:
            raise ValueError("This text target changed or is not editable. List targets again.")
        item, selected = chosen
        requires_substitution = item.get("fontStrategy") == SUBSTITUTE_VERA
        if substitute and not requires_substitution:
            raise ValueError("This target uses its original font. Preview without font substitution.")
        font_bytes = font_digest = None
        if requires_substitution:
            font_loader = {
                REPLACEMENT_FONT: _vera_font,
                REPLACEMENT_BOLD_FONT: _vera_bold_font,
                REPLACEMENT_ITALIC_FONT: _vera_italic_font,
                REPLACEMENT_BOLD_ITALIC_FONT: _vera_bold_italic_font,
            }.get(item.get("replacementFont"))
            if font_loader is None:
                raise ValueError("This replacement font is unsupported. List targets again.")
            _, font_bytes, font_digest = font_loader()
        before = item["text"]
        if replacement == before:
            raise ValueError("Choose a replacement that changes the selected text.")
        old_bounds = selected.get_bounds()
        _assert_no_page_clipping(source, index)
        later_bounds = _later_paint_bounds(page, selected)
        new_obj = (_new_text_object(doc, selected, replacement, vera_bytes=font_bytes)
                   if replacement else None)
        original_render = _render_open_page(page) if requires_substitution else None
        textpage.close()
        textpage = None
        page.remove_obj(selected)
        selected.close()
        if original_render is not None:
            _assert_original_text_visible(original_render, _render_open_page(page), item["rect"])
        new_bounds = old_bounds
        if new_obj is not None:
            page.insert_obj(new_obj)
            new_bounds = new_obj.get_bounds()
        if requires_substitution:
            old_width = old_bounds[2] - old_bounds[0]
            old_height = old_bounds[3] - old_bounds[1]
            new_width = new_bounds[2] - new_bounds[0]
            new_height = new_bounds[3] - new_bounds[1]
            if (not all(math.isfinite(v) and v > 0 for v in
                        (old_width, old_height, new_width, new_height)) or
                    not .8 <= new_width / old_width <= (1.30 if item["replacementFont"] in
                                                        (REPLACEMENT_BOLD_FONT, REPLACEMENT_BOLD_ITALIC_FONT) else 1.25) or
                    not .8 <= new_height / old_height <= 1.25):
                raise ValueError("The substitute font's rendered metrics differ too much for this target.")
        union = (min(old_bounds[0], new_bounds[0]), min(old_bounds[1], new_bounds[1]),
                 max(old_bounds[2], new_bounds[2]), max(old_bounds[3], new_bounds[3]))
        _assert_no_annotation_over_target(source, index, union)
        if (new_bounds[0] < old_bounds[0] - max(8, (old_bounds[2] - old_bounds[0]) * .2) or
                new_bounds[2] > old_bounds[2] + max(24, (old_bounds[2] - old_bounds[0]) * .4) or
                new_bounds[1] < old_bounds[1] - 6 or new_bounds[3] > old_bounds[3] + 6):
            raise ValueError("Replacement is too wide for this text target.")
        if any(_intersects(bounds, old_bounds) or _intersects(bounds, new_bounds)
               for bounds in later_bounds):
            raise ValueError("A later drawing object covers the selected text; edit refused.")
        with pikepdf.open(BytesIO(source)) as pdf:
            geom = page_geom(pdf.pages[index].obj)
        new_rect = _rect(geom, new_bounds)
        if any(not 0 <= v <= 1 for v in new_rect) or new_rect[0] >= new_rect[2] or new_rect[1] >= new_rect[3]:
            raise ValueError("Replacement would extend outside the visible page.")
        new_pointer = ctypes.addressof(new_obj.raw.contents) if new_obj is not None else None
        for other in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1):
            if ctypes.addressof(other.raw.contents) != new_pointer and _intersects(other.get_bounds(), new_bounds):
                raise ValueError("The text edit would overlap another printed text object.")
        # A crop around the edit cannot prove that a drawing underneath the
        # letters survived. Render the actual remaining objects before saving
        # and require the completed PDF to reproduce all of them.
        empty_after_removal = not replacement and raw.FPDFPage_CountObjects(page) == 0
        expected_render = _render_open_page(page) if not replacement else None
        page.gen_content()
        stream = BytesIO()
        doc.save(stream)
        changed = stream.getvalue()
    finally:
        if textpage is not None:
            textpage.close()
        if new_obj is not None:
            new_obj.close()
        page.close()
        doc.close()
    with pdfium.PdfDocument(source) as original_doc, pdfium.PdfDocument(changed) as edited_doc:
        def normalized(value: str) -> str:
            # PDFium's regeneration can remove an invisible trailing separator
            # from a neighboring text-showing object. Pixel bounds below still
            # require all visible non-target content to remain identical.
            return " ".join(value.split())

        def texts(document):
            pg = document[index]
            tp = pg.get_textpage()
            try:
                return Counter(normalized(_text_of(obj, tp)) for obj in
                               pg.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1))
            finally:
                tp.close()
        expected = texts(original_doc)
        expected[normalized(before)] -= 1
        if expected[normalized(before)] == 0:
            del expected[normalized(before)]
        if replacement:
            expected[normalized(replacement)] += 1
        if texts(edited_doc) != expected:
            raise ValueError("The saved PDF text did not match the requested single-object edit.")
    actor = command.get("actor", "user")
    if actor not in ("user", "agent"):
        raise ValueError("Edit actor must be user or agent.")
    who = command.get("who")
    if who is not None and (not isinstance(who, str) or not who.strip() or len(who) > 80 or
                            any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in who)):
        raise ValueError("Edit attribution must be at most 80 printable characters.")
    record = {"parentSha256": digest, "pageIndex": index, "targetId": target_id,
              "before": before, "after": replacement, "actor": actor,
              "editedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if who:
        record["who"] = who
    with pikepdf.open(BytesIO(source)) as source_pdf:
        recovered = session_store.read_session(source_pdf)
        if recovered.get("found"):
            if index >= len(recovered["session"].get("pages", [])):
                raise ValueError("The editable binder page map is incomplete.")
            page_id = recovered["session"]["pages"][index]["id"]
            record["pageId"] = page_id
            record["evidenceRevisions"] = next_evidence_revisions(
                source_pdf, page_id, digest, target_id, record["editedAt"])
    final, affected = _finish_pdf(source, changed, index, old_bounds, item["rect"], new_rect, record,
                                  empty_after_removal=empty_after_removal, expected_render=expected_render)
    token_data = [digest, index, target_id, before, replacement, affected]
    if requires_substitution:
        _verify_substitution_text_positions(source, final, index, before, item["rect"],
                                            replacement, new_rect)
        _verify_substitution_output_font(final, index, replacement, new_rect,
                                         sha256(font_bytes).hexdigest())
        # Bind the proposed rendered page as well as the font binary. A new
        # asset or changed renderer cannot silently use an old confirmation.
        rendered_digest = sha256(_render_page(final, index).tobytes()).hexdigest()
        token_data.extend([SUBSTITUTE_VERA, item["sourceFont"], item["replacementFont"],
                           font_digest, rendered_digest])
    preview_id = sha256(json.dumps(token_data,
                                   separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview this edit again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index,
              "targetId": target_id, "before": before, "after": replacement,
              "rect": item["rect"], "previewId": preview_id,
              "affectedLinks": affected, "provenance": record}
    if requires_substitution:
        result.update(fontStrategy=SUBSTITUTE_VERA, sourceFont=item["sourceFont"],
                      replacementFont=item["replacementFont"])
    if not apply:
        crop = _rect(geom, union)
        result["beforeImage"] = _png(source, index, crop)
        result["afterImage"] = _png(final, index, crop)
        return result
    # The publisher runs this check after preparing the complete private file,
    # immediately before its exclusive, no-clobber publication.
    result["output"] = publish_new_pdf(command["output"], final,
                                       before_publish=lambda: require_current_snapshot(command["path"], digest))
    result["outputSha256"] = sha256(final).hexdigest()
    return result


def edit_copy_preview(command: dict) -> dict:
    return _edit(command, False)


def edit_copy_apply(command: dict) -> dict:
    return _edit(command, True)
