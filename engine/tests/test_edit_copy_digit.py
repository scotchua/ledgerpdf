"""Original-font final-digit replacement: structure, proofs, refusals and restore.

Fixtures reproduce an ordinary Writer-style page (one content stream, a neutral
full-page clip, separate q/rg/BT/Td/Tf/TJ/ET/Q blocks) with the freely bundled
LiberationSans fonts. No file from any client or source document is used.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Array, Name, String
from PIL import Image, ImageChops
import reportlab
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import edit_copy, edit_copy_digit, edit_copy_glyphs
from workpaper_engine.edit_copy import (
    edit_copy_apply, edit_copy_preview, edit_copy_targets, read_edit_provenance,
)
from workpaper_engine.edit_copy_restore import restore_edit_copy

FONTS = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
REGULAR, BOLD = FONTS / "LiberationSans-Regular.ttf", FONTS / "LiberationSans-Bold.ttf"
CLIP = "0 0.028 595.219 841.833 re W* n"
BASE_TEXT = "ENTRY 0123456789 HEADING"


def _need_fonts() -> None:
    if not REGULAR.exists() or not BOLD.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerDigitRegular", str(REGULAR)))
    pdfmetrics.registerFont(TTFont("LedgerDigitBold", str(BOLD)))


def _codes(font) -> dict[str, int]:
    mapping = edit_copy._simple_to_unicode(font.ToUnicode.read_bytes().decode("latin-1"))
    return {char: code for code, char in mapping.items()}


def _hex(codes: dict[str, int], text: str) -> str:
    return "<" + "".join(f"{codes[char]:02x}" for char in text) + ">"


def _read_labels(font) -> dict[int, str]:
    return edit_copy._simple_to_unicode(font.ToUnicode.read_bytes().decode("latin-1"))


def _write_labels(font, mapping: dict[int, str]) -> None:
    """Replace the font's /ToUnicode with a standalone bfchar map whose count matches its entries."""
    lines = [f"<{code:02x}> <{ord(char):04x}>" for code, char in sorted(mapping.items())]
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "1 begincodespacerange <00> <ff> endcodespacerange\n"
            f"{len(lines)} beginbfchar\n" + "\n".join(lines) + "\nendbfchar\nendcmap\n")
    font.ToUnicode.write(cmap.encode("ascii"))


def _without_nine(pdf, font, codes) -> None:
    """The synthetic fixture's map genuinely lacks the nine entry (ReportLab preloads all ASCII)."""
    _write_labels(font, {code: char for code, char in _read_labels(font).items() if char != "9"})
    assert "9" not in _read_labels(font).values()


def _swap_labels(first: str, second: str):
    """A /ToUnicode that names each of two digits' codes with the other's digit."""
    def mutate(pdf, font, codes) -> None:
        swapped = {code: second if char == first else first if char == second else char
                   for code, char in _read_labels(font).items()}
        _write_labels(font, swapped)
    return mutate


def _drop_final_restore(pdf, font, codes) -> None:
    page = pdf.pages[0].obj
    page.Contents = pdf.make_stream(page.Contents.read_bytes().rstrip()[:-1])


def _add_extra_restore(pdf, font, codes) -> None:
    page = pdf.pages[0].obj
    page.Contents = pdf.make_stream(page.Contents.read_bytes() + b"Q\n")


def _block(font: str, size, x, y, body: str, *, inside: str = "", position: str | None = None,
           show: str = "TJ") -> str:
    place = position if position is not None else f"{x} {y} Td"
    return f"q\n0 0 0 rg\nBT\n{place}\n/{font} {size} Tf\n{inside}{body} {show}\nET\nQ\n"


