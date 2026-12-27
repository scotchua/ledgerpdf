"""TrueType/OpenType/CFF inspection, composite glyph resolution, license checks, and subset extension."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import struct
import sys
from typing import Any, Callable, Iterator
import unicodedata
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String

from .cff_fonts import AccentedGlyph, CffFont, encloses_area, build_cid_subset, same_glyph
from .content_parser import _build_simple_encoding, inspect_font_resource
from .models import FontInfo, NativeEditRefusal

MAX_FONT_BYTES = 8_000_000
# An installed font can be far larger than one embedded in a PDF (Asian font collections).
MAX_REFERENCE_FONT_BYTES = 64_000_000
# Charstring work allowed for one CFF font inside a PDF, about half a second.
MAX_EMBEDDED_CFF_STEPS = 1_500_000
# Allow many pages of glyphs from a large installed face, with a fixed cost per cached face.
MAX_REFERENCE_CFF_STEPS = 12_000_000
MAX_REFERENCE_CFF_CACHE_BYTES = 64_000_000
# Glyph bytes and points looked at to tell which characters a PDF's TrueType font draws.
MAX_INK_CHECK_WORK = 2_000_000
MAX_REFERENCE_FILES = 3_000
MAX_COLLECTION_FACES = 64
MAX_TABLES = 64
MAX_GLYPHS = 65_535
MAX_CMAP_TABLES = 32
MAX_CMAP_CODES = 0x110000  # across all of a font's character tables
MAX_NAME_RECORDS = 1024
MAX_COMPOSITE_DEPTH = 16

# Final decimal precision (thousandths of an em) shared by measurement and CID /W, /DW serialization.
# Single-step rational rounding avoids double rounding and preserves source hmtx accuracy to 5e-5 em/1000.
CID_WIDTH_DECIMALS = 4


def _scale_advance_width_1000(
    advance_width: int,
    upem: int,
    *,
    decimals: int = CID_WIDTH_DECIMALS,
) -> tuple[float, int | Decimal]:
    """Scale a TrueType hmtx advanceWidth into 1000-unit PDF text space in one rounding step.

    Returns ``(float_width, pdf_number)`` at the same final decimal precision so
    in-memory measurement (``FontResolutionPlan.widths_1000``) and serialized PDF
    ``/W`` and ``/DW`` entries stay identical without double rounding.
    """
    scale = 10**decimals
    scaled = round(Fraction(advance_width * 1000 * scale, upem))
    if scaled % scale == 0:
        exact_int = scaled // scale
        return float(exact_int), exact_int
    sign = "-" if scaled < 0 else ""
    whole, frac = divmod(abs(scaled), scale)
    frac_str = f"{frac:0{decimals}d}".rstrip("0")
    dec = Decimal(f"{sign}{whole}.{frac_str}")
    return float(dec), dec


def _pdf_width_number(width_1000: float, *, decimals: int = CID_WIDTH_DECIMALS) -> int | Decimal:
    """Convert a width already quantized to ``decimals`` places into an exact PDF int or Decimal."""
    text = f"{width_1000:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if "." not in text:
        return int(text)
    return Decimal(text)

# Glyph flags in OpenType glyf composite records
_ARG_1_AND_2_ARE_WORDS = 0x0001
_ARGS_ARE_XY_VALUES = 0x0002
_WE_HAVE_A_SCALE = 0x0008
_MORE_COMPONENTS = 0x0020
_WE_HAVE_AN_X_AND_Y_SCALE = 0x0040
_WE_HAVE_A_TWO_BY_TWO = 0x0080
_WE_HAVE_INSTRUCTIONS = 0x0100

_CFF_FORMATS = ("cff", "type1c", "cidfonttype0c", "opentype")
# Set on a substitute font: the page font it stands in for. Text typed next to a substituted
# character starts from this font again, so one approval never spreads to later typing.
SUBSTITUTE_FOR_KEY = "/LedgerPDFSubstituteFor"

_UNEMBEDDABLE_LICENSES = ("restricted", "no-subsetting", "bitmap-only", "preview-print")


def _license_error_code(status: str) -> str:
    return {
        "no-subsetting": "FONT_LICENSE_NO_SUBSETTING",
        "bitmap-only": "FONT_LICENSE_BITMAP_ONLY",
        "preview-print": "FONT_LICENSE_PREVIEW_PRINT",
        "restricted": "FONT_LICENSE_RESTRICTED",
    }.get(status, "FONT_LICENSE_RESTRICTED")

# Minimal CFF standard strings count (0..390)
_CFF_STD_STRING_COUNT = 391


@dataclass(frozen=True)
class CffFontInfo:
    """Bounded inspection result for OpenType ('OTTO') or Type1C/CIDFontType0C streams."""

    format_kind: str  # "opentype-cff" | "type1c" | "cidfonttype0c"
    font_name: str
    is_cid: bool
    num_glyphs: int
    charset_sids: tuple[int, ...]
    default_width: float
    nominal_width: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "formatKind": self.format_kind,
            "fontName": self.font_name,
            "isCid": self.is_cid,
            "numGlyphs": self.num_glyphs,
            "defaultWidth": self.default_width,
            "nominalWidth": self.nominal_width,
        }


def _read_cff_index(data: bytes, offset: int) -> tuple[list[bytes], int]:
    if offset + 2 > len(data):
        raise ValueError("Truncated CFF INDEX")
    count = struct.unpack_from(">H", data, offset)[0]
    pos = offset + 2
    if count == 0:
        return [], pos
    if pos >= len(data):
        raise ValueError("Truncated CFF INDEX offSize")
    off_size = data[pos]
    pos += 1
    if not 1 <= off_size <= 4:
        raise ValueError("Invalid CFF offSize")
    needed = (count + 1) * off_size
    if pos + needed > len(data):
        raise ValueError("Truncated CFF INDEX offsets")
    offsets: list[int] = []
    for i in range(count + 1):
        chunk = data[pos + i * off_size : pos + (i + 1) * off_size]
        offsets.append(int.from_bytes(chunk, "big"))
    data_start = pos + needed - 1
    items: list[bytes] = []
    for a, b in zip(offsets, offsets[1:]):
        if a < 1 or b < a or data_start + b > len(data):
            raise ValueError("Invalid CFF INDEX offset bounds")
        items.append(data[data_start + a : data_start + b])
    return items, data_start + offsets[-1]


def _parse_cff_dict(blob: bytes) -> dict[int, list[int | float]]:
    """Decode a CFF DICT operand/operator sequence."""
    out: dict[int, list[int | float]] = {}
    stack: list[int | float] = []
    i = 0
    n = len(blob)
    while i < n:
        b0 = blob[i]
        if b0 <= 21:
            op = b0
            i += 1
            if op == 12 and i < n:
                op = (12 << 8) | blob[i]
                i += 1
            out[op] = list(stack)
            stack.clear()
        elif b0 == 28 and i + 2 < n:
            stack.append(struct.unpack_from(">h", blob, i + 1)[0])
            i += 3
        elif b0 == 29 and i + 4 < n:
            stack.append(struct.unpack_from(">i", blob, i + 1)[0])
            i += 5
        elif b0 == 30:
            i += 1
            nib_chars: list[str] = []
            nib_map = "0123456789.EE -E"
            done = False
            while i < n and not done:
                byte = blob[i]
                i += 1
                for nib in (byte >> 4, byte & 0x0F):
                    if nib == 0x0F:
                        done = True
                        break
                    if nib == 0x0C:
                        nib_chars.append("E-")
                    else:
                        nib_chars.append(nib_map[nib])
            try:
                stack.append(float("".join(nib_chars)))
            except ValueError:
                stack.append(0.0)
        elif 32 <= b0 <= 246:
            stack.append(b0 - 139)
            i += 1
        elif 247 <= b0 <= 250 and i + 1 < n:
            stack.append((b0 - 247) * 256 + blob[i + 1] + 108)
            i += 2
        elif 251 <= b0 <= 254 and i + 1 < n:
            stack.append(-(b0 - 251) * 256 - blob[i + 1] - 108)
            i += 2
        else:
            i += 1
    return out


def inspect_cff_bytes(data: bytes, format_kind: str = "type1c") -> CffFontInfo:
    """Inspect an OpenType CFF sfnt ('OTTO') or raw CFF/Type1C byte stream."""
    cff = data
    if data[:4] == b"OTTO":
        format_kind = "opentype-cff"
        if len(data) < 12:
            raise ValueError("Truncated OpenType header")
        num_tables = struct.unpack_from(">H", data, 4)[0]
        if not 1 <= num_tables <= MAX_TABLES or 12 + 16 * num_tables > len(data):
            raise ValueError("Invalid OpenType table directory")
        cff_slice: bytes | None = None
        for idx in range(num_tables):
            tag, _, off, length = struct.unpack_from(">4sIII", data, 12 + 16 * idx)
            if tag == b"CFF " and off + length <= len(data):
                cff_slice = data[off : off + length]
                break
        if cff_slice is None:
            raise ValueError("OTTO font lacks CFF table")
        cff = cff_slice

    if len(cff) < 4:
        raise ValueError("Truncated CFF stream")
    _major, _minor, hdr_size, _off_size = struct.unpack_from(">BBBB", cff, 0)
    if hdr_size < 4 or hdr_size > len(cff):
        raise ValueError("Invalid CFF header size")
    names, pos = _read_cff_index(cff, hdr_size)
    top_dicts, pos = _read_cff_index(cff, pos)
    _strings, pos = _read_cff_index(cff, pos)
    _gsubrs, pos = _read_cff_index(cff, pos)
    if not names or not top_dicts:
        raise ValueError("Empty CFF font")
    font_name = names[0].decode("latin-1", errors="replace")
    top = _parse_cff_dict(top_dicts[0])
    is_cid = (12 << 8 | 30) in top  # ROS operator
    charset_off = int(top[15][0]) if 15 in top and top[15] else 0
    charstrings_off = int(top[17][0]) if 17 in top and top[17] else 0
    if charstrings_off <= 0 or charstrings_off >= len(cff):
        raise ValueError("Missing CFF CharStrings INDEX")
    charstrings, _ = _read_cff_index(cff, charstrings_off)
    num_glyphs = len(charstrings)

    default_width = 0.0
    nominal_width = 0.0
    if 18 in top and len(top[18]) == 2:
        priv_size, priv_off = int(top[18][0]), int(top[18][1])
        if 0 < priv_off and priv_off + priv_size <= len(cff):
            priv = _parse_cff_dict(cff[priv_off : priv_off + priv_size])
            if 20 in priv and priv[20]:
                default_width = float(priv[20][0])
            if 21 in priv and priv[21]:
                nominal_width = float(priv[21][0])

    sids: list[int] = [0]
    if charset_off > 2 and charset_off < len(cff) and num_glyphs > 1:
        fmt = cff[charset_off]
        cpos = charset_off + 1
        if fmt == 0:
            while len(sids) < num_glyphs and cpos + 2 <= len(cff):
                sids.append(struct.unpack_from(">H", cff, cpos)[0])
                cpos += 2
        elif fmt == 1:
            while len(sids) < num_glyphs and cpos + 3 <= len(cff):
                first, n_left = struct.unpack_from(">HB", cff, cpos)
                cpos += 3
                for k in range(n_left + 1):
                    if len(sids) >= num_glyphs:
                        break
                    sids.append(first + k)
        elif fmt == 2:
            while len(sids) < num_glyphs and cpos + 4 <= len(cff):
                first, n_left = struct.unpack_from(">HH", cff, cpos)
                cpos += 4
                for k in range(n_left + 1):
                    if len(sids) >= num_glyphs:
                        break
                    sids.append(first + k)

    return CffFontInfo(
        format_kind=format_kind,
        font_name=font_name,
        is_cid=is_cid,
        num_glyphs=num_glyphs,
        charset_sids=tuple(sids),
        default_width=default_width,
        nominal_width=nominal_width,
    )


def _sfnt_checksum(data: bytes) -> int:
    pad = (-len(data)) % 4
    padded = data + (b"\x00" * pad)
    total = 0
    for i in range(0, len(padded), 4):
        total = (total + struct.unpack_from(">I", padded, i)[0]) & 0xFFFFFFFF
    return total


class TrueTypeFace:
    """Bounded TrueType sfnt reader supporting composite glyphs, cmaps, names, and OS/2 licensing."""

    _VERSIONS: tuple[bytes, ...] = (b"\x00\x01\x00\x00", b"true")
    _REQUIRED_TABLES: tuple[bytes, ...] = (b"head", b"hhea", b"maxp", b"hmtx", b"loca", b"glyf")

    def __init__(self, content: bytes, max_bytes: int = MAX_FONT_BYTES) -> None:
        if not 100 <= len(content) <= max_bytes:
            raise ValueError("Font program size out of bounds")
        if content[:4] not in self._VERSIONS:
            raise ValueError("Not a supported sfnt program")
        num_tables = struct.unpack_from(">H", content, 4)[0]
        if not 3 <= num_tables <= MAX_TABLES or 12 + 16 * num_tables > len(content):
            raise ValueError("Invalid sfnt table directory")
        tables: dict[bytes, tuple[int, int]] = {}
        for idx in range(num_tables):
            tag, _, off, length = struct.unpack_from(">4sIII", content, 12 + 16 * idx)
            if off > len(content) or length > len(content) - off:
                raise ValueError("Corrupt sfnt table bounds")
            tables[tag] = (off, length)
        for req in self._REQUIRED_TABLES:
            if req not in tables:
                raise ValueError(f"Missing required sfnt table {req.decode('latin-1')}")
        self.content = content
        self.tables = tables
        self._cmap_codes = 0
        self._cmap_subtables: dict[tuple[int, bool], dict[int, int]] = {}
        self._viewer_cmaps: tuple[dict[int, int], dict[int, int], dict[int, int]] | None = None

        head_off, head_len = tables[b"head"]
        if head_len < 54:
            raise ValueError("Short head table")
        self.upem = struct.unpack_from(">H", content, head_off + 18)[0]
        self.bbox = struct.unpack_from(">4h", content, head_off + 36)
        self.mac_style = struct.unpack_from(">H", content, head_off + 44)[0]
        loca_fmt = struct.unpack_from(">h", content, head_off + 50)[0]
        if not 16 <= self.upem <= 16384 or loca_fmt not in (0, 1):
            raise ValueError("Invalid head metadata")
        self.long_loca = loca_fmt == 1

        maxp_off, maxp_len = tables[b"maxp"]
        if maxp_len < 6:
            raise ValueError("Short maxp table")
        self.num_glyphs = struct.unpack_from(">H", content, maxp_off + 4)[0]
        if not 1 <= self.num_glyphs <= MAX_GLYPHS:
            raise ValueError("Invalid maxp glyph count")
        if b"loca" in tables and tables[b"loca"][1] < (self.num_glyphs + 1) * (4 if self.long_loca else 2):
            raise ValueError("Truncated loca table")

        hhea_off, hhea_len = tables[b"hhea"]
        if hhea_len < 36:
            raise ValueError("Short hhea table")
        self.ascender, self.descender, self.line_gap = struct.unpack_from(">3h", content, hhea_off + 4)
        self.num_hmetrics = struct.unpack_from(">H", content, hhea_off + 34)[0]
        if not 1 <= self.num_hmetrics <= self.num_glyphs:
            raise ValueError("Invalid hhea metric count")
        if tables[b"hmtx"][1] < 4 * self.num_hmetrics + 2 * (self.num_glyphs - self.num_hmetrics):
            raise ValueError("Truncated hmtx table")

        self.license_status, self.license_flags = self._parse_os2_license()
        self.family_name, self.subfamily_name, self.ps_name = self._parse_names()
        self.bundled_permissive_license: bool = False

    def table_bytes(self, tag: bytes) -> bytes | None:
        if tag not in self.tables:
            return None
        off, length = self.tables[tag]
        return self.content[off : off + length]

    def _parse_os2_license(self) -> tuple[str, int]:
        return self.license_from_os2(self.table_bytes(b"OS/2"))

    @staticmethod
    def license_from_os2(os2: bytes | None) -> tuple[str, int]:
        if not os2 or len(os2) < 10:
            return "unknown", 0
        fs_type = struct.unpack_from(">H", os2, 8)[0]
        low = fs_type & 0x000F
        # Most-restrictive embedding bit wins when multiple bits are set.
        if low & 0x0002:
            return "restricted", fs_type
        if fs_type & 0x0200:
            return "bitmap-only", fs_type
        if fs_type & 0x0100:
            return "no-subsetting", fs_type
        if low & 0x0004:
            return "preview-print", fs_type
        if low & 0x0008:
            return "editable", fs_type
        if low == 0:
            return "installable", fs_type
        return "unknown", fs_type

    def _parse_names(self) -> tuple[str, str, str]:
        return self.names_from_table(self.table_bytes(b"name"))

    @staticmethod
    def names_from_table(raw: bytes | None) -> tuple[str, str, str]:
        """Return (family, subfamily, PostScript name)."""
        if not raw or len(raw) < 6:
            return "", "", ""
        count, str_off = struct.unpack_from(">HH", raw, 2)
        if count > MAX_NAME_RECORDS or 6 + 12 * count > len(raw):
            return "", "", ""
        found: dict[tuple[int, int], str] = {}
        for i in range(count):
            pid, eid, _lid, nid, length, offset = struct.unpack_from(">6H", raw, 6 + 12 * i)
            if nid not in (1, 2, 4, 6):
                continue
            start = str_off + offset
            if start + length > len(raw):
                continue
            blob = raw[start : start + length]
            if pid in (0, 3):
                text = blob.decode("utf-16-be", errors="ignore")
            elif pid == 1:
                text = blob.decode("mac_roman", errors="ignore")
            else:
                continue
            if text:
                found[(nid, pid)] = text.strip()
        fam = found.get((1, 3)) or found.get((1, 1)) or ""
        sub = found.get((2, 3)) or found.get((2, 1)) or ""
        ps = found.get((6, 3)) or found.get((6, 1)) or ""
        return fam, sub, ps

    def advance_and_lsb(self, gid: int) -> tuple[int, int]:
        if not 0 <= gid < self.num_glyphs:
            return 0, 0
        hmtx_off = self.tables[b"hmtx"][0]
        if gid < self.num_hmetrics:
            return struct.unpack_from(">Hh", self.content, hmtx_off + 4 * gid)
        adv = struct.unpack_from(">H", self.content, hmtx_off + 4 * (self.num_hmetrics - 1))[0]
        lsb = struct.unpack_from(">h", self.content, hmtx_off + 4 * self.num_hmetrics + 2 * (gid - self.num_hmetrics))[0]
        return adv, lsb

    def glyph_bytes(self, gid: int) -> bytes:
        if not 0 <= gid < self.num_glyphs:
            return b""
        loca_off = self.tables[b"loca"][0]
        glyf_off, glyf_len = self.tables[b"glyf"]
        if self.long_loca:
            start, end = struct.unpack_from(">II", self.content, loca_off + 4 * gid)
        else:
            s, e = struct.unpack_from(">HH", self.content, loca_off + 2 * gid)
            start, end = s * 2, e * 2
        if start == end:
            return b""
        if start > end or end > glyf_len:
            raise ValueError(f"Invalid glyf offset for gid {gid}")
        return self.content[glyf_off + start : glyf_off + end]

    def is_composite(self, gid: int) -> bool:
        data = self.glyph_bytes(gid)
        if len(data) < 10:
            return False
        return struct.unpack_from(">h", data, 0)[0] < 0

    def composite_components(self, gid: int) -> list[int]:
        """Direct component GIDs referenced by a composite glyph."""
        return [comp_gid for comp_gid, _ in self.composite_records(gid)]

    def composite_records(self, gid: int) -> list[tuple[int, bytes]]:
        """Return [(component_gid, flags_and_transform_bytes)] for a composite glyph."""
        data = self.glyph_bytes(gid)
        if len(data) < 10:
            return []
        contours = struct.unpack_from(">h", data, 0)[0]
        if contours >= 0:
            return []
        pos = 10
        recs: list[tuple[int, bytes]] = []
        while pos + 4 <= len(data):
            flags, comp_gid = struct.unpack_from(">HH", data, pos)
            rec_start = pos
            pos += 4
            pos += 4 if (flags & _ARG_1_AND_2_ARE_WORDS) else 2
            if flags & _WE_HAVE_A_SCALE:
                pos += 2
            elif flags & _WE_HAVE_AN_X_AND_Y_SCALE:
                pos += 4
            elif flags & _WE_HAVE_A_TWO_BY_TWO:
                pos += 8
            if pos > len(data):
                raise ValueError(f"Truncated composite glyph record for gid {gid}")
            # Normalize out the GID bytes at [rec_start+2:rec_start+4] so flags+transform can be compared.
            rec_sig = data[rec_start : rec_start + 2] + data[rec_start + 4 : pos]
            recs.append((comp_gid, rec_sig))
            if not (flags & _MORE_COMPONENTS):
                break
        return recs

    def resolve_glyph_closure(self, initial_gids: set[int]) -> list[int]:
        """Return sorted unique GIDs including GID 0 (.notdef) and all transitive composite components."""
        seen: set[int] = set()
        seeds = sorted({0} | {g for g in initial_gids if 0 <= g < self.num_glyphs})
        stack: list[tuple[int, int]] = [(g, 0) for g in reversed(seeds)]
        while stack:
            gid, depth = stack.pop()
            if gid in seen:
                continue
            seen.add(gid)
            comps = self.composite_components(gid)
            if comps:
                if depth >= MAX_COMPOSITE_DEPTH:
                    raise NativeEditRefusal(
                        "FONT_COMPOSITE_DEPTH_EXCEEDED",
                        f"Composite glyph recursion depth exceeded {MAX_COMPOSITE_DEPTH} at GID {gid}.",
                    )
                for comp in comps:
                    if 0 <= comp < self.num_glyphs and comp not in seen:
                        stack.append((comp, depth + 1))
        return sorted(seen)

    def unicode_cmap(self) -> dict[int, int]:
        """Return {unicode_codepoint: gid} from best available Unicode cmap (formats 12, 4, 6, 0)."""
        cmap = self.table_bytes(b"cmap")
        if not cmap or len(cmap) < 4:
            return {}
        num_sub = struct.unpack_from(">H", cmap, 2)[0]
        if num_sub > MAX_CMAP_TABLES or 4 + 8 * num_sub > len(cmap):
            return {}
        subtables: list[tuple[int, int, int]] = []
        for i in range(num_sub):
            pid, eid, sub_off = struct.unpack_from(">HHI", cmap, 4 + 8 * i)
            if sub_off + 4 <= len(cmap):
                subtables.append((pid, eid, sub_off))

        def priority(item: tuple[int, int, int]) -> int:
            pid, eid, sub_off = item
            fmt = struct.unpack_from(">H", cmap, sub_off)[0]
            if (pid, eid) == (3, 10) or (pid, eid) == (0, 4):
                return 0 if fmt == 12 else 5
            if (pid, eid) == (3, 1) or (pid, eid) == (0, 3):
                return 1 if fmt == 4 else 6
            if pid == 0:
                return 2
            if (pid, eid) == (1, 0):
                return 8
            return 10

        subtables.sort(key=priority)
        merged: dict[int, int] = {}
        done: set[tuple[int, bool]] = set()
        for pid, eid, sub_off in subtables:
            is_mac = pid == 1 and eid == 0
            if (sub_off, is_mac) in done:
                continue
            done.add((sub_off, is_mac))
            fmt = struct.unpack_from(">H", cmap, sub_off)[0]
            parsed = self._cmap_subtable(cmap, sub_off, is_mac=is_mac)
            if parsed:
                for cp, gid in parsed.items():
                    merged.setdefault(cp, gid)
                if pid in (0, 3) and fmt in (4, 12):
                    # Format 12 or 4 Unicode table is authoritative; keep looking only for BMP/non-BMP complement
                    if fmt == 12:
                        break
        return merged

    def viewer_cmaps(self) -> tuple[dict[int, int], dict[int, int], dict[int, int]]:
        """Return ({code point: gid}, {Mac code: gid}, {symbol code: gid}), each from its own tables.

        A PDF viewer picks one of these tables for a simple font. Mixing them finds glyphs it won't draw.
        """
        if self._viewer_cmaps is None:
            self._viewer_cmaps = self._read_viewer_cmaps()
        return self._viewer_cmaps

    def _read_viewer_cmaps(self) -> tuple[dict[int, int], dict[int, int], dict[int, int]]:
        cmap = self.table_bytes(b"cmap")
        if not cmap or len(cmap) < 4:
            return {}, {}, {}
        num_sub = struct.unpack_from(">H", cmap, 2)[0]
        if num_sub > MAX_CMAP_TABLES or 4 + 8 * num_sub > len(cmap):
            return {}, {}, {}
        by_char: dict[int, int] = {}
        mac: dict[int, int] = {}
        symbol: dict[int, int] = {}
        done: set[tuple[int, int]] = set()
        for i in range(num_sub):
            pid, eid, sub_off = struct.unpack_from(">HHI", cmap, 4 + 8 * i)
            unicode_table = pid == 0 or (pid, eid) in ((3, 1), (3, 10))
            if not (unicode_table or (pid, eid) in ((3, 0), (1, 0))) or sub_off + 4 > len(cmap):
                continue
            target = by_char if unicode_table else mac if pid == 1 else symbol
            if (id(target), sub_off) in done:
                continue
            done.add((id(target), sub_off))
            for code, gid in self._cmap_subtable(cmap, sub_off).items():
                if pid == 3 and eid == 0 and 0xF000 <= code <= 0xF0FF:
                    code -= 0xF000
                if unicode_table or code <= 0xFF:
                    target.setdefault(code, gid)
        return by_char, mac, symbol

    def _cmap_subtable(self, cmap: bytes, off: int, *, is_mac: bool = False) -> dict[int, int]:
        """One table, read once. Several entries often share it, and a hostile font can repeat a big one."""
        key = (off, is_mac)
        if key not in self._cmap_subtables:
            fmt = struct.unpack_from(">H", cmap, off)[0]
            self._cmap_subtables[key] = self._parse_cmap_subtable(cmap, off, fmt, is_mac=is_mac)
        return self._cmap_subtables[key]

    def _parse_cmap_subtable(self, cmap: bytes, off: int, fmt: int, *, is_mac: bool = False) -> dict[int, int]:
        out: dict[int, int] = {}
        if self._cmap_codes >= MAX_CMAP_CODES:
            return out
        if fmt == 0 and off + 262 <= len(cmap):
            for code in range(256):
                gid = cmap[off + 6 + code]
                if gid:
                    ch = bytes([code]).decode("mac_roman", errors="ignore") if is_mac else chr(code)
                    if ch:
                        out[ord(ch)] = gid
        elif fmt == 4 and off + 14 <= len(cmap):
            length = struct.unpack_from(">H", cmap, off + 2)[0]
            if off + length > len(cmap):
                return out
            seg_count = struct.unpack_from(">H", cmap, off + 6)[0] // 2
            end_off = off + 14
            start_off = end_off + 2 * seg_count + 2
            delta_off = start_off + 2 * seg_count
            range_off = delta_off + 2 * seg_count
            if range_off + 2 * seg_count > off + length:
                return out
            total_mapped = 0
            for i in range(seg_count):
                end_c = struct.unpack_from(">H", cmap, end_off + 2 * i)[0]
                start_c = struct.unpack_from(">H", cmap, start_off + 2 * i)[0]
                delta = struct.unpack_from(">h", cmap, delta_off + 2 * i)[0]
                ro = struct.unpack_from(">H", cmap, range_off + 2 * i)[0]
                if start_c == 0xFFFF and end_c == 0xFFFF:
                    continue
                total_mapped += max(0, end_c - start_c + 1)
                self._cmap_codes += max(1, end_c - start_c + 1)
                if total_mapped > 0x20000:  # overlapping segments
                    return out
                for cp in range(start_c, end_c + 1):
                    if ro == 0:
                        gid = (cp + delta) & 0xFFFF
                    else:
                        idx_pos = range_off + 2 * i + ro + 2 * (cp - start_c)
                        if idx_pos + 2 > off + length:
                            break
                        val = struct.unpack_from(">H", cmap, idx_pos)[0]
                        gid = (val + delta) & 0xFFFF if val != 0 else 0
                    if gid and gid < self.num_glyphs:
                        out[cp] = gid
        elif fmt == 6 and off + 10 <= len(cmap):
            first, count = struct.unpack_from(">HH", cmap, off + 6)
            if off + 10 + 2 * count <= len(cmap):
                for i in range(count):
                    gid = struct.unpack_from(">H", cmap, off + 10 + 2 * i)[0]
                    if gid and gid < self.num_glyphs:
                        out[first + i] = gid
        elif fmt == 12 and off + 16 <= len(cmap):
            num_groups = struct.unpack_from(">I", cmap, off + 12)[0]
            if off + 16 + 12 * num_groups <= len(cmap):
                for i in range(num_groups):
                    self._cmap_codes += 1
                    if self._cmap_codes >= MAX_CMAP_CODES:
                        return out
                    start_c, end_c, start_gid = struct.unpack_from(">III", cmap, off + 16 + 12 * i)
                    if start_c > 0x10FFFF:
                        continue
                    end_c = min(end_c, 0x10FFFF)
                    if end_c < start_c or end_c - start_c > 65536:
                        continue
                    for idx, cp in enumerate(range(start_c, end_c + 1)):
                        gid = start_gid + idx
                        if gid < self.num_glyphs:
                            out[cp] = gid
                    self._cmap_codes += end_c - start_c
        return out


class OpenTypeCffFace(TrueTypeFace):
    """OpenType font whose glyphs are CFF charstrings. Names, licence and cmap read as for TrueType."""

    _VERSIONS = (b"OTTO",)
    _REQUIRED_TABLES = (b"head", b"hhea", b"maxp", b"hmtx", b"CFF ")

    def __init__(self, content: bytes, max_bytes: int = MAX_FONT_BYTES) -> None:
        super().__init__(content, max_bytes)
        if self.upem != 1000:
            raise ValueError("Unsupported CFF scaling")
        self.cff = CffFont(self.table_bytes(b"CFF ") or b"", MAX_REFERENCE_CFF_STEPS, MAX_REFERENCE_CFF_CACHE_BYTES)
        if not self.cff.standard_scaling:
            raise ValueError("Unsupported CFF scaling")


def _rewrite_composite_glyph(data: bytes, gid_map: dict[int, int]) -> bytes:
    """Rewrite component glyphIndex fields inside a composite glyf record."""
    if len(data) < 10:
        return data
    contours = struct.unpack_from(">h", data, 0)[0]
    if contours >= 0:
        return data
    buf = bytearray(data)
    pos = 10
    while pos + 4 <= len(buf):
        flags, old_gid = struct.unpack_from(">HH", buf, pos)
        new_gid = gid_map.get(old_gid, 0)
        struct.pack_into(">H", buf, pos + 2, new_gid)
        pos += 4
        pos += 4 if (flags & _ARG_1_AND_2_ARE_WORDS) else 2
        if flags & _WE_HAVE_A_SCALE:
            pos += 2
        elif flags & _WE_HAVE_AN_X_AND_Y_SCALE:
            pos += 4
        elif flags & _WE_HAVE_A_TWO_BY_TWO:
            pos += 8
        if not (flags & _MORE_COMPONENTS):
            break
    return bytes(buf)


def _build_cmap_table(char_to_gid: dict[int, int]) -> bytes:
    """Build a valid TrueType cmap table (Format 4 BMP, plus Format 12 if any codepoint > 0xFFFF)."""
    bmp_items = sorted((cp, gid) for cp, gid in char_to_gid.items() if 0 <= cp <= 0xFFFE)
    segments: list[tuple[int, int, int]] = []
    # Group contiguous codepoints with contiguous GIDs into Format 4 delta segments
    for cp, gid in bmp_items:
        if segments:
            s_start, s_end, s_delta = segments[-1]
            if cp == s_end + 1 and ((cp + s_delta) & 0xFFFF) == gid:
                segments[-1] = (s_start, cp, s_delta)
                continue
        segments.append((cp, cp, (gid - cp) & 0xFFFF))
    segments.append((0xFFFF, 0xFFFF, 1))
    seg_count = len(segments)
    seg_count_x2 = seg_count * 2
    max_pow2 = 1
    entry_sel = 0
    while max_pow2 * 2 <= seg_count:
        max_pow2 *= 2
        entry_sel += 1
    search_range = max_pow2 * 2
    range_shift = seg_count_x2 - search_range

    end_codes = b"".join(struct.pack(">H", s[1]) for s in segments)
    start_codes = b"".join(struct.pack(">H", s[0]) for s in segments)
    id_deltas = b"".join(struct.pack(">H", s[2]) for s in segments)
    id_ranges = b"\x00\x00" * seg_count
    fmt4_body = (
        struct.pack(">HHHH", seg_count_x2, search_range, entry_sel, range_shift)
        + end_codes
        + b"\x00\x00"
        + start_codes
        + id_deltas
        + id_ranges
    )
    fmt4_len = 6 + len(fmt4_body)
    fmt4 = struct.pack(">HHH", 4, fmt4_len, 0) + fmt4_body

    has_non_bmp = any(cp > 0xFFFF for cp in char_to_gid)
    if not has_non_bmp:
        # 2 subtable records (0,3) and (3,1) pointing to the same fmt4 subtable
        header = struct.pack(">HH", 0, 2)
        sub_off = 4 + 16
        records = struct.pack(">HHIHHI", 0, 3, sub_off, 3, 1, sub_off)
        return header + records + fmt4

    all_items = sorted((cp, gid) for cp, gid in char_to_gid.items() if 0 <= cp <= 0x10FFFF)
    groups: list[tuple[int, int, int]] = []
    for cp, gid in all_items:
        if groups:
            gs, ge, ggid = groups[-1]
            if cp == ge + 1 and gid == ggid + (cp - gs):
                groups[-1] = (gs, cp, ggid)
                continue
        groups.append((cp, cp, gid))
    fmt12_body = struct.pack(">I", len(groups)) + b"".join(
        struct.pack(">III", s, e, g) for s, e, g in groups
    )
    fmt12_len = 12 + len(fmt12_body)
    fmt12 = struct.pack(">HHII", 12, 0, fmt12_len, 0) + fmt12_body

    header = struct.pack(">HH", 0, 2)
    off4 = 4 + 16
    off12 = off4 + len(fmt4)
    records = struct.pack(">HHIHHI", 3, 1, off4, 3, 10, off12)
    return header + records + fmt4 + fmt12


def _is_embeddable(face: TrueTypeFace) -> bool:
    return face.license_status not in _UNEMBEDDABLE_LICENSES or (
        face.license_status == "preview-print" and face.bundled_permissive_license
    )


def _require_embeddable(face: TrueTypeFace) -> None:
    if not _is_embeddable(face):
        raise NativeEditRefusal(
            _license_error_code(face.license_status),
            f"Font '{face.family_name or face.ps_name}' restricts subsetting or embedding ({face.license_status}).",
            {"fontBase": face.ps_name or face.family_name, "licenseStatus": face.license_status},
        )


def build_truetype_subset(
    face: TrueTypeFace,
    required_chars: set[str],
    extra_gids: set[int] | None = None,
) -> tuple[bytes, dict[str, int], dict[int, float]]:
    """Build a valid, self-contained TrueType subset sfnt for the requested characters.

    Returns (sfnt_bytes, {char: new_gid}, {new_gid: width_1000_em}).
    """
    _require_embeddable(face)

    try:
        ucmap = face.unicode_cmap()
    except (ValueError, struct.error) as exc:
        raise NativeEditRefusal("FONT_CORRUPT_SUBSET", f"Corrupt font cmap: {exc}") from exc
    selected_orig_gids: set[int] = set(extra_gids or ())
    char_to_orig_gid: dict[str, int] = {}
    missing: list[str] = []
    for ch in sorted(required_chars):
        if len(ch) != 1:
            continue
        cp = ord(ch)
        gid = ucmap.get(cp)
        if gid is None or gid == 0:
            missing.append(ch)
            continue
        char_to_orig_gid[ch] = gid
        selected_orig_gids.add(gid)

    if missing:
        raise NativeEditRefusal(
            "FONT_GLYPH_UNAVAILABLE",
            f"Reference font '{face.family_name or face.ps_name}' lacks glyphs for: {''.join(missing[:12])}",
            {"missingChars": missing},
        )

    try:
        closure = face.resolve_glyph_closure(selected_orig_gids)
    except (ValueError, struct.error) as exc:
        raise NativeEditRefusal("FONT_CORRUPT_SUBSET", f"Corrupt font glyph closure: {exc}") from exc

    # GID 0 always maps to 0. If multiple required characters share an original GID,
    # allocate separate subset GID slots so Identity-H /ToUnicode stays unambiguous 1:1.
    gid_map: dict[int, int] = {old_gid: new_gid for new_gid, old_gid in enumerate(closure)}
    emission_orig_gids: list[int] = list(closure)
    used_new_gids: set[int] = set()
    char_to_new_gid: dict[str, int] = {}
    for ch in sorted(char_to_orig_gid):
        ogid = char_to_orig_gid[ch]
        ngid = gid_map[ogid]
        if ngid in used_new_gids:
            ngid = len(emission_orig_gids)
            emission_orig_gids.append(ogid)
        used_new_gids.add(ngid)
        char_to_new_gid[ch] = ngid
    cp_to_new_gid: dict[int, int] = {ord(ch): ngid for ch, ngid in char_to_new_gid.items()}

    # Build glyf + long loca + hmtx
    glyf_chunks: list[bytes] = []
    loca_offsets: list[int] = [0]
    hmtx_chunks: list[bytes] = []
    widths_1000: dict[int, float] = {}
    cur_off = 0
    for new_gid, old_gid in enumerate(emission_orig_gids):
        try:
            adv, lsb = face.advance_and_lsb(old_gid)
            raw_g = face.glyph_bytes(old_gid)
        except (ValueError, struct.error) as exc:
            raise NativeEditRefusal("FONT_CORRUPT_SUBSET", f"Corrupt glyph metrics/outline at GID {old_gid}: {exc}") from exc
        hmtx_chunks.append(struct.pack(">Hh", adv, lsb))
        widths_1000[new_gid], _ = _scale_advance_width_1000(adv, face.upem)
        if raw_g:
            raw_g = _rewrite_composite_glyph(raw_g, gid_map)
            pad = (-len(raw_g)) % 4
            raw_g = raw_g + (b"\x00" * pad)
            glyf_chunks.append(raw_g)
            cur_off += len(raw_g)
        loca_offsets.append(cur_off)

    glyf_bytes = b"".join(glyf_chunks) or b"\x00\x00\x00\x00"
    loca_bytes = b"".join(struct.pack(">I", o) for o in loca_offsets)
    hmtx_bytes = b"".join(hmtx_chunks)

    # Update maxp, hhea, head
    maxp_orig = bytearray(face.table_bytes(b"maxp") or b"\x00\x01\x00\x00\x00\x01")
    struct.pack_into(">H", maxp_orig, 4, len(emission_orig_gids))
    maxp_bytes = bytes(maxp_orig)

    hhea_orig = bytearray(face.table_bytes(b"hhea") or b"\x00" * 36)
    struct.pack_into(">H", hhea_orig, 34, len(emission_orig_gids))
    hhea_bytes = bytes(hhea_orig)

    head_orig = bytearray(face.table_bytes(b"head") or b"\x00" * 54)
    struct.pack_into(">I", head_orig, 8, 0)  # zero checkSumAdjustment
    struct.pack_into(">h", head_orig, 50, 1)  # indexToLocFormat = 1 (long)
    head_bytes = bytes(head_orig)

    cmap_bytes = _build_cmap_table(cp_to_new_gid)
    # Minimal post v3.0
    post_orig = face.table_bytes(b"post")
    if post_orig and len(post_orig) >= 32:
        post_bytes = struct.pack(">I", 0x00030000) + post_orig[4:32]
    else:
        post_bytes = struct.pack(">I", 0x00030000) + (b"\x00" * 28)

    tables_dict: dict[bytes, bytes] = {
        b"cmap": cmap_bytes,
        b"glyf": glyf_bytes,
        b"head": head_bytes,
        b"hhea": hhea_bytes,
        b"hmtx": hmtx_bytes,
        b"loca": loca_bytes,
        b"maxp": maxp_bytes,
        b"post": post_bytes,
    }
    for opt_tag in (b"OS/2", b"cvt ", b"fpgm", b"name", b"prep"):
        opt = face.table_bytes(opt_tag)
        if opt:
            tables_dict[opt_tag] = opt

    sorted_tags = sorted(tables_dict.keys())
    num_t = len(sorted_tags)
    entry_sel = 0
    max_pow2 = 1
    while max_pow2 * 2 <= num_t:
        max_pow2 *= 2
        entry_sel += 1
    search_range = max_pow2 * 16
    range_shift = num_t * 16 - search_range
    sfnt_hdr = struct.pack(">IHHHH", 0x00010000, num_t, search_range, entry_sel, range_shift)

    dir_entries: list[bytes] = []
    body_chunks: list[bytes] = []
    data_offset = 12 + 16 * num_t
    head_file_offset = 0
    for tag in sorted_tags:
        tdata = tables_dict[tag]
        csum = _sfnt_checksum(tdata)
        if tag == b"head":
            head_file_offset = data_offset
        dir_entries.append(struct.pack(">4sIII", tag, csum, data_offset, len(tdata)))
        pad = (-len(tdata)) % 4
        padded = tdata + (b"\x00" * pad)
        body_chunks.append(padded)
        data_offset += len(padded)

    sfnt_buf = bytearray(sfnt_hdr + b"".join(dir_entries) + b"".join(body_chunks))
    whole_sum = _sfnt_checksum(bytes(sfnt_buf))
    adj = (0xB1B0AFBA - whole_sum) & 0xFFFFFFFF
    struct.pack_into(">I", sfnt_buf, head_file_offset + 8, adj)

    return bytes(sfnt_buf), char_to_new_gid, widths_1000


def build_cff_subset(
    face: OpenTypeCffFace, required_chars: set[str], font_name: str
) -> tuple[bytes, dict[str, int], dict[int, float]]:
    """Build a CID-keyed CFF for the characters. Returns (cff_bytes, {char: cid}, {cid: width_1000})."""
    _require_embeddable(face)
    try:
        ucmap = face.unicode_cmap()
        chars = sorted(ch for ch in required_chars if len(ch) == 1)
        missing = [ch for ch in chars if not ucmap.get(ord(ch))]
        if missing:
            raise NativeEditRefusal(
                "FONT_GLYPH_UNAVAILABLE",
                f"Reference font '{face.family_name or face.ps_name}' lacks glyphs for: {''.join(missing[:12])}",
                {"missingChars": missing},
            )
        # One CID per character, even when two characters share a glyph, so extraction stays exact.
        gids = [0, *(ucmap[ord(ch)] for ch in chars)]
        widths = {}
        expanded_bytes = 0
        for cid, gid in enumerate(gids):
            glyph = face.cff.glyph(gid)
            expanded_bytes += len(glyph.charstring)
            if expanded_bytes > MAX_FONT_BYTES:
                raise ValueError("Expanded CFF subset is too large")
            widths[cid] = glyph.width
        data = build_cid_subset(face.cff, gids, font_name)
        if len(data) > MAX_FONT_BYTES:
            raise ValueError("Expanded CFF subset is too large")
    except (ValueError, OverflowError, struct.error) as exc:
        raise NativeEditRefusal("FONT_CORRUPT_SUBSET", f"The font could not be extended: {exc}") from exc
    return data, {ch: cid for cid, ch in enumerate(chars, start=1)}, widths


def _build_tounicode_stream(char_to_gid: dict[str, int]) -> bytes:
    """Create a complete Identity-H /ToUnicode CMap mapping 2-byte GIDs to UTF-16BE."""
    gid_to_char = sorted((gid, ch) for ch, gid in char_to_gid.items())
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    for i in range(0, len(gid_to_char), 100):
        chunk = gid_to_char[i : i + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for gid, ch in chunk:
            dst_hex = ch.encode("utf-16-be").hex().upper()
            lines.append(f"<{gid:04X}> <{dst_hex}>")
        lines.append("endbfchar")
    lines.extend(["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"])
    return "\n".join(lines).encode("ascii")


def embed_type0_subset(
    pdf: pikepdf.Pdf, face: TrueTypeFace, required_chars: set[str]
) -> tuple[pikepdf.Object, dict[str, int], dict[int, float]]:
    """Embed the characters from face, keeping its own outline format."""
    if not isinstance(face, OpenTypeCffFace):
        return embed_type0_truetype(pdf, face, required_chars)
    clean_ps = "".join(c for c in face.ps_name if c.isascii() and (c.isalnum() or c in "-_")) or "EmbeddedFont"
    seed = sha256(f"{clean_ps}|{''.join(sorted(required_chars))}".encode("utf-8")).hexdigest()
    full = "".join(chr(65 + int(c, 16)) for c in seed[:6]) + "+" + clean_ps
    cff_bytes, char_to_cid, widths_1000 = build_cff_subset(face, required_chars, full)
    program = Stream(pdf, zlib.compress(cff_bytes))
    program[Name("/Filter")] = Name("/FlateDecode")
    program[Name("/Subtype")] = Name("/CIDFontType0C")
    type0 = _type0_font(
        pdf, face, Name("/" + full), "/FontFile3", pdf.make_indirect(program), char_to_cid, widths_1000
    )
    return type0, char_to_cid, widths_1000


def embed_type0_truetype(
    pdf: pikepdf.Pdf,
    face: TrueTypeFace,
    required_chars: set[str],
    *,
    subset_tag: str | None = None,
    base_name_override: str | None = None,
) -> tuple[pikepdf.Object, dict[str, int], dict[int, float]]:
    """Embed a TrueType subset as a PDF /Type0 (/Identity-H) font with exact /W and /ToUnicode."""
    sfnt_bytes, char_to_gid, widths_1000 = build_truetype_subset(face, required_chars)
    raw_ps = base_name_override or face.ps_name or face.family_name or "EmbeddedSans"
    clean_ps = "".join(c for c in raw_ps if c.isalnum() or c in "-_") or "EmbeddedSans"
    tag = subset_tag or sha256(sfnt_bytes).hexdigest()[:6].upper()
    tag = "".join(chr(65 + (ord(c) % 26)) for c in tag.ljust(6, "A")[:6])
    full_name = Name(f"/{tag}+{clean_ps}")

    ff2_compressed = zlib.compress(sfnt_bytes)
    ff2 = Stream(pdf, ff2_compressed)
    ff2[Name("/Filter")] = Name("/FlateDecode")
    ff2[Name("/Length1")] = len(sfnt_bytes)
    ff2_ref = pdf.make_indirect(ff2)
    type0 = _type0_font(pdf, face, full_name, "/FontFile2", ff2_ref, char_to_gid, widths_1000)
    return type0, char_to_gid, widths_1000


def _type0_font(
    pdf: pikepdf.Pdf,
    face: TrueTypeFace,
    full_name: Name,
    program_key: str,
    program_ref: pikepdf.Object,
    char_to_gid: dict[str, int],
    widths_1000: dict[int, float],
) -> pikepdf.Object:
    scale = 1000.0 / face.upem
    bbox = [round(v * scale) for v in face.bbox]
    ascent = round(face.ascender * scale)
    descent = round(face.descender * scale)
    flags = 32  # Nonsymbolic
    if face.mac_style & 0x02:
        flags |= 64  # Italic

    italic_angle: float | int = -12 if (face.mac_style & 0x02) else 0
    post_tbl = face.table_bytes(b"post")
    if post_tbl and len(post_tbl) >= 8:
        fixed_italic = struct.unpack_from(">i", post_tbl, 4)[0]
        if fixed_italic != 0:
            italic_angle = round(fixed_italic / 65536.0, 2)
            if abs(italic_angle - round(italic_angle)) < 1e-6:
                italic_angle = int(round(italic_angle))

    cap_height = round(ascent * 0.72)
    os2_tbl = face.table_bytes(b"OS/2")
    if os2_tbl and len(os2_tbl) >= 90 and struct.unpack_from(">H", os2_tbl, 0)[0] >= 2:
        s_cap = struct.unpack_from(">h", os2_tbl, 88)[0]
        if s_cap > 0:
            cap_height = round(s_cap * scale)
    else:
        try:
            h_gid = face.unicode_cmap().get(ord("H"))
            if h_gid and b"glyf" in face.tables:
                hg = face.glyph_bytes(h_gid)
                if len(hg) >= 10:
                    y_max = struct.unpack_from(">h", hg, 8)[0]
                    if y_max > 0:
                        cap_height = round(y_max * scale)
        except (ValueError, struct.error):
            pass

    descriptor = pdf.make_indirect(
        Dictionary(
            Type=Name("/FontDescriptor"),
            FontName=full_name,
            Flags=flags,
            FontBBox=Array(bbox),
            ItalicAngle=italic_angle,
            Ascent=ascent,
            Descent=descent,
            CapHeight=cap_height,
            StemV=120 if (face.mac_style & 0x01) else 80,
        )
    )
    descriptor[Name(program_key)] = program_ref

    w_array: list[Any] = []
    for gid in sorted(widths_1000):
        w_array.append(gid)
        w_array.append(Array([_pdf_width_number(widths_1000[gid])]))

    is_truetype = program_key == "/FontFile2"
    cid_font = pdf.make_indirect(
        Dictionary(
            Type=Name("/Font"),
            Subtype=Name("/CIDFontType2" if is_truetype else "/CIDFontType0"),
            BaseFont=full_name,
            CIDSystemInfo=Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
            FontDescriptor=descriptor,
            DW=_pdf_width_number(widths_1000.get(0, 500.0)),
            W=Array(w_array),
        )
    )
    if is_truetype:
        cid_font[Name("/CIDToGIDMap")] = Name("/Identity")

    tounicode_stream = pdf.make_indirect(Stream(pdf, _build_tounicode_stream(char_to_gid)))

    type0 = pdf.make_indirect(
        Dictionary(
            Type=Name("/Font"),
            Subtype=Name("/Type0"),
            BaseFont=full_name,
            Encoding=Name("/Identity-H"),
            DescendantFonts=Array([cid_font]),
            ToUnicode=tounicode_stream,
        )
    )
    return type0


def encode_text_to_pdf_hex(text: str, char_to_gid: dict[str, int]) -> bytes:
    """Encode string into raw big-endian 2-byte GID bytes for Identity-H Tj/TJ."""
    out = bytearray()
    for ch in text:
        gid = char_to_gid.get(ch)
        if gid is None:
            raise NativeEditRefusal("FONT_GLYPH_UNAVAILABLE", f"Character {ch!r} is missing from the font subset.")
        out.extend(struct.pack(">H", gid))
    return bytes(out)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _bundled_font_paths() -> list[tuple[str, Path]]:
    paths: list[tuple[str, Path]] = []
    root = _repo_root()
    # 1. PyInstaller bundled reference fonts
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = Path(sys._MEIPASS) / "workpaper_engine" / "reference_fonts"
        if meipass.is_dir():
            for p in sorted(meipass.glob("*.ttf")):
                paths.append(("bundled-reference", p))
    # 2. pdfjs-dist LiberationSans standard fonts
    pdfjs_dir = root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts"
    if pdfjs_dir.is_dir():
        for name in (
            "LiberationSans-Regular.ttf",
            "LiberationSans-Bold.ttf",
            "LiberationSans-Italic.ttf",
            "LiberationSans-BoldItalic.ttf",
        ):
            p = pdfjs_dir / name
            if p.is_file():
                paths.append(("bundled-liberation", p))
    # 3. ReportLab Bitstream Vera Sans fonts
    try:
        import reportlab
        rl_dir = Path(reportlab.__file__).parent / "fonts"
        for name in ("Vera.ttf", "VeraBd.ttf", "VeraIt.ttf", "VeraBI.ttf"):
            p = rl_dir / name
            if p.is_file():
                paths.append(("bundled-vera", p))
    except Exception:
        pass
    return paths


def _system_font_paths() -> list[tuple[str, Path]]:
    home = Path.home()
    if sys.platform == "darwin":
        dirs = [
            home / "Library/Fonts",
            Path("/Library/Fonts"),
            Path("/System/Library/Fonts/Supplemental"),
            Path("/System/Library/Fonts"),
        ]
    elif os.name == "nt":
        dirs = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
        local = os.environ.get("LOCALAPPDATA")
        if local:
            dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    else:
        dirs = [home / ".local/share/fonts", home / ".fonts", Path("/usr/share/fonts"), Path("/usr/local/share/fonts")]
    found: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for d in dirs:
        # A folder that cannot be read is skipped; the rest are still searched.
        for root, subdirs, files in os.walk(d):
            subdirs.sort()
            for name in sorted(files):
                p = Path(root) / name
                if p.suffix.lower() in _FONT_SUFFIXES and str(p) not in seen:
                    seen.add(str(p))
                    found.append(("system-font", p))
                    if len(found) >= MAX_REFERENCE_FILES:
                        return found
    return found


def _norm_font_name(name: str) -> str:
    clean = name.split("+")[-1].lower()
    return "".join(c for c in clean if c.isalnum())


_FONT_SUFFIXES = frozenset({".ttf", ".otf", ".ttc", ".otc"})
_COLLECTION_ADDRESS_RE = re.compile(r"(?is)^(.+\.[to]tc)#(\d+)$")
_REFERENCE_TABLES = frozenset(
    {
        b"head", b"hhea", b"maxp", b"hmtx", b"cmap", b"name", b"OS/2", b"post",
        b"loca", b"glyf", b"cvt ", b"fpgm", b"prep", b"CFF ",
    }
)


def _read_at(fh: Any, offset: int, length: int) -> bytes:
    fh.seek(offset)
    data = fh.read(length)
    if len(data) != length:
        raise ValueError("Truncated font file")
    return data


def _sfnt_offsets(fh: Any) -> list[int]:
    """Start of each font in the file: one for a plain font, several for a collection."""
    head = _read_at(fh, 0, 12)
    if head[:4] != b"ttcf":
        return [0]
    count = struct.unpack_from(">I", head, 8)[0]
    if not 1 <= count <= MAX_COLLECTION_FACES:
        raise ValueError("Invalid font collection")
    return list(struct.unpack(f">{count}I", _read_at(fh, 12, 4 * count)))


def _sfnt_directory(fh: Any, offset: int) -> tuple[bytes, dict[bytes, tuple[int, int]]]:
    version, count = struct.unpack(">4sH", _read_at(fh, offset, 6))
    if version not in (b"\x00\x01\x00\x00", b"true", b"OTTO") or not 3 <= count <= MAX_TABLES:
        raise ValueError("Unsupported font file")
    raw = _read_at(fh, offset + 12, 16 * count)
    tables: dict[bytes, tuple[int, int]] = {}
    for i in range(count):
        tag, _csum, off, length = struct.unpack_from(">4sIII", raw, 16 * i)
        tables[tag] = (off, length)
    return version, tables


@lru_cache(maxsize=16)
def _load_face_cached(path_str: str) -> TrueTypeFace | None:
    """Load an installed font. "Name.ttc#2" is the third font in a collection."""
    match = _COLLECTION_ADDRESS_RE.match(path_str)
    path, index = (match.group(1), int(match.group(2))) if match else (path_str, 0)
    try:
        with open(path, "rb") as fh:
            version, tables = _sfnt_directory(fh, _sfnt_offsets(fh)[index])
            wanted = sorted(tag for tag in tables if tag in _REFERENCE_TABLES)
            if sum(tables[tag][1] for tag in wanted) > MAX_REFERENCE_FONT_BYTES:
                return None
            directory = struct.pack(">4sHHHH", version, len(wanted), 0, 0, 0)
            pos = 12 + 16 * len(wanted)
            chunks: list[bytes] = []
            for tag in wanted:
                off, length = tables[tag]
                directory += struct.pack(">4sIII", tag, 0, pos, length)
                chunks.append(_read_at(fh, off, length) + b"\x00" * (-length % 4))
                pos += len(chunks[-1])
        content = directory + b"".join(chunks)
        face_type = OpenTypeCffFace if version == b"OTTO" else TrueTypeFace
        return face_type(content, MAX_REFERENCE_FONT_BYTES + 4_096)
    except Exception:
        return None


@lru_cache(maxsize=1)
def discover_reference_fonts() -> list[tuple[str, Path, str, str]]:
    """Return [(source_kind, path, ps_name, family_sub)] for local fonts that allow embedding.

    Only names and licences are read here; a font is loaded when its name matches the PDF's.
    """
    out: list[tuple[str, Path, str, str]] = []
    seen_paths: set[str] = set()
    for kind, p in _bundled_font_paths() + _system_font_paths():
        rp = str(p)
        if rp in seen_paths:
            continue
        seen_paths.add(rp)
        try:
            with open(p, "rb") as fh:
                offsets = _sfnt_offsets(fh)
                for index, offset in enumerate(offsets):
                    _version, tables = _sfnt_directory(fh, offset)
                    if b"glyf" not in tables and b"CFF " not in tables:
                        continue
                    os2 = _read_at(fh, *tables[b"OS/2"]) if b"OS/2" in tables else None
                    if TrueTypeFace.license_from_os2(os2)[0] in _UNEMBEDDABLE_LICENSES:
                        continue
                    names = _read_at(fh, *tables[b"name"]) if b"name" in tables else None
                    family, sub, ps_name = TrueTypeFace.names_from_table(names)
                    address = Path(f"{rp}#{index}") if len(offsets) > 1 else p
                    out.append((kind, address, ps_name or p.stem, f"{family} {sub}".strip()))
        except (OSError, ValueError, struct.error):
            continue
    kind_rank = {"bundled-reference": 0, "bundled-liberation": 1, "bundled-vera": 2, "system-font": 3}
    out.sort(key=lambda item: (kind_rank.get(item[0], 9), item[2].lower(), str(item[1])))
    return out


@lru_cache(maxsize=4096)
def _installed_family(path_str: str) -> str:
    """Normalized family name of an installed font, without loading the font."""
    match = _COLLECTION_ADDRESS_RE.match(path_str)
    path, index = (match.group(1), int(match.group(2))) if match else (path_str, 0)
    try:
        with open(path, "rb") as fh:
            _version, tables = _sfnt_directory(fh, _sfnt_offsets(fh)[index])
            return _norm_font_name(TrueTypeFace.names_from_table(_read_at(fh, *tables[b"name"]))[0])
    except (OSError, ValueError, KeyError, IndexError, struct.error):
        return ""


def _matching_references(info: FontInfo) -> Iterator[tuple[Path, TrueTypeFace]]:
    """Installed fonts with the PDF font's name and outline format. The caller still proves the match."""
    wanted = _norm_font_name(info.family)
    if not wanted:
        return
    face_type = TrueTypeFace if info.embedded_format == "truetype" else OpenTypeCffFace
    for _kind, path, ps_name, family_sub in discover_reference_fonts():
        full_name = _norm_font_name(family_sub)
        if wanted not in (_norm_font_name(ps_name), full_name) and not (
            full_name.startswith(wanted) and wanted == _installed_family(str(path))
        ):
            continue
        face = _load_face_cached(str(path))
        if face is not None and type(face) is face_type:
            yield path, face


