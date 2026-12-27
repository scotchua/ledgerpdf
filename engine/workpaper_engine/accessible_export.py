"""Accessible tagged binder export (A11Y-02) — PDF/UA-1 (ISO 14289-1:2014) structural tagging.

Design guarantees:
- Refuses BEFORE writing when source fonts are unembedded (ISO 14289-1 §7.21.4.1),
  lack Unicode mappings (§7.21.7), contain untaggable non-text painting operators
  (paths/images/Form XObjects/shadings), contain untagged annotations (§7.18),
  have invalid heading hierarchies (§7.4.2), or have heading/table metadata that
  cannot be mapped to real page text runs.
- Keeps source painting intact. Only text proven wholly outside the effective clip is
  marked `/Artifact` and omitted from the logical structure. Never substitutes
  placeholder `/ActualText` or applies a blanket single-tag wrapper. Text whose ink cannot
  be bounded is refused unless its possible extent is clear of every page edge.
- Parses actual page content streams, decodes text runs in visual reading order
  (accounting for `/CropBox` and `/Rotate`, and for each page's printed reading direction taken from
  the text and graphics matrices: upright, 90/270 degrees sideways or upside down; mixed, skewed or
  mirrored axes are refused, never guessed), wraps actual content operators with
  unique per-page `/MCID` marked-content sequences (`BDC`/`EMC`), and links them
  bidirectionally to `/StructTreeRoot` (`/Document` -> `/Sect` -> `/H1`..`/H6`,
  `/P`, `/Table` -> `/Caption`, `/TR`, `/TH` with `/Scope`, `/TD`) and `/ParentTree`.
- Emits `/MarkInfo << /Marked true >>`, `/Lang`, `/ViewerPreferences << /DisplayDocTitle true >>`,
  `/Tabs /S`, `/StructParents`, and synchronized `/Info` + XMP `pdfuaid:part=1`.
- Ordinary native sticky notes (visible standard `/Text` annotations with a meaningful `/Contents`
  body, optionally with their standard reciprocal `/Popup`) stay real annotations. Each note is
  associated exactly once under a single `/Annot` structure element through `/OBJR` (with `/Pg`),
  gets a unique `/StructParent`, and is mapped by a ParentTree entry that is a dictionary
  reference, separate from the per-page MCID arrays. A note with a reciprocal `/Popup` keeps both
  objects: the same element's `/K` holds the note `/OBJR` then the popup `/OBJR`, the popup gets
  its own unique `/StructParent` and ParentTree entry to that element, and the element's `/Alt`
  is the note's exact `/Contents` (ISO 14289-1 clause 7.18.1). The annotation, its appearance,
  body, author, `/NM`, flags and `/Rect` are never rewritten, flattened or hidden. Actions,
  replies, rich text, hidden or shared notes, unusable `/AP /N` appearances, private payloads,
  stale `/StructParent` entries and any other annotation subtype are refused before output.
  A note must overlap the visible crop box with strictly positive area (edge contact alone is
  invisible). The same note and popup safety checks run on an already tagged file (preserve path
  and reopen audit), where only the required `/StructParent` is additionally permitted; non-note
  annotations are not judged by them. A note's structure element may use a custom role only when
  `/RoleMap` resolves it, through name-valued acyclic entries, to the standard `/Annot` type.
- Structural validation never claims full PDF/UA-1 compliance without an
  independent `veraPDF --flavour ua1 --format json` pass (`verifiedCompliant` is
  `False` whenever veraPDF is `NOT_RUN` or fails).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import struct
from typing import Any
import zlib
from xml.sax.saxutils import escape

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream

from .geometry import PageGeom, user_to_visual
from .native_editor.fonts import MAX_FONT_BYTES, TrueTypeFace, _simple_outline, _TrueTypeInk
from .pdfa_export import run_verapdf

PROFILE = "PDF/UA-1"
STANDARD = "ISO 14289-1:2014"

_INLINE_IMAGE_CLS = getattr(pikepdf, "ContentStreamInlineImage", ())
_TEXT_SHOW_OPS = frozenset({"Tj", "TJ", "'", '"'})
_PATH_PAINT_OPS = frozenset({"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"})
_OTHER_PAINT_OPS = frozenset({"Do", "sh"})
_MARKED_CONTENT_OPS = frozenset({"BMC", "BDC", "EMC", "MP", "DP"})
# Required numeric operands for operators whose malformed geometry defeats a crop proof.
_CROP_STATE_NUMBERS = {
    "cm": (6, 0), "Tm": (6, 0), "Td": (2, 0), "TD": (2, 0),
    "Tf": (2, 1), "Tc": (1, 0), "Tw": (1, 0), "Tz": (1, 0),
    "Ts": (1, 0), "Tr": (1, 0), "TL": (1, 0), '"': (3, 0),
    "BT": (0, 0), "ET": (0, 0), "q": (0, 0), "Q": (0, 0),
    "T*": (0, 0), "Tj": (1, 1), "'": (1, 1),
}
# Operators that set the text position outright, discarding any earlier advance.
_TEXT_POSITION_OPS = frozenset({"BT", "Tm", "Td", "TD", "T*", "'", '"'})
_STANDARD_PDF17_STRUCT_TYPES = frozenset({
    "Document", "Part", "Art", "Sect", "Div", "BlockQuote", "Caption", "TOC",
    "TOCI", "Index", "NonStruct", "Private",
    "P", "H", "H1", "H2", "H3", "H4", "H5", "H6",
    "L", "LI", "Lbl", "LBody",
    "Table", "TR", "TH", "TD", "THead", "TBody", "TFoot",
    "Span", "Quote", "Note", "Reference", "BibEntry", "Code", "Link", "Annot",
    "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP",
    "Figure", "Formula", "Form",
})

# Common Adobe Glyph List entries for /Differences decoding on simple fonts.
_AGL_BASIC: dict[str, str] = {
    "space": " ", "exclam": "!", "quotedbl": '"', "numbersign": "#", "dollar": "$",
    "percent": "%", "ampersand": "&", "quotesingle": "'", "parenleft": "(",
    "parenright": ")", "asterisk": "*", "plus": "+", "comma": ",", "hyphen": "-",
    "minus": "-", "period": ".", "slash": "/", "zero": "0", "one": "1", "two": "2",
    "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
    "nine": "9", "colon": ":", "semicolon": ";", "less": "<", "equal": "=",
    "greater": ">", "question": "?", "at": "@", "bracketleft": "[", "backslash": "\\",
    "bracketright": "]", "asciicircum": "^", "underscore": "_", "grave": "`",
    "braceleft": "{", "bar": "|", "braceright": "}", "asciitilde": "~",
    "endash": "\u2013", "emdash": "\u2014", "quoteleft": "\u2018", "quoteright": "\u2019",
    "quotedblleft": "\u201c", "quotedblright": "\u201d", "bullet": "\u2022",
    "ellipsis": "\u2026", "Euro": "\u20ac", "sterling": "\u00a3", "yen": "\u00a5",
    "section": "\u00a7", "copyright": "\u00a9", "registered": "\u00ae",
    "trademark": "\u2122", "degree": "\u00b0", "plusminus": "\u00b1",
    "multiply": "\u00d7", "divide": "\u00f7", "nbspace": "\u00a0",
}


class AccessibleExportRefusal(ValueError):
    """Actionable pre-write refusal when a PDF cannot be safely tagged for PDF/UA-1."""

    def __init__(self, code: str, message: str):
        super().__init__(f"PDFUA_{code}: {message}")
        self.code = code


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _norm_text(text: str) -> str:
    return " ".join(text.split()).casefold()


def _inherited(node: Any, key: str) -> Any:
    current = node
    seen: set[tuple[int, int]] = set()
    while isinstance(current, Dictionary):
        if current.objgen != (0, 0):
            if current.objgen in seen:
                return None
            seen.add(current.objgen)
        if key in current:
            return current[key]
        current = current.get("/Parent")
    return None


def _safe_page_geom(page_obj: Any, page_num: int) -> PageGeom:
    # A CropBox can trim the physical sheet, but never enlarge it. Use the
    # same page-space intersection for path clips, reading axes and notes.
    raw_media = _inherited(page_obj, "/MediaBox")
    raw_crop = _inherited(page_obj, "/CropBox")
    if raw_crop is None:
        raw_crop = raw_media
    for box in (raw_media, raw_crop):
        if (not isinstance(box, Array) or len(box) != 4
                or any(_finite_number(v) is None for v in box)):
            raise AccessibleExportRefusal(
                "INVALID_PAGE_BOX",
                f"Page {page_num} has an unreadable MediaBox or CropBox. Repair the page bounds before exporting.",
            )
    media = tuple(map(float, raw_media))
    declared = tuple(map(float, raw_crop))
    crop = (max(media[0], declared[0]), max(media[1], declared[1]),
            min(media[2], declared[2]), min(media[3], declared[3]))
    if crop[0] >= crop[2] or crop[1] >= crop[3]:
        raise AccessibleExportRefusal(
            "INVALID_PAGE_BOX",
            f"Page {page_num} has no visible area shared by its MediaBox and CropBox. "
            "Correct the page bounds before exporting.",
        )
    raw_rot = _inherited(page_obj, "/Rotate")
    rotate = int(raw_rot) % 360 if _is_int(raw_rot) else 0
    if rotate not in (0, 90, 180, 270):
        rotate = 0
    return PageGeom(crop=crop, rotate=rotate)


def _stream_non_empty(obj: Any) -> bool:
    if not isinstance(obj, Stream):
        return False
    try:
        return len(bytes(obj.read_raw_bytes())) > 0
    except (pikepdf.PdfError, ValueError, RuntimeError):
        return False


def _inspect_font_for_pdfua(resource_name: str, font: Any, page_num: int) -> dict[str, Any]:
    if not isinstance(font, Dictionary):
        return {
            "resource": resource_name,
            "baseFont": "unknown",
            "subtype": "unknown",
            "pageNumber": page_num,
            "embedded": False,
            "hasToUnicode": False,
            "hasUnicodeMap": False,
            "reason": "Font resource is not a dictionary.",
        }
    subtype = str(font.get("/Subtype", "")).lstrip("/") or "unknown"
    base_font = str(font.get("/BaseFont", "")).lstrip("/") or resource_name.lstrip("/")
    has_to_unicode = _stream_non_empty(font.get("/ToUnicode"))
    descriptor = font.get("/FontDescriptor")

    if subtype == "Type0":
        descendants = font.get("/DescendantFonts")
        cid_font = (
            descendants[0]
            if isinstance(descendants, Array) and len(descendants) >= 1 and isinstance(descendants[0], Dictionary)
            else None
        )
        if isinstance(cid_font, Dictionary):
            descriptor = cid_font.get("/FontDescriptor")
        embedded = isinstance(descriptor, Dictionary) and any(
            _stream_non_empty(descriptor.get(k)) for k in ("/FontFile", "/FontFile2", "/FontFile3")
        )
        enc = font.get("/Encoding")
        enc_name = str(enc).lstrip("/") if isinstance(enc, Name) else ""
        # Identity-H / Identity-V / custom CMaps require /ToUnicode for PDF/UA-1 §7.21.7.
        predefined_unicode_cmap = enc_name.startswith(("Uni", "Adobe-")) and "UCS" in enc_name
        has_unicode_map = has_to_unicode or predefined_unicode_cmap
        reason = (
            "Embedded composite font with Unicode map."
            if embedded and has_unicode_map
            else "Composite font program is not embedded."
            if not embedded
            else "Composite Type0 font lacks /ToUnicode CMap (ISO 14289-1 §7.21.7)."
        )
    elif subtype == "Type3":
        char_procs = font.get("/CharProcs")
        embedded = isinstance(char_procs, Dictionary) and len(char_procs) > 0
        has_unicode_map = has_to_unicode
        reason = (
            "Type 3 font with /ToUnicode."
            if embedded and has_unicode_map
            else "Type 3 font lacks /CharProcs."
            if not embedded
            else "Type 3 font lacks /ToUnicode CMap (ISO 14289-1 §7.21.7)."
        )
    elif subtype in ("Type1", "MMType1", "TrueType"):
        embedded = isinstance(descriptor, Dictionary) and any(
            _stream_non_empty(descriptor.get(k)) for k in ("/FontFile", "/FontFile2", "/FontFile3")
        )
        enc = font.get("/Encoding")
        has_standard_enc = enc in (
            Name("/WinAnsiEncoding"),
            Name("/MacRomanEncoding"),
            Name("/MacExpertEncoding"),
        ) or isinstance(enc, Dictionary)
        flags = int(descriptor.get("/Flags", 0) or 0) if isinstance(descriptor, Dictionary) and _is_int(descriptor.get("/Flags", 0)) else 0
        is_symbolic = bool(flags & 4)
        has_unicode_map = has_to_unicode or has_standard_enc or (subtype in ("Type1", "MMType1") and not is_symbolic)
        reason = (
            "Embedded simple font with Unicode mapping."
            if embedded and has_unicode_map
            else f"Font {base_font} is not embedded (ISO 14289-1 §7.21.4.1)."
            if not embedded
            else f"Embedded font {base_font} lacks Unicode mapping (ISO 14289-1 §7.21.7)."
        )
    else:
        embedded = False
        has_unicode_map = False
        reason = f"Unsupported font subtype {subtype}."

    return {
        "resource": resource_name,
        "baseFont": base_font,
        "subtype": subtype,
        "pageNumber": page_num,
        "embedded": embedded,
        "hasToUnicode": has_to_unicode,
        "hasUnicodeMap": has_unicode_map,
        "reason": reason,
    }


def _collect_pdf_fonts(pdf: pikepdf.Pdf) -> list[dict[str, Any]]:
    """Inspect all fonts across pages, inherited resources, nested Form XObjects, patterns, and annotation APs."""
    collected: list[dict[str, Any]] = []

    def walk_resources(
        res: Any,
        page_num: int,
        seen_res: set[tuple[int, int]],
        seen_fonts: set[tuple[int, int, str]],
        depth: int = 0,
    ) -> None:
        if not isinstance(res, Dictionary) or depth > 8:
            return
        if res.objgen != (0, 0):
            if res.objgen in seen_res:
                return
            seen_res.add(res.objgen)

        font_dict = res.get("/Font")
        if isinstance(font_dict, Dictionary):
            for k, v in font_dict.items():
                fgen = v.objgen if isinstance(v, Dictionary) else (0, 0)
                dedup_key = (page_num, fgen[0] * 1_000_000 + fgen[1], str(k))
                if dedup_key in seen_fonts:
                    continue
                seen_fonts.add(dedup_key)
                collected.append(_inspect_font_for_pdfua(str(k), v, page_num))

        xobjs = res.get("/XObject")
        if isinstance(xobjs, Dictionary):
            for _, xobj in xobjs.items():
                if isinstance(xobj, Stream) and xobj.get("/Subtype") == Name("/Form"):
                    walk_resources(xobj.get("/Resources"), page_num, seen_res, seen_fonts, depth + 1)

        patterns = res.get("/Pattern")
        if isinstance(patterns, Dictionary):
            for _, pat in patterns.items():
                if isinstance(pat, Stream) and pat.get("/PatternType") == 1:
                    walk_resources(pat.get("/Resources"), page_num, seen_res, seen_fonts, depth + 1)

    for idx, page in enumerate(pdf.pages):
        page_num = idx + 1
        seen_res: set[tuple[int, int]] = set()
        seen_fonts: set[tuple[int, int, str]] = set()
        walk_resources(_inherited(page.obj, "/Resources"), page_num, seen_res, seen_fonts, 0)
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for annot in annots:
                if not isinstance(annot, Dictionary):
                    continue
                ap = annot.get("/AP")
                if not isinstance(ap, Dictionary):
                    continue
                for ap_key in ("/N", "/R", "/D"):
                    entry = ap.get(ap_key)
                    if isinstance(entry, Stream):
                        walk_resources(entry.get("/Resources"), page_num, seen_res, seen_fonts, 1)
                    elif isinstance(entry, Dictionary):
                        for _, sub in entry.items():
                            if isinstance(sub, Stream):
                                walk_resources(sub.get("/Resources"), page_num, seen_res, seen_fonts, 1)
    return collected


def _extract_tounicode_map(font_obj: Any) -> tuple[dict[int, str], int]:
    """Parse a font's /ToUnicode CMap stream into (code -> unicode_str, code_byte_len)."""
    cmap: dict[int, str] = {}
    code_len = 2 if (isinstance(font_obj, Dictionary) and font_obj.get("/Subtype") == Name("/Type0")) else 1
    if not isinstance(font_obj, Dictionary):
        return cmap, code_len
    tu = font_obj.get("/ToUnicode")
    if not isinstance(tu, Stream):
        return cmap, code_len
    raw = bytes(tu.read_bytes()).decode("latin1", errors="replace")

    cs_match = re.search(r"begincodespacerange(.*?)endcodespacerange", raw, re.S)
    if cs_match:
        pairs = re.findall(r"<([0-9A-Fa-f]+)>", cs_match.group(1))
        if pairs:
            code_len = max(1, len(pairs[0]) // 2)

    for m in re.finditer(r"beginbfchar(.*?)endbfchar", raw, re.S):
        tokens = re.findall(r"<([0-9A-Fa-f]+)>", m.group(1))
        for i in range(0, len(tokens) - 1, 2):
            src = int(tokens[i], 16)
            dst_hex = tokens[i + 1]
            if len(dst_hex) % 2 == 1:
                dst_hex = "0" + dst_hex
            if len(dst_hex) == 2:
                dst_hex = "00" + dst_hex
            cmap[src] = bytes.fromhex(dst_hex).decode("utf-16-be", errors="replace")

    for m in re.finditer(r"beginbfrange(.*?)endbfrange", raw, re.S):
        body = m.group(1)
        for rm in re.finditer(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:\[(.*?)\]|<([0-9A-Fa-f]+)>)",
            body,
            re.S,
        ):
            start = int(rm.group(1), 16)
            end = int(rm.group(2), 16)
            if rm.group(3) is not None:
                for offset, hx in enumerate(re.findall(r"<([0-9A-Fa-f]+)>", rm.group(3))):
                    if len(hx) % 2 == 1:
                        hx = "0" + hx
                    if len(hx) == 2:
                        hx = "00" + hx
                    cmap[start + offset] = bytes.fromhex(hx).decode("utf-16-be", errors="replace")
            elif rm.group(4) is not None:
                dst_hex = rm.group(4)
                if len(dst_hex) % 2 == 1:
                    dst_hex = "0" + dst_hex
                width = max(2, len(dst_hex) // 2)
                dst0 = int(dst_hex, 16)
                for code in range(start, min(end + 1, start + 65536)):
                    d = dst0 + (code - start)
                    cmap[code] = d.to_bytes(width, "big").decode("utf-16-be", errors="replace")
    return cmap, code_len


def _simple_encoding_table(font_obj: Any) -> dict[int, str]:
    enc = font_obj.get("/Encoding") if isinstance(font_obj, Dictionary) else None
    base_codec = "cp1252"
    if enc == Name("/MacRomanEncoding"):
        base_codec = "mac_roman"
    elif isinstance(enc, Dictionary) and enc.get("/BaseEncoding") == Name("/MacRomanEncoding"):
        base_codec = "mac_roman"
    table: dict[int, str] = {}
    for b in range(256):
        table[b] = bytes([b]).decode(base_codec, errors="replace")
    if isinstance(enc, Dictionary) and isinstance(enc.get("/Differences"), Array):
        code = 0
        for item in enc["/Differences"]:
            if _is_int(item):
                code = int(item)
            elif isinstance(item, Name):
                gname = str(item).lstrip("/")
                if gname in _AGL_BASIC:
                    table[code] = _AGL_BASIC[gname]
                elif len(gname) == 1:
                    table[code] = gname
                elif gname.startswith("uni") and len(gname) == 7:
                    try:
                        table[code] = chr(int(gname[3:], 16))
                    except ValueError:
                        pass
                code += 1
    return table


def _decode_pdf_string(
    raw: bytes,
    font_obj: Any,
    cmap: dict[int, str],
    code_len: int,
    simple_table: dict[int, str],
) -> tuple[str, list[tuple[int, int]]]:
    """Decode raw PDF string bytes -> (unicode_text, list of (char_code, byte_len))."""
    chars: list[str] = []
    codes: list[tuple[int, int]] = []
    subtype = str(font_obj.get("/Subtype", "")) if isinstance(font_obj, Dictionary) else ""
    if (subtype == "/Type0" or code_len == 2) and len(raw) % 2 == 0 and len(raw) > 0:
        for i in range(0, len(raw), 2):
            code = int.from_bytes(raw[i:i + 2], "big")
            codes.append((code, 2))
            ch = cmap.get(code)
            if ch is None:
                ch = raw[i:i + 2].decode("utf-16-be", errors="replace")
            chars.append(ch)
    else:
        for b in raw:
            codes.append((b, 1))
            ch = cmap.get(b)
            if ch is None:
                ch = simple_table.get(b, bytes([b]).decode("cp1252", errors="replace"))
            chars.append(ch)
    return "".join(chars), codes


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


def _font_glyph_width_1000(
    font_obj: Any,
    code: int,
    resource: str,
    cid_cache: dict[str, tuple[dict[int, float], float]],
) -> tuple[float, bool]:
    """Return the layout width and whether a simple font specifies it explicitly."""
    if not isinstance(font_obj, Dictionary):
        return 500.0, False
    if font_obj.get("/Subtype") == Name("/Type0"):
        descendants = font_obj.get("/DescendantFonts")
        if isinstance(descendants, Array) and len(descendants) > 0 and isinstance(descendants[0], Dictionary):
            # Key by resource name: ids of temporary wrappers are reused across fonts.
            if resource not in cid_cache:
                cid_cache[resource] = _parse_cid_widths(descendants[0])
            wmap, dw = cid_cache[resource]
            return wmap.get(code, dw), False
        return 1000.0, False
    widths = font_obj.get("/Widths")
    first = int(font_obj.get("/FirstChar", 0) or 0) if _is_int(font_obj.get("/FirstChar", 0)) else 0
    if isinstance(widths, Array):
        idx = code - first
        if 0 <= idx < len(widths):
            width = _finite_number(widths[idx])
            if width is not None:
                return width, True
    fd = font_obj.get("/FontDescriptor")
    if isinstance(fd, Dictionary) and "/MissingWidth" in fd:
        try:
            return float(fd["/MissingWidth"]), False
        except (TypeError, ValueError):
            pass
    return 500.0, False


def _finite_number(value: Any) -> float | None:
    if not (isinstance(value, (int, Decimal, float)) and not isinstance(value, bool)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _number_array(value: Any, count: int) -> list[float] | None:
    if not isinstance(value, Array) or len(value) != count:
        return None
    numbers = [_finite_number(v) for v in value]
    return None if any(v is None for v in numbers) else numbers


def _cid_widths_valid(font: Any) -> bool:
    """Whether a Type0 font's /DW and /W hold only readable numbers."""
    if not isinstance(font, Dictionary):
        return False
    descendants = font.get("/DescendantFonts")
    if not isinstance(descendants, Array) or len(descendants) != 1 or not isinstance(descendants[0], Dictionary):
        return False
    cid_font = descendants[0]
    widths = cid_font.get("/W")
    if _finite_number(cid_font.get("/DW", 1000)) is None:
        return False
    return widths is None or (isinstance(widths, Array) and all(
        all(_finite_number(w) is not None for w in item) if isinstance(item, Array)
        else _finite_number(item) is not None
        for item in widths
    ))


_Box = tuple[float, float, float, float]


@dataclass
class _CropFont:
    """An embedded TrueType program whose outlines can bound the ink it paints, in ems."""

    bounds: _Box  # covers every glyph of the font
    face: TrueTypeFace
    glyphs: dict[int, int]  # code -> glyph, only where viewers cannot disagree
    outlines: _TrueTypeInk
    boxes: dict[int, _Box | tuple[()] | None] = field(default_factory=dict)

    def glyph_box(self, code: int) -> _Box | tuple[()] | None:
        """One code's ink box, () for a blank glyph, or None when it cannot be proven."""
        if code not in self.boxes:
            try:
                self.boxes[code] = self._measure(code)
            except (ValueError, IndexError, struct.error):
                self.boxes[code] = None
        return self.boxes[code]

    def _measure(self, code: int) -> _Box | tuple[()] | None:
        gid = self.glyphs.get(code)
        if gid is None or not 0 < gid < self.face.num_glyphs:
            return None
        data = self.face.glyph_bytes(gid)
        if not data:
            return ()
        contours, hx0, hy0, hx1, hy1 = struct.unpack_from(">5h", data)
        if contours <= 0 or not self.outlines.has_ink(gid):
            return None  # Composite placement rules vary; keep the whole-font box.
        # A quadratic outline stays inside its control points. Include the glyph header too,
        # and the shift a rasterizer applies when the side bearing disagrees with it.
        _, _, xs, ys = _simple_outline(data)
        shift = self.face.advance_and_lsb(gid)[1] - hx0
        upem = self.face.upem
        return ((min(hx0, *xs) + min(0, shift)) / upem, min(hy0, *ys) / upem,
                (max(hx1, *xs) + max(0, shift)) / upem, max(hy1, *ys) / upem)


def _direct_glyphs(font: Dictionary, descriptor: Dictionary, face: TrueTypeFace) -> dict[int, int]:
    """Code to glyph for a symbolic font with no /Encoding and one byte-coded (1, 0) cmap.

    With nothing else to consult, every viewer reads this one table directly. Any other
    arrangement depends on viewer encoding rules, so it yields no map. The font's
    /ToUnicode text labels are never used to pick a glyph.
    """
    flags = descriptor.get("/Flags")
    # Symbolic (4) set, with nonsymbolic (32) and force-bold (0x40000) clear.
    if "/Encoding" in font or not _is_int(flags) or (flags & 0x40024) != 4:
        return {}
    cmap = face.table_bytes(b"cmap") or b""
    if len(cmap) < 12 or struct.unpack_from(">H", cmap, 2)[0] != 1:
        return {}
    platform, encoding, offset = struct.unpack_from(">HHI", cmap, 4)
    if (platform, encoding) != (1, 0) or struct.unpack_from(">H", cmap, offset)[0] not in (0, 6):
        return {}
    return face.viewer_cmaps()[1]


def _crop_font(font: Any) -> _CropFont | None:
    """Bound a simple horizontal TrueType font's outlines in ems.

    Type 3 glyph programs, composite encodings and unsupported font programs are
    deliberately outside this proof. Use the union of the PDF and embedded font
    bounds, so a small descriptor cannot conceal a genuinely larger glyph.
    """
    if not isinstance(font, Dictionary) or font.get("/Subtype") != Name("/TrueType"):
        return None
    fd = font.get("/FontDescriptor")
    if not isinstance(fd, Dictionary):
        return None
    bbox = fd.get("/FontBBox")
    program = fd.get("/FontFile2")
    if not isinstance(bbox, Array) or len(bbox) != 4 or not isinstance(program, Stream):
        return None
    bounds = [_finite_number(v) for v in bbox]
    if any(v is None for v in bounds):
        return None
    x0, y0, x1, y1 = (v / 1000 for v in bounds)
    length = program.get("/Length1")
    if not (x0 < x1 and y0 < y1 and _is_int(length) and 100 <= length <= MAX_FONT_BYTES):
        return None
    encoded_length = program.get("/Length")
    codec = program.get("/Filter")
    if isinstance(codec, Array) and len(codec) == 1:
        codec = codec[0]
    if (not _is_int(encoded_length) or not 0 < encoded_length <= MAX_FONT_BYTES
            or codec not in (None, Name("/FlateDecode")) or program.get("/DecodeParms") is not None):
        return None
    try:
        data = program.read_raw_bytes()
        if len(data) != encoded_length:
            return None
        if codec == Name("/FlateDecode"):
            decoder = zlib.decompressobj()
            data = decoder.decompress(data, length + 1)
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                return None
        if len(data) != length:
            return None
        face = TrueTypeFace(data)
        glyphs = _direct_glyphs(font, fd, face)
    except (pikepdf.PdfError, ValueError, RuntimeError, struct.error, zlib.error):
        return None
    if any(tag in face.tables for tag in (b"fvar", b"SVG ", b"COLR", b"CBDT", b"EBDT", b"sbix")):
        return None
    fx0, fy0, fx1, fy1 = (v / face.upem for v in face.bbox)
    if not (fx0 < fx1 and fy0 < fy1):
        return None
    bounds = min(0.0, x0, fx0), min(0.0, y0, fy0), max(0.0, x1, fx1), max(0.0, y1, fy1)
    return _CropFont(bounds, face, glyphs, _TrueTypeInk(face))


def _clip_refusal(page_num: int) -> AccessibleExportRefusal:
    return AccessibleExportRefusal(
        "UNCERTAIN_TEXT_CLIP",
        f"Page {page_num} has partially clipped text or a clipping path whose text visibility "
        "cannot be verified. Make the text fully visible or remove the hidden text in the "
        "source, then export again. No output was written.",
    )


def _sheet_refusal(page_num: int) -> AccessibleExportRefusal:
    return AccessibleExportRefusal(
        "UNCERTAIN_TEXT_CLIP",
        f"Page {page_num} has text at or beyond the page edge, or text whose position cannot be "
        "verified. Move the text so it is fully visible inside the page, or remove the hidden text "
        "in the source, then export again. No output was written.",
    )


def _malformed_text_refusal(page_num: int, op: str) -> AccessibleExportRefusal:
    return AccessibleExportRefusal(
        "UNPARSEABLE_CONTENT",
        f"Page {page_num} has a malformed text operator ({op}) that viewers may show differently. "
        "Recreate the page from its source, then export again. No output was written.",
    )


def _clip_rectangle(path: list[tuple[str, list[Any]]], ctm: tuple[float, ...]) -> _Box | None:
    """One simple rectangle has the same interior under either winding rule.

    A bounding box alone is insufficient for holes, curves and skewed paths.
    Only accept four alternating horizontal and vertical edges in page space.
    """
    if path and path[-1] == ("h", []):
        path = path[:-1]
    if len(path) == 1 and path[0][0] == "re":
        args = path[0][1]
        if len(args) != 4 or any(_finite_number(v) is None for v in args):
            return None
        x, y, w, h = map(float, args)
        points = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    elif [op for op, _ in path] in (["m", "l", "l", "l"], ["m", "l", "l", "l", "l"]):
        if any(len(args) != 2 or any(_finite_number(v) is None for v in args) for _, args in path):
            return None
        points = [(float(args[0]), float(args[1])) for _, args in path]
        if len(points) == 5:
            if points[-1] != points[0]:
                return None
            points.pop()
    else:
        return None
    a, b, c, d, e, f = ctm
    corners = [(a * x + c * y + e, b * x + d * y + f) for x, y in points]
    if not all(math.isfinite(v) and abs(v) <= 1_000_000 for pair in corners for v in pair):
        return None
    xs, ys = zip(*corners)
    if len(set(xs)) != 2 or len(set(ys)) != 2 or len(set(corners)) != 4:
        return None
    if any(x != u and y != v for (x, y), (u, v) in zip(corners, corners[1:] + corners[:1])):
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _text_box(trm: tuple[float, ...], xs: tuple[float, float], ys: tuple[float, float]) -> _Box | None:
    if not all(math.isfinite(v) and abs(v) <= 1_000_000 for v in (*trm, *xs, *ys)):
        return None
    a, b, c, d, e, f = trm
    ux, uy = zip(*[(a * x + c * y + e, b * x + d * y + f) for x in xs for y in ys])
    return min(ux), min(uy), max(ux), max(uy)


def _shown_ink_box(
    font: _CropFont, shown: list[tuple[float, int, str]], size: float, tz: float, rise: float,
    trm: tuple[float, ...],
) -> _Box | None:
    """Box the outlines of the shown glyphs, or None when any one of them is not proven.

    `shown` holds each glyph's origin along the baseline, its code and its mapped text.
    """
    xs: list[float] = []
    ys: list[float] = []
    for origin, code, text in shown:
        box = font.glyph_box(code)
        if box is None or (not box and text.strip()):
            return None  # Unproven, or a blank glyph that claims to be a character.
        if box:
            xs += (origin + box[0] * size * tz, origin + box[2] * size * tz)
            ys += (rise + box[1] * size, rise + box[3] * size)
    return _text_box(trm, (min(xs), max(xs)), (min(ys), max(ys))) if xs else None


def _advance_range(
    font: Any, code_bytes: int, width: float, explicit: bool, cid_widths_valid: bool,
) -> tuple[float, float]:
    """The least and greatest real advance of one code, in ems.

    Equal ends mean the PDF states the advance. A guessed layout width is widened to a
    0 to 2 em range, and an unmodelled writing direction or font matrix is unbounded.
    """
    unbounded = (-math.inf, math.inf)
    if not isinstance(font, Dictionary):
        return unbounded
    exact = width / 1000.0
    subtype = font.get("/Subtype")
    if subtype == Name("/Type0"):
        encoding = font.get("/Encoding")
        if not isinstance(encoding, Name) or not str(encoding).endswith("-H"):
            return unbounded
        # Only Identity-H makes the code the CID that /W describes.
        if encoding == Name("/Identity-H") and code_bytes == 2 and cid_widths_valid and exact >= 0:
            return exact, exact
        return 0.0, 2.0
    if subtype == Name("/Type3"):
        matrix = _number_array(font.get("/FontMatrix"), 6)
        if matrix is None or matrix[1] or not explicit or code_bytes != 1:
            return unbounded
        exact = width * matrix[0]
    if explicit and code_bytes == 1 and exact >= 0:
        return exact, exact
    return 0.0, 2.0 * code_bytes


def _nominal_text_box(
    font: Any, cells: tuple[float, float], size: float, tz: float, rise: float, trm: tuple[float, ...],
) -> _Box | None:
    """The room a run needs when its ink cannot be measured.

    Covers every possible glyph origin and advance, a quarter em beyond each end, and from a
    quarter em below to one em above the baseline. It screens text; it proves no outline.
    """
    low, high = -0.25, 1.0
    if isinstance(font, Dictionary) and font.get("/Subtype") == Name("/Type3"):
        # Type 3 glyph space has no conventional em, so honor the declared height too.
        matrix = _number_array(font.get("/FontMatrix"), 6)
        bbox = _number_array(font.get("/FontBBox"), 4)
        if matrix is not None and bbox is not None:
            low = min(low, matrix[3] * bbox[1], matrix[3] * bbox[3])
            high = max(high, matrix[3] * bbox[1], matrix[3] * bbox[3])
    pad = 0.25 * abs(size * tz)
    y0, y1 = sorted((low * size, high * size))
    return _text_box(trm, (cells[0] - pad, cells[1] + pad), (rise + y0, rise + y1))


def _outside(box: _Box, clip: _Box) -> bool:
    # Leave a point for hinting and raster rounding on either side of the boundary.
    return (box[2] < clip[0] - 1 or box[0] > clip[2] + 1
            or box[3] < clip[1] - 1 or box[1] > clip[3] + 1)


def _inside(box: _Box, clip: _Box) -> bool:
    return (box[0] > clip[0] + 1 and box[2] < clip[2] - 1
            and box[1] > clip[1] + 1 and box[3] < clip[3] - 1)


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


@dataclass
class _TextOp:
    inst_idx: int
    bt_idx: int
    et_idx: int
    text: str
    vx_pt: float
    vy_pt: float
    vx_end_pt: float
    font_size: float
    op_name: str
    # Raw display-space start/end (points, origin top-left, y down) and the text's own
    # (baseline, up) axes in display space; resolved into readable coordinates per page.
    disp_start: tuple[float, float] = (0.0, 0.0)
    disp_end: tuple[float, float] = (0.0, 0.0)
    axes: tuple[tuple[int, int], tuple[int, int]] | None = None


# Printed reading directions, as (baseline, up) unit vectors in display space (y down). Only
# the four unmirrored axis-aligned turns are readable without guessing.
_UPRIGHT_AXES = ((1, 0), (0, -1))
_READABLE_AXES = frozenset({
    _UPRIGHT_AXES,
    ((0, 1), (1, 0)),    # page turned 90 degrees clockwise to read
    ((-1, 0), (0, 1)),   # upside down
    ((0, -1), (-1, 0)),  # page turned 90 degrees counter-clockwise to read
})


def _display_dir(rotate: int, vx: float, vy: float) -> tuple[float, float]:
    """Map a user-space direction into display space (y down) under the effective /Rotate."""
    if rotate == 90:
        return (vy, vx)
    if rotate == 180:
        return (-vx, vy)
    if rotate == 270:
        return (-vy, -vx)
    return (vx, -vy)


def _snap_axis(x: float, y: float) -> tuple[int, int] | None:
    norm = math.hypot(x, y)
    if not math.isfinite(norm) or norm < 1e-9:
        return None
    x, y = x / norm, y / norm
    for sx, sy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        if abs(x - sx) <= 1e-3 and abs(y - sy) <= 1e-3:
            return (sx, sy)
    return None


def _text_axes(
    geom: PageGeom, trm: tuple[float, ...], font_size: float, tz: float
) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """The text's (baseline, up) display axes from its text and graphics matrices, or None
    when they are degenerate, skewed, mirrored or not one of the four readable turns."""
    scale_x = font_size * tz
    if not (math.isfinite(scale_x) and math.isfinite(font_size)) or scale_x == 0 or font_size == 0:
        return None
    sx = math.copysign(1.0, scale_x)
    sy = math.copysign(1.0, font_size)
    baseline = _snap_axis(*_display_dir(geom.rotate, trm[0] * sx, trm[1] * sx))
    up = _snap_axis(*_display_dir(geom.rotate, trm[2] * sy, trm[3] * sy))
    if baseline is None or up is None or (baseline, up) not in _READABLE_AXES:
        return None
    return (baseline, up)


def _to_readable(
    axes: tuple[tuple[int, int], tuple[int, int]], dw: float, dh: float, x: float, y: float
) -> tuple[float, float]:
    """Display point -> readable point (x along the baseline, y toward the text's down)."""
    baseline = axes[0]
    if baseline == (0, 1):
        return (y, dw - x)
    if baseline == (-1, 0):
        return (dw - x, dh - y)
    if baseline == (0, -1):
        return (dh - y, x)
    return (x, y)


@dataclass
class _VisualSegment:
    ops: list[_TextOp]
    text: str
    vx_pt: float
    vx_end_pt: float
    vy_pt: float
    font_size: float


@dataclass
class _VisualLine:
    index: int
    ops: list[_TextOp]
    segments: list[_VisualSegment]
    text: str
    vy_pt: float
    vx_pt: float
    font_size: float


@dataclass
class _LeafItem:
    tag: Name
    ops: list[_TextOp] = field(default_factory=list)
    mcids: list[int] = field(default_factory=list)
    scope: Name | None = None
    elem: Any = None


@dataclass
class _PagePlan:
    page_index: int
    instructions: list[Any]
    bt_et_spans: dict[int, int]  # bt_idx -> et_idx
    lines: list[_VisualLine]
    cropped_ops: dict[int, int]  # text-show inst_idx -> its bt_idx
    blocks: list[tuple[str, float, float, Any]] = field(default_factory=list)
    axes: tuple[tuple[int, int], tuple[int, int]] = _UPRIGHT_AXES
    display_size: tuple[float, float] = (0.0, 0.0)


def _write_marked_content(
    pdf: pikepdf.Pdf,
    page: Any,
    plan: _PagePlan,
    start_spans: dict[int, tuple[Name, int]],
    end_spans: dict[int, int],
) -> None:
    if not (start_spans or plan.cropped_ops):
        return
    # Preserve paint order and state. Only the proven invisible text shows get artifact marks.
    rewritten: list[tuple[list[Any], Operator]] = []
    for idx, (operands, operator) in enumerate(plan.instructions):
        artifact = idx in plan.cropped_ops
        if artifact:
            rewritten.append(([Name("/Artifact")], Operator("BMC")))
        elif idx in start_spans:
            tag, mcid = start_spans[idx]
            rewritten.append(([tag, Dictionary(MCID=mcid)], Operator("BDC")))
        rewritten.append((list(operands), operator))
        if artifact or idx in end_spans:
            rewritten.append(([], Operator("EMC")))
    page.obj[Name("/Contents")] = pdf.make_indirect(Stream(pdf, pikepdf.unparse_content_stream(rewritten)))


def _parse_page_content(page: Any, page_index: int) -> _PagePlan:
    """Parse one page's content stream into visual lines/segments, refusing unsafe untaggable content."""
    page_num = page_index + 1
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except (pikepdf.PdfError, ValueError, RuntimeError) as exc:
        raise AccessibleExportRefusal(
            "UNPARSEABLE_CONTENT",
            f"Page {page_num} content stream could not be parsed safely: {exc}",
        ) from None

    resources = _inherited(page.obj, "/Resources")
    font_dict = resources.get("/Font") if isinstance(resources, Dictionary) else Dictionary()
    cmap_cache: dict[str, tuple[dict[int, str], int]] = {}
    simple_cache: dict[str, dict[int, str]] = {}
    cid_cache: dict[str, tuple[dict[int, float], float]] = {}
    cid_widths_valid: dict[str, bool] = {}
    crop_font_cache: dict[str, _CropFont | None] = {}

    def get_font(fname: str) -> tuple[Any, dict[int, str], int, dict[int, str]]:
        fobj = font_dict.get(fname) if isinstance(font_dict, Dictionary) else None
        if fobj is None and isinstance(font_dict, Dictionary) and fname.startswith("/"):
            fobj = font_dict.get(Name(fname))
        if fname not in cmap_cache:
            cmap_cache[fname] = _extract_tounicode_map(fobj)
            simple_cache[fname] = _simple_encoding_table(fobj)
        cmap, code_len = cmap_cache[fname]
        return fobj, cmap, code_len, simple_cache[fname]

    geom = _safe_page_geom(page.obj, page_num)
    dw, dh = geom.display_size

    identity = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    ctm = identity
    tm = identity
    tlm = identity
    current_font = ""
    font_size = 11.0
    tc = 0.0
    tw = 0.0
    tz = 1.0
    tl = 0.0
    rise = 0.0
    render_mode = 0
    # The clip is graphics state. The current path and pending W/W* are not.
    clip: _Box | None = None
    path: list[tuple[str, list[Any]]] = []
    pending_clip = False
    raw_crop = _inherited(page.obj, "/CropBox")
    cropped_page = raw_crop is not None and raw_crop != _inherited(page.obj, "/MediaBox")
    uncertain_crop = False
    gs_stack: list[tuple[tuple[float, ...], str, float, float, float, float, float, float, int, _Box | None]] = []
    user_unit = _finite_number(page.obj.get("/UserUnit", 1))
    crop_geometry_known = user_unit is not None and user_unit >= 1
    position_known = True
    # Weaker than crop_geometry_known: an unmatched Q or odd UserUnit proves no ink bounds,
    # but every viewer still places the text where this model does.
    placement_known = True
    uncertain_sheet = False
    # How far the real text position may be from the modelled one, along the baseline.
    drift = (0.0, 0.0)

    in_text = False
    cur_bt_idx = -1
    bt_et_spans: dict[int, int] = {}
    pending_ops_in_bt: list[_TextOp] = []
    all_text_ops: list[_TextOp] = []
    cropped_ops: dict[int, int] = {}

    for inst_idx, inst in enumerate(instructions):
        if isinstance(inst, _INLINE_IMAGE_CLS) or not hasattr(inst, "operator"):
            raise AccessibleExportRefusal(
                "UNSUPPORTED_CONTENT",
                f"Page {page_num} contains an inline image without accessible structure/Alt text; "
                "refusing blind tagging or artifacting.",
            )
        operands, operator = inst
        op = str(operator)

        if op in _MARKED_CONTENT_OPS:
            raise AccessibleExportRefusal(
                "EXISTING_MARKED_CONTENT",
                f"Page {page_num} already contains marked-content operator {op} without a valid "
                "/StructTreeRoot; refusing to nest or overwrite existing marked-content sequences.",
            )
        if op in _PATH_PAINT_OPS or op in _OTHER_PAINT_OPS:
            kind = "XObject/image/shading" if op in _OTHER_PAINT_OPS else "vector path"
            raise AccessibleExportRefusal(
                "UNSUPPORTED_CONTENT",
                f"Page {page_num} contains untagged {kind} painting operator ({op}) without "
                "accessible structure or Alt text; refusing to label real content as Artifact "
                "or apply a blanket wrapper.",
            )

        # Painting terminators were refused above. W/W* take effect at n,
        # not when the clipping operator is encountered. Reset even ordinary paths.
        if pending_clip and op != "n":
            raise _clip_refusal(page_num)
        if op in {"m", "l", "c", "v", "y", "h", "re"}:
            if in_text:
                raise _clip_refusal(page_num)
            # Retain at most one rectangle plus an extra op to reject longer paths.
            if len(path) < 7:
                path.append((op, list(operands)))
        elif op in {"W", "W*"}:
            if operands or in_text:
                raise _clip_refusal(page_num)
            pending_clip = True
        elif op == "n":
            if pending_clip:
                rect = _clip_rectangle(path, ctm)
                if operands or rect is None or not crop_geometry_known:
                    raise _clip_refusal(page_num)
                left, bottom, right, top = clip if clip is not None else geom.crop
                clip = (max(left, rect[0]), max(bottom, rect[1]),
                        min(right, rect[2]), min(top, rect[3]))
                pending_clip = False
            path.clear()
        elif path:
            # No graphics state changes or text inside a path object.
            raise _clip_refusal(page_num)

        number_spec = _CROP_STATE_NUMBERS.get(op)
        if number_spec is not None:
            count, first = number_spec
            stop = count - 1 if op == '"' else count
            if len(operands) != count or any(
                _finite_number(operands[i]) is None for i in range(first, stop)
            ):
                crop_geometry_known = placement_known = False
        if op in _TEXT_POSITION_OPS:
            drift = (0.0, 0.0)
        if op == "Tf" and (not operands or not isinstance(operands[0], Name)):
            crop_geometry_known = placement_known = False
        elif op == "gs":
            ext = resources.get("/ExtGState") if isinstance(resources, Dictionary) else None
            state = None
            if isinstance(ext, Dictionary) and len(operands) == 1 and isinstance(operands[0], Name):
                state = ext.get(operands[0])
            if not isinstance(state, Dictionary) or "/Font" in state:
                crop_geometry_known = False
                # A missing state changes nothing; a font set here is not modelled.
                placement_known = placement_known and not isinstance(state, Dictionary)

        if op == "q":
            gs_stack.append((ctm, current_font, font_size, tc, tw, tz, tl, rise, render_mode, clip))
        elif op == "Q" and gs_stack:
            ctm, current_font, font_size, tc, tw, tz, tl, rise, render_mode, clip = gs_stack.pop()
        elif op == "Q":
            crop_geometry_known = False
        elif op == "cm" and len(operands) >= 6:
            try:
                m_op = tuple(float(operands[i]) for i in range(6))
                ctm = _mat_mul(m_op, ctm)
            except (TypeError, ValueError):
                pass
        elif op == "BT":
            if in_text:
                crop_geometry_known = False
            in_text = True
            cur_bt_idx = inst_idx
            pending_ops_in_bt = []
            tm = identity
            tlm = identity
            position_known = True
        elif op == "ET":
            if in_text and cur_bt_idx >= 0:
                bt_et_spans[cur_bt_idx] = inst_idx
                for top in pending_ops_in_bt:
                    top.et_idx = inst_idx
                pending_ops_in_bt = []
            else:
                crop_geometry_known = False
            in_text = False
            cur_bt_idx = -1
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
        elif op == "Ts" and operands:
            if (value := _finite_number(operands[0])) is not None:
                rise = value
        elif op == "Tr":
            if len(operands) != 1 or not _is_int(operands[0]) or not 0 <= operands[0] <= 7:
                raise _clip_refusal(page_num)
            render_mode = operands[0]
        elif op == "Tm" and len(operands) >= 6:
            try:
                tm = tlm = tuple(float(operands[i]) for i in range(6))
                position_known = True
            except (TypeError, ValueError):
                pass
        elif op in ("Td", "TD") and len(operands) >= 2:
            try:
                tx_d, ty_d = float(operands[0]), float(operands[1])
                if op == "TD":
                    tl = -ty_d
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx_d, ty_d), tlm)
                tm = tlm
                position_known = True
            except (TypeError, ValueError):
                pass
        elif op == "T*":
            tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
            tm = tlm
            position_known = True
        elif op in _TEXT_SHOW_OPS:
            if not in_text:
                raise AccessibleExportRefusal(
                    "UNPARSEABLE_CONTENT",
                    f"Page {page_num} contains text operator {op} outside a BT..ET text object.",
                )
            if op == "'":
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                tm = tlm
                position_known = True
            elif op == '"' and len(operands) >= 3:
                try:
                    tw = float(operands[0])
                    tc = float(operands[1])
                except (TypeError, ValueError):
                    pass
                tlm = _mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                tm = tlm
                position_known = True

            fobj, cmap, code_len, simple_table = get_font(current_font)
            simple_truetype = isinstance(fobj, Dictionary) and fobj.get("/Subtype") == Name("/TrueType")
            trm_start = _mat_mul(tm, ctm)
            start_nx, start_ny = user_to_visual(geom, trm_start[4], trm_start[5])
            eff_size = max(1.0, abs(font_size) * math.hypot(trm_start[2], trm_start[3]))

            pieces: list[str] = []
            advance = 0.0
            min_origin, max_origin = math.inf, -math.inf
            cell_min, cell_max = math.inf, -math.inf
            shown: list[tuple[float, int, str]] = []
            if op == "TJ" and len(operands) == 1 and isinstance(operands[0], Array):
                items = operands[0]
            elif op != "TJ" and operands and isinstance(operands[-1], pikepdf.String):
                items = [operands[-1]]
            else:
                # Some viewers still paint a bare string, so it cannot be skipped.
                raise _malformed_text_refusal(page_num, op)
            if current_font not in cid_widths_valid:
                cid_widths_valid[current_font] = _cid_widths_valid(fobj)
            for item in items:
                if isinstance(item, pikepdf.String):
                    txt, codes = _decode_pdf_string(bytes(item), fobj, cmap, code_len, simple_table)
                    pieces.append(txt)
                    for code, blen in codes:
                        min_origin = min(min_origin, advance)
                        max_origin = max(max_origin, advance)
                        w0, explicit_width = _font_glyph_width_1000(fobj, code, current_font, cid_cache)
                        position_known = position_known and simple_truetype and explicit_width and blen == 1 and w0 >= 0
                        tw_add = tw if (blen == 1 and code == 32) else 0.0
                        tx = ((w0 / 1000.0) * font_size + tc + tw_add) * tz
                        shown.append((advance, code, cmap.get(code) or simple_table.get(code, "")))
                        # Glyph cells exclude Tc and Tw, which may be negative and hide a glyph's width.
                        scale = font_size * tz
                        near, far = sorted(v * scale for v in _advance_range(
                            fobj, blen, w0, explicit_width, cid_widths_valid[current_font]))
                        cell_min = min(cell_min, advance + drift[0], advance + drift[0] + near)
                        cell_max = max(cell_max, advance + drift[1], advance + drift[1] + far)
                        modelled = (w0 / 1000.0) * scale
                        drift = (drift[0] + near - modelled, drift[1] + far - modelled)
                        advance += tx
                        tm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx, 0.0), tm)
                elif (adj := _finite_number(item)) is not None:
                    if adj < -120.0 and pieces and not pieces[-1].endswith(" "):
                        pieces.append(" ")
                    tx = (-adj / 1000.0) * font_size * tz
                    advance += tx
                    tm = _mat_mul((1.0, 0.0, 0.0, 1.0, tx, 0.0), tm)
                else:
                    raise _malformed_text_refusal(page_num, op)

            # The origin envelope includes each glyph after intervening TJ adjustments.
            # Crop proof is separate from layout and is restricted to ordinary fill text.
            if render_mode == 3:
                # Untagged invisible text may be OCR. Neither the mode nor a
                # producer marker proves it corresponds to visible page ink.
                raise AccessibleExportRefusal(
                    "UNVERIFIED_INVISIBLE_TEXT",
                    f"Page {page_num} contains invisible text that may be an OCR layer. "
                    "Use a verified tagged source or make the text visible before exporting. "
                    "No output was written.",
                )
            if render_mode != 0:
                # Glyph bounds alone cannot account for stroke joins or text
                # that modifies the clip at ET without a path operator.
                raise AccessibleExportRefusal(
                    "UNCERTAIN_TEXT_CLIP",
                    f"Page {page_num} uses stroked or clipping text whose visibility cannot "
                    "be verified. Use fully visible, fill-only text or a verified tagged source "
                    "before exporting. No output was written.",
                )
            bounds = ink = None
            if (crop_geometry_known and position_known and font_size and tz
                    and min_origin <= max_origin):
                if current_font not in crop_font_cache:
                    crop_font_cache[current_font] = _crop_font(fobj)
                crop_font = crop_font_cache[current_font]
                if crop_font is not None:
                    bbox = crop_font.bounds
                    gx0, gx1 = sorted((bbox[0] * font_size * tz, bbox[2] * font_size * tz))
                    gy0, gy1 = sorted((bbox[1] * font_size, bbox[3] * font_size))
                    bounds = _text_box(trm_start, (min_origin + gx0, max_origin + gx1),
                                       (rise + gy0, rise + gy1))
                    if bounds is not None:
                        # The whole-font box still governs what may be called hidden. The
                        # shown glyphs' own outlines, when proven, decide what is fully visible.
                        ink = _shown_ink_box(crop_font, shown, font_size, tz, rise, trm_start) or bounds
            effective = clip if clip is not None else geom.crop
            if not all(math.isfinite(v) and abs(v) <= 1_000_000 for v in effective):
                raise _clip_refusal(page_num)
            if bounds and _outside(bounds, effective) and _outside(ink, effective):
                cropped_ops[inst_idx] = cur_bt_idx
                continue
            if clip is not None and (bounds is None or not _inside(ink, clip)):
                raise _clip_refusal(page_num)
            if (bounds is None and cropped_page) or (bounds and not _inside(ink, geom.crop)):
                # Preserve the more specific mixed-direction diagnosis when applicable.
                uncertain_crop = True
            elif bounds is None and shown:
                # An uncropped sheet still has edges. Without ink bounds, accept only a run
                # whose whole possible extent is clear of them, and never call it an artifact.
                extent = None
                if placement_known and font_size and tz:
                    extent = _nominal_text_box(fobj, (cell_min, cell_max), font_size, tz, rise, trm_start)
                if extent is None or not _inside(extent, geom.crop):
                    uncertain_sheet = True
            trm_end = _mat_mul(tm, ctm)
            end_nx, end_ny = user_to_visual(geom, trm_end[4], trm_end[5])
            vx_pt = start_nx * dw
            vy_pt = start_ny * dh
            vx_end_pt = max(vx_pt, end_nx * dw)

            top = _TextOp(
                inst_idx=inst_idx,
                bt_idx=cur_bt_idx,
                et_idx=-1,
                text="".join(pieces),
                vx_pt=vx_pt,
                vy_pt=vy_pt,
                vx_end_pt=vx_end_pt,
                font_size=eff_size,
                op_name=op,
                disp_start=(vx_pt, vy_pt),
                disp_end=(end_nx * dw, end_ny * dh),
                axes=_text_axes(geom, trm_start, font_size, tz),
            )
            pending_ops_in_bt.append(top)
            all_text_ops.append(top)

    if pending_clip:
        raise _clip_refusal(page_num)
    if in_text:
        raise AccessibleExportRefusal(
            "UNPARSEABLE_CONTENT",
            f"Page {page_num} has an unclosed BT text object.",
        )

    # Resolve ONE printed reading direction for the page from the text's own baseline and up
    # axes. Mixed, skewed, mirrored or degenerate axes are never guessed.
    visible_axes = {o.axes for o in all_text_ops if o.text.strip()}
    if not visible_axes:
        axes = _UPRIGHT_AXES
    elif len(visible_axes) != 1 or None in visible_axes:
        raise AccessibleExportRefusal(
            "AMBIGUOUS_READING_ORDER",
            f"Page {page_num} text does not share one unmirrored, axis-aligned reading direction "
            "(mixed, skewed, mirrored or degenerate text matrices); refusing to guess a reading "
            "order. No output was written.",
        )
    else:
        axes = next(iter(visible_axes))
    if uncertain_crop:
        raise _clip_refusal(page_num)
    if uncertain_sheet:
        raise _sheet_refusal(page_num)
    if axes != _UPRIGHT_AXES:
        for o in all_text_ops:
            sx, sy = _to_readable(axes, dw, dh, *o.disp_start)
            ex, _ = _to_readable(axes, dw, dh, *o.disp_end)
            o.vx_pt, o.vy_pt = sx, sy
            o.vx_end_pt = max(sx, ex)

    lines = _group_text_ops_into_lines(all_text_ops)
    return _PagePlan(
        page_index=page_index,
        instructions=instructions,
        bt_et_spans=bt_et_spans,
        lines=lines,
        cropped_ops=cropped_ops,
        axes=axes,
        display_size=(dw, dh),
    )