def _writer_like(path: Path, *, entry="ENTRY1", base_text=BASE_TEXT, clip=CLIP, prelude="",
                 extra=None, mutate=None, entry_x=56.8, entry_y=738.311, show="TJ", **block) -> None:
    """A page shaped like Writer's untagged export; only the entry's final code varies."""
    _need_fonts()
    base = path.with_name(path.stem + "-base.pdf")
    canvas = Canvas(str(base), pagesize=(595.247, 841.861), invariant=1)
    canvas.setFont("LedgerDigitRegular", 12)
    canvas.drawString(40, 700, base_text)
    canvas.setFont("LedgerDigitBold", 16)
    canvas.drawString(40, 650, "HEADING1")
    canvas.showPage()
    canvas.setFont("LedgerDigitRegular", 12)
    canvas.drawString(40, 700, "Untouched control 0123")
    canvas.save()
    with pikepdf.open(base) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        bold = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans-Bold"))
        rc, bc = _codes(fonts[regular]), _codes(fonts[bold])
        r, b = regular.lstrip("/"), bold.lstrip("/")
        if show == "Tj":
            body = _hex(rc, entry)
        else:
            body = (f"[{_hex(rc, entry[:2])} 1 {_hex(rc, entry[2])} -2 {_hex(rc, entry[3])} "
                    f"1 {_hex(rc, entry[4:])}]")
        content = f"0.1 w\nq\n{clip}\n{prelude}"
        content += _block(b, 16.1, 56.8, 770.0, f"[{_hex(bc, 'HEADING1')}]")
        content += _block(r, 12, entry_x, entry_y, body, show=show, **block)
        content += _block(r, 12, 300, 738.311, f"[{_hex(rc, '  ')}]")
        if extra is not None:
            content += extra(r, b, rc, bc)
        content += "Q\n"
        pdf.pages[0].obj.Contents = pdf.make_stream(content.encode("ascii"))
        if mutate is not None:
            mutate(pdf, fonts[regular], rc)
        pdf.save(path)


def _digit_targets(listing: dict) -> list[dict]:
    return [t for t in listing["targets"] if t.get("originalFontDigit")]


def _list(path: Path, **extra) -> dict:
    return edit_copy_targets({"path": str(path), "pageIndex": 0, **extra})


def _spec(path: Path, listing: dict, target: dict, replacement: str = "ENTRY2") -> dict:
    return {"path": str(path), "pageIndex": 0, "expectedSha256": listing["sha256"],
            "targetId": target["id"], "replacement": replacement}


def _render(path: Path, index: int) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        return document[index].render(scale=2).to_pil().convert("RGB")


def _poppler(path: Path, page: int, stem: Path) -> Image.Image:
    subprocess.run(["pdftoppm", "-r", "100", "-f", str(page), "-l", str(page), "-png", "-singlefile",
                    str(path), str(stem)], check=True, capture_output=True)
    return Image.open(str(stem) + ".png").convert("RGB")


def _instructions(path: Path) -> list[bytes]:
    with pikepdf.open(path) as pdf:
        return [pikepdf.unparse_content_stream([i]) for i in pikepdf.parse_content_stream(pdf.pages[0])]


def _last_string(path: Path, index: int) -> bytes:
    with pikepdf.open(path) as pdf:
        instruction = list(pikepdf.parse_content_stream(pdf.pages[0]))[index]
        operand = instruction.operands[0]
        return bytes(operand[len(operand) - 1] if isinstance(operand, Array) else operand)


def _font_digests(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        return sorted(sha256(font.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                      for font in pdf.pages[0].obj.Resources.Font.values()
                      if Name("/FontDescriptor") in font)


def test_final_digit_is_listed_ordinarily_and_changes_exactly_one_code(tmp_path):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    _writer_like(source)
    _writer_like(reference, entry="ENTRY2")
    original = source.read_bytes()

    listing = _list(source)
    targets = _digit_targets(listing)
    assert [t["text"] for t in targets] == ["ENTRY1"] and listing["targets"][-1] is targets[0]
    target = targets[0]
    assert target["replaceOnly"] is True and target["originalFont"].endswith("+LiberationSans")
    assert "2" in target["replacementDigits"] and "1" not in target["replacementDigits"]
    for forbidden in ("fontStrategy", "sourceFont", "replacementFont"):
        assert forbidden not in target
    # Opt-in listing keeps its own single-substitution workflow and never lists this option.
    opt_in = _list(source, fontStrategy="substitute-vera")
    assert _digit_targets(opt_in) == []
    assert target["id"] not in {t["id"] for t in opt_in["targets"]}
    again = _list(source)
    assert [t["id"] for t in again["targets"]] == [t["id"] for t in listing["targets"]]

    spec = _spec(source, listing, target)
    preview = edit_copy_preview(spec)
    assert preview["before"] == "ENTRY1" and preview["after"] == "ENTRY2"
    assert preview["originalFontDigit"] is True and "fontStrategy" not in preview
    assert preview["beforeImage"] != preview["afterImage"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".pdf" and "-base" not in p.name) == [
        "reference.pdf", "source.pdf"]

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"]
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # Exactly one drawing instruction differs, and in only its final string byte.
    before_ops, after_ops = _instructions(source), _instructions(output)
    changed = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(changed) == 1
    old, new = _last_string(source, changed[0]), _last_string(output, changed[0])
    assert len(old) == len(new) >= 2 and old[:-1] == new[:-1] and old[-1] != new[-1]
    assert _font_digests(output) == _font_digests(source)

    # It is the same page as a document that was written with ENTRY2, pixel for pixel.
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    assert ImageChops.difference(_render(output, 1), _render(source, 1)).getbbox() is None
    assert ImageChops.difference(_render(output, 0), _render(source, 0)).getbbox() is not None
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler(output, 1, tmp_path / "po"),
                                     _poppler(reference, 1, tmp_path / "pr")).getbbox() is None

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "ENTRY1" and record["after"] == "ENTRY2"
        assert record["targetId"] == target["id"] and record["parentSha256"] == listing["sha256"]
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]

    # The edited copy offers the new run on the same terms.
    assert [t["text"] for t in _digit_targets(_list(output))] == ["ENTRY2"]


