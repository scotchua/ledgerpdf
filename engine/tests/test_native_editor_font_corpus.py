"""EDIT-07: any character can be typed into a subset font, on a fixed corpus of embedding styles.

Each sample embeds only the glyphs of "Total due 125." and is edited to text with other letters,
digits and an accent. The result must read back in two readers and look the same as a control page
drawn with the complete font. When no installed font matches, the edit is refused with a question.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess
from typing import Any, Callable
import zlib

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
import pytest

from workpaper_engine.native_editor import cff_fonts, fonts
from workpaper_engine.native_editor.api import native_edit_apply, native_edit_inspect, native_edit_preview
from workpaper_engine.native_editor.cff_fonts import _STD_STRINGS, CffFont, build_cid_subset, same_glyph
from workpaper_engine.native_editor.content_parser import _build_simple_encoding
from workpaper_engine.native_editor.fonts import OpenTypeCffFace, TrueTypeFace, get_bundled_font_face
from workpaper_engine.native_editor.models import NativeEditRefusal

BEFORE = "Total due 125. Total due 125. Total due 125."
AFTER = "Total paid 3,467.89 to Zoë"
STANDARD_FONTS = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
CFF_SOURCE = STANDARD_FONTS / "FoxitSerif.pfb"
needs_cff = pytest.mark.skipif(not CFF_SOURCE.is_file(), reason="app dependencies are not installed")

GLYPH_NAMES = {
    " ": "space", ",": "comma", ".": "period", "ë": "edieresis",
    **{str(d): n for d, n in enumerate("zero one two three four five six seven eight nine".split())},
}


def _glyph_name(ch: str) -> str:
    return GLYPH_NAMES.get(ch, ch)


# Font building


def _sfnt(version: bytes, tables: dict[bytes, bytes]) -> bytes:
    head = struct.pack(">4sHHHH", version, len(tables), 0, 0, 0)
    pos = 12 + 16 * len(tables)
    body = b""
    for tag in sorted(tables):
        data = tables[tag]
        head += struct.pack(">4sIII", tag, 0, pos + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    return head + body


def _tables(face: TrueTypeFace) -> dict[bytes, bytes]:
    return {tag: face.table_bytes(tag) or b"" for tag in face.tables}


def _collection(*faces: dict[bytes, bytes]) -> bytes:
    offset = 12 + 4 * len(faces)
    starts: list[int] = []
    blobs = b""
    for tables in faces:
        starts.append(offset + len(blobs))
        single = bytearray(_sfnt(b"\0\1\0\0", tables))
        for i in range(len(tables)):
            at = 12 + 16 * i + 8
            struct.pack_into(">I", single, at, struct.unpack_from(">I", single, at)[0] + starts[-1])
        blobs += bytes(single)
    return struct.pack(">4sII", b"ttcf", 0x10000, len(faces)) + struct.pack(f">{len(faces)}I", *starts) + blobs


def _name_table(family: str, sub: str, ps: str) -> bytes:
    records = b""
    text = b""
    for name_id, value in ((1, family), (2, sub), (6, ps)):
        raw = value.encode("utf-16-be")
        records += struct.pack(">HHHHHH", 3, 1, 0x409, name_id, len(raw), len(text))
        text += raw
    return struct.pack(">HHH", 0, 3, 6 + len(records)) + records + text


def _unicode_cmap(mapping: dict[int, int]) -> bytes:
    codes = sorted(mapping)
    ends = [*codes, 0xFFFF]
    deltas = [(mapping[c] - c) & 0xFFFF for c in codes] + [1]
    n = len(ends)
    body = struct.pack(">HHHH", 2 * n, 0, 0, 0) + struct.pack(f">{n}H", *ends) + b"\0\0"
    body += struct.pack(f">{n}H", *ends) + struct.pack(f">{n}H", *deltas) + bytes(2 * n)
    return struct.pack(">HHHHI", 0, 1, 3, 1, 12) + struct.pack(">HHH", 4, 6 + len(body), 0) + body


def _open_type(cff: bytes, fs_type: int = 0, cmap: dict[int, int] | None = None) -> bytes:
    """Wrap a bare CFF program as an installable OpenType font."""
    font = CffFont(cff)
    n = font.num_glyphs
    from workpaper_engine.native_editor.content_parser import _glyph_name_to_char

    if cmap is None:
        cmap = {}
        for gid, sid in enumerate(font.charset):
            ch = _glyph_name_to_char(font._string(sid))
            if gid and ch and len(ch) == 1:
                cmap.setdefault(ord(ch), gid)
    advances = [round(font.glyph(g).width) for g in range(n)]
    os2 = bytearray(96)
    struct.pack_into(">HhHHH", os2, 0, 4, 500, 400, 5, fs_type)
    return _sfnt(
        b"OTTO",
        {
            b"CFF ": cff,
            b"OS/2": bytes(os2),
            b"cmap": _unicode_cmap(cmap),
            b"head": struct.pack(
                ">IIIIHHQQhhhhHHhhh", 0x10000, 0, 0, 0x5F0F3CF5, 0, 1000, 0, 0, -200, -250, 1200, 950, 0, 8, 2, 0, 0
            ),
            b"hhea": struct.pack(">IhhhHhhhhhhhhhhhH", 0x10000, 800, -200, 0, 1200, *([0] * 11), n),
            b"hmtx": b"".join(struct.pack(">Hh", a, 0) for a in advances),
            b"maxp": struct.pack(">IH", 0x5000, n),
            b"name": _name_table("Corpus Serif", "Regular", "CorpusSerif"),
        },
    )


def _index(items: list[bytes]) -> bytes:
    if not items:
        return b"\0\0"
    offsets = [1]
    for item in items:
        offsets.append(offsets[-1] + len(item))
    return struct.pack(">HB", len(items), 4) + struct.pack(f">{len(offsets)}I", *offsets) + b"".join(items)


def _real(value: float) -> bytes:
    nibbles = [{".": 10, "-": 14}.get(c) or int(c) for c in f"{value:.12f}".rstrip("0")] + [15]
    nibbles += [15] * (len(nibbles) % 2)
    return b"\x1e" + bytes(a << 4 | b for a, b in zip(nibbles[::2], nibbles[1::2]))


def _name_keyed_cff(
    font: CffFont, chars: str, *, scale: float | None = None, change: dict[str, Any] | None = None
) -> bytes:
    """The kind of subset a PDF writer makes from a simple font: renumbered glyphs, names kept."""
    gids = [0, *(font.gid_for_name(_glyph_name(ch)) for ch in chars)]
    number = lambda v: b"\x1d" + struct.pack(">i", v)  # noqa: E731
    names = [_glyph_name(ch).encode() for ch in chars]
    head = b"\1\0\4\4" + _index([b"CorpusSerif"])
    strings = _index(names) + _index([])
    charset = b"\0" + struct.pack(f">{len(names)}H", *(
        _STD_STRINGS.index(name.decode()) if name.decode() in _STD_STRINGS else 391 + i for i, name in enumerate(names)
    ))
    keep = lambda charstring: charstring  # noqa: E731
    glyphs = _index(
        [(change or {}).get(ch, keep)(font.glyph(g).charstring) for ch, g in zip(["", *chars], gids)]
    )
    private = font.private_bytes(0)
    zero = b"\x8b"
    matrix = b"" if scale is None else (_real(scale) + zero + zero) * 2 + b"\x0c\x07"

    def top(charset_at: int) -> bytes:
        chars_at = charset_at + len(charset)
        return _index(
            [
                matrix + number(charset_at) + b"\x0f" + number(chars_at) + b"\x11"
                + number(len(private)) + number(chars_at + len(glyphs)) + b"\x12"
            ]
        )

    start = len(head) + len(top(0)) + len(strings)
    return head + top(start) + strings + charset + glyphs + private


def _mac_writer_truetype(face: TrueTypeFace, chars: str) -> bytes:
    """Like the Mac's PDF writer: renumbered, unhinted glyphs, a (1,0) table and no licence table."""
    ucmap = face.unicode_cmap()
    glyf = b""
    loca = [0]
    metrics = b""
    for gid in [0, *(ucmap[ord(ch)] for ch in chars)]:
        data = face.glyph_bytes(gid)
        if data:
            contours = struct.unpack_from(">h", data)[0]
            assert contours > 0, "the corpus text uses simple glyphs"
            at = 10 + 2 * contours
            hints = struct.unpack_from(">H", data, at)[0]
            data = data[:at] + b"\0\0" + data[at + 2 + hints :]
            data += b"\0" * (-len(data) % 4)
        glyf += data
        loca.append(len(glyf))
        advance, lsb = face.advance_and_lsb(gid)
        metrics += struct.pack(">Hh", advance, lsb)
    codes = bytearray(256)
    for gid, ch in enumerate(chars, start=1):
        codes[ch.encode("mac_roman")[0]] = gid
    head = bytearray(face.table_bytes(b"head") or b"")
    struct.pack_into(">h", head, 50, 1)
    hhea = bytearray(face.table_bytes(b"hhea") or b"")
    struct.pack_into(">H", hhea, 34, len(loca) - 1)
    maxp = bytearray(face.table_bytes(b"maxp") or b"")
    struct.pack_into(">H", maxp, 4, len(loca) - 1)
    return _sfnt(
        b"true",
        {
            b"cmap": struct.pack(">HHHHI", 0, 1, 1, 0, 12) + struct.pack(">HHH", 0, 262, 0) + bytes(codes),
            b"glyf": glyf,
            b"head": bytes(head),
            b"hhea": bytes(hhea),
            b"hmtx": metrics,
            b"loca": struct.pack(f">{len(loca)}I", *loca),
            b"maxp": bytes(maxp),
        },
    )