def _font_program_bytes(stream: Stream) -> bytes:
    """Decoded font file from a PDF, refused before it can expand past the size limit."""
    if stream.get(Name("/Filter")) == Name("/FlateDecode") and Name("/DecodeParms") not in stream:
        raw = stream.read_raw_bytes()
        data = b""
        decoder = zlib.decompressobj()
        try:
            data = decoder.decompress(raw, MAX_FONT_BYTES + 1)
        except zlib.error:
            # The PDF library repairs some damaged streams. Only a small one is worth trying.
            if len(raw) > MAX_FONT_BYTES // 1000:
                raise ValueError("Damaged font program") from None
            data = stream.read_bytes()
    elif len(stream.get_raw_stream_buffer()) > MAX_FONT_BYTES:
        raise ValueError("Font program is too large")
    else:
        data = stream.read_bytes()
    if len(data) > MAX_FONT_BYTES:
        raise ValueError("Font program is too large")
    return data


@lru_cache(maxsize=4)
def _embedded_face(data: bytes) -> TrueTypeFace:
    """Shared, since one edit looks at the same font several times and a page can give it many names."""
    return TrueTypeFace(data)


class _TrueTypeInk:
    """A bounded, reusable check of drawable outlines in one TrueType face."""

    def __init__(self, face: TrueTypeFace) -> None:
        self.face = face
        self._ink: dict[tuple[int, int], bool] = {}
        self._ink_work = 0
        self._spaces: set[int | None] | None = None

    def has_ink(
        self, gid: int, depth: int = 0, *, find_spaces: Callable[[], set[int | None]] | None = None
    ) -> bool:
        """Each glyph is looked at once per level, however often others are built from it."""
        known = self._ink.get((gid, depth))
        if known is None:
            data = self.face.glyph_bytes(gid)
            self._ink_work += len(data)
            contours = struct.unpack_from(">h", data)[0] if data else 0
            if contours > 0:
                # A few bytes can stand for many points.
                self._ink_work += struct.unpack_from(">H", data, 8 + 2 * contours)[0]
            if not data or depth > 5 or self._ink_work > MAX_INK_CHECK_WORK:
                known = False
            elif self.face.is_composite(gid):
                known = self._composite_ink(gid, depth, find_spaces)
            else:
                ends, _on_curve, xs, ys = _simple_outline(data)
                points = list(zip(xs, ys))
                starts = [0, *(end + 1 for end in ends)]
                # The renderer drops a glyph whose contours are out of order.
                known = all(a < b for a, b in zip(ends, ends[1:])) and any(
                    encloses_area(points[a:b]) for a, b in zip(starts, starts[1:])
                )
            self._ink[gid, depth] = known
        return known

    def _composite_ink(self, gid: int, depth: int, find_spaces: Callable[[], set[int | None]] | None) -> bool:
        inked = False
        flags = 0
        for part, record in self.face.composite_records(gid):
            flags = struct.unpack_from(">H", record)[0]
            scale = [v[0] for v in struct.iter_unpack(">h", record[6 if flags & _ARG_1_AND_2_ARE_WORDS else 4 :])]
            if len(scale) == 4:
                scale = [scale[0] * scale[3] - scale[1] * scale[2]]
            if all(scale) and self.has_ink(part, depth + 1, find_spaces=find_spaces):
                inked = True
            elif self.face.glyph_bytes(part) or part not in self._blank_spaces(find_spaces):
                return False
        return inked and not flags & _MORE_COMPONENTS

    def _blank_spaces(self, find_spaces: Callable[[], set[int | None]] | None) -> set[int | None]:
        if self._spaces is None:
            self._spaces = find_spaces() if find_spaces else {self.face.unicode_cmap().get(32)}
        return self._spaces