def _group_text_ops_into_lines(ops: list[_TextOp]) -> list[_VisualLine]:
    if not ops:
        return []
    sizes = sorted(op.font_size for op in ops)
    median_fs = sizes[len(sizes) // 2]
    y_tol = max(0.5 * median_fs, 2.0)

    ordered = sorted(ops, key=lambda o: (o.vy_pt, o.vx_pt, o.inst_idx))
    raw_lines: list[list[_TextOp]] = []
    anchor_y: float | None = None
    for op in ordered:
        if anchor_y is None or abs(op.vy_pt - anchor_y) > y_tol:
            raw_lines.append([op])
            anchor_y = op.vy_pt
        else:
            raw_lines[-1].append(op)

    visual_lines: list[_VisualLine] = []
    for line_idx, line_ops in enumerate(raw_lines):
        line_ops.sort(key=lambda o: (o.vx_pt, o.inst_idx))
        segments: list[_VisualSegment] = []
        for op in line_ops:
            if not segments:
                segments.append(_VisualSegment(
                    ops=[op],
                    text=op.text,
                    vx_pt=op.vx_pt,
                    vx_end_pt=op.vx_end_pt,
                    vy_pt=op.vy_pt,
                    font_size=op.font_size,
                ))
                continue
            prev = segments[-1]
            col_gap = max(1.2 * max(prev.font_size, op.font_size), 8.0)
            gap = op.vx_pt - prev.vx_end_pt
            if gap <= col_gap or not op.text.strip():
                joiner = "" if (prev.text.endswith(" ") or op.text.startswith(" ") or gap < 0.15 * prev.font_size) else " "
                prev.ops.append(op)
                prev.text = prev.text + joiner + op.text
                prev.vx_end_pt = max(prev.vx_end_pt, op.vx_end_pt)
            else:
                segments.append(_VisualSegment(
                    ops=[op],
                    text=op.text,
                    vx_pt=op.vx_pt,
                    vx_end_pt=op.vx_end_pt,
                    vy_pt=op.vy_pt,
                    font_size=op.font_size,
                ))
        line_text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
        line_fs = max(op.font_size for op in line_ops)
        visual_lines.append(_VisualLine(
            index=line_idx,
            ops=line_ops,
            segments=segments,
            text=line_text,
            vy_pt=min(op.vy_pt for op in line_ops),
            vx_pt=min(op.vx_pt for op in line_ops),
            font_size=line_fs,
        ))
    return visual_lines


def _match_line_to_cells(line: _VisualLine, expected_cells: list[str]) -> list[list[_TextOp]] | None:
    """Match a visual line's actual TextOps to expected table cells in left-to-right order."""
    non_empty_indices = [i for i, c in enumerate(expected_cells) if _norm_text(c)]
    expected_norm = [_norm_text(c) for c in expected_cells]
    if not non_empty_indices:
        return None

    # Fast path 1: exact 1-to-1 match against horizontal visual segments
    non_empty_segs = [seg for seg in line.segments if _norm_text(seg.text)]
    if len(non_empty_segs) == len(non_empty_indices) and all(
        _norm_text(seg.text) == expected_norm[cell_i]
        for seg, cell_i in zip(non_empty_segs, non_empty_indices)
    ):
        result: list[list[_TextOp]] = [[] for _ in expected_cells]
        seg_by_cell = dict(zip(non_empty_indices, non_empty_segs))
        for cell_i, seg in seg_by_cell.items():
            result[cell_i] = list(seg.ops)
        # Attach any whitespace-only trailing/leading segments to the nearest non-empty cell
        for seg in line.segments:
            if not _norm_text(seg.text):
                result[non_empty_indices[0]].extend(seg.ops)
        return result

    # Fallback 2: contiguous left-to-right partition of line.ops matching expected non-empty cells
    ops = line.ops
    n_ops = len(ops)
    n_targets = len(non_empty_indices)
    if n_ops < n_targets:
        return None

    memo: dict[tuple[int, int], list[list[_TextOp]] | None] = {}

    def solve(op_pos: int, target_pos: int) -> list[list[_TextOp]] | None:
        key = (op_pos, target_pos)
        if key in memo:
            return memo[key]
        if target_pos == n_targets:
            if op_pos == n_ops or all(not _norm_text(o.text) for o in ops[op_pos:]):
                memo[key] = []
                return []
            memo[key] = None
            return None
        want = expected_norm[non_empty_indices[target_pos]]
        max_end = n_ops - (n_targets - target_pos - 1)
        for end in range(op_pos + 1, max_end + 1):
            chunk = ops[op_pos:end]
            joined_space = _norm_text(" ".join(o.text for o in chunk))
            joined_tight = _norm_text("".join(o.text for o in chunk))
            if joined_space == want or joined_tight == want:
                rest = solve(end, target_pos + 1)
                if rest is not None:
                    ans = [chunk] + rest
                    memo[key] = ans
                    return ans
        memo[key] = None
        return None

    matched = solve(0, 0)
    if matched is None:
        return None
    result = [[] for _ in expected_cells]
    for cell_i, chunk in zip(non_empty_indices, matched):
        result[cell_i] = list(chunk)
    covered = {o.inst_idx for chunk in matched for o in chunk}
    for o in ops:
        if o.inst_idx not in covered:
            result[non_empty_indices[-1]].append(o)
    return result


def _pdfua_xmp_packet(
    title: str,
    lang: str,
    producer: str,
    ts_iso: str,
    *,
    author: str = "",
    creator: str = "",
    subject: str = "",
) -> bytes:
    t = escape(title)
    l = escape(lang)
    p = escape(producer)
    ts = escape(ts_iso)
    optional: list[str] = []
    if author:
        optional.append(f"      <dc:creator><rdf:Seq><rdf:li>{escape(author)}</rdf:li></rdf:Seq></dc:creator>")
    if subject:
        optional.append(
            f'      <dc:description><rdf:Alt><rdf:li xml:lang="x-default">{escape(subject)}</rdf:li></rdf:Alt></dc:description>'
        )
    if creator:
        optional.append(f"      <xmp:CreatorTool>{escape(creator)}</xmp:CreatorTool>")
    opt_block = ("\n" + "\n".join(optional)) if optional else ""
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
      <pdf:Producer>{p}</pdf:Producer>{opt_block}
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
    return xml.encode("utf-8")


def _read_number_tree(
    node: Any,
    out: dict[int, Any],
    seen: set[tuple[int, int]],
    duplicates: list[int] | None = None,
) -> None:
    if not isinstance(node, Dictionary):
        return
    if node.objgen != (0, 0):
        if node.objgen in seen:
            return
        seen.add(node.objgen)
    nums = node.get("/Nums")
    if isinstance(nums, Array):
        for i in range(0, len(nums) - 1, 2):
            if _is_int(nums[i]):
                if duplicates is not None and int(nums[i]) in out:
                    duplicates.append(int(nums[i]))
                out[int(nums[i])] = nums[i + 1]
    kids = node.get("/Kids")
    if isinstance(kids, Array):
        for child in kids:
            _read_number_tree(child, out, seen, duplicates)


# --------------------------------------------------------------------------------------------
# Ordinary native sticky notes (standard /Text annotations) and their standard /Popup windows.
# --------------------------------------------------------------------------------------------

# Keys an ordinary sticky note may carry. Anything else (actions, rich text, reply threads,
# optional content, private binder payloads, a stale /StructParent) is refused, never dropped.
_NOTE_ALLOWED_KEYS = frozenset({
    "/Type", "/Subtype", "/Rect", "/AP", "/NM", "/T", "/Contents", "/F", "/Name", "/Open",
    "/P", "/C", "/CA", "/M", "/CreationDate", "/Subj", "/Popup", "/Border",
})
_POPUP_ALLOWED_KEYS = frozenset({
    "/Type", "/Subtype", "/Rect", "/Parent", "/Open", "/F", "/P", "/NM", "/M", "/C",
    "/Border", "/T", "/Contents", "/CA",
})
_NOTE_KEY_REASONS = {
    "/A": "an action",
    "/AA": "an additional action",
    "/Dest": "a destination",
    "/RC": "rich text",
    "/IRT": "a reply thread",
    "/RT": "a reply relationship",
    "/State": "a review state",
    "/StateModel": "a review state model",
    "/OC": "optional content",
    "/FS": "a file specification",
    "/StructParent": "a stale /StructParent association",
    "/StructParents": "a stale /StructParents association",
}
_ANNOT_HIDDEN_FLAGS = 1 | 2 | 32  # Invisible, Hidden, NoView


@dataclass
class _NotePlan:
    annot: Dictionary
    vx_pt: float
    vy_pt: float
    popup: Dictionary | None = None
    corners_pt: tuple[tuple[float, float], ...] = ()  # display-space rect corners (points)


# Marker for an explicitly present but unusable /Pg: never replaced by an inherited page.
_MALFORMED_PG: tuple[int, int] = (-1, -1)


def _appearance_problem(note: Dictionary) -> str | None:
    """Why a supplied /AP cannot be used as the note's normal appearance, or None if it is fine.

    A note with no /AP is a valid standard note. A supplied /AP must carry an /N that resolves
    to an actual Form XObject stream with content and a usable /BBox. An empty dictionary, an
    unresolved appearance-state dictionary, a wrong type or an empty form is unusable.
    """
    if "/AP" not in note:
        return None
    ap = note.get("/AP")
    if not isinstance(ap, Dictionary) or isinstance(ap, Stream):
        return "has a malformed /AP appearance dictionary"
    if "/N" not in ap:
        return "has an /AP with no /N normal appearance"
    normal = ap.get("/N")
    if isinstance(normal, Stream):
        if normal.get("/Subtype") != Name("/Form"):
            return "has an /AP /N that is not a Form XObject"
        if "/Type" in normal and normal.get("/Type") != Name("/XObject"):
            return "has an /AP /N with an invalid /Type"
        if _finite_rect(normal.get("/BBox")) is None:
            return "has an /AP /N Form with no usable /BBox"
        if not _stream_non_empty(normal):
            return "has an /AP /N Form stream with no content"
        return None
    if isinstance(normal, Dictionary):
        if len(normal) == 0:
            return "has an empty /AP /N dictionary"
        return "has an /AP /N appearance-state dictionary that does not resolve to a Form stream"
    return "has an /AP /N of the wrong type (not a Form stream)"


def _plain_pdf_text(value: Any) -> str | None:
    """A decodable PDF text string, or None (not a string, undecodable or containing NUL)."""
    if not isinstance(value, pikepdf.String):
        return None
    try:
        text = str(value)
    except Exception:  # noqa: BLE001 - malformed text strings are simply not usable
        return None
    if "�" in text or "\x00" in text:
        return None
    return text


def _meaningful_text(text: str) -> bool:
    return any(ch.isprintable() and not ch.isspace() for ch in text)


def _finite_rect(value: Any, *, allow_empty: bool = False) -> tuple[float, float, float, float] | None:
    """A normalized, finite rectangle (positive area unless `allow_empty`), or None."""
    if not isinstance(value, Array) or len(value) != 4:
        return None
    numbers: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float, Decimal)):
            return None
        number = float(item)
        if not math.isfinite(number):
            return None
        numbers.append(number)
    x0, x1 = sorted((numbers[0], numbers[2]))
    y0, y1 = sorted((numbers[1], numbers[3]))
    if not allow_empty and (x1 <= x0 or y1 <= y0):
        return None
    return (x0, y0, x1, y1)


