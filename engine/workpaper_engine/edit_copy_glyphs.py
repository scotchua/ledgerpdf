"""Local proof that an embedded simple digit glyph is the real LiberationSans digit.

A /ToUnicode map is only a label. This module checks the drawn outline itself.
For each digit code of an embedded simple TrueType subset it resolves the glyph
through the subset's own validated sfnt cmap, then compares that glyph's data,
unitsPerEm and hmtx advance with the same digit of a trusted full regular
LiberationSans program that is already installed locally: the pdfjs-dist asset
that ships with the application (bundled inside the frozen engine itself), or the
font installed by LibreOffice. The digit
in the reference is found from its ASCII value through the reference's own
Unicode (or Mac Roman) cmap, never from the PDF.

Nothing is downloaded, no path comes from a PDF or its directory, no fingerprint
table is stored, and a reference that cannot be read is simply absent. With no
matching reference no digit is verified and the caller offers nothing.
"""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import struct
import sys

from . import edit_copy as core

DIGITS = "0123456789"
REFERENCE_FILE = "LiberationSans-Regular.ttf"
# Relative to the PyInstaller bundle root; build-engine.mjs bundles the pdfjs-dist file here.
PACKAGED_REFERENCE_DIR = Path("workpaper_engine") / "reference_fonts"
MIN_FONT_BYTES = 1000
MIN_REFERENCE_BYTES = 100_000
MAX_FONT_BYTES = core.MAX_SOURCE_FONT_BYTES
MAX_TABLES = 64
MAX_CMAP_TABLES = 16
MAX_SEGMENTS = 4096
MAX_GLYPHS = 65_535
MIN_REFERENCE_GLYPHS = 500
MAX_GLYPH_BYTES = 8192
MAX_CONTOURS = 64
MAX_POINTS = 1024
MAX_NAME_RECORDS = 512
MAX_CACHE = 16
MAX_PADDING = 3
WIDTH_ROUNDING = 1.0
_REQUIRED = (b"cmap", b"glyf", b"head", b"hhea", b"hmtx", b"loca", b"maxp")
_REFERENCE_NAMES = {"LiberationSans", "LiberationSans-Regular"}


def _simple_glyph_length(data: bytes) -> int | None:
    """Exact byte length of one simple glyph description, or None for anything else."""
    if len(data) < 12:
        return None
    contours = struct.unpack_from(">h", data, 0)[0]
    if not 1 <= contours <= MAX_CONTOURS:
        return None
    position = 10 + 2 * contours
    if position + 2 > len(data):
        return None
    ends = struct.unpack_from(f">{contours}H", data, 10)
    if any(later <= earlier for earlier, later in zip(ends, ends[1:])):
        return None
    points = ends[-1] + 1
    if points > MAX_POINTS:
        return None
    position += 2 + struct.unpack_from(">H", data, position)[0]
    flags: list[int] = []
    while len(flags) < points:
        if position >= len(data):
            return None
        flag = data[position]
        position += 1
        repeat = 1
        if flag & 0x08:
            if position >= len(data):
                return None
            repeat += data[position]
            position += 1
        if len(flags) + repeat > points:
            return None
        flags.extend([flag] * repeat)
    position += sum(1 if flag & 0x02 else 0 if flag & 0x10 else 2 for flag in flags)
    position += sum(1 if flag & 0x04 else 0 if flag & 0x20 else 2 for flag in flags)
    return position if position <= len(data) else None


def _outline(data: bytes) -> bytes | None:
    """The glyph's own bytes without its trailing alignment padding (zero bytes only)."""
    length = _simple_glyph_length(data)
    if length is None or len(data) - length > MAX_PADDING or any(data[length:]):
        return None
    return data[:length]


