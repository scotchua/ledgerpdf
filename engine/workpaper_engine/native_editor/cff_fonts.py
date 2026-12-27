"""Bounded CFF (Type 1C / CIDFontType0C) reader and subset writer.

A CFF subset embedded in a PDF can only be extended when the same font is installed. Subsetters
renumber glyphs and subroutines, so glyph programs cannot be compared byte for byte. Each glyph is
run through a Type 2 charstring interpreter instead, and the drawn outline and width are compared.

The writer emits a CID-keyed font whose CIDs equal its glyph numbers. Every charstring is written
with its subroutines expanded, so nothing depends on the source font's subroutine tables.

Anything outside the supported subset of the format raises ValueError, and the caller asks the user
instead of guessing.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from string import digits
import struct
from threading import Lock
from typing import Any, Callable

MAX_CFF_GLYPHS = 65_535
MAX_FONT_DICTS = 256
MAX_SUBR_DEPTH = 10
MAX_CHARSTRING_STEPS = 60_000
MAX_CHARSTRING_BYTES = 65_535
MAX_DICT_BYTES = 8_192
MAX_STACK = 513
OUTLINE_TOLERANCE = 0.01

_ROS = 0x0C1E
_CID_COUNT = 0x0C22
_FD_ARRAY = 0x0C24
_FD_SELECT = 0x0C25
_FONT_MATRIX = 0x0C07
_CHARSTRING_TYPE = 0x0C06
_DEFAULT_MATRIX = (0.001, 0.0, 0.0, 0.001, 0.0, 0.0)
_IDENTITY_MATRIX = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

# CFF Standard Strings (Adobe Technical Note 5176, Appendix A).
_STD_STRINGS: tuple[str, ...] = tuple(
    """.notdef space exclam quotedbl numbersign dollar percent ampersand quoteright parenleft parenright