class _EmbeddedProgram:
    """The font program inside the PDF, with the rules that lead from a character code to its glyph."""

    def __init__(self, font_dict: Dictionary, info: FontInfo) -> None:
        self.info = info
        self.face: TrueTypeFace | None = None
        self.cff: CffFont | None = None
        self.license_status = "unknown"
        self._cid_to_gid: dict[int, int] | None = None
        self._cmaps: tuple[dict[int, int], dict[int, int], dict[int, int]] = ({}, {}, {})
        self._chars: dict[int, str] = {}
        self._mapped = True
        self._names: dict[int, str] = {}
        self._builtin: dict[int, int] = {}
        self._truetype_ink: _TrueTypeInk | None = None
        target = font_dict
        if info.is_cid:
            descs = font_dict.get(Name("/DescendantFonts"))
            if isinstance(descs, Array) and len(descs) >= 1 and isinstance(descs[0], Dictionary):
                target = descs[0]
        desc = target.get(Name("/FontDescriptor"))
        if not isinstance(desc, Dictionary):
            return
        flags = int(desc.get(Name("/Flags"), 0) or 0)
        encoding = font_dict.get(Name("/Encoding"))
        self._symbolic, self._nonsymbolic = bool(flags & 4), bool(flags & 32)
        self._encoded = encoding is not None
        self._differences = _difference_names(encoding)
        self._has_tounicode = isinstance(font_dict.get(Name("/ToUnicode")), Stream)
        if info.is_cid and info.encoding_name not in ("Identity-H", "Identity-V"):
            self._mapped = False
        tt_stream = desc.get(Name("/FontFile2"))
        cff_stream = desc.get(Name("/FontFile3"))
        if isinstance(tt_stream, Stream):
            self.face = _embedded_face(_font_program_bytes(tt_stream))
            self._truetype_ink = _TrueTypeInk(self.face)
            self.license_status = self.face.license_status
            c2g = target.get(Name("/CIDToGIDMap"))
            if info.is_cid and isinstance(c2g, Stream):
                raw = c2g.read_bytes()
                self._cid_to_gid = {i: struct.unpack_from(">H", raw, 2 * i)[0] for i in range(len(raw) // 2)}
            if not info.is_cid:
                self._cmaps = self.face.viewer_cmaps()
                self._mapped = any(self._cmaps)
                self._base, self._chars, _names = _build_simple_encoding(encoding, info.base_font)
        elif isinstance(cff_stream, Stream):
            data = _font_program_bytes(cff_stream)
            if data[:4] == b"OTTO":
                fh = BytesIO(data)
                _version, tables = _sfnt_directory(fh, 0)
                if b"OS/2" in tables:
                    self.license_status = TrueTypeFace.license_from_os2(_read_at(fh, *tables[b"OS/2"]))[0]
                data = _read_at(fh, *tables[b"CFF "])
            cff = CffFont(data, MAX_EMBEDDED_CFF_STEPS)
            if not info.is_cid and cff.is_cid:
                raise ValueError("Unsupported CFF encoding")
            if not info.is_cid:
                base, _table, names = _build_simple_encoding(encoding, info.base_font)
                self._builtin = cff.builtin_encoding() or {}
                if base is None and self._builtin:
                    # Without a named base, only /Differences overrides the font's own encoding.
                    names = _difference_names(encoding)
                self._names = names
            self.cff = cff

    @property
    def readable(self) -> bool:
        return self._mapped and (self.cff is not None or self.face is not None)

    def _simple_truetype_gid(self, code: int, ch: str) -> tuple[int | None, bool]:
        """(glyph the PDF renderer draws for this code, whether it is known to be this character).

        The renderer picks one table, by the font's flags and encoding. A code that table leaves out
        draws an empty box, whatever the other tables hold.
        """
        by_char, mac, symbol = self._cmaps
        named = self._chars.get(code, "\ufffd") if self._encoded else "\ufffd"
        named = _LIGATURES.get(named, named)
        if len(named) == 1 and named != "\ufffd":
            ch = named

        def for_char(char: str) -> int | None:
            if by_char:
                return by_char.get(ord(char)) if len(char) == 1 else None
            if mac:
                mac_code = char.encode("mac_roman", errors="ignore")
                return mac.get(mac_code[0]) if mac_code else None
            return symbol.get(code) if char.encode("cp1252", errors="ignore") == bytes([code]) else None

        if not self._nonsymbolic and (not self._encoded or self._differences):
            found = next((table for table in (symbol, mac, by_char) if table), {}).get(code)
            if self._has_tounicode:
                # Some viewers go by the names in /Differences here.
                return found, not (self._differences and by_char and for_char(ch) not in (None, found))
            return found, for_char(ch) == found
        if not self._encoded and self._symbolic:
            found = (by_char or mac).get(code)
            return found, self._has_tounicode or for_char(ch) == found
        if by_char or (mac and (self._nonsymbolic or not symbol)):
            # The renderer reads the code as Windows or Mac text by the tables a symbolic font has.
            drawn = ch
            if self._symbolic and code not in self._differences:
                if self._base == "WinAnsiEncoding" and not by_char and not symbol:
                    drawn = bytes([code]).decode("mac_roman")
                elif self._base == "MacRomanEncoding" and not mac:
                    drawn = bytes([code]).decode("cp1252", errors="ignore")
            found = for_char(drawn)
            agreed = self._nonsymbolic or not symbol or symbol.get(code) == found
            return found, agreed and for_char(ch) == found
        found = symbol.get(code)
        return found, self._has_tounicode or ch.encode("cp1252", errors="ignore") == bytes([code])

    def _lookup(self, code: int, ch: str) -> tuple[int | None, bool]:
        """(glyph drawn for this code or None, whether it is known to be this character)."""
        sure = True
        if self.cff is not None:
            if self.info.is_cid:
                gid = self.cff.gid_for_cid(code)
            elif code in self._names:
                gid = self.cff.gid_for_name(self._names[code])
            else:
                gid = self._builtin.get(code)
        elif self.face is None:
            return None, True
        elif self.info.is_cid:
            gid = code if self._cid_to_gid is None else self._cid_to_gid.get(code, code)
            if gid >= self.face.num_glyphs:
                return None, True
        else:
            gid, sure = self._simple_truetype_gid(code, ch)
        return gid or None, sure

    def gid(self, code: int, ch: str) -> int | None:
        """Glyph for this character, or None when the font has none or it can't be told which."""
        gid, sure = self._lookup(code, ch)
        return gid if sure else None

    def coded_glyphs(self) -> list[tuple[int, int, int]]:
        """[(PDF code, glyph, code point)] for every mapped glyph the PDF can draw."""
        codes = set(self.info.unicode_map)
        if self.cff is not None:
            if self.info.is_cid:
                encoded = self.cff.charset if self.cff.is_cid else range(self.cff.num_glyphs)
            else:
                encoded = self._names.keys() | self._builtin.keys()
            codes.update(encoded)
        found = []
        for code in codes:
            text = self.info.unicode_map.get(code, "\ufffd")
            ch = _LIGATURES.get(text, text)
            if len(ch) != 1:
                raise ValueError(f"Cannot match the glyph for PDF code {code}")
            gid, sure = self._lookup(code, ch)
            if gid is None:
                continue
            if not sure or ch == "\ufffd":
                raise ValueError(f"Cannot match the glyph for PDF code {code}")
            found.append((code, gid, ord(ch)))
        return found

    def has_ink(self, gid: int) -> bool:
        if self.cff is not None:
            try:
                return self.cff.glyph(gid).has_area
            except AccentedGlyph as accented:
                # It can't be compared or copied, but it is drawn when both of its parts are.
                gids = [self.cff.gid_for_standard_code(code) for code in accented.parts]
                return all(part and self.cff.glyph(part).has_area for part in gids)
        return self._truetype_ink is not None and self._truetype_ink.has_ink(gid, find_spaces=self._space_glyphs)

    def _space_glyphs(self) -> set[int | None]:
        """Some fonts build a character from a drawn part and their blank space."""
        assert self.face is not None
        return {table.get(32) for table in self.face.viewer_cmaps()[:2]} | {
            self.gid(code, ch) for code, ch in self.info.unicode_map.items() if ch == " "
        }

    def draws(self, code: int, ch: str) -> bool:
        """True only when the font is known to draw this character for this code."""
        gid = self.gid(code, ch)
        if gid is None:
            return False
        try:
            return ch.isspace() or self.has_ink(gid)
        except (ValueError, IndexError, struct.error):
            # A damaged glyph may leave a gap on the page.
            return False


_LIGATURES = {"ff": "\ufb00", "fi": "\ufb01", "fl": "\ufb02", "ffi": "\ufb03", "ffl": "\ufb04"}


def _difference_names(encoding: Any) -> dict[int, str]:
    names: dict[int, str] = {}
    diffs = encoding.get(Name("/Differences")) if isinstance(encoding, Dictionary) else None
    code = 0
    for item in diffs if isinstance(diffs, Array) else ():
        if isinstance(item, Name):
            names[code] = str(item).lstrip("/")
            code += 1
        else:
            code = int(item)
    return names


def _parse_embedded(font_dict: Dictionary, info: FontInfo) -> _EmbeddedProgram | None:
    try:
        return _EmbeddedProgram(font_dict, info)
    except (ValueError, KeyError, TypeError, struct.error, pikepdf.PdfError):
        return None


def _open_embedded(font_dict: Dictionary, info: FontInfo) -> _EmbeddedProgram | None:
    program = _parse_embedded(font_dict, info)
    return program if program is not None and program.readable else None


def _simple_outline(data: bytes) -> tuple[Any, ...]:
    """End points, on-curve flags and coordinates of a simple glyph, without its hinting program."""
    contours = struct.unpack_from(">h", data, 0)[0]
    if contours < 0:
        raise ValueError("Not a simple glyph")
    ends = struct.unpack_from(f">{contours}H", data, 10)
    pos = 10 + 2 * contours
    pos += 2 + struct.unpack_from(">H", data, pos)[0]
    count = ends[-1] + 1 if ends else 0
    flags: list[int] = []
    while len(flags) < count:
        flag = data[pos]
        pos += 1
        flags.append(flag)
        if flag & 8:
            flags.extend([flag] * data[pos])
            pos += 1
    if len(flags) != count:
        raise ValueError("Corrupt glyph flags")
    axes: list[tuple[int, ...]] = []
    for short, same in ((2, 16), (4, 32)):
        value = 0
        values: list[int] = []
        for flag in flags:
            if flag & short:
                value += data[pos] if flag & same else -data[pos]
                pos += 1
            elif not flag & same:
                value += struct.unpack_from(">h", data, pos)[0]
                pos += 2
            values.append(value)
        axes.append(tuple(values))
    return ends, tuple(f & 1 for f in flags), axes[0], axes[1]


def _names_agree(info: FontInfo, ref_face: TrueTypeFace) -> bool:
    wanted = _norm_font_name(info.family)
    return wanted in {
        _norm_font_name(ref_face.ps_name),
        _norm_font_name(f"{ref_face.family_name}{ref_face.subfamily_name}"),
    } or (wanted == _norm_font_name(ref_face.family_name) and not info.is_bold and not info.is_italic)


def _reference_pairs(pairs: list[tuple[int, int]], ref_ucmap: dict[int, int]) -> list[tuple[int, int, int]]:
    """[(embedded glyph, reference glyph, code point)] covering every embedded glyph.

    One glyph can stand for several characters (space and no-break space), and the reference may list
    only some of them. A glyph the reference lists under none of its characters is not proven.
    """
    known = [(gid, ref_ucmap[cp], cp) for gid, cp in pairs if ref_ucmap.get(cp)]
    proven = {gid for gid, _ref, _cp in known}
    for gid, cp in pairs:
        if gid not in proven:
            raise ValueError(f"Reference lacks U+{cp:04X}")
    return known


def _unused_simple_aliases(pdf: pikepdf.Pdf, font: Dictionary, candidates: set[int]) -> bool:
    """Prove padded width slots unused. Count text in every font on pages sharing this one."""
    if font.objgen == (0, 0) or len(pdf.pages) > 512:
        return False
    seen = False
    try:
        for page in pdf.pages:
            if not any(f.objgen == font.objgen for _, f in _read_page_fonts(page.obj).values()):
                continue
            seen = True
            for args, op in pikepdf.parse_content_stream(page):
                name = str(op)
                if name == "Do":  # A nested form may use inherited resources.
                    return False
                if name not in ("Tj", "TJ", "'", '"'):
                    continue
                items = args[0] if name == "TJ" else [args[-1]]
                for item in items:
                    if isinstance(item, String) and not candidates.isdisjoint(bytes(item)):
                        return False
    except (pikepdf.PdfError, ValueError, TypeError, IndexError, AttributeError):
        return False
    return seen


def _verify_cff_subset(
    program: _EmbeddedProgram, ref_face: OpenTypeCffFace, pdf: pikepdf.Pdf | None, font: Dictionary
) -> tuple[bool, str]:
    """Every mapped glyph must have the reference glyph's advance and drawn outline."""
    assert program.cff is not None
    if not program.cff.standard_scaling:
        return False, "Unsupported CFF scaling"
    checked = inked = 0
    try:
        coded = program.coded_glyphs()
        padded: set[int] = set()
        for code, gid, _cp in coded:
            # Simple font width arrays cover FirstChar through LastChar. Encoding aliases outside
            # this range do not have their own entry. CID fonts can use DW for any mapped code.
            if not program.info.is_cid and program.info.widths and code not in program.info.widths:
                continue
            pdf_width = program.info.widths.get(code, program.info.missing_width)
            # PDF writers can round to whole units in 1000-unit text space.
            if abs(pdf_width - program.cff.glyph(gid).width) > 0.5:
                if not program.info.is_cid and pdf_width == 0 and any(
                    other != code and other_gid == gid and program.info.widths.get(other, 0) > 0
                    for other, other_gid, _ in coded
                ):
                    padded.add(code)
                    continue
                return False, f"PDF advance mismatch for code {code}"
        if padded and (pdf is None or not _unused_simple_aliases(pdf, font, padded)):
            return False, "Cannot verify zero-width PDF aliases"
        for gid, ref_gid, cp in _reference_pairs([(gid, cp) for _code, gid, cp in coded], ref_face.unicode_cmap()):
            glyph = program.cff.glyph(gid)
            if not same_glyph(glyph, ref_face.cff.glyph(ref_gid)):
                return False, f"Outline/advance mismatch for U+{cp:04X}"
            checked += 1
            inked += bool(glyph.outline)
    except ValueError as exc:
        return False, str(exc)
    if not inked:
        return False, "Subset contains no verifiable non-empty glyph outlines"
    return True, f"Verified {checked} glyphs ({inked} non-empty) against {ref_face.ps_name or ref_face.family_name}"


def verify_subset_against_reference(
    font_dict: Dictionary,
    font_info: FontInfo,
    ref_face: TrueTypeFace,
    *, pdf: pikepdf.Pdf | None = None,
) -> tuple[bool, str]:
    """Prove whether the subset in font_dict genuinely derives from ref_face.

    Requires:
      1. Reference font license permits subsetting/embedding.
      2. Normalized PostScript/family name matches (ignoring 6-letter subset tag).
      3. unitsPerEm matches identically.
      4. Every mapped glyph matches the reference advance. For visible TrueType glyphs, the
         side bearing and outline must also match. A CFF subset is compared by running both charstrings.
    """
    if not _is_embeddable(ref_face):
        return False, f"Reference license is {ref_face.license_status}"

    if not _names_agree(font_info, ref_face):
        return False, f"Name mismatch ({font_info.family} vs {ref_face.ps_name})"

    if isinstance(ref_face, OpenTypeCffFace):
        program = _open_embedded(font_dict, font_info)
        if program is None or program.cff is None:
            return False, "No readable CFF program"
        if program.license_status in _UNEMBEDDABLE_LICENSES:
            return False, f"Embedded license is {program.license_status}"
        return _verify_cff_subset(program, ref_face, pdf, font_dict)

    target_dict = font_dict
    if font_info.is_cid:
        descs = font_dict.get(Name("/DescendantFonts"))
        if isinstance(descs, Array) and len(descs) >= 1 and isinstance(descs[0], Dictionary):
            target_dict = descs[0]
    desc = target_dict.get(Name("/FontDescriptor"))
    if not isinstance(desc, Dictionary) or Name("/FontFile2") not in desc:
        return False, "No FontFile2 TrueType stream"
    ff2 = desc.get(Name("/FontFile2"))
    if not isinstance(ff2, Stream):
        return False, "FontFile2 is not a stream"

    try:
        sub_face = TrueTypeFace(_font_program_bytes(ff2))
    except Exception as exc:
        return False, f"Corrupt embedded TrueType stream: {exc}"

    if sub_face.upem != ref_face.upem:
        return False, f"unitsPerEm mismatch ({sub_face.upem} vs {ref_face.upem})"

    ref_ucmap = ref_face.unicode_cmap()

    def _glyph_matches(sub_gid: int, ref_gid: int, depth: int = 0) -> tuple[bool, bool]:
        if depth > MAX_COMPOSITE_DEPTH:
            return False, False
        s_adv, s_lsb = sub_face.advance_and_lsb(sub_gid)
        r_adv, r_lsb = ref_face.advance_and_lsb(ref_gid)
        if s_adv != r_adv:
            return False, False
        s_bytes = sub_face.glyph_bytes(sub_gid)
        r_bytes = ref_face.glyph_bytes(ref_gid)
        if not s_bytes and not r_bytes:
            return True, False
        # The bearing positions the ink even when the glyph outline and advance agree.
        if not s_bytes or not r_bytes or s_lsb != r_lsb:
            return False, False
        if not sub_face.is_composite(sub_gid) and not ref_face.is_composite(ref_gid):
            # Ignore trailing zero-padding differences, and hinting a PDF writer removed
            same = s_bytes.rstrip(b"\x00") == r_bytes.rstrip(b"\x00")
            return same or _simple_outline(s_bytes) == _simple_outline(r_bytes), True
        if sub_face.is_composite(sub_gid) and ref_face.is_composite(ref_gid):
            s_recs = sub_face.composite_records(sub_gid)
            r_recs = ref_face.composite_records(ref_gid)
            if len(s_recs) != len(r_recs):
                return False, False
            any_outline = False
            for (sc, s_sig), (rc, r_sig) in zip(s_recs, r_recs):
                if s_sig != r_sig:
                    return False, False
                ok_c, has_out = _glyph_matches(sc, rc, depth + 1)
                if not ok_c:
                    return False, False
                any_outline = any_outline or has_out
            return True, any_outline
        return False, False

    def _check(pairs: list[tuple[int, int]]) -> tuple[bool, str]:
        checked = inked = 0
        try:
            known = _reference_pairs(pairs, ref_ucmap)
        except ValueError as exc:
            return False, str(exc)
        for sgid, rgid, cp in known:
            ok_g, has_out = _glyph_matches(sgid, rgid)
            if not ok_g:
                return False, f"Outline/metrics mismatch for U+{cp:04X}"
            checked += 1
            inked += has_out
        if not inked:
            return False, "Subset contains no verifiable non-empty glyph outlines"
        return True, (
            f"Verified {checked} glyphs ({inked} non-empty) against {ref_face.ps_name or ref_face.family_name}"
        )

    try:
        sub_ucmap = sub_face.unicode_cmap()
        listed = [(gid, cp) for cp, gid in sub_ucmap.items() if gid]
        program = _open_embedded(font_dict, font_info)
        used = [(gid, cp) for _code, gid, cp in program.coded_glyphs()] if program is not None else []
        result = _check(listed) if listed else (False, "Subset has neither sfnt cmap nor CID mapping")
        if result[0]:
            # The font's own table can leave out glyphs the page uses, so those must match as well.
            return _check(listed + used)
        if used:
            # PDF writers often strip or renumber the font's own table. The codes the PDF uses,
            # with the text they stand for, are then the reliable list.
            by_code = _check(used)
            result = by_code if by_code[0] else result
        return result
    except (ValueError, IndexError, struct.error) as exc:
        return False, f"Not proven: {exc}"


def get_bundled_font_face(family: str = "Liberation Sans", bold: bool = False, italic: bool = False) -> TrueTypeFace:
    """Return a bundled Liberation Sans or Bitstream Vera Sans TrueTypeFace."""
    norm = _norm_font_name(family)
    root = _repo_root()
    is_bundled_vera = False
    if norm in ("bitstreamverasans", "verasans", "vera"):
        try:
            import reportlab
        except ImportError as exc:
            raise NativeEditRefusal("BUNDLED_FONT_MISSING", "Bundled ReportLab fonts are unavailable.") from exc
        base = Path(reportlab.__file__).parent / "fonts"
        fname = "VeraBI.ttf" if (bold and italic) else "VeraBd.ttf" if bold else "VeraIt.ttf" if italic else "Vera.ttf"
        p = base / fname
        is_bundled_vera = True
    elif norm in ("liberationsans", "liberation", ""):
        fname = (
            "LiberationSans-BoldItalic.ttf" if (bold and italic)
            else "LiberationSans-Bold.ttf" if bold
            else "LiberationSans-Italic.ttf" if italic
            else "LiberationSans-Regular.ttf"
        )
        p = root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / fname
        if not p.is_file() and getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            p = Path(sys._MEIPASS) / "workpaper_engine" / "reference_fonts" / fname
    else:
        raise NativeEditRefusal(
            "UNSUPPORTED_SUBSTITUTION_FONT",
            f"Substitution font {family!r} is not in the bundled allowlist (Liberation Sans, Bitstream Vera Sans).",
            {"requestedFont": family, "allowedFonts": ["Liberation Sans", "Bitstream Vera Sans"]},
        )
    if is_bundled_vera:
        try:
            face = TrueTypeFace(p.read_bytes())
        except Exception:
            face = None
        if face is not None:
            face.bundled_permissive_license = True
    else:
        face = _load_face_cached(str(p))
    if face is None:
        raise NativeEditRefusal("BUNDLED_FONT_MISSING", f"Bundled font '{fname}' is unavailable.")
    return face


def _is_bundled_copy(font_dict: Dictionary, info: FontInfo, face: TrueTypeFace) -> bool:
    """True when the embedded font is proven to be the bundled Bitstream Vera Sans."""
    if face.license_status != "preview-print" or not _norm_font_name(info.family).startswith("bitstreamverasans"):
        return False
    try:
        bundled = get_bundled_font_face("Bitstream Vera Sans", bold=info.is_bold, italic=info.is_italic)
    except NativeEditRefusal:
        return False
    return verify_subset_against_reference(font_dict, info, bundled)[0]


@dataclass
class FontResolutionPlan:
    """Outcome of classifying and preparing a font for replacement text."""

    tier: str  # "exact-preservation" | "verified-subset-extension" | "approved-substitution"
    font_resource: str
    base_font: str
    is_cid: bool
    char_to_code: dict[str, int]
    widths_1000: dict[int, float]
    missing_width: float
    code_lengths: tuple[int, ...]
    reference_path: str | None = None
    substitution_font: str | None = None
    notes: list[str] | None = None

    def encode_text(self, text: str) -> bytes:
        expected_clen = 2 if self.is_cid else 1
        if len(self.code_lengths) != 1 or self.code_lengths[0] != expected_clen:
            raise NativeEditRefusal(
                "FONT_ENCODING_UNSUPPORTED",
                f"Font '{self.base_font}' uses non-uniform code lengths {self.code_lengths} and cannot be safely re-encoded.",
            )
        out = bytearray()
        max_code = 0xFFFF if expected_clen == 2 else 0xFF
        for ch in text:
            code = self.char_to_code.get(ch)
            if code is None:
                raise NativeEditRefusal("FONT_GLYPH_UNAVAILABLE", f"Character {ch!r} cannot be encoded.")
            if not 0 <= code <= max_code:
                raise NativeEditRefusal("FONT_ENCODING_UNSUPPORTED", f"Code {code} exceeds {expected_clen}-byte range.")
            out.extend(code.to_bytes(expected_clen, "big"))
        return bytes(out)

    def measure_width(self, text: str, font_size_pt: float, char_space: float = 0.0, word_space: float = 0.0, horiz_scale: float = 1.0) -> float:
        total = 0.0
        for ch in text:
            code = self.char_to_code.get(ch)
            w = self.widths_1000.get(code, self.missing_width) if code is not None else self.missing_width
            apply_tw = (not self.is_cid) and code == 32
            adv = (w / 1000.0) * font_size_pt + char_space + (word_space if apply_tw else 0.0)
            total += adv * horiz_scale
        return total

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "fontResource": self.font_resource,
            "baseFont": self.base_font,
            "isCid": self.is_cid,
            "referencePath": self.reference_path,
            "substitutionFont": self.substitution_font,
            "notes": list(self.notes or []),
        }


def _describe_chars(chars: list[str], limit: int = 12) -> str:
    """Readable list of characters with code points; combining, invisible and space marks show name only."""
    parts: list[str] = []
    for ch in chars[:limit]:
        label = f"U+{ord(ch):04X}"
        name = unicodedata.name(ch, "")
        if unicodedata.category(ch)[0] in "MCZ":
            parts.append(f"{label} ({name})" if name else label)
        else:
            parts.append(f"{ch!r} ({label})")
    if len(chars) > limit:
        parts.append(f"and {len(chars) - limit} more")
    return ", ".join(parts)


def _read_page_fonts(page_obj: Dictionary) -> dict[str, tuple[str, Dictionary]]:
    """Read-only lookup of effective /Font resources on page_obj including inherited /Parent nodes."""
    chain: list[Dictionary] = []
    cur: Any = page_obj
    seen_ids: set[tuple[int, int]] = set()
    while isinstance(cur, Dictionary):
        og = cur.objgen
        if og != (0, 0):
            if og in seen_ids:
                break
            seen_ids.add(og)
        chain.append(cur)
        cur = cur.get(Name("/Parent"))
    merged: dict[str, tuple[str, Dictionary]] = {}
    for node in reversed(chain):
        res = node.get(Name("/Resources"))
        if not isinstance(res, Dictionary):
            continue
        ft = res.get(Name("/Font"))
        if not isinstance(ft, Dictionary):
            continue
        for k, v in ft.items():
            if isinstance(v, Dictionary):
                rname = str(k).lstrip("/")
                merged[rname] = (str(k), v)
    return merged


def _ensure_own_font_table(page_obj: Dictionary) -> Dictionary:
    """Return page_obj's own unshared /Resources /Font dictionary, cloning inherited entries."""
    existing_res = page_obj.get(Name("/Resources"))
    if isinstance(existing_res, Dictionary) and Name("/Resources") in page_obj:
        res = existing_res
    else:
        res = Dictionary()
        if isinstance(existing_res, Dictionary):
            for k, v in existing_res.items():
                res[k] = v
        # Copy inherited /Resources keys without overwriting local ones
        cur = page_obj.get(Name("/Parent"))
        seen_ids: set[tuple[int, int]] = set()
        inherited: list[Dictionary] = []
        while isinstance(cur, Dictionary):
            og = cur.objgen
            if og != (0, 0):
                if og in seen_ids:
                    break
                seen_ids.add(og)
            parent_res = cur.get(Name("/Resources"))
            if isinstance(parent_res, Dictionary):
                inherited.append(parent_res)
            cur = cur.get(Name("/Parent"))
        for parent_res in reversed(inherited):
            for k, v in parent_res.items():
                if k not in res:
                    res[k] = v
        page_obj[Name("/Resources")] = res

    ft = res.get(Name("/Font"))
    if isinstance(ft, Dictionary):
        own_ft = Dictionary()
        for k, v in ft.items():
            own_ft[k] = v
    else:
        own_ft = Dictionary()
    for rname, (raw_k, fdict) in _read_page_fonts(page_obj).items():
        if Name(raw_k) not in own_ft:
            own_ft[Name("/" + rname)] = fdict
    res[Name("/Font")] = own_ft
    return own_ft


def inspect_font_capabilities(pdf: pikepdf.Pdf, page_index: int) -> list[dict[str, Any]]:
    """Inspect all fonts on a page including license status, CFF/TrueType details, and reference matches."""
    page = pdf.pages[page_index]
    eff_fonts = _read_page_fonts(page.obj)
    if not eff_fonts:
        return []

    results: list[dict[str, Any]] = []
    for res_name in sorted(eff_fonts):
        _raw_k, fobj = eff_fonts[res_name]
        info = inspect_font_resource(res_name, fobj)
        cff_details: dict[str, Any] | None = None
        target = fobj
        if info.is_cid:
            descs = fobj.get(Name("/DescendantFonts"))
            if isinstance(descs, Array) and len(descs) >= 1 and isinstance(descs[0], Dictionary):
                target = descs[0]
        desc = target.get(Name("/FontDescriptor"))
        if isinstance(desc, Dictionary):
            if Name("/FontFile2") in desc and isinstance(desc.get(Name("/FontFile2")), Stream):
                try:
                    sub_face = TrueTypeFace(_font_program_bytes(desc.get(Name("/FontFile2"))))
                    info.license_status = sub_face.license_status
                except Exception as exc:
                    info.notes.append(f"TrueType parse note: {exc}")
            elif Name("/FontFile3") in desc and isinstance(desc.get(Name("/FontFile3")), Stream):
                ff3 = desc.get(Name("/FontFile3"))
                ff3_sub = str(ff3.get(Name("/Subtype"), "type1c")).lstrip("/").lower()
                try:
                    cff_info = inspect_cff_bytes(_font_program_bytes(ff3), ff3_sub)
                    cff_details = cff_info.to_dict()
                    info.notes.append(f"CFF/OpenType ({cff_info.num_glyphs} glyphs)")
                    if cff_info.format_kind == "opentype-cff":
                        program = _parse_embedded(fobj, info)
                        if program is not None:
                            info.license_status = program.license_status
                except Exception as exc:
                    info.notes.append(f"CFF inspect note: {exc}")

        if info.embedded_format in ("truetype", *_CFF_FORMATS) and info.license_status not in _UNEMBEDDABLE_LICENSES:
            for ref_path, rface in _matching_references(info):
                ok, reason = verify_subset_against_reference(fobj, info, rface, pdf=pdf)
                if ok:
                    info.reference_match = str(ref_path)
                    info.capability = "verified-subset-extension"
                    info.notes.append(reason)
                    break

        if info.license_status in _UNEMBEDDABLE_LICENSES:
            info.capability = "refused"
            info.notes.append(f"License prohibits extension ({info.license_status}).")
        elif info.is_subset and info.reference_match is None:
            info.capability = "substitution-required"
            info.notes.append(
                "No matching local reference font found; existing subset glyphs are preserved, "
                "but unencoded characters require explicit user-approved substitution."
            )

        entry = info.to_public_dict()
        if cff_details:
            entry["cff"] = cff_details
        results.append(entry)
    return results


def resolve_font_plan(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    font_resource: str,
    required_text: str,
    *,
    preserve_chars: str = "",
    approved_substitution: str | None = None,
    require_substitution: bool = False,
) -> tuple[FontResolutionPlan, str | None]:
    """Resolve how required_text can be encoded on page_obj.

    Returns (FontResolutionPlan, new_resource_name_if_added_to_page_resources).
    """
    req_key = font_resource.lstrip("/")
    eff_fonts = _read_page_fonts(page_obj)
    font_entry = eff_fonts.get(req_key)
    if font_entry is None:
        raise NativeEditRefusal("FONT_NOT_FOUND", f"Font resource /{req_key} not found on page.")
    font_dict = font_entry[1]

    info = inspect_font_resource(req_key, font_dict)
    needed = set(ch for ch in (required_text + preserve_chars) if ch != "\n" and ch != "\r")

    # Build reverse char -> code from genuinely encoded characters in the existing font. Only what
    # this edit uses is looked up, so a font with a great many glyphs costs no more.
    wanted = needed | {" "}
    existing_char_to_code: dict[str, int] = {}
    program = _parse_embedded(font_dict, info)
    sub_face = program.face if program is not None else None
    license_status = program.license_status if program is not None else None
    if program is not None and not program.readable:
        program = None
    # Nothing on the page can prove what an unreadable font holds, so every character counts as missing.
    unreadable = program is None and info.embedded_format in ("truetype", *_CFF_FORMATS)

    def _has_real_glyph(code: int, ch: str) -> bool:
        return not unreadable if program is None else program.draws(code, ch)

    if info.is_subset and not info.is_cid:
        # For Simple subset fonts, never assume un-embedded WinAnsi/MacRoman slots exist:
        # require the code to have an explicit width AND be backed by the subset's glyphs.
        from .content_parser import parse_tounicode_cmap
        tu_stream = font_dict.get(Name("/ToUnicode"))
        tu_map: dict[int, str] = {}
        if isinstance(tu_stream, Stream):
            try:
                tu_map, _ = parse_tounicode_cmap(tu_stream.read_bytes())
            except Exception:
                tu_map = {}
        candidate_map = tu_map if tu_map else info.unicode_map
        for code, ch in sorted(candidate_map.items()):
            if ch not in wanted:
                continue
            if info.widths and code not in info.widths:
                continue
            if not _has_real_glyph(code, ch):
                continue
            if ch not in existing_char_to_code:
                existing_char_to_code[ch] = code
    else:
        for code, ch in sorted(info.unicode_map.items()):
            if ch in wanted and ch not in existing_char_to_code:
                if not info.is_cid and info.embedded_format != "standard14" and info.widths and code not in info.widths:
                    continue
                if not _has_real_glyph(code, ch):
                    continue
                existing_char_to_code[ch] = code

    missing = [ch for ch in sorted(needed) if ch not in existing_char_to_code]
    expected_clen = 2 if info.is_cid else 1
    uniform_encoding = len(info.code_lengths) == 1 and info.code_lengths[0] == expected_clen

    def _whole_text_substitution() -> dict[str, Any]:
        names = _approved_substitutes_supporting(needed, bold=info.is_bold, italic=info.is_italic)
        return {
            "canSubstitute": bool(names),
            "substituteCandidates": names,
            "substituteChars": sorted(needed),
            "substitutionScope": "all",
        }

    if require_substitution and not approved_substitution:
        raise NativeEditRefusal(
            "FONT_GLYPH_UNAVAILABLE",
            f"New text in the earlier substitute '{info.base_font}' needs font approval.",
            {"fontBase": info.base_font, **_whole_text_substitution(), "substitutionScope": "missing"},
        )

    # The bundled substitute's own license allows embedding, whatever its embedding flag says.
    if sub_face is not None and _is_bundled_copy(font_dict, info, sub_face):
        license_status = None
    locked = license_status in ("restricted", "preview-print")
    if locked and not approved_substitution:
        raise NativeEditRefusal(
            _license_error_code(license_status),
            f"Font '{info.base_font}' has license status '{license_status}' and cannot be edited without approved substitution.",
            {"fontBase": info.base_font, "licenseStatus": license_status, "missingChars": missing, **_whole_text_substitution()},
        )

    # Tier 1: Exact preservation in existing font
    if not missing and info.capability != "inspect-only" and uniform_encoding and not locked and not require_substitution:
        return (
            FontResolutionPlan(
                tier="exact-preservation",
                font_resource=req_key,
                base_font=info.base_font,
                is_cid=info.is_cid,
                char_to_code=existing_char_to_code,
                widths_1000=info.widths,
                missing_width=info.missing_width,
                code_lengths=info.code_lengths,
            ),
            None,
        )

    # Tier 1b: Companion WinAnsiEncoding resource for unencoded Latin Standard-14 fonts (EDR-4)
    # e.g., Helvetica with no /Encoding uses StandardEncoding, which lacks é, •, €, curly quotes.
    _LATIN_STD14 = {
        "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique",
        "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
        "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique",
    }
    if (
        missing
        and info.embedded_format is None
        and not info.is_subset
        and not info.is_cid
        and info.base_font in _LATIN_STD14
    ):
        try:
            "".join(sorted(needed)).encode("cp1252")
            can_winansi = True
        except UnicodeEncodeError:
            can_winansi = False
        if can_winansi:
            from reportlab.pdfbase import _fontdata, pdfmetrics
            win_c2c: dict[str, int] = {}
            win_widths: dict[int, float] = {}
            try:
                rl_font = pdfmetrics.getFont(info.base_font)
                g_widths = rl_font.face.glyphWidths
            except Exception:
                g_widths = {}
            for code in range(32, 256):
                try:
                    ch = bytes([code]).decode("cp1252")
                except UnicodeDecodeError:
                    continue
                if len(ch) == 1 and ch not in win_c2c:
                    win_c2c[ch] = code
                if code < len(_fontdata.WinAnsiEncoding):
                    gname = _fontdata.WinAnsiEncoding[code]
                    if gname and gname in g_widths:
                        win_widths[code] = float(g_widths[gname])
            if all(ch in win_c2c for ch in needed):
                font_table = _ensure_own_font_table(page_obj)
                new_res = _next_font_resource_name(font_table, "FWIN")
                font_table[Name("/" + new_res)] = pdf.make_indirect(
                    Dictionary(
                        Type=Name("/Font"),
                        Subtype=Name("/Type1"),
                        BaseFont=Name("/" + info.base_font),
                        Encoding=Name("/WinAnsiEncoding"),
                    )
                )
                return (
                    FontResolutionPlan(
                        tier="exact-preservation",
                        font_resource=new_res,
                        base_font=info.base_font,
                        is_cid=False,
                        char_to_code=win_c2c,
                        widths_1000=win_widths or info.widths,
                        missing_width=info.missing_width,
                        code_lengths=(1,),
                        notes=[f"Added WinAnsiEncoding companion /{new_res} for {info.base_font} to preserve special characters."],
                    ),
                    new_res,
                )

    # Check license restriction before attempting TrueType subset extension
    if license_status in _UNEMBEDDABLE_LICENSES:
        if not approved_substitution:
            raise NativeEditRefusal(
                _license_error_code(license_status),
                f"Font '{info.base_font}' has license status '{license_status}' and cannot be extended.",
                {"fontBase": info.base_font, "licenseStatus": license_status, "missingChars": missing,
                 **_whole_text_substitution()},
            )

    # Verified references that match the subset but lack some required glyphs (diagnostics only).
    verified_gaps: list[dict[str, Any]] = []
    nfc_needed = set(unicodedata.normalize("NFC", required_text)) | set(preserve_chars)
    nfc_needed -= {"\n", "\r"}
    nfc_differs = unicodedata.normalize("NFC", required_text) != required_text

    # Tier 2: Verified subset extension from the same installed font
    if not require_substitution and info.embedded_format in ("truetype", *_CFF_FORMATS) and license_status not in _UNEMBEDDABLE_LICENSES:
        for ref_path, rface in _matching_references(info):
            ok, reason = verify_subset_against_reference(font_dict, info, rface, pdf=pdf)
            if not ok:
                continue
            # The rebuilt subset draws every required character, including ones already in the PDF.
            ink = None if isinstance(rface, OpenTypeCffFace) else _TrueTypeInk(rface)
            cmap = rface.unicode_cmap()
            still_missing = [ch for ch in sorted(needed) if not _can_supply(rface, cmap, ink, ch)]
            if still_missing:
                verified_gaps.append(
                    {
                        "name": rface.ps_name or rface.family_name or Path(ref_path).stem,
                        "path": str(ref_path),
                        "unsupported": still_missing,
                        "nfcHelps": bool(nfc_differs and all(_can_supply(rface, cmap, ink, ch) for ch in sorted(nfc_needed))),
                    }
                )
                continue
            type0, char_to_gid, widths_1000 = embed_type0_subset(pdf, rface, needed)
            font_table = _ensure_own_font_table(page_obj)
            new_res = _next_font_resource_name(font_table, "FEXT")
            if Name(SUBSTITUTE_FOR_KEY) in font_dict:
                type0[Name(SUBSTITUTE_FOR_KEY)] = font_dict[Name(SUBSTITUTE_FOR_KEY)]
            font_table[Name("/" + new_res)] = type0
            return (
                FontResolutionPlan(
                    tier="verified-subset-extension",
                    font_resource=new_res,
                    base_font=str(type0.get(Name("/BaseFont"))).lstrip("/"),
                    is_cid=True,
                    char_to_code=char_to_gid,
                    widths_1000=widths_1000,
                    missing_width=widths_1000.get(0, 500.0),
                    code_lengths=(2,),
                    reference_path=str(ref_path),
                    notes=[reason],
                ),
                new_res,
            )

    # Tier 3: Explicit user-approved substitution
    if approved_substitution:
        sub_face_obj = get_bundled_font_face(
            approved_substitution,
            bold=info.is_bold,
            italic=info.is_italic,
        )
        # Embed first: an unsupported substitute refuses before any page resources are touched.
        # It gets a space too, which later edits need between two of its words.
        type0, char_to_gid, widths_1000 = embed_type0_truetype(pdf, sub_face_obj, needed | {" "})
        font_table = _ensure_own_font_table(page_obj)
        new_res = _next_font_resource_name(font_table, "FSUB")
        # A substitute's own substitute still stands in for the first font.
        if not require_substitution:
            type0[Name(SUBSTITUTE_FOR_KEY)] = font_dict.get(Name(SUBSTITUTE_FOR_KEY)) or String(req_key)
        font_table[Name("/" + new_res)] = type0
        return (
            FontResolutionPlan(
                tier="approved-substitution",
                font_resource=new_res,
                base_font=str(type0.get(Name("/BaseFont"))).lstrip("/"),
                is_cid=True,
                char_to_code=char_to_gid,
                widths_1000=widths_1000,
                missing_width=widths_1000.get(0, 500.0),
                code_lengths=(2,),
                substitution_font=sub_face_obj.ps_name or approved_substitution,
                notes=[f"Substituted '{info.base_font}' with user-approved '{sub_face_obj.ps_name}'."],
            ),
            new_res,
        )

    if not uniform_encoding and not missing:
        raise NativeEditRefusal(
            "FONT_ENCODING_UNSUPPORTED",
            f"Font '{info.base_font}' uses non-uniform or multi-length CMap code lengths {info.code_lengths}; approve an explicit font substitution to edit.",
            {"fontBase": info.base_font, "codeLengths": list(info.code_lengths), **_whole_text_substitution()},
        )

    # Tier 4: Refusal
    best_gap: dict[str, Any] | None = None
    if verified_gaps:
        # Deterministic best face: NFC-recoverable first, then fewest unsupported, then discovery order.
        best_gap = min(
            enumerate(verified_gaps),
            key=lambda item: (not item[1]["nfcHelps"], len(item[1]["unsupported"]), item[0]),
        )[1]
    # A substitute draws only the characters the original font cannot. When the original cannot be
    # reused at all, or an accent would sit in a different font from its letter, it draws everything.
    substitute_chars = list(best_gap["unsupported"]) if best_gap else list(missing)
    whole = (
        unreadable
        or not uniform_encoding
        or info.capability == "inspect-only"
        or any(unicodedata.category(ch)[0] == "M" for ch in substitute_chars)
    )
    if whole:
        substitute_chars = sorted(needed)
    substitution = {"substituteChars": substitute_chars, "substitutionScope": "all" if whole else "missing"}
    substitutes = _approved_substitutes_supporting(set(substitute_chars), bold=info.is_bold, italic=info.is_italic)
    substitute_advice = (
        f" An explicit, user-approved substitution with {' or '.join(substitutes)} could supply every "
        "required character, but it changes the font and is optional."
        if substitutes
        else ""
    )
    if best_gap:
        best = best_gap
        unsupported = best["unsupported"]
        message = (
            f"Embedded font '{info.base_font}' matches verified reference '{best['name']}', "
            f"but that reference lacks {_describe_chars(unsupported)}."
        )
        if best["nfcHelps"]:
            message += (
                " Manually retrying with precomposed (NFC) characters, without substitution, would make "
                "every required character available from the same reference; no text was changed."
            )
        message += substitute_advice
        raise NativeEditRefusal(
            "FONT_GLYPH_UNAVAILABLE",
            message,
            {
                "fontBase": info.base_font,
                "embeddedFormat": info.embedded_format,
                "missingChars": missing,
                "canSubstitute": bool(substitutes),
                "substituteCandidates": substitutes,
                **substitution,
                "verifiedReferenceFound": True,
                "referenceFont": best["name"],
                "referenceUnsupportedChars": list(unsupported),
                "referenceUnsupportedCodePoints": [f"U+{ord(ch):04X}" for ch in unsupported],
                "precomposedRetryHelps": bool(best["nfcHelps"]),
            },
        )

    raise NativeEditRefusal(
        "FONT_GLYPH_UNAVAILABLE",
        f"Embedded font '{info.base_font}' cannot encode {''.join(missing[:10])!r} and no verified matching font resource was found.{substitute_advice}",
        {
            "fontBase": info.base_font,
            "embeddedFormat": info.embedded_format,
            "missingChars": missing,
            "canSubstitute": bool(substitutes),
            "substituteCandidates": substitutes,
            **substitution,
        },
    )


def _can_supply(face: TrueTypeFace, cmap: dict[int, int], ink: _TrueTypeInk | None, ch: str) -> bool:
    """Whether the reference can supply a drawable glyph, allowing blank whitespace."""
    gid = cmap.get(ord(ch)) if len(ch) == 1 else None
    if not gid:
        return False
    try:
        if isinstance(face, OpenTypeCffFace):
            glyph = face.cff.glyph(gid)
            return ch.isspace() or glyph.has_area
        assert ink is not None
        return ch.isspace() or ink.has_ink(gid)
    except (ValueError, IndexError, struct.error):
        return False


def resolve_text_fonts(
    pdf: pikepdf.Pdf,
    page_obj: Dictionary,
    font_resource: str,
    text: str,
    approved_substitution: str | None = None,
    *,
    require_substitution: bool = False,
) -> tuple[FontResolutionPlan, FontResolutionPlan | None, frozenset[str]]:
    """Return (main plan, substitute plan or None, characters the substitute draws).

    The original font, or the same font from this computer, draws everything it can. Without an
    approval for this edit, a character neither has is refused rather than drawn in another font.
    """
    if require_substitution:
        plan, _ = resolve_font_plan(
            pdf, page_obj, font_resource, text, approved_substitution=approved_substitution, require_substitution=True
        )
        return plan, None, frozenset()
    try:
        return resolve_font_plan(pdf, page_obj, font_resource, text)[0], None, frozenset()
    except NativeEditRefusal as exc:
        if not approved_substitution or not exc.details.get("canSubstitute"):
            raise
        details = exc.details
    chars = frozenset(details.get("substituteChars") or ())
    kept = "".join(ch for ch in text if ch not in chars)
    if details.get("substitutionScope") != "missing" or not kept.strip():
        plan, _ = resolve_font_plan(pdf, page_obj, font_resource, text, approved_substitution=approved_substitution)
        return plan, None, frozenset()
    main, _ = resolve_font_plan(pdf, page_obj, font_resource, kept)
    substitute, _ = resolve_font_plan(
        pdf, page_obj, font_resource, "".join(sorted(chars)), approved_substitution=approved_substitution
    )
    return main, substitute, chars


def substitute_origins(page_obj: Dictionary) -> dict[str, str | None]:
    """Original resources for LedgerPDF substitutes. Earlier saves lack the original resource name."""
    fonts = _read_page_fonts(page_obj)
    origins = {
        res: str(fdict[Name(SUBSTITUTE_FOR_KEY)])
        for res, (_raw, fdict) in fonts.items()
        if isinstance(fdict.get(Name(SUBSTITUTE_FOR_KEY)), String)
    }
    result: dict[str, str | None] = {
        res: origin for res, origin in origins.items() if origin in fonts and origin not in origins
    }
    for res, (_raw, font) in fonts.items():
        if res in origins or not re.fullmatch(r"FSUB[1-9][0-9]*", res):
            continue
        info = inspect_font_resource(res, font)
        if not (info.is_subset and info.is_cid and info.encoding_name == "Identity-H" and info.embedded_format == "truetype"):
            continue
        name = _norm_font_name(info.family)
        for family, prefix in (("Liberation Sans", "liberationsans"), ("Bitstream Vera Sans", "bitstreamverasans")):
            if not name.startswith(prefix):
                continue
            try:
                bundled = get_bundled_font_face(family, bold=info.is_bold, italic=info.is_italic)
            except NativeEditRefusal:
                break
            if verify_subset_against_reference(font, info, bundled)[0]:
                result[res] = None
            break
    for res, origin in origins.items():
        if origin != res and origin in result and result[origin] is None:
            result[res] = None
    return result


def _approved_substitutes_supporting(needed: set[str], *, bold: bool, italic: bool) -> list[str]:
    """Names of allowlisted bundled fonts whose cmap covers every needed character (read-only)."""
    chars = [ch for ch in needed if len(ch) == 1]
    found: list[str] = []
    for family in ("Liberation Sans", "Bitstream Vera Sans"):
        try:
            ucmap = get_bundled_font_face(family, bold=bold, italic=italic).unicode_cmap()
        except (NativeEditRefusal, ValueError, struct.error):
            continue
        if all(ucmap.get(ord(ch)) for ch in chars):
            found.append(family)
    return found


def _next_font_resource_name(font_table: Dictionary, prefix: str) -> str:
    idx = 1
    while Name(f"/{prefix}{idx}") in font_table:
        idx += 1
    return f"{prefix}{idx}"