def _annotation_key_problem(
    annot: Dictionary,
    allowed: frozenset[str],
    *,
    tagged: bool,
    note: bool,
) -> tuple[str, str] | None:
    """The first key a note or popup may not carry, as (key, reason), or None.

    One rule set serves the untagged writer and the tagged preserve path. A tagged file may
    additionally carry the `/StructParent` that its structure association requires; every other
    entry (actions, rich text, reply threads, private payloads) is judged identically.
    """
    permitted = allowed | {"/StructParent"} if tagged else allowed
    for key in annot.keys():
        key_s = str(key)
        if key_s in permitted:
            continue
        if note and key_s.startswith("/WPT"):
            return key_s, "a private LedgerPDF mark payload (not an ordinary note)"
        return key_s, _NOTE_KEY_REASONS.get(key_s, "an unsupported entry")
    return None


def _note_flags_problem(note: Dictionary) -> str | None:
    """Why a note's /F flags make it unusable, or None."""
    if "/F" not in note:
        return None
    flags = note.get("/F")
    if not _is_int(flags) or int(flags) < 0:
        return "has an invalid /F flags value"
    if int(flags) & _ANNOT_HIDDEN_FLAGS:
        return "is hidden or invisible, not a visible note"
    return None


def _note_rect_problem(note: Dictionary, geom: PageGeom | None) -> str | None:
    """Why a note's /Rect is unusable, or None.

    The note must have a valid positive-area /Rect with strictly positive area overlap with the
    visible crop box. Contact along the crop edge (or corner) alone is invisible.
    """
    rect = _finite_rect(note.get("/Rect"))
    if rect is None:
        return "has no valid /Rect"
    if geom is None:
        return "lies on a page with no usable CropBox for placing notes"
    cx0, cy0, cx1, cy1 = geom.crop
    cx0, cx1 = sorted((cx0, cx1))
    cy0, cy1 = sorted((cy0, cy1))
    if not (rect[0] < cx1 and rect[2] > cx0 and rect[1] < cy1 and rect[3] > cy0):
        return "lies entirely outside the visible page area"
    return None