asterisk plus comma hyphen period slash zero one two three four five six seven eight nine colon semicolon
less equal greater question at A B C D E F G H I J K L M N O P Q R S T U V W X Y Z bracketleft backslash
bracketright asciicircum underscore quoteleft a b c d e f g h i j k l m n o p q r s t u v w x y z braceleft
bar braceright asciitilde exclamdown cent sterling fraction yen florin section currency quotesingle
quotedblleft guillemotleft guilsinglleft guilsinglright fi fl endash dagger daggerdbl periodcentered
paragraph bullet quotesinglbase quotedblbase quotedblright guillemotright ellipsis perthousand questiondown
grave acute circumflex tilde macron breve dotaccent dieresis ring cedilla hungarumlaut ogonek caron emdash
AE ordfeminine Lslash Oslash OE ordmasculine ae dotlessi lslash oslash oe germandbls onesuperior logicalnot
mu trademark Eth onehalf plusminus Thorn onequarter divide brokenbar degree thorn threequarters twosuperior
registered minus eth multiply threesuperior copyright Aacute Acircumflex Adieresis Agrave Aring Atilde
Ccedilla Eacute Ecircumflex Edieresis Egrave Iacute Icircumflex Idieresis Igrave Ntilde Oacute Ocircumflex
Odieresis Ograve Otilde Scaron Uacute Ucircumflex Udieresis Ugrave Yacute Ydieresis Zcaron aacute
acircumflex adieresis agrave aring atilde ccedilla eacute ecircumflex edieresis egrave iacute icircumflex
idieresis igrave ntilde oacute ocircumflex odieresis ograve otilde scaron uacute ucircumflex udieresis
ugrave yacute ydieresis zcaron exclamsmall Hungarumlautsmall dollaroldstyle dollarsuperior ampersandsmall
Acutesmall parenleftsuperior parenrightsuperior twodotenleader onedotenleader zerooldstyle oneoldstyle
twooldstyle threeoldstyle fouroldstyle fiveoldstyle sixoldstyle sevenoldstyle eightoldstyle nineoldstyle
commasuperior threequartersemdash periodsuperior questionsmall asuperior bsuperior centsuperior dsuperior
esuperior isuperior lsuperior msuperior nsuperior osuperior rsuperior ssuperior tsuperior ff ffi ffl
parenleftinferior parenrightinferior Circumflexsmall hyphensuperior Gravesmall Asmall Bsmall Csmall Dsmall
Esmall Fsmall Gsmall Hsmall Ismall Jsmall Ksmall Lsmall Msmall Nsmall Osmall Psmall Qsmall Rsmall Ssmall
Tsmall Usmall Vsmall Wsmall Xsmall Ysmall Zsmall colonmonetary onefitted rupiah Tildesmall exclamdownsmall
centoldstyle Lslashsmall Scaronsmall Zcaronsmall Dieresissmall Brevesmall Caronsmall Dotaccentsmall
Macronsmall figuredash hypheninferior Ogoneksmall Ringsmall Cedillasmall questiondownsmall oneeighth
threeeighths fiveeighths seveneighths onethird twothirds zerosuperior foursuperior fivesuperior sixsuperior
sevensuperior eightsuperior ninesuperior zeroinferior oneinferior twoinferior threeinferior fourinferior
fiveinferior sixinferior seveninferior eightinferior nineinferior centinferior dollarinferior periodinferior
commainferior Agravesmall Aacutesmall Acircumflexsmall Atildesmall Adieresissmall Aringsmall AEsmall
Ccedillasmall Egravesmall Eacutesmall Ecircumflexsmall Edieresissmall Igravesmall Iacutesmall
Icircumflexsmall Idieresissmall Ethsmall Ntildesmall Ogravesmall Oacutesmall Ocircumflexsmall Otildesmall
Odieresissmall OEsmall Oslashsmall Ugravesmall Uacutesmall Ucircumflexsmall Udieresissmall Yacutesmall
Thornsmall Ydieresissmall 001.000 001.001 001.002 001.003 Black Bold Book Light Medium Regular Roman
Semibold""".split()
)
STD_STRING_COUNT = 391


def _dict_items(blob: bytes) -> list[tuple[int, list[float], bytes]]:
    """Split a DICT into (operator, operands, raw bytes including the operator)."""
    if len(blob) > MAX_DICT_BYTES:
        raise ValueError("CFF DICT is too long")
    items: list[tuple[int, list[float], bytes]] = []
    operands: list[float] = []
    i = start = 0
    n = len(blob)
    while i < n:
        b0 = blob[i]
        if b0 <= 21:
            op = b0
            i += 1
            if op == 12:
                if i >= n:
                    raise ValueError("Truncated CFF DICT operator")
                op = 0x0C00 | blob[i]
                i += 1
            items.append((op, operands, blob[start:i]))
            operands = []
            start = i
        elif b0 == 28:
            operands.append(float(struct.unpack_from(">h", blob, i + 1)[0]))
            i += 3
        elif b0 == 29:
            operands.append(float(struct.unpack_from(">i", blob, i + 1)[0]))
            i += 5
        elif b0 == 30:
            i += 1
            text = ""
            done = False
            while not done:
                if i >= n:
                    raise ValueError("Truncated CFF real number")
                for nib in (blob[i] >> 4, blob[i] & 0x0F):
                    if nib == 0x0F:
                        done = True
                        break
                    if nib == 0x0D:
                        raise ValueError("Invalid CFF real number")
                    text += (digits + ".EE?-")[nib] if nib != 0x0C else "E-"
                i += 1
            operands.append(float(text))
            if not isfinite(operands[-1]):
                raise ValueError("CFF real number out of range")
        elif 32 <= b0 <= 246:
            operands.append(float(b0 - 139))
            i += 1
        elif 247 <= b0 <= 254:
            if i + 1 >= n:
                raise ValueError("Truncated CFF DICT number")
            if b0 <= 250:
                operands.append(float((b0 - 247) * 256 + blob[i + 1] + 108))
            else:
                operands.append(float(-(b0 - 251) * 256 - blob[i + 1] - 108))
            i += 2
        else:
            raise ValueError("Reserved CFF DICT byte")
        if len(operands) > MAX_STACK:
            raise ValueError("CFF DICT operand overflow")
    if operands:
        raise ValueError("CFF DICT ends without an operator")
    return items


def _read_index(data: bytes, offset: int) -> tuple[list[bytes], int]:
    if offset < 0 or offset + 2 > len(data):
        raise ValueError("Truncated CFF INDEX")
    count = struct.unpack_from(">H", data, offset)[0]
    pos = offset + 2
    if count == 0:
        return [], pos
    if pos >= len(data):
        raise ValueError("Truncated CFF INDEX")
    off_size = data[pos]
    pos += 1
    if not 1 <= off_size <= 4 or pos + (count + 1) * off_size > len(data):
        raise ValueError("Invalid CFF INDEX")
    offsets = [
        int.from_bytes(data[pos + i * off_size : pos + (i + 1) * off_size], "big") for i in range(count + 1)
    ]
    base = pos + (count + 1) * off_size - 1
    if offsets[0] != 1 or any(b < a for a, b in zip(offsets, offsets[1:])) or base + offsets[-1] > len(data):
        raise ValueError("Invalid CFF INDEX offsets")
    return [data[base + a : base + b] for a, b in zip(offsets, offsets[1:])], base + offsets[-1]


@dataclass(frozen=True)
class _FontDict:
    private_items: tuple[tuple[int, bytes], ...]
    default_width: float
    nominal_width: float
    subrs: tuple[bytes, ...]


def encloses_area(points: list[tuple[float, float]]) -> bool:
    """False when every point is on one line, so that a filled contour leaves no mark."""
    x0, y0 = points[0] if points else (0, 0)
    x1, y1 = next((p for p in points if p != (x0, y0)), (x0, y0))
    return any((x1 - x0) * (y - y0) != (x - x0) * (y1 - y0) for x, y in points)


@dataclass(frozen=True)
class CffGlyph:
    """One executed glyph: its advance, absolute outline, and charstring without subroutine calls."""

    width: float
    outline: tuple[tuple[Any, ...], ...]
    charstring: bytes

    @property
    def has_area(self) -> bool:
        """Whether filling the outline can mark the page."""
        contours: list[list[tuple[float, float]]] = []
        for op, *values in self.outline:
            if op == "M":
                contours.append([])
            contours[-1].extend(zip(values[::2], values[1::2]))
        return any(map(encloses_area, contours))


class CffFont:
    """A single-font CFF program.

    max_steps limits the charstring work of the whole font. max_cache_bytes bounds the retained
    outlines and expanded charstrings of a cached face.
    A font without standard_scaling can say which glyphs it has, but is never matched or copied.
    """

    def __init__(self, data: bytes, max_steps: int | None = None, max_cache_bytes: int | None = None) -> None:
        self.standard_scaling = True
        self._max_steps = max_steps
        self._steps = 0
        self._max_cache_bytes = max_cache_bytes
        self._cache_bytes = 0
        self._glyph_lock = Lock()
        self._subr_tables: dict[int, tuple[bytes, ...]] = {}
        try:
            self._parse(data)
        except (struct.error, IndexError, OverflowError) as exc:
            raise ValueError("Corrupt CFF program") from exc
        self._glyphs: dict[int, CffGlyph] = {}

    def _parse(self, data: bytes) -> None:
        if len(data) < 4 or data[0] != 1 or data[2] < 4:
            raise ValueError("Unsupported CFF header")
        names, pos = _read_index(data, data[2])
        tops, pos = _read_index(data, pos)
        self._strings, pos = _read_index(data, pos)
        self._gsubrs, pos = _read_index(data, pos)
        if len(names) != 1 or len(tops) != 1:
            raise ValueError("CFF must hold exactly one font")
        self.name = names[0].decode("latin-1")
        top = {op: args for op, args, _raw in _dict_items(tops[0])}
        if top.get(_CHARSTRING_TYPE, [2.0]) != [2.0]:
            raise ValueError("Only Type 2 charstrings are supported")
        self.is_cid = _ROS in top
        if not top.get(17):
            raise ValueError("CFF has no glyphs")
        self._charstrings, _ = _read_index(data, int(top[17][0]))
        self.num_glyphs = len(self._charstrings)
        if not 1 <= self.num_glyphs <= MAX_CFF_GLYPHS:
            raise ValueError("Invalid CFF glyph count")
        self.bbox = tuple(top.get(5, [0.0, 0.0, 0.0, 0.0]))

        top_matrix = tuple(top[_FONT_MATRIX]) if _FONT_MATRIX in top else None
        if self.is_cid:
            if not top.get(_FD_ARRAY) or not top.get(_FD_SELECT):
                raise ValueError("CID font lacks its font dictionaries")
            fd_blobs, _ = _read_index(data, int(top[_FD_ARRAY][0]))
            if not 1 <= len(fd_blobs) <= MAX_FONT_DICTS:
                raise ValueError("Invalid CFF font dictionary count")
            self._fds = []
            for blob in fd_blobs:
                fd = {op: args for op, args, _raw in _dict_items(blob)}
                fd_matrix = tuple(fd[_FONT_MATRIX]) if _FONT_MATRIX in fd else None
                if (top_matrix, fd_matrix) not in {
                    (None, None),
                    (None, _DEFAULT_MATRIX),
                    (_DEFAULT_MATRIX, None),
                    (_DEFAULT_MATRIX, _IDENTITY_MATRIX),
                }:
                    self.standard_scaling = False
                self._fds.append(self._read_private(data, fd))
            self._fd_select = self._read_fd_select(data, int(top[_FD_SELECT][0]))
        else:
            if top_matrix not in (None, _DEFAULT_MATRIX):
                self.standard_scaling = False
            self._fds = [self._read_private(data, top)]
            self._fd_select = bytes(self.num_glyphs)

        charset_off = int(top.get(15, [0.0])[0])
        self.charset = self._read_charset(data, charset_off)
        self._encoding_off = int(top.get(16, [0.0])[0])
        self._data = data
        if self.is_cid:
            self._gid_by_cid = {cid: gid for gid, cid in reversed(list(enumerate(self.charset)))}
            self._gid_by_name: dict[str, int] = {}
        else:
            self._gid_by_cid = {}
            self._gid_by_name = {self._string(s): g for g, s in reversed(list(enumerate(self.charset)))}

    def _string(self, sid: int) -> str:
        if sid < STD_STRING_COUNT:
            return _STD_STRINGS[sid]
        idx = sid - STD_STRING_COUNT
        if idx >= len(self._strings):
            raise ValueError("CFF string out of range")
        return self._strings[idx].decode("latin-1")

    def _read_subrs(self, data: bytes, off: int) -> tuple[bytes, ...]:
        # Font dictionaries can share one table. Tables that overlap would multiply its size.
        if off not in self._subr_tables:
            self._subr_tables[off] = tuple(_read_index(data, off)[0])
            if sum(len(s) for table in self._subr_tables.values() for s in table) > len(data):
                raise ValueError("Overlapping CFF subroutines")
        return self._subr_tables[off]

    def _read_private(self, data: bytes, owner: dict[int, list[float]]) -> _FontDict:
        if len(owner.get(18, [])) != 2:
            return _FontDict((), 0.0, 0.0, ())
        size, off = (int(v) for v in owner[18])
        if size < 0 or off < 0 or off + size > len(data):
            raise ValueError("CFF private data out of range")
        items = _dict_items(data[off : off + size])
        values = {op: args for op, args, _raw in items}
        subrs = self._read_subrs(data, off + int(values[19][0])) if values.get(19) else ()
        return _FontDict(
            tuple((op, raw) for op, _args, raw in items if op != 19),
            (values.get(20) or [0.0])[0],
            (values.get(21) or [0.0])[0],
            subrs,
        )

    def _read_fd_select(self, data: bytes, off: int) -> bytes:
        fmt = data[off]
        if fmt == 0:
            out = data[off + 1 : off + 1 + self.num_glyphs]
        elif fmt == 3:
            count = struct.unpack_from(">H", data, off + 1)[0]
            buf = bytearray()
            for i in range(count):
                first, fd, nxt = struct.unpack_from(">HBH", data, off + 3 + 3 * i)
                if first != len(buf) or nxt <= first or nxt > self.num_glyphs:
                    raise ValueError("Invalid CFF font selection")
                buf.extend(bytes([fd]) * (nxt - first))
            out = bytes(buf)
        else:
            raise ValueError("Unsupported CFF font selection")
        if len(out) != self.num_glyphs or max(out) >= len(self._fds):
            raise ValueError("Invalid CFF font selection")
        return out

    def _read_charset(self, data: bytes, off: int) -> tuple[int, ...]:
        n = self.num_glyphs
        if off == 0 and not self.is_cid:
            if n > 229:
                raise ValueError("Invalid ISOAdobe charset")
            return tuple(range(n))
        if off <= 2:
            raise ValueError("Unsupported predefined CFF charset")
        fmt = data[off]
        pos = off + 1
        if fmt == 0:
            return (0, *struct.unpack_from(f">{n - 1}H", data, pos))
        if fmt not in (1, 2):
            raise ValueError("Unsupported CFF charset")
        sids = [0]
        while len(sids) < n:
            first, left = struct.unpack_from(">HB" if fmt == 1 else ">HH", data, pos)
            pos += 3 if fmt == 1 else 4
            sids.extend(range(first, first + min(left, n - len(sids) - 1) + 1))
        return tuple(sids)

    def gid_for_cid(self, cid: int) -> int | None:
        """Glyph for a CID. A name-keyed font inside a CID font uses CIDs as glyph numbers."""
        if self.is_cid:
            return self._gid_by_cid.get(cid)
        return cid if 0 <= cid < self.num_glyphs else None

    def gid_for_name(self, name: str) -> int | None:
        return self._gid_by_name.get(name)

    def gid_for_standard_code(self, code: float) -> int | None:
        """Glyph for a StandardEncoding code. Renderers look for the standard string's own number."""
        from reportlab.pdfbase import _fontdata

        if self.is_cid:
            return None
        name = _fontdata.StandardEncoding[int(code)] if 0 <= code <= 255 and code == int(code) else None
        sid = _STD_STRINGS.index(name) if name in _STD_STRINGS else None
        return self.charset.index(sid) if sid in self.charset else None

    def builtin_encoding(self) -> dict[int, int] | None:
        """{code: glyph} from the font's own encoding, or None when it uses a predefined one."""
        off = self._encoding_off
        if self.is_cid or off <= 1:
            return None
        data = self._data
        try:
            fmt = data[off]
            count = data[off + 1]
            pos = off + 2
            out: dict[int, int] = {}
            if fmt & 0x7F == 0:
                for gid in range(1, count + 1):
                    out[data[pos]] = gid
                    pos += 1
            elif fmt & 0x7F == 1:
                gid = 1
                for _ in range(count):
                    first, left = data[pos], data[pos + 1]
                    pos += 2
                    for code in range(first, first + left + 1):
                        out[code] = gid
                        gid += 1
            else:
                raise ValueError("Unsupported CFF encoding")
            if fmt & 0x80:
                extra = data[pos]
                for i in range(extra):
                    code, sid = struct.unpack_from(">BH", data, pos + 1 + 3 * i)
                    named = self.gid_for_name(self._string(sid))
                    if named is not None:
                        out[code] = named
        except (IndexError, struct.error) as exc:
            raise ValueError("Corrupt CFF encoding") from exc
        return {code: gid for code, gid in out.items() if code <= 255 and gid < self.num_glyphs}

    def glyph(self, gid: int) -> CffGlyph:
        if not 0 <= gid < self.num_glyphs:
            raise ValueError("CFF glyph out of range")
        with self._glyph_lock:
            done = self._glyphs.get(gid)
            if done is not None:
                return done
            remaining = MAX_CHARSTRING_STEPS if self._max_steps is None else self._max_steps - self._steps
            if remaining <= 0:
                raise ValueError("CFF font is too complex")
            run = _Type2Run(self._fds[self._fd_select[gid]], self._gsubrs, min(remaining, MAX_CHARSTRING_STEPS))
            try:
                done = run.run(self._charstrings[gid])
            except (IndexError, struct.error, ZeroDivisionError, OverflowError) as exc:
                raise ValueError(f"Corrupt CFF glyph {gid}") from exc
            finally:
                self._steps += run.steps
            if self._max_cache_bytes is not None:
                # Charge for Python objects as well as the expanded bytes. Curves hold six coordinates.
                cost = 512 + len(done.charstring) + 256 * len(done.outline)
                if self._cache_bytes + cost > self._max_cache_bytes:
                    raise ValueError("CFF font outline cache limit exceeded")
                self._cache_bytes += cost
            self._glyphs[gid] = done
            return done

    def font_dict_index(self, gid: int) -> int:
        return self._fd_select[gid]

    def private_bytes(self, fd_index: int) -> bytes:
        """The private DICT without its subroutine pointer (charstrings are written expanded)."""
        return b"".join(raw for _op, raw in self._fds[fd_index].private_items)