class _Face:
    """The few validated sfnt tables needed to read one glyph, advance or cmap."""

    def __init__(self, content: bytes) -> None:
        if not MIN_FONT_BYTES <= len(content) <= MAX_FONT_BYTES or content[:4] != b"\x00\x01\x00\x00":
            raise ValueError("not a bounded TrueType program")
        count = struct.unpack_from(">H", content, 4)[0]
        if not 3 <= count <= MAX_TABLES or 12 + 16 * count > len(content):
            raise ValueError("bad table directory")
        tables: dict[bytes, tuple[int, int]] = {}
        for index in range(count):
            tag, _, offset, length = struct.unpack_from(">4sIII", content, 12 + 16 * index)
            if tag in tables or offset > len(content) or length > len(content) - offset:
                raise ValueError("bad table")
            tables[tag] = offset, length
        if any(tag not in tables for tag in _REQUIRED):
            raise ValueError("missing table")
        self.content, self.tables = content, tables
        head, head_length = tables[b"head"]
        if head_length < 54:
            raise ValueError("short head")
        self.upem = struct.unpack_from(">H", content, head + 18)[0]
        loca_format = struct.unpack_from(">h", content, head + 50)[0]
        if not 16 <= self.upem <= 16384 or loca_format not in (0, 1):
            raise ValueError("bad head")
        self.long_loca = loca_format == 1
        maxp, maxp_length = tables[b"maxp"]
        if maxp_length < 6:
            raise ValueError("short maxp")
        self.glyphs = struct.unpack_from(">H", content, maxp + 4)[0]
        if not 1 <= self.glyphs <= MAX_GLYPHS:
            raise ValueError("bad glyph count")
        if tables[b"loca"][1] < (self.glyphs + 1) * (4 if self.long_loca else 2):
            raise ValueError("short loca")
        hhea, hhea_length = tables[b"hhea"]
        if hhea_length < 36:
            raise ValueError("short hhea")
        self.metrics = struct.unpack_from(">H", content, hhea + 34)[0]
        if not 1 <= self.metrics <= self.glyphs:
            raise ValueError("bad metric count")
        if tables[b"hmtx"][1] < 4 * self.metrics + 2 * (self.glyphs - self.metrics):
            raise ValueError("short hmtx")

    def advance(self, glyph: int) -> int | None:
        if not 0 <= glyph < self.glyphs:
            return None
        offset = self.tables[b"hmtx"][0]
        slot = glyph if glyph < self.metrics else self.metrics - 1
        return struct.unpack_from(">H", self.content, offset + 4 * slot)[0]

    def outline(self, glyph: int) -> bytes | None:
        if not 1 <= glyph < self.glyphs:
            return None
        loca = self.tables[b"loca"][0]
        glyf, glyf_length = self.tables[b"glyf"]
        if self.long_loca:
            start, end = struct.unpack_from(">II", self.content, loca + 4 * glyph)
        else:
            start, end = (value * 2 for value in struct.unpack_from(">HH", self.content, loca + 2 * glyph))
        if not 0 < end - start <= MAX_GLYPH_BYTES or end > glyf_length:
            return None
        return _outline(self.content[glyf + start:glyf + end])

    def cmaps(self) -> list[tuple[int, int, int, int]] | None:
        """(platform, encoding, absolute offset, bytes available) of each cmap subtable."""
        offset, length = self.tables[b"cmap"]
        if length < 4:
            return None
        version, count = struct.unpack_from(">HH", self.content, offset)
        if version != 0 or not 1 <= count <= MAX_CMAP_TABLES or 4 + 8 * count > length:
            return None
        found = []
        for index in range(count):
            platform, encoding, sub = struct.unpack_from(">HHI", self.content, offset + 4 + 8 * index)
            if sub < 4 + 8 * count or sub + 4 > length:
                return None
            found.append((platform, encoding, offset + sub, length - sub))
        return found


def _face(content: bytes) -> _Face | None:
    try:
        return _Face(content)
    except (struct.error, ValueError, IndexError, OverflowError):
        return None


def _format(content: bytes, start: int) -> int:
    return struct.unpack_from(">H", content, start)[0]