def _refuse_annotation(page_num: int, detail: str) -> AccessibleExportRefusal:
    return AccessibleExportRefusal(
        "UNSUPPORTED_ANNOTATION",
        f"Page {page_num}: {detail}. Refusing to tag, flatten, drop or guess; no output was written.",
    )


def _plan_native_notes(pdf: pikepdf.Pdf) -> list[list[_NotePlan]]:
    """Validate every page annotation BEFORE any mutation and plan the ordinary /Text notes.

    Returns, per page, the notes to associate (in /Annots order). Raises
    `AccessibleExportRefusal` for anything that is not an ordinary visible sticky note with a
    standard, reciprocal /Popup (or no popup).
    """
    plans: list[list[_NotePlan]] = [[] for _ in pdf.pages]
    seen_gens: dict[tuple[int, int], int] = {}

    for idx, page in enumerate(pdf.pages):
        page_num = idx + 1
        raw = page.obj.get("/Annots")
        if raw is None:
            continue
        if not isinstance(raw, Array):
            raise _refuse_annotation(page_num, "/Annots is not an array")

        notes: list[Dictionary] = []
        popups: list[Dictionary] = []
        other_subtypes: list[str] = []
        for entry in raw:
            if entry is None:
                continue
            if not isinstance(entry, Dictionary):
                raise _refuse_annotation(page_num, "/Annots contains an entry that is not an annotation dictionary")
            subtype = entry.get("/Subtype")
            if subtype == Name("/Popup"):
                popups.append(entry)
            elif subtype == Name("/Text"):
                notes.append(entry)
            else:
                other_subtypes.append(str(subtype).lstrip("/") if isinstance(subtype, Name) else "unknown")
        if other_subtypes:
            raise AccessibleExportRefusal(
                "UNTAGGED_ANNOTATIONS",
                f"Page {page_num} contains {len(other_subtypes)} annotation(s) without PDF/UA-1 "
                "structure associations (/OBJR and /StructParent; ISO 14289-1 clause 7.18) that this "
                "export cannot tag (only ordinary /Text sticky notes are supported; found "
                f"{', '.join(sorted(set(other_subtypes)))}).",
            )

        for annot in notes + popups:
            gen = annot.objgen
            if gen == (0, 0):
                raise _refuse_annotation(
                    page_num, "an annotation is a direct object and cannot be referenced by /OBJR"
                )
            if gen in seen_gens:
                other = seen_gens[gen]
                raise _refuse_annotation(
                    page_num,
                    "an annotation object is shared or listed more than once "
                    f"(also on page {other}); each note needs exactly one association",
                )
            seen_gens[gen] = page_num

        geom = _safe_page_geom(page.obj, page_num)
        popup_by_gen = {p.objgen: p for p in popups}
        claimed_popups: set[tuple[int, int]] = set()

        for note in notes:
            plans[idx].append(_validate_note(note, page, page_num, geom, popup_by_gen, claimed_popups))

        for popup in popups:
            if popup.objgen not in claimed_popups:
                raise _refuse_annotation(
                    page_num,
                    "a /Popup is not the reciprocal popup of a note on this page (orphaned or mismatched)",
                )
    return plans


def _validate_note(
    note: Dictionary,
    page: Any,
    page_num: int,
    geom: PageGeom,
    popup_by_gen: dict[tuple[int, int], Dictionary],
    claimed_popups: set[tuple[int, int]],
) -> _NotePlan:
    label = f"/Text annotation (object {note.objgen[0]})"
    key_problem = _annotation_key_problem(note, _NOTE_ALLOWED_KEYS, tagged=False, note=True)
    if key_problem is not None:
        raise _refuse_annotation(page_num, f"{label} carries {key_problem[0]}, {key_problem[1]}")

    if "/Type" in note and note.get("/Type") != Name("/Annot"):
        raise _refuse_annotation(page_num, f"{label} has an invalid /Type")

    flags_problem = _note_flags_problem(note)
    if flags_problem is not None:
        raise _refuse_annotation(page_num, f"{label} {flags_problem}")

    body = _plain_pdf_text(note.get("/Contents"))
    if body is None or not _meaningful_text(body):
        raise _refuse_annotation(
            page_num,
            f"{label} has no meaningful /Contents body (ISO 14289-1 clause 7.18.1); alternate text "
            "is never invented",
        )
    if "/T" in note and _plain_pdf_text(note.get("/T")) is None:
        raise _refuse_annotation(page_num, f"{label} has an unreadable /T author")

    if "/P" in note:
        claimed = note.get("/P")
        if not isinstance(claimed, Dictionary) or claimed.objgen != page.obj.objgen:
            raise _refuse_annotation(page_num, f"{label} names a different page in /P")

    problem = _appearance_problem(note)
    if problem is not None:
        raise _refuse_annotation(page_num, f"{label} {problem}")

    rect_problem = _note_rect_problem(note, geom)
    if rect_problem is not None:
        raise _refuse_annotation(page_num, f"{label} {rect_problem}")
    rect = _finite_rect(note.get("/Rect"))
    assert rect is not None

    popup = note.get("/Popup")
    claimed_popup: Dictionary | None = None
    if popup is not None:
        if not isinstance(popup, Dictionary) or popup.objgen not in popup_by_gen:
            raise _refuse_annotation(
                page_num, f"{label} names a /Popup that is not an annotation on the same page"
            )
        if popup.objgen in claimed_popups:
            raise _refuse_annotation(page_num, f"{label} shares its /Popup with another note")
        parent = popup.get("/Parent")
        if not isinstance(parent, Dictionary) or parent.objgen != note.objgen:
            raise _refuse_annotation(page_num, f"{label} has a /Popup whose /Parent is not this note")
        popup_problem = _annotation_key_problem(popup, _POPUP_ALLOWED_KEYS, tagged=False, note=False)
        if popup_problem is not None:
            raise _refuse_annotation(
                page_num, f"the /Popup of {label} carries {popup_problem[0]}, {popup_problem[1]}"
            )
        if "/P" in popup:
            popup_page = popup.get("/P")
            if not isinstance(popup_page, Dictionary) or popup_page.objgen != page.obj.objgen:
                raise _refuse_annotation(page_num, f"the /Popup of {label} names a different page in /P")
        if _finite_rect(popup.get("/Rect"), allow_empty=True) is None:
            raise _refuse_annotation(page_num, f"the /Popup of {label} has no valid /Rect")
        claimed_popups.add(popup.objgen)
        claimed_popup = popup

    dw, dh = geom.display_size
    corners = [user_to_visual(geom, x, y) for x in (rect[0], rect[2]) for y in (rect[1], rect[3])]
    return _NotePlan(
        annot=note,
        vx_pt=min(c[0] for c in corners) * dw,
        vy_pt=min(c[1] for c in corners) * dh,
        popup=claimed_popup,
        corners_pt=tuple((c[0] * dw, c[1] * dh) for c in corners),
    )


