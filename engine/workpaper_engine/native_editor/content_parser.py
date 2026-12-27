"""Native PDF content stream, typography, graphics state, and Form XObject parser."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO
import math
import re
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator, Stream

from ..geometry import PageGeom, appearance_matrix, user_to_visual
from ..pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot
from .models import (
    SCHEMA_VERSION,
    Column,
    FontInfo,
    Glyph,
    ImageObject,
    NativeEditRefusal,
    PageModel,
    Paragraph,
    Rect,
    TextBoxObject,
    TextLine,
    TextRun,
    VectorObject,
)

MAX_FORM_DEPTH = 16
MAX_PAGE_OPERATORS = 250_000
MAX_CMAP_BYTES = 262_144
MAX_STREAM_BYTES = 16_000_000
_SUBSET_RE = re.compile(r"^([A-Z]{6})\+(.+)$")

# Standard 14 PDF font aliases -> ReportLab AFM font names
_STD14_MAP = {
    "Helvetica": "Helvetica",
    "Helvetica-Bold": "Helvetica-Bold",
    "Helvetica-Oblique": "Helvetica-Oblique",
    "Helvetica-BoldOblique": "Helvetica-BoldOblique",
    "Arial": "Helvetica",
    "ArialMT": "Helvetica",
    "Arial-BoldMT": "Helvetica-Bold",
    "Arial-ItalicMT": "Helvetica-Oblique",
    "Arial-BoldItalicMT": "Helvetica-BoldOblique",
    "Courier": "Courier",
    "Courier-Bold": "Courier-Bold",
    "Courier-Oblique": "Courier-Oblique",
    "Courier-BoldOblique": "Courier-BoldOblique",
    "CourierNew": "Courier",
    "CourierNewPSMT": "Courier",
    "Times-Roman": "Times-Roman",
    "Times-Bold": "Times-Bold",
    "Times-Italic": "Times-Italic",
    "Times-BoldItalic": "Times-BoldItalic",
    "TimesNewRoman": "Times-Roman",
    "TimesNewRomanPSMT": "Times-Roman",
    "Symbol": "Symbol",
    "ZapfDingbats": "ZapfDingbats",
}

# Common Adobe Glyph List entries for PDF /Differences decoding
_AGL = {
    "space": " ", "exclam": "!", "quotedbl": '"', "numbersign": "#", "dollar": "$",
    "percent": "%", "ampersand": "&", "quotesingle": "'", "parenleft": "(", "parenright": ")",
    "asterisk": "*", "plus": "+", "comma": ",", "hyphen": "-", "period": ".", "slash": "/",
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "colon": ":", "semicolon": ";", "less": "<",
    "equal": "=", "greater": ">", "question": "?", "at": "@", "bracketleft": "[",
    "backslash": "\\", "bracketright": "]", "asciicircum": "^", "underscore": "_",
    "grave": "`", "braceleft": "{", "bar": "|", "braceright": "}", "asciitilde": "~",
    "bullet": "\u2022", "endash": "\u2013", "emdash": "\u2014", "quoteleft": "\u2018",
    "quoteright": "\u2019", "quotedblleft": "\u201c", "quotedblright": "\u201d",
    "Euro": "\u20ac", "sterling": "\u00a3", "yen": "\u00a5", "cent": "\u00a2",
    "section": "\u00a7", "plusminus": "\u00b1", "multiply": "\u00d7", "divide": "\u00f7",
    "degree": "\u00b0", "dagger": "\u2020", "daggerdbl": "\u2021", "ellipsis": "\u2026",
    "trademark": "\u2122", "copyright": "\u00a9", "registered": "\u00ae",
    "fi": "fi", "fl": "fl", "ff": "ff", "ffi": "ffi", "ffl": "ffl",
    "Agrave": "\u00c0", "Aacute": "\u00c1", "Acircumflex": "\u00c2", "Atilde": "\u00c3",
    "Adieresis": "\u00c4", "Aring": "\u00c5", "AE": "\u00c6", "Ccedilla": "\u00c7",
    "Egrave": "\u00c8", "Eacute": "\u00c9", "Ecircumflex": "\u00ca", "Edieresis": "\u00cb",
    "Igrave": "\u00cc", "Iacute": "\u00cd", "Icircumflex": "\u00ce", "Idieresis": "\u00cf",
    "Ntilde": "\u00d1", "Ograve": "\u00d2", "Oacute": "\u00d3", "Ocircumflex": "\u00d4",
    "Otilde": "\u00d5", "Odieresis": "\u00d6", "Ugrave": "\u00d9", "Uacute": "\u00da",
    "Ucircumflex": "\u00db", "Udieresis": "\u00dc", "agrave": "\u00e0", "aacute": "\u00e1",
    "acircumflex": "\u00e2", "atilde": "\u00e3", "adieresis": "\u00e4", "aring": "\u00e5",
    "ae": "\u00e6", "ccedilla": "\u00e7", "egrave": "\u00e8", "eacute": "\u00e9",
    "ecircumflex": "\u00ea", "edieresis": "\u00eb", "igrave": "\u00ec", "iacute": "\u00ed",
    "icircumflex": "\u00ee", "idieresis": "\u00ef", "ntilde": "\u00f1", "ograve": "\u00f2",
    "oacute": "\u00f3", "ocircumflex": "\u00f4", "otilde": "\u00f5", "odieresis": "\u00f6",
    "ugrave": "\u00f9", "uacute": "\u00fa", "ucircumflex": "\u00fb", "udieresis": "\u00fc",
    "ydieresis": "\u00ff", "germandbls": "\u00df", "nbspace": "\u00a0", "minus": "-",
    "exclamdown": "\u00a1", "ordfeminine": "\u00aa", "ordmasculine": "\u00ba",
    "guillemotleft": "\u00ab", "guillemotright": "\u00bb", "questiondown": "\u00bf",
    "mu": "\u00b5", "perthousand": "\u2030", "florin": "\u0192", "fraction": "\u2044",
    "currency": "\u00a4", "Ydieresis": "\u0178", "OE": "\u0152", "oe": "\u0153",
    "Scaron": "\u0160", "scaron": "\u0161", "Zcaron": "\u017d", "zcaron": "\u017e",
    "Lslash": "\u0141", "lslash": "\u0142", "Oslash": "\u00d8", "oslash": "\u00f8",
    "Eth": "\u00d0", "eth": "\u00f0", "Thorn": "\u00de", "thorn": "\u00fe",
    "Yacute": "\u00dd", "yacute": "\u00fd", "Ccedilla": "\u00c7",
    "quotereversed": "\u201b", "quotedblbase": "\u201e", "quotesinglbase": "\u201a",
    "guilsinglleft": "\u2039", "guilsinglright": "\u203a", "logicalnot": "\u00ac",
    "registered": "\u00ae", "macron": "\u00af", "paragraph": "\u00b6", "periodcentered": "\u00b7",
    "onequarter": "\u00bc", "onehalf": "\u00bd", "threequarters": "\u00be",
    "cedilla": "\u00b8", "dieresis": "\u00a8", "acute": "\u00b4", "circumflex": "\u02c6",
    "tilde": "\u02dc", "breve": "\u02d8", "dotaccent": "\u02d9", "ring": "\u02da",
    "ogonek": "\u02db", "hungarumlaut": "\u02dd", "caron": "\u02c7", "dotlessi": "\u0131",
}
for _ch in range(ord("A"), ord("Z") + 1):
    _AGL[chr(_ch)] = chr(_ch)
for _ch in range(ord("a"), ord("z") + 1):
    _AGL[chr(_ch)] = chr(_ch)


def _glyph_name_to_char(gname: str) -> str:
    if not gname or gname == ".notdef":
        return "\ufffd"
    if gname in _AGL:
        return _AGL[gname]
    base = gname.split(".", 1)[0]
    if base in _AGL:
        return _AGL[base]
    if base.startswith("uni") and len(base) >= 7 and (len(base) - 3) % 4 == 0:
        try:
            chars = [chr(int(base[3 + 4 * k : 7 + 4 * k], 16)) for k in range((len(base) - 3) // 4)]
            return "".join(chars)
        except ValueError:
            pass
    if base.startswith("u") and 5 <= len(base) <= 7:
        try:
            cp = int(base[1:], 16)
            if 0 <= cp <= 0x10FFFF:
                return chr(cp)
        except ValueError:
            pass
    return "\ufffd"


def _standard_widths(font_name: str, enc_glyph_names: dict[int, str] | None = None) -> dict[int, float]:
    """Return Standard 14 AFM character widths (1000-unit em space) keyed by byte code."""
    mapped = _STD14_MAP.get(font_name)
    if not mapped:
        return {}
    try:
        from reportlab.pdfbase import _fontdata
        glyph_widths = _fontdata.widthsByFontGlyph.get(mapped)
        if isinstance(glyph_widths, dict):
            names = enc_glyph_names
            if names is None:
                base_enc = _fontdata.SymbolEncoding if mapped == "Symbol" else (
                    _fontdata.ZapfDingbatsEncoding if mapped == "ZapfDingbats" else _fontdata.WinAnsiEncoding
                )
                names = {idx: g for idx, g in enumerate(base_enc) if g}
            default_w = 600.0 if "Courier" in mapped else 278.0
            out: dict[int, float] = {}
            for code in range(256):
                gname = names.get(code)
                if gname and gname in glyph_widths:
                    out[code] = float(glyph_widths[gname])
                elif gname and gname.split(".", 1)[0] in glyph_widths:
                    out[code] = float(glyph_widths[gname.split(".", 1)[0]])
                elif 32 <= code <= 126:
                    ch = chr(code)
                    if ch in glyph_widths:
                        out[code] = float(glyph_widths[ch])
                    else:
                        out[code] = default_w
            if out:
                return out
    except Exception:
        pass
    return {code: 600.0 if "Courier" in mapped else 500.0 for code in range(32, 127)}


def _standard_ascent_descent(font_name: str) -> tuple[float, float] | None:
    mapped = _STD14_MAP.get(font_name)
    if not mapped:
        return None
    try:
        from reportlab.pdfbase import _fontdata
        ad = _fontdata.ascent_descent.get(mapped)
        if isinstance(ad, (tuple, list)) and len(ad) == 2:
            return float(ad[0]), float(ad[1])
    except Exception:
        pass
    return None


def _mat_mul(m1: list[float] | tuple[float, ...], m2: list[float] | tuple[float, ...]) -> list[float]:
    return [
        m1[0] * m2[0] + m1[1] * m2[2],
        m1[0] * m2[1] + m1[1] * m2[3],
        m1[2] * m2[0] + m1[3] * m2[2],
        m1[2] * m2[1] + m1[3] * m2[3],
        m1[4] * m2[0] + m1[5] * m2[2] + m2[4],
        m1[4] * m2[1] + m1[5] * m2[3] + m2[5],
    ]


def _transform_pt(m: list[float] | tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _is_upright_uniform_text_transform(matrix: list[float], page_rotate: int, scale: float) -> bool:
    # The paragraph writer can fold positive uniform scaling into Tf. Its Tm
    # fixes both glyph axes to the page's upright basis, so checking the baseline
    # angle alone would admit shear, unequal scaling, and vertical reflections.
    if not math.isfinite(scale) or scale <= 0:
        return False
    basis = appearance_matrix(page_rotate) or (1, 0, 0, 1)
    tolerance = 16 * math.ulp(scale)
    return all(abs(value - coefficient * scale) <= tolerance for value, coefficient in zip(matrix[:4], basis))


def _cmyk_to_rgb(c: float, m: float, y: float, k: float) -> tuple[float, float, float]:
    return (
        max(0.0, min(1.0, (1.0 - c) * (1.0 - k))),
        max(0.0, min(1.0, (1.0 - m) * (1.0 - k))),
        max(0.0, min(1.0, (1.0 - y) * (1.0 - k))),
    )


def _num(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _inherited_attr(page_obj: Dictionary, key_name: str) -> Any:
    """Resolve an inheritable page attribute up the /Pages tree safely."""
    seen: set[tuple[int, int]] = set()
    cur: Any = page_obj
    for _ in range(32):
        if not isinstance(cur, Dictionary):
            break
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                break
            seen.add(og)
        key = Name(key_name)
        if key in cur:
            return cur.get(key)
        cur = cur.get(Name("/Parent"))
    return None


def resolve_page_geometry(page_obj: Dictionary) -> tuple[PageGeom, tuple[float, float, float, float], float]:
    """Return (PageGeom, media_box, user_unit) resolving inherited MediaBox/CropBox/Rotate."""
    media_obj = _inherited_attr(page_obj, "/MediaBox")
    if not isinstance(media_obj, Array) or len(media_obj) != 4:
        raise NativeEditRefusal("INVALID_PAGE_BOX", "Page is missing a valid /MediaBox.")
    media = tuple(float(v) for v in media_obj)
    crop_obj = _inherited_attr(page_obj, "/CropBox")
    if isinstance(crop_obj, Array) and len(crop_obj) == 4:
        crop = tuple(float(v) for v in crop_obj)
    else:
        crop = media
    if crop[2] <= crop[0] or crop[3] <= crop[1]:
        raise NativeEditRefusal("INVALID_PAGE_BOX", "Page /CropBox has non-positive dimensions.")
    rot_obj = _inherited_attr(page_obj, "/Rotate")
    rotate = int(rot_obj) if rot_obj is not None else 0
    try:
        geom = PageGeom(crop=crop, rotate=rotate)  # type: ignore[arg-type]
    except ValueError as exc:
        raise NativeEditRefusal("UNSUPPORTED_ROTATION", str(exc)) from exc
    user_unit = float(page_obj.get(Name("/UserUnit"), 1.0))
    if not math.isfinite(user_unit) or user_unit <= 0:
        user_unit = 1.0
    return geom, media, user_unit  # type: ignore[return-value]


def _user_points_to_visual_rect(
    geom: PageGeom,
    user_unit: float,
    pts: list[tuple[float, float]],
) -> tuple[Rect, tuple[float, float, float, float]]:
    dw, dh = geom.display_size
    dw_pt = dw * user_unit
    dh_pt = dh * user_unit
    vxs: list[float] = []
    vys: list[float] = []
    uxs: list[float] = []
    uys: list[float] = []
    for ux, uy in pts:
        uxs.append(ux)
        uys.append(uy)
        nx, ny = user_to_visual(geom, ux, uy)
        vxs.append(nx * dw_pt)
        vys.append(ny * dh_pt)
    return (
        Rect(min(vxs), min(vys), max(vxs), max(vys)),
        (min(uxs), min(uys), max(uxs), max(uys)),
    )


def _user_pt_to_visual(geom: PageGeom, user_unit: float, ux: float, uy: float) -> tuple[float, float]:
    dw, dh = geom.display_size
    nx, ny = user_to_visual(geom, ux, uy)
    return (nx * dw * user_unit, ny * dh * user_unit)


def _decode_utf16be_hex(hex_str: str) -> str:
    if len(hex_str) % 2 == 1:
        hex_str = "0" + hex_str
    raw_bytes = bytes.fromhex(hex_str)
    if len(raw_bytes) == 1:
        return chr(raw_bytes[0])
    return raw_bytes.decode("utf-16-be", errors="replace")


def parse_tounicode_cmap(stream_bytes: bytes) -> tuple[dict[int, str], tuple[int, ...]]:
    """Parse a PDF /ToUnicode CMap stream into {code: unicode_str} and sorted byte lengths."""
    if len(stream_bytes) > MAX_CMAP_BYTES:
        return {}, (1,)
    text = stream_bytes.decode("latin-1", errors="replace")
    # Remove postscript comments
    text = re.sub(r"%[^\r\n]*", "", text)

    code_lengths: set[int] = set()
    for m in re.finditer(
        r"begincodespacerange(.*?)endcodespacerange", text, flags=re.DOTALL | re.IGNORECASE
    ):
        body = m.group(1)
        for pair in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", body):
            lo_hex = pair.group(1)
            code_lengths.add(max(1, (len(lo_hex) + 1) // 2))

    mapping: dict[int, str] = {}
    for m in re.finditer(r"beginbfchar(.*?)endbfchar", text, flags=re.DOTALL | re.IGNORECASE):
        body = m.group(1)
        for pair in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", body):
            src_hex, dst_hex = pair.group(1), pair.group(2)
            code_lengths.add(max(1, (len(src_hex) + 1) // 2))
            mapping[int(src_hex, 16)] = _decode_utf16be_hex(dst_hex)

    for m in re.finditer(r"beginbfrange(.*?)endbfrange", text, flags=re.DOTALL | re.IGNORECASE):
        body = m.group(1)
        # Array form: <lo> <hi> [ <d1> <d2> ... ]
        for arr_m in re.finditer(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]", body, flags=re.DOTALL
        ):
            lo_hex, hi_hex, items_str = arr_m.group(1), arr_m.group(2), arr_m.group(3)
            lo = int(lo_hex, 16)
            hi = int(hi_hex, 16)
            code_lengths.add(max(1, (len(lo_hex) + 1) // 2))
            dsts = re.findall(r"<([0-9A-Fa-f]+)>", items_str)
            for idx, dst_hex in enumerate(dsts):
                if lo + idx > hi:
                    break
                mapping[lo + idx] = _decode_utf16be_hex(dst_hex)
        # Scalar increment form: <lo> <hi> <start>
        body_no_arrays = re.sub(r"<[0-9A-Fa-f]+>\s*<[0-9A-Fa-f]+>\s*\[.*?\]", "", body, flags=re.DOTALL)
        for rng_m in re.finditer(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", body_no_arrays
        ):
            lo_hex, hi_hex, dst_hex = rng_m.group(1), rng_m.group(2), rng_m.group(3)
            lo = int(lo_hex, 16)
            hi = int(hi_hex, 16)
            code_lengths.add(max(1, (len(lo_hex) + 1) // 2))
            if hi - lo > 65536:
                continue
            base_bytes = bytes.fromhex(("0" + dst_hex) if len(dst_hex) % 2 else dst_hex)
            base_int = int.from_bytes(base_bytes, "big")
            nbytes = len(base_bytes)
            for offset in range(hi - lo + 1):
                cur_bytes = (base_int + offset).to_bytes(nbytes, "big")
                mapping[lo + offset] = cur_bytes.decode("utf-16-be", errors="replace") if nbytes >= 2 else chr(cur_bytes[0])

    lengths = tuple(sorted(code_lengths, reverse=True)) if code_lengths else (1,)
    return mapping, lengths


def _parse_cmap_codespace(stream_bytes: bytes) -> tuple[int, ...]:
    """Extract sorted code byte lengths from a CMap /Encoding stream."""
    if len(stream_bytes) > MAX_CMAP_BYTES:
        return ()
    text = re.sub(r"%[^\r\n]*", "", stream_bytes.decode("latin-1", errors="replace"))
    code_lengths: set[int] = set()
    for m in re.finditer(r"begincodespacerange(.*?)endcodespacerange", text, flags=re.DOTALL | re.IGNORECASE):
        for pair in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", m.group(1)):
            code_lengths.add(max(1, (len(pair.group(1)) + 1) // 2))
    return tuple(sorted(code_lengths, reverse=True)) if code_lengths else ()


def _build_simple_encoding(
    encoding_obj: Any,
    base_font: str = "",
) -> tuple[str | None, dict[int, str], dict[int, str]]:
    """Decode /Encoding into (base_name, {byte_code: unicode_char}, {byte_code: glyph_name})."""
    base_name: str | None = None
    diffs: Array | None = None
    if isinstance(encoding_obj, Name):
        base_name = str(encoding_obj).lstrip("/")
    elif isinstance(encoding_obj, Dictionary):
        base = encoding_obj.get(Name("/BaseEncoding"))
        if isinstance(base, Name):
            base_name = str(base).lstrip("/")
        d = encoding_obj.get(Name("/Differences"))
        if isinstance(d, Array):
            diffs = d

    table: dict[int, str] = {}
    glyph_names: dict[int, str] = {}
    try:
        from reportlab.pdfbase import _fontdata
        if base_font == "Symbol":
            enc_seq = _fontdata.SymbolEncoding
        elif base_font == "ZapfDingbats":
            enc_seq = _fontdata.ZapfDingbatsEncoding
        elif base_name == "MacRomanEncoding":
            enc_seq = _fontdata.MacRomanEncoding
        elif base_name == "StandardEncoding" or base_name is None:
            enc_seq = _fontdata.StandardEncoding
        elif base_name == "MacExpertEncoding":
            enc_seq = _fontdata.MacExpertEncoding
        else:
            enc_seq = _fontdata.WinAnsiEncoding
        for idx, gname in enumerate(enc_seq):
            if gname:
                glyph_names[idx] = str(gname)
                ch = _glyph_name_to_char(str(gname))
                if ch != "\ufffd":
                    table[idx] = ch
                elif base_name in (None, "WinAnsiEncoding"):
                    try:
                        table[idx] = bytes([idx]).decode("cp1252")
                    except UnicodeDecodeError:
                        table[idx] = "\ufffd"
    except Exception:
        if base_name != "MacRomanEncoding":
            for b in range(256):
                try:
                    table[b] = bytes([b]).decode("cp1252")
                except UnicodeDecodeError:
                    pass

    if diffs is not None:
        code = 0
        for item in diffs:
            if isinstance(item, Name):
                gname = str(item).lstrip("/")
                if 0 <= code <= 255:
                    glyph_names[code] = gname
                    table[code] = _glyph_name_to_char(gname)
                code += 1
            else:
                try:
                    code = int(item)
                except (TypeError, ValueError):
                    pass

    return base_name, table, glyph_names


def _parse_cid_widths(desc: Dictionary) -> tuple[dict[int, float], float]:
    dw = _num(desc.get(Name("/DW"), 1000.0), 1000.0)
    widths: dict[int, float] = {}
    w_arr = desc.get(Name("/W"))
    if not isinstance(w_arr, Array):
        return widths, dw
    i = 0
    n = len(w_arr)
    while i < n:
        c_first = int(_num(w_arr[i], -1))
        if c_first < 0 or i + 1 >= n:
            break
        nxt = w_arr[i + 1]
        if isinstance(nxt, Array):
            for offset, w_val in enumerate(nxt):
                widths[c_first + offset] = _num(w_val, dw)
            i += 2
        elif i + 2 < n:
            c_last = int(_num(nxt, c_first))
            w_val = _num(w_arr[i + 2], dw)
            for cid in range(c_first, min(c_last + 1, c_first + 65536)):
                widths[cid] = w_val
            i += 3
        else:
            break
    return widths, dw


def inspect_font_resource(res_name: str, font_dict: Dictionary) -> FontInfo:
    """Inspect a PDF font dictionary and extract metrics, encoding, and embedded stream metadata."""
    subtype = str(font_dict.get(Name("/Subtype"), "")).lstrip("/") or "Unknown"
    base_raw = str(font_dict.get(Name("/BaseFont"), "")).lstrip("/") or res_name
    sub_m = _SUBSET_RE.fullmatch(base_raw)
    is_subset = bool(sub_m)
    subset_tag = sub_m.group(1) if sub_m else None
    family = sub_m.group(2) if sub_m else base_raw
    lower_fam = family.lower()
    is_bold = any(tok in lower_fam for tok in ("bold", "black", "heavy", "demi", "semibold"))
    is_italic = any(tok in lower_fam for tok in ("italic", "oblique", "slant"))

    is_cid = subtype == "Type0"
    target_dict = font_dict
    if is_cid:
        descs = font_dict.get(Name("/DescendantFonts"))
        if isinstance(descs, Array) and len(descs) >= 1 and isinstance(descs[0], Dictionary):
            target_dict = descs[0]

    descriptor = target_dict.get(Name("/FontDescriptor"))
    embedded_format: str | None = None
    font_file_objgen: tuple[int, int] | None = None
    ascent = 750.0
    descent = -220.0
    missing_width = 500.0
    if isinstance(descriptor, Dictionary):
        ascent = _num(descriptor.get(Name("/Ascent"), 750.0), 750.0)
        descent = _num(descriptor.get(Name("/Descent"), -220.0), -220.0)
        missing_width = _num(descriptor.get(Name("/MissingWidth"), 500.0), 500.0)
        if Name("/FontFile2") in descriptor:
            ff = descriptor.get(Name("/FontFile2"))
            if isinstance(ff, Stream):
                embedded_format = "truetype"
                font_file_objgen = ff.objgen
        elif Name("/FontFile3") in descriptor:
            ff = descriptor.get(Name("/FontFile3"))
            if isinstance(ff, Stream):
                ff_sub = str(ff.get(Name("/Subtype"), "")).lstrip("/").lower()
                embedded_format = ff_sub or "cff"
                font_file_objgen = ff.objgen
        elif Name("/FontFile") in descriptor:
            ff = descriptor.get(Name("/FontFile"))
            if isinstance(ff, Stream):
                embedded_format = "type1"
                font_file_objgen = ff.objgen

    tounicode_map: dict[int, str] = {}
    code_lengths: tuple[int, ...] = (2,) if is_cid else (1,)
    has_tounicode = False
    named_codes = False
    tu = font_dict.get(Name("/ToUnicode"))
    if isinstance(tu, Stream):
        try:
            tu_raw = tu.get_raw_stream_buffer()
            if len(tu_raw) <= MAX_CMAP_BYTES * 8:
                tu_bytes = tu.read_bytes()
                tounicode_map, parsed_lengths = parse_tounicode_cmap(tu_bytes)
                has_tounicode = len(tounicode_map) > 0
                if is_cid and parsed_lengths:
                    code_lengths = parsed_lengths
        except Exception:
            has_tounicode = False

    widths: dict[int, float] = {}
    encoding_name: str | None = None
    if is_cid:
        enc_obj = font_dict.get(Name("/Encoding"))
        if isinstance(enc_obj, Name):
            encoding_name = str(enc_obj).lstrip("/")
            if encoding_name in ("Identity-H", "Identity-V"):
                code_lengths = (2,)
        elif isinstance(enc_obj, Stream):
            encoding_name = "CustomCMap"
            try:
                enc_lengths = _parse_cmap_codespace(enc_obj.read_bytes())
                if enc_lengths:
                    code_lengths = enc_lengths
            except Exception:
                pass
        widths, missing_width = _parse_cid_widths(target_dict)
        unicode_map = dict(tounicode_map)
        if not unicode_map and encoding_name in ("Identity-H", "Identity-V"):
            # No ToUnicode; cannot assume character identity safely beyond diagnostic inspection
            pass
    else:
        code_lengths = (1,)
        encoding_name, enc_table, enc_glyph_names = _build_simple_encoding(
            font_dict.get(Name("/Encoding")),
            base_raw,
        )
        first_char = int(_num(font_dict.get(Name("/FirstChar"), 0), 0))
        w_arr = font_dict.get(Name("/Widths"))
        if isinstance(w_arr, Array):
            for idx, w_val in enumerate(w_arr):
                widths[first_char + idx] = _num(w_val, missing_width)
        elif embedded_format is None and base_raw in _STD14_MAP:
            widths = _standard_widths(base_raw, enc_glyph_names)
            ad = _standard_ascent_descent(base_raw)
            if ad is not None and not isinstance(descriptor, Dictionary):
                ascent, descent = ad
        unicode_map = dict(enc_table)
        # Without /ToUnicode, a standard encoding still says which character every used code is.
        named_codes = encoding_name in ("WinAnsiEncoding", "MacRomanEncoding", "StandardEncoding") and all(
            unicode_map.get(code, "\ufffd") != "\ufffd" for code, width in widths.items() if width
        )
        for k, v in tounicode_map.items():
            if 0 <= k <= 0xFF:
                unicode_map[k] = v

    if embedded_format is None and base_raw in _STD14_MAP and not is_subset:
        license_status = "standard"
        capability = "exact-preservation"
    elif embedded_format == "truetype":
        license_status = "unknown"
        capability = "exact-preservation" if (has_tounicode or not is_cid) else "inspect-only"
    elif embedded_format in ("cff", "type1c", "cidfonttype0c", "opentype"):
        license_status = "unknown"
        capability = "exact-preservation" if has_tounicode or named_codes else "inspect-only"
    else:
        license_status = "unknown"
        capability = "inspect-only"

    return FontInfo(
        resource_name=res_name,
        subtype=subtype,
        base_font=base_raw,
        family=family,
        is_subset=is_subset,
        subset_tag=subset_tag,
        encoding_name=encoding_name,
        has_tounicode=has_tounicode,
        embedded_format=embedded_format,
        is_bold=is_bold,
        is_italic=is_italic,
        ascent=ascent,
        descent=descent,
        missing_width=missing_width,
        is_cid=is_cid,
        objgen=font_dict.objgen,
        font_file_objgen=font_file_objgen,
        license_status=license_status,
        capability=capability,
        widths=widths,
        unicode_map=unicode_map,
        code_lengths=code_lengths,
    )


def _decode_pdf_bytes(raw_bytes: bytes, font: FontInfo) -> list[tuple[int, str]]:
    """Decode PDF string bytes into [(code, unicode_char), ...] using font code lengths & maps."""
    out: list[tuple[int, str]] = []
    i = 0
    n = len(raw_bytes)
    lengths = font.code_lengths or ((2,) if font.is_cid else (1,))
    while i < n:
        matched = False
        for clen in lengths:
            if i + clen <= n:
                code = int.from_bytes(raw_bytes[i : i + clen], "big")
                if code in font.unicode_map or clen == lengths[-1]:
                    ch = font.unicode_map.get(code)
                    if ch is None:
                        if clen == 1 and 32 <= code <= 126:
                            ch = chr(code)
                        else:
                            ch = "\ufffd"
                    out.append((code, ch))
                    i += clen
                    matched = True
                    break
        if not matched:
            code = raw_bytes[i]
            out.append((code, font.unicode_map.get(code, chr(code) if 32 <= code <= 126 else "\ufffd")))
            i += 1
    return out


def _clip_contains_box(
    corners: list[tuple[float, float]], box: tuple[float, float, float, float],
) -> bool:
    """Prove the object box is inside the transformed rectangle, with room for roundoff."""
    coordinates = [*box, *(coordinate for point in corners for coordinate in point)]
    if not all(math.isfinite(value) for value in coordinates):
        return False
    margin = max(1e-7, 8 * math.ulp(max(abs(value) for value in coordinates)))
    left, bottom, right, top = box
    winding = None
    for index, (x, y) in enumerate(corners):
        end_x, end_y = corners[(index + 1) % 4]
        dx, dy = end_x - x, end_y - y
        length = math.hypot(dx, dy)
        if not math.isfinite(length) or length <= margin:
            return False
        nx, ny = -dy / length, dx / length
        inside_x, inside_y = corners[(index + 2) % 4]
        inside = nx * (inside_x - x) + ny * (inside_y - y)
        if not math.isfinite(inside) or abs(inside) <= margin:
            return False
        left_hand = inside > 0
        if winding is not None and winding != left_hand:
            return False
        winding = left_hand
        if not left_hand:
            nx, ny = -nx, -ny
        # The least inward box corner must clear this edge. An enclosing AABB
        # for the clip itself would incorrectly admit text outside a sheared edge.
        nearest_x = left if nx >= 0 else right
        nearest_y = bottom if ny >= 0 else top
        clearance = nx * (nearest_x - x) + ny * (nearest_y - y)
        if not math.isfinite(clearance) or clearance <= margin:
            return False
    return True


_BLEND_MODES = frozenset(
    "/" + name for name in (
        "Normal Compatible Multiply Screen Overlay Darken Lighten ColorDodge ColorBurn HardLight SoftLight "
        "Difference Exclusion Hue Saturation Color Luminosity"
    ).split()
)


def _is_special_blend(value: Any) -> bool:
    """True when /BM is anything but plain painting. A list means the first standard mode in it."""
    if isinstance(value, Array):
        value = next((v for v in value if isinstance(v, Name) and str(v) in _BLEND_MODES), Name("/Normal"))
    return value not in (Name("/Normal"), Name("/Compatible"))


class _ClipPath:
    """Track the path relevant to W/W* until its terminating paint or n operator."""

    def __init__(self) -> None:
        self.rectangle: list[tuple[float, float]] | None = None
        self.complex = False
        self.pending = False

    def add_rectangle(self, corners: list[tuple[float, float]]) -> None:
        if self.rectangle is not None or self.pending:
            self.complex = True
        self.rectangle = corners

    def finish(self, gstate: _GState) -> None:
        if self.pending:
            if self.complex or self.rectangle is None:
                gstate.nonrect_clip = True
            else:
                gstate.clip_rects_user.append(self.rectangle)
        self.rectangle = None
        self.complex = False
        self.pending = False


class _GState:
    __slots__ = (
        "ctm", "fill_rgb", "stroke_rgb", "fill_cs", "fill_cs_raw", "stroke_cs",
        "fill_color_ops",
        "fill_alpha", "stroke_alpha", "soft_mask", "blend_mode",
        "line_width", "clip_rects_user", "nonrect_clip",
        "font_res", "font_size",
        "char_space", "word_space", "horiz_scale", "leading",
        "render_mode", "text_rise",
    )

    def __init__(self) -> None:
        self.ctm = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        self.fill_rgb = (0.0, 0.0, 0.0)
        self.stroke_rgb = (0.0, 0.0, 0.0)
        self.fill_cs = "DeviceGray"
        self.fill_cs_raw = "/DeviceGray"
        self.stroke_cs = "DeviceGray"
        self.fill_color_ops: tuple[tuple[str, tuple[Any, ...]], ...] = (("g", (0.0,)),)
        self.fill_alpha = 1.0
        self.stroke_alpha = 1.0
        self.soft_mask = False
        self.blend_mode = False
        self.line_width = 1.0
        self.clip_rects_user: list[list[tuple[float, float]]] = []
        self.nonrect_clip = False
        self.font_res = ""
        self.font_size = 12.0
        self.char_space = 0.0
        self.word_space = 0.0
        self.horiz_scale = 1.0
        self.leading = 0.0
        self.render_mode = 0
        self.text_rise = 0.0

    def clone(self) -> _GState:
        g = _GState()
        g.ctm = list(self.ctm)
        g.fill_rgb = self.fill_rgb
        g.stroke_rgb = self.stroke_rgb
        g.fill_cs = self.fill_cs
        g.fill_cs_raw = self.fill_cs_raw
        g.stroke_cs = self.stroke_cs
        g.fill_color_ops = self.fill_color_ops
        g.fill_alpha = self.fill_alpha
        g.stroke_alpha = self.stroke_alpha
        g.soft_mask = self.soft_mask
        g.blend_mode = self.blend_mode
        g.line_width = self.line_width
        g.clip_rects_user = list(self.clip_rects_user)
        g.nonrect_clip = self.nonrect_clip
        g.font_res = self.font_res
        g.font_size = self.font_size
        g.char_space = self.char_space
        g.word_space = self.word_space
        g.horiz_scale = self.horiz_scale
        g.leading = self.leading
        g.render_mode = self.render_mode
        g.text_rise = self.text_rise
        return g

    def is_clipped_for(self, urect: tuple[float, float, float, float]) -> bool:
        return self.nonrect_clip or any(not _clip_contains_box(clip, urect) for clip in self.clip_rects_user)


def validate_editable_pdf(pdf: pikepdf.Pdf) -> bool:
    """Validate that PDF is unencrypted, unsigned, and free of dynamic XFA. Returns tagged flag."""
    if pdf.is_encrypted:
        raise NativeEditRefusal(
            "UNSUPPORTED_ENCRYPTED",
            "Encrypted PDFs cannot be edited natively. Decrypt or unlock a copy first.",
        )
    root = pdf.Root
    if Name("/Perms") in root:
        raise NativeEditRefusal(
            "UNSUPPORTED_SIGNED",
            "Signed or permission-locked PDFs cannot be modified natively without invalidating signatures.",
        )
    acro = root.get(Name("/AcroForm"))
    if isinstance(acro, Dictionary) and Name("/XFA") in acro:
        raise NativeEditRefusal(
            "UNSUPPORTED_XFA",
            "Dynamic XFA forms are not supported for native PDF editing.",
        )
    from ..comment_status_copy import has_signed_field
    if has_signed_field(pdf):
        raise NativeEditRefusal(
            "UNSUPPORTED_SIGNED",
            "Signed PDFs cannot be edited natively without invalidating digital signatures.",
        )
    for page in pdf.pages:
        for annot in page.obj.get(Name("/Annots"), []):
            if isinstance(annot, Dictionary) and annot.get(Name("/Subtype")) == Name("/Widget"):
                if annot.get(Name("/FT")) == Name("/Sig"):
                    raise NativeEditRefusal(
                        "UNSUPPORTED_SIGNED",
                        "PDFs containing digital signature fields cannot be edited natively.",
                    )
    for obj in pdf.objects:
        if isinstance(obj, (Dictionary, Stream)) and (
            Name("/ByteRange") in obj or obj.get(Name("/Type")) == Name("/Sig")
        ):
            raise NativeEditRefusal(
                "UNSUPPORTED_SIGNED",
                "Signed PDFs cannot be edited natively without invalidating digital signatures.",
            )

    mark_info = root.get(Name("/MarkInfo"))
    is_marked = isinstance(mark_info, Dictionary) and bool(mark_info.get(Name("/Marked"), False))
    has_struct_tree = Name("/StructTreeRoot") in root
    return bool(is_marked and has_struct_tree)


def _read_editable_objects(page_obj: Dictionary, warnings: list[str] | None = None) -> dict[str, dict[str, Any]]:
    raw_obj = page_obj.get(Name("/WPT_EditObjects"))
    if not isinstance(raw_obj, Stream):
        return {}
    try:
        import json
        raw_bytes = raw_obj.read_bytes()
        if len(raw_bytes) > 2_000_000:
            if warnings is not None:
                warnings.append("WPT_EditObjects metadata stream exceeds size limit and was ignored.")
            return {}
        digest_obj = page_obj.get(Name("/WPT_EditObjectsDigest"))
        if digest_obj is not None and sha256(raw_bytes).hexdigest() != str(digest_obj):
            if warnings is not None:
                warnings.append("WPT_EditObjects digest mismatch; metadata ignored.")
            return {}
        data = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            bbox = v.get("bbox")
            if bbox is not None:
                if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                    isinstance(x, (int, float)) and math.isfinite(float(x)) for x in bbox
                ):
                    if warnings is not None:
                        warnings.append(f"Ignored invalid WPT_EditObjects entry {k}.")
                    continue
            out[str(k)] = v
        return out
    except Exception:
        if warnings is not None:
            warnings.append("Corrupt WPT_EditObjects metadata ignored.")
        return {}


def _off_ocg_objgens(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    """Return objgens of Optional Content Groups configured OFF in default /OCProperties."""
    oc_props = pdf.Root.get(Name("/OCProperties"))
    if not isinstance(oc_props, Dictionary):
        return set()
    d = oc_props.get(Name("/D"))
    if not isinstance(d, Dictionary):
        return set()
    off_set: set[tuple[int, int]] = set()
    off_arr = d.get(Name("/OFF"))
    if isinstance(off_arr, Array):
        for o in off_arr:
            if isinstance(o, Dictionary) and o.objgen != (0, 0):
                off_set.add(o.objgen)
    base_state = str(d.get(Name("/BaseState"), "/ON")).lstrip("/")
    if base_state == "OFF":
        on_set: set[tuple[int, int]] = set()
        on_arr = d.get(Name("/ON"))
        if isinstance(on_arr, Array):
            for o in on_arr:
                if isinstance(o, Dictionary) and o.objgen != (0, 0):
                    on_set.add(o.objgen)
        ocgs_arr = oc_props.get(Name("/OCGs"))
        if isinstance(ocgs_arr, Array):
            for o in ocgs_arr:
                if isinstance(o, Dictionary) and o.objgen != (0, 0) and o.objgen not in on_set:
                    off_set.add(o.objgen)
    return off_set


def _count_image_xobject_uses(pdf: pikepdf.Pdf) -> Counter[tuple[int, int]]:
    """Count painted image XObject occurrences across all pages (including nested Form XObjects)."""
    counts: Counter[tuple[int, int]] = Counter()
    seen_forms_budget = [0]

    def _scan(ops: list[Any], res_dict: Dictionary, depth: int, active_forms: set[tuple[int, int]]) -> None:
        if depth > MAX_FORM_DEPTH or seen_forms_budget[0] > MAX_PAGE_OPERATORS * 4:
            return
        xtable = res_dict.get(Name("/XObject")) if isinstance(res_dict, Dictionary) else None
        if not isinstance(xtable, Dictionary):
            return
        for operands, operator in ops:
            seen_forms_budget[0] += 1
            if seen_forms_budget[0] > MAX_PAGE_OPERATORS * 4:
                return
            if str(operator) != "Do" or len(operands) != 1:
                continue
            xname = str(operands[0]).lstrip("/")
            xobj = xtable.get(Name("/" + xname))
            if not isinstance(xobj, Stream):
                continue
            xsub = xobj.get(Name("/Subtype"))
            if xsub == Name("/Image") and xobj.objgen != (0, 0):
                counts[xobj.objgen] += 1
            elif xsub == Name("/Form") and xobj.objgen not in active_forms:
                fres = xobj.get(Name("/Resources"))
                if not isinstance(fres, Dictionary):
                    fres = res_dict
                try:
                    fops = pikepdf.parse_content_stream(xobj)
                    _scan(fops, fres, depth + 1, active_forms | {xobj.objgen})
                except Exception:
                    continue

    for pg in pdf.pages:
        pres = _inherited_attr(pg.obj, "/Resources")
        if not isinstance(pres, Dictionary):
            pres = Dictionary()
        cobj = pg.obj.get(Name("/Contents"))
        cstreams: list[Stream] = []
        if isinstance(cobj, Array):
            cstreams = [s for s in cobj if isinstance(s, Stream)]
        elif isinstance(cobj, Stream):
            cstreams = [cobj]
        for st in cstreams:
            try:
                _scan(pikepdf.parse_content_stream(st), pres, 0, set())
            except Exception:
                continue
    return counts


SEVERAL_PARAGRAPHS = "This looks like more than one paragraph, and an edit could run them together."


def _build_lines_and_paragraphs(
    page_index: int,
    runs: list[TextRun],
    images: list[ImageObject],
    vectors: list[VectorObject],
    editable_objects: dict[str, dict[str, Any]],
    page_rotate: int = 0,
) -> tuple[list[TextLine], list[Paragraph], list[Column]]:
    """Initial line, column, and paragraph reconstruction using layout.py."""
    from .layout import build_page_layout
    return build_page_layout(page_index, runs, images, vectors, editable_objects, page_rotate=page_rotate)

    if not runs:
        return [], [], []
    # Sort visually top-to-bottom, left-to-right
    ordered = sorted(runs, key=lambda r: (round(r.baseline_visual[1], 1), r.bbox_visual.left))
    lines: list[TextLine] = []
    cur_group: list[TextRun] = []
    for run in ordered:
        if not cur_group:
            cur_group = [run]
            continue
        ref = cur_group[0]
        tol = max(1.5, 0.28 * max(ref.font_size_pt, run.font_size_pt))
        if abs(run.baseline_visual[1] - ref.baseline_visual[1]) <= tol and abs(run.angle_deg - ref.angle_deg) < 5.0:
            cur_group.append(run)
        else:
            lines.append(_make_line(page_index, len(lines), cur_group))
            cur_group = [run]
    if cur_group:
        lines.append(_make_line(page_index, len(lines), cur_group))

    for idx in range(1, len(lines)):
        dy = lines[idx].baseline_y - lines[idx - 1].baseline_y
        if dy > 0:
            lines[idx].leading_pt = dy

    paragraphs: list[Paragraph] = []
    if lines:
        cur_para: list[TextLine] = [lines[0]]
        for ln in lines[1:]:
            prev = cur_para[-1]
            lead = prev.leading_pt or (prev.font_size_pt * 1.25)
            gap = ln.baseline_y - prev.baseline_y
            x_shift = abs(ln.left_x - prev.left_x)
            if gap > max(lead * 1.45, prev.font_size_pt * 1.9) or gap < 0 or x_shift > prev.font_size_pt * 3.0:
                paragraphs.append(_make_paragraph(page_index, len(paragraphs), cur_para, editable_objects))
                cur_para = [ln]
            else:
                cur_para.append(ln)
        paragraphs.append(_make_paragraph(page_index, len(paragraphs), cur_para, editable_objects))

    col_bbox = paragraphs[0].bbox_visual
    for p in paragraphs[1:]:
        col_bbox = col_bbox.union(p.bbox_visual)
    col_id = f"col_{page_index}_0"
    for p in paragraphs:
        p.column_id = col_id
        p.column_bbox = col_bbox
    columns = [Column(id=col_id, bbox_visual=col_bbox, paragraph_ids=[p.id for p in paragraphs])] if paragraphs else []
    return lines, paragraphs, columns


def _make_line(page_index: int, idx: int, group: list[TextRun]) -> TextLine:
    group_sorted = sorted(group, key=lambda r: r.bbox_visual.left)
    bbox = group_sorted[0].bbox_visual
    joined = [group_sorted[0].text]
    for prev, cur in zip(group_sorted, group_sorted[1:]):
        bbox = bbox.union(cur.bbox_visual)
        gap = cur.bbox_visual.left - prev.bbox_visual.right
        if gap > max(1.2, 0.18 * prev.font_size_pt) and not (joined[-1].endswith(" ") or cur.text.startswith(" ")):
            joined.append(" ")
        joined.append(cur.text)
    lid = sha256(f"line:{page_index}:{idx}:{'|'.join(r.id for r in group_sorted)}".encode()).hexdigest()[:16]
    return TextLine(
        id=f"ln_{lid}",
        text="".join(joined),
        runs=group_sorted,
        bbox_visual=bbox,
        baseline_y=sum(r.baseline_visual[1] for r in group_sorted) / len(group_sorted),
        left_x=bbox.left,
        right_x=bbox.right,
        font_size_pt=max(r.font_size_pt for r in group_sorted),
    )


def _make_paragraph(
    page_index: int,
    idx: int,
    lines: list[TextLine],
    editable_objects: dict[str, dict[str, Any]],
) -> Paragraph:
    bbox = lines[0].bbox_visual
    for ln in lines[1:]:
        bbox = bbox.union(ln.bbox_visual)
    leadings = [lines[i].baseline_y - lines[i - 1].baseline_y for i in range(1, len(lines)) if lines[i].baseline_y > lines[i - 1].baseline_y]
    first_run = lines[0].runs[0]
    leading = sum(leadings) / len(leadings) if leadings else round(first_run.font_size_pt * 1.25, 2)
    mcids = sorted({r.mcid for ln in lines for r in ln.runs if r.mcid is not None})
    pid = sha256(f"para:{page_index}:{idx}:{'|'.join(ln.id for ln in lines)}".encode()).hexdigest()[:16]
    clipped = any(r.clipped for ln in lines for r in ln.runs)
    in_form = any(bool(r.form_chain) for ln in lines for r in ln.runs)
    uneditable_reasons = [r.refusal_reason for ln in lines for r in ln.runs if not r.editable and r.refusal_reason]
    refusal = None
    if clipped:
        refusal = "Paragraph contains clipped text operators."
    elif in_form:
        refusal = "Paragraph is inside a nested Form XObject."
    elif uneditable_reasons:
        refusal = uneditable_reasons[0]
    return Paragraph(
        id=f"para_{pid}",
        text="\n".join(ln.text for ln in lines),
        lines=lines,
        bbox_visual=bbox,
        column_id=f"col_{page_index}_0",
        column_bbox=bbox,
        alignment="left",
        leading_pt=leading,
        font_size_pt=first_run.font_size_pt,
        primary_font_resource=first_run.font_resource,
        primary_font_base=first_run.font_base,
        first_line_indent_pt=max(0.0, lines[0].left_x - bbox.left),
        left_indent_pt=0.0,
        right_indent_pt=0.0,
        color_rgb=first_run.color_rgb,
        alpha=first_run.alpha,
        editable=(refusal is None),
        refusal_reason=refusal,
        mcids=mcids,
        editable_object_id=first_run.editable_object_id,
    )


def _persistent_id(prefix: str, page_index: int, occ_path: str, extra: str = "") -> str:
    digest = sha256(f"{prefix}:{page_index}:{occ_path}:{extra}".encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def inspect_page(pdf: pikepdf.Pdf, page_index: int) -> PageModel:
    """Parse one page's content streams, graphics state, fonts, runs, images, and vectors."""
    if not 0 <= page_index < len(pdf.pages):
        raise NativeEditRefusal("PAGE_OUT_OF_RANGE", f"Page {page_index} is out of range (0..{len(pdf.pages) - 1}).")

    tagged = validate_editable_pdf(pdf)
    page = pdf.pages[page_index]
    geom, media_box, user_unit = resolve_page_geometry(page.obj)
    dw, dh = geom.display_size
    display_w = dw * user_unit
    display_h = dh * user_unit

    page_resources = _inherited_attr(page.obj, "/Resources")
    if not isinstance(page_resources, Dictionary):
        page_resources = Dictionary()

    warnings: list[str] = []
    truncated = False
    unlisted_drawing = False
    unlisted_paints: list[tuple[int, int, Rect]] = []
    open_transform_streams: set[int] = set()

    # Collect raw /Contents streams individually so operator spans are exact per stream
    contents_obj = page.obj.get(Name("/Contents"))
    if contents_obj is None:
        streams: list[Stream] = []
    elif isinstance(contents_obj, Array):
        streams = [s for s in contents_obj if isinstance(s, Stream)]
    elif isinstance(contents_obj, Stream):
        streams = [contents_obj]
    else:
        raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Page /Contents has an unsupported structure.")

    fonts: dict[str, FontInfo] = {}
    runs: list[TextRun] = []
    images: list[ImageObject] = []
    vectors: list[VectorObject] = []
    editable_objects = _read_editable_objects(page.obj, warnings)
    off_ocgs = _off_ocg_objgens(pdf)

    def resolve_font(res_dict: Dictionary, res_name: str) -> FontInfo | None:
        clean_res = res_name.lstrip("/")
        font_table = res_dict.get(Name("/Font"))
        if not isinstance(font_table, Dictionary):
            return None
        f_obj = font_table.get(Name("/" + clean_res))
        if not isinstance(f_obj, Dictionary):
            return None
        if clean_res not in fonts and res_dict is page_resources:
            fonts[clean_res] = inspect_font_resource(clean_res, f_obj)
            return fonts[clean_res]
        if clean_res in fonts and fonts[clean_res].objgen == f_obj.objgen:
            return fonts[clean_res]
        cache_key = f"{clean_res}@{f_obj.objgen[0]}:{f_obj.objgen[1]}"
        if cache_key not in fonts:
            fonts[cache_key] = inspect_font_resource(clean_res, f_obj)
        return fonts[cache_key]

    # Seed page-level font dictionary even if unused in operators
    top_fonts = page_resources.get(Name("/Font"))
    if isinstance(top_fonts, Dictionary):
        for fname, fobj in top_fonts.items():
            if isinstance(fobj, Dictionary):
                clean_name = str(fname).lstrip("/")
                fonts[clean_name] = inspect_font_resource(clean_name, fobj)

    op_budget = [0]
    form_ops_cache: dict[tuple[int, int], list[Any]] = {}

    def _resolve_cs_name(res_dict: Dictionary, name_obj: Any) -> str:
        cname = str(name_obj).lstrip("/")
        if cname in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "Pattern"):
            return cname
        cs_tbl = res_dict.get(Name("/ColorSpace"))
        if isinstance(cs_tbl, Dictionary):
            cval = cs_tbl.get(Name("/" + cname))
            if isinstance(cval, Array) and len(cval) >= 1:
                return str(cval[0]).lstrip("/")
            if isinstance(cval, Name):
                return str(cval).lstrip("/")
        return cname

    def _apply_color_components(
        cs_name: str,
        operands: list[Any],
        fallback: tuple[float, float, float],
        res_dict: Dictionary | None = None,
        cs_raw: str = "",
    ) -> tuple[float, float, float]:
        nums: list[float] = []
        for x in operands:
            if isinstance(x, Name):
                continue
            try:
                nums.append(float(x))
            except (TypeError, ValueError):
                pass
        if cs_name in ("DeviceCMYK", "ICCBased") and len(nums) == 4:
            return _cmyk_to_rgb(nums[0], nums[1], nums[2], nums[3])
        if cs_name == "Indexed" and nums and res_dict is not None and cs_raw:
            cs_tbl = res_dict.get(Name("/ColorSpace"))
            cval = cs_tbl.get(Name("/" + cs_raw.lstrip("/"))) if isinstance(cs_tbl, Dictionary) else None
            if isinstance(cval, Array) and len(cval) >= 4:
                base_cs = str(cval[1]).lstrip("/")
                lookup = cval[3]
                raw_lut = bytes(lookup.read_bytes()) if isinstance(lookup, Stream) else bytes(lookup) if isinstance(lookup, (pikepdf.String, bytes)) else b""
                idx = max(0, int(round(nums[0])))
                if base_cs == "DeviceRGB" and len(raw_lut) >= (idx + 1) * 3:
                    return (raw_lut[idx * 3] / 255.0, raw_lut[idx * 3 + 1] / 255.0, raw_lut[idx * 3 + 2] / 255.0)
                if base_cs == "DeviceCMYK" and len(raw_lut) >= (idx + 1) * 4:
                    return _cmyk_to_rgb(*(raw_lut[idx * 4 + j] / 255.0 for j in range(4)))
                if base_cs == "DeviceGray" and len(raw_lut) >= idx + 1:
                    v = raw_lut[idx] / 255.0
                    return (v, v, v)
            return fallback
        if cs_name == "Separation" and nums and res_dict is not None and cs_raw:
            cs_tbl = res_dict.get(Name("/ColorSpace"))
            cval = cs_tbl.get(Name("/" + cs_raw.lstrip("/"))) if isinstance(cs_tbl, Dictionary) else None
            if isinstance(cval, Array) and len(cval) >= 4 and isinstance(cval[3], Dictionary):
                fn = cval[3]
                alt = str(cval[2]).lstrip("/")
                t = max(0.0, min(1.0, nums[0]))
                if int(fn.get(Name("/FunctionType"), 0)) == 2:
                    c0 = [float(v) for v in fn.get(Name("/C0"), [0.0])]
                    c1 = [float(v) for v in fn.get(Name("/C1"), [1.0])]
                    n_exp = float(fn.get(Name("/N"), 1.0))
                    comps = [c0[i] + (t ** n_exp) * (c1[i] - c0[i]) for i in range(min(len(c0), len(c1)))]
                    if alt == "DeviceCMYK" and len(comps) == 4:
                        return _cmyk_to_rgb(*comps)
                    if alt == "DeviceRGB" and len(comps) == 3:
                        return tuple(max(0.0, min(1.0, v)) for v in comps)  # type: ignore[return-value]
                    if alt == "DeviceGray" and len(comps) == 1:
                        v = max(0.0, min(1.0, comps[0]))
                        return (v, v, v)
            return fallback
        if cs_name in ("DeviceRGB", "CalRGB") and len(nums) >= 3:
            return tuple(max(0.0, min(1.0, v)) for v in nums[:3])  # type: ignore[return-value]
        if cs_name in ("DeviceGray", "CalGray") and len(nums) == 1:
            v = max(0.0, min(1.0, nums[0]))
            return (v, v, v)
        return fallback

    def parse_stream_ops(
        ops: list[Any],
        stream_index: int,
        res_dict: Dictionary,
        gs_stack: list[_GState],
        gstate: _GState,
        form_chain: tuple[tuple[int, str, tuple[int, int]], ...],
        mc_stack: list[tuple[str, int | None, str | None, bool]],
        text_state: dict[str, Any],
        q_start_stack: list[tuple[int, int]],
        clip_path: _ClipPath,
    ) -> _GState:
        nonlocal truncated, unlisted_drawing
        cur_path_pts: list[tuple[float, float]] = []
        cur_path_is_rect = True
        path_op_start: int | None = None

        def current_mcid() -> tuple[int | None, str | None]:
            for item in reversed(mc_stack):
                if item[1] is not None:
                    return item[1], item[0]
            return None, None

        def current_edit_obj_id() -> str | None:
            for item in reversed(mc_stack):
                if item[2] is not None:
                    return item[2]
            return None

        def current_oc_hidden() -> bool:
            return any(item[3] for item in mc_stack)

        def current_actual_text() -> bool:
            return any(len(item) > 4 and item[4] for item in mc_stack)

        def emit_text_op(raw_items: list[Any], op_idx: int, op_end: int) -> None:
            if not gstate.font_res:
                return
            font = resolve_font(res_dict, gstate.font_res)
            if font is None:
                return
            tfs = gstate.font_size
            th = gstate.horiz_scale
            tc = gstate.char_space
            tw = gstate.word_space
            trise = gstate.text_rise

            glyphs: list[Glyph] = []
            text_parts: list[str] = []
            all_corners_user: list[tuple[float, float]] = []

            # Un-risen line baseline uses tm * ctm; individual glyphs include text_rise
            base_mat = _mat_mul(text_state["tm"], gstate.ctm)
            baseline_user = _transform_pt(base_mat, 0.0, 0.0)
            baseline_visual = _user_pt_to_visual(geom, user_unit, *baseline_user)
            angle_deg = math.degrees(math.atan2(base_mat[1], base_mat[0]))
            text_scale = math.hypot(base_mat[0], base_mat[1])

            asc_norm = (font.ascent / 1000.0) if font.ascent else 0.75
            desc_norm = (font.descent / 1000.0) if font.descent else -0.22
            if asc_norm <= 0:
                asc_norm = 0.75
            if desc_norm >= 0:
                desc_norm = -0.22

            for item in raw_items:
                if isinstance(item, (bytes, pikepdf.String)):
                    raw_bytes = bytes(item)
                    decoded = _decode_pdf_bytes(raw_bytes, font)
                    for code, ch in decoded:
                        w0 = font.widths.get(code, font.missing_width)
                        trm = _mat_mul([tfs * th, 0.0, 0.0, tfs, 0.0, trise], _mat_mul(text_state["tm"], gstate.ctm))
                        g_orig_u = _transform_pt(trm, 0.0, 0.0)
                        g_orig_v = _user_pt_to_visual(geom, user_unit, *g_orig_u)
                        w_em = w0 / 1000.0
                        corners_u = [
                            _transform_pt(trm, 0.0, desc_norm),
                            _transform_pt(trm, w_em, desc_norm),
                            _transform_pt(trm, w_em, asc_norm),
                            _transform_pt(trm, 0.0, asc_norm),
                        ]
                        all_corners_user.extend(corners_u)
                        g_vrect, g_urect = _user_points_to_visual_rect(geom, user_unit, corners_u)

                        is_space = (not font.is_cid) and code == 32
                        tx = ((w0 / 1000.0) * tfs + tc + (tw if is_space else 0.0)) * th
                        g_end_u = _transform_pt(_mat_mul(text_state["tm"], gstate.ctm), tx, 0.0)
                        g_end_v = _user_pt_to_visual(geom, user_unit, *g_end_u)
                        adv_v = math.hypot(g_end_v[0] - g_orig_v[0], g_end_v[1] - g_orig_v[1])

                        glyphs.append(
                            Glyph(
                                char=ch,
                                code=code,
                                origin_user=g_orig_u,
                                origin_visual=g_orig_v,
                                advance_visual=adv_v,
                                bbox_visual=g_vrect,
                                bbox_user=g_urect,
                                font_size_pt=abs(tfs * math.hypot(gstate.ctm[0], gstate.ctm[1]) * user_unit),
                                char_space=tc,
                                word_space=tw,
                                horiz_scale=th,
                                text_rise=trise,
                            )
                        )
                        text_parts.append(ch)
                        text_state["tm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, tx, 0.0], text_state["tm"])
                else:
                    tj = _num(item, 0.0)
                    tx = -(tj / 1000.0) * tfs * th
                    gap_em = -tj / 1000.0
                    space_em = (font.widths.get(32, 278.0) or 278.0) / 1000.0
                    if gap_em >= max(0.18, space_em * 0.55) and text_parts and text_parts[-1] != " ":
                        sp_orig_u = _transform_pt(_mat_mul(text_state["tm"], gstate.ctm), 0.0, 0.0)
                        sp_orig_v = _user_pt_to_visual(geom, user_unit, *sp_orig_u)
                        sp_end_u = _transform_pt(_mat_mul(text_state["tm"], gstate.ctm), tx, 0.0)
                        sp_end_v = _user_pt_to_visual(geom, user_unit, *sp_end_u)
                        sp_adv_v = math.hypot(sp_end_v[0] - sp_orig_v[0], sp_end_v[1] - sp_orig_v[1])
                        sp_vrect, sp_urect = _user_points_to_visual_rect(geom, user_unit, [sp_orig_u, sp_end_u])
                        glyphs.append(
                            Glyph(
                                char=" ",
                                code=32,
                                origin_user=sp_orig_u,
                                origin_visual=sp_orig_v,
                                advance_visual=sp_adv_v,
                                bbox_visual=sp_vrect,
                                bbox_user=sp_urect,
                                font_size_pt=abs(tfs * math.hypot(gstate.ctm[0], gstate.ctm[1]) * user_unit),
                                char_space=tc,
                                word_space=tw,
                                horiz_scale=th,
                                text_rise=trise,
                            )
                        )
                        text_parts.append(" ")
                    text_state["tm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, tx, 0.0], text_state["tm"])

            run_text = "".join(text_parts)
            if not glyphs:
                return
            run_vrect, run_urect = _user_points_to_visual_rect(geom, user_unit, all_corners_user)
            occ_path = f"s{stream_index}:" + ">".join(
                f"o{c_op}/{rn}[{og[0]},{og[1]}]" for c_op, rn, og in form_chain
            ) + (">" if form_chain else "") + f"o{op_idx}"
            mcid, mcid_tag = current_mcid()
            edit_obj_id = current_edit_obj_id()
            oc_hidden = current_oc_hidden()
            has_actual_text = current_actual_text()
            is_clipped = clip_path.pending or gstate.is_clipped_for(run_urect)
            spans_streams = bool(text_state["in_text"] and text_state["bt_stream_index"] != stream_index)
            eff_size = abs(tfs * text_scale * user_unit)
            run_refusal: str | None = None
            if oc_hidden:
                run_refusal = "Text run belongs to a hidden Optional Content Group (/OC)."
            elif gstate.soft_mask or gstate.blend_mode:
                run_refusal = "Text run uses a soft mask or blend mode that editing cannot keep."
            elif has_actual_text:
                run_refusal = "Text run uses /ActualText marked content; editing cannot safely update extracted text."
            elif gstate.render_mode in (3, 7):
                run_refusal = f"Text run uses non-painted render mode Tr {gstate.render_mode}."
            elif font.capability == "inspect-only":
                run_refusal = f"Font '{font.base_font}' lacks Unicode mapping or supported embedding for native editing."
            elif "\ufffd" in run_text:
                run_refusal = "Text run contains unmapped glyph codes (U+FFFD)."
            elif spans_streams:
                run_refusal = "Text block (BT..ET) spans multiple content streams."
            elif gstate.render_mode != 0:
                run_refusal = f"Text run uses render mode Tr {gstate.render_mode}, which cannot be preserved by paragraph editing."
            elif th != 1.0:
                run_refusal = "Text run uses custom horizontal scaling (Tz), which cannot be preserved by paragraph editing."
            elif tc != 0.0 or tw != 0.0:
                run_refusal = "Text run uses custom character or word spacing (Tc/Tw), which cannot be preserved by paragraph editing."
            elif trise != 0.0:
                run_refusal = "Text run uses baseline rise (Ts), which cannot be preserved by paragraph editing."
            elif tfs <= 0 or not _is_upright_uniform_text_transform(base_mat, geom.rotate, text_scale):
                run_refusal = "Text run has a rotated, skewed, mirrored, or unevenly scaled glyph transform."

            codes_sig = ",".join(str(g.code) for g in glyphs[:64])
            id_payload = f"{run_text}|c={codes_sig}|f={font.objgen[0]}:{font.objgen[1]}"
            runs.append(
                TextRun(
                    id=_persistent_id("run", page_index, occ_path, id_payload),
                    text=run_text,
                    font_resource=gstate.font_res,
                    font_base=font.base_font,
                    font_size_pt=eff_size if eff_size > 0 else abs(tfs),
                    color_rgb=gstate.fill_rgb,
                    alpha=gstate.fill_alpha,
                    bbox_visual=run_vrect,
                    bbox_user=run_urect,
                    baseline_visual=baseline_visual,
                    baseline_user=baseline_user,
                    angle_deg=angle_deg,
                    stream_index=stream_index,
                    op_start=op_idx,
                    op_end=op_end,
                    bt_op_start=text_state["bt_op_start"],
                    et_op_end=op_end,
                    form_chain=form_chain,
                    occurrence_path=occ_path,
                    mcid=mcid,
                    mcid_tag=mcid_tag,
                    clipped=is_clipped,
                    char_space=tc,
                    word_space=tw,
                    horiz_scale=th,
                    text_rise=trise,
                    glyphs=glyphs,
                    editable_object_id=edit_obj_id,
                    render_mode=gstate.render_mode,
                    font_capability=font.capability,
                    oc_hidden=oc_hidden,
                    editable=(run_refusal is None),
                    refusal_reason=run_refusal,
                    color_ops=gstate.fill_color_ops,
                    clip_rects_user=tuple(tuple(r) for r in gstate.clip_rects_user),
                    nonrect_clip=gstate.nonrect_clip,
                )
            )

        for op_idx, item in enumerate(ops):
            op_budget[0] += 1
            if op_budget[0] > MAX_PAGE_OPERATORS:
                truncated = True
                warnings.append("Page operator count exceeded safety cap; remaining operators skipped.")
                break
            operands, operator = item
            op_name = str(operator)
            if op_name in ("m", "l", "c", "v", "y") or (op_name == "re" and len(operands) != 4):
                clip_path.complex = True

            if op_name == "q":
                gs_stack.append(gstate.clone())
                q_start_stack.append((stream_index, op_idx))
            elif op_name == "Q":
                if gs_stack:
                    gstate = gs_stack.pop()
                if q_start_stack:
                    q_start_stack.pop()
            elif op_name == "cm" and len(operands) == 6:
                m = [_num(x) for x in operands]
                gstate.ctm = _mat_mul(m, gstate.ctm)
            elif op_name == "gs" and len(operands) == 1:
                ext_name = str(operands[0]).lstrip("/")
                ext_table = res_dict.get(Name("/ExtGState"))
                if isinstance(ext_table, Dictionary):
                    ext_dict = ext_table.get(Name("/" + ext_name))
                    if isinstance(ext_dict, Dictionary):
                        if Name("/ca") in ext_dict:
                            gstate.fill_alpha = max(0.0, min(1.0, _num(ext_dict.get(Name("/ca")), 1.0)))
                        if Name("/CA") in ext_dict:
                            gstate.stroke_alpha = max(0.0, min(1.0, _num(ext_dict.get(Name("/CA")), 1.0)))
                        if Name("/SMask") in ext_dict:
                            gstate.soft_mask = ext_dict.get(Name("/SMask")) != Name("/None")
                        if Name("/BM") in ext_dict:
                            gstate.blend_mode = _is_special_blend(ext_dict.get(Name("/BM")))
            elif op_name in ("W", "W*"):
                clip_path.pending = True
            elif op_name == "w" and len(operands) == 1:
                gstate.line_width = max(0.0, _num(operands[0], 1.0))
            elif op_name == "cs" and len(operands) == 1:
                gstate.fill_cs_raw = str(operands[0])
                gstate.fill_cs = _resolve_cs_name(res_dict, operands[0])
                gstate.fill_rgb = (0.0, 0.0, 0.0)
                gstate.fill_color_ops = (("cs", (gstate.fill_cs_raw,)),)
            elif op_name == "CS" and len(operands) == 1:
                gstate.stroke_cs = _resolve_cs_name(res_dict, operands[0])
            elif op_name == "rg" and len(operands) == 3:
                vals = tuple(max(0.0, min(1.0, _num(c))) for c in operands)
                gstate.fill_cs = "DeviceRGB"
                gstate.fill_cs_raw = "/DeviceRGB"
                gstate.fill_rgb = vals  # type: ignore[assignment]
                gstate.fill_color_ops = (("rg", vals),)
            elif op_name == "RG" and len(operands) == 3:
                gstate.stroke_cs = "DeviceRGB"
                gstate.stroke_rgb = tuple(max(0.0, min(1.0, _num(c))) for c in operands)  # type: ignore[assignment]
            elif op_name == "g" and len(operands) == 1:
                v = max(0.0, min(1.0, _num(operands[0])))
                gstate.fill_cs = "DeviceGray"
                gstate.fill_cs_raw = "/DeviceGray"
                gstate.fill_rgb = (v, v, v)
                gstate.fill_color_ops = (("g", (v,)),)
            elif op_name == "G" and len(operands) == 1:
                gstate.stroke_cs = "DeviceGray"
                v = max(0.0, min(1.0, _num(operands[0])))
                gstate.stroke_rgb = (v, v, v)
            elif op_name == "k" and len(operands) == 4:
                cvals = tuple(max(0.0, min(1.0, _num(c))) for c in operands)
                gstate.fill_cs = "DeviceCMYK"
                gstate.fill_cs_raw = "/DeviceCMYK"
                gstate.fill_rgb = _cmyk_to_rgb(*cvals)
                gstate.fill_color_ops = (("k", cvals),)
            elif op_name == "K" and len(operands) == 4:
                gstate.stroke_cs = "DeviceCMYK"
                gstate.stroke_rgb = _cmyk_to_rgb(*[_num(c) for c in operands])
            elif op_name in ("sc", "scn"):
                gstate.fill_rgb = _apply_color_components(gstate.fill_cs, operands, gstate.fill_rgb, res_dict, gstate.fill_cs_raw)
                frozen_sc = tuple(str(x) if isinstance(x, Name) else float(_num(x)) for x in operands)
                gstate.fill_color_ops = (("cs", (gstate.fill_cs_raw,)), (op_name, frozen_sc))
            elif op_name in ("SC", "SCN"):
                gstate.stroke_rgb = _apply_color_components(gstate.stroke_cs, operands, gstate.stroke_rgb, res_dict, "")
            elif op_name == "BMC" and len(operands) >= 1:
                mc_stack.append((str(operands[0]).lstrip("/"), None, None, False, False))
            elif op_name == "BDC" and len(operands) >= 2:
                tag = str(operands[0]).lstrip("/")
                props = operands[1]
                mcid_val: int | None = None
                edit_id_val: str | None = None
                oc_off = False
                actual_text_flag = False
                if isinstance(props, Name):
                    prop_tbl = res_dict.get(Name("/Properties"))
                    if isinstance(prop_tbl, Dictionary):
                        props = prop_tbl.get(props, props)
                if isinstance(props, Dictionary):
                    if Name("/ActualText") in props:
                        actual_text_flag = True
                    if Name("/MCID") in props:
                        try:
                            mcid_val = int(props.get(Name("/MCID")))
                        except (TypeError, ValueError):
                            pass
                    if Name("/Id") in props and tag == "LedgerPDFObj":
                        edit_id_val = str(props.get(Name("/Id")))
                    if tag == "OC":
                        if props.objgen in off_ocgs:
                            oc_off = True
                        ocgs_ref = props.get(Name("/OCGs"))
                        if isinstance(ocgs_ref, Dictionary) and ocgs_ref.objgen in off_ocgs:
                            oc_off = True
                        elif isinstance(ocgs_ref, Array):
                            if any(isinstance(o, Dictionary) and o.objgen in off_ocgs for o in ocgs_ref):
                                oc_off = True
                mc_stack.append((tag, mcid_val, edit_id_val, oc_off, actual_text_flag))
            elif op_name == "EMC":
                if mc_stack:
                    mc_stack.pop()
            elif op_name == "BT":
                text_state["in_text"] = True
                text_state["bt_stream_index"] = stream_index
                text_state["bt_op_start"] = op_idx
                text_state["tm"] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
                text_state["tlm"] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
            elif op_name == "ET":
                if text_state["in_text"]:
                    bt_si = text_state["bt_stream_index"]
                    bt_op = text_state["bt_op_start"]
                    for r in reversed(runs):
                        if r.stream_index == stream_index and r.bt_op_start == bt_op and bt_si == stream_index and r.form_chain == form_chain:
                            r.et_op_end = op_idx + 1
                        elif r.bt_op_start == bt_op and bt_si != stream_index and r.form_chain == form_chain:
                            r.et_op_end = op_idx + 1
                            r.editable = False
                            r.refusal_reason = "Text block (BT..ET) spans multiple content streams."
                        else:
                            break
                text_state["in_text"] = False
            elif op_name == "Tf" and len(operands) == 2:
                gstate.font_res = str(operands[0]).lstrip("/")
                gstate.font_size = _num(operands[1], 12.0)
                resolve_font(res_dict, gstate.font_res)
            elif op_name == "Tc" and len(operands) == 1:
                gstate.char_space = _num(operands[0], 0.0)
            elif op_name == "Tw" and len(operands) == 1:
                gstate.word_space = _num(operands[0], 0.0)
            elif op_name == "Tz" and len(operands) == 1:
                gstate.horiz_scale = _num(operands[0], 100.0) / 100.0
            elif op_name == "TL" and len(operands) == 1:
                gstate.leading = _num(operands[0], 0.0)
            elif op_name == "Tr" and len(operands) == 1:
                gstate.render_mode = int(_num(operands[0], 0.0))
            elif op_name == "Ts" and len(operands) == 1:
                gstate.text_rise = _num(operands[0], 0.0)
            elif op_name == "Tm" and len(operands) == 6:
                text_state["tm"] = [_num(x) for x in operands]
                text_state["tlm"] = list(text_state["tm"])
            elif op_name == "Td" and len(operands) == 2:
                text_state["tlm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, _num(operands[0]), _num(operands[1])], text_state["tlm"])
                text_state["tm"] = list(text_state["tlm"])
            elif op_name == "TD" and len(operands) == 2:
                tx, ty = _num(operands[0]), _num(operands[1])
                gstate.leading = -ty
                text_state["tlm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, tx, ty], text_state["tlm"])
                text_state["tm"] = list(text_state["tlm"])
            elif op_name == "T*":
                text_state["tlm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, 0.0, -gstate.leading], text_state["tlm"])
                text_state["tm"] = list(text_state["tlm"])
            elif op_name == "Tj" and len(operands) == 1:
                emit_text_op([operands[0]], op_idx, op_idx + 1)
            elif op_name == "TJ" and len(operands) == 1 and isinstance(operands[0], Array):
                emit_text_op(list(operands[0]), op_idx, op_idx + 1)
            elif op_name == "'" and len(operands) == 1:
                text_state["tlm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, 0.0, -gstate.leading], text_state["tlm"])
                text_state["tm"] = list(text_state["tlm"])
                emit_text_op([operands[0]], op_idx, op_idx + 1)
            elif op_name == '"' and len(operands) == 3:
                gstate.word_space = _num(operands[0], 0.0)
                gstate.char_space = _num(operands[1], 0.0)
                text_state["tlm"] = _mat_mul([1.0, 0.0, 0.0, 1.0, 0.0, -gstate.leading], text_state["tlm"])
                text_state["tm"] = list(text_state["tlm"])
                emit_text_op([operands[2]], op_idx, op_idx + 1)
            elif op_name in ("m", "l") and len(operands) == 2:
                if path_op_start is None:
                    path_op_start = op_idx
                cur_path_is_rect = False
                cur_path_pts.append(_transform_pt(gstate.ctm, _num(operands[0]), _num(operands[1])))
            elif op_name == "c" and len(operands) == 6:
                if path_op_start is None:
                    path_op_start = op_idx
                cur_path_is_rect = False
                for k in (0, 2, 4):
                    cur_path_pts.append(_transform_pt(gstate.ctm, _num(operands[k]), _num(operands[k + 1])))
            elif op_name in ("v", "y") and len(operands) == 4:
                if path_op_start is None:
                    path_op_start = op_idx
                cur_path_is_rect = False
                for k in (0, 2):
                    cur_path_pts.append(_transform_pt(gstate.ctm, _num(operands[k]), _num(operands[k + 1])))
            elif op_name == "re" and len(operands) == 4:
                if path_op_start is None:
                    path_op_start = op_idx
                if cur_path_pts:
                    cur_path_is_rect = False
                rx, ry, rw, rh = (_num(operands[0]), _num(operands[1]), _num(operands[2]), _num(operands[3]))
                corners = [
                    _transform_pt(gstate.ctm, px, py)
                    for px, py in ((rx, ry), (rx + rw, ry), (rx + rw, ry + rh), (rx, ry + rh))
                ]
                cur_path_pts.extend(corners)
                clip_path.add_rectangle(corners)
            elif op_name in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*"):
                if cur_path_pts:
                    vrect, urect = _user_points_to_visual_rect(geom, user_unit, cur_path_pts)
                    occ_path = f"s{stream_index}:" + ">".join(
                        f"o{c_op}/{rn}[{og[0]},{og[1]}]" for c_op, rn, og in form_chain
                    ) + (">" if form_chain else "") + f"o{path_op_start or op_idx}-{op_idx}"
                    mcid, _ = current_mcid()
                    edit_id = current_edit_obj_id()
                    stroke_rgb = gstate.stroke_rgb if op_name in ("S", "s", "B", "B*", "b", "b*") else None
                    fill_rgb = gstate.fill_rgb if op_name in ("f", "F", "f*", "B", "B*", "b", "b*") else None
                    shape_hint = "rectangle" if (cur_path_is_rect and len(cur_path_pts) == 4) else "path"
                    if edit_id and edit_id in editable_objects:
                        shape_hint = str(editable_objects[edit_id].get("shape", shape_hint))
                    vectors.append(
                        VectorObject(
                            id=_persistent_id("vec", page_index, occ_path, op_name),
                            paint_op=op_name,
                            bbox_visual=vrect,
                            bbox_user=urect,
                            stroke_rgb=stroke_rgb,
                            fill_rgb=fill_rgb,
                            line_width=gstate.line_width,
                            alpha=gstate.fill_alpha if fill_rgb else gstate.stroke_alpha,
                            stream_index=stream_index,
                            op_start=path_op_start if path_op_start is not None else op_idx,
                            op_end=op_idx + 1,
                            form_chain=form_chain,
                            occurrence_path=occ_path,
                            mcid=mcid,
                            editable_object_id=edit_id,
                            shape_hint=shape_hint,
                        )
                    )
                cur_path_pts = []
                cur_path_is_rect = True
                path_op_start = None
                clip_path.finish(gstate)
            elif op_name == "n":
                cur_path_pts = []
                cur_path_is_rect = True
                path_op_start = None
                clip_path.finish(gstate)
            elif op_name in ("sh", "INLINE IMAGE"):
                unlisted_drawing = True
                # A form paints at its outermost Do. Its internal operation numbers
                # cannot be compared with those of the paragraph on the page.
                paint_op = form_chain[0][0] if form_chain else op_idx
                if op_name == "INLINE IMAGE":
                    corners = [_transform_pt(gstate.ctm, x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
                    bounds, _ = _user_points_to_visual_rect(geom, user_unit, corners)
                elif gstate.clip_rects_user:
                    # Each active clip contains the intersection. One suffices as an outer bound.
                    bounds, _ = _user_points_to_visual_rect(geom, user_unit, gstate.clip_rects_user[-1])
                else:
                    bounds = Rect(0, 0, display_w, display_h)
                unlisted_paints.append((stream_index, paint_op, bounds))
            elif op_name == "Do" and len(operands) == 1:
                xname = str(operands[0]).lstrip("/")
                xtable = res_dict.get(Name("/XObject"))
                xobj = xtable.get(Name("/" + xname)) if isinstance(xtable, Dictionary) else None
                if isinstance(xobj, Stream):
                    xsub = xobj.get(Name("/Subtype"))
                    if xsub == Name("/Image"):
                        corners_u = [
                            _transform_pt(gstate.ctm, 0.0, 0.0),
                            _transform_pt(gstate.ctm, 1.0, 0.0),
                            _transform_pt(gstate.ctm, 1.0, 1.0),
                            _transform_pt(gstate.ctm, 0.0, 1.0),
                        ]
                        vrect, urect = _user_points_to_visual_rect(geom, user_unit, corners_u)
                        occ_path = f"s{stream_index}:" + ">".join(
                            f"o{c_op}/{rn}[{og[0]},{og[1]}]" for c_op, rn, og in form_chain
                        ) + (">" if form_chain else "") + f"o{op_idx}"
                        mcid, _ = current_mcid()
                        edit_id = current_edit_obj_id()
                        alt_text = None
                        if edit_id and edit_id in editable_objects:
                            alt_text = editable_objects[edit_id].get("altText")
                        cs_obj = xobj.get(Name("/ColorSpace"))
                        cs_name = str(cs_obj[0] if isinstance(cs_obj, Array) and len(cs_obj) else cs_obj or "Unknown").lstrip("/")
                        q_si, q_oi = q_start_stack[-1] if q_start_stack else (None, None)
                        q_start = q_oi if q_si == stream_index else None
                        is_clipped = clip_path.pending or gstate.is_clipped_for(urect)
                        images.append(
                            ImageObject(
                                id=_persistent_id("img", page_index, occ_path, f"{xobj.objgen}"),
                                resource_name=xname,
                                xobject_objgen=xobj.objgen,
                                pixel_width=int(_num(xobj.get(Name("/Width"), 0))),
                                pixel_height=int(_num(xobj.get(Name("/Height"), 0))),
                                color_space=cs_name,
                                has_alpha=Name("/SMask") in xobj or Name("/Mask") in xobj,
                                bbox_visual=vrect,
                                bbox_user=urect,
                                ctm=tuple(gstate.ctm),  # type: ignore[arg-type]
                                stream_index=stream_index,
                                op_start=op_idx,
                                op_end=op_idx + 1,
                                q_start=q_start,
                                q_end=None,
                                form_chain=form_chain,
                                occurrence_path=occ_path,
                                mcid=mcid,
                                alt_text=alt_text,
                                editable_object_id=edit_id,
                                clipped=is_clipped,
                                alpha=gstate.fill_alpha,
                                clip_rects_user=tuple(tuple(r) for r in gstate.clip_rects_user),
                                nonrect_clip=gstate.nonrect_clip,
                                special_effect=gstate.soft_mask or gstate.blend_mode,
                            )
                        )
                    elif xsub == Name("/Form"):
                        if len(form_chain) >= MAX_FORM_DEPTH or any(og == xobj.objgen for _, _, og in form_chain):
                            truncated = True
                            warnings.append(f"Skipped recursive or deeply nested Form XObject {xname}.")
                            continue
                        form_res = xobj.get(Name("/Resources"))
                        if not isinstance(form_res, Dictionary):
                            form_res = res_dict
                        form_state = gstate.clone()
                        fmat = xobj.get(Name("/Matrix"))
                        if isinstance(fmat, Array) and len(fmat) == 6:
                            form_state.ctm = _mat_mul([_num(v) for v in fmat], form_state.ctm)
                        if xobj.objgen != (0, 0) and xobj.objgen in form_ops_cache:
                            form_ops = form_ops_cache[xobj.objgen]
                        else:
                            try:
                                if len(xobj.get_raw_stream_buffer()) > MAX_STREAM_BYTES * 2:
                                    truncated = True
                                    warnings.append(f"Form XObject {xname} exceeded size safety cap.")
                                    continue
                                form_ops = pikepdf.parse_content_stream(xobj)
                            except Exception as exc:
                                raise NativeEditRefusal("CORRUPT_FORM_XOBJECT", f"Form XObject {xname} could not be parsed.") from exc
                            if xobj.objgen != (0, 0) and len(form_ops_cache) < 256:
                                form_ops_cache[xobj.objgen] = form_ops
                        form_text_state = {
                            "in_text": False,
                            "bt_stream_index": stream_index,
                            "bt_op_start": 0,
                            "tm": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                            "tlm": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                        }
                        parse_stream_ops(
                            form_ops,
                            stream_index,
                            form_res,
                            [],
                            form_state,
                            (*form_chain, (op_idx, xname, xobj.objgen)),
                            list(mc_stack),
                            form_text_state,
                            [],
                            _ClipPath(),
                        )
        return gstate

    gs_stack: list[_GState] = []
    gstate = _GState()
    mc_stack: list[tuple[str, int | None, str | None, bool]] = []
    page_text_state: dict[str, Any] = {
        "in_text": False,
        "bt_stream_index": 0,
        "bt_op_start": 0,
        "tm": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        "tlm": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
    }
    q_start_stack: list[tuple[int, int]] = []
    clip_path = _ClipPath()
    for s_idx, stream in enumerate(streams):
        try:
            if len(stream.get_raw_stream_buffer()) > MAX_STREAM_BYTES * 2:
                truncated = True
                warnings.append(f"Page content stream {s_idx} exceeded size safety cap; remaining operators skipped.")
                break
            ops = pikepdf.parse_content_stream(stream)
        except Exception as exc:
            raise NativeEditRefusal("CORRUPT_CONTENT_STREAM", "Page content stream is corrupt or unreadable.") from exc
        gstate = parse_stream_ops(
            ops,
            s_idx,
            page_resources,
            gs_stack,
            gstate,
            (),
            mc_stack,
            page_text_state,
            q_start_stack,
            clip_path,
        )
        if not all(abs(a - b) < 1e-9 for a, b in zip(gstate.ctm, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0))):
            open_transform_streams.add(s_idx)
        if truncated:
            break

    if isinstance(contents_obj, Array) and len(streams) != len(contents_obj):
        truncated = True
        warnings.append("Page /Contents has entries that are not streams; those entries were skipped.")

    if page_text_state["in_text"]:
        for r in reversed(runs):
            if not r.form_chain and r.bt_op_start == page_text_state["bt_op_start"]:
                r.editable = False
                if not r.refusal_reason:
                    r.refusal_reason = "Text block (BT..ET) is unclosed at end of page stream."
            else:
                break

    # Update shared_count on image XObjects across the entire document
    if images:
        doc_obj_counts = _count_image_xobject_uses(pdf)
        local_counts = Counter(im.xobject_objgen for im in images if im.xobject_objgen != (0, 0))
        for im in images:
            im.shared_count = max(local_counts.get(im.xobject_objgen, 1), doc_obj_counts.get(im.xobject_objgen, 1))

    # Reconstruct textboxes from editable_objects metadata
    text_boxes: list[TextBoxObject] = []
    for obj_id, meta in editable_objects.items():
        if meta.get("kind") == "textbox" and isinstance(meta.get("bbox"), list) and len(meta["bbox"]) == 4:
            b = [float(x) for x in meta["bbox"]]
            text_boxes.append(
                TextBoxObject(
                    id=obj_id,
                    page_index=page_index,
                    text=str(meta.get("text", "")),
                    bbox_visual=Rect(b[0], b[1], b[2], b[3]),
                    font_family=str(meta.get("fontFamily", "Liberation Sans")),
                    font_size_pt=float(meta.get("fontSizePt", 11.0)),
                    bold=bool(meta.get("bold", False)),
                    italic=bool(meta.get("italic", False)),
                    underline=bool(meta.get("underline", False)),
                    strikethrough=bool(meta.get("strikethrough", False)),
                    color_rgb=tuple(float(c) for c in meta.get("colorRgb", [0.0, 0.0, 0.0])),  # type: ignore[arg-type]
                    alpha=float(meta.get("alpha", 1.0)),
                    alignment=str(meta.get("alignment", "left")),
                    line_spacing=float(meta.get("lineSpacing", 1.25)),
                    paragraph_spacing_pt=float(meta.get("paragraphSpacingPt", 4.0)),
                    list_style=str(meta.get("listStyle", "none")),
                    indent_pt=float(meta.get("indentPt", 0.0)),
                    tab_stops_pt=[float(t) for t in meta.get("tabStopsPt", [])],
                    rotation_deg=float(meta.get("rotationDeg", 0.0)),
                    mcid=meta.get("mcid"),
                )
            )

    lines, paragraphs, columns = _build_lines_and_paragraphs(
        page_index, runs, images, vectors, editable_objects, page_rotate=geom.rotate
    )
    if truncated:
        for p in paragraphs:
            p.editable = False
            p.refusal_reason = "The page could not be fully inspected."
    from .layout import exact_alignment, has_stretched_word_spaces, has_uneven_line_gaps, may_hold_several_texts

    # Pages printed from a browser scale the whole page and never undo it. Their paragraphs often sit
    # close enough to be read as one, and an edit would then run them together.
    for p in paragraphs:
        if not p.editable or not any(r.stream_index in open_transform_streams for ln in p.lines for r in ln.runs):
            continue
        middle = (p.bbox_visual.left + p.bbox_visual.right) / 2.0
        if len(p.lines) == 1:
            p.center_x = middle
            continue
        p.alignment = exact_alignment(p)
        p.center_x = middle
        if has_uneven_line_gaps(p):
            p.editable = False
            p.refusal_reason = SEVERAL_PARAGRAPHS
        elif has_stretched_word_spaces(p):
            p.editable = False
            p.refusal_reason = "This text looks justified. Editing it could join separate paragraphs."
        elif may_hold_several_texts(p):
            p.keeps_line_breaks = True
            p.flow_text = "\n".join(ln.text.strip() for ln in p.lines)
    if tagged:
        for p in paragraphs:
            if p.editable and not p.mcids:
                p.warnings = getattr(p, "warnings", [])

    return PageModel(
        schema_version=SCHEMA_VERSION,
        page_index=page_index,
        media_box=media_box,
        crop_box=geom.crop,
        rotation=geom.rotate,
        user_unit=user_unit,
        display_width_pt=display_w,
        display_height_pt=display_h,
        streams_count=len(streams),
        tagged=tagged,
        fonts=fonts,
        runs=runs,
        lines=lines,
        paragraphs=paragraphs,
        columns=columns,
        images=images,
        vectors=vectors,
        text_boxes=text_boxes,
        editable_objects=editable_objects,
        warnings=warnings,
        truncated=truncated,
        unlisted_drawing=unlisted_drawing,
        unlisted_paints=unlisted_paints,
    )


def inspect_document(pdf_bytes_or_path: bytes | str, page_index: int | None = None) -> dict[str, Any]:
    """Inspect a PDF from bytes or path, returning document metadata and inspected pages."""
    sha = None
    if isinstance(pdf_bytes_or_path, str):
        data, sha = read_pdf_snapshot(pdf_bytes_or_path, operation="Inspect PDF")
    else:
        data = pdf_bytes_or_path
        if len(data) > MAX_SOURCE_BYTES:
            raise NativeEditRefusal("FILE_TOO_LARGE", "PDF exceeds the maximum supported file size.")
        sha = sha256(data).hexdigest()

    try:
        with pikepdf.open(BytesIO(data)) as pdf:
            tagged = validate_editable_pdf(pdf)
            page_count = len(pdf.pages)
            indices = [page_index] if page_index is not None else list(range(page_count))
            pages = [inspect_page(pdf, idx).to_public_dict() for idx in indices]
            return {
                "schemaVersion": SCHEMA_VERSION,
                "sha256": sha,
                "pageCount": page_count,
                "tagged": tagged,
                "pages": pages,
            }
    except NativeEditRefusal:
        raise
    except pikepdf.PasswordError as exc:
        raise NativeEditRefusal("UNSUPPORTED_ENCRYPTED", "Encrypted PDFs cannot be edited natively.") from exc
    except Exception as exc:
        raise NativeEditRefusal("CORRUPT_PDF", f"PDF could not be opened safely: {type(exc).__name__}") from exc


def hit_test(
    page_model: PageModel,
    visual_x_pt: float,
    visual_y_pt: float,
    tolerance_pt: float = 2.0,
) -> list[dict[str, Any]]:
    """Return ordered hit targets (most specific first) at visual coordinates (points)."""
    hits: list[tuple[float, dict[str, Any]]] = []
    for tb in page_model.text_boxes:
        if tb.bbox_visual.contains(visual_x_pt, visual_y_pt, tolerance_pt):
            area = tb.bbox_visual.width * tb.bbox_visual.height
            hits.append((area, {"id": tb.id, "kind": "textbox", "bbox": tb.bbox_visual.to_list()}))
    for run in page_model.runs:
        if run.bbox_visual.contains(visual_x_pt, visual_y_pt, tolerance_pt):
            area = run.bbox_visual.width * run.bbox_visual.height
            hits.append((area, {"id": run.id, "kind": "text-run", "text": run.text, "bbox": run.bbox_visual.to_list()}))
    for para in page_model.paragraphs:
        if para.bbox_visual.contains(visual_x_pt, visual_y_pt, tolerance_pt):
            area = para.bbox_visual.width * para.bbox_visual.height
            hits.append((area + 1.0, {"id": para.id, "kind": "paragraph", "text": para.text, "bbox": para.bbox_visual.to_list()}))
    for im in page_model.images:
        if im.bbox_visual.contains(visual_x_pt, visual_y_pt, tolerance_pt):
            area = im.bbox_visual.width * im.bbox_visual.height
            hits.append((area, {"id": im.id, "kind": "image", "bbox": im.bbox_visual.to_list()}))
    for vec in page_model.vectors:
        if vec.bbox_visual.contains(visual_x_pt, visual_y_pt, tolerance_pt):
            area = vec.bbox_visual.width * vec.bbox_visual.height
            hits.append((area + 0.5, {"id": vec.id, "kind": "vector", "bbox": vec.bbox_visual.to_list()}))
    hits.sort(key=lambda item: item[0])
    return [item[1] for item in hits]