def _lookup(content: bytes, start: int, available: int, code: int) -> int | None:
    """Glyph index of one code in a format 0, 4 or 6 subtable. None means malformed."""
    kind = _format(content, start)
    if kind == 0:
        if available < 262 or struct.unpack_from(">H", content, start + 2)[0] != 262:
            return None
        return content[start + 6 + code] if 0 <= code <= 255 else 0
    if kind == 6:
        if available < 10:
            return None
        length, _, first, count = struct.unpack_from(">HHHH", content, start + 2)
        if count < 1 or length != 10 + 2 * count or length > available:
            return None
        if first <= code < first + count:
            return struct.unpack_from(">H", content, start + 10 + 2 * (code - first))[0]
        return 0
    if kind == 4:
        length, _, doubled = struct.unpack_from(">HHH", content, start + 2)
        if (length > available or doubled % 2 or not 2 <= doubled <= 2 * MAX_SEGMENTS or
                16 + 4 * doubled > length or not 0 <= code <= 0xFFFF):
            return None
        ends = start + 14
        starts = ends + doubled + 2
        deltas = starts + doubled
        ranges = deltas + doubled
        for segment in range(doubled // 2):
            if code > struct.unpack_from(">H", content, ends + 2 * segment)[0]:
                continue
            first = struct.unpack_from(">H", content, starts + 2 * segment)[0]
            if code < first:
                return 0
            delta = struct.unpack_from(">h", content, deltas + 2 * segment)[0]
            span = struct.unpack_from(">H", content, ranges + 2 * segment)[0]
            if span == 0:
                return (code + delta) & 0xFFFF
            where = ranges + 2 * segment + span + 2 * (code - first)
            if where + 2 > start + length:
                return None
            glyph = struct.unpack_from(">H", content, where)[0]
            return 0 if glyph == 0 else (glyph + delta) & 0xFFFF
        return 0
    return None


def _source_cmap(face: _Face) -> tuple[int, int] | None:
    """The subset's one Mac Roman subtable (format 0 or 6) as (offset, available)."""
    found = face.cmaps()
    if found is None or len(found) != 1:
        return None
    platform, encoding, start, available = found[0]
    if (platform, encoding) != (1, 0) or _format(face.content, start) not in (0, 6):
        return None
    return start, available


class _Reference:
    __slots__ = ("path", "upem", "digits", "digest")

    def __init__(self, path: str, upem: int, digits: dict[str, tuple[bytes, int]], digest: bytes) -> None:
        self.path, self.upem, self.digits, self.digest = path, upem, digits, digest


def _regular_liberation_names(content: bytes, tables: dict[bytes, tuple[int, int]]) -> bool:
    if b"name" not in tables:
        return False
    offset, length = tables[b"name"]
    try:
        if length < 6:
            return False
        _, records, storage = struct.unpack_from(">HHH", content, offset)
        if not 1 <= records <= MAX_NAME_RECORDS or 6 + 12 * records > length or storage > length:
            return False
        found: dict[int, set[str]] = {1: set(), 2: set(), 6: set()}
        for record in range(records):
            platform, _, _, name_id, size, start = struct.unpack_from(">HHHHHH", content,
                                                                      offset + 6 + 12 * record)
            if name_id not in found:
                continue
            if size > 192 or storage + start + size > length:
                return False
            raw = content[offset + storage + start:offset + storage + start + size]
            found[name_id].add(raw.decode("utf-16-be" if platform in (0, 3) else "latin-1"))
    except (struct.error, UnicodeError):
        return False
    return (found[1] == {"Liberation Sans"} and found[2] == {"Regular"} and
            bool(found[6]) and found[6] <= _REFERENCE_NAMES)


def _load_reference(path: Path) -> _Reference | None:
    """A full regular LiberationSans program whose ten digits are resolved from ASCII, else None."""
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if not MIN_REFERENCE_BYTES <= size <= MAX_FONT_BYTES:
                return None
            content = handle.read(MAX_FONT_BYTES + 1)
    except OSError:
        return None
    if len(content) != size:
        return None
    try:
        face = _face(content)
        if (face is None or face.glyphs < MIN_REFERENCE_GLYPHS or
                core._truetype_style(content) != ("regular", 0.) or
                not _regular_liberation_names(content, face.tables)):
            return None
        subtables = face.cmaps()
        if subtables is None:
            return None
        unicode_map = mac_map = None
        for platform, encoding, start, available in subtables:
            kind = _format(content, start)
            if kind == 4 and ((platform, encoding) == (3, 1) or (platform == 0 and encoding in (3, 4))):
                unicode_map = unicode_map or (start, available)
            elif kind in (0, 6) and (platform, encoding) == (1, 0):
                mac_map = mac_map or (start, available)
        maps = [table for table in (unicode_map, mac_map) if table is not None]
        if not maps:
            return None
        digits: dict[str, tuple[bytes, int]] = {}
        for digit in DIGITS:
            resolved = {_lookup(content, start, available, ord(digit)) for start, available in maps}
            if len(resolved) != 1:
                return None
            glyph = next(iter(resolved))
            outline = face.outline(glyph) if glyph else None
            advance = face.advance(glyph) if glyph else None
            if outline is None or not advance:
                return None
            digits[digit] = outline, advance
        if (len({outline for outline, _ in digits.values()}) != len(DIGITS) or
                len({advance for _, advance in digits.values()}) != 1):
            return None
        return _Reference(str(path), face.upem, digits, sha256(content).digest())
    except (struct.error, ValueError, IndexError, OverflowError):
        return None


def _libreoffice_paths() -> list[Path]:
    """The font LibreOffice installs in its own application font resource folder."""
    if sys.platform == "darwin":
        return [Path("/Applications/LibreOffice.app/Contents/Resources/fonts/truetype") / REFERENCE_FILE]
    if sys.platform == "win32":
        roots = []
        for variable in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            value = os.environ.get(variable)
            if value and value not in roots:
                roots.append(value)
        return [Path(root) / "LibreOffice" / "share" / "fonts" / "truetype" / REFERENCE_FILE for root in roots]
    return [Path(root) / "share" / "fonts" / "truetype" / REFERENCE_FILE
            for root in ("/usr/lib/libreoffice", "/usr/lib64/libreoffice", "/opt/libreoffice",
                         "/usr/local/lib/libreoffice")]


def _packaged_path() -> Path | None:
    """The frozen engine's own copy of the pdfjs-dist asset, at a fixed path inside its bundle.

    build-engine.mjs places it at workpaper_engine/reference_fonts under the PyInstaller bundle
    root. Outside a frozen build there is no packaged copy.
    """
    if not getattr(sys, "frozen", False):
        return None
    bundle = getattr(sys, "_MEIPASS", None)
    if not isinstance(bundle, str) or not bundle:
        return None
    return Path(bundle) / PACKAGED_REFERENCE_DIR / REFERENCE_FILE


def reference_paths() -> list[Path]:
    """Fixed local candidates only: the frozen engine's packaged copy, the pdfjs-dist asset, then
    the installed LibreOffice font."""
    paths: list[Path] = []
    packaged = _packaged_path()
    if packaged is not None:
        paths.append(packaged)
    try:
        root = Path(__file__).resolve().parents[2]
        for tail in ("app/node_modules/pdfjs-dist/standard_fonts",
                     "app/src/renderer/public/pdfjs/standard_fonts"):
            paths.append(root / tail / REFERENCE_FILE)
    except IndexError:
        pass
    return paths + _libreoffice_paths()


_REFERENCES: dict[str, tuple[tuple[int, int], _Reference | None]] = {}
_VERIFIED: dict[tuple, frozenset[int]] = {}


def _remember(cache: dict, key, value) -> None:
    if key not in cache and len(cache) >= MAX_CACHE:
        cache.pop(next(iter(cache)))
    cache[key] = value


def references() -> list[_Reference]:
    """Every readable matching reference, parsed once per file version."""
    found = []
    for path in reference_paths():
        try:
            stat = path.stat()
        except OSError:
            continue
        stamp = stat.st_size, stat.st_mtime_ns
        cached = _REFERENCES.get(str(path))
        if cached is None or cached[0] != stamp:
            cached = stamp, _load_reference(path)
            _remember(_REFERENCES, str(path), cached)
        if cached[1] is not None:
            found.append(cached[1])
    return found


def _verified(program: bytes, available: list[_Reference], digit_codes: dict[int, str], first: int,
              widths: list[float]) -> frozenset[int]:
    face = _face(program)
    cmap = _source_cmap(face) if face is not None else None
    if not available or face is None or cmap is None:
        return frozenset()
    local: dict[int, tuple[str, bytes, int]] = {}
    for code, digit in digit_codes.items():
        if digit not in DIGITS or not 0 <= code <= 255 or not 0 <= code - first < len(widths):
            continue
        glyph = _lookup(program, cmap[0], cmap[1], code)
        outline = face.outline(glyph) if glyph else None
        advance = face.advance(glyph) if glyph else None
        if outline is None or not advance or abs(widths[code - first] - advance * 1000 / face.upem) > WIDTH_ROUNDING:
            continue
        local[code] = digit, outline, advance
    best: frozenset[int] = frozenset()
    for reference in available:
        if reference.upem != face.upem:
            continue
        # One reference must vouch for every code it is credited with.
        matched = frozenset(code for code, (digit, outline, advance) in local.items()
                            if reference.digits[digit] == (outline, advance))
        if len(matched) > len(best):
            best = matched
    return best


def verified_digit_codes(program: bytes, digit_codes: dict[int, str], first: int,
                         widths: list[float]) -> frozenset[int]:
    """Codes whose embedded glyph and advance are exactly the labeled digit of a trusted reference.

    `digit_codes` maps a PDF code to the digit its /ToUnicode map claims. Anything that
    cannot be proven (no readable reference, an unexpected cmap, a different outline or
    advance, or a /Widths entry that disagrees beyond rounding) is left out.
    """
    if not digit_codes or not MIN_FONT_BYTES <= len(program) <= MAX_FONT_BYTES:
        return frozenset()
    available = references()
    if not available:
        return frozenset()
    key = (sha256(program).digest(), tuple(sorted(digit_codes.items())), first, tuple(widths),
           tuple(reference.digest for reference in available))
    cached = _VERIFIED.get(key)
    if cached is not None:
        return cached
    try:
        result = _verified(program, available, digit_codes, first, widths)
    except (struct.error, ValueError, IndexError, OverflowError):
        result = frozenset()
    _remember(_VERIFIED, key, result)
    return result


# Lowercase letters for the same-font final-word correction (edit_copy_word). This is a
# separate path from the digit proof above: the digit reference and its cache are untouched.
LETTERS = "abcdefghijklmnopqrstuvwxyz"
MIN_REFERENCE_LETTERS = 20
# Capitals are proven the same way, from their own table, only for capitalizing the initial letter of
# the final word. They never enter `letters`, so no lowercase path can ever see or offer one.
CAPITALS = LETTERS.upper()


class _LetterReference:
    __slots__ = ("path", "upem", "letters", "digest", "capitals")

    def __init__(self, path: str, upem: int, letters: dict[str, tuple[bytes, int]], digest: bytes,
                 capitals: dict[str, tuple[bytes, int]] | None = None) -> None:
        self.path, self.upem, self.letters, self.digest = path, upem, letters, digest
        self.capitals = capitals or {}


_LETTER_REFERENCES: dict[str, tuple[tuple[int, int], _LetterReference | None]] = {}
_VERIFIED_LETTERS: dict[tuple, dict[int, int]] = {}


def _load_letter_reference(path: Path) -> _LetterReference | None:
    """A full regular LiberationSans program whose lowercase letters are resolved from ASCII.

    A letter that cannot be resolved to one simple outline with one advance is simply left
    out, so it is never verified. The letters found must all have different outlines.
    """
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if not MIN_REFERENCE_BYTES <= size <= MAX_FONT_BYTES:
                return None
            content = handle.read(MAX_FONT_BYTES + 1)
    except OSError:
        return None
    if len(content) != size:
        return None
    try:
        face = _face(content)
        if (face is None or face.glyphs < MIN_REFERENCE_GLYPHS or
                core._truetype_style(content) != ("regular", 0.) or
                not _regular_liberation_names(content, face.tables)):
            return None
        subtables = face.cmaps()
        if subtables is None:
            return None
        unicode_map = mac_map = None
        for platform, encoding, start, available in subtables:
            kind = _format(content, start)
            if kind == 4 and ((platform, encoding) == (3, 1) or (platform == 0 and encoding in (3, 4))):
                unicode_map = unicode_map or (start, available)
            elif kind in (0, 6) and (platform, encoding) == (1, 0):
                mac_map = mac_map or (start, available)
        maps = [table for table in (unicode_map, mac_map) if table is not None]
        if not maps:
            return None

        def resolve(alphabet: str) -> dict[str, tuple[bytes, int]]:
            found: dict[str, tuple[bytes, int]] = {}
            for letter in alphabet:
                resolved = {_lookup(content, start, available, ord(letter)) for start, available in maps}
                if len(resolved) != 1:
                    continue
                glyph = next(iter(resolved))
                outline = face.outline(glyph) if glyph else None
                advance = face.advance(glyph) if glyph else None
                if outline is None or not advance:
                    continue
                found[letter] = outline, advance
            return found

        letters = resolve(LETTERS)
        if (len(letters) < MIN_REFERENCE_LETTERS or
                len({outline for outline, _ in letters.values()}) != len(letters)):
            return None
        # Capitals are optional evidence: a reference whose capitals are incomplete or not all distinct
        # simply proves none, and its lowercase proof is unaffected.
        capitals = resolve(CAPITALS)
        if (len(capitals) < MIN_REFERENCE_LETTERS or
                len({outline for outline, _ in capitals.values()}) != len(capitals)):
            capitals = {}
        return _LetterReference(str(path), face.upem, letters, sha256(content).digest(), capitals)
    except (struct.error, ValueError, IndexError, OverflowError):
        return None


def letter_references() -> list[_LetterReference]:
    """Every readable matching letter reference, parsed once per file version."""
    found = []
    for path in reference_paths():
        try:
            stat = path.stat()
        except OSError:
            continue
        stamp = stat.st_size, stat.st_mtime_ns
        cached = _LETTER_REFERENCES.get(str(path))
        if cached is None or cached[0] != stamp:
            cached = stamp, _load_letter_reference(path)
            _remember(_LETTER_REFERENCES, str(path), cached)
        if cached[1] is not None:
            found.append(cached[1])
    return found


def _verified_letters(program: bytes, available: list[_LetterReference], letter_codes: dict[int, str],
                      first: int, widths: list[float], capitals: bool = False) -> dict[int, int]:
    face = _face(program)
    cmap = _source_cmap(face) if face is not None else None
    if not available or face is None or cmap is None:
        return {}
    alphabet = CAPITALS if capitals else LETTERS
    local: dict[int, tuple[str, bytes, int]] = {}
    for code, letter in letter_codes.items():
        if letter not in alphabet or not 0 <= code <= 255 or not 0 <= code - first < len(widths):
            continue
        glyph = _lookup(program, cmap[0], cmap[1], code)
        outline = face.outline(glyph) if glyph else None
        advance = face.advance(glyph) if glyph else None
        if outline is None or not advance or abs(widths[code - first] - advance * 1000 / face.upem) > WIDTH_ROUNDING:
            continue
        local[code] = letter, outline, advance
    best: dict[int, int] = {}
    for reference in available:
        if reference.upem != face.upem:
            continue
        # One reference must vouch for every code it is credited with.
        table = reference.capitals if capitals else reference.letters
        matched = {code: advance for code, (letter, outline, advance) in local.items()
                   if table.get(letter) == (outline, advance)}
        if len(matched) > len(best):
            best = matched
    return best


def glyph_boxes(program: bytes, codes) -> dict[int, tuple[float, float, float, float]]:
    """Ink box (xMin, yMin, xMax, yMax), in 1/1000 em, of each code's glyph in the subset's own program.

    Read from the header of the glyph's validated simple outline, resolved through the subset's
    own cmap. A code whose glyph is missing, empty or composite, or whose box is degenerate, is
    left out. The caller passes only codes already proven by verified_letter_codes, whose outline
    bytes (header included) equal the trusted reference's.
    """
    if not MIN_FONT_BYTES <= len(program) <= MAX_FONT_BYTES:
        return {}
    face = _face(program)
    cmap = _source_cmap(face) if face is not None else None
    if face is None or cmap is None:
        return {}
    scale = 1000.0 / face.upem
    found: dict[int, tuple[float, float, float, float]] = {}
    for code in codes:
        if not isinstance(code, int) or not 0 <= code <= 255:
            continue
        try:
            glyph = _lookup(program, cmap[0], cmap[1], code)
            outline = face.outline(glyph) if glyph else None
            if outline is None or len(outline) < 10:
                continue
            _, x_min, y_min, x_max, y_max = struct.unpack_from(">5h", outline, 0)
        except (struct.error, ValueError, IndexError, OverflowError):
            continue
        if x_min >= x_max or y_min >= y_max:
            continue
        found[code] = (x_min * scale, y_min * scale, x_max * scale, y_max * scale)
    return found


def verified_letter_codes(program: bytes, letter_codes: dict[int, str], first: int,
                          widths: list[float]) -> dict[int, int]:
    """Code to hmtx advance for each code whose glyph is exactly its labeled lowercase letter.

    `letter_codes` maps a PDF code to the letter its /ToUnicode map claims. Each code is
    resolved through the subset's own validated cmap and its glyph data, unitsPerEm and
    advance must equal the same letter, found from its ASCII value, in a trusted local
    LiberationSans reference. Anything that cannot be proven (no reference, an unexpected
    cmap, an empty or composite glyph, a different outline or advance, or a /Widths entry
    that disagrees beyond rounding) is left out.
    """
    return _prove(program, letter_codes, first, widths, False)


def verified_capital_codes(program: bytes, capital_codes: dict[int, str], first: int,
                           widths: list[float]) -> dict[int, int]:
    """Code to hmtx advance for each code whose glyph is exactly its labeled capital letter.

    The same proof as verified_letter_codes, against the reference's own capital table: the code is
    resolved through the subset's validated cmap, and its glyph data, unitsPerEm and advance must equal
    the capital found from its ASCII value in a trusted local LiberationSans reference, with a
    /Widths entry that agrees beyond rounding. A reference whose capitals are incomplete or not all
    distinct proves none. Lowercase codes passed here are never verified.
    """
    return _prove(program, capital_codes, first, widths, True)


def _prove(program: bytes, codes: dict[int, str], first: int, widths: list[float],
           capitals: bool) -> dict[int, int]:
    if not codes or not MIN_FONT_BYTES <= len(program) <= MAX_FONT_BYTES:
        return {}
    available = letter_references()
    if not available:
        return {}
    key = (sha256(program).digest(), tuple(sorted(codes.items())), first, tuple(widths),
           tuple(reference.digest for reference in available))
    if capitals:
        key = ("capitals", *key)
    cached = _VERIFIED_LETTERS.get(key)
    if cached is not None:
        return dict(cached)
    try:
        result = _verified_letters(program, available, codes, first, widths, capitals)
    except (struct.error, ValueError, IndexError, OverflowError):
        result = {}
    _remember(_VERIFIED_LETTERS, key, result)
    return dict(result)