def _owner_objr_targets(owner: Dictionary) -> list[tuple[int, int]] | None:
    """The /Obj object ids of an element's /K in order, or None if /K holds anything but /OBJR."""
    kids = owner.get("/K")
    items = list(kids) if isinstance(kids, Array) else ([kids] if kids is not None else [])
    targets: list[tuple[int, int]] = []
    for item in items:
        if not isinstance(item, Dictionary) or item.get("/Type") != Name("/OBJR"):
            return None
        target = item.get("/Obj")
        targets.append(target.objgen if isinstance(target, Dictionary) else (0, 0))
    return targets


def _resolve_struct_role(role: Any, role_map: Any) -> tuple[str | None, str | None]:
    """Resolve a structure type through /RoleMap to a standard type: (standard, problem).

    A standard type resolves to itself. A custom type must have a /RoleMap entry whose value is
    a name, and the chain must reach a standard type without cycling. Absent, malformed and
    cyclic mappings yield no standard type and a reason.
    """
    if not isinstance(role, Name):
        return None, "the element has no structure type"
    current = str(role)
    seen = {current}
    while current.lstrip("/") not in _STANDARD_PDF17_STRUCT_TYPES:
        if not isinstance(role_map, Dictionary):
            return None, f"custom role {current} has no usable /RoleMap"
        if current not in role_map:
            return None, f"custom role {current} is absent from /RoleMap"
        target = role_map.get(current)
        if not isinstance(target, Name):
            return None, f"the /RoleMap entry for {current} is malformed"
        nxt = str(target)
        if nxt in seen:
            return None, f"the /RoleMap entry for {current} is cyclic"
        seen.add(nxt)
        current = nxt
    return current, None


def _audit_annotations(
    pdf: pikepdf.Pdf,
    parent_tree: dict[int, Any],
    reachable_elems: dict[tuple[int, int], Dictionary],
    objr_refs: list[tuple[Dictionary | None, Any, tuple[int, int] | None]],
    page_keys: set[int],
    role_map: Any = None,
) -> tuple[list[str], int]:
    """Check every page annotation's structure association on a (re)opened PDF.

    Each non-Popup annotation needs exactly one /OBJR (page-consistent) under a reachable
    StructElem, an integer /StructParent that is unique and distinct from page keys, and a
    ParentTree entry that points (as a dictionary, not an MCID array) at that same element.
    Popups must be reciprocal with a note on the same page, listed once, and share their parent
    note's single /Annot element through their own /OBJR (page-consistent), unique /StructParent
    and ParentTree entry. An /Annot element holding a popup carries the note's exact /Contents as
    /Alt, and any /Alt must equal the note's current /Contents. An /OBJR with an explicit but
    malformed /Pg never falls back to an inherited page. Stale /OBJR and ParentTree entries fail.
    """
    errors: list[str] = []
    annots: dict[tuple[int, int], tuple[int, Dictionary]] = {}
    popups: list[tuple[int, Dictionary]] = []
    popup_map: dict[tuple[int, int], tuple[int, Dictionary]] = {}

    for idx, page in enumerate(pdf.pages):
        page_num = idx + 1
        raw = page.obj.get("/Annots")
        if raw is None:
            continue
        if not isinstance(raw, Array):
            errors.append(f"Page {page_num} /Annots is not an array.")
            continue
        for entry in raw:
            if entry is None:
                continue
            if not isinstance(entry, Dictionary):
                errors.append(f"Page {page_num} /Annots has a non-dictionary entry.")
                continue
            subtype = entry.get("/Subtype")
            if subtype == Name("/Popup"):
                if entry.objgen == (0, 0):
                    errors.append(f"Page {page_num} /Popup is a direct object and cannot have an /OBJR.")
                elif entry.objgen in popup_map:
                    errors.append(
                        f"Page {page_num} /Popup {entry.objgen[0]} occurs more than once in /Annots "
                        "(duplicate popup occurrence)."
                    )
                else:
                    popup_map[entry.objgen] = (idx, entry)
                    popups.append((idx, entry))
                continue
            name = str(subtype).lstrip("/") if isinstance(subtype, Name) else "unknown"
            if entry.objgen == (0, 0):
                errors.append(f"Page {page_num} {name} annotation is a direct object and cannot have an /OBJR.")
                continue
            if entry.objgen in annots:
                errors.append(f"Page {page_num} {name} annotation {entry.objgen[0]} is listed more than once.")
                continue
            annots[entry.objgen] = (idx, entry)

    objr_by_obj: dict[tuple[int, int], list[tuple[Dictionary | None, tuple[int, int] | None]]] = defaultdict(list)
    for owner, target, objr_pg in objr_refs:
        if not isinstance(target, Dictionary) or target.objgen == (0, 0):
            errors.append("An /OBJR has no indirect /Obj annotation reference.")
            continue
        if target.objgen not in annots and target.objgen not in popup_map:
            errors.append(
                f"An /OBJR references object {target.objgen[0]}, which is not an annotation on any page (stale association)."
            )
            continue
        if owner is None:
            errors.append(f"The /OBJR for annotation {target.objgen[0]} is not inside a reachable StructElem.")
        objr_by_obj[target.objgen].append((owner, objr_pg))

    key_users: dict[int, list[tuple[int, int]]] = defaultdict(list)

    def check_struct_parent(
        label: str,
        annot: Dictionary,
        gen: tuple[int, int],
        refs: list[tuple[Dictionary | None, tuple[int, int] | None]],
    ) -> None:
        sp = annot.get("/StructParent")
        if not _is_int(sp):
            errors.append(f"{label} lacks an integer /StructParent.")
            return
        key = int(sp)
        key_users[key].append(gen)
        if key in page_keys:
            errors.append(f"{label} /StructParent {key} collides with a page /StructParents key.")
        entry = parent_tree.get(key)
        if entry is None:
            errors.append(f"{label} /StructParent {key} has no /ParentTree entry.")
        elif isinstance(entry, Array):
            errors.append(f"{label} /StructParent {key} maps to an MCID array, not a StructElem.")
        elif not isinstance(entry, Dictionary) or entry.objgen not in reachable_elems:
            errors.append(f"{label} /StructParent {key} ParentTree target is not a reachable StructElem.")
        elif len(refs) == 1 and refs[0][0] is not None and entry.objgen != refs[0][0].objgen:
            errors.append(f"{label} /ParentTree owner differs from the StructElem that holds its /OBJR.")

    for gen, (idx, annot) in annots.items():
        page = pdf.pages[idx]
        page_num = idx + 1
        subtype = annot.get("/Subtype")
        name = str(subtype).lstrip("/") if isinstance(subtype, Name) else "unknown"
        label = f"Page {page_num} {name} annotation {gen[0]}"
        if subtype == Name("/Text"):
            body = _plain_pdf_text(annot.get("/Contents"))
            if body is None or not _meaningful_text(body):
                errors.append(f"{label} has no meaningful /Contents body.")
            problem = _appearance_problem(annot)
            if problem is not None:
                errors.append(f"{label} {problem}.")
            # The same supported-note safety checks the untagged writer applies. Only /Text notes
            # are judged: other tagged annotations (links, widgets) legitimately carry actions.
            key_problem = _annotation_key_problem(annot, _NOTE_ALLOWED_KEYS, tagged=True, note=True)
            if key_problem is not None:
                errors.append(f"{label} carries {key_problem[0]}, {key_problem[1]}.")
            if "/Type" in annot and annot.get("/Type") != Name("/Annot"):
                errors.append(f"{label} has an invalid /Type.")
            flags_problem = _note_flags_problem(annot)
            if flags_problem is not None:
                errors.append(f"{label} {flags_problem}.")
            if "/T" in annot and _plain_pdf_text(annot.get("/T")) is None:
                errors.append(f"{label} has an unreadable /T author.")
            try:
                note_geom: PageGeom | None = _safe_page_geom(page.obj, page_num)
            except (TypeError, ValueError):
                note_geom = None
            rect_problem = _note_rect_problem(annot, note_geom)
            if rect_problem is not None:
                errors.append(f"{label} {rect_problem}.")
        if "/P" in annot:
            claimed = annot.get("/P")
            if not isinstance(claimed, Dictionary) or claimed.objgen != page.obj.objgen:
                errors.append(f"{label} names a different page in /P.")
        refs = objr_by_obj.get(gen, [])
        if not refs:
            errors.append(f"{label} has no /OBJR association in the structure tree.")
        elif len(refs) > 1:
            errors.append(f"{label} is referenced by {len(refs)} /OBJR entries (must be exactly one).")
        else:
            owner, objr_pg = refs[0]
            if objr_pg == _MALFORMED_PG:
                errors.append(f"{label} has an /OBJR with a malformed /Pg (no inherited page is assumed).")
            elif objr_pg != page.obj.objgen:
                errors.append(f"{label} has an /OBJR whose /Pg is not the page that holds it.")
            if subtype == Name("/Text") and owner is not None:
                resolved_role, role_problem = _resolve_struct_role(owner.get("/S"), role_map)
                if resolved_role != "/Annot":
                    detail = role_problem or f"its role resolves to {resolved_role}"
                    errors.append(
                        f"{label} must be associated under an /Annot structure element ({detail})."
                    )
            if subtype == Name("/Text") and owner is not None:
                back_popup = annot.get("/Popup")
                expected = [gen]
                if isinstance(back_popup, Dictionary) and back_popup.objgen in popup_map:
                    expected.append(back_popup.objgen)
                if _owner_objr_targets(owner) != expected:
                    errors.append(
                        f"{label} /Annot element /K must hold exactly the note /OBJR then its popup /OBJR "
                        "(single entry per note)."
                    )
                elem_alt = owner.get("/Alt")
                body_text = _plain_pdf_text(annot.get("/Contents"))
                if len(expected) > 1 and elem_alt is None:
                    errors.append(f"{label} popup has no accessible text (the /Annot element lacks /Alt).")
                elif elem_alt is not None and len(expected) > 1:
                    if body_text is None or _plain_pdf_text(elem_alt) != body_text:
                        errors.append(
                            f"{label} /Annot element /Alt is stale (it is not the exact note /Contents)."
                        )
                elif elem_alt is not None:
                    # Standalone note (no popup): an independent, meaningful description is
                    # legitimate and preserved verbatim; only unreadable or empty text fails.
                    alt_text = _plain_pdf_text(elem_alt)
                    if alt_text is None or not _meaningful_text(alt_text):
                        errors.append(
                            f"{label} /Annot element /Alt is malformed (it is not meaningful text)."
                        )
        check_struct_parent(label, annot, gen, refs)

    popup_gens_by_page: dict[int, set[tuple[int, int]]] = defaultdict(set)
    for idx, popup in popups:
        popup_gens_by_page[idx].add(popup.objgen)
    for idx, popup in popups:
        page_num = idx + 1
        page = pdf.pages[idx]
        label = f"Page {page_num} /Popup {popup.objgen[0]}"
        parent = popup.get("/Parent")
        parent_ok = (
            isinstance(parent, Dictionary)
            and parent.objgen in annots
            and annots[parent.objgen][0] == idx
        )
        if not parent_ok:
            errors.append(f"Page {page_num} /Popup /Parent is not an annotation on the same page.")
        else:
            if annots[parent.objgen][1].get("/Subtype") == Name("/Text"):
                popup_problem = _annotation_key_problem(
                    popup, _POPUP_ALLOWED_KEYS, tagged=True, note=False
                )
                if popup_problem is not None:
                    errors.append(f"{label} carries {popup_problem[0]}, {popup_problem[1]}.")
                if _finite_rect(popup.get("/Rect"), allow_empty=True) is None:
                    errors.append(f"{label} has no valid /Rect.")
            back = parent.get("/Popup")
            if not isinstance(back, Dictionary) or back.objgen != popup.objgen:
                errors.append(f"Page {page_num} /Popup is not the reciprocal popup of its parent annotation.")
        if "/P" in popup:
            claimed = popup.get("/P")
            if not isinstance(claimed, Dictionary) or claimed.objgen != page.obj.objgen:
                errors.append(f"{label} names a different page in /P.")
        refs = objr_by_obj.get(popup.objgen, [])
        if not refs:
            errors.append(f"{label} has no /OBJR association (it must share its note's /Annot element).")
        elif len(refs) > 1:
            errors.append(f"{label} is referenced by {len(refs)} /OBJR entries (must be exactly one).")
        else:
            owner, objr_pg = refs[0]
            if objr_pg == _MALFORMED_PG:
                errors.append(f"{label} has an /OBJR with a malformed /Pg (no inherited page is assumed).")
            elif objr_pg != page.obj.objgen:
                errors.append(f"{label} has an /OBJR whose /Pg is not the page that holds it.")
            if parent_ok and owner is not None and parent.objgen in objr_by_obj:
                parent_refs = objr_by_obj[parent.objgen]
                if (
                    len(parent_refs) == 1
                    and parent_refs[0][0] is not None
                    and parent_refs[0][0].objgen != owner.objgen
                ):
                    errors.append(f"{label} /OBJR is not under the same /Annot element as its parent note.")
        check_struct_parent(label, popup, popup.objgen, refs)
    for key, users in key_users.items():
        if len(users) > 1:
            errors.append(f"/StructParent {key} is used by {len(users)} annotations (keys must be unique).")
    for key, value in parent_tree.items():
        if key not in page_keys and isinstance(value, Dictionary) and key not in key_users:
            errors.append(f"/ParentTree key {key} maps a StructElem but no annotation uses it (stale entry).")
    for gen, (idx, annot) in annots.items():
        if "/Popup" in annot:
            target = annot.get("/Popup")
            if not isinstance(target, Dictionary) or target.objgen not in popup_gens_by_page[idx]:
                errors.append(
                    f"Page {idx + 1} annotation {gen[0]} names a /Popup that is not on the same page."
                )
            else:
                owner_ref = target.get("/Parent")
                if not isinstance(owner_ref, Dictionary) or owner_ref.objgen != gen:
                    errors.append(
                        f"Page {idx + 1} annotation {gen[0]} names a /Popup that belongs to another "
                        "annotation (shared or cross-wired popup)."
                    )
    return errors, len(annots)