def test_tj_operator_is_supported(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "edited.pdf"
    _writer_like(source, show="Tj")
    listing = _list(source)
    target = _digit_targets(listing)[0]
    spec = _spec(source, listing, target, "ENTRY3")
    preview = edit_copy_preview(spec)
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert [t["text"] for t in _digit_targets(_list(output))] == ["ENTRY3"]


def test_requests_that_are_not_one_final_digit_are_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _writer_like(source, mutate=_without_nine)  # the font's map has no digit nine
    listing = _list(source)
    target = _digit_targets(listing)[0]
    assert "9" not in target["replacementDigits"]
    spec = _spec(source, listing, target)
    edit_copy_preview(spec)
    for wrong, message in (("ENTRY1", "changes the selected text"), ("ENTRY9", "already encodes"),
                           ("ENTRYX", "final digit"), ("ENTRX2", "final digit"), ("ENTRY22", "final digit"),
                           ("ENTR1", "final digit"), ("ENTRY", "final digit")):
        with pytest.raises(ValueError, match=message):
            edit_copy_preview({**spec, "replacement": wrong})
    with pytest.raises(ValueError, match="Remove"):
        edit_copy_preview({k: v for k, v in {**spec, "operation": "remove"}.items() if k != "replacement"})
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**spec, "fontStrategy": "substitute-vera"})
    with pytest.raises(ValueError, match="Open this source revision"):
        edit_copy_preview({k: v for k, v in spec.items() if k != "expectedSha256"})
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview({**spec, "expectedSha256": "0" * 64})
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**spec, "targetId": "0" * 32})


def test_preview_token_binds_target_replacement_and_output_is_never_clobbered(tmp_path, monkeypatch):
    source, other = tmp_path / "source.pdf", tmp_path / "other.pdf"
    _writer_like(source, extra=lambda r, b, rc, bc: _block(r, 12, 56.8, 600.0, f"[{_hex(rc, 'ENTRY1')}]"))
    listing = _list(source)
    first, second = sorted(_digit_targets(listing), key=lambda t: t["rect"][1])
    assert first["id"] != second["id"] and first["text"] == second["text"] == "ENTRY1"
    spec = _spec(source, listing, first)
    preview = edit_copy_preview(spec)
    other_preview = edit_copy_preview(_spec(source, listing, second))
    assert other_preview["previewId"] != preview["previewId"]
    for wrong in ({"targetId": second["id"]}, {"replacement": "ENTRY3"}):
        with pytest.raises(ValueError, match="preview changed"):
            edit_copy_apply({**spec, **wrong, "previewId": preview["previewId"],
                             "output": str(tmp_path / "wrong.pdf")})
    assert not (tmp_path / "wrong.pdf").exists()
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(source)})
    other.write_bytes(b"keep me")
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(other)})
    assert other.read_bytes() == b"keep me"

    def changed(*_):
        raise ValueError("The source changed while applying. Preview again.")

    monkeypatch.setattr(edit_copy, "require_current_snapshot", changed)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(tmp_path / "late.pdf")})
    monkeypatch.undo()
    assert not (tmp_path / "late.pdf").exists()

    # Editing the upper entry leaves the other identical text exactly where it was.
    output = tmp_path / "edited.pdf"
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    before = edit_copy_digit._snapshot(source.read_bytes(), 0)
    after = edit_copy_digit._snapshot(output.read_bytes(), 0)
    assert [o["text"] for o in after].count("ENTRY2") == 1 and [o["text"] for o in after].count("ENTRY1") == 1
    differing = [i for i, (a, b) in enumerate(zip(before, after)) if a["text"] != b["text"]]
    assert len(differing) == 1
    assert before[differing[0]]["rect"][1] == pytest.approx(first["rect"][1], abs=1e-4)

    # A source that changes after listing is refused.
    _writer_like(source, entry="ENTRY3")
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview(spec)