# PDF building


def _page(pdf: pikepdf.Pdf, font: Any, encoded: bytes, extra: dict[str, Any] | None = None) -> None:
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = Dictionary(Font=Dictionary(F1=font, **(extra or {})))
    page.Contents = pdf.make_stream(b"BT /F1 14 Tf 1 0 0 1 72 700 Tm <" + encoded.hex().encode() + b"> Tj ET")


def _saved(pdf: pikepdf.Pdf) -> bytes:
    out = BytesIO()
    pdf.save(out)
    return out.getvalue()


def _simple_font(
    pdf: pikepdf.Pdf, name: str, subtype: str, encoding: str, widths: dict[int, float], key: str, program: pikepdf.Stream
) -> Any:
    first, last = min(widths), max(widths)
    descriptor = pdf.make_indirect(
        Dictionary(
            Type=Name.FontDescriptor, FontName=Name("/" + name), Flags=32, FontBBox=Array([-200, -250, 1200, 950]),
            ItalicAngle=0, Ascent=800, Descent=-200, CapHeight=700, StemV=80,
        )
    )
    descriptor[Name(key)] = pdf.make_indirect(program)
    return pdf.make_indirect(
        Dictionary(
            Type=Name.Font, Subtype=Name(subtype), BaseFont=Name("/" + name), Encoding=Name("/" + encoding),
            FirstChar=first, LastChar=last, Widths=Array([round(widths.get(c, 0), 3) for c in range(first, last + 1)]),
            FontDescriptor=descriptor,
        )
    )


def _simple_pdf(text: str, chars: str, *, name: str, codec: str, encoding: str, subtype: str, key: str,
                program: bytes, width_of: Any, stream_type: str | None = None) -> bytes:
    pdf = pikepdf.Pdf.new()
    stream = pdf.make_stream(program)
    if stream_type:
        stream[Name.Subtype] = Name(stream_type)
    widths = {ch.encode(codec)[0]: width_of(ch) for ch in chars}
    _page(pdf, _simple_font(pdf, name, subtype, encoding, widths, key, stream), text.encode(codec))
    return _saved(pdf)


def _type0_pdf(face: TrueTypeFace, text: str) -> bytes:
    pdf = pikepdf.Pdf.new()
    font, codes, _widths = fonts.embed_type0_subset(pdf, face, set(text))
    _page(pdf, font, b"".join(struct.pack(">H", codes[ch]) for ch in text))
    return _saved(pdf)


def _truetype_width(face: TrueTypeFace) -> Any:
    ucmap = face.unicode_cmap()
    return lambda ch: face.advance_and_lsb(ucmap[ord(ch)])[0] * 1000 / face.upem


def _truetype_control(face: TrueTypeFace, name: str) -> bytes:
    return _simple_pdf(
        AFTER, "".join(sorted(set(AFTER))), name=name, codec="cp1252", encoding="WinAnsiEncoding",
        subtype="/TrueType", key="/FontFile2", program=_sfnt(b"\0\1\0\0", _tables(face)), width_of=_truetype_width(face),
    )


def _cff_parts() -> tuple[bytes, CffFont, Any]:
    raw = CFF_SOURCE.read_bytes()
    font = CffFont(raw)
    return raw, font, lambda ch: font.glyph(font.gid_for_name(_glyph_name(ch))).width


def _cff_control() -> bytes:
    raw, _font, width_of = _cff_parts()
    return _simple_pdf(
        AFTER, "".join(sorted(set(AFTER))), name="CorpusSerif", codec="cp1252", encoding="WinAnsiEncoding",
        subtype="/Type1", key="/FontFile3", program=raw, width_of=width_of, stream_type="/Type1C",
    )


def _install(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    """Make exactly these files the fonts on this computer."""
    monkeypatch.setattr(fonts, "_bundled_font_paths", lambda: [])
    monkeypatch.setattr(fonts, "_system_font_paths", lambda: [("system-font", p) for p in paths])
    fonts.discover_reference_fonts.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_font_list() -> Any:
    fonts.discover_reference_fonts.cache_clear()
    yield
    fonts.discover_reference_fonts.cache_clear()


def _sample(kind: str, tmp_path: Path) -> tuple[bytes, bytes, Path]:
    """Return (PDF with a subset, control PDF of the edited text, installed font file)."""
    chars = "".join(sorted(set(BEFORE)))
    regular = get_bundled_font_face("Liberation Sans")
    if kind == "truetype-type0":
        path = tmp_path / "Sans.ttf"
        path.write_bytes(_sfnt(b"\0\1\0\0", _tables(regular)))
        return _type0_pdf(regular, BEFORE), _truetype_control(regular, "LiberationSans"), path
    if kind == "truetype-mac-writer":
        path = tmp_path / "Sans.ttf"
        path.write_bytes(_sfnt(b"\0\1\0\0", _tables(regular)))
        source = _simple_pdf(
            BEFORE, chars, name="AAAAAB+LiberationSans", codec="mac_roman", encoding="MacRomanEncoding",
            subtype="/TrueType", key="/FontFile2", program=_mac_writer_truetype(regular, chars),
            width_of=_truetype_width(regular),
        )
        return source, _truetype_control(regular, "LiberationSans"), path
    if kind == "truetype-collection":
        bold = get_bundled_font_face("Liberation Sans", bold=True)
        path = tmp_path / "Sans.ttc"
        path.write_bytes(_collection(_tables(regular), _tables(bold)))
        return _type0_pdf(bold, BEFORE), _truetype_control(bold, "LiberationSans-Bold"), path

    raw, font, width_of = _cff_parts()
    path = tmp_path / "Serif.otf"
    path.write_bytes(_open_type(raw))
    if kind == "cff-type0":
        return _type0_pdf(OpenTypeCffFace(path.read_bytes()), BEFORE), _cff_control(), path
    program = _name_keyed_cff(font, chars)
    stream_type = "/Type1C"
    if kind == "opentype-simple":
        program = _sfnt(b"OTTO", {b"CFF ": program, b"cmap": _unicode_cmap({ord("T"): 1})} | {
            tag: b"\0" * 4 for tag in (b"head",)
        })
        stream_type = "/OpenType"
    source = _simple_pdf(
        BEFORE, chars, name="AAAAAB+CorpusSerif", codec="mac_roman", encoding="MacRomanEncoding", subtype="/Type1",
        key="/FontFile3", program=program, width_of=width_of, stream_type=stream_type,
    )
    return source, _cff_control(), path


def _edit(pdf_bytes: bytes, tmp_path: Path, text: str, **op: Any) -> tuple[bytes, dict[str, Any]]:
    source = tmp_path / "source.pdf"
    source.write_bytes(pdf_bytes)
    seen = native_edit_inspect({"path": str(source), "pageIndex": 0})
    paragraph = seen["page"]["paragraphs"][0]
    assert paragraph["editable"], paragraph
    wording = {} if "spans" in op else {"text": text}
    command = {
        "path": str(source),
        "pageIndex": 0,
        "expectedSha256": seen["sha256"],
        "operations": [{"kind": "replace_paragraph", "paragraphId": paragraph["id"], **wording, **op}],
    }
    preview = native_edit_preview(command)
    out = tmp_path / "edited.pdf"
    out.unlink(missing_ok=True)
    applied = native_edit_apply({**command, "output": str(out), "previewId": preview["previewId"]})
    return out.read_bytes(), applied["results"][0]


def _read_back(pdf_bytes: bytes, tmp_path: Path) -> list[str]:
    doc = pdfium.PdfDocument(pdf_bytes)
    texts = [doc[0].get_textpage().get_text_range()]
    if shutil.which("pdftotext"):
        path = tmp_path / "read.pdf"
        path.write_bytes(pdf_bytes)
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, encoding="utf-8", check=True
        )
        texts.append(proc.stdout)
    return [" ".join(t.split()) for t in texts]


def _ink(pdf_bytes: bytes) -> np.ndarray:
    image = pdfium.PdfDocument(pdf_bytes)[0].render(scale=3, grayscale=True).to_numpy()
    return 255.0 - image.reshape(image.shape[0], image.shape[1]).astype(float)


def _assert_same_look(edited: bytes, control: bytes) -> None:
    a, b = _ink(edited), _ink(control)
    assert b.sum() > 0
    # Hinting-free outlines at the same spot: only rounding of the pen position may differ.
    assert np.abs(a - b).sum() / b.sum() < 0.02