def _check_structure_and_content(pdf: pikepdf.Pdf, tree: Any) -> dict[str, Any]:
    """Audit marked-content coverage, MCID <-> ParentTree <-> StructElem associations, tables, and headings."""
    has_tree = (
        isinstance(tree, Dictionary)
        and tree.get("/Type") == Name("/StructTreeRoot")
        and tree.get("/K") is not None
        and (not isinstance(tree.get("/K"), Array) or len(tree.get("/K")) > 0)
    )

    untagged_ops = 0
    nesting_errors = 0
    mcid_errors: list[str] = []
    bad_th_scope = 0
    irregular_tables = 0
    heading_errors = 0
    role_map_errors = 0

    parent_tree: dict[int, Any] = {}
    parent_tree_duplicates: list[int] = []
    objr_refs: list[tuple[Dictionary | None, Any, tuple[int, int] | None]] = []
    reachable_elems: dict[tuple[int, int], Dictionary] = {}
    elem_mcids: dict[tuple[int, int], set[tuple[tuple[int, int], int]]] = {}
    # Every actual owner reference (one entry per /K item, duplicates included) by (page, MCID).
    mcid_owner_refs: dict[tuple[tuple[int, int], int], list[tuple[int, int]]] = defaultdict(list)
    heading_levels: list[int] = []
    saw_unnumbered_h = False

    if has_tree:
        rm = tree.get("/RoleMap")
        if isinstance(rm, Dictionary):
            for k in rm.keys():
                if str(k).lstrip("/") in _STANDARD_PDF17_STRUCT_TYPES:
                    role_map_errors += 1

        pt = tree.get("/ParentTree")
        if isinstance(pt, Dictionary):
            _read_number_tree(pt, parent_tree, set(), parent_tree_duplicates)
            for dup_key in sorted(set(parent_tree_duplicates)):
                mcid_errors.append(f"/ParentTree repeats key {dup_key}.")
        else:
            mcid_errors.append("StructTreeRoot is missing /ParentTree.")

        visited: set[tuple[int, int]] = set()

        def collect_table_rows(node: Dictionary, rows_out: list[Dictionary]) -> None:
            kids = node.get("/K")
            items = list(kids) if isinstance(kids, Array) else ([kids] if isinstance(kids, Dictionary) else [])
            for item in items:
                if not isinstance(item, Dictionary):
                    continue
                st = item.get("/S")
                if st == Name("/TR"):
                    rows_out.append(item)
                elif st in (Name("/THead"), Name("/TBody"), Name("/TFoot")):
                    collect_table_rows(item, rows_out)

        def cell_span(cell: Dictionary, key: str) -> int:
            attr = cell.get("/A")
            dicts = list(attr) if isinstance(attr, Array) else ([attr] if isinstance(attr, Dictionary) else [])
            for d in dicts:
                if isinstance(d, Dictionary) and d.get("/O") == Name("/Table") and _is_int(d.get(key)):
                    return max(1, int(d[key]))
            return 1

        def walk(
            node: Any,
            inherited_pg: tuple[int, int] | None = None,
            parent: Dictionary | None = None,
        ) -> None:
            nonlocal bad_th_scope, irregular_tables, saw_unnumbered_h
            if not isinstance(node, Dictionary):
                return
            is_elem = node.get("/Type") == Name("/StructElem") or (
                node.get("/Type") != Name("/StructTreeRoot") and isinstance(node.get("/S"), Name)
            )
            if node.objgen != (0, 0):
                if node.objgen in visited:
                    if is_elem:
                        mcid_errors.append(
                            f"StructElem {node.objgen[0]} is reachable from more than one parent "
                            "or position (shared or cyclic structure)."
                        )
                    return
                visited.add(node.objgen)
            if is_elem and node.objgen != (0, 0) and parent is not None and parent.objgen != (0, 0):
                bound = node.get("/P")
                if not isinstance(bound, Dictionary) or bound.objgen != parent.objgen:
                    mcid_errors.append(
                        f"StructElem {node.objgen[0]} /P does not name the structure element that "
                        "actually holds it (invalid parent binding)."
                    )
            cur_pg = inherited_pg
            pg_obj = node.get("/Pg")
            if isinstance(pg_obj, Dictionary) and pg_obj.objgen != (0, 0):
                cur_pg = pg_obj.objgen
            elif is_elem and "/Pg" in node:
                cur_pg = _MALFORMED_PG
            if is_elem and node.objgen != (0, 0):
                reachable_elems[node.objgen] = node
                elem_mcids.setdefault(node.objgen, set())
                st = node.get("/S")
                if st == Name("/TH"):
                    attr = node.get("/A")
                    has_scope = False
                    if isinstance(attr, Dictionary):
                        has_scope = attr.get("/Scope") in (Name("/Column"), Name("/Row"), Name("/Both"))
                    elif isinstance(attr, Array):
                        has_scope = any(
                            isinstance(a, Dictionary) and a.get("/Scope") in (Name("/Column"), Name("/Row"), Name("/Both"))
                            for a in attr
                        )
                    if not has_scope:
                        bad_th_scope += 1
                elif st == Name("/Table"):
                    t_rows: list[Dictionary] = []
                    collect_table_rows(node, t_rows)
                    if not t_rows:
                        irregular_tables += 1
                    else:
                        row_counts: list[int] = []
                        for tr in t_rows:
                            tr_k = tr.get("/K")
                            cells = list(tr_k) if isinstance(tr_k, Array) else ([tr_k] if isinstance(tr_k, Dictionary) else [])
                            cols = 0
                            for cell in cells:
                                if not isinstance(cell, Dictionary) or cell.get("/S") not in (Name("/TH"), Name("/TD")):
                                    irregular_tables += 1
                                    continue
                                cols += cell_span(cell, "/ColSpan")
                            row_counts.append(cols)
                        if not row_counts or any(c <= 0 for c in row_counts) or len(set(row_counts)) > 1:
                            irregular_tables += 1
                elif st == Name("/H"):
                    saw_unnumbered_h = True
                elif isinstance(st, Name) and re.fullmatch(r"/H[1-6]", str(st)):
                    heading_levels.append(int(str(st)[2]))

            kids = node.get("/K")
            items = list(kids) if isinstance(kids, Array) else ([kids] if kids is not None else [])
            for item in items:
                if _is_int(item):
                    if is_elem and node.objgen != (0, 0) and cur_pg is not None:
                        elem_mcids[node.objgen].add((cur_pg, int(item)))
                        mcid_owner_refs[(cur_pg, int(item))].append(node.objgen)
                    else:
                        mcid_errors.append(f"Integer MCID {item} missing owning StructElem or /Pg.")
                elif isinstance(item, Dictionary):
                    if item.get("/Type") == Name("/MCR"):
                        mcr_mcid = item.get("/MCID")
                        mcr_pg = item.get("/Pg")
                        pg_gen = mcr_pg.objgen if isinstance(mcr_pg, Dictionary) and mcr_pg.objgen != (0, 0) else cur_pg
                        if is_elem and node.objgen != (0, 0) and _is_int(mcr_mcid) and pg_gen is not None:
                            elem_mcids[node.objgen].add((pg_gen, int(mcr_mcid)))
                            mcid_owner_refs[(pg_gen, int(mcr_mcid))].append(node.objgen)
                        else:
                            mcid_errors.append("Invalid /MCR entry in /StructElem /K.")
                    elif item.get("/Type") == Name("/OBJR"):
                        objr_pg = item.get("/Pg")
                        if "/Pg" in item:
                            # An explicit /Pg is never replaced by an inherited page when malformed.
                            objr_page = (
                                objr_pg.objgen
                                if isinstance(objr_pg, Dictionary) and objr_pg.objgen != (0, 0)
                                else _MALFORMED_PG
                            )
                        else:
                            objr_page = cur_pg
                        objr_refs.append((
                            node if is_elem and node.objgen != (0, 0) else None,
                            item.get("/Obj"),
                            objr_page,
                        ))
                    else:
                        walk(item, cur_pg, node if is_elem or node.get("/Type") == Name("/StructTreeRoot") else None)

        walk(tree)

        if saw_unnumbered_h and heading_levels:
            heading_errors += 1
        if heading_levels:
            if heading_levels[0] != 1:
                heading_errors += 1
            for prev_lvl, cur_lvl in zip(heading_levels, heading_levels[1:]):
                if cur_lvl > prev_lvl + 1:
                    heading_errors += 1

    # Inspect every page's content stream for untagged painting ops, nesting, and MCID consistency
    seen_stream_mcids: set[tuple[tuple[int, int], int]] = set()
    for p_idx, page in enumerate(pdf.pages):
        page_gen = page.obj.objgen
        resources = _inherited(page.obj, "/Resources")
        props_dict = resources.get("/Properties") if isinstance(resources, Dictionary) else None
        try:
            instructions = list(pikepdf.parse_content_stream(page))
        except (pikepdf.PdfError, ValueError, RuntimeError):
            untagged_ops += 1
            continue

        mc_stack: list[tuple[str, int | None]] = []
        page_mcids: set[int] = set()
        for inst in instructions:
            if isinstance(inst, _INLINE_IMAGE_CLS) or not hasattr(inst, "operator"):
                if not any(t == "/Artifact" or m is not None for t, m in mc_stack):
                    untagged_ops += 1
                continue
            operands, operator = inst
            op = str(operator)
            if op == "BMC" and operands:
                tag = str(operands[0])
                if tag == "/Artifact" and any(m is not None for _, m in mc_stack):
                    nesting_errors += 1
                mc_stack.append((tag, None))
            elif op == "BDC" and len(operands) >= 2:
                tag = str(operands[0])
                prop = operands[1]
                if isinstance(prop, Name) and isinstance(props_dict, Dictionary):
                    prop = props_dict.get(prop)
                mcid_val: int | None = None
                if isinstance(prop, Dictionary) and "/MCID" in prop and _is_int(prop["/MCID"]):
                    mcid_val = int(prop["/MCID"])
                if tag == "/Artifact" and any(m is not None for _, m in mc_stack):
                    nesting_errors += 1
                if mcid_val is not None and any(t == "/Artifact" for t, _ in mc_stack):
                    nesting_errors += 1
                if mcid_val is not None:
                    if mcid_val in page_mcids:
                        mcid_errors.append(f"Duplicate MCID {mcid_val} on page {p_idx + 1}.")
                    page_mcids.add(mcid_val)
                    seen_stream_mcids.add((page_gen, mcid_val))
                mc_stack.append((tag, mcid_val))
            elif op == "EMC":
                if not mc_stack:
                    nesting_errors += 1
                else:
                    mc_stack.pop()
            elif op in _TEXT_SHOW_OPS or op in _PATH_PAINT_OPS or op in _OTHER_PAINT_OPS:
                if not any(t == "/Artifact" or m is not None for t, m in mc_stack):
                    untagged_ops += 1

        if mc_stack:
            nesting_errors += 1

        if page_mcids:
            sp = page.obj.get("/StructParents")
            if not _is_int(sp):
                mcid_errors.append(f"Page {p_idx + 1} has MCIDs but lacks integer /StructParents.")
            else:
                pt_entry = parent_tree.get(int(sp))
                if not isinstance(pt_entry, Array):
                    mcid_errors.append(f"Page {p_idx + 1} /StructParents {int(sp)} missing array in /ParentTree.")
                else:
                    for mcid in sorted(page_mcids):
                        ref_count = len(mcid_owner_refs.get((page_gen, mcid), []))
                        if has_tree and ref_count != 1:
                            mcid_errors.append(
                                f"Page {p_idx + 1} MCID {mcid} has {ref_count} owner references in the "
                                "structure tree (must be exactly one)."
                            )
                        if mcid < 0 or mcid >= len(pt_entry):
                            mcid_errors.append(f"Page {p_idx + 1} MCID {mcid} out of bounds in /ParentTree.")
                            continue
                        owner = pt_entry[mcid]
                        if not isinstance(owner, Dictionary) or owner.objgen not in reachable_elems:
                            mcid_errors.append(f"Page {p_idx + 1} MCID {mcid} ParentTree target is not a reachable StructElem.")
                            continue
                        if (page_gen, mcid) not in elem_mcids.get(owner.objgen, set()):
                            mcid_errors.append(
                                f"Page {p_idx + 1} MCID {mcid} is not referenced in its owning StructElem /K."
                            )

    if has_tree:
        # Ensure every MCID referenced in StructElems actually exists in a page stream
        for owner_gen, pairs in elem_mcids.items():
            for pair in pairs:
                if pair not in seen_stream_mcids:
                    mcid_errors.append(f"StructElem {owner_gen} references missing MCID {pair[1]}.")

    page_keys: set[int] = set()
    for page in pdf.pages:
        page_sp = page.obj.get("/StructParents")
        if _is_int(page_sp):
            page_keys.add(int(page_sp))
    annotation_errors, annotation_count = _audit_annotations(
        pdf,
        parent_tree,
        reachable_elems,
        objr_refs,
        page_keys,
        tree.get("/RoleMap") if has_tree else None,
    )

    return {
        "annotationErrors": annotation_errors,
        "annotationCount": annotation_count,
        "hasTree": has_tree,
        "untaggedOps": untagged_ops,
        "nestingErrors": nesting_errors,
        "mcidErrors": mcid_errors,
        "badThScope": bad_th_scope,
        "irregularTables": irregular_tables,
        "headingErrors": heading_errors,
        "roleMapErrors": role_map_errors,
        "streamMcidCount": len(seen_stream_mcids),
    }