def _encode_charstring_number(value: float) -> bytes:
    if value == int(value) and -32768 <= value <= 32767:
        v = int(value)
        if -107 <= v <= 107:
            return bytes([v + 139])
        if 108 <= v <= 1131:
            return bytes([247 + ((v - 108) >> 8), (v - 108) & 0xFF])
        if -1131 <= v <= -108:
            return bytes([251 + ((-v - 108) >> 8), (-v - 108) & 0xFF])
        return b"\x1c" + struct.pack(">h", v)
    fixed = round(value * 65536)
    if not -(1 << 31) <= fixed < (1 << 31):
        raise ValueError("Charstring number out of range")
    return b"\xff" + struct.pack(">i", fixed)


class AccentedGlyph(ValueError):
    """endchar with four operands: a letter and an accent, each by its StandardEncoding code."""

    def __init__(self, base: float, accent: float) -> None:
        super().__init__("Accents built from two glyphs are not supported")
        self.parts = (base, accent)


class _Type2Run:
    """Executes one Type 2 charstring, collecting its outline and an expanded copy."""

    def __init__(self, fd: _FontDict, gsubrs: list[bytes], max_steps: int) -> None:
        self.fd = fd
        self.gsubrs = gsubrs
        self.stack: list[float] = []
        self.out = bytearray()
        self.path: list[tuple[Any, ...]] = []
        self.pending_move: tuple[float, float] | None = None
        self.x = self.y = 0.0
        self.hints = 0
        self.width: float | None = None
        self.width_seen = False
        self.steps = 0
        self.max_steps = max_steps
        self.ended = False

    def run(self, code: bytes) -> CffGlyph:
        self._exec(code, 0)
        if not self.ended:
            raise ValueError("Charstring does not end")
        width = self.fd.default_width if self.width is None else self.fd.nominal_width + self.width
        return CffGlyph(width, tuple(self.path), bytes(self.out))

    # Output

    def _emit(self, op: bytes) -> None:
        """Write the operands exactly as they are on the stack, then the operator, and clear."""
        for value in self.stack:
            self.out += _encode_charstring_number(value)
        self.out += op
        self.stack.clear()
        if len(self.out) > MAX_CHARSTRING_BYTES:
            raise ValueError("Expanded charstring is too long")

    # Path

    def _move(self, dx: float, dy: float) -> None:
        self.x += dx
        self.y += dy
        self.pending_move = (self.x, self.y)

    def _start(self) -> None:
        if self.pending_move is not None:
            self.path.append(("M", *self.pending_move))
            self.pending_move = None
        elif not self.path:
            raise ValueError("Charstring draws before moving")

    def _line(self, dx: float, dy: float) -> None:
        if dx == 0 and dy == 0:
            return
        self._start()
        self.x += dx
        self.y += dy
        self.path.append(("L", self.x, self.y))

    def _curve(self, d: tuple[float, ...] | list[float]) -> None:
        self._start()
        x1, y1 = self.x + d[0], self.y + d[1]
        x2, y2 = x1 + d[2], y1 + d[3]
        self.x, self.y = x2 + d[4], y2 + d[5]
        self.path.append(("C", x1, y1, x2, y2, self.x, self.y))

    # Interpreter

    def _take_width(self, expected: int | None) -> list[float]:
        """Remove the optional leading width. expected None means any even operand count."""
        args = list(self.stack)
        if not self.width_seen:
            self.width_seen = True
            has_width = len(args) % 2 == 1 if expected is None else len(args) == expected + 1
            if has_width:
                self.width = args.pop(0)
        if (len(args) % 2 if expected is None else len(args) != expected):
            raise ValueError("Unexpected charstring operands")
        return args

    def _subr(self, subrs: tuple[bytes, ...] | list[bytes], depth: int) -> None:
        bias = 107 if len(subrs) < 1240 else 1131 if len(subrs) < 33900 else 32768
        raw = self.stack.pop()
        index = int(raw) + bias
        if raw != int(raw) or not 0 <= index < len(subrs):
            raise ValueError("Charstring subroutine out of range")
        self._exec(subrs[index], depth + 1)

    def _exec(self, code: bytes, depth: int) -> None:
        if depth > MAX_SUBR_DEPTH:
            raise ValueError("Charstring subroutines nest too deeply")
        i = 0
        n = len(code)
        while i < n and not self.ended:
            if self.steps >= self.max_steps or len(self.stack) > MAX_STACK:
                raise ValueError("Charstring is too complex")
            self.steps += 1
            b0 = code[i]
            i += 1
            if b0 >= 32:
                if b0 <= 246:
                    self.stack.append(float(b0 - 139))
                elif b0 <= 250:
                    self.stack.append(float((b0 - 247) * 256 + code[i] + 108))
                    i += 1
                elif b0 <= 254:
                    self.stack.append(float(-(b0 - 251) * 256 - code[i] - 108))
                    i += 1
                else:
                    self.stack.append(struct.unpack_from(">i", code, i)[0] / 65536.0)
                    i += 4
                continue
            if b0 == 28:
                self.stack.append(float(struct.unpack_from(">h", code, i)[0]))
                i += 2
            elif b0 == 10:
                self._subr(self.fd.subrs, depth)
            elif b0 == 29:
                self._subr(self.gsubrs, depth)
            elif b0 == 11:
                return
            elif b0 == 14:
                if len(self.stack) == 4 or (len(self.stack) == 5 and not self.width_seen):
                    raise AccentedGlyph(self.stack[-2], self.stack[-1])
                self._take_width(0)
                self._emit(b"\x0e")
                self.ended = True
            elif b0 in (1, 3, 18, 23):
                self.hints += len(self._take_width(None)) // 2
                self._emit(bytes([b0]))
            elif b0 in (19, 20):
                self.hints += len(self._take_width(None)) // 2
                size = (self.hints + 7) // 8
                if i + size > n:
                    raise ValueError("Truncated hint mask")
                self._emit(bytes([b0]) + code[i : i + size])
                i += size
            elif b0 == 21:
                dx, dy = self._take_width(2)
                self._move(dx, dy)
                self._emit(b"\x15")
            elif b0 in (4, 22):
                (d,) = self._take_width(1)
                self._move(*((0.0, d) if b0 == 4 else (d, 0.0)))
                self._emit(bytes([b0]))
            elif b0 == 12:
                self._escape(code[i])
                i += 1
            elif b0 in _PATH_OPS:
                if not self.width_seen or not self.stack:
                    raise ValueError("Charstring draws before moving")
                _PATH_OPS[b0](self, list(self.stack))
                self._emit(bytes([b0]))
            else:
                raise ValueError("Unsupported charstring operator")

    def _escape(self, op: int) -> None:
        s = self.stack
        if op == 0:
            return  # dotsection: an old hinting operator that draws nothing
        if op in _FLEX_OPS:
            _FLEX_OPS[op](self, list(s))
            self._emit(bytes([12, op]))
        elif op == 12:
            b, a = s.pop(), s.pop()
            s.append(a / b)
        elif op == 14:
            s.append(-s.pop())
        elif op in (10, 11, 24):
            b, a = s.pop(), s.pop()
            s.append(a + b if op == 10 else a - b if op == 11 else a * b)
        else:
            raise ValueError("Unsupported charstring operator")

    def _rlineto(self, a: list[float]) -> None:
        if len(a) % 2:
            raise ValueError("Unexpected charstring operands")
        for k in range(0, len(a), 2):
            self._line(a[k], a[k + 1])

    def _hvlineto(self, a: list[float], horizontal: bool) -> None:
        for d in a:
            self._line(*((d, 0.0) if horizontal else (0.0, d)))
            horizontal = not horizontal

    def _rrcurveto(self, a: list[float]) -> None:
        if len(a) % 6:
            raise ValueError("Unexpected charstring operands")
        for k in range(0, len(a), 6):
            self._curve(a[k : k + 6])

    def _rcurveline(self, a: list[float]) -> None:
        self._rrcurveto(a[:-2])
        self._line(a[-2], a[-1])

    def _rlinecurve(self, a: list[float]) -> None:
        self._rlineto(a[:-6])
        self._curve(a[-6:])

    def _hhvvcurveto(self, a: list[float], horizontal: bool) -> None:
        cross = a.pop(0) if len(a) % 4 == 1 else 0.0
        if len(a) % 4:
            raise ValueError("Unexpected charstring operands")
        for k in range(0, len(a), 4):
            d1, x2, y2, d3 = a[k : k + 4]
            self._curve((d1, cross, x2, y2, d3, 0.0) if horizontal else (cross, d1, x2, y2, 0.0, d3))
            cross = 0.0

    def _hvvhcurveto(self, a: list[float], horizontal: bool) -> None:
        last = a.pop() if len(a) % 4 == 1 else 0.0
        if len(a) % 4:
            raise ValueError("Unexpected charstring operands")
        for k in range(0, len(a), 4):
            d1, x2, y2, d3 = a[k : k + 4]
            tail = last if k + 4 == len(a) else 0.0
            self._curve((d1, 0.0, x2, y2, tail, d3) if horizontal else (0.0, d1, x2, y2, d3, tail))
            horizontal = not horizontal

    def _flex(self, a: list[float]) -> None:
        if len(a) != 13:
            raise ValueError("Unexpected charstring operands")
        self._curve(a[0:6])
        self._curve(a[6:12])

    def _hflex(self, a: list[float]) -> None:
        dx1, dx2, dy2, dx3, dx4, dx5, dx6 = a
        self._curve((dx1, 0.0, dx2, dy2, dx3, 0.0))
        self._curve((dx4, 0.0, dx5, -dy2, dx6, 0.0))

    def _hflex1(self, a: list[float]) -> None:
        dx1, dy1, dx2, dy2, dx3, dx4, dx5, dy5, dx6 = a
        self._curve((dx1, dy1, dx2, dy2, dx3, 0.0))
        self._curve((dx4, 0.0, dx5, dy5, dx6, -(dy1 + dy2 + dy5)))

    def _flex1(self, a: list[float]) -> None:
        if len(a) != 11:
            raise ValueError("Unexpected charstring operands")
        dx = sum(a[0:10:2])
        dy = sum(a[1:10:2])
        self._curve(a[0:6])
        self._curve((*a[6:10], *((a[10], -dy) if abs(dx) > abs(dy) else (-dx, a[10]))))


