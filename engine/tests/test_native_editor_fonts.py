"""Phase 2 tests: TrueType/CFF font inspection, composite glyphs, subset extension, and licensing."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import Image
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.native_editor import fonts as fonts_module
from workpaper_engine.native_editor.api import (
    native_edit_apply,
    native_edit_inspect,
    native_edit_preview,
)
from workpaper_engine.native_editor.content_parser import inspect_font_resource, inspect_page
from workpaper_engine.native_editor.fonts import (
    CID_WIDTH_DECIMALS,
    FontResolutionPlan,
    TrueTypeFace,
    _pdf_width_number,
    _scale_advance_width_1000,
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
        encoding="utf-8",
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


def _ascii_liberation_subset_source() -> tuple[bytes, Path]:
    repo_root = Path(__file__).resolve().parents[2]
    lib_reg = repo_root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf"
    return _reportlab_subset_pdf(lib_reg, "LibRegGuidance", "Invoice Total 123"), lib_reg


def _font_state(pdf: pikepdf.Pdf) -> tuple[set[str], bytes]:
    fonts = pdf.pages[0].Resources.Font
    programs = []
    for key in sorted(fonts.keys()):
        f = fonts[key]
        if "/DescendantFonts" in f:
            f = f.DescendantFonts[0]
        if "/FontDescriptor" in f and "/FontFile2" in f.FontDescriptor:
            programs.append(f.FontDescriptor.FontFile2.read_bytes())
    return set(fonts.keys()), b"".join(programs)


def test_verified_reference_gap_refusals_report_only_real_missing_glyphs(monkeypatch):
    src, lib_reg = _ascii_liberation_subset_source()
    # Deterministic across platforms: only the bundled Liberation Sans reference, no system fonts.
    monkeypatch.setattr(
        fonts_module,
        "discover_reference_fonts",
        lambda: [("bundled-liberation", lib_reg, "LiberationSans", "Liberation Sans Regular")],
    )
    ref_cmap = TrueTypeFace(lib_reg.read_bytes()).unicode_cmap()
    ruble, acute = "₽", "́"
    # Preconditions from the bundled reference itself.
    assert ord("€") in ref_cmap and ord("é") in ref_cmap and ord("И") in ref_cmap
    assert ord(ruble) not in ref_cmap
    assert ord(acute) not in ref_cmap

    with pikepdf.open(BytesIO(src)) as pdf:
        font_res = inspect_page(pdf, 0).runs[0].font_resource
        before = _font_state(pdf)

        # Supported siblings: Cyrillic, Euro and precomposed e acute extend successfully.
        for ok_text in ("Итого", "Café €5"):
            plan, added = resolve_font_plan(pdf, pdf.pages[0].obj, font_res, ok_text)
            assert plan.tier == "verified-subset-extension"
            assert added is not None
            plan.encode_text(ok_text)
        # Drop the extension resources added by the successful siblings before comparing sources.
        fonts = pdf.pages[0].Resources.Font
        for key in [k for k in fonts.keys() if k.startswith("/FEXT")]:
            del fonts[key]
        assert _font_state(pdf) == before

        # Ruble: refusal names only the ruble, not Cyrillic letters or Euro.
        with pytest.raises(NativeEditRefusal) as ruble_exc:
            resolve_font_plan(pdf, pdf.pages[0].obj, font_res, f"Итого €5 {ruble}")
        err = ruble_exc.value
        assert err.code == "FONT_GLYPH_UNAVAILABLE"
        assert "no verified matching" not in err.message.lower()
        assert "U+20BD" in err.message
        assert "И" not in err.message and "€" not in err.message
        assert "precomposed" not in err.message
        assert err.details["verifiedReferenceFound"] is True
        assert err.details["referenceUnsupportedChars"] == [ruble]
        assert err.details["referenceUnsupportedCodePoints"] == ["U+20BD"]
        assert err.details["precomposedRetryHelps"] is False
        # missingChars keeps its meaning: characters the existing subset cannot encode.
        assert ruble in err.details["missingChars"] and "И" in err.details["missingChars"]

        # Decomposed acute: names U+0301 only, and suggests precomposed retry.
        decomposed = "Cafe" + acute + " €5"
        with pytest.raises(NativeEditRefusal) as acute_exc:
            resolve_font_plan(pdf, pdf.pages[0].obj, font_res, decomposed)
        err = acute_exc.value
        assert err.code == "FONT_GLYPH_UNAVAILABLE"
        assert "U+0301" in err.message
        assert "€" not in err.message
        assert "precomposed" in err.message
        assert err.details["referenceUnsupportedChars"] == [acute]
        assert err.details["precomposedRetryHelps"] is True

        # Decomposed acute together with a ruble: NFC cannot help, so do not suggest it.
        with pytest.raises(NativeEditRefusal) as both_exc:
            resolve_font_plan(pdf, pdf.pages[0].obj, font_res, "Cafe" + acute + ruble)
        assert "precomposed" not in both_exc.value.message
        assert both_exc.value.details["precomposedRetryHelps"] is False
        assert set(both_exc.value.details["referenceUnsupportedChars"]) == {acute, ruble}

        # Refusals changed nothing: no new resources, original program untouched, no auto-NFC.
        assert _font_state(pdf) == before
        assert "FEXT" not in "".join(pdf.pages[0].Resources.Font.keys())

        # Liberation Sans cannot supply the absent combining acute, so an explicit substitute refuses too.
        with pytest.raises(NativeEditRefusal) as sub_exc:
            resolve_font_plan(
                pdf, pdf.pages[0].obj, font_res, "Cafe" + acute, approved_substitution="Liberation Sans"
            )
        assert sub_exc.value.code == "FONT_GLYPH_UNAVAILABLE"
        assert acute in sub_exc.value.details["missingChars"]
        assert _font_state(pdf) == before
        assert not any(k.startswith(("/FEXT", "/FSUB")) for k in pdf.pages[0].Resources.Font.keys())

        # Substitution advice is never unconditional: offered only if an allowlisted font covers everything.
        assert "Liberation Sans" not in both_exc.value.details["substituteCandidates"]
        assert both_exc.value.details["canSubstitute"] is bool(both_exc.value.details["substituteCandidates"])
        if not both_exc.value.details["canSubstitute"]:
            assert "substitution" not in both_exc.value.message.lower()
        assert "approve an explicit font substitution" not in err.message.lower()

        # Positive explicit substitution coverage is preserved (reference also supports it).
        plan, _ = resolve_font_plan(
            pdf, pdf.pages[0].obj, font_res, "Café", approved_substitution="Liberation Sans"
        )
        assert plan.tier in ("approved-substitution", "verified-subset-extension")


def test_unmatched_font_still_reports_no_verified_match():
    face = get_bundled_font_face("Liberation Sans")
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    type0, _c2g, _w = embed_type0_truetype(pdf, face, {"A", "B"}, base_name_override="MysteryCustomFont")
    page.Resources = Dictionary(Font=Dictionary(F1=type0))
    with pytest.raises(NativeEditRefusal) as exc:
        resolve_font_plan(pdf, page.obj, "F1", "ABZ")
    assert "no verified matching" in exc.value.message
    assert "verifiedReferenceFound" not in exc.value.details
    assert exc.value.details["missingChars"] == ["Z"]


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


def test_fstype_license_codes_allowlist_and_non_bmp_cmap_and_dup_gids():
    from workpaper_engine.native_editor.fonts import _build_cmap_table

    face = get_bundled_font_face("Liberation Sans")
    sfnt_bytes, _c2g, _w = build_truetype_subset(face, {"A", "B", "C"})

    for flag, exp_status, exp_code in (
        (0x0100, "no-subsetting", "FONT_LICENSE_NO_SUBSETTING"),
        (0x0200, "bitmap-only", "FONT_LICENSE_BITMAP_ONLY"),
        (0x0004, "preview-print", "FONT_LICENSE_PREVIEW_PRINT"),
        (0x0002, "restricted", "FONT_LICENSE_RESTRICTED"),
    ):
        buf = bytearray(sfnt_bytes)
        num_t = struct.unpack_from(">H", buf, 4)[0]
        for i in range(num_t):
            tag, _, off, _length = struct.unpack_from(">4sIII", buf, 12 + 16 * i)
            if tag == b"OS/2":
                struct.pack_into(">H", buf, off + 8, flag)
                break
        f_lic = TrueTypeFace(bytes(buf))
        assert f_lic.license_status == exp_status
        with pytest.raises(NativeEditRefusal) as exc_lic:
            build_truetype_subset(f_lic, {"A", "B"})
        assert exc_lic.value.code == exp_code

    # Unknown substitution font must refuse with UNSUPPORTED_SUBSTITUTION_FONT
    with pytest.raises(NativeEditRefusal) as exc_sub:
        get_bundled_font_face("Comic Sans MS")
    assert exc_sub.value.code == "UNSUPPORTED_SUBSTITUTION_FONT"

    # Format 12 non-BMP cmap exact subtable length
    cmap_bin = _build_cmap_table({0x0041: 1, 0x1F600: 2})
    off12 = struct.unpack_from(">I", cmap_bin, 4 + 8 * 1 + 4)[0]
    fmt12_declared_len = struct.unpack_from(">I", cmap_bin, off12 + 4)[0]
    assert off12 + fmt12_declared_len == len(cmap_bin)

    # Duplicate-GID space & NBSP allocate distinct subset GIDs and distinct ToUnicode entries
    _sf2, c2g2, _w2 = build_truetype_subset(face, {"A", " ", "\u00a0"})
    assert c2g2[" "] != c2g2["\u00a0"]


def _pdftoppm_rgb(
    pdf_path: Path,
    dpi: int,
    out_prefix: Path,
    *,
    crop: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    if not shutil.which("pdftoppm"):
        pytest.skip("pdftoppm not installed")
    cmd = ["pdftoppm", "-png", "-r", str(dpi), "-singlefile"]
    if crop is not None:
        x, y, w, h = crop
        cmd.extend(["-x", str(x), "-y", str(y), "-W", str(w), "-H", str(h)])
    cmd.extend([str(pdf_path), str(out_prefix)])
    subprocess.run(cmd, capture_output=True, check=True)
    png_path = Path(f"{out_prefix}.png")
    with Image.open(png_path) as img:
        return np.asarray(img.convert("RGB"))


def _read_raw_cid_widths(type0_dict: Dictionary) -> tuple[dict[int, Decimal | int], Decimal | int]:
    cid_font = type0_dict.DescendantFonts[0]
    w_arr = cid_font.W
    raw_widths: dict[int, Decimal | int] = {}
    i = 0
    while i < len(w_arr):
        c_first = int(w_arr[i])
        nxt = w_arr[i + 1]
        if isinstance(nxt, Array):
            for offset, val in enumerate(nxt):
                raw_widths[c_first + offset] = val
            i += 2
        else:
            c_last = int(nxt)
            val = w_arr[i + 2]
            for cid in range(c_first, c_last + 1):
                raw_widths[cid] = val
            i += 3
    return raw_widths, cid_font.DW


def test_whole_font_cid_widths_single_rounding_and_measurement_consistency():
    # Single-step rational scaling avoids double rounding and matches exact 4-decimal PDF numbers.
    assert CID_WIDTH_DECIMALS == 4
    assert _scale_advance_width_1000(1251, 2048) == (610.8398, Decimal("610.8398"))
    assert _scale_advance_width_1000(1139, 2048) == (556.1523, Decimal("556.1523"))
    assert _scale_advance_width_1000(682, 2048) == (333.0078, Decimal("333.0078"))
    assert _scale_advance_width_1000(455, 2048) == (222.168, Decimal("222.168"))
    exact_float, exact_pdf = _scale_advance_width_1000(1024, 2048)
    assert exact_float == 500.0 and exact_pdf == 500 and isinstance(exact_pdf, int)
    assert _scale_advance_width_1000(1, 3000) == (0.3333, Decimal("0.3333"))
    assert _scale_advance_width_1000(500, 1000) == (500.0, 500)
    assert _pdf_width_number(500.0) == 500 and isinstance(_pdf_width_number(500.0), int)
    assert _pdf_width_number(222.168) == Decimal("222.168")

    # Test the whole Liberation Sans Regular font (every Unicode-mapped glyph + composite closure + .notdef).
    face = get_bundled_font_face("Liberation Sans")
    ucmap = face.unicode_cmap()
    all_chars = {chr(cp) for cp, gid in ucmap.items() if gid != 0 and cp <= 0x10FFFF}
    assert len(all_chars) > 500

    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    type0, char_to_gid, widths_1000 = embed_type0_truetype(pdf, face, all_chars)
    page.Resources = Dictionary(Font=Dictionary(F1=type0))
    buf = BytesIO()
    pdf.save(buf)

    max_err = Fraction(1, 2 * 10**CID_WIDTH_DECIMALS)
    with pikepdf.open(BytesIO(buf.getvalue())) as reopened:
        f1 = reopened.pages[0].Resources.Font.F1
        raw_w, raw_dw = _read_raw_cid_widths(f1)
        parsed = inspect_font_resource("F1", f1)
        sub_face = TrueTypeFace(f1.DescendantFonts[0].FontDescriptor.FontFile2.read_bytes())

        assert sub_face.num_glyphs == len(widths_1000)
        assert len(raw_w) == sub_face.num_glyphs
        for gid in range(sub_face.num_glyphs):
            adv, _lsb = sub_face.advance_and_lsb(gid)
            exp_float, exp_pdf = _scale_advance_width_1000(adv, face.upem)
            assert widths_1000[gid] == exp_float
            assert raw_w[gid] == exp_pdf
            assert str(raw_w[gid]) == str(exp_pdf)
            assert parsed.widths[gid] == widths_1000[gid]
            assert abs(Fraction(adv * 1000, face.upem) - Fraction(raw_w[gid])) <= max_err

        # /DW matches GID 0 at the same precision (no separate integer rounding).
        adv0, _ = sub_face.advance_and_lsb(0)
        exp_dw_float, exp_dw_pdf = _scale_advance_width_1000(adv0, face.upem)
        assert raw_dw == exp_dw_pdf
        assert parsed.missing_width == exp_dw_float == widths_1000[0]

        # Every mapped character keeps its exact source hmtx advanceWidth in the embedded subset.
        for ch in all_chars:
            ngid = char_to_gid[ch]
            orig_adv, _ = face.advance_and_lsb(ucmap[ord(ch)])
            sub_adv, _ = sub_face.advance_and_lsb(ngid)
            assert sub_adv == orig_adv


def test_representative_corpus_exact_saved_cid_widths():
    full_corpus = "Zürich (\u221242.15) Café €1,250.00 — £99 ±5% §12 Do not change  $8,175.00"
    vera_core = "Zürich Café €420.50 — Do not change  $8,175.00"

    for family in ("Liberation Sans", "Bitstream Vera Sans"):
        for bold, italic in ((False, False), (True, False), (False, True), (True, True)):
            face = get_bundled_font_face(family, bold=bold, italic=italic)
            ucmap = face.unicode_cmap()
            if family == "Liberation Sans":
                sample = full_corpus
                assert all(ucmap.get(ord(ch)) for ch in set(sample))
            else:
                sample = "".join(ch for ch in full_corpus if ucmap.get(ord(ch)))
                for ch in vera_core:
                    assert ch in sample

            pdf = pikepdf.Pdf.new()
            page = pdf.add_blank_page(page_size=(612, 792))
            type0, char_to_gid, widths_1000 = embed_type0_truetype(pdf, face, set(sample))
            page.Resources = Dictionary(Font=Dictionary(F1=type0))
            buf = BytesIO()
            pdf.save(buf)

            with pikepdf.open(BytesIO(buf.getvalue())) as reopened:
                f1 = reopened.pages[0].Resources.Font.F1
                raw_w, raw_dw = _read_raw_cid_widths(f1)
                parsed = inspect_font_resource("F1", f1)
                sub_face = TrueTypeFace(f1.DescendantFonts[0].FontDescriptor.FontFile2.read_bytes())

                for gid in range(sub_face.num_glyphs):
                    adv, _ = sub_face.advance_and_lsb(gid)
                    exp_float, exp_pdf = _scale_advance_width_1000(adv, face.upem)
                    assert widths_1000[gid] == exp_float
                    assert raw_w[gid] == exp_pdf
                    assert parsed.widths[gid] == exp_float

                adv0, _ = sub_face.advance_and_lsb(0)
                exp_dw_float, exp_dw_pdf = _scale_advance_width_1000(adv0, face.upem)
                assert raw_dw == exp_dw_pdf
                assert parsed.missing_width == exp_dw_float

                plan = FontResolutionPlan(
                    tier="verified-subset-extension",
                    font_resource="F1",
                    base_font=parsed.base_font,
                    is_cid=True,
                    char_to_code=char_to_gid,
                    widths_1000=widths_1000,
                    missing_width=widths_1000[0],
                    code_lengths=(2,),
                )
                saved_plan_width = 0.0
                for ch in sample:
                    saved_plan_width += (parsed.widths[char_to_gid[ch]] / 1000.0) * 14.0
                assert plan.measure_width(sample, 14.0) == saved_plan_width


def test_paragraph_preview_apply_zurich_matches_reportlab_and_poppler_across_resolutions(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    lib_reg = repo_root / "app" / "node_modules" / "pdfjs-dist" / "standard_fonts" / "LiberationSans-Regular.ttf"
    font_name = "LibRegEditWidthCase"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(lib_reg)))

    source_text = "Amount from the listed account on this date"
    untouched_text = "Do not change  $8,175.00"
    replacement_text = "Zürich (\u221242.15)"

    def _build_letter_pdf(first_line: str) -> bytes:
        buf = BytesIO()
        c = canvas.Canvas(buf, pagesize=(612, 792))
        c.setFont(font_name, 14)
        c.drawString(72, 700, first_line)
        c.drawString(72, 400, untouched_text)
        c.showPage()
        c.save()
        return buf.getvalue()

    source_path = tmp_path / "source.pdf"
    reference_path = tmp_path / "reference.pdf"
    edited_path = tmp_path / "edited.pdf"
    source_path.write_bytes(_build_letter_pdf(source_text))
    reference_path.write_bytes(_build_letter_pdf(replacement_text))

    inspected = native_edit_inspect({
        "path": str(source_path),
        "pageIndex": 0,
        "includePageImage": False,
    })
    src_sha = inspected["sha256"]
    target_para = next(
        p for p in inspected["page"]["paragraphs"] if source_text in p["text"]
    )
    op = {
        "kind": "replace_paragraph",
        "paragraphId": target_para["id"],
        "text": replacement_text,
    }

    preview = native_edit_preview({
        "path": str(source_path),
        "expectedSha256": src_sha,
        "pageIndex": 0,
        "operation": op,
    })
    assert preview["results"][0]["afterText"] == replacement_text
    assert any(
        fp["tier"] == "verified-subset-extension"
        for fp in preview["results"][0]["fontPlans"].values()
    )

    applied = native_edit_apply({
        "path": str(source_path),
        "output": str(edited_path),
        "expectedSha256": src_sha,
        "previewId": preview["previewId"],
        "expectedEditedSha256": preview["editedSha256"],
        "pageIndex": 0,
        "operation": op,
    })
    assert applied["results"][0]["afterText"] == replacement_text
    edited_bytes = edited_path.read_bytes()

    # Verify exact saved CID /W and /DW widths for the embedded extension font (ASCII and non-ASCII).
    ref_face = TrueTypeFace(lib_reg.read_bytes())
    ref_ucmap = ref_face.unicode_cmap()
    with pikepdf.open(BytesIO(edited_bytes)) as pdf:
        model = inspect_page(pdf, 0)
        assert any(untouched_text in p.text for p in model.paragraphs)
        page_fonts = pdf.pages[0].Resources.Font
        ext_keys = [str(k) for k in page_fonts.keys() if str(k).startswith("/FEXT")]
        assert len(ext_keys) == 1
        ext_font = page_fonts[Name(ext_keys[0])]
        raw_w, raw_dw = _read_raw_cid_widths(ext_font)
        parsed = inspect_font_resource(ext_keys[0].lstrip("/"), ext_font)
        sub_face = TrueTypeFace(ext_font.DescendantFonts[0].FontDescriptor.FontFile2.read_bytes())

        for gid in range(sub_face.num_glyphs):
            adv, _ = sub_face.advance_and_lsb(gid)
            exp_float, exp_pdf = _scale_advance_width_1000(adv, ref_face.upem)
            assert raw_w[gid] == exp_pdf
            assert parsed.widths[gid] == exp_float

        adv0, _ = sub_face.advance_and_lsb(0)
        exp_dw_float, exp_dw_pdf = _scale_advance_width_1000(adv0, ref_face.upem)
        assert raw_dw == exp_dw_pdf
        assert parsed.missing_width == exp_dw_float

        char_to_cid = {ch: cid for cid, ch in parsed.unicode_map.items()}
        for ch in set(replacement_text):
            cid = char_to_cid[ch]
            orig_adv, _ = ref_face.advance_and_lsb(ref_ucmap[ord(ch)])
            exp_float, exp_pdf = _scale_advance_width_1000(orig_adv, ref_face.upem)
            assert raw_w[cid] == exp_pdf
            assert parsed.widths[cid] == exp_float

    # Independent Reader 1: PDFium text extraction + exact pixel match vs ReportLab reference and untouched figure.
    doc_edit = pdfium.PdfDocument(edited_bytes)
    doc_ref = pdfium.PdfDocument(reference_path.read_bytes())
    doc_src = pdfium.PdfDocument(source_path.read_bytes())
    try:
        tp = doc_edit[0].get_textpage()
        pdfium_text = tp.get_text_range()
        tp.close()
        assert replacement_text in pdfium_text
        assert "Do not change" in pdfium_text
        assert "$8,175.00" in pdfium_text
        assert source_text not in pdfium_text

        edit_img = np.asarray(doc_edit[0].render(scale=2.0).to_pil().convert("RGB"))
        ref_img = np.asarray(doc_ref[0].render(scale=2.0).to_pil().convert("RGB"))
        src_img = np.asarray(doc_src[0].render(scale=2.0).to_pil().convert("RGB"))
        assert np.array_equal(edit_img, ref_img)
        # Untouched line at y=400 pt sits at ~49% from top; bottom two-thirds fully encloses it.
        untouched_top = edit_img.shape[0] // 3
        assert np.array_equal(edit_img[untouched_top:], src_img[untouched_top:])
    finally:
        doc_edit.close()
        doc_ref.close()
        doc_src.close()

    # Independent Reader 2: Poppler pdftotext extraction (no text normalization).
    poppler_text = _pdftotext(edited_bytes, tmp_path)
    assert replacement_text in poppler_text
    assert "Do not change" in poppler_text
    assert "$8,175.00" in poppler_text
    assert source_text not in poppler_text

    # Independent Reader 2: Poppler pdftoppm exact pixel match vs ReportLab reference at 72, 144, 288, 600, 1200 dpi.
    for dpi in (72, 144, 288):
        edit_arr = _pdftoppm_rgb(edited_path, dpi, tmp_path / f"edit_{dpi}")
        ref_arr = _pdftoppm_rgb(reference_path, dpi, tmp_path / f"ref_{dpi}")
        assert np.array_equal(edit_arr, ref_arr), f"Poppler pixel diff at {dpi} dpi"
        if dpi == 144:
            src_arr = _pdftoppm_rgb(source_path, dpi, tmp_path / f"src_{dpi}")
            untouched_top = edit_arr.shape[0] // 3
            assert np.array_equal(edit_arr[untouched_top:], src_arr[untouched_top:]), "Unrelated figure changed at 144 dpi"

    for dpi in (600, 1200):
        # Crop covers [36 pt, 324 pt] horizontally and [662.4 pt, 734.4 pt] vertically around (72, 700).
        crop = (int(0.5 * dpi), int(0.8 * dpi), int(4.0 * dpi), int(1.0 * dpi))
        edit_arr = _pdftoppm_rgb(edited_path, dpi, tmp_path / f"edit_{dpi}", crop=crop)
        ref_arr = _pdftoppm_rgb(reference_path, dpi, tmp_path / f"ref_{dpi}", crop=crop)
        assert np.array_equal(edit_arr, ref_arr), f"Poppler pixel diff at {dpi} dpi"