def apply_accessible_tagging(
    pdf: pikepdf.Pdf,
    *,
    title: str | None = None,
    lang: str = "en-US",
    headings: list[dict[str, Any]] | None = None,
    tables: list[dict[str, Any]] | None = None,
    reading_order: list[str] | None = None,
    page_langs: list[str | None] | None = None,
) -> dict[str, Any]:
    """Attach genuine PDF/UA-1 structural tagging to an open `pikepdf.Pdf` in place.

    Refuses with `AccessibleExportRefusal` before mutating `pdf` if fonts are
    unembedded, Unicode mappings are missing, content cannot be safely tagged
    without blanket wrappers or artifacting, or explicit heading/table metadata
    does not match actual page content.

    `page_langs` optionally declares each page's natural language (one entry per page, `None`
    for undeclared). A declared language is written as `/Lang` on that page's `/Sect`, so a
    mixed-language binder keeps each page's language under the document `/Lang`.
    """
    if pdf.is_encrypted:
        raise AccessibleExportRefusal("ENCRYPTED_PDF", "Encrypted PDFs cannot be tagged for PDF/UA-1.")
    if len(pdf.pages) == 0:
        raise AccessibleExportRefusal("EMPTY_DOCUMENT", "Cannot tag an empty PDF with zero pages.")

    doc_title = (title or str(pdf.docinfo.get("/Title", "")) or "LedgerPDF Accessible Workpaper").strip()
    if not doc_title:
        raise AccessibleExportRefusal("MISSING_TITLE", "A non-empty document title is required for PDF/UA-1.")
    doc_lang = (str(pdf.Root.get("/Lang", "")) or lang).strip() or "en-US"

    # 1. Verify ALL fonts are embedded (ISO 14289-1 §7.21.4.1) and map to Unicode (§7.21.7)
    fonts = _collect_pdf_fonts(pdf)
    unembedded = [f for f in fonts if not f["embedded"]]
    if unembedded:
        names = ", ".join(sorted({f["baseFont"] for f in unembedded}))
        pages = ", ".join(str(p) for p in sorted({f["pageNumber"] for f in unembedded}))
        raise AccessibleExportRefusal(
            "UNEMBEDDED_FONT",
            f"Cannot export PDF/UA-1: {len(unembedded)} font reference(s) are not embedded "
            f"({names} on page(s) {pages}). Re-export or recreate the source PDF with embedded "
            "fonts (ISO 14289-1 clause 7.21.4.1) before applying PDF/UA-1 tagging.",
        )
    unmapped = [f for f in fonts if not f["hasUnicodeMap"]]
    if unmapped:
        names = ", ".join(sorted({f["baseFont"] for f in unmapped}))
        pages = ", ".join(str(p) for p in sorted({f["pageNumber"] for f in unmapped}))
        raise AccessibleExportRefusal(
            "MISSING_TOUNICODE",
            f"Cannot export PDF/UA-1: font(s) lack required Unicode mapping ({names} on page(s) {pages}; "
            "ISO 14289-1 clause 7.21.7).",
        )

    # 2. Check for existing /StructTreeRoot: preserve ONLY if genuinely valid and complete
    existing_tree = pdf.Root.get("/StructTreeRoot")
    if isinstance(existing_tree, Dictionary) and existing_tree.get("/Type") == Name("/StructTreeRoot"):
        audit = _check_structure_and_content(pdf, existing_tree)
        if (
            audit["hasTree"]
            and audit["untaggedOps"] == 0
            and audit["nestingErrors"] == 0
            and not audit["mcidErrors"]
            and audit["badThScope"] == 0
            and audit["irregularTables"] == 0
            and audit["headingErrors"] == 0
            and audit["roleMapErrors"] == 0
            and not audit["annotationErrors"]
        ):
            _write_document_metadata(pdf, doc_title, doc_lang)
            for page in pdf.pages:
                page.obj[Name("/Tabs")] = Name("/S")
            if "/RoleMap" not in existing_tree:
                existing_tree[Name("/RoleMap")] = Dictionary(WorkpaperHeading=Name("/H2"), WorkpaperRow=Name("/TR"))
            return {
                "profile": PROFILE,
                "standard": STANDARD,
                "title": doc_title,
                "lang": doc_lang,
                "preservedExistingTree": True,
                "pageCount": len(pdf.pages),
                "mcidCount": audit["streamMcidCount"],
                "fontsVerifiedEmbedded": True,
                "complianceVerified": False,
            }
        raise AccessibleExportRefusal(
            "INVALID_EXISTING_STRUCTURE",
            "Source PDF carries an incomplete or inconsistent /StructTreeRoot "
            f"(untaggedOps={audit['untaggedOps']}, mcidErrors={len(audit['mcidErrors'])}, "
            f"badThScope={audit['badThScope']}, annotationErrors={len(audit['annotationErrors'])}"
            "); refusing to emit a partially tagged PDF/UA-1 file.",
        )

    # 3. Validate every annotation before any mutation (ISO 14289-1 §7.18). Ordinary visible /Text
    #    sticky notes (with their standard reciprocal /Popup) are planned for /OBJR association;
    #    everything else is refused, never dropped, flattened or guessed.
    page_notes = _plan_native_notes(pdf)
    total_notes = sum(len(notes) for notes in page_notes)

    # 4. Parse every page's content stream into visual lines/segments BEFORE any mutation
    page_plans: list[_PagePlan] = [
        _parse_page_content(page, idx) for idx, page in enumerate(pdf.pages)
    ]
    if not any(plan.lines for plan in page_plans):
        raise AccessibleExportRefusal(
            "NO_TAGGABLE_CONTENT",
            "Document contains no extractable text runs to associate with PDF/UA-1 structure elements.",
        )

    # 5. Validate and match explicit headings & tables to actual visual lines on each page
    claimed_lines: dict[int, set[int]] = {i: set() for i in range(len(page_plans))}

    # 5a. Match explicit headings
    matched_headings: dict[int, list[tuple[int, int]]] = {i: [] for i in range(len(page_plans))}
    for h in headings or []:
        if not isinstance(h, dict):
            raise AccessibleExportRefusal("INVALID_HEADING", "Heading specification must be an object.")
        raw_pidx = h.get("pageIndex", 0)
        if not _is_int(raw_pidx) or not (0 <= raw_pidx < len(page_plans)):
            raise AccessibleExportRefusal(
                "INVALID_HEADING",
                f"Heading pageIndex {raw_pidx!r} is outside document page range (0..{len(page_plans) - 1}).",
            )
        raw_lvl = h.get("level", 1)
        if not _is_int(raw_lvl) or not (1 <= raw_lvl <= 6):
            raise AccessibleExportRefusal(
                "INVALID_HEADING_HIERARCHY",
                f"Heading level must be an integer 1..6, got {raw_lvl!r}.",
            )
        h_text = str(h.get("text", "")).strip()
        if not h_text:
            raise AccessibleExportRefusal("INVALID_HEADING", "Heading text must be non-empty.")
        target_norm = _norm_text(h_text)
        plan = page_plans[raw_pidx]
        found_idx: int | None = None
        for line in plan.lines:
            if line.index in claimed_lines[raw_pidx]:
                continue
            if _norm_text(line.text) == target_norm:
                found_idx = line.index
                break
        if found_idx is None:
            raise AccessibleExportRefusal(
                "HEADING_CONTENT_MISMATCH",
                f"Heading {h_text!r} was not found as a text line on page {raw_pidx + 1}; "
                "refusing to emit detached placeholder heading tags.",
            )
        claimed_lines[raw_pidx].add(found_idx)
        matched_headings[raw_pidx].append((found_idx, int(raw_lvl)))

    # 5b. Match explicit tables (with strict regularity & genuine cell TextOp mapping)
    matched_tables: dict[int, list[dict[str, Any]]] = {i: [] for i in range(len(page_plans))}
    for tbl_no, tbl in enumerate(tables or [], start=1):
        if not isinstance(tbl, dict):
            raise AccessibleExportRefusal("INVALID_TABLE", "Table specification must be an object.")
        raw_pidx = tbl.get("pageIndex", 0)
        if not _is_int(raw_pidx) or not (0 <= raw_pidx < len(page_plans)):
            raise AccessibleExportRefusal(
                "INVALID_TABLE",
                f"Table pageIndex {raw_pidx!r} is outside document page range (0..{len(page_plans) - 1}).",
            )
        headers = [str(c) for c in (tbl.get("headers") or [])]
        rows = [[str(c) for c in r] for r in (tbl.get("rows") or [])]
        expected_rows: list[tuple[str, list[str]]] = []
        if headers:
            expected_rows.append(("header", headers))
        for r in rows:
            expected_rows.append(("data", r))
        if not expected_rows:
            raise AccessibleExportRefusal("IRREGULAR_TABLE", "Table must define at least one header or data row.")
        ncols = len(expected_rows[0][1])
        if ncols < 1 or any(len(cells) != ncols for _, cells in expected_rows):
            raise AccessibleExportRefusal(
                "IRREGULAR_TABLE",
                f"Table on page {raw_pidx + 1} has inconsistent column counts across rows (ISO 14289-1 §7.5).",
            )

        plan = page_plans[raw_pidx]
        matched_rows: list[tuple[int, str, list[list[_TextOp]]]] = []
        search_start = 0
        for row_kind, cells in expected_rows:
            matched_line_idx: int | None = None
            matched_cell_ops: list[list[_TextOp]] | None = None
            for line in plan.lines:
                if line.index < search_start or line.index in claimed_lines[raw_pidx]:
                    continue
                cand = _match_line_to_cells(line, cells)
                if cand is not None:
                    matched_line_idx = line.index
                    matched_cell_ops = cand
                    break
            if matched_line_idx is None or matched_cell_ops is None:
                raise AccessibleExportRefusal(
                    "TABLE_CONTENT_MISMATCH",
                    f"A table row was not found as distinct visible cells on page {raw_pidx + 1}. "
                    "Make every header and cell fully visible and match the printed text before exporting.",
                )
            matched_rows.append((matched_line_idx, row_kind, matched_cell_ops))
            search_start = matched_line_idx + 1

        for line_idx, _, _ in matched_rows:
            claimed_lines[raw_pidx].add(line_idx)

        raw_caption = tbl.get("caption")
        caption_str = "" if raw_caption is None else str(raw_caption).strip()
        caption_line_idx: int | None = None
        caption_pos: str | None = None
        if caption_str:
            cap_norm = _norm_text(caption_str)
            first_row_idx = matched_rows[0][0]
            last_row_idx = matched_rows[-1][0]
            if (
                first_row_idx - 1 >= 0
                and (first_row_idx - 1) not in claimed_lines[raw_pidx]
                and _norm_text(plan.lines[first_row_idx - 1].text) == cap_norm
            ):
                caption_line_idx = first_row_idx - 1
                caption_pos = "before"
                claimed_lines[raw_pidx].add(caption_line_idx)
            elif (
                last_row_idx + 1 < len(plan.lines)
                and (last_row_idx + 1) not in claimed_lines[raw_pidx]
                and _norm_text(plan.lines[last_row_idx + 1].text) == cap_norm
            ):
                caption_line_idx = last_row_idx + 1
                caption_pos = "after"
                claimed_lines[raw_pidx].add(caption_line_idx)
            else:
                # An explicit printed caption must be real, adjacent, unclaimed page text.
                # Never store it as a /T title with no /Caption element, and never infer one.
                raise AccessibleExportRefusal(
                    "TABLE_CAPTION_MISMATCH",
                    f"The caption for table {tbl_no} on page {raw_pidx + 1} does not match an unclaimed "
                    "text line directly above its first row or directly below its last row. Correct the "
                    "caption to the printed text, or leave it empty to tag the table without a caption; "
                    "no output was written.",
                )

        matched_tables[raw_pidx].append({
            "caption": caption_str,
            "captionLineIdx": caption_line_idx,
            "captionPos": caption_pos,
            "rows": matched_rows,
        })

    # 6. Assemble visual reading-order blocks per page and validate global heading hierarchy
    global_heading_levels: list[int] = []
    for p_idx, plan in enumerate(page_plans):
        blocks: list[tuple[str, float, float, Any]] = []

        for line_idx, level in matched_headings[p_idx]:
            line = plan.lines[line_idx]
            blocks.append(("heading", line.vy_pt, line.vx_pt, (level, line)))

        for tinfo in matched_tables[p_idx]:
            line_indices = [r[0] for r in tinfo["rows"]]
            if tinfo["captionLineIdx"] is not None:
                line_indices.append(tinfo["captionLineIdx"])
            top_line = plan.lines[min(line_indices)]
            blocks.append(("table", top_line.vy_pt, top_line.vx_pt, tinfo))

        # Group contiguous unclaimed visual lines into coherent body paragraphs
        unclaimed = [line for line in plan.lines if line.index not in claimed_lines[p_idx]]
        para_groups: list[list[_VisualLine]] = []
        for line in unclaimed:
            if not para_groups:
                para_groups.append([line])
                continue
            prev_line = para_groups[-1][-1]
            # Never merge across an intervening claimed heading/table line
            has_intervening_claimed = any(
                k in claimed_lines[p_idx] for k in range(prev_line.index + 1, line.index)
            )
            dy = line.vy_pt - prev_line.vy_pt
            max_fs = max(line.font_size, prev_line.font_size)
            same_font_size = abs(line.font_size - prev_line.font_size) <= 0.75
            same_margin = abs(line.vx_pt - prev_line.vx_pt) <= 1.5 * max_fs
            normal_leading = 0.0 <= dy <= 1.8 * max_fs
            if not has_intervening_claimed and same_font_size and same_margin and normal_leading:
                para_groups[-1].append(line)
            else:
                para_groups.append([line])

        for group in para_groups:
            blocks.append(("paragraph", group[0].vy_pt, group[0].vx_pt, group))

        # Native sticky notes join the page-local visual reading order (top-left of the note's
        # displayed rectangle); the stable sort keeps /Annots order for notes at the same spot.
        # On a page printed in a sideways or inverted direction the anchor is the top-left of
        # the note's rectangle as read, mapped with the same frame as the text.
        for note_plan in page_notes[p_idx]:
            note_x, note_y = note_plan.vx_pt, note_plan.vy_pt
            if plan.axes != _UPRIGHT_AXES and note_plan.corners_pt:
                dw_p, dh_p = plan.display_size
                mapped = [_to_readable(plan.axes, dw_p, dh_p, cx, cy) for cx, cy in note_plan.corners_pt]
                note_x = min(m[0] for m in mapped)
                note_y = min(m[1] for m in mapped)
            blocks.append(("note", note_y, note_x, note_plan))

        blocks.sort(key=lambda b: (b[1], b[2]))
        plan.blocks = blocks
        for kind, _, _, payload in blocks:
            if kind == "heading":
                global_heading_levels.append(payload[0])

    if global_heading_levels:
        if global_heading_levels[0] != 1:
            raise AccessibleExportRefusal(
                "INVALID_HEADING_HIERARCHY",
                f"First document heading must be level 1 (H1), got H{global_heading_levels[0]} "
                "(ISO 14289-1 clause 7.4.2).",
            )
        for prev_lvl, cur_lvl in zip(global_heading_levels, global_heading_levels[1:]):
            if cur_lvl > prev_lvl + 1:
                raise AccessibleExportRefusal(
                    "INVALID_HEADING_HIERARCHY",
                    f"Heading hierarchy skips from H{prev_lvl} to H{cur_lvl} (ISO 14289-1 clause 7.4.2).",
                )

    # 7. Validation complete — now safely mutate metadata, content streams, and structure tree!
    _write_document_metadata(pdf, doc_title, doc_lang)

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
    total_mcids = 0
    # Annotation /StructParent keys start after the per-page MCID keys (0..pages-1) and map
    # straight to their /Annot StructElem (a dictionary, never an MCID array).
    next_struct_key = len(pdf.pages)
    annotation_parents: list[tuple[int, Any]] = []

    for p_idx, page in enumerate(pdf.pages):
        plan = page_plans[p_idx]
        page.obj[Name("/Tabs")] = Name("/S")
        page.obj[Name("/StructParents")] = p_idx

        if not plan.blocks:
            _write_marked_content(pdf, page, plan, {}, {})
            parent_tree_nums.append(p_idx)
            parent_tree_nums.append(Array([]))
            continue

        sect = pdf.make_indirect(Dictionary(
            Type=Name("/StructElem"),
            S=Name("/Sect"),
            P=doc_elem,
            Pg=page.obj,
            T=reading_order[p_idx] if reading_order and p_idx < len(reading_order) else f"Page {p_idx + 1}",
            K=Array([]),
        ))
        declared_page_lang = (
            page_langs[p_idx] if page_langs and p_idx < len(page_langs) else None
        )
        if isinstance(declared_page_lang, str) and declared_page_lang.strip():
            sect[Name("/Lang")] = declared_page_lang.strip()
        sect_kids: Array = sect["/K"]

        # Build leaf items in reading order and map every TextOp -> owning LeafItem
        leaves_in_order: list[_LeafItem] = []
        op_to_leaf: dict[int, _LeafItem] = {}

        def register_leaf(leaf: _LeafItem) -> _LeafItem:
            leaves_in_order.append(leaf)
            for o in leaf.ops:
                op_to_leaf[o.inst_idx] = leaf
            return leaf

        for kind, _, _, payload in plan.blocks:
            if kind == "heading":
                level, line = payload
                leaf = register_leaf(_LeafItem(tag=Name(f"/H{level}"), ops=list(line.ops)))
                h_elem = pdf.make_indirect(Dictionary(
                    Type=Name("/StructElem"),
                    S=leaf.tag,
                    P=sect,
                    Pg=page.obj,
                ))
                leaf.elem = h_elem
                sect_kids.append(h_elem)

            elif kind == "paragraph":
                group_lines: list[_VisualLine] = payload
                p_ops = [o for ln in group_lines for o in ln.ops]
                leaf = register_leaf(_LeafItem(tag=Name("/P"), ops=p_ops))
                p_elem = pdf.make_indirect(Dictionary(
                    Type=Name("/StructElem"),
                    S=Name("/P"),
                    P=sect,
                    Pg=page.obj,
                ))
                leaf.elem = p_elem
                sect_kids.append(p_elem)

            elif kind == "note":
                note_plan = payload
                struct_key = next_struct_key
                next_struct_key += 1
                note_objr = Dictionary(Type=Name("/OBJR"), Pg=page.obj, Obj=note_plan.annot)
                if note_plan.popup is None:
                    annot_elem = pdf.make_indirect(Dictionary(
                        Type=Name("/StructElem"),
                        S=Name("/Annot"),
                        P=sect,
                        Pg=page.obj,
                        K=note_objr,
                    ))
                    annotation_parents.append((struct_key, annot_elem))
                else:
                    # One /Annot element holds the note /OBJR then the reciprocal popup /OBJR.
                    # The popup has its own /StructParent mapped to the same element, and the
                    # element's /Alt is the note's exact /Contents (ISO 14289-1 clause 7.18.1).
                    popup_key = next_struct_key
                    next_struct_key += 1
                    annot_elem = pdf.make_indirect(Dictionary(
                        Type=Name("/StructElem"),
                        S=Name("/Annot"),
                        P=sect,
                        Pg=page.obj,
                        Alt=note_plan.annot["/Contents"],
                        K=Array([
                            note_objr,
                            Dictionary(Type=Name("/OBJR"), Pg=page.obj, Obj=note_plan.popup),
                        ]),
                    ))
                    note_plan.popup[Name("/StructParent")] = popup_key
                    annotation_parents.append((struct_key, annot_elem))
                    annotation_parents.append((popup_key, annot_elem))
                note_plan.annot[Name("/StructParent")] = struct_key
                sect_kids.append(annot_elem)

            elif kind == "table":
                tinfo = payload
                tbl_dict = Dictionary(
                    Type=Name("/StructElem"),
                    S=Name("/Table"),
                    P=sect,
                    Pg=page.obj,
                    K=Array([]),
                )
                if tinfo["caption"]:
                    tbl_dict[Name("/T")] = tinfo["caption"]
                tbl_elem = pdf.make_indirect(tbl_dict)
                tbl_kids: Array = tbl_elem["/K"]

                def add_caption() -> None:
                    cap_idx = tinfo["captionLineIdx"]
                    if cap_idx is None:
                        return
                    cap_line = plan.lines[cap_idx]
                    cap_leaf = register_leaf(_LeafItem(tag=Name("/Caption"), ops=list(cap_line.ops)))
                    cap_elem = pdf.make_indirect(Dictionary(
                        Type=Name("/StructElem"),
                        S=Name("/Caption"),
                        P=tbl_elem,
                        Pg=page.obj,
                    ))
                    cap_leaf.elem = cap_elem
                    tbl_kids.append(cap_elem)

                if tinfo["captionPos"] == "before":
                    add_caption()

                for _, row_kind, cell_ops_list in tinfo["rows"]:
                    tr_elem = pdf.make_indirect(Dictionary(
                        Type=Name("/StructElem"),
                        S=Name("/TR"),
                        P=tbl_elem,
                        Pg=page.obj,
                        K=Array([]),
                    ))
                    tr_kids: Array = tr_elem["/K"]
                    for cell_ops in cell_ops_list:
                        if row_kind == "header":
                            cell_leaf = register_leaf(
                                _LeafItem(tag=Name("/TH"), ops=list(cell_ops), scope=Name("/Column"))
                            )
                            cell_elem = pdf.make_indirect(Dictionary(
                                Type=Name("/StructElem"),
                                S=Name("/TH"),
                                P=tr_elem,
                                Pg=page.obj,
                                A=Dictionary(O=Name("/Table"), Scope=Name("/Column")),
                            ))
                        else:
                            cell_leaf = register_leaf(_LeafItem(tag=Name("/TD"), ops=list(cell_ops)))
                            cell_elem = pdf.make_indirect(Dictionary(
                                Type=Name("/StructElem"),
                                S=Name("/TD"),
                                P=tr_elem,
                                Pg=page.obj,
                            ))
                        cell_leaf.elem = cell_elem
                        tr_kids.append(cell_elem)
                    tbl_kids.append(tr_elem)

                if tinfo["captionPos"] == "after":
                    add_caption()

                sect_kids.append(tbl_elem)

        # Decide wrap spans. A whole BT..ET block shares ONE MCID, so it may be wrapped only when
        # every member belongs to one leaf AND the members are a contiguous run of that leaf's
        # intended reading order, listed there in the same order as the content stream paints
        # them. A block painted lower line first, or one interleaved with another block, would
        # otherwise be read in stream order instead of reading order. Such blocks are tagged
        # per text operation inside BT..ET, which leaves the painted output untouched.
        leaf_reading_order: dict[int, list[_TextOp]] = {
            id(leaf): sorted(leaf.ops, key=lambda x: (x.vy_pt, x.vx_pt, x.inst_idx))
            for leaf in leaves_in_order
        }
        leaf_position: dict[int, dict[int, int]] = {
            key: {o.inst_idx: pos for pos, o in enumerate(ordered)}
            for key, ordered in leaf_reading_order.items()
        }
        bt_ops: dict[int, list[_TextOp]] = {}
        for leaf in leaves_in_order:
            for o in leaf.ops:
                bt_ops.setdefault(o.bt_idx, []).append(o)

        whole_bt_leaf: dict[int, _LeafItem] = {}
        artifact_bts = set(plan.cropped_ops.values())
        for bt_idx, ops_in_bt in bt_ops.items():
            owner_ids = {id(op_to_leaf[o.inst_idx]) for o in ops_in_bt}
            if len(owner_ids) != 1 or bt_idx not in plan.bt_et_spans or bt_idx in artifact_bts:
                continue
            owner = op_to_leaf[ops_in_bt[0].inst_idx]
            positions = [
                leaf_position[id(owner)][o.inst_idx]
                for o in sorted(ops_in_bt, key=lambda x: x.inst_idx)
            ]
            if positions == list(range(positions[0], positions[0] + len(positions))):
                whole_bt_leaf[bt_idx] = owner

        # Assign unique contiguous integer MCIDs 0..M-1 in strict reading order
        start_spans: dict[int, tuple[Name, int]] = {}
        end_spans: dict[int, int] = {}
        page_parent_elems: list[Any] = []
        emitted_whole_bts: set[int] = set()

        for leaf in leaves_in_order:
            for o in leaf_reading_order[id(leaf)]:
                if o.bt_idx in whole_bt_leaf:
                    if o.bt_idx in emitted_whole_bts:
                        continue
                    emitted_whole_bts.add(o.bt_idx)
                    s_idx = o.bt_idx
                    e_idx = plan.bt_et_spans[o.bt_idx]
                else:
                    s_idx = o.inst_idx
                    e_idx = o.inst_idx
                mcid = len(page_parent_elems)
                leaf.mcids.append(mcid)
                page_parent_elems.append(leaf.elem)
                start_spans[s_idx] = (leaf.tag, mcid)
                end_spans[e_idx] = mcid

            if len(leaf.mcids) == 1:
                leaf.elem[Name("/K")] = leaf.mcids[0]
            elif len(leaf.mcids) > 1:
                leaf.elem[Name("/K")] = Array(leaf.mcids)

        _write_marked_content(pdf, page, plan, start_spans, end_spans)

        doc_kids.append(sect)
        parent_tree_nums.append(p_idx)
        parent_tree_nums.append(Array(page_parent_elems))
        total_mcids += len(page_parent_elems)

    # Annotation keys follow every page key, so /Nums stays sorted ascending.
    for struct_key, annot_elem in annotation_parents:
        parent_tree_nums.append(struct_key)
        parent_tree_nums.append(annot_elem)

    tree[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=parent_tree_nums))
    tree[Name("/ParentTreeNextKey")] = next_struct_key
    tree[Name("/K")] = Array([doc_elem])
    pdf.Root[Name("/StructTreeRoot")] = tree

    return {
        "profile": PROFILE,
        "standard": STANDARD,
        "title": doc_title,
        "lang": doc_lang,
        "preservedExistingTree": False,
        "pageCount": len(pdf.pages),
        "mcidCount": total_mcids,
        "annotationCount": total_notes,
        "fontsVerifiedEmbedded": True,
        "complianceVerified": False,
    }


def _write_document_metadata(pdf: pikepdf.Pdf, doc_title: str, doc_lang: str) -> None:
    producer = "LedgerPDF Accessible Export"
    author = str(pdf.docinfo.get("/Author", "") or "").strip()
    creator = str(pdf.docinfo.get("/Creator", "") or "").strip()
    subject = str(pdf.docinfo.get("/Subject", "") or "").strip()

    pdf.docinfo[Name("/Title")] = doc_title
    pdf.docinfo[Name("/Producer")] = producer
    pdf.Root[Name("/Lang")] = doc_lang
    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)

    vp = pdf.Root.get("/ViewerPreferences")
    if not isinstance(vp, Dictionary):
        vp = Dictionary()
        pdf.Root[Name("/ViewerPreferences")] = vp
    vp[Name("/DisplayDocTitle")] = True

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    meta = Stream(
        pdf,
        _pdfua_xmp_packet(
            doc_title,
            doc_lang,
            producer,
            now_iso,
            author=author,
            creator=creator,
            subject=subject,
        ),
    )
    meta[Name("/Type")] = Name("/Metadata")
    meta[Name("/Subtype")] = Name("/XML")
    pdf.Root[Name("/Metadata")] = pdf.make_indirect(meta)