_PATH_OPS: dict[int, Callable[[_Type2Run, list[float]], None]] = {
    5: _Type2Run._rlineto,
    6: lambda run, a: run._hvlineto(a, True),
    7: lambda run, a: run._hvlineto(a, False),
    8: _Type2Run._rrcurveto,
    24: _Type2Run._rcurveline,
    25: _Type2Run._rlinecurve,
    26: lambda run, a: run._hhvvcurveto(a, False),
    27: lambda run, a: run._hhvvcurveto(a, True),
    30: lambda run, a: run._hvvhcurveto(a, False),
    31: lambda run, a: run._hvvhcurveto(a, True),
}
_FLEX_OPS: dict[int, Callable[[_Type2Run, list[float]], None]] = {
    34: _Type2Run._hflex,
    35: _Type2Run._flex,
    36: _Type2Run._hflex1,
    37: _Type2Run._flex1,
}


def same_glyph(a: CffGlyph, b: CffGlyph) -> bool:
    """True when both glyphs have the same advance and draw the same outline."""
    if abs(a.width - b.width) > OUTLINE_TOLERANCE or len(a.outline) != len(b.outline):
        return False
    return all(
        p[0] == q[0] and all(abs(u - v) <= OUTLINE_TOLERANCE for u, v in zip(p[1:], q[1:]))
        for p, q in zip(a.outline, b.outline)
    )


