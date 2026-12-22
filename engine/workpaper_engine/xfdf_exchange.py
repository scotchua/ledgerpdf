"""Strictly offline ISO 19444-1 XFDF comment import/export (MK-05).

Security & fidelity invariants:
- XML parsing uses `lxml.etree.XMLParser(resolve_entities=False, no_network=True,
  load_dtd=False, huge_tree=False)` and explicitly rejects DOCTYPE/ENTITY
  declarations (prevents XXE, Billion Laughs, and external resource fetches).
- Uses the page and `/NM` (`name`) for repeat imports. The LedgerPDF parent-page
  attribute qualifies a standard `inreplyto` when its name occurs on multiple pages.
- Supports standard annotations: `text`, `highlight`, `underline`, `strikeout`,
  `squiggly`, `square`, `circle`, `line`, `ink`, `freetext`, including replies
  (`inreplyto`/`replyType`), review status replies (`state`/`statemodel`), Unicode,
  repeated names on different pages, and rotated pages (0/90/180/270).
- Explicitly refuses unsupported annotation subtypes with structured diagnostics
  rather than silently dropping or corrupting them.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
from itertools import zip_longest
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from uuid import uuid4
import warnings

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name

from .comment_status_copy import (
    IMPORTED_REVIEW_KEY,
    PDF_DATE_RE,
    _pdf_date_timestamp,
    _read_imported_review_marker,
    has_signed_field as _is_signed,
)
from .edit_copy_io import _publish_exclusively, publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot

XFDF_NS = "http://ns.adobe.com/xfdf/"
IDENTITY_NS = "urn:ledgerpdf:xfdf:identity:1"
PARENT_PAGE = f"{{{IDENTITY_NS}}}parent-page"
IMPORTED_REVIEW_ATTR = f"{{{IDENTITY_NS}}}imported-review"
IMPORTED_BY_ATTR = f"{{{IDENTITY_NS}}}imported-by"
MAX_INK_STROKES = 10_000
MAX_INK_POINTS = 200_000
VALID_LINE_ENDINGS = frozenset({
    "None", "Square", "Circle", "Diamond", "OpenArrow", "ClosedArrow",
    "Butt", "ROpenArrow", "RClosedArrow", "Slash",
})
_UNCARRIED_LINE_XFDF_ATTRS = (
    "leaderLength", "leaderExtend", "leaderOffset", "caption",
    "caption-style", "caption-offset-h", "caption-offset-v",
    "interior-color", "style", "dashes",
)
_INVALID_XML_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
SUBTYPE_TO_TAG = {
    "/Text": "text",
    "/Highlight": "highlight",
    "/Underline": "underline",
    "/StrikeOut": "strikeout",
    "/Squiggly": "squiggly",
    "/Square": "square",
    "/Circle": "circle",
    "/Line": "line",
    "/Ink": "ink",
    "/FreeText": "freetext",
}
TAG_TO_SUBTYPE = {v: k for k, v in SUBTYPE_TO_TAG.items()}
ANNOTATION_FLAG_BITS = {
    name: 1 << bit
    for bit, name in enumerate((
        "invisible", "hidden", "print", "nozoom", "norotate", "noview",
        "readonly", "locked", "togglenoview", "lockedcontents",
    ))
}
ANNOTATION_FLAG_MASK = sum(ANNOTATION_FLAG_BITS.values())
MAX_XFDF_BYTES = 16 * 1024 * 1024
AnnotationIdentity = tuple[int, str]
UNSUPPORTED_REPLY_PARENT = "unsupported-reply-parent"


class XfdfRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"XFDF_{code}: {message}")


def _validate_xml_string(value: str, label: str) -> str:
    if _INVALID_XML_CHAR_RE.search(value):
        raise XfdfRefusal(
            "UNEXPORTABLE_TEXT",
            f"Annotation {label} contains a control character that XML cannot represent.",
        )
    return value


def _decode_xml_for_prolog_check(xml_bytes: bytes) -> str:
    if xml_bytes.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return xml_bytes.decode("utf-32", errors="replace")
    if xml_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return xml_bytes.decode("utf-16", errors="replace")
    if xml_bytes.startswith(b"\xef\xbb\xbf"):
        return xml_bytes.decode("utf-8-sig", errors="replace")
    # Handle BOM-less UTF-16LE/BE starting with "<?"
    if xml_bytes.startswith(b"<\x00?\x00") or xml_bytes.startswith(b"<\x00"):
        return xml_bytes.decode("utf-16-le", errors="replace")
    if xml_bytes.startswith(b"\x00<\x00?") or xml_bytes.startswith(b"\x00<"):
        return xml_bytes.decode("utf-16-be", errors="replace")
    try:
        return xml_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return xml_bytes.decode("latin-1", errors="replace")


def _safe_parse_xml(xml_bytes: bytes) -> etree._Element:
    if len(xml_bytes) > MAX_XFDF_BYTES:
        raise XfdfRefusal("TOO_LARGE", "XFDF file exceeds 16 MiB limit.")
    # Inspect the entire prolog (in any supported encoding) before the root <xfdf> tag
    # so declarations after >64 KiB comments or in UTF-16 are rejected, while literal
    # mentions of "DOCTYPE" inside <contents> or CDATA remain allowed.
    decoded = _decode_xml_for_prolog_check(xml_bytes)
    lower_decoded = decoded.lower()
    root_pos = lower_decoded.find("<xfdf")
    prolog = lower_decoded[:root_pos] if root_pos >= 0 else lower_decoded
    if "<!doctype" in prolog or "<!entity" in prolog:
        raise XfdfRefusal("UNSAFE_XML", "DOCTYPE and ENTITY declarations are refused (offline XML policy).")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        dtd_validation=False,
    )
    try:
        root = etree.fromstring(xml_bytes, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise XfdfRefusal("MALFORMED_XML", f"Invalid XFDF XML: {exc}") from None
    docinfo = root.getroottree().docinfo
    if docinfo.doctype or docinfo.internalDTD is not None or docinfo.externalDTD is not None:
        raise XfdfRefusal("UNSAFE_XML", "DOCTYPE and DTD declarations are refused (offline XML policy).")
    if any(isinstance(node, etree._Entity) for node in root.iter()):
        raise XfdfRefusal("UNSAFE_XML", "XML entity references are refused (offline XML policy).")
    local = etree.QName(root.tag).localname
    if local != "xfdf":
        raise XfdfRefusal("INVALID_ROOT", f"Expected <xfdf> root element, got <{local}>.")
    return root


def _format_number(value: Decimal | int) -> str:
    if not value:
        return "0"
    fixed = format(value, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def _format_rect(arr: Array) -> str:
    return ",".join(_format_number(value) for value in arr)


def _parse_nums(raw: str | None) -> Array | None:
    if not raw:
        return None
    parts = [part.strip() for part in raw.split(",")]
    if any(len(part) > 512 or not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", part
    ) for part in parts):
        return None
    try:
        numbers = [Decimal(part) for part in parts]
    except InvalidOperation:
        return None
    if any(abs(value.adjusted()) > 308 for value in numbers if value):
        return None
    tokens = " ".join(_format_number(value) for value in numbers)
    # Parsing fixed-point PDF tokens preserves Decimal precision in pikepdf.
    return pikepdf.Object.parse(f"[{tokens}]".encode("ascii"))


def _stable_nm(digest: str, page_index: int, slot: int, objgen: tuple[int, int]) -> str:
    return f"lpdf-{sha256(f'{digest}:{page_index}:{slot}:{objgen}'.encode()).hexdigest()[:24]}"


def _name(annot: Dictionary) -> str:
    value = str(annot.get("/NM", ""))
    return value if value.strip() else ""


def _annotations(pdf: pikepdf.Pdf) -> Iterator[tuple[int, int, Dictionary]]:
    for page_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for slot, annot in enumerate(annots):
                if isinstance(annot, Dictionary):
                    yield page_idx, slot, annot


def _is_finite_pdf_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _extract_line_endpoints(annot: Dictionary) -> tuple[str, str] | None:
    line = annot.get("/L")
    if not isinstance(line, Array) or len(line) != 4:
        return None
    if not all(_is_finite_pdf_number(v) for v in line):
        return None
    start = f"{_format_number(line[0])},{_format_number(line[1])}"
    end = f"{_format_number(line[2])},{_format_number(line[3])}"
    return start, end


def _extract_ink_strokes(annot: Dictionary) -> list[list[str]] | None:
    ink = annot.get("/InkList")
    if not isinstance(ink, Array) or len(ink) == 0 or len(ink) > MAX_INK_STROKES:
        return None
    strokes: list[list[str]] = []
    total_points = 0
    for stroke in ink:
        if not isinstance(stroke, Array) or len(stroke) < 2 or len(stroke) % 2 != 0:
            return None
        total_points += len(stroke) // 2
        if total_points > MAX_INK_POINTS:
            return None
        if not all(_is_finite_pdf_number(v) for v in stroke):
            return None
        strokes.append([_format_number(v) for v in stroke])
    return strokes


def _parse_line_endpoints(el: etree._Element, nm: str) -> Array:
    start_arr = _parse_nums(el.get("start"))
    end_arr = _parse_nums(el.get("end"))
    if start_arr is None or len(start_arr) != 2 or end_arr is None or len(end_arr) != 2:
        raise XfdfRefusal("INVALID_GEOMETRY", f"Line annotation '{nm}' requires valid 2-number start and end attributes.")
    return Array([start_arr[0], start_arr[1], end_arr[0], end_arr[1]])


def _parse_ink_gestures(el: etree._Element, nm: str) -> Array:
    inklist_el = None
    for child in el:
        if isinstance(child.tag, str) and etree.QName(child.tag).localname.lower() == "inklist":
            inklist_el = child
            break
    if inklist_el is None:
        raise XfdfRefusal("INVALID_GEOMETRY", f"Ink annotation '{nm}' is missing an <inklist> element.")
    strokes: list[Array] = []
    total_points = 0
    for child in inklist_el:
        if not isinstance(child.tag, str) or etree.QName(child.tag).localname.lower() != "gesture":
            continue
        raw = "".join(child.itertext()).strip()
        if not raw:
            raise XfdfRefusal("INVALID_GEOMETRY", f"Ink annotation '{nm}' contains an empty <gesture>.")
        # Standard XFDF separates points with ';' (x1,y1;x2,y2), and some writers emit flat comma lists.
        normalized = raw.replace(";", ",")
        coords = _parse_nums(normalized)
        if coords is None or len(coords) < 2 or len(coords) % 2 != 0:
            raise XfdfRefusal("INVALID_GEOMETRY", f"Ink annotation '{nm}' contains an invalid <gesture> coordinate list.")
        total_points += len(coords) // 2
        if len(strokes) + 1 > MAX_INK_STROKES or total_points > MAX_INK_POINTS:
            raise XfdfRefusal("INVALID_GEOMETRY", f"Ink annotation '{nm}' exceeds allowed stroke/point limits.")
        strokes.append(coords)
    if not strokes:
        raise XfdfRefusal("INVALID_GEOMETRY", f"Ink annotation '{nm}' must contain at least one <gesture> stroke.")
    return Array(strokes)


def _extract_line_endings(annot: Dictionary) -> tuple[str, str]:
    le = annot.get("/LE")
    if not isinstance(le, Array) or len(le) != 2:
        return "None", "None"
    head = str(le[0]).lstrip("/") or "None"
    tail = str(le[1]).lstrip("/") or "None"
    return (head if head in VALID_LINE_ENDINGS else "None"), (tail if tail in VALID_LINE_ENDINGS else "None")


_BORDER_WIDTH_SUBTYPES = frozenset({"/Line", "/Ink", "/Square", "/Circle"})


def _extract_border_width(annot: Dictionary) -> str | None:
    bs = annot.get("/BS")
    if isinstance(bs, Dictionary) and "/W" in bs and _is_finite_pdf_number(bs["/W"]):
        w = bs["/W"]
        if float(w) != 1.0:
            return _format_number(Decimal(str(w)))
        return None
    border = annot.get("/Border")
    if isinstance(border, Array) and len(border) >= 3 and _is_finite_pdf_number(border[2]):
        w = border[2]
        if float(w) != 1.0:
            return _format_number(Decimal(str(w)))
    return None


def _extract_opacity(annot: Dictionary) -> tuple[str | None, bool]:
    """Return (formatted_opacity_or_none, invalid_present). Default opacity 1.0 is omitted."""
    if "/CA" not in annot:
        return None, False
    ca = annot.get("/CA")
    if not _is_finite_pdf_number(ca):
        return None, True
    val = Decimal(str(ca))
    if val < 0 or val > 1:
        return None, True
    if val == 1:
        return None, False
    return _format_number(val), False


def _uncarried_pdf_line_styles(annot: Dictionary) -> list[str]:
    found: list[str] = []
    for key in ("/LL", "/LLE", "/LLO"):
        if key in annot and _is_finite_pdf_number(annot[key]) and float(annot[key]) != 0.0:
            found.append(key)
    if annot.get("/Cap") is True:
        found.append("/Cap")
    for key in ("/CP", "/CO", "/IC", "/Measure"):
        if key in annot:
            found.append(key)
    le = annot.get("/LE")
    if isinstance(le, Array) and len(le) == 2:
        for ending in le:
            raw_name = str(ending).lstrip("/")
            if raw_name and raw_name not in VALID_LINE_ENDINGS:
                found.append(f"/LE:{raw_name}")
    bs = annot.get("/BS")
    if isinstance(bs, Dictionary):
        if "/S" in bs and bs["/S"] != Name("/S"):
            found.append("/BS/S")
        if "/D" in bs:
            found.append("/BS/D")
    return found


def _shared_annots_page_indices(pdf: pikepdf.Pdf) -> set[int]:
    """Return 0-based page indices whose indirect /Annots array is shared with another page."""
    pages_by_array: dict[tuple[int, int], list[int]] = defaultdict(list)
    for p_idx, page in enumerate(pdf.pages):
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array) and annots.objgen != (0, 0):
            pages_by_array[annots.objgen].append(p_idx)
    shared: set[int] = set()
    for idxs in pages_by_array.values():
        if len(idxs) > 1:
            shared.update(idxs)
    return shared


def _check_shared_annots_arrays(
    pdf: pikepdf.Pdf,
    *,
    extra_objgens: set[tuple[int, int]] | None = None,
) -> None:
    """Refuse when an indirect /Annots array shared by multiple pages holds an unnamed supported comment."""
    array_pages: dict[tuple[int, int], list[Array]] = defaultdict(list)
    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array) and annots.objgen != (0, 0):
            array_pages[annots.objgen].append(annots)
    for arrays in array_pages.values():
        if len(arrays) <= 1:
            continue
        for annot in arrays[0]:
            if not isinstance(annot, Dictionary):
                continue
            if _name(annot):
                continue
            subtype = str(annot.get("/Subtype", ""))
            if subtype in SUBTYPE_TO_TAG or (extra_objgens is not None and annot.objgen in extra_objgens):
                raise XfdfRefusal(
                    "IDENTITY_CONFLICT",
                    "An unnamed supported comment is in an /Annots array shared by multiple pages.",
                )


def _plan_unnamed_supported_identities(
    pdf: pikepdf.Pdf,
    digest: str,
    *,
    initial_entries: list[tuple[int, int, Dictionary]] | None = None,
    extra_objgens: set[tuple[int, int]] | None = None,
    reserved_page_names: set[tuple[int, str]] | None = None,
) -> list[tuple[Dictionary, int, str]]:
    """Plan original XFDF `/NM` assignments for unnamed supported annotations without mutating `pdf`.

    Uses exact 0-based page index and raw `/Annots` slot from `initial_entries` (including
    unrelated unsupported objects earlier in `/Annots`) and the source PDF `digest`, matching
    `export_xfdf`. Never infers identity from text, rectangle, or author. Never touches
    existing nonempty names or unrelated unsupported annotations. Raises `XfdfRefusal`
    (`IDENTITY_CONFLICT`) before mutation on any shared-object placement or name collision.
    """
    _check_shared_annots_arrays(pdf, extra_objgens=extra_objgens)
    source_entries = initial_entries if initial_entries is not None else list(_annotations(pdf))
    current_entries = list(_annotations(pdf)) if initial_entries is not None else source_entries
    placements = Counter(annot.objgen for _, _, annot in source_entries if annot.objgen != (0, 0))
    existing_names = Counter((p_idx, nm) for p_idx, _, annot in current_entries if (nm := _name(annot)))
    planned_keys: set[tuple[int, str]] = set(reserved_page_names or ())
    planned: list[tuple[Dictionary, int, str]] = []

    for p_idx, slot, annot in source_entries:
        if _name(annot):
            continue
        subtype = str(annot.get("/Subtype", ""))
        if subtype not in SUBTYPE_TO_TAG and (extra_objgens is None or annot.objgen not in extra_objgens):
            continue
        if annot.objgen != (0, 0) and placements[annot.objgen] > 1:
            raise XfdfRefusal(
                "IDENTITY_CONFLICT",
                "An unnamed supported comment is placed in multiple annotation slots.",
            )
        synthesized = _stable_nm(digest, p_idx, slot, annot.objgen)
        if existing_names[(p_idx, synthesized)] > 0 or (p_idx, synthesized) in planned_keys:
            raise XfdfRefusal(
                "IDENTITY_CONFLICT",
                f"Synthesized comment name '{synthesized}' collides on page {p_idx + 1}.",
            )
        planned_keys.add((p_idx, synthesized))
        planned.append((annot, p_idx, synthesized))

    return planned


def _validate_flag_bits(value: Any) -> int:
    if type(value) is not int or value < 0 or value & ~ANNOTATION_FLAG_MASK:
        raise XfdfRefusal("INVALID_FLAGS", "Annotation flags must use supported PDF annotation flag bits.")
    return value


def _stored_flag_bits(value: Any) -> int:
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        value = int(value)
    if type(value) is not int or value < 0:
        raise XfdfRefusal("INVALID_FLAGS", "Stored PDF annotation flags must be a nonnegative integer.")
    # Project onto flags XFDF can represent without changing the PDF annotation.
    return value & ANNOTATION_FLAG_MASK


def _parse_flag_bits(raw: str) -> int:
    raw = raw.strip()
    # Older LedgerPDF exports used a decimal bitmask instead of XFDF names.
    if re.fullmatch(r"\+?[0-9]+", raw):
        digits = raw.lstrip("+").lstrip("0")
        if len(digits) > len(str(ANNOTATION_FLAG_MASK)):
            raise XfdfRefusal("INVALID_FLAGS", "Annotation flags must use supported PDF annotation flag bits.")
        return _validate_flag_bits(int(digits or "0"))
    bits = 0
    for token in raw.split(","):
        bit = ANNOTATION_FLAG_BITS.get(token.strip().lower())
        if bit is None:
            raise XfdfRefusal("INVALID_FLAGS", "XFDF flags must be a comma-separated list of supported annotation flag names.")
        bits |= bit
    return bits


def _annotation_attributes(annot: Dictionary) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for attr, key in (
        ("title", "/T"), ("date", "/M"), ("creationdate", "/CreationDate"),
        ("subject", "/Subj"), ("statemodel", "/StateModel"), ("state", "/State"),
    ):
        value = str(annot.get(key, ""))
        if value:
            attrs[attr] = value
    rect = annot.get("/Rect")
    if isinstance(rect, Array) and len(rect) == 4:
        attrs["rect"] = _format_rect(rect)
    # Canonical flag names also compare by meaning in duplicate detection.
    flags = _stored_flag_bits(annot.get("/F", 0))
    if flags:
        attrs["flags"] = ",".join(name for name, bit in ANNOTATION_FLAG_BITS.items() if flags & bit)
    color = _annot_color_hex(annot)
    if color:
        attrs["color"] = color
    coords = annot.get("/QuadPoints")
    if isinstance(coords, Array) and len(coords) >= 8 and len(coords) % 8 == 0:
        attrs["coords"] = _format_rect(coords)
    if annot.get("/Subtype") == Name("/Line"):
        endpoints = _extract_line_endpoints(annot)
        if endpoints is not None:
            attrs["start"], attrs["end"] = endpoints
        head, tail = _extract_line_endings(annot)
        if head != "None":
            attrs["head"] = head
        if tail != "None":
            attrs["tail"] = tail
    if str(annot.get("/Subtype", "")) in _BORDER_WIDTH_SUBTYPES:
        width = _extract_border_width(annot)
        if width is not None:
            attrs["width"] = width
    opacity, _ = _extract_opacity(annot)
    if opacity is not None:
        attrs["opacity"] = opacity
    return attrs


def _explicit_pdf_timestamp(value: str) -> float | None:
    match = PDF_DATE_RE.fullmatch(value.rstrip())
    # Partial dates and dates without a zone compare as written. Defaults used
    # for ordering review history do not establish an equivalent instant.
    if match is None or match.end(6) in (-1, match.end()):
        return None
    return _pdf_date_timestamp(value)


def _same_annotation_attributes(existing: Dictionary, incoming: Dictionary) -> bool:
    before = _annotation_attributes(existing)
    after = _annotation_attributes(incoming)
    for key in ("date", "creationdate"):
        original = before.pop(key, "")
        echoed = after.pop(key, "")
        if original != echoed:
            instant = _explicit_pdf_timestamp(original)
            if instant is None or instant != _explicit_pdf_timestamp(echoed):
                return False
    return before == after


def _plain_text(annot: Dictionary) -> str:
    return str(annot.get("/Contents", "")).replace("\r\n", "\n").replace("\r", "\n")


_XML_DECLARATION = re.compile(
    rb"""
    <\?xml [\t\r\n ]+ version [\t\r\n ]* = [\t\r\n ]* (["']) 1\.0 \1
    (?: [\t\r\n ]+ encoding [\t\r\n ]* = [\t\r\n ]* (["']) [A-Za-z][A-Za-z0-9._-]* \2 )?
    (?: [\t\r\n ]+ standalone [\t\r\n ]* = [\t\r\n ]* (["']) (?:yes|no) \3 )?
    [\t\r\n ]* \?>
    """,
    re.VERBOSE,
)


def _parse_rich_text(value: pikepdf.String) -> etree._Element:
    xml = str(value).encode("utf-8")
    if len(xml) > MAX_XFDF_BYTES:
        raise XfdfRefusal("TOO_LARGE", "Rich text exceeds 16 MiB limit.")
    xml_space = b" \t\r\n"
    prolog = xml.lstrip(xml_space).removeprefix(b"\xef\xbb\xbf").lstrip(xml_space)
    declaration = _XML_DECLARATION.match(prolog)
    if declaration is not None:
        # The PDF string was decoded to Unicode and re-encoded as UTF-8.
        # Its original XML serialization metadata no longer applies.
        xml = prolog[declaration.end():].strip(xml_space)
    root = _safe_parse_xml(b"<xfdf>" + xml + b"</xfdf>")
    if declaration is not None and (len(root) != 1 or root.text or root[0].tail):
        raise XfdfRefusal("MALFORMED_XML", "Rich text with an XML declaration must contain one document element.")
    return root


def _same_rich_text(existing: Any, incoming: Any) -> bool:
    if existing == incoming:
        return True
    if not isinstance(existing, pikepdf.String) or not isinstance(incoming, pikepdf.String):
        return False
    # Compare XML fragments through the same bounded offline parser as XFDF.
    # Expanded names and attribute maps ignore prefix and attribute ordering.
    # Text, tails, all attribute values (including styles), and nesting matter.
    try:
        before = _parse_rich_text(existing)
        after = _parse_rich_text(incoming)
    except XfdfRefusal:
        return False
    for left, right in zip_longest(before.iter(), after.iter()):
        if left is None or right is None or not isinstance(left.tag, str) or not isinstance(right.tag, str):
            return False
        if (left.tag != right.tag or dict(left.attrib) != dict(right.attrib)
                or left.text != right.text or left.tail != right.tail or len(left) != len(right)):
            return False
    return True


def _same_payload(existing: Dictionary, incoming: Dictionary, *, has_explicit_contents: bool) -> bool:
    if (existing.get("/Subtype") != incoming.get("/Subtype")
            or not _same_annotation_attributes(existing, incoming)):
        return False
    if existing.get("/Subtype") == Name("/Ink"):
        if _extract_ink_strokes(existing) != _extract_ink_strokes(incoming):
            return False
    if "/RC" in incoming:
        if not _same_rich_text(existing.get("/RC"), incoming.get("/RC")):
            return False
        # An equivalent rich-only echo carries no explicit plain-text edit.
        # Its synthesized fallback can lose formatting such as blank lines.
        if not has_explicit_contents:
            return True
    return _plain_text(existing) == _plain_text(incoming)


def _annot_color_hex(annot: Dictionary) -> str | None:
    c = annot.get("/C")
    if not isinstance(c, Array) or len(c) != 3:
        return None
    rgb = [max(0, min(255, round(float(v) * 255))) for v in c]
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _hex_to_color_array(raw: str | None) -> Array | None:
    if not raw or not raw.startswith("#") or len(raw) != 7:
        return None
    try:
        r = int(raw[1:3], 16) / 255.0
        g = int(raw[3:5], 16) / 255.0
        b = int(raw[5:7], 16) / 255.0
        return Array([round(r, 4), round(g, 4), round(b, 4)])
    except ValueError:
        return None


def _publish_new_file(output: str, data: bytes) -> str:
    destination = Path(output).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(destination):
        raise FileExistsError("Choose a new filename. The destination already exists.")
    fd, temporary = tempfile.mkstemp(prefix=".ledgerpdf-xfdf-", dir=destination.parent)
    published = False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_exclusively(temporary, destination)
        published = True
    except FileExistsError:
        raise FileExistsError("Choose a new filename. The destination already exists.") from None
    finally:
        try:
            Path(temporary).unlink(missing_ok=True)
        except OSError:
            if not published:
                raise
            warnings.warn("XFDF saved. A temporary working file could not be removed.", RuntimeWarning)
    if os.name != "nt":
        try:
            directory = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            pass
    return str(destination)


def _richtext_to_plain(node: etree._Element) -> str:
    parts: list[str] = []

    def _walk(el: etree._Element) -> None:
        local = etree.QName(el.tag).localname.lower() if isinstance(el.tag, str) else ""
        if local == "br":
            parts.append("\n")
        if el.text:
            parts.append(el.text)
        for sub in el:
            _walk(sub)
            if sub.tail:
                parts.append(sub.tail)
        if local == "p":
            parts.append("\n")

    _walk(node)
    text = "".join(parts)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _reply_descendants(
    omitted: set[AnnotationIdentity],
    parent_by_child: dict[AnnotationIdentity, AnnotationIdentity],
) -> set[AnnotationIdentity]:
    if not omitted:
        return set()
    children_by_parent: dict[AnnotationIdentity, list[AnnotationIdentity]] = defaultdict(list)
    for child, parent in parent_by_child.items():
        children_by_parent[parent].append(child)
    pending = list(omitted)
    skipped: set[AnnotationIdentity] = set()
    while pending:
        for child in children_by_parent.get(pending.pop(), ()):
            if child not in skipped:
                skipped.add(child)
                pending.append(child)
    return skipped


def _parent_identity(
    el: etree._Element, named_pages: dict[str, set[int]],
) -> AnnotationIdentity | None:
    name = el.get("inreplyto")
    if not name:
        return None
    pages = named_pages.get(name, set())
    qualifier = el.get(PARENT_PAGE)
    if qualifier is None:
        return (next(iter(pages)), name) if len(pages) == 1 else None
    try:
        page = int(qualifier)
    except ValueError:
        return None
    return (page, name) if page in pages else None


def export_xfdf(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    output_xfdf = command.get("output_path")
    if not isinstance(path, str) or not path:
        raise XfdfRefusal("INVALID_PATH", "Provide a source PDF path.")
    if output_xfdf is not None:
        if not isinstance(output_xfdf, str) or not output_xfdf:
            raise XfdfRefusal("INVALID_OUTPUT", "Provide a valid output XFDF path.")
        if Path(path).resolve() == Path(output_xfdf).resolve():
            raise XfdfRefusal("OVERWRITE_REFUSED", "XFDF export must write to a separate file and cannot overwrite the source PDF.")
    try:
        data, digest = read_pdf_snapshot(path, operation="XFDF export")
    except (OSError, ValueError):
        raise XfdfRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise XfdfRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before exporting XFDF.")

    nsmap = {None: XFDF_NS}
    root = etree.Element(f"{{{XFDF_NS}}}xfdf", nsmap=nsmap)
    root.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    etree.SubElement(root, f"{{{XFDF_NS}}}f", href=_validate_xml_string(Path(path).name, "filename"))
    annots_el = etree.SubElement(root, f"{{{XFDF_NS}}}annots")

    exported = 0
    unsupported: list[dict[str, Any]] = []
    warnings_out: list[dict[str, Any]] = []
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise XfdfRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        _check_shared_annots_arrays(pdf)
        entries = [
            (p_idx, slot, annot, _name(annot) or _stable_nm(digest, p_idx, slot, annot.objgen))
            for p_idx, slot, annot in _annotations(pdf)
        ]
        by_object: dict[tuple[int, int], list[tuple[int, str]]] = defaultdict(list)
        name_counts = Counter(nm for _, _, _, nm in entries)
        page_name_counts = Counter((p_idx, nm) for p_idx, _, _, nm in entries)
        for p_idx, _, annot, nm in entries:
            if annot.objgen != (0, 0):
                by_object[annot.objgen].append((p_idx, nm))

        omitted: set[AnnotationIdentity] = set()
        invalid_geometry: set[AnnotationIdentity] = set()
        parent_by_child: dict[AnnotationIdentity, AnnotationIdentity] = {}
        for p_idx, _, annot, nm in entries:
            subtype = str(annot.get("/Subtype", ""))
            if subtype not in SUBTYPE_TO_TAG:
                omitted.add((p_idx, nm))
                continue
            if subtype == "/Line" and _extract_line_endpoints(annot) is None:
                invalid_geometry.add((p_idx, nm))
                omitted.add((p_idx, nm))
                continue
            if subtype == "/Ink" and _extract_ink_strokes(annot) is None:
                invalid_geometry.add((p_idx, nm))
                omitted.add((p_idx, nm))
                continue
            if page_name_counts[p_idx, nm] != 1:
                raise XfdfRefusal("IDENTITY_CONFLICT", f"Annotation '{nm}' is repeated on page {p_idx + 1}.")
            if len(by_object.get(annot.objgen, [])) > 1:
                raise XfdfRefusal("IDENTITY_CONFLICT", f"Annotation '{nm}' has multiple PDF placements.")
            if "/IRT" in annot:
                target = annot.get("/IRT")
                locations = by_object.get(target.objgen, []) if isinstance(target, Dictionary) else []
                if len(locations) != 1:
                    raise XfdfRefusal("UNRESOLVED_REPLY", f"Reply '{nm}' does not have a unique parent annotation.")
                parent_page, parent_name = locations[0]
                if page_name_counts[parent_page, parent_name] != 1:
                    raise XfdfRefusal("UNRESOLVED_REPLY", f"Reply '{nm}' has an ambiguous parent name on its parent page.")
                parent_by_child[p_idx, nm] = (parent_page, parent_name)

        skipped_replies = _reply_descendants(omitted, parent_by_child)
        for p_idx, slot, annot, nm in entries:
            subtype = str(annot.get("/Subtype", ""))
            if subtype in ("/Popup", "/Link", "/Widget"):
                continue
            tag = SUBTYPE_TO_TAG.get(subtype)
            if tag is None or (p_idx, nm) in invalid_geometry or (p_idx, nm) in skipped_replies:
                diagnostic = {"pageIndex": p_idx, "slot": slot, "subtype": subtype, "name": nm}
                if (p_idx, nm) in invalid_geometry:
                    diagnostic["reason"] = "invalid-geometry"
                elif tag is not None:
                    diagnostic["reason"] = UNSUPPORTED_REPLY_PARENT
                unsupported.append(diagnostic)
                continue
            attrs = {"page": str(p_idx), "name": nm, **_annotation_attributes(annot)}
            parent = parent_by_child.get((p_idx, nm))
            use_lpdf_ns = False
            if parent is not None:
                parent_page, parent_name = parent
                attrs["inreplyto"] = parent_name
                attrs["replyType"] = "group" if annot.get("/RT") == Name("/Group") else "reply"
                if name_counts[parent_name] > 1:
                    attrs[PARENT_PAGE] = str(parent_page)
                    use_lpdf_ns = True

            imported_review, imported_by = _read_imported_review_marker(annot)
            if imported_review and imported_by is not None:
                attrs[IMPORTED_REVIEW_ATTR] = "true"
                attrs[IMPORTED_BY_ATTR] = imported_by
                use_lpdf_ns = True

            for attr_key, attr_val in attrs.items():
                _validate_xml_string(str(attr_val), f"attribute '{attr_key}'")

            el = etree.SubElement(
                annots_el, f"{{{XFDF_NS}}}{tag}", nsmap={"lpdf": IDENTITY_NS} if use_lpdf_ns else None, **attrs
            )
            if subtype == "/Line":
                uncarried = _uncarried_pdf_line_styles(annot)
                if uncarried:
                    warnings_out.append({
                        "pageIndex": p_idx,
                        "slot": slot,
                        "name": nm,
                        "subtype": subtype,
                        "reason": "unsupported-line-style",
                        "unsupportedStyles": uncarried,
                    })
            _, invalid_opacity = _extract_opacity(annot)
            if invalid_opacity:
                warnings_out.append({
                    "pageIndex": p_idx,
                    "slot": slot,
                    "name": nm,
                    "subtype": subtype,
                    "reason": "invalid-opacity",
                })
            if subtype == "/Ink":
                strokes = _extract_ink_strokes(annot)
                assert strokes is not None
                inklist_el = etree.SubElement(el, f"{{{XFDF_NS}}}inklist")
                for stroke in strokes:
                    g_el = etree.SubElement(inklist_el, f"{{{XFDF_NS}}}gesture")
                    pairs = [f"{stroke[i]},{stroke[i + 1]}" for i in range(0, len(stroke), 2)]
                    g_el.text = ";".join(pairs)
            if "/Contents" in annot:
                contents_text = _validate_xml_string(str(annot["/Contents"]), "contents")
                c_el = etree.SubElement(el, f"{{{XFDF_NS}}}contents")
                c_el.text = contents_text
            exported += 1

    xml_bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
    published_out: str | None = None
    if output_xfdf:
        try:
            published_out = _publish_new_file(output_xfdf, xml_bytes)
        except FileExistsError:
            raise XfdfRefusal("OUTPUT_EXISTS", "Choose a new output XFDF filename.") from None
        except (OSError, ValueError):
            raise XfdfRefusal("WRITE_FAILED", "Could not save XFDF export.") from None

    return {
        "source_sha256": digest,
        "exportedCount": exported,
        "unsupportedCount": len(unsupported),
        "unsupported": unsupported,
        "warningCount": len(warnings_out),
        "warnings": warnings_out,
        "xfdfSha256": sha256(xml_bytes).hexdigest(),
        "output_path": published_out,
        "xfdfXml": xml_bytes.decode("utf-8") if not output_xfdf else None,
    }


def import_xfdf(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    xfdf_path = command.get("xfdf_path")
    xfdf_xml = command.get("xfdf_xml")
    output_path = command.get("output_path")
    strict = bool(command.get("strict", True))
    raw_actor = command.get("actor_kind", "human")
    if raw_actor in ("human", "person"):
        imported_by = "person"
    elif raw_actor == "agent":
        imported_by = "agent"
    else:
        raise XfdfRefusal("INVALID_ACTOR", "actor_kind must be 'human', 'person', or 'agent'.")

    if not isinstance(path, str) or not path:
        raise XfdfRefusal("INVALID_PATH", "Provide a source PDF path.")
    if not isinstance(output_path, str) or not output_path:
        raise XfdfRefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
    if Path(path).resolve() == Path(output_path).resolve():
        raise XfdfRefusal("OVERWRITE_REFUSED", "XFDF import must write to a separate copy.")

    if isinstance(xfdf_path, str) and xfdf_path:
        xml_bytes = Path(xfdf_path).read_bytes()
    elif isinstance(xfdf_xml, str) and xfdf_xml:
        xml_bytes = xfdf_xml.encode("utf-8")
    else:
        raise XfdfRefusal("INVALID_XFDF", "Provide xfdf_path or xfdf_xml.")

    root = _safe_parse_xml(xml_bytes)
    annots_node = None
    for child in root:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname == "annots":
            annots_node = child
            break
    if annots_node is None:
        raise XfdfRefusal("MISSING_ANNOTS", "XFDF contains no <annots> element.")

    try:
        data, digest = read_pdf_snapshot(path, operation="XFDF import")
    except (OSError, ValueError):
        raise XfdfRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise XfdfRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before importing XFDF.")

    imported = 0
    skipped_duplicates = 0
    unsupported: list[dict[str, Any]] = []
    warnings_out: list[dict[str, Any]] = []
    imported_review_decisions: list[dict[str, Any]] = []
    pending_irt: list[tuple[Dictionary, etree._Element, bool, AnnotationIdentity | None]] = []

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        if pdf.is_encrypted:
            raise XfdfRefusal("ENCRYPTED_PDF", "Encrypted PDFs are refused.")
        if _is_signed(pdf):
            raise XfdfRefusal("SIGNED_PDF", "Signed PDFs cannot be modified with XFDF imports.")
        _check_shared_annots_arrays(pdf)
        shared_annots_pages = _shared_annots_page_indices(pdf)

        # PDF permits a name to recur on another page.
        initial_entries = list(_annotations(pdf))
        by_name: dict[str, dict[int, list[Dictionary]]] = defaultdict(dict)
        existing_placements: Counter[tuple[int, int]] = Counter()
        for p_idx, slot, annot in initial_entries:
            nm = _name(annot) or _stable_nm(digest, p_idx, slot, annot.objgen)
            by_name[nm].setdefault(p_idx, []).append(annot)
            if annot.objgen != (0, 0):
                existing_placements[annot.objgen] += 1
        # Index incoming identities, including skipped tags, so a reply
        # cannot fall back to a different parent with the same name.
        named_pages = {nm: set(pages) for nm, pages in by_name.items()}
        unsupported_identities: Counter[AnnotationIdentity] = Counter()
        echoed_stamps: set[AnnotationIdentity] = set()
        unplaced_unsupported_names: set[str] = set()
        entries: dict[AnnotationIdentity, tuple[etree._Element, str]] = {}
        page_count = len(pdf.pages)
        for el in annots_node:
            if not isinstance(el.tag, str):
                continue
            tag = etree.QName(el.tag).localname.lower()
            subtype = TAG_TO_SUBTYPE.get(tag)
            page_raw = el.get("page")
            try:
                page_idx = int(page_raw) if page_raw is not None else -1
            except ValueError:
                page_idx = -1
            nm = el.get("name") or ""
            if subtype is None:
                unsupported.append({"tag": tag, "name": nm, "page": page_raw or ""})
                if nm.strip():
                    if 0 <= page_idx < page_count:
                        unsupported_identities[page_idx, nm] += 1
                        named_pages.setdefault(nm, set()).add(page_idx)
                        if tag == "stamp":
                            echoed_stamps.add((page_idx, nm))
                    else:
                        unplaced_unsupported_names.add(nm)
                continue
            if not 0 <= page_idx < page_count:
                raise XfdfRefusal("INVALID_PAGE", f"Annotation '{nm}' references invalid page '{page_raw}'.")
            if not nm.strip():
                nm = f"lpdf-xfdf-{uuid4().hex[:20]}"
            identity = (page_idx, nm)
            candidates = by_name.get(nm, {}).get(page_idx, [])
            if identity in entries or len(candidates) > 1:
                raise XfdfRefusal("IDENTITY_CONFLICT", f"Annotation '{nm}' is repeated on page {page_idx + 1}.")
            entries[identity] = (el, subtype)
            named_pages.setdefault(nm, set()).add(page_idx)

        omitted = set(unsupported_identities)
        parent_by_child: dict[AnnotationIdentity, AnnotationIdentity] = {}
        for identity, (el, _) in entries.items():
            # A missing page on an unsupported tag makes an unqualified
            # reference ambiguous even if the destination has one match.
            if el.get(PARENT_PAGE) is None and el.get("inreplyto") in unplaced_unsupported_names:
                continue
            parent = _parent_identity(el, named_pages)
            if parent is None or parent == identity or unsupported_identities[parent] > 1 or (
                parent in unsupported_identities and parent in entries
            ):
                continue
            parent_page, parent_name = parent
            candidates = by_name.get(parent_name, {}).get(parent_page, [])
            if len(candidates) > 1 or (candidates and (
                candidates[0].objgen == (0, 0) or existing_placements[candidates[0].objgen] > 1
            )):
                continue
            # An echoed stamp still contributes an unsupported diagnostic.
            # Its uniquely identified native stamp can anchor replies in the copy.
            if (parent in echoed_stamps and candidates
                    and candidates[0].get("/Subtype") == Name("/Stamp")
                    and _name(candidates[0]) == parent_name):
                omitted.discard(parent)
            parent_by_child[identity] = parent

        skipped_replies = _reply_descendants(omitted, parent_by_child) if not strict else set()
        for identity, (el, subtype) in entries.items():
            page_idx, nm = identity
            candidates = by_name.get(nm, {}).get(page_idx, [])
            replay = bool(candidates)
            omitted_reply = identity in skipped_replies
            if omitted_reply:
                unsupported.append({
                    "tag": SUBTYPE_TO_TAG[subtype], "name": el.get("name", ""),
                    "page": el.get("page", ""), "reason": UNSUPPORTED_REPLY_PARENT,
                })
                if not replay:
                    continue

            rect_nums = _parse_nums(el.get("rect"))
            if rect_nums is None or len(rect_nums) != 4:
                raise XfdfRefusal("INVALID_RECT", f"Annotation '{nm}' is missing a valid 4-number rect attribute.")

            page = pdf.pages[page_idx]
            annot = Dictionary(
                Type=Name("/Annot"),
                Subtype=Name(subtype),
                Rect=rect_nums,
                P=page.obj,
                NM=nm,
            )
            if el.get("title"):
                annot[Name("/T")] = el.get("title")
            if el.get("date"):
                annot[Name("/M")] = el.get("date")
            if el.get("creationdate"):
                annot[Name("/CreationDate")] = el.get("creationdate")
            if el.get("subject"):
                annot[Name("/Subj")] = el.get("subject")
            flags = el.get("flags")
            if flags is not None:
                annot[Name("/F")] = _parse_flag_bits(flags)
            col = _hex_to_color_array(el.get("color"))
            if col is not None:
                annot[Name("/C")] = col
            coords = _parse_nums(el.get("coords"))
            if coords is not None and len(coords) >= 8 and len(coords) % 8 == 0:
                annot[Name("/QuadPoints")] = coords
            if subtype == "/Line":
                annot[Name("/L")] = _parse_line_endpoints(el, nm)
                raw_head = el.get("head")
                raw_tail = el.get("tail")
                if raw_head is not None or raw_tail is not None:
                    h = raw_head if raw_head is not None else "None"
                    t = raw_tail if raw_tail is not None else "None"
                    if h not in VALID_LINE_ENDINGS or t not in VALID_LINE_ENDINGS:
                        raise XfdfRefusal("INVALID_GEOMETRY", f"Line annotation '{nm}' has invalid head/tail ending.")
                    annot[Name("/LE")] = Array([Name(f"/{h}"), Name(f"/{t}")])
                uncarried_attrs = [a for a in _UNCARRIED_LINE_XFDF_ATTRS if el.get(a) is not None]
                if uncarried_attrs:
                    warnings_out.append({
                        "pageIndex": page_idx,
                        "name": nm,
                        "tag": "line",
                        "reason": "unsupported-line-style",
                        "unsupportedStyles": uncarried_attrs,
                    })
            elif subtype == "/Ink":
                annot[Name("/InkList")] = _parse_ink_gestures(el, nm)
            if subtype in _BORDER_WIDTH_SUBTYPES:
                raw_width = el.get("width")
                if raw_width is not None:
                    w_arr = _parse_nums(raw_width)
                    if w_arr is None or len(w_arr) != 1 or float(w_arr[0]) < 0 or float(w_arr[0]) > 1000:
                        raise XfdfRefusal("INVALID_GEOMETRY", f"Annotation '{nm}' has invalid width attribute.")
                    annot[Name("/BS")] = Dictionary(W=w_arr[0])
            raw_opacity = el.get("opacity")
            if raw_opacity is not None:
                op_arr = _parse_nums(raw_opacity)
                if op_arr is None or len(op_arr) != 1 or float(op_arr[0]) < 0 or float(op_arr[0]) > 1:
                    raise XfdfRefusal("INVALID_GEOMETRY", f"Annotation '{nm}' has invalid opacity attribute.")
                annot[Name("/CA")] = op_arr[0]
            if el.get("statemodel"):
                annot[Name("/StateModel")] = el.get("statemodel")
            if el.get("state"):
                annot[Name("/State")] = el.get("state")
            # Extract contents (plain text or contents-richtext fallback, preserving /RC)
            plain_contents: str | None = None
            rich_plain: str | None = None
            rich_xml: str | None = None
            for child in el:
                if not isinstance(child.tag, str):
                    continue
                clocal = etree.QName(child.tag).localname.lower()
                if clocal == "contents":
                    plain_contents = "".join(child.itertext())
                elif clocal == "contents-richtext":
                    rich_plain = _richtext_to_plain(child)
                    inner_parts: list[str] = []
                    if child.text and child.text.strip():
                        inner_parts.append(child.text)
                    for sub in child:
                        inner_parts.append(etree.tostring(sub, encoding="unicode"))
                    rich_xml = "".join(inner_parts).strip()
            if plain_contents is not None:
                annot[Name("/Contents")] = plain_contents
            elif rich_plain is not None:
                annot[Name("/Contents")] = rich_plain
            if rich_xml:
                annot[Name("/RC")] = rich_xml
            if replay:
                current = candidates[0]
                if existing_placements[current.objgen] > 1:
                    raise XfdfRefusal("IDENTITY_CONFLICT", f"Annotation '{nm}' has multiple PDF placements.")
                if not _same_payload(current, annot, has_explicit_contents=plain_contents is not None):
                    raise XfdfRefusal("IDENTITY_CONFLICT", f"Annotation '{nm}' on page {page_idx + 1} has changed content or properties.")
                if omitted_reply:
                    pending_irt.append((current, el, replay, parent_by_child[identity]))
                    continue
                if not _name(current):
                    # Keep the exported name on this separate copy, so the
                    # next import can find it even though its PDF digest changed.
                    current[Name("/NM")] = nm
                skipped_duplicates += 1
            else:
                if page_idx in shared_annots_pages:
                    raise XfdfRefusal(
                        "IDENTITY_CONFLICT",
                        f"Cannot add comment '{nm}' to page {page_idx + 1} because its /Annots array is shared with another page.",
                    )
                if el.get("statemodel") == "Review" and (el.get("state") or "").strip():
                    # Durable non-forgeable provenance: always derived from caller actor_kind,
                    # never from incoming XFDF attributes.
                    annot[IMPORTED_REVIEW_KEY] = Dictionary(
                        Origin=Name("/XFDF"),
                        ImportedBy=Name("/Person" if imported_by == "person" else "/Agent"),
                    )
                    imported_review_decisions.append({
                        "pageIndex": page_idx,
                        "name": nm,
                        "state": el.get("state", ""),
                        "author": el.get("title", ""),
                        "date": el.get("date", ""),
                        "origin": "imported",
                        "imported": True,
                        "importedBy": imported_by,
                    })
                current = pdf.make_indirect(annot)
                if not isinstance(page.obj.get("/Annots"), Array):
                    page.obj[Name("/Annots")] = Array([])
                page.obj["/Annots"].append(current)
                by_name[nm][page_idx] = [current]
                imported += 1
            if el.get("inreplyto") is not None or el.get(PARENT_PAGE) is not None or "/IRT" in current:
                pending_irt.append((current, el, replay, parent_by_child.get(identity)))

        if strict and unsupported:
            tags = ", ".join(sorted({u["tag"] for u in unsupported}))
            raise XfdfRefusal("UNSUPPORTED_ANNOTATION", f"Unsupported XFDF annotation type(s): {tags}")

        # Attach replies only after all retained annotations exist.
        for child_annot, el, replay, parent in pending_irt:
            candidates = []
            if parent is not None:
                parent_page, parent_name = parent
                candidates = by_name.get(parent_name, {}).get(parent_page, [])
            if (len(candidates) != 1 or candidates[0].objgen in ((0, 0), child_annot.objgen)
                    or existing_placements[candidates[0].objgen] > 1):
                raise XfdfRefusal("UNRESOLVED_REPLY", f"Reply '{_name(child_annot)}' does not identify a unique parent annotation.")
            parent_obj = candidates[0]
            reply_type = Name("/Group") if el.get("replyType") == "group" else Name("/R")
            if replay:
                target = child_annot.get("/IRT")
                if (not isinstance(target, Dictionary) or target.objgen != parent_obj.objgen
                        or child_annot.get("/RT", Name("/R")) != reply_type):
                    raise XfdfRefusal("IDENTITY_CONFLICT", f"Reply '{_name(child_annot)}' has a different parent or reply type.")
            else:
                child_annot[Name("/IRT")] = parent_obj
                child_annot[Name("/RT")] = reply_type

        # Preserve original XFDF identity for untouched unnamed supported siblings
        # so subsequent reimports do not duplicate them after the PDF digest changes.
        planned_siblings = _plan_unnamed_supported_identities(
            pdf,
            digest,
            initial_entries=initial_entries,
        )
        for annot, _, synthesized_nm in planned_siblings:
            annot[Name("/NM")] = synthesized_nm

        buf = BytesIO()
        pdf.save(buf, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        candidate = buf.getvalue()

    def _recheck() -> None:
        _, cur = read_pdf_snapshot(path, operation="XFDF import recheck")
        if cur != digest:
            raise XfdfRefusal("SOURCE_CHANGED", "Source PDF changed during XFDF import.")

    try:
        published = publish_new_pdf(output_path, candidate, before_publish=_recheck)
    except FileExistsError:
        raise XfdfRefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
    except (OSError, ValueError):
        raise XfdfRefusal("WRITE_FAILED", "Could not save XFDF-imported PDF copy.") from None

    return {
        "source_sha256": digest,
        "output_path": published,
        "output_sha256": sha256(candidate).hexdigest(),
        "importedCount": imported,
        "skippedDuplicatesCount": skipped_duplicates,
        "unsupportedCount": len(unsupported),
        "unsupported": unsupported,
        "warningCount": len(warnings_out),
        "warnings": warnings_out,
        "importedBy": imported_by,
        "importedReviewDecisionsCount": len(imported_review_decisions),
        "importedReviewDecisions": imported_review_decisions,
    }