def validate_pdfua_structural(data: bytes) -> dict[str, Any]:
    """Deterministic ISO 14289-1 (PDF/UA-1) Matterhorn-subset structural checks.

    NOTE: Does NOT claim full PDF/UA-1 compliance without independent veraPDF validation.
    """
    checks: list[dict[str, Any]] = []
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        mark = pdf.Root.get("/MarkInfo")
        checks.append({
            "rule": "mark_info_marked",
            "passed": (
                isinstance(mark, Dictionary)
                and mark.get("/Marked") is True
                and mark.get("/Suspects") is not True
            ),
            "detail": "/MarkInfo /Marked must be true and /Suspects must not be true.",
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
            ua_xmp = "<pdfuaid:part>1</pdfuaid:part>" in xmp and "<dc:title>" in xmp
        checks.append({
            "rule": "xmp_pdfuaid_1",
            "passed": ua_xmp,
            "detail": "XMP metadata must declare pdfuaid:part=1 and dc:title.",
        })

        tree = pdf.Root.get("/StructTreeRoot")
        audit = _check_structure_and_content(pdf, tree)
        checks.append({
            "rule": "struct_tree_root",
            "passed": audit["hasTree"] and audit["roleMapErrors"] == 0,
            "detail": "/StructTreeRoot with non-empty /K and valid /RoleMap is required.",
        })
        all_tabs_s = all(p.obj.get("/Tabs") == Name("/S") for p in pdf.pages)
        checks.append({
            "rule": "pages_tabs_structure",
            "passed": all_tabs_s,
            "detail": "Every page must set /Tabs /S for structure reading order.",
        })
        checks.append({
            "rule": "no_untagged_content",
            "passed": audit["untaggedOps"] == 0 and audit["nestingErrors"] == 0,
            "detail": (
                f"{audit['untaggedOps']} untagged painting operator(s) and "
                f"{audit['nestingErrors']} marked-content nesting error(s) found."
            ),
        })
        checks.append({
            "rule": "mcid_parent_tree_consistent",
            "passed": audit["hasTree"] and len(audit["mcidErrors"]) == 0,
            "detail": (
                "; ".join(audit["mcidErrors"][:5])
                if audit["mcidErrors"]
                else f"All {audit['streamMcidCount']} MCID(s) match /ParentTree and /StructTreeRoot."
            ),
        })
        checks.append({
            "rule": "annotations_tagged",
            "passed": len(audit["annotationErrors"]) == 0,
            "detail": (
                "; ".join(audit["annotationErrors"][:12])
                if audit["annotationErrors"]
                else f"All {audit['annotationCount']} annotation(s) have one /OBJR, a unique "
                "/StructParent and a matching /ParentTree entry."
            ),
        })
        checks.append({
            "rule": "table_headers_have_scope",
            "passed": audit["badThScope"] == 0,
            "detail": f"{audit['badThScope']} table header(s) missing /Scope attribute.",
        })
        checks.append({
            "rule": "table_regularity",
            "passed": audit["irregularTables"] == 0,
            "detail": f"{audit['irregularTables']} irregular table structure issue(s) found.",
        })
        checks.append({
            "rule": "heading_hierarchy_valid",
            "passed": audit["headingErrors"] == 0,
            "detail": f"{audit['headingErrors']} heading hierarchy violation(s) found.",
        })

        fonts = _collect_pdf_fonts(pdf)
        unembedded = [f for f in fonts if not f["embedded"]]
        unmapped = [f for f in fonts if not f["hasUnicodeMap"]]
        checks.append({
            "rule": "all_fonts_embedded",
            "passed": len(unembedded) == 0,
            "detail": (
                f"{len(unembedded)} unembedded font(s): {', '.join(sorted({f['baseFont'] for f in unembedded}))}."
                if unembedded
                else f"All {len(fonts)} font reference(s) are embedded."
            ),
        })
        checks.append({
            "rule": "fonts_have_unicode_map",
            "passed": len(unmapped) == 0,
            "detail": (
                f"{len(unmapped)} font(s) missing Unicode map: {', '.join(sorted({f['baseFont'] for f in unmapped}))}."
                if unmapped
                else "All fonts provide Unicode character mappings."
            ),
        })

    return {
        "validator": "structural_iso14289_1_subset",
        "profile": PROFILE,
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
    }


_VERAPDF_UA1_PROFILE_RE = re.compile(r"PDF/UA-1(?![0-9])|14289-1", re.IGNORECASE)
# Each entry lists accepted aliases (legacy name first, then the name real veraPDF emits).
_VERAPDF_BATCH_FAILURE_KEYS = (
    ("failedToParse", "failedParsingJobs"),
    ("encrypted", "failedEncryptedJobs"),
    ("outOfMemory",),
    ("veraExceptions",),
)
_VERAPDF_DETAIL_COUNTERS = ("passedRules", "failedRules", "passedChecks", "failedChecks")


def _verapdf_unusable(error: str) -> dict[str, Any]:
    """Fail-closed parse result: the evidence cannot support a compliance claim."""
    return {
        "parsed": False,
        "compliant": False,
        "error": error,
        "failedClauses": [],
    }


def _verapdf_count(value: Any) -> int | None:
    """Return a non-negative JSON integer, or None for bool/float/str/null/negative values."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _verapdf_basename(name: str) -> str:
    return re.split(r"[\\/]", name)[-1]


def _verapdf_batch_error(batch: dict[str, Any], compliant: bool) -> str | None:
    """Cross-check optional batch-level validation tallies against the job verdict."""
    tallies = (
        (batch.get("validationReports"), "compliant", "nonCompliant", "failedJobs"),
        (batch.get("validationSummary"), "compliantPdfaCount", "nonCompliantPdfaCount", "failedJobCount"),
    )
    for block, ok_key, bad_key, fail_key in tallies:
        if not isinstance(block, dict):
            continue
        values: dict[str, int] = {}
        for key in (ok_key, bad_key, fail_key):
            if key not in block:
                continue
            count = _verapdf_count(block[key])
            if count is None:
                return f"veraPDF batch summary counter '{key}' is not a non-negative integer."
            values[key] = count
        for job_key in ("successfulJobCount", "totalJobCount"):
            if job_key not in block:
                continue
            job_count = _verapdf_count(block[job_key])
            if job_count is None:
                return f"veraPDF batch summary counter '{job_key}' is not a non-negative integer."
            if job_count != 1:
                return f"veraPDF batch summary counter '{job_key}' is {job_count}; expected exactly 1."
        if values.get(fail_key, 0) > 0:
            return "veraPDF batch summary reports a failed job."
        if ok_key in values and bad_key in values and values[ok_key] + values[bad_key] != 1:
            return "veraPDF batch summary tallies do not account for exactly one job."
        if compliant and (values.get(bad_key, 0) > 0 or values.get(ok_key, 1) != 1):
            return "veraPDF batch summary conflicts with the job compliance verdict."
        if not compliant and values.get(ok_key, 0) > 0:
            return "veraPDF batch summary conflicts with the job compliance verdict."
    return None


def parse_verapdf_json(
    raw: str,
    *,
    expected_item_name: str | None = None,
    expected_size: int | None = None,
    require_size: bool = False,
) -> dict[str, Any]:
    """Parse `veraPDF --flavour ua1 --format json` stdout into a deterministic summary.

    With `require_size=True` (live validation) the job must report an integer
    itemDetails.size equal to `expected_size`; a missing size never binds.

    Fails closed: `parsed` is True only when the report is a complete, internally
    consistent single-job PDF/UA-1 result. `compliant` is True only when every piece of
    evidence (verdict, aggregate counters, rule summaries, batch tallies) agrees.
    `expected_item_name` / `expected_size`, when given, bind the report to the exact
    file that was validated (itemDetails.name compared by basename, itemDetails.size).
    """
    if not isinstance(raw, str) or not raw.strip():
        return _verapdf_unusable("Empty veraPDF JSON output.")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        return _verapdf_unusable(f"Invalid veraPDF JSON: {exc}")
    report = payload.get("report") if isinstance(payload, dict) else None
    if not isinstance(report, dict):
        return _verapdf_unusable("veraPDF JSON missing top-level 'report' object.")

    batch = report.get("batchSummary")
    if not isinstance(batch, dict):
        return _verapdf_unusable("veraPDF JSON missing 'batchSummary' object.")
    for aliases in _VERAPDF_BATCH_FAILURE_KEYS:
        present = [key for key in aliases if key in batch]
        if not present:
            return _verapdf_unusable(f"veraPDF batch summary counter '{aliases[0]}' is missing or not a non-negative integer.")
        for key in present:
            count = _verapdf_count(batch[key])
            if count is None:
                return _verapdf_unusable(f"veraPDF batch summary counter '{key}' is missing or not a non-negative integer.")
            if count > 0:
                return _verapdf_unusable(f"veraPDF batch summary reports {key}={count}.")
    if "totalJobs" in batch:
        total_jobs = _verapdf_count(batch["totalJobs"])
        if total_jobs is None:
            return _verapdf_unusable("veraPDF batch summary counter 'totalJobs' is not a non-negative integer.")
        if total_jobs != 1:
            return _verapdf_unusable(f"veraPDF batch summary reports {total_jobs} jobs; expected exactly 1.")

    jobs = report.get("jobs")
    if not isinstance(jobs, list) or len(jobs) == 0:
        return _verapdf_unusable("veraPDF JSON contains no validation jobs.")
    if len(jobs) != 1:
        return _verapdf_unusable(f"veraPDF JSON contains {len(jobs)} validation jobs; expected exactly 1.")
    job = jobs[0]
    if not isinstance(job, dict):
        return _verapdf_unusable("veraPDF validation job is not an object.")

    if expected_item_name is not None or expected_size is not None:
        item = job.get("itemDetails")
        if not isinstance(item, dict):
            return _verapdf_unusable("veraPDF job is missing 'itemDetails', so the validated file cannot be confirmed.")
        if expected_item_name is not None:
            name = item.get("name")
            if not isinstance(name, str) or _verapdf_basename(name) != _verapdf_basename(expected_item_name):
                return _verapdf_unusable("veraPDF report names a different file than the one validated.")
        if expected_size is not None:
            if "size" in item or require_size:
                size = item.get("size")
                if isinstance(size, bool) or not isinstance(size, int) or size != expected_size:
                    return _verapdf_unusable("veraPDF report size is missing or does not match the validated file.")

    vr = job.get("validationResult")
    results = vr if isinstance(vr, list) else ([vr] if isinstance(vr, dict) else [])
    if not results:
        return _verapdf_unusable("veraPDF job has no validationResult.")
    if len(results) != 1:
        return _verapdf_unusable(f"veraPDF job has {len(results)} validation results; expected exactly 1.")
    res = results[0]
    if not isinstance(res, dict):
        return _verapdf_unusable("veraPDF validationResult is not an object.")

    profile_name = res.get("profileName")
    if not isinstance(profile_name, str) or not _VERAPDF_UA1_PROFILE_RE.search(profile_name):
        return _verapdf_unusable("veraPDF validation profile is missing or is not PDF/UA-1.")
    verdict = res.get("compliant")
    if not isinstance(verdict, bool):
        return _verapdf_unusable("veraPDF validationResult 'compliant' is missing or not a boolean.")
    end_status = res.get("jobEndStatus")
    if end_status is not None and str(end_status).lower() != "normal":
        return _verapdf_unusable(f"veraPDF job did not end normally ({end_status}).")
    statement = res.get("statement")
    if statement is not None:
        if not isinstance(statement, str):
            return _verapdf_unusable("veraPDF statement is not a string.")
        says_not = "not compliant" in statement.lower()
        says_ok = "compliant" in statement.lower() and not says_not
        if (verdict and says_not) or (not verdict and says_ok):
            return _verapdf_unusable("veraPDF statement conflicts with the compliance verdict.")

    details = res.get("details")
    if not isinstance(details, dict):
        return _verapdf_unusable("veraPDF validationResult is missing 'details' counters.")
    counters: dict[str, int] = {}
    for key in _VERAPDF_DETAIL_COUNTERS:
        count = _verapdf_count(details.get(key))
        if count is None:
            return _verapdf_unusable(f"veraPDF details counter '{key}' is missing or not a non-negative integer.")
        counters[key] = count
    if counters["passedRules"] + counters["failedRules"] == 0:
        return _verapdf_unusable("veraPDF evaluated no rules.")

    summaries = details.get("ruleSummaries", [])
    if summaries is None:
        summaries = []
    if not isinstance(summaries, list):
        return _verapdf_unusable("veraPDF ruleSummaries is not a list.")
    failed_clauses: list[dict[str, Any]] = []
    for summary in summaries:
        if not isinstance(summary, dict):
            return _verapdf_unusable("veraPDF ruleSummaries contains a non-object entry.")
        summary_failed = 0
        if "failedChecks" in summary:
            parsed_count = _verapdf_count(summary["failedChecks"])
            if parsed_count is None:
                return _verapdf_unusable("veraPDF rule summary failedChecks is not a non-negative integer.")
            summary_failed = parsed_count
        is_failed = (
            str(summary.get("ruleStatus", "")).upper() == "FAILED"
            or str(summary.get("status", "")).lower() == "failed"
            or summary_failed > 0
        )
        if is_failed:
            failed_clauses.append({
                "clause": str(summary.get("clause", "")),
                "testNumber": summary.get("testNumber"),
                "failedChecks": summary_failed,
                "description": str(summary.get("description", "")),
            })

    has_failures = counters["failedRules"] > 0 or counters["failedChecks"] > 0
    if verdict and (has_failures or failed_clauses):
        return _verapdf_unusable("veraPDF reports compliant=true but failures are recorded (conflicting evidence).")
    if not verdict and not (has_failures or failed_clauses):
        return _verapdf_unusable("veraPDF reports compliant=false with no recorded failures (conflicting evidence).")
    batch_error = _verapdf_batch_error(batch, verdict)
    if batch_error:
        return _verapdf_unusable(batch_error)

    return {
        "parsed": True,
        "compliant": verdict,
        "profileName": profile_name,
        "passedRules": counters["passedRules"],
        "failedRules": counters["failedRules"],
        "passedChecks": counters["passedChecks"],
        "failedChecks": counters["failedChecks"],
        "failedClauses": failed_clauses,
    }


_SOURCE_CHANGED_DETAIL = (
    "Source PDF changed during validation. Results describe only the original bytes "
    "(see source_sha256) and do not verify the file now on disk. Reload and validate again."
)


def _write_private_snapshot(raw: bytes) -> tuple[str, str]:
    """Write `raw` to a private, read-only file inside a new owner-only directory.

    The file gets a unique, unpredictable ASCII basename per invocation so a report from
    another run can never name this snapshot.
    """
    import os
    import secrets
    import shutil
    import tempfile

    directory = tempfile.mkdtemp(prefix="ua1-verify-")
    try:
        os.chmod(directory, 0o700)
        snapshot = os.path.join(directory, f"ua1-{secrets.token_hex(16)}.pdf")
        fd = os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.chmod(snapshot, 0o400)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return directory, snapshot


def _remove_private_snapshot(directory: str, snapshot: str | None) -> None:
    import os
    import shutil

    if snapshot:
        try:
            os.chmod(snapshot, 0o600)
        except OSError:
            pass
    shutil.rmtree(directory, ignore_errors=True)


def _scrub_private_paths(value: Any, replacements: list[tuple[str, str]]) -> Any:
    """Replace private snapshot paths (plain and JSON-escaped) in string evidence."""
    if not isinstance(value, str):
        return value
    forms: list[tuple[str, str]] = []
    for needle, label in replacements:
        if not needle:
            continue
        forms.append((needle, label))
        escaped = json.dumps(needle)[1:-1]
        if escaped != needle:
            forms.append((escaped, json.dumps(label)[1:-1]))
    for needle, label in sorted(forms, key=lambda pair: len(pair[0]), reverse=True):
        value = value.replace(needle, label)
    return value


def _snapshot_sha256(snapshot: str) -> str | None:
    try:
        return sha256(Path(snapshot).read_bytes()).hexdigest()
    except OSError:
        return None


def _run_pinned_verapdf(
    raw: bytes,
    digest: str,
    source_name: str,
) -> dict[str, Any]:
    """Run veraPDF ua1 against a private immutable snapshot of `raw`, never the caller's path."""
    import os

    directory: str | None = None
    snapshot: str | None = None
    try:
        directory, snapshot = _write_private_snapshot(raw)
        snapshot_name = os.path.basename(snapshot)
        real_dir = os.path.realpath(directory)
        replacements = [
            (snapshot, source_name),
            (os.path.join(real_dir, snapshot_name), source_name),
            (directory, "<private-snapshot>"),
            (real_dir, "<private-snapshot>"),
            (snapshot_name, source_name),
        ]
        try:
            independent = run_verapdf(snapshot, flavour="ua1")
        except Exception as exc:  # noqa: BLE001 - never surface a traceback carrying private paths
            independent = {
                "validator": "veraPDF",
                "flavour": "ua1",
                "status": "ERROR",
                "reason": f"veraPDF could not be run ({type(exc).__name__}).",
                "passed": None,
            }
        if not isinstance(independent, dict):
            independent = {
                "validator": "veraPDF",
                "flavour": "ua1",
                "status": "ERROR",
                "reason": "veraPDF returned no usable result.",
                "passed": None,
            }
        independent = dict(independent)
        independent.pop("validatedSha256", None)
        snapshot_intact = _snapshot_sha256(snapshot) == digest

        if independent.get("status") == "RAN":
            raw_report = independent.get("reportRaw")
            raw_report = raw_report if isinstance(raw_report, str) else ""
            parsed = parse_verapdf_json(
                raw_report,
                expected_item_name=snapshot_name,
                expected_size=len(raw),
                require_size=True,
            )
            exit_code = independent.get("exitCode")
            exit_ok = isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code == 0
            independent["parsedReport"] = parsed
            independent["passed"] = bool(
                exit_ok
                and snapshot_intact
                and parsed.get("parsed") is True
                and parsed.get("compliant") is True
                and parsed.get("failedRules") == 0
                and parsed.get("failedChecks") == 0
            )
            if snapshot_intact and parsed.get("parsed") is True:
                independent["validatedSha256"] = digest
            else:
                independent.pop("validatedSha256", None)
            if not snapshot_intact:
                independent["error"] = "Validation snapshot was modified during veraPDF run."
        for key in ("reportRaw", "stderr", "reason", "error"):
            if key in independent:
                independent[key] = _scrub_private_paths(independent[key], replacements)
        parsed_report = independent.get("parsedReport")
        if isinstance(parsed_report, dict) and isinstance(parsed_report.get("error"), str):
            parsed_report["error"] = _scrub_private_paths(parsed_report["error"], replacements)
        return independent
    except OSError:
        return {
            "validator": "veraPDF",
            "flavour": "ua1",
            "status": "ERROR",
            "reason": "Could not create a private validation snapshot.",
            "passed": None,
        }
    finally:
        if directory is not None:
            _remove_private_snapshot(directory, snapshot)


def validate_accessible_file(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise ValueError("Provide a PDF path to validate.")
    raw = Path(path).read_bytes()
    digest = sha256(raw).hexdigest()
    expected = command.get("expected_sha256")
    structural = validate_pdfua_structural(raw)

    if expected is not None and (not isinstance(expected, str) or expected.lower() != digest):
        return {
            "source_sha256": digest,
            "structuralValidation": structural,
            "independentValidator": {
                "validator": "veraPDF",
                "flavour": "ua1",
                "status": "NOT_RUN",
                "reason": "Source PDF changed since it was loaded; veraPDF was not run.",
                "passed": False,
            },
            "verifiedCompliant": False,
            "sourceChanged": True,
            "sourceChangeDetail": _SOURCE_CHANGED_DETAIL,
        }

    source_name = Path(path).name
    if not source_name or source_name in (".", ".."):
        source_name = "source.pdf"
    independent = _run_pinned_verapdf(raw, digest, source_name)

    try:
        current = sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        current = None
    source_changed = current != digest
    if source_changed:
        independent["snapshotPassed"] = independent.get("passed")
        if independent.get("status") == "RAN":
            independent["passed"] = False

    verified_compliant = bool(
        not source_changed
        and structural["passed"] is True
        and independent.get("status") == "RAN"
        and independent.get("passed") is True
    )
    result: dict[str, Any] = {
        "source_sha256": digest,
        "structuralValidation": structural,
        "independentValidator": independent,
        "verifiedCompliant": verified_compliant,
        "sourceChanged": source_changed,
    }
    if source_changed:
        result["currentSourceSha256"] = current
        result["sourceChangeDetail"] = _SOURCE_CHANGED_DETAIL
    return result