def test_exact_duplicate_at_the_same_place_offers_neither(tmp_path):
    source = tmp_path / "source.pdf"
    _writer_like(source, extra=lambda r, b, rc, bc: _block(
        r, 12, 56.8, 738.311, f"[{_hex(rc, 'EN')} 1 {_hex(rc, 'T')} -2 {_hex(rc, 'R')} 1 {_hex(rc, 'Y1')}]"))
    assert _digit_targets(_list(source)) == []


@pytest.mark.parametrize("name, options", [
    ("arbitrary-clip", {"clip": "0 0 300 800 re W* n"}),
    ("clip-not-covering-page", {"clip": "10 10 500 700 re W* n"}),
    # An older subpath in the same pending path can punch a hole in the clip.
    ("compound-clip-even-odd", {"clip": "5 5 20 20 re 0 0.028 595.219 841.833 re W* n"}),
    ("compound-clip-nonzero", {"clip": "0 0 10 10 re 0 0.028 595.219 841.833 re W n"}),
    ("compound-clip-open-subpath", {"clip": "100 100 m 200 100 l 0 0.028 595.219 841.833 re W n"}),
    ("unbalanced-save", {"mutate": _drop_final_restore}),
    ("unbalanced-restore", {"mutate": _add_extra_restore}),
    ("ink-near-clip-edge", {"entry_y": 830}),
    ("transform", {"prelude": "1 0 0 1 0 0 cm\n"}),
    ("character-spacing", {"inside": "0.5 Tc\n"}),
    ("horizontal-scaling", {"inside": "90 Tz\n"}),
    ("render-mode", {"inside": "7 Tr\n"}),
    ("text-matrix", {"position": "1 0 0 1 56.8 738.311 Tm"}),
    ("graphics-state", {"prelude": "/GS0 gs\n"}),
    ("marked-content", {"prelude": "/Span BMC\n"}),
    ("cover-later", {"extra": lambda r, b, rc, bc: "q\n1 g\n40 730 200 30 re f\nQ\n"}),
])
def test_unsupported_layout_state_and_clips_offer_no_digit(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _writer_like(source, **options)
    assert _digit_targets(_list(source)) == [], name
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({"path": str(source), "pageIndex": 0, "expectedSha256": _list(source)["sha256"],
                           "targetId": "0" * 32, "replacement": "ENTRY2"})


def test_neutral_clip_and_no_clip_both_qualify(tmp_path):
    for name, clip in (("none", ""), ("rounded", "0 0.028 595.219 841.833 re W* n"),
                       ("exact", "0 0 595.247 841.861 re W n")):
        source = tmp_path / f"{name}.pdf"
        _writer_like(source, clip=clip)
        assert [t["text"] for t in _digit_targets(_list(source))] == ["ENTRY1"], name


def _space_labeled_glyph(pdf, font, codes) -> None:
    """The regular font's real capital I outline is labeled as a space in its /ToUnicode."""
    _write_labels(font, {**_read_labels(font), codes["I"]: " "})
    assert _read_labels(font)[codes["I"]] == " "


def _white_overprint(x: float):
    """A later white I (labeled a space) drawn with the page's one regular font."""
    return lambda r, b, rc, bc: _block(r, 12, x, 738.311, f"[{_hex(rc, 'I')}]", inside="1 g\n")


def test_later_glyph_labeled_space_over_the_digit_is_not_treated_as_blank(tmp_path):
    # The final digit of ENTRY1 starts near x = 56.8 + 3389 * 12 / 1000 (LiberationSans widths of ENTRY).
    over, apart = tmp_path / "over.pdf", tmp_path / "apart.pdf"
    _writer_like(over, mutate=_space_labeled_glyph, extra=_white_overprint(99.0))
    _writer_like(apart, mutate=_space_labeled_glyph, extra=_white_overprint(200.0))
    # Exactly two embedded (FontFile2) fonts: one regular and one bold LiberationSans subset, no third alias.
    # ReportLab's built-in unembedded Helvetica is also in the font dictionary, so it is not counted.
    for path in (over, apart):
        with pikepdf.open(path) as pdf:
            fonts = pdf.pages[0].obj.Resources.Font.values()
            names = [str(font.BaseFont) for font in fonts
                     if Name("/FontDescriptor") in font and Name("/FontFile2") in font.FontDescriptor]
        assert len(names) == 2, path.name
        assert sum(name.endswith("+LiberationSans") for name in names) == 1, path.name
        assert sum(name.endswith("+LiberationSans-Bold") for name in names) == 1, path.name
    # The overprint is a physical glyph: it visibly changes the page where it sits over the digit.
    assert ImageChops.difference(_render(over, 0), _render(apart, 0)).getbbox() is not None
    # The row it obscures offers nothing; the same page with the glyph clear of the digit still does.
    assert _digit_targets(_list(over)) == []
    assert [t["text"] for t in _digit_targets(_list(apart))] == ["ENTRY1"]


def test_only_later_objects_touching_the_digit_disqualify_it():
    box = (100.0, 738.0, 106.0, 747.0)
    assert edit_copy_digit._may_cover(None, box)
    assert edit_copy_digit._may_cover((float("nan"), 0.0, 1.0, 1.0), box)
    assert edit_copy_digit._may_cover((99.0, 739.0, 103.0, 745.0), box)
    assert not edit_copy_digit._may_cover((300.0, 738.0, 310.0, 747.0), box)
    # An empty report on the digit is not proof of nothing drawn; one clear of it is ignored.
    assert edit_copy_digit._may_cover((102.0, 740.0, 102.0, 740.0), box)
    assert not edit_copy_digit._may_cover((300.0, 740.0, 300.0, 740.0), box)


def test_original_digit_that_paints_no_ink_is_refused(tmp_path):
    # White text on the white page: listed by structure, but its old digit leaves no ink.
    source = tmp_path / "white.pdf"
    _writer_like(source, inside="1 g\n")
    listing = _list(source)
    targets = _digit_targets(listing)
    assert len(targets) == 1
    with pytest.raises(ValueError, match="no visible ink"):
        edit_copy_preview(_spec(source, listing, targets[0]))


def test_a_mislabeled_glyph_is_not_offered_even_when_its_text_extracts_correctly(tmp_path):
    # The code that draws a two is labeled three, and the code that draws a three is labeled two.
    swapped = tmp_path / "swapped.pdf"
    _writer_like(swapped, mutate=_swap_labels("2", "3"))
    targets = _digit_targets(_list(swapped))
    assert len(targets) == 1
    choices = set(targets[0]["replacementDigits"])
    assert "4" in choices and not {"2", "3"} & choices
    with pytest.raises(ValueError, match="already encodes"):
        edit_copy_preview(_spec(swapped, _list(swapped), targets[0], "ENTRY3"))

    # A visibly drawn two whose label says three: the page text reads ENTRY3 but no digit is offered.
    drawn_two = tmp_path / "drawn-two.pdf"
    _writer_like(drawn_two, entry="ENTRY2", mutate=_swap_labels("2", "3"))
    with pdfium.PdfDocument(drawn_two) as document:
        textpage = document[0].get_textpage()
        try:
            assert "ENTRY3" in textpage.get_text_range()
        finally:
            textpage.close()
    assert _digit_targets(_list(drawn_two)) == []

    # The same page with honest labels is offered.
    honest = tmp_path / "honest.pdf"
    _writer_like(honest, entry="ENTRY2")
    assert [t["text"] for t in _digit_targets(_list(honest))] == ["ENTRY2"]


def test_reference_fonts_fail_closed_and_only_full_regular_liberation_sans_counts(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _writer_like(source)
    assert len(_digit_targets(_list(source))) == 1
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    for name, paths in (("none", []), ("missing", [tmp_path / "absent.ttf"]), ("bold", [BOLD]),
                        ("other-family", [vera])):
        monkeypatch.setattr(edit_copy_glyphs, "reference_paths", lambda paths=paths: paths)
        assert edit_copy_glyphs.references() == [], name
        assert _digit_targets(_list(source)) == [], name
    monkeypatch.setattr(edit_copy_glyphs, "reference_paths", lambda: [REGULAR])
    assert len(edit_copy_glyphs.references()) == 1
    assert len(_digit_targets(_list(source))) == 1


def test_glyph_comparison_ignores_only_zero_padding():
    _need_fonts()
    reference = edit_copy_glyphs._load_reference(REGULAR)
    assert reference is not None and sorted(reference.digits) == list("0123456789")
    outline = reference.digits["1"][0]
    assert edit_copy_glyphs._outline(outline + b"\0\0\0") == outline
    assert edit_copy_glyphs._outline(outline + b"\0\0\0\0") is None
    assert edit_copy_glyphs._outline(outline + b"\0\1") is None
    assert edit_copy_glyphs._outline(outline[:-1]) is None


def test_contents_array_and_encoding_override_offer_no_digit(tmp_path):
    def split(pdf, font, codes):
        page = pdf.pages[0].obj
        page.Contents = Array([pdf.make_stream(page.Contents.read_bytes()), pdf.make_stream(b"\n")])

    def encoded(pdf, font, codes):
        font.Encoding = Name("/WinAnsiEncoding")

    for name, mutate in (("array", split), ("encoding", encoded)):
        source = tmp_path / f"{name}.pdf"
        _writer_like(source, mutate=mutate)
        assert _digit_targets(_list(source)) == [], name


def test_unequal_or_ambiguous_digit_codes_are_not_offered(tmp_path):
    def unequal(pdf, font, codes):
        first = int(font.FirstChar)
        font.Widths[codes["2"] - first] = 600

    def ambiguous(pdf, font, codes):
        mapping = {code: char for char, code in codes.items()}
        _write_labels(font, {**mapping, 0xfe: "3"})

    for name, mutate, missing in (("unequal", unequal, "2"), ("ambiguous", ambiguous, "3")):
        source = tmp_path / f"{name}.pdf"
        _writer_like(source, mutate=mutate)
        targets = _digit_targets(_list(source))
        assert len(targets) == 1 and missing not in targets[0]["replacementDigits"], name
        assert "4" in targets[0]["replacementDigits"]
        listing = _list(source)
        with pytest.raises(ValueError, match="already encodes"):
            edit_copy_preview(_spec(source, listing, targets[0], f"ENTRY{missing}"))


def test_no_digit_offered_when_final_character_is_not_an_encoded_digit(tmp_path):
    source = tmp_path / "source.pdf"
    _writer_like(source, entry="ENTRYZ", base_text="ENTRYZ 0123456789")
    assert _digit_targets(_list(source)) == []


def test_content_stream_work_is_bounded_before_parsing(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _writer_like(source)
    assert len(_digit_targets(_list(source))) == 1
    monkeypatch.setattr(edit_copy_digit, "MAX_CONTENT_BYTES", 64)
    assert _digit_targets(_list(source)) == []
    monkeypatch.undo()
    monkeypatch.setattr(edit_copy_digit, "MAX_CONTENT_OPERATIONS", 5)
    assert _digit_targets(_list(source)) == []
    monkeypatch.undo()
    monkeypatch.setattr(edit_copy_digit, "MAX_PAGE_OBJECTS", 2)
    assert _digit_targets(_list(source)) == []


def test_digit_choices_require_one_code_and_exactly_equal_widths():
    info = {"first": 1, "last": 4, "widths": [556.0, 556.0, 556.0, 600.0],
            "codes": {1: "1", 2: "2", 3: "3", 4: "4"},
            "by_char": {"1": [1], "2": [2], "3": [3], "4": [4]}}
    assert edit_copy_digit._digit_choices(info, 1) == ("1", {"2": 2, "3": 3})
    # Only codes proven to draw their labeled digit may be the old or a new digit.
    assert edit_copy_digit._digit_choices({**info, "verified": frozenset({1, 2})}, 1) == ("1", {"2": 2})
    assert edit_copy_digit._digit_choices({**info, "verified": frozenset({2, 3})}, 1) is None
    assert edit_copy_digit._digit_choices(info, 4) is None or edit_copy_digit._digit_choices(info, 4)[1] == {}
    assert edit_copy_digit._digit_choices({**info, "by_char": {**info["by_char"], "1": [1, 9]}}, 1) is None
    assert edit_copy_digit._digit_choices({**info, "codes": {**info["codes"], 1: "A"}}, 1) is None
    twice = {**info, "by_char": {**info["by_char"], "2": [2, 3]}}
    assert edit_copy_digit._digit_choices(twice, 1) == ("1", {"3": 3})