KINDS = [
    "truetype-type0",
    "truetype-mac-writer",
    "truetype-collection",
    pytest.param("cff-simple", marks=needs_cff),
    pytest.param("cff-type0", marks=needs_cff),
    pytest.param("opentype-simple", marks=needs_cff),
]


@pytest.mark.parametrize("kind", KINDS)
def test_typing_new_characters_extends_the_subset(kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, control, installed = _sample(kind, tmp_path)
    _install(monkeypatch, installed)
    edited, result = _edit(source, tmp_path, AFTER)
    assert [p["tier"] for p in result["fontPlans"].values()] == ["verified-subset-extension"]
    assert result["fontSubstitutions"] == []
    assert all(text == AFTER for text in _read_back(edited, tmp_path))
    _assert_same_look(edited, control)


@pytest.mark.parametrize("kind", KINDS)
def test_without_the_font_the_edit_asks_and_changes_only_the_missing_characters(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _control, _installed = _sample(kind, tmp_path)
    _install(monkeypatch)
    with pytest.raises(NativeEditRefusal) as refused:
        _edit(source, tmp_path, "Total due 129.")
    details = refused.value.details
    assert refused.value.code == "FONT_GLYPH_UNAVAILABLE"
    assert details["operationIndex"] == 0
    assert details["substituteCandidates"][0] == "Liberation Sans"
    assert [(s["characters"], s["scope"]) for s in details["substitutions"]] == [(["9"], "missing")]

    edited, result = _edit(source, tmp_path, "Total due 129.", approvedSubstitution="Liberation Sans")
    stand_in = "LiberationSans-Bold" if kind == "truetype-collection" else "LiberationSans"
    assert result["fontSubstitutions"] == [{"substitutionFont": stand_in, "characters": "9"}]
    assert all(text == "Total due 129." for text in _read_back(edited, tmp_path))

    # The yes was for that edit. Kept characters stay as they are, and a new one asks again.
    kept, result = _edit(edited, tmp_path, "Total 129.")
    assert result["fontSubstitutions"] == []
    assert all(text == "Total 129." for text in _read_back(kept, tmp_path))
    with pytest.raises(NativeEditRefusal) as again:
        _edit(edited, tmp_path, "Total due 1297.")
    assert [s["characters"] for s in again.value.details["substitutions"]] == [["7"]]


def test_one_question_covers_every_font_in_the_paragraph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = pikepdf.Pdf.new()
    regular, bold = get_bundled_font_face("Liberation Sans"), get_bundled_font_face("Liberation Sans", bold=True)
    f1, codes1, w1 = fonts.embed_type0_subset(pdf, regular, set("Total due "))
    f2, codes2, _w2 = fonts.embed_type0_subset(pdf, bold, set("125."))
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = Dictionary(Font=Dictionary(F1=f1, F2=f2))
    hex1 = "".join(f"{codes1[c]:04x}" for c in "Total due ")
    hex2 = "".join(f"{codes2[c]:04x}" for c in "125.")
    page.Contents = pdf.make_stream(f"BT /F1 14 Tf 1 0 0 1 72 700 Tm <{hex1}> Tj /F2 14 Tf <{hex2}> Tj ET".encode())
    assert w1
    _install(monkeypatch)
    with pytest.raises(NativeEditRefusal) as refused:
        _edit(_saved(pdf), tmp_path, "Total owed 129.")
    asked = {s["fontBase"].split("+")[-1]: s["characters"] for s in refused.value.details["substitutions"]}
    assert asked == {"LiberationSans": ["w"], "LiberationSans-Bold": ["9"]}


@needs_cff
def test_a_font_with_the_same_name_but_other_shapes_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, _control, _path = _sample("cff-simple", tmp_path)
    other = tmp_path / "Other.otf"
    other.write_bytes(_open_type((STANDARD_FONTS / "FoxitSerifBold.pfb").read_bytes()))
    _install(monkeypatch, other)
    with pytest.raises(NativeEditRefusal) as refused:
        _edit(source, tmp_path, AFTER)
    assert refused.value.code == "FONT_GLYPH_UNAVAILABLE"


@needs_cff
@pytest.mark.parametrize("fs_type", [0x0002, 0x0004, 0x0100, 0x0200])
def test_an_installed_font_that_forbids_embedding_is_not_used(
    fs_type: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _control, path = _sample("cff-simple", tmp_path)
    path.write_bytes(_open_type(CFF_SOURCE.read_bytes(), fs_type))
    _install(monkeypatch, path)
    assert fonts.discover_reference_fonts() == []
    with pytest.raises(NativeEditRefusal):
        _edit(source, tmp_path, AFTER)


@needs_cff
@pytest.mark.parametrize("name", ["FoxitSerif", "FoxitFixedBold", "FoxitSerifItalic", "FoxitSymbol"])
def test_every_cff_glyph_survives_a_rebuild(name: str) -> None:
    font = CffFont((STANDARD_FONTS / f"{name}.pfb").read_bytes())
    gids = list(range(font.num_glyphs))
    rebuilt = CffFont(build_cid_subset(font, gids, "AAAAAA+Corpus"))
    assert all(same_glyph(rebuilt.glyph(g), font.glyph(g)) for g in gids)


@needs_cff
def test_damaged_cff_is_refused_cleanly() -> None:
    raw = CFF_SOURCE.read_bytes()
    rng = np.random.default_rng(7)
    refused = 0
    for _ in range(300):
        data = bytearray(raw)
        for at in rng.integers(0, len(data), 6):
            data[at] = int(rng.integers(0, 256))
        cut = data[: int(rng.integers(8, len(data)))] if rng.random() < 0.3 else data
        try:
            font = CffFont(bytes(cut))
            for gid in range(0, font.num_glyphs, 7):
                font.glyph(gid)
        except ValueError:
            refused += 1
    assert refused


@needs_cff
def test_a_private_encoding_is_not_read_as_a_standard_one(tmp_path: Path) -> None:
    source, _control, _path = _sample("cff-simple", tmp_path)
    with pikepdf.open(BytesIO(source)) as pdf:
        del pdf.pages[0].Resources.Font.F1[Name.Encoding]
        path = tmp_path / "private.pdf"
        pdf.save(path)
    page = native_edit_inspect({"path": str(path), "pageIndex": 0})["page"]
    assert not any(p["editable"] for p in page["paragraphs"])


def _cff_sample(program: bytes, text: str = BEFORE) -> bytes:
    chars = "".join(sorted(set(text)))
    return _simple_pdf(
        text, chars, name="AAAAAB+CorpusSerif", codec="cp1252", encoding="WinAnsiEncoding", subtype="/Type1",
        key="/FontFile3", program=program, width_of=_cff_parts()[2], stream_type="/Type1C",
    )


def _asked(pdf_bytes: bytes, tmp_path: Path, text: str, **op: Any) -> list[dict[str, Any]]:
    with pytest.raises(NativeEditRefusal) as caught:
        _edit(pdf_bytes, tmp_path, text, **op)
    assert caught.value.code == "FONT_GLYPH_UNAVAILABLE"
    return caught.value.details["substitutions"]


SHUFFLED = BEFORE.replace("125", "152")


@needs_cff
def test_a_character_the_font_may_lack_is_asked_about(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The text would save, but the page would show nothing where the new digits belong."""
    _install(monkeypatch)
    chars = "".join(sorted(set(BEFORE)))
    pdf = _cff_sample(_name_keyed_cff(_cff_parts()[1], chars, scale=1 / 2048))
    assert _asked(pdf, tmp_path, BEFORE.replace("1", "7"))[0]["characters"] == ["7"]
    # A character the font has can still be reused.
    _out, result = _edit(pdf, tmp_path, SHUFFLED)
    assert {plan["tier"] for plan in result["fontPlans"].values()} == {"exact-preservation"}


def test_a_mac_table_does_not_stand_in_for_the_unicode_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In one table the section sign's code is the section sign, in the other it is a sharp s."""
    _install(monkeypatch)
    face = get_bundled_font_face("Liberation Sans")
    text = "Gro\u00df 125 Ab."
    chars = "".join(sorted(set(text)))
    tables = _tables(TrueTypeFace(_mac_writer_truetype(face, chars)))
    mac = tables[b"cmap"][12:]
    by_char = _unicode_cmap({ord(ch): gid for gid, ch in enumerate(chars, start=1)})[12:]
    tables[b"cmap"] = struct.pack(">HHHHIHHI", 0, 2, 1, 0, 20, 3, 1, 20 + len(mac)) + mac + by_char
    pdf = _simple_pdf(
        text, chars, name="AAAAAB+LiberationSans", codec="cp1252", encoding="WinAnsiEncoding", subtype="/TrueType",
        key="/FontFile2", program=_sfnt(b"\0\1\0\0", tables), width_of=_truetype_width(face),
    )
    assert _asked(pdf, tmp_path, "Gro\u00df \u00a7125 Ab.")[0]["characters"] == ["\u00a7"]


@needs_cff
@pytest.mark.parametrize(
    "charstring",
    [
        lambda data: data[:-1] + b"\x0c\x00" + data[-1:],
        lambda _data: b"\x8b\x8b" + b"\x1c\x00\x61" + b"\x1c\x00\x6f" + b"\x0e",
        lambda _data: b"\x8b\x8c\x01" + b"\x8b\x8b" + b"\x1c\x00\x61" + b"\x1c\x00\x6f" + b"\x0e",
    ],
    ids=["old-hint", "two-glyph-accent", "two-glyph-accent-with-a-hint"],
)
def test_a_glyph_that_cannot_be_compared_can_still_be_reused(
    charstring: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch)
    chars = "".join(sorted(set(BEFORE)))
    pdf = _cff_sample(_name_keyed_cff(_cff_parts()[1], chars, change={"u": charstring}))
    without = _cff_sample(_name_keyed_cff(_cff_parts()[1], chars, change={"u": lambda _data: b"\x0e"}))
    assert (_ink(pdf) != _ink(without)).any(), "the renderer draws the character"
    out, result = _edit(pdf, tmp_path, SHUFFLED)
    assert {plan["tier"] for plan in result["fontPlans"].values()} == {"exact-preservation"}
    assert _read_back(out, tmp_path) == [SHUFFLED] * 2


@needs_cff
@pytest.mark.parametrize(
    "charstring",
    [
        b"", b"\x1c\x00", b"\x8b\x0a\x0e", b"\x8b\x02\x0e", b"\x8b\x8b\x8b\x8c\x0e", b"\xef\xef\x15\xef\xef\x05\x0e",
        b"\x8b\x8b\x8b" + b"\x1c\x7f\xff" * 80 + b"\x0c\x18" * 79 + b"\x0e",
    ],
    ids=[
        "empty", "cut short", "missing subroutine", "reserved operator", "accent without its parts", "only a line",
        "accent code beyond any number",
    ],
)
def test_a_damaged_glyph_is_asked_about(charstring: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The renderer leaves a gap there, so 725 would print as 25."""
    _install(monkeypatch)
    chars = "".join(sorted({*BEFORE, "7"}))
    program = _name_keyed_cff(_cff_parts()[1], chars, change={"7": lambda _data: charstring})
    pdf = _simple_pdf(
        BEFORE, chars, name="AAAAAB+CorpusSerif", codec="cp1252", encoding="WinAnsiEncoding", subtype="/Type1",
        key="/FontFile3", program=program, width_of=_cff_parts()[2], stream_type="/Type1C",
    )
    assert _asked(pdf, tmp_path, BEFORE.replace("1", "7"))[0]["characters"] == ["7"]


def _composite(*parts: tuple[int, int, bytes]) -> bytes:
    """A TrueType glyph built from (glyph, scale flags, scale) parts."""
    more = [0x20] * (len(parts) - 1) + [0]
    return struct.pack(">hhhhh", -1, 0, 0, 900, 900) + b"".join(
        struct.pack(">HHbb", 2 | flags | go_on, gid, 0, 0) + scale for (gid, flags, scale), go_on in zip(parts, more)
    )


def _replace_glyf(face: TrueTypeFace, replacements: dict[int, bytes]) -> dict[bytes, bytes]:
    tables = _tables(face)
    glyphs = [replacements.get(gid, face.glyph_bytes(gid)) for gid in range(face.num_glyphs)]
    glyphs = [data + b"\0" * (-len(data) % 4) for data in glyphs]
    offsets = [0]
    for data in glyphs:
        offsets.append(offsets[-1] + len(data))
    head = bytearray(tables[b"head"])
    struct.pack_into(">h", head, 50, 1)
    tables.update({
        b"glyf": b"".join(glyphs),
        b"head": bytes(head),
        b"loca": struct.pack(f">{len(offsets)}I", *offsets),
    })
    return tables


def _truetype_sample(change: Callable[[dict[str, int]], dict[int, bytes]]) -> bytes:
    """A font with a 7 the page doesn't use yet. change gets {character: glyph}."""
    face = get_bundled_font_face("Liberation Sans")
    subset = TrueTypeFace(fonts.build_truetype_subset(face, {*BEFORE, "7"})[0])
    tables = _replace_glyf(subset, change({chr(cp): gid for cp, gid in subset.unicode_cmap().items()}))
    return _simple_pdf(
        BEFORE, "".join(sorted({*BEFORE, "7"})), name="AAAAAB+ClientSans", codec="cp1252", encoding="WinAnsiEncoding",
        subtype="/TrueType", key="/FontFile2", program=_sfnt(b"\0\1\0\0", tables), width_of=_truetype_width(face),
    )


def _synthetic_cff_for_digits(*, blank_seven: bool = False) -> bytes:
    """Small name-keyed CFF with an explicit width on every glyph, including space and seven."""
    chars = sorted({*BEFORE, "7"})
    header = b"\1\0\4\4" + _index([b"CorpusSerif"])
    strings_and_subrs = _index([]) * 2
    charset = b"\0" + b"".join(struct.pack(">H", _STD_STRINGS.index(_glyph_name(ch))) for ch in chars)
    def operands(*values: int) -> bytes:
        return b"".join(struct.pack(">Bh", 28, value) for value in values)

    charstrings = [operands(600) + b"\x0e"]  # .notdef
    for ch in chars:
        program = operands(300 if ch == " " else 650)
        if ch != " " and not (ch == "7" and blank_seven):
            # rmoveto and rlineto draw a different solid contour for each character.
            program += operands(40, 0) + b"\x15" + operands(400, 0, 0, 500 + ord(ch), -400, 0) + b"\x05"
        charstrings.append(program + b"\x0e")

    def top(charset_offset: int) -> bytes:
        return _index([struct.pack(">BiBBiB", 29, charset_offset, 15, 29, charset_offset + len(charset), 17)])

    charset_offset = len(header) + len(top(0)) + len(strings_and_subrs)
    return header + top(charset_offset) + strings_and_subrs + charset + _index(charstrings)


def _synthetic_truetype_for_digits(*extra: str) -> TrueTypeFace:
    original = get_bundled_font_face("Bitstream Vera Sans")
    tables = _tables(TrueTypeFace(fonts.build_truetype_subset(original, {*BEFORE, "7", *extra})[0]))
    tables[b"name"] = _name_table("Corpus Sans", "Regular", "CorpusSans")
    os2 = bytearray(tables[b"OS/2"])
    struct.pack_into(">H", os2, 8, 0)  # Synthetic face explicitly allows embedding.
    tables[b"OS/2"] = bytes(os2)
    return TrueTypeFace(_sfnt(b"\0\1\0\0", tables))


@pytest.mark.parametrize("kind", ["truetype", "cff"])
def test_extension_requires_a_drawn_digit(kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if kind == "truetype":
        good = _synthetic_truetype_for_digits("ë")
        seven = good.unicode_cmap()[ord("7")]
        broken = _sfnt(b"\0\1\0\0", _replace_glyf(good, {seven: b""}))
        bad = TrueTypeFace(broken)
        assert bad.advance_and_lsb(seven) == good.advance_and_lsb(seven)
        assert not bad.glyph_bytes(seven)
        assert good.is_composite(good.unicode_cmap()[ord("ë")])
    else:
        good = OpenTypeCffFace(_open_type(_synthetic_cff_for_digits()))
        broken = _open_type(_synthetic_cff_for_digits(blank_seven=True))
        bad = OpenTypeCffFace(broken)
        seven = bad.unicode_cmap()[ord("7")]
        assert bad.cff.glyph(seven).width == good.cff.glyph(seven).width == 650
        assert not bad.cff.glyph(seven).outline
    source = _type0_pdf(good, BEFORE)
    text = BEFORE.replace("125", "725")
    control = _type0_pdf(good, text)
    bad_path = tmp_path / f"a-bad-{kind}.font"
    bad_path.write_bytes(broken)
    _install(monkeypatch, bad_path)
    with pytest.raises(NativeEditRefusal) as refused:
        _edit(source, tmp_path, text)
    assert refused.value.code == "FONT_GLYPH_UNAVAILABLE"
    assert refused.value.details["substitutions"][0]["characters"] == ["7"]
    assert not (tmp_path / "edited.pdf").exists()
    assert (tmp_path / "source.pdf").read_bytes() == source

    substituted, result = _edit(source, tmp_path, text, approvedSubstitution="Bitstream Vera Sans")
    assert [entry["characters"] for entry in result["fontSubstitutions"]] == ["7"]
    assert all(read == text for read in _read_back(substituted, tmp_path))
    good_path = tmp_path / f"b-good-{kind}.font"
    good_path.write_bytes(good.content)
    later_bad = tmp_path / f"c-bad-{kind}.font"
    later_bad.write_bytes(broken)
    for installed in ((bad_path, good_path), (good_path, later_bad)):
        _install(monkeypatch, *installed)
        edited, result = _edit(source, tmp_path, text)
        assert [plan["tier"] for plan in result["fontPlans"].values()] == ["verified-subset-extension"]
        assert [plan["referencePath"] for plan in result["fontPlans"].values()] == [str(good_path)]
        assert not result["fontSubstitutions"]
        assert all(read == text for read in _read_back(edited, tmp_path))
        _assert_same_look(edited, control)

    if kind == "truetype":
        combined = text.replace("due", "duë")
        edited, result = _edit(source, tmp_path, combined)
        assert [plan["tier"] for plan in result["fontPlans"].values()] == ["verified-subset-extension"]
        _assert_same_look(edited, _type0_pdf(good, combined))


@pytest.mark.parametrize("shared_advance", [False, True])
def test_extension_checks_left_side_bearing_of_existing_ink(
    shared_advance: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    face = _synthetic_truetype_for_digits()
    tables = _tables(face)
    head = bytearray(tables[b"head"])
    struct.pack_into(">H", head, 16, struct.unpack_from(">H", head, 16)[0] & ~2)
    tables[b"head"] = bytes(head)
    gid = face.unicode_cmap()[ord("u")]
    metrics = bytearray(tables[b"hmtx"])
    advance, bearing = face.advance_and_lsb(gid)
    if shared_advance:
        assert gid == face.num_glyphs - 1
        hhea = bytearray(tables[b"hhea"])
        struct.pack_into(">H", hhea, 34, gid)
        tables[b"hhea"] = bytes(hhea)
        struct.pack_into(">H", metrics, 4 * (gid - 1), advance)
        del metrics[4 * gid : 4 * gid + 2]
    tables[b"hmtx"] = bytes(metrics)
    good = TrueTypeFace(_sfnt(b"\0\1\0\0", tables))
    struct.pack_into(">h", metrics, 4 * gid + (0 if shared_advance else 2), bearing + 200)
    tables[b"hmtx"] = bytes(metrics)
    broken = _sfnt(b"\0\1\0\0", tables)
    bad = TrueTypeFace(broken)
    assert good.advance_and_lsb(gid) == (advance, bearing)
    assert bad.advance_and_lsb(gid) == (advance, bearing + 200)
    assert bad.glyph_bytes(gid) == good.glyph_bytes(gid)
    source = _type0_pdf(good, BEFORE)
    bad_path = tmp_path / "a-shifted.ttf"
    bad_path.write_bytes(broken)
    _install(monkeypatch, bad_path)
    text = BEFORE.replace("125", "725")
    with pytest.raises(NativeEditRefusal) as refused:
        _edit(source, tmp_path, text)
    assert refused.value.code == "FONT_GLYPH_UNAVAILABLE"
    assert not (tmp_path / "edited.pdf").exists()
    good_path = tmp_path / "b-matching.ttf"
    good_path.write_bytes(good.content)
    _install(monkeypatch, bad_path, good_path)
    edited, result = _edit(source, tmp_path, text)
    assert [plan["tier"] for plan in result["fontPlans"].values()] == ["verified-subset-extension"]
    _assert_same_look(edited, _type0_pdf(good, text))


@pytest.mark.parametrize(
    "glyph",
    [
        lambda _g: struct.pack(">hhhhh", 3, 0, 0, 900, 900),
        lambda _g: struct.pack(">hhhhh", 0, 0, 0, 0, 0),
        lambda _g: struct.pack(">hhhhhHHBB4h", 1, 0, 0, 900, 900, 1, 0, 1, 1, 100, 400, 100, 800),
        lambda _g: _composite((60000, 0, b"")),
        lambda g: _composite((g["1"], 0, b""), (60000, 0, b"")),
        lambda g: _composite((g["1"], 8, b"\0\0")),
        lambda g: _composite((g[" "], 0, b"")),
        lambda g: _composite((g["7"], 0, b"")),
    ],
    ids=[
        "cut short", "no outline", "only a line", "a missing part", "a drawn and a missing part", "scaled to nothing",
        "only a space", "built from itself",
    ],
)
def test_a_damaged_truetype_glyph_is_asked_about(
    glyph: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch)
    pdf = _truetype_sample(lambda g: {g["7"]: glyph(g)})
    assert _asked(pdf, tmp_path, BEFORE.replace("1", "7"))[0]["characters"] == ["7"]


def test_a_character_built_from_a_drawn_part_and_a_space_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Noteworthy builds its fractions this way."""
    _install(monkeypatch)
    pdf = _truetype_sample(lambda g: {g["7"]: _composite((g["1"], 0, b""), (g[" "], 0, b""))})
    text = BEFORE.replace("1", "7")
    out, result = _edit(pdf, tmp_path, text)
    assert {plan["tier"] for plan in result["fontPlans"].values()} == {"exact-preservation"}
    assert _read_back(out, tmp_path) == [text] * 2


def test_parts_inside_parts_are_checked_quickly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each level uses the next one 200 times, so following every path would take hours."""
    _install(monkeypatch)

    def nested(g: dict[str, int]) -> dict[int, bytes]:
        chain = [g[ch] for ch in "7Totu"]
        return {gid: _composite(*[(part, 0, b"")] * 200) for gid, part in zip(chain, [*chain[1:], g["1"]])}

    pdf = pikepdf.open(BytesIO(_truetype_sample(nested)))
    font = pdf.pages[0].Resources.Font.F1
    program = fonts._EmbeddedProgram(font, fonts.inspect_font_resource("/F1", font))
    calls = 0
    look = TrueTypeFace.glyph_bytes

    def counted(face: TrueTypeFace, gid: int) -> bytes:
        nonlocal calls
        calls += 1
        return look(face, gid)

    monkeypatch.setattr(TrueTypeFace, "glyph_bytes", counted)
    assert program.draws(ord("7"), "7")
    assert calls < 100


def test_a_big_character_table_listed_many_times_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    face = get_bundled_font_face("Liberation Sans")
    groups = b"".join(struct.pack(">III", i << 16, (i << 16) + 0xFFFF, 0) for i in range(17))
    table = struct.pack(">HHIII", 12, 0, 16 + len(groups), 0, 17) + groups
    # Half of the entries share one table, and the others start at copies of it.
    offsets = [260 + (i // 2 * len(table) if i % 2 else 0) for i in range(32)]
    entries = b"".join(struct.pack(">HHI", 3, 10, off) for off in offsets)
    crafted = TrueTypeFace(
        _sfnt(b"\0\1\0\0", _tables(face) | {b"cmap": struct.pack(">HH", 0, 32) + entries + table * 16})
    )
    mapped = 0
    parse = TrueTypeFace._parse_cmap_subtable

    def counted(*args: Any, **kwargs: Any) -> dict[int, int]:
        nonlocal mapped
        found = parse(*args, **kwargs)
        mapped += len(found) > 0
        return found

    monkeypatch.setattr(TrueTypeFace, "_parse_cmap_subtable", counted)
    first = crafted.viewer_cmaps()
    assert crafted.viewer_cmaps() is first
    crafted.unicode_cmap()
    assert mapped == 1
    assert crafted._cmap_codes <= fonts.MAX_CMAP_CODES + 0x10000


@needs_cff
def test_accents_in_a_cid_font_do_not_search_its_glyph_list() -> None:
    """Such a font has no glyph names, so there is nothing to find."""
    font = CffFont(build_cid_subset(_cff_parts()[1], [0, 1, 2], "Corpus"))

    class Unsearchable(tuple):  # type: ignore[type-arg]
        def __contains__(self, _item: object) -> bool:
            raise AssertionError("searched")

    font.charset = Unsearchable(font.charset)
    assert font.gid_for_standard_code(0x61) is None


def test_a_few_bytes_that_stand_for_many_points_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Many glyphs can share data that expands to 65,536 points each."""
    _install(monkeypatch)
    dense = struct.pack(">hhhhhHH", 1, 0, 0, 900, 900, 65535, 0) + b"\x39\xff" * 256
    pdf = pikepdf.open(BytesIO(_truetype_sample(lambda g: {g["7"]: dense})))
    font = pdf.pages[0].Resources.Font.F1
    program = fonts._EmbeddedProgram(font, fonts.inspect_font_resource("/F1", font))
    assert program.face is not None
    gid = program.face.unicode_cmap()[ord("7")]
    expanded = 0
    expand = fonts._simple_outline

    def counted(data: bytes) -> Any:
        nonlocal expanded
        expanded += 1
        return expand(data)

    monkeypatch.setattr(fonts, "_simple_outline", counted)
    ink = fonts._TrueTypeInk(program.face)
    for depth in range(6):
        for _ in range(20):
            ink._ink.clear()
            ink.has_ink(gid, depth)
    assert 0 < expanded < 40


def test_a_glyph_the_fonts_own_table_leaves_out_must_match_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    face, bold = (get_bundled_font_face("Liberation Sans", bold=b) for b in (False, True))
    installed = tmp_path / "Sans.ttf"
    installed.write_bytes(_sfnt(b"\0\1\0\0", _tables(face)))
    _install(monkeypatch, installed)
    pdf = pikepdf.Pdf.new()
    font, codes, _widths = fonts.embed_type0_subset(pdf, face, set(BEFORE))
    program = font.DescendantFonts[0].FontDescriptor.FontFile2
    subset = TrueTypeFace(program.read_bytes())
    tables = _tables(subset)
    glyphs = [subset.glyph_bytes(g) for g in range(subset.num_glyphs)]
    glyphs[codes["o"]] = bold.glyph_bytes(bold.unicode_cmap()[ord("o")])
    glyphs = [g + b"\0" * (-len(g) % 4) for g in glyphs]
    loca = [sum(map(len, glyphs[:i])) for i in range(len(glyphs) + 1)]
    head = bytearray(tables[b"head"])
    struct.pack_into(">h", head, 50, 1)
    tables |= {
        b"glyf": b"".join(glyphs), b"loca": struct.pack(f">{len(loca)}I", *loca), b"head": bytes(head),
        b"cmap": _unicode_cmap({ord("T"): codes["T"]}),
    }
    program.write(_sfnt(b"\0\1\0\0", tables))
    _page(pdf, font, b"".join(struct.pack(">H", codes[ch]) for ch in BEFORE))
    assert _asked(_saved(pdf), tmp_path, BEFORE.replace("1", "7"))[0]["characters"] == ["7"]


def _hostile_cff(glyphs: int, subr: bytes, charstring: bytes, font_dicts: int = 1) -> bytes:
    """Many glyphs and font dictionaries that all lean on one subroutine."""
    number = lambda v: b"\x1d" + struct.pack(">i", v)  # noqa: E731
    before = b"\1\0\4\4" + _index([b"X"])
    strings = _index([b"Adobe", b"Identity"]) + _index([])
    charset = b"\2" + struct.pack(">HH", 1, glyphs - 2)
    select = b"\3" + struct.pack(">HHBH", 1, 0, 0, glyphs)
    chars = _index([charstring] * glyphs)
    private = number(6) + b"\x13" + _index([subr])

    def build(at: tuple[int, ...]) -> tuple[bytes, tuple[int, ...]]:
        top = _index(
            [
                number(391) + number(392) + number(0) + b"\x0c\x1e" + number(at[0]) + b"\x0f" + number(at[1])
                + b"\x0c\x25" + number(at[2]) + b"\x11" + number(at[4]) + b"\x0c\x24"
            ]
        )
        parts = [before + top + strings, charset, select, chars, private]
        ends = [sum(map(len, parts[: i + 1])) for i in range(5)]
        return b"".join(parts) + _index([number(6) + number(at[3]) + b"\x12"] * font_dicts), tuple(ends)

    return build(build((0,) * 5)[1])[0]


def test_a_hostile_cff_font_has_a_fixed_cost() -> None:
    lines = _hostile_cff(400, b"\x8c\x8c\x05" * 15_000 + b"\x0b", b"\x8b\x8b\x15\x20\x0a\x0e")
    font = CffFont(lines, max_steps=100_000)
    with pytest.raises(ValueError, match="too complex"):
        for gid in range(400):
            font.glyph(gid)
    assert font._steps < 200_000
    shared = CffFont(_hostile_cff(3, b"\0" * 100_000 + b"\x0b", b"\x8b\x8b\x15\x0e", font_dicts=256))
    assert len({id(fd.subrs) for fd in shared._fds}) == 1


def test_an_oversized_font_program_is_not_expanded() -> None:
    pdf = pikepdf.Pdf.new()
    stream = pdf.make_stream(b"")
    stream.write(zlib.compress(bytes(fonts.MAX_FONT_BYTES + 100)), filter=Name.FlateDecode)
    with pytest.raises(ValueError, match="too large"):
        fonts._font_program_bytes(stream)


def test_an_infinite_number_in_a_font_is_a_damaged_font() -> None:
    with pytest.raises(ValueError):
        cff_fonts._dict_items(b"\x1e\x1b\x99\x9f\x05")


def test_a_font_without_a_name_matches_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, _control, path = _sample("truetype-type0", tmp_path)
    _install(monkeypatch, path)
    with pikepdf.open(BytesIO(source)) as pdf:
        info = fonts.inspect_font_resource("F1", pdf.pages[0].Resources.Font.F1)
        assert len(list(fonts._matching_references(info))) == 1
        info.family = "-"
        assert not list(fonts._matching_references(info))


@pytest.mark.parametrize("family", ["Liberation Sans", "Bitstream Vera Sans"])
def test_one_yes_covers_only_that_edit(family: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    source = _type0_pdf(get_bundled_font_face("Liberation Sans"), BEFORE)
    after = "Total due 725."
    saved, _result = _edit(source, tmp_path, after, approvedSubstitution=family)
    with pikepdf.open(BytesIO(saved)) as pdf:
        substitute = next(str(key).lstrip("/") for key in pdf.pages[0].Resources.Font if str(key).startswith("/FSUB"))
    # Deleting something else keeps the approved character and asks nothing.
    shorter = after.split(" ", 1)[1]
    kept, _result = _edit(saved, tmp_path, shorter)
    assert _read_back(kept, tmp_path) == [shorter] * 2
    # Naming the substitute font in the request is not an approval.
    spans = [{"text": "7", "fontResource": substitute}]
    assert _asked(saved, tmp_path, "", spans=spans)[0]["characters"] == ["7"]


def _cmap_table(chars: str, kinds: str) -> bytes:
    """A cmap for glyphs 1, 2, 3... with any of a (u)nicode, (m)ac and (s)ymbol table."""
    tables = []
    if "m" in kinds:
        codes = bytearray(256)
        for gid, ch in enumerate(chars, start=1):
            for code in ch.encode("mac_roman", errors="ignore"):
                codes[code] = gid
        tables.append((1, 0, struct.pack(">HHH", 0, 262, 0) + bytes(codes)))
    if "s" in kinds:
        by_code = {0xF000 + ch.encode("cp1252")[0]: gid for gid, ch in enumerate(chars, start=1)}
        tables.append((3, 0, _unicode_cmap(by_code)[12:]))
    if "u" in kinds:
        tables.append((3, 1, _unicode_cmap({ord(ch): gid for gid, ch in enumerate(chars, start=1)})[12:]))
    head, body = struct.pack(">HH", 0, len(tables)), b""
    for platform, encoding, data in tables:
        head += struct.pack(">HHI", platform, encoding, 4 + 8 * len(tables) + len(body))
        body += data
    return head + body


ENCODINGS = {
    "none": None,
    "windows": Name.WinAnsiEncoding,
    "mac": Name.MacRomanEncoding,
    "differences": Dictionary(BaseEncoding=Name.WinAnsiEncoding, Differences=Array([200, Name.section, Name.eacute])),
}


@pytest.mark.parametrize("flags", [0, 4, 32, 36])
@pytest.mark.parametrize("kinds", ["u", "m", "s", "um", "ms", "us", "ums"])
def test_a_character_counts_as_drawn_only_when_the_page_shows_it(kinds: str, flags: int) -> None:
    """Every code, against the letter the PDF renderer really draws, not an empty box or another one."""
    chars = "a'\u00df\u00c6\u00ec\u00c8\u00e9\u2022\u2013"
    # Glyph 1 is a bar at the left, and each later glyph's bar stands further right.
    glyphs = [b""]
    for left in range(100, 100 + 200 * len(chars), 200):
        bar = struct.pack(">hhhhh", 1, left, 0, left + 100, 900) + struct.pack(">HH", 3, 0) + bytes([1] * 4)
        bar += struct.pack(">hhhh", left, 0, 100, 0) + struct.pack(">hhhh", 0, 900, 0, -900)
        glyphs.append(bar + b"\0" * (-len(bar) % 4))
    tables = _tables(TrueTypeFace(_mac_writer_truetype(get_bundled_font_face("Liberation Sans"), "abcdefghi")))
    tables[b"glyf"] = b"".join(glyphs)
    tables[b"hmtx"] = struct.pack(">Hh", 2048, 0) + b"".join(
        struct.pack(">Hh", 2048, 100 + 200 * i) for i in range(len(chars))
    )
    tables[b"loca"] = struct.pack(">11I", *(sum(map(len, glyphs[:i])) for i in range(11)))
    tables[b"cmap"] = _cmap_table(chars, kinds)
    program = _sfnt(b"\0\1\0\0", tables)
    codes = range(33, 256)
    for label, encoding in ENCODINGS.items():
        pdf = pikepdf.Pdf.new()
        font = _simple_font(
            pdf, "AAAAAB+Squares", "/TrueType", "WinAnsiEncoding", dict.fromkeys(range(32, 256), 1000), "/FontFile2",
            pdf.make_stream(program),
        )
        font.FontDescriptor.Flags = flags
        if encoding is None:
            del font["/Encoding"]
        else:
            font.Encoding = encoding
        page = pdf.add_blank_page(page_size=(100, 20 * len(codes)))
        page.Resources = Dictionary(Font=Dictionary(F1=font))
        page.Contents = pdf.make_stream(
            b"BT /F1 20 Tf 20 TL 2 4 Td " + b"".join(b"<%02x> Tj 0 20 Td " % code for code in codes) + b"ET"
        )
        image = pdfium.PdfDocument(_saved(pdf))[0].render(scale=4, grayscale=True).to_numpy()
        rows = 255 - image.reshape(len(codes), 80, -1)[::-1]
        info = fonts.inspect_font_resource("F1", font)
        embedded = fonts._open_embedded(font, info)
        assert embedded is not None
        wrong = []
        for row, code in zip(rows, codes):
            ch = info.unicode_map.get(code, "")
            if len(ch) != 1 or not embedded.draws(code, ch):
                continue
            # The bars are 100 units wide, 200 apart, at 20 pt and 4 pixels a point from x = 2.
            inked = np.flatnonzero(row[20:56].sum(axis=0))
            shown = chars[round(((inked.mean() / 4 - 2) / 20 * 2048 - 150) / 200)] if len(inked) else None
            if shown != ch:
                wrong.append((label, hex(code), ch, shown))
        assert not wrong


@pytest.mark.parametrize("cid", [None, "Identity-H", "own CMap"])
def test_an_empty_box_already_on_the_page_is_never_reused(
    cid: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text the page draws as an empty box, here in white, says nothing about what the font holds."""
    _install(monkeypatch)
    face = get_bundled_font_face("Liberation Sans")
    text = "Total due 125."
    if cid:
        source = _type0_pdf(face, text)
        box = b"<0000>"
    else:
        source = _simple_pdf(
            text, "".join(sorted({*text, "7"})), name="AAAAAB+ClientSans", codec="cp1252", encoding="WinAnsiEncoding",
            subtype="/TrueType", key="/FontFile2", program=fonts.build_truetype_subset(face, set(text))[0],
            width_of=_truetype_width(face),
        )
        box = b"(7)"
    with pikepdf.open(BytesIO(source)) as pdf:
        page = pdf.pages[0]
        if cid:
            table = page.Resources.Font.F1.ToUnicode
            table.write(table.read_bytes().replace(b"endcmap", b"1 beginbfchar\n<0000> <0037>\nendbfchar\nendcmap", 1))
            if cid == "own CMap":
                page.Resources.Font.F1.Encoding = pdf.make_stream(
                    b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Own def\n"
                    b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
                    b"1 begincidrange\n<0000> <FFFF> 0\nendcidrange\nendcmap end end",
                    Type=Name.CMap, CMapName=Name.Own,
                )
        page.contents_add(pdf.make_stream(b"q 1 g BT /F1 14 Tf 72 500 Td " + box + b" Tj ET Q"))
        source = _saved(pdf)
    asked = _asked(source, tmp_path, "Total due 725.")[0]
    # A font with its own code table isn't read, so all of its text would change font.
    assert asked["scope"] == ("all" if cid == "own CMap" else "missing")
    assert "7" in asked["characters"]


def test_characters_already_on_the_page_are_never_asked_about(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Curly quotes, dashes and the euro sign in a font whose flags and encoding disagree."""
    _install(monkeypatch)
    face = get_bundled_font_face("Liberation Sans")
    text = "\u201cNet \u20ac125\u201d \u2013 \u2022 due"
    source = _simple_pdf(
        text, "".join(sorted(set(text))), name="AAAAAB+ClientSans", codec="cp1252", encoding="WinAnsiEncoding",
        subtype="/TrueType", key="/FontFile2", program=_sfnt(b"\0\1\0\0", _tables(face)), width_of=_truetype_width(face),
    )
    with pikepdf.open(BytesIO(source)) as pdf:
        pdf.pages[0].Resources.Font.F1.FontDescriptor.Flags = 4
        source = _saved(pdf)
    out, result = _edit(source, tmp_path, text.replace("125", "152"))
    assert {plan["tier"] for plan in result["fontPlans"].values()} == {"exact-preservation"}
    assert _read_back(out, tmp_path) == [text.replace("125", "152")] * 2


def test_a_ligature_elsewhere_in_the_font_does_not_stop_an_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    face = get_bundled_font_face("Liberation Sans")
    installed = tmp_path / "Sans.ttf"
    installed.write_bytes(_sfnt(b"\0\1\0\0", _tables(face)))
    _install(monkeypatch, installed)
    source = _simple_pdf(
        "Pro 125", " 125Pro", name="AAAAAB+LiberationSans", codec="cp1252", encoding="WinAnsiEncoding",
        subtype="/TrueType", key="/FontFile2", width_of=_truetype_width(face),
        program=fonts.build_truetype_subset(face, set("Pro 125\ufb01"))[0],
    )
    with pikepdf.open(BytesIO(source)) as pdf:
        font = pdf.pages[0].Resources.Font.F1
        font.Encoding = Dictionary(BaseEncoding=Name.WinAnsiEncoding, Differences=Array([2, Name.fi]))
        font.Widths = Array([500] * 30 + list(font.Widths))
        font.FirstChar = 2
        pairs = "".join(f"<{ord(ch):02X}> <{ord(ch):04X}>\n" for ch in " 125Pro") + "<02> <FB01>\n"
        font.ToUnicode = pdf.make_stream(
            b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n8 beginbfchar\n"
            + pairs.encode() + b"endbfchar\nendcmap"
        )
        source = _saved(pdf)
    out, result = _edit(source, tmp_path, "Pro 725")
    assert {plan["tier"] for plan in result["fontPlans"].values()} == {"verified-subset-extension"}
    assert _read_back(out, tmp_path) == ["Pro 725"] * 2


@needs_cff
def test_an_unreadable_font_always_asks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even for characters the page already has. A yes puts all of the edited text in the similar font."""
    _install(monkeypatch)
    source = _cff_sample(b"not a font" * 9, "Total due 125.")
    assert _asked(source, tmp_path, "Total due 152.")[0]["scope"] == "all"
    out, _result = _edit(
        source, tmp_path, "Total due 152.", approvedSubstitution="Liberation Sans", allowExpandIntoClearSpace=True
    )
    assert _read_back(out, tmp_path) == ["Total due 152."] * 2


@pytest.mark.parametrize("family", ["Liberation Sans", "Bitstream Vera Sans"])
def test_a_later_edit_never_asks_about_a_blank_space(family: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    source = _type0_pdf(get_bundled_font_face("Liberation Sans"), "Total due 125.")
    # The line breaks between the two numbers, so the space there belongs to the substitute font.
    text = "Tot 12 due 9 97 end"
    saved, _result = _edit(source, tmp_path, text, approvedSubstitution=family, allowExpandIntoClearSpace=True)
    later, _result = _edit(saved, tmp_path, text.replace("12", "2"), allowExpandIntoClearSpace=True)
    assert _read_back(later, tmp_path) == [text.replace("12", "2")] * 2


@needs_cff
def test_macroman_uses_pdf_glyph_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    _, table, names = _build_simple_encoding(Name.MacRomanEncoding, "CorpusSerif")
    assert {code: (names[code], table[code]) for code in (0xCA, 0xDB, 0xDE, 0xDF)} == {
        0xCA: ("space", " "), 0xDB: ("currency", "¤"), 0xDE: ("fi", "fi"), 0xDF: ("fl", "fl"),
    }
    raw, face, width = _cff_parts()
    text = "Total 125¤"
    pdf = pikepdf.Pdf.new()
    encoded = text[:-1].encode() + b"\xdb"
    widths = {code: width(ch) if ch != "¤" else face.glyph(face.gid_for_name("currency")).width
              for code, ch in zip(encoded, text)}
    stream = pdf.make_stream(raw)
    stream.Subtype = Name.Type1C
    font = _simple_font(pdf, "AAAAAB+CorpusSerif", "/Type1", "MacRomanEncoding", widths, "/FontFile3", stream)
    _page(pdf, font, encoded)
    assert _asked(_saved(pdf), tmp_path, "Total 125€")[0]["characters"] == ["€"]


@needs_cff
@pytest.mark.parametrize("outline_format", ["cff", "truetype"])
def test_a_mapped_ligature_must_match(outline_format: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if outline_format == "cff":
        raw, cff, _ = _cff_parts()
        cmap = OpenTypeCffFace(_open_type(raw)).unicode_cmap() | {0xFB01: cff.gid_for_name("fi")}
        face = OpenTypeCffFace(_open_type(raw, cmap=cmap))
        wrong = _open_type(raw, cmap=cmap | {0xFB01: cmap[ord("o")]})
        path = tmp_path / "Serif.otf"
    else:
        face = get_bundled_font_face("Liberation Sans")
        cmap = face.unicode_cmap()
        wrong = _sfnt(b"\0\1\0\0", _tables(face) | {b"cmap": _unicode_cmap(cmap | {0xFB01: cmap[ord("o")]})})
        path = tmp_path / "Sans.ttf"

    text = "Total 125 ﬁ"
    with pikepdf.open(BytesIO(_type0_pdf(face, text))) as pdf:
        font = pdf.pages[0].Resources.Font.F1
        cmap_bytes = font.ToUnicode.read_bytes()
        assert b"<FB01>" in cmap_bytes
        font.ToUnicode.write(cmap_bytes.replace(b"<FB01>", b"<00660069>"))
        info = fonts.inspect_font_resource("F1", font)
        assert "fi" in info.unicode_map.values()
        assert fonts.verify_subset_against_reference(font, info, face)[0]
        source = _saved(pdf)
    path.write_bytes(wrong)
    _install(monkeypatch, path)
    assert _asked(source, tmp_path, "Total 725")[0]["characters"] == ["7"]


@needs_cff
@pytest.mark.parametrize("metric", ["Widths", "W", "DW"])
def test_cff_extension_checks_pdf_advances(metric: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, _, path = _sample("cff-simple" if metric == "Widths" else "cff-type0", tmp_path)
    _install(monkeypatch, path)
    ref = OpenTypeCffFace(path.read_bytes())
    with pikepdf.open(BytesIO(source)) as pdf:
        font = pdf.pages[0].Resources.Font.F1
        if metric == "Widths":
            idx = ord("T") - int(font.FirstChar)
            width = font.Widths[idx]
            font.Widths[idx] = width + 0.5
            assert fonts.verify_subset_against_reference(font, fonts.inspect_font_resource("F1", font), ref)[0]
            font.Widths[idx] = width + 30
        else:
            info = fonts.inspect_font_resource("F1", font)
            cid = next(cid for cid, ch in info.unicode_map.items() if ch == "T")
            desc = font.DescendantFonts[0]
            idx = list(desc.W).index(cid)
            if metric == "W":
                desc.W[idx + 1] = Array([info.widths[cid] + 30])
            else:
                desc.W = Array([v for i, v in enumerate(desc.W) if i not in (idx, idx + 1)])
                desc.DW = info.widths[cid] + 30
        source = _saved(pdf)
    assert _asked(source, tmp_path, BEFORE.replace("1", "7"))[0]["characters"] == ["7"]


@needs_cff
@pytest.mark.parametrize(("flag", "status", "code"), [
    (2, "restricted", "FONT_LICENSE_RESTRICTED"),
    (4, "preview-print", "FONT_LICENSE_PREVIEW_PRINT"),
    (0x100, "no-subsetting", "FONT_LICENSE_NO_SUBSETTING"),
    (0x200, "bitmap-only", "FONT_LICENSE_BITMAP_ONLY"),
])
def test_embedded_opentype_cff_license_is_enforced(
    flag: int, status: str, code: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _, path = _sample("cff-simple", tmp_path)
    _install(monkeypatch, path)
    with pikepdf.open(BytesIO(source)) as pdf:
        font = pdf.pages[0].Resources.Font.F1
        stream = font.FontDescriptor.FontFile3
        stream.write(_open_type(stream.read_bytes(), flag))
        stream.Subtype = Name.OpenType
        assert fonts.inspect_font_capabilities(pdf, 0)[0]["licenseStatus"] == status
        source = _saved(pdf)
    with pytest.raises(NativeEditRefusal) as caught:
        _edit(source, tmp_path, BEFORE.replace("1", "7"))
    assert caught.value.code == code
    assert caught.value.details["canSubstitute"]


@pytest.mark.parametrize("family", ["Liberation Sans", "Bitstream Vera Sans"])
def test_a_legacy_substitute_needs_approval_for_new_text(family: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    face = get_bundled_font_face(family)
    with pikepdf.open(BytesIO(_type0_pdf(face, "Total 125"))) as pdf:
        page = pdf.pages[0]
        page.Resources.Font.FSUB1 = page.Resources.Font.F1
        del page.Resources.Font[Name.F1]
        page.Contents.write(page.Contents.read_bytes().replace(b"/F1 ", b"/FSUB1 "))
        source = _saved(pdf)
    assert _asked(source, tmp_path, "Total 1125", allowExpandIntoClearSpace=True)[0]["characters"] == ["1"]
    out, result = _edit(source, tmp_path, "Total 1125", approvedSubstitution=family, allowExpandIntoClearSpace=True)
    assert _read_back(out, tmp_path) == ["Total 1125"] * 2
    assert result["fontPlans"]["FSUB1"]["tier"] == "exact-preservation"
    assert result["fontSubstitutions"][0]["characters"] == "1"
    unchanged = [{"text": "Total 125", "fontResource": "/FSUB1"}]
    _, result = _edit(source, tmp_path, "", spans=unchanged)
    assert result["fontPlans"]["FSUB1"]["tier"] == "exact-preservation"
    changed = [{**unchanged[0], "text": "Total 1125"}]
    assert _asked(source, tmp_path, "", spans=changed, allowExpandIntoClearSpace=True)[0]["characters"] == ["1"]


def test_another_fonts_fsub_resource_is_not_a_legacy_substitute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    bold = get_bundled_font_face("Liberation Sans", bold=True)
    face = TrueTypeFace(_sfnt(b"\0\1\0\0", _tables(bold) | {
        b"name": _name_table("Liberation Sans", "Regular", "LiberationSans"),
    }))
    with pikepdf.open(BytesIO(_type0_pdf(face, "Total 125"))) as pdf:
        page = pdf.pages[0]
        page.Resources.Font.FSUB1 = page.Resources.Font.F1
        del page.Resources.Font[Name.F1]
        page.Contents.write(page.Contents.read_bytes().replace(b"/F1 ", b"/FSUB1 "))
        source = _saved(pdf)
    out, result = _edit(source, tmp_path, "Total 152")
    assert _read_back(out, tmp_path) == ["Total 152"] * 2
    assert result["fontPlans"]["FSUB1"]["tier"] == "exact-preservation"


@pytest.mark.parametrize("limit", ["steps", "cache"])
def test_installed_cff_face_stays_bounded_across_edits(limit: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _hostile_cff(10, b"\x8c\x8c\x05" * 100 + b"\x0b", b"\x8b\x8b\x15\x20\x0a\x0e")
    path = tmp_path / "Serif.otf"
    cmap = {ord(ch): gid for gid, ch in enumerate("一二三四五六七八九", 1)}
    path.write_bytes(_open_type(lines, cmap=cmap))
    if limit == "steps":
        monkeypatch.setattr(fonts, "MAX_REFERENCE_CFF_STEPS", 1_000, raising=False)
    else:
        monkeypatch.setattr(fonts, "MAX_REFERENCE_CFF_CACHE_BYTES", 80_000, raising=False)
    fonts._load_face_cached.cache_clear()
    try:
        face = fonts._load_face_cached(str(path))
        assert isinstance(face, OpenTypeCffFace)
        fonts.build_cff_subset(face, {"一"}, "CorpusSerif")
        assert fonts._load_face_cached(str(path)) is face
        with pytest.raises(NativeEditRefusal) as caught:
            fonts.build_cff_subset(face, {"二", "三"}, "CorpusSerif")
        assert caught.value.code == "FONT_CORRUPT_SUBSET"
        assert ("too complex" if limit == "steps" else "outline cache limit") in caught.value.message
        assert len(face.cff._glyphs) <= 3
        fonts.build_cff_subset(face, {"一"}, "CorpusSerif")
    finally:
        fonts._load_face_cached.cache_clear()


def test_large_installed_cff_face_can_supply_cjk_text() -> None:
    cff = _hostile_cff(20_000, b"\x8c\x8c\x05\x0b", b"\x8b\x8b\x15\x20\x0a\x0e")
    chars = {"一": 1, "二": 10_000, "三": 19_999}
    face = OpenTypeCffFace(_open_type(cff, cmap={ord(ch): gid for ch, gid in chars.items()}))
    _, codes, _ = fonts.build_cff_subset(face, set(chars), "CorpusSerif")
    assert codes.keys() == chars.keys()


@needs_cff
def test_winansi_unused_zero_width_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, _, path = _sample("cff-simple", tmp_path)
    _install(monkeypatch, path)
    with pikepdf.open(BytesIO(source)) as pdf:
        page = pdf.pages[0]
        font = page.Resources.Font.F1
        font.Encoding = Name.WinAnsiEncoding
        while font.LastChar < 174:
            font.Widths.append(0)
            font.LastChar += 1
        padded = _saved(pdf)
        # The same zero-width alias for space now occurs in a TJ string.
        page.Contents.write(page.Contents.read_bytes() + b" BT /F1 14 Tf 72 600 Td [<a0>] TJ ET")
        drawn_alias = _saved(pdf)
        page.Contents.write(page.Contents.read_bytes().split(b" BT /F1")[0])
        font.Widths[ord("T") - int(font.FirstChar)] = 0
        drawn_zero = _saved(pdf)
    out, result = _edit(padded, tmp_path, AFTER)
    assert result["fontPlans"]["F1"]["tier"] == "verified-subset-extension"
    assert result["fontSubstitutions"] == []
    assert _read_back(out, tmp_path) == [AFTER] * 2
    for sample in (drawn_alias, drawn_zero):
        assert _asked(sample, tmp_path, BEFORE.replace("1", "7"))[0]["characters"] == ["7"]