def _index(items: list[bytes]) -> bytes:
    if not items:
        return b"\x00\x00"
    offsets = [1]
    for item in items:
        offsets.append(offsets[-1] + len(item))
    size = max(1, (offsets[-1].bit_length() + 7) // 8)
    return struct.pack(">HB", len(items), size) + b"".join(o.to_bytes(size, "big") for o in offsets) + b"".join(items)


def _dict_int(value: int) -> bytes:
    return b"\x1d" + struct.pack(">i", value)


def build_cid_subset(font: CffFont, gids: list[int], font_name: str) -> bytes:
    """Write a CID-keyed CFF holding gids in order. gids[0] must be 0; CID equals the new glyph number."""
    if not gids or gids[0] != 0 or len(gids) > MAX_CFF_GLYPHS:
        raise ValueError("A CFF subset must start with .notdef")
    if not font.standard_scaling:
        raise ValueError("Unsupported CFF scaling")
    used_fds = sorted({font.font_dict_index(g) for g in gids})
    fd_map = {old: new for new, old in enumerate(used_fds)}
    n = len(gids)
    header = b"\x01\x00\x04\x04"
    name = font_name.encode("ascii")
    name_index = _index([name])
    string_index = _index([b"Adobe", b"Identity", name])
    gsubr_index = _index([])
    charset = b"\x02" + struct.pack(">HH", 1, n - 2) if n > 1 else b"\x00"
    fd_select = b"\x00" + bytes(fd_map[font.font_dict_index(g)] for g in gids)
    charstrings = _index([font.glyph(g).charstring for g in gids])
    privates = [font.private_bytes(fd) for fd in used_fds]
    bbox = [round(v) for v in font.bbox] if len(font.bbox) == 4 else [0, 0, 0, 0]

    def top_dict(offsets: tuple[int, int, int, int]) -> bytes:
        charset_off, select_off, chars_off, array_off = offsets
        return b"".join(
            (
                _dict_int(STD_STRING_COUNT), _dict_int(STD_STRING_COUNT + 1), _dict_int(0), b"\x0c\x1e",
                *(_dict_int(v) for v in bbox), b"\x05",
                _dict_int(n), b"\x0c\x22",
                _dict_int(charset_off), b"\x0f",
                _dict_int(select_off), b"\x0c\x25",
                _dict_int(chars_off), b"\x11",
                _dict_int(array_off), b"\x0c\x24",
            )
        )

    # Every number above has a fixed size, so the layout is known before the offsets are.
    top_len = len(_index([top_dict((0, 0, 0, 0))]))
    charset_off = len(header) + len(name_index) + top_len + len(string_index) + len(gsubr_index)
    select_off = charset_off + len(charset)
    chars_off = select_off + len(fd_select)
    pos = chars_off + len(charstrings)
    fd_blobs: list[bytes] = []
    for private in privates:
        fd_blobs.append(
            _dict_int(STD_STRING_COUNT + 2) + b"\x0c\x26" + _dict_int(len(private)) + _dict_int(pos) + b"\x12"
        )
        pos += len(private)
    top = _index([top_dict((charset_off, select_off, chars_off, pos))])
    return b"".join(
        (header, name_index, top, string_index, gsubr_index, charset, fd_select, charstrings, *privates, _index(fd_blobs))
    )
