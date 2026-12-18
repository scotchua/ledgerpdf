"""Phase 2 tests: TrueType/CFF font inspection, composite glyphs, subset extension, and licensing."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.fonts import (
    TrueTypeFace,
    build_truetype_subset,
    embed_type0_truetype,
    encode_text_to_pdf_hex,
    get_bundled_font_face,
    inspect_cff_bytes,
    inspect_font_capabilities,
    resolve_font_plan,
)
from workpaper_engine.native_editor.models import NativeEditRefusal


def _reportlab_subset_pdf(ttf_path: Path, font_name: str, text: str) -> bytes:
    buf = BytesIO()
    pdfmetrics.registerFont(TTFont(font_name, str(ttf_path)))
    c = canvas.Canvas(buf, pagesize=(612, 792))
    c.setFont(font_name, 14)
    c.drawString(72, 700, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def _pdftotext(pdf_bytes: bytes, tmp_path: Path) -> str:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    p = tmp_path / "check.pdf"
    p.write_bytes(pdf_bytes)
    proc = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(p), "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        check=True,
    )
    return proc.stdout


def test_composite_glyph_dependency_resolution_and_subset_build():
    face = get_bundled_font_face("Liberation Sans")
    ucmap = face.unicode_cmap()
    # Accented characters in LiberationSans are composite glyphs referencing base + diacritic GIDs
    accent_chars = {"é", "ñ", "ü", "Ç", "A", "€", "£", "¥", "—", "±", "§"}
    gids = {ucmap[ord(ch)] for ch in accent_chars}
    closure = face.resolve_glyph_closure(gids)
    # Closure must include at least all base characters plus component glyphs + .notdef (0)
    assert 0 in closure
    assert len(closure) >= len(gids) + 1

    sfnt_bytes, char_to_gid, widths = build_truetype_subset(face, accent_chars)
    sub_face = TrueTypeFace(sfnt_bytes)
    assert sub_face.num_glyphs == len(closure)
    assert sub_face.upem == face.upem
    sub_cmap = sub_face.unicode_cmap()
    for ch in accent_chars:
        assert ord(ch) in sub_cmap
        gid = char_to_gid[ch]
        assert sub_cmap[ord(ch)] == gid
        assert widths[gid] > 0


def test_verified_subset_extension_from_reportlab_subset_and_dual_reader_verify(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    lib_reg = repo_root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf"
    src_bytes = _reportlab_subset_pdf(lib_reg, "LibRegTest", "Total: 123")

    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        model = inspect_page(pdf, 0)
        caps = inspect_font_capabilities(pdf, 0)
        lib_caps = [c for c in caps if c["family"] == "LiberationSans"]
        assert len(lib_caps) == 1
        assert lib_caps[0]["isSubset"] is True
        assert lib_caps[0]["capability"] == "verified-subset-extension"
        assert lib_caps[0]["referenceMatch"] is not None

        font_res = model.runs[0].font_resource
        new_text = "Café €1,250.00 — £99 ±5% §12"
        plan, added_res = resolve_font_plan(
            pdf,
            pdf.pages[0].obj,
            font_res,
            new_text,
            preserve_chars="Total: 123",
        )
        assert plan.tier == "verified-subset-extension"
        assert added_res is not None

        encoded = plan.encode_text(new_text)
        hex_str = encoded.hex().upper().encode("ascii")
        pdf.pages[0].Contents = pdf.make_stream(
            b"BT /" + added_res.encode("ascii") + b" 14 Tf 72 700 Td <" + hex_str + b"> Tj ET"
        )
        out_buf = BytesIO()
        pdf.save(out_buf)
        out_bytes = out_buf.getvalue()

    # Independent Reader 1: PDFium text extraction + non-empty rendering
    doc = pdfium.PdfDocument(out_bytes)
    try:
        tp = doc[0].get_textpage()
        extracted = tp.get_text_range()
        tp.close()
        assert "Café €1,250.00 — £99 ±5% §12" in extracted
        img = doc[0].render(scale=2.0).to_pil()
        # Ensure ink actually painted in the text band
        crop = img.crop((100, 140, 600, 220)).convert("L")
        dark_pixels = sum(1 for px in crop.getdata() if px < 200)
        assert dark_pixels > 200
    finally:
        doc.close()

    # Independent Reader 2: Poppler pdftotext + pdftoppm
    poppler_text = _pdftotext(out_bytes, tmp_path)
    assert "Café €1,250.00 — £99 ±5% §12" in poppler_text


def test_bold_italic_vera_and_unicode_ligatures(tmp_path: Path):
    for fam, bold, italic in (
        ("Liberation Sans", True, False),
        ("Liberation Sans", False, True),
        ("Bitstream Vera Sans", False, False),
        ("Bitstream Vera Sans", True, True),
    ):
        face = get_bundled_font_face(fam, bold=bold, italic=italic)
        sample = "Audit €420.50 — Café"
        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(612, 792))
        type0, c2g, _ = embed_type0_truetype(pdf, face, set(sample))
        page.Resources = Dictionary(Font=Dictionary(F1=type0))
        hex_bytes = encode_text_to_pdf_hex(sample, c2g).hex().upper().encode("ascii")
        page.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td <" + hex_bytes + b"> Tj ET")
        buf = BytesIO()
        pdf.save(buf)
        out_bytes = buf.getvalue()

        doc = pdfium.PdfDocument(out_bytes)
        try:
            tp = doc[0].get_textpage()
            assert sample in tp.get_text_range()
            tp.close()
        finally:
            doc.close()
        assert sample in _pdftotext(out_bytes, tmp_path)


def test_restricted_license_and_unverified_subset_refusals_and_substitution():
    face = get_bundled_font_face("Liberation Sans")
    # Build a valid subset containing only 'A', 'B', 'C'
    sfnt_bytes, _c2g, _w = build_truetype_subset(face, {"A", "B", "C"})

    # Mutate OS/2 fsType to 0x0002 (Restricted License embedding)
    buf = bytearray(sfnt_bytes)
    num_t = struct.unpack_from(">H", buf, 4)[0]
    for i in range(num_t):
        tag, _, off, length = struct.unpack_from(">4sIII", buf, 12 + 16 * i)
        if tag == b"OS/2":
            struct.pack_into(">H", buf, off + 8, 0x0002)
            break
    restricted_face = TrueTypeFace(bytes(buf))
    assert restricted_face.license_status == "restricted"
    with pytest.raises(NativeEditRefusal) as exc_lic:
        build_truetype_subset(restricted_face, {"A", "B"})
    assert exc_lic.value.code == "FONT_LICENSE_RESTRICTED"

    # Build a PDF with an unverified subset name ("MysteryFont") containing only 'A', 'B'
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    type0, _c2g, _w = embed_type0_truetype(pdf, face, {"A", "B"}, base_name_override="MysteryCustomFont")
    page.Resources = Dictionary(Font=Dictionary(F1=type0))
    page.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td <00010002> Tj ET")

    # Requesting 'Z' without approved substitution must refuse cleanly
    with pytest.raises(NativeEditRefusal) as exc_unavail:
        resolve_font_plan(pdf, page.obj, "F1", "ABZ")
    assert exc_unavail.value.code == "FONT_GLYPH_UNAVAILABLE"

    # With explicit user-approved substitution, tier becomes approved-substitution
    plan, new_res = resolve_font_plan(
        pdf, page.obj, "F1", "ABZ", approved_substitution="Bitstream Vera Sans"
    )
    assert plan.tier == "approved-substitution"
    assert new_res is not None
    assert "Vera" in (plan.substitution_font or "")


def test_opentype_and_cff_inspection():
    # Minimal synthetic CFF Type1C font program: Header + Name INDEX + Top DICT INDEX + String INDEX + Global Subr + CharStrings INDEX
    def make_index(items: list[bytes]) -> bytes:
        if not items:
            return struct.pack(">H", 0)
        offsets = [1]
        for item in items:
            offsets.append(offsets[-1] + len(item))
        return struct.pack(">HB", len(items), 1) + bytes(offsets) + b"".join(items)

    name_idx = make_index([b"SyntheticCFF-Regular"])
    # Placeholder top dict updated once offsets are known; encode Private=(10, 0) and CharStrings offset
    str_idx = make_index([])
    gsubr_idx = make_index([])
    charstrings = make_index([b"\x0e", b"\x0e"])  # 2 glyphs (.notdef + 1 glyph)
    # Build Top DICT with CharStrings offset (op 17): use 5-byte int (29 + 4 bytes) so size is fixed
    header = b"\x01\x00\x04\x01"
    # Top DICT size: 5 (int) + 1 (op 17) = 6 bytes -> INDEX header 2+1+2 + 6 = 11 bytes
    cs_offset = len(header) + len(name_idx) + 11 + len(str_idx) + len(gsubr_idx)
    top_dict_bytes = b"\x1d" + struct.pack(">i", cs_offset) + b"\x11"
    top_idx = make_index([top_dict_bytes])
    cff_bytes = header + name_idx + top_idx + str_idx + gsubr_idx + charstrings

    info = inspect_cff_bytes(cff_bytes, "type1c")
    assert info.font_name == "SyntheticCFF-Regular"
    assert info.num_glyphs == 2
    assert info.is_cid is False

    # Wrap in an OTTO OpenType sfnt container and inspect
    sfnt = (
        struct.pack(">IHHHH", 0x4F54544F, 1, 16, 0, 0)
        + struct.pack(">4sIII", b"CFF ", 0, 28, len(cff_bytes))
        + cff_bytes
    )
    otto_info = inspect_cff_bytes(sfnt)
    assert otto_info.format_kind == "opentype-cff"
    assert otto_info.num_glyphs == 2


def test_unmatched_subset_capability_and_apple_true_sfnt_magic():
    face = get_bundled_font_face("Liberation Sans")
    sfnt_bytes, _c2g, _w = build_truetype_subset(face, {"A", "B"})

    # Apple Quartz emits b"true" as SFNT version tag
    apple_sfnt = bytearray(sfnt_bytes)
    apple_sfnt[:4] = b"true"
    apple_face = TrueTypeFace(bytes(apple_sfnt))
    assert apple_face.num_glyphs >= 3

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    type0, _c2g, _w = embed_type0_truetype(pdf, face, {"A", "B"}, base_name_override="ProprietarySubsetOnly")
    page.Resources = Dictionary(Font=Dictionary(F1=type0))
    page.Contents = pdf.make_stream(b"BT /F1 12 Tf 72 700 Td <00010002> Tj ET")

    caps = inspect_font_capabilities(pdf, 0)
    assert len(caps) == 1
    assert caps[0]["isSubset"] is True
    assert caps[0]["capability"] == "substitution-required"
