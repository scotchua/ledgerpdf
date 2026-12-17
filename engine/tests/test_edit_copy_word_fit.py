"""Fit-qualified width change of the final word: positive Writer fixture, evidence gates and refusals.

The fixture reproduces a 16-point untagged Writer export with the freely bundled LiberationSans
font: two identical lines, each a regular run "Invoice rate" (one TJ whose default prefix adjustment
of 2 follows the "I", as in Writer's own export) starting at x=56.8, and on the same baseline a
separately positioned bold "Approved" starting at x=244. The lower baseline is 682.2 pt. A third
regular line, "Paid draft note", embeds the letters d, i and f. "Invoice date" widens the lower word
(r 333 to d 556) and "Invoice rift" narrows it. No file from any client or source document is used.

Writer writes each /Widths entry as the integer hmtx advance in 1/1000 em (e is 556, r is 333),
while ReportLab writes the unrounded value (e is 556.1523, r is 332.9883) and PDFium keeps only the
integer part, so the fixture rewrites every /Widths entry to Writer's integer. The embedded
outlines and advances are untouched, so every glyph is still backed by the real LiberationSans
program and the page's drawn positions follow the same integer advances the model reads.

Every call below goes through the normal sidecar entry points (targets, preview, apply, restore).
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Name, String
from PIL import Image, ImageChops
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import edit_copy, edit_copy_digit, edit_copy_glyphs, edit_copy_word
from workpaper_engine.edit_copy import (
    edit_copy_apply, edit_copy_preview, edit_copy_targets, read_edit_provenance,
)
from workpaper_engine.edit_copy_restore import restore_edit_copy

FONTS = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
REGULAR, BOLD = FONTS / "LiberationSans-Regular.ttf", FONTS / "LiberationSans-Bold.ttf"
CLIP = "0 0.028 595.219 841.833 re W* n"
UPPER_Y, LOWER_Y, NOTE_Y = 718.2, 682.2, 646.0
NEIGHBOR_X = 244.0
BASE_TEXT = "Invoice rate Paid draft note"
SCALE = 2


def _need_fonts() -> None:
    if not REGULAR.exists() or not BOLD.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerFitRegular", str(REGULAR)))
    pdfmetrics.registerFont(TTFont("LedgerFitBold", str(BOLD)))


def _read_labels(font) -> dict[int, str]:
    return edit_copy._simple_to_unicode(font.ToUnicode.read_bytes().decode("latin-1"))


def _codes(font) -> dict[str, int]:
    return {char: code for code, char in _read_labels(font).items()}


def _write_labels(font, mapping: dict[int, str]) -> None:
    lines = [f"<{code:02x}> <{ord(char):04x}>" for code, char in sorted(mapping.items())]
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "1 begincodespacerange <00> <ff> endcodespacerange\n"
            f"{len(lines)} beginbfchar\n" + "\n".join(lines) + "\nendbfchar\nendcmap\n")
    font.ToUnicode.write(cmap.encode("ascii"))


def _swap_labels(first: str, second: str):
    """A /ToUnicode that names each of two letters' codes with the other's letter."""
    def mutate(pdf, font, codes) -> None:
        swapped = {code: second if char == first else first if char == second else char
                   for code, char in _read_labels(font).items()}
        _write_labels(font, swapped)
    return mutate


def _hex(codes: dict[str, int], text: str) -> str:
    return "<" + "".join(f"{codes[char]:02x}" for char in text) + ">"


PREFIX_ADJUSTMENT = 2


def _writer_widths(font) -> None:
    """Rewrite /Widths as Writer does: each advance rounded to an integer, in place."""
    widths = font.Widths
    for position in range(len(widths)):
        widths[position] = int(round(float(widths[position])))


def _line(codes: dict[str, int], text: str, word_gap: int | None, tail_gap: int | None = None) -> str:
    """Writer's line: the default prefix adjustment right after the "I", optionally one inside the word
    and optionally one after the last string. The word may have any length of at least one letter."""
    assert text.startswith("Invoice ") and len(text) > 8
    trailing = "" if tail_gap is None else f" {tail_gap}"
    if word_gap is None:
        return f"[{_hex(codes, 'I')} {PREFIX_ADJUSTMENT} {_hex(codes, text[1:])}{trailing}]"
    return (f"[{_hex(codes, 'I')} {PREFIX_ADJUSTMENT} {_hex(codes, text[1:9])} {word_gap} "
            f"{_hex(codes, text[9:])}{trailing}]")


def _block(font: str, size, x, y, body: str, inside: str = "") -> str:
    return f"q\n0 0 0 rg\nBT\n{x} {y} Td\n/{font} {size} Tf\n{inside}{body} TJ\nET\nQ\n"


def _fit_page(path: Path, *, upper="Invoice rate", lower="Invoice rate", neighbor=True,
              neighbor_x=NEIGHBOR_X, word_gap=None, clip=CLIP, prelude="", extra=None, mutate=None,
              inside="", tail_gap=None, base_text=BASE_TEXT, note="Paid draft note") -> None:
    _need_fonts()
    base = path.with_name(path.stem + "-base.pdf")
    canvas = Canvas(str(base), pagesize=(595.247, 841.861), invariant=1)
    # Embed only the characters used. ReportLab pre-embeds printable ASCII by default and caches the
    # TTFont objects across tests, so the per-document state is chosen here, before any drawing.
    for face in ("LedgerFitRegular", "LedgerFitBold"):
        pdfmetrics.getFont(face)._assignState(canvas._doc, asciiReadable=False)
    canvas.setFont("LedgerFitRegular", 16)
    canvas.drawString(40, 700, base_text)
    canvas.setFont("LedgerFitBold", 16)
    canvas.drawString(40, 650, "Approved")
    canvas.showPage()
    canvas.setFont("LedgerFitRegular", 12)
    canvas.drawString(40, 700, "Untouched control note")
    canvas.save()
    with pikepdf.open(base) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        bold = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans-Bold"))
        _writer_widths(fonts[regular])
        _writer_widths(fonts[bold])
        rc, bc = _codes(fonts[regular]), _codes(fonts[bold])
        first_char = int(fonts[regular].FirstChar)
        for char, width in WIDTHS.items():
            assert int(fonts[regular].Widths[rc[char] - first_char]) == width, char
        r, b = regular.lstrip("/"), bold.lstrip("/")
        content = f"0.1 w\nq\n{clip}\n{prelude}"
        for y, text in ((UPPER_Y, upper), (LOWER_Y, lower)):
            content += _block(r, 16, 56.8, y, _line(rc, text, word_gap, tail_gap), inside)
            if neighbor:
                content += _block(b, 16, neighbor_x, y, f"[{_hex(bc, 'Approved')}]")
        content += _block(r, 16, 56.8, NOTE_Y, f"[{_hex(rc, note)}]")
        if extra is not None:
            content += extra(r, b, rc, bc)
        content += "Q\n"
        pdf.pages[0].obj.Contents = pdf.make_stream(content.encode("ascii"))
        if mutate is not None:
            mutate(pdf, fonts[regular], rc)
        pdf.save(path)


def _word_targets(listing: dict) -> list[dict]:
    return [t for t in listing["targets"] if t.get("originalFontWord")]


def _list(path: Path, **extra) -> dict:
    return edit_copy_targets({"path": str(path), "pageIndex": 0, **extra})


def _phrase(listing: dict, text: str) -> list[dict]:
    """The word targets showing `text`, upper one first (the page rect grows downward)."""
    return sorted((t for t in _word_targets(listing) if t["text"] == text), key=lambda t: t["rect"][1])


def _spec(path: Path, listing: dict, target: dict, replacement: str = "Invoice date") -> dict:
    return {"path": str(path), "pageIndex": 0, "expectedSha256": listing["sha256"],
            "targetId": target["id"], "replacement": replacement}


def _render(path: Path, index: int, scale: float = SCALE) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        return document[index].render(scale=scale).to_pil().convert("RGB")


def _poppler(path: Path, page: int, stem: Path, dpi: int = 100) -> Image.Image:
    subprocess.run(["pdftoppm", "-r", str(dpi), "-f", str(page), "-l", str(page), "-png", "-singlefile",
                    str(path), str(stem)], check=True, capture_output=True)
    return Image.open(str(stem) + ".png").convert("RGB")


def _instructions(path: Path) -> list[bytes]:
    with pikepdf.open(path) as pdf:
        return [pikepdf.unparse_content_stream([i]) for i in pikepdf.parse_content_stream(pdf.pages[0])]


def _items(path: Path, index: int) -> list[tuple]:
    with pikepdf.open(path) as pdf:
        operand = list(pikepdf.parse_content_stream(pdf.pages[0]))[index].operands[0]
        return [("s", bytes(i)) if isinstance(i, String) else ("n", float(i)) for i in operand]


def _font_digests(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        return sorted(sha256(font.FontDescriptor.FontFile2.read_bytes()).hexdigest()
                      for font in pdf.pages[0].obj.Resources.Font.values()
                      if Name("/FontDescriptor") in font)


def _placement(path: Path) -> dict[str, list[float]]:
    found: dict[str, list[float]] = {}
    for obj in edit_copy_digit._snapshot(path.read_bytes(), 0):
        found.setdefault(obj["text"], []).append(obj["rect"][1])
    return found


def _fit_offered(target: dict) -> set[str]:
    return {x for options in target.get("fitLetters", {}).values() for x in options}


def _crop(image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    return image.crop(box)


# Pixel boxes at SCALE: the lower word, the lower neighbor, and the whole upper line.
LOWER_WORD = (2 * 108, 280, 2 * 150, 335)
LOWER_NEIGHBOR = (2 * 240, 275, 2 * 330, 340)
UPPER_LINE = (0, 200, 1190, 265)


# (replacement, changed byte positions, x shift of each glyph that moves: advance difference x 16/1000).
# date: r (333) becomes d (556), so a, t and e move right by 223 units. rift: a (556) becomes i (222)
# and e (556) becomes t (278); t becomes f at the same 278, so t and e move left by 334 units.
@pytest.mark.parametrize("replacement, changed, shifts", [
    ("Invoice date", [8], [3.568, 3.568, 3.568]),
    ("Invoice rift", [9, 10, 11], [-5.344, -5.344]),
])
def test_width_change_matches_writers_own_corrected_line(tmp_path, replacement, changed, shifts):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    _fit_page(source)
    _fit_page(reference, lower=replacement)
    original = source.read_bytes()

    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    assert upper["id"] != lower["id"] and lower["rect"][1] > upper["rect"][1]
    for target in (upper, lower):
        assert target["replaceOnly"] is True and target["originalFont"].endswith("+LiberationSans")
        # The new path is flagged and lists its own letters, apart from the old equal-width ones.
        assert target["fitQualified"] is True
        assert "d" in target["fitLetters"]["r"] and "i" in target["fitLetters"]["a"]
        assert "r" not in target["replacementLetters"] and "d" in target["replacementLetters"]["a"]
        assert not set(target["fitLetters"]["a"]) & set(target["replacementLetters"]["a"])
        for forbidden in ("fontStrategy", "sourceFont", "replacementFont", "originalFontDigit"):
            assert forbidden not in target
    # The explicit substitution listing is a separate choice and never offers this option.
    assert _word_targets(_list(source, fontStrategy="substitute-vera")) == []

    spec = _spec(source, listing, lower, replacement)
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Invoice rate" and preview["after"] == replacement
    assert preview["originalFontWord"] is True and preview["fitQualified"] is True
    assert "fontStrategy" not in preview and preview["beforeImage"] != preview["afterImage"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".pdf" and "-base" not in p.name) == [
        "reference.pdf", "source.pdf"]

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"] and applied["fitQualified"] is True
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # One drawing instruction differs: only changed letter bytes; every TJ number is intact.
    before_ops, after_ops = _instructions(source), _instructions(output)
    differing = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(differing) == 1
    old, new = _items(source, differing[0]), _items(output, differing[0])
    assert [kind for kind, _ in old] == [kind for kind, _ in new]
    assert [v for k, v in old if k == "n"] == [v for k, v in new if k == "n"] == [float(PREFIX_ADJUSTMENT)]
    old_bytes = b"".join(v for k, v in old if k == "s")
    new_bytes = b"".join(v for k, v in new if k == "s")
    assert [i for i, (a, b) in enumerate(zip(old_bytes, new_bytes)) if a != b] == changed
    assert _font_digests(output) == _font_digests(source)

    # Pixel for pixel the page Writer itself writes for the corrected line, and nothing else moved.
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    assert ImageChops.difference(_render(output, 1), _render(source, 1)).getbbox() is None
    delta = ImageChops.difference(_render(output, 0), _render(source, 0)).getbbox()
    assert delta is not None
    assert (delta[0] >= LOWER_WORD[0] and delta[2] <= LOWER_WORD[2] and
            delta[1] >= LOWER_WORD[1] and delta[3] <= LOWER_WORD[3])
    # Controls: the right neighbor and the duplicate upper line are untouched.
    after_page, before_page = _render(output, 0), _render(source, 0)
    for box in (LOWER_NEIGHBOR, UPPER_LINE):
        assert ImageChops.difference(_crop(after_page, box), _crop(before_page, box)).getbbox() is None
    # The controls really hold ink (inverted, the white page is black and ink is not).
    for box in (LOWER_NEIGHBOR, UPPER_LINE):
        assert ImageChops.invert(_crop(before_page, box)).getbbox() is not None

    # Same extracted characters at the same origins as Writer's own page.
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert len(edited_chars) == len(reference_chars) == len(source_chars)
    assert [c for c, _ in edited_chars] == [c for c, _ in reference_chars] != [c for c, _ in source_chars]
    for (_, here), (_, there) in zip(edited_chars, reference_chars):
        assert (here is None) == (there is None)
        assert here is None or (abs(here[0] - there[0]) < .01 and abs(here[1] - there[1]) < .01)
    # The baseline never moves, and the only glyphs that do are the word letters after the first
    # changed one, each by exactly the advance difference of the letters before it.
    for (_, here), (_, there) in zip(edited_chars, source_chars):
        assert here is None or abs(here[1] - there[1]) < .01
    moved = [here[0] - there[0] for (_, here), (_, there) in zip(edited_chars, source_chars)
             if here is not None and abs(here[0] - there[0]) >= .01]
    assert moved == pytest.approx(shifts, abs=.01)
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler(output, 1, tmp_path / "po"),
                                     _poppler(reference, 1, tmp_path / "pr")).getbbox() is None

    # Occurrence: the lower line changed, the upper one did not.
    placed = _placement(output)
    assert len(placed.get(replacement, [])) == 1 and len(placed.get("Invoice rate", [])) == 1
    assert abs(placed["Invoice rate"][0] - upper["rect"][1]) < 2e-3
    assert abs(placed[replacement][0] - lower["rect"][1]) < 2e-3

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Invoice rate" and record["after"] == replacement
        assert record["targetId"] == lower["id"] and record["parentSha256"] == listing["sha256"]
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]


def test_retained_tj_adjustments_inside_the_word_are_part_of_the_prediction(tmp_path):
    source, output, reference = (tmp_path / name for name in ("source.pdf", "edited.pdf", "reference.pdf"))
    _fit_page(source, word_gap=15)
    _fit_page(reference, lower="Invoice date", word_gap=15)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    assert lower["fitQualified"] is True
    spec = _spec(source, listing, lower)
    edit_copy_apply({**spec, "previewId": edit_copy_preview(spec)["previewId"], "output": str(output)})
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    for (_, here), (_, there) in zip(edited_chars, reference_chars):
        assert here is None or (abs(here[0] - there[0]) < .01 and abs(here[1] - there[1]) < .01)
    before_ops, after_ops = _instructions(source), _instructions(output)
    changed = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(changed) == 1
    kept = [v for k, v in _items(output, changed[0]) if k == "n"]
    assert kept == [float(PREFIX_ADJUSTMENT), 15.0]


def test_an_equal_width_edit_on_a_qualified_line_keeps_the_plain_path(tmp_path):
    source, output, reference = (tmp_path / name for name in ("source.pdf", "edited.pdf", "reference.pdf"))
    _fit_page(source)
    _fit_page(reference, lower="Invoice rete")
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    assert "e" in lower["replacementLetters"]["a"]
    spec = _spec(source, listing, lower, "Invoice rete")
    preview = edit_copy_preview(spec)
    assert preview["originalFontWord"] is True and "fitQualified" not in preview
    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert "fitQualified" not in applied
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    for (_, here), (_, there) in zip(edit_copy_word._page_chars(output.read_bytes(), 0),
                                     edit_copy_word._page_chars(source.read_bytes(), 0)):
        assert here is None or (abs(here[0] - there[0]) < .01 and abs(here[1] - there[1]) < .01)


@pytest.mark.parametrize("name, options", [
    ("alone", {"neighbor": False}),
    ("close", {"neighbor_x": 142.0}),
])
def test_lines_without_fit_evidence_keep_only_the_equal_width_option(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    listing = _list(source)
    targets = _phrase(listing, "Invoice rate")
    assert len(targets) == 2
    for target in targets:
        assert "fitQualified" not in target and "fitLetters" not in target
        assert "e" in target["replacementLetters"]["a"] and "r" not in target["replacementLetters"]
    lower = targets[1]
    spec = _spec(source, listing, lower)
    with pytest.raises(ValueError, match="advance"):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match="advance"):
        edit_copy_preview({**spec, "replacement": "Invoice rift"})
    preview = edit_copy_preview({**spec, "replacement": "Invoice rete"})
    assert preview["after"] == "Invoice rete" and "fitQualified" not in preview


def test_a_neighbor_that_overlaps_the_run_offers_no_word_at_all(tmp_path):
    source = tmp_path / "crowded.pdf"
    _fit_page(source, neighbor_x=120.0)
    assert _phrase(_list(source), "Invoice rate") == []


def test_a_replacement_that_leaves_too_little_clear_space_is_refused(tmp_path):
    source = tmp_path / "tight.pdf"
    # About 7.5 pt of clear space: enough to qualify the line, not to absorb 3.6 pt of widening.
    _fit_page(source, neighbor_x=147.0)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    assert lower["fitQualified"] is True
    spec = _spec(source, listing, lower)
    with pytest.raises(ValueError, match="too small"):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match="too small"):
        edit_copy_apply({**spec, "previewId": "0" * 64, "output": str(tmp_path / "never.pdf")})
    assert not (tmp_path / "never.pdf").exists()
    # The old, equal-width option is untouched by the tight neighbor.
    assert edit_copy_preview({**spec, "replacement": "Invoice rete"})["after"] == "Invoice rete"


@pytest.mark.parametrize("name, options", [
    ("later-right", {"extra": lambda r, b, rc, bc: "q\n0 g\n146 676 20 14 re f\nQ\n"}),
    ("earlier-right", {"prelude": "q\n0.9 g\n146 676 20 14 re f\nQ\n"}),
    ("earlier-left", {"prelude": "q\n0.9 g\n100 676 14 14 re f\nQ\n"}),
])
def test_objects_in_the_swept_band_refuse_a_width_change_in_either_paint_order(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    spec = _spec(source, listing, lower)
    with pytest.raises(ValueError, match="lies where"):
        edit_copy_preview(spec)
    # The upper line has nothing in its band and the equal-width option stays available.
    assert edit_copy_preview(_spec(source, listing, upper))["fitQualified"] is True
    assert "fitQualified" not in edit_copy_preview({**spec, "replacement": "Invoice rete"})


def test_the_band_scan_is_bounded_and_fails_closed(tmp_path, monkeypatch):
    source = tmp_path / "band.pdf"
    _fit_page(source, prelude="q\n0.9 g\n146 676 20 14 re f\nQ\n")
    monkeypatch.setattr(edit_copy_word, "MAX_BAND_OBJECTS", 0)
    upper, lower = _phrase(_list(source), "Invoice rate")
    assert upper["fitQualified"] is True
    assert "fitQualified" not in lower and "fitLetters" not in lower


def test_unproven_or_missing_letters_are_never_offered_for_a_width_change(tmp_path):
    swapped = tmp_path / "swapped.pdf"
    # The code that draws a d is labeled f, and the code that draws an f is labeled d.
    _fit_page(swapped, mutate=_swap_labels("d", "f"))
    listing = _list(swapped)
    lower = _phrase(listing, "Invoice rate")[1]
    assert lower["fitQualified"] is True
    assert not {"d", "f"} & _fit_offered(lower)
    assert not {"d", "f"} & {x for options in lower["replacementLetters"].values() for x in options}
    with pytest.raises(ValueError, match="no verified"):
        edit_copy_preview(_spec(swapped, listing, lower))
    # A letter the font never embedded cannot be added.
    clean = tmp_path / "clean.pdf"
    _fit_page(clean)
    with pikepdf.open(clean) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(f for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        assert "k" not in _codes(regular)
    listing = _list(clean)
    lower = _phrase(listing, "Invoice rate")[1]
    assert "k" not in _fit_offered(lower)
    with pytest.raises(ValueError, match="no verified"):
        edit_copy_preview(_spec(clean, listing, lower, "Invoice rake"))


@pytest.mark.parametrize("name, options", [
    ("character-spacing", {"inside": "0.5 Tc\n"}),
    ("horizontal-scaling", {"inside": "90 Tz\n"}),
    ("transform", {"prelude": "1 0 0 1 0 0 cm\n"}),
    ("clip", {"clip": "0 0 300 800 re W* n"}),
])
def test_unsupported_state_offers_no_word_even_with_a_neighbor(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    assert _word_targets(_list(source)) == [], name


def test_fit_preview_token_binds_occurrence_replacement_state_and_output(tmp_path, monkeypatch):
    source, other = tmp_path / "source.pdf", tmp_path / "other.pdf"
    _fit_page(source)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    spec = _spec(source, listing, lower)
    preview = edit_copy_preview(spec)
    assert edit_copy_preview(_spec(source, listing, upper))["previewId"] != preview["previewId"]
    narrowing = edit_copy_preview({**spec, "replacement": "Invoice rift"})
    assert narrowing["previewId"] != preview["previewId"]
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**_spec(source, listing, upper), "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "replacement": "Invoice rift", "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    # An equal-width token is another path and never applies to a width change.
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "replacement": "Invoice rete", "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    assert not (tmp_path / "wrong.pdf").exists()
    original = source.read_bytes()
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(source)})
    other.write_bytes(b"keep me")
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(other)})
    assert other.read_bytes() == b"keep me" and source.read_bytes() == original

    def changed(*_):
        raise ValueError("The source changed while applying. Preview again.")

    monkeypatch.setattr(edit_copy, "require_current_snapshot", changed)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(tmp_path / "late.pdf")})
    monkeypatch.undo()
    assert not (tmp_path / "late.pdf").exists()

    # A source that changes after listing is refused, preview token or not.
    _fit_page(source, lower="Invoice rote")
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(tmp_path / "stale.pdf")})
    assert not (tmp_path / "stale.pdf").exists()


def test_the_edited_copy_offers_its_new_run_on_the_same_terms(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "edited.pdf"
    _fit_page(source)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    spec = _spec(source, listing, lower)
    edit_copy_apply({**spec, "previewId": edit_copy_preview(spec)["previewId"], "output": str(output)})
    again = _list(output)
    assert [t["text"] for t in _phrase(again, "Invoice date")] == ["Invoice date"]
    assert _phrase(again, "Invoice date")[0]["fitQualified"] is True
    assert len(_phrase(again, "Invoice rate")) == 1


def test_real_glyph_boxes_come_from_the_embedded_outlines(tmp_path):
    source = tmp_path / "source.pdf"
    _fit_page(source)
    with pikepdf.open(source) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(f for _, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        program = regular.FontDescriptor.FontFile2.read_bytes()
        codes = _codes(regular)
    boxes = edit_copy_glyphs.glyph_boxes(program, [codes["r"], codes["d"], 999, -1])
    assert set(boxes) == {codes["r"], codes["d"]}
    r_left, r_bottom, r_right, r_top = boxes[codes["r"]]
    d_left, d_bottom, d_right, d_top = boxes[codes["d"]]
    assert 0 < r_right - r_left < 400 and 0 < d_right - d_left < 600
    assert d_top > r_top > 0 and r_bottom < r_top and d_bottom < d_top
    assert edit_copy_glyphs.glyph_boxes(b"not a font", [codes["r"]]) == {}


WIDTHS = {" ": 278, "I": 278, "n": 556, "v": 500, "o": 556, "i": 222, "c": 500, "e": 556,
          "r": 333, "a": 556, "t": 278, "d": 556, "f": 278}


def _synthetic(*, neighbor_left=500.0, band=(), clip=None, gap=2.0) -> dict:
    """A hand-built run "Invoice rate" at 16 pt: widths are LiberationSans's own, nothing from a file."""
    first = 32
    widths = [0.0] * 96
    for char, width in WIDTHS.items():
        widths[ord(char) - first] = float(width)
    boxes = {ord(char): (20.0, 0.0, float(width) - 20.0, 700.0) for char, width in WIDTHS.items()}
    return {"shape": (b"I", gap, b"nvoice rate"), "widths": widths, "first": first, "size": 16.0,
            "x": 56.8, "y": 682.2, "start": 8, "text": "Invoice rate",
            "slots": [{"code": ord(char)} for char in "rate"], "bounds": (56.8, 679.0, 139.5, 694.0),
            "glyph_boxes": boxes, "clip": clip,
            "fit": {"neighbor": {"bounds": (neighbor_left, 679.0, neighbor_left + 75.0, 694.0), "op_index": 3},
                    "band": list(band), "controls": [], "clear": 100.0}}


PAGE = SimpleNamespace(crop=(0.0, 0.0, 595.247, 841.861))


def test_predicted_origins_use_each_glyphs_advance_and_the_retained_tj_numbers():
    detail = _synthetic()
    origins, end = edit_copy_word._pen(detail)
    # "Invoice " is 3446 units; the prefix adjustment of 2, after the "I", pulls everything after the
    # "I", and so the word, back by 0.032 pt.
    assert origins[0] == pytest.approx(56.8)
    assert origins[1] == pytest.approx(56.8 + 278 * .016 - 2 * 16 / 1000)
    assert origins[8] == pytest.approx(56.8 + 3.446 * 16 - 2 * 16 / 1000)
    assert [round(b - a, 3) for a, b in zip(origins[8:], origins[9:])] == [5.328, 8.896, 4.448]
    assert end == pytest.approx(139.472)
    widened = edit_copy_word._motion(detail, {0: ord("d")}, PAGE)
    assert widened["shifts"] == pytest.approx([0.0, 3.568, 3.568, 3.568])
    assert widened["new_end"] == pytest.approx(143.04) and widened["rect_shift"] > 3
    assert widened["new_extents"][0][0] == pytest.approx(origins[8] + 20 * .016)
    narrowed = edit_copy_word._motion(detail, {1: ord("i"), 2: ord("f"), 3: ord("t")}, PAGE)
    assert narrowed["shifts"] == pytest.approx([0.0, 0.0, -5.344, -5.344])
    assert narrowed["new_end"] == pytest.approx(139.472 - 9.792) and narrowed["rect_shift"] < 0
    # A TJ number inside the word is part of every later origin, before and after the change.
    inner = _synthetic()
    inner["shape"] = (b"I", 2.0, b"nvoice r", 15.0, b"ate")
    origins, _ = edit_copy_word._pen(inner)
    assert origins[9] - origins[8] == pytest.approx(5.328 - 15 * .016)
    assert edit_copy_word._motion(inner, {0: ord("d")}, PAGE)["shifts"] == pytest.approx(
        [0.0, 3.568, 3.568, 3.568])


def test_each_fit_proof_refuses_on_its_own():
    with pytest.raises(ValueError, match="too small"):
        edit_copy_word._motion(_synthetic(neighbor_left=145.0), {0: ord("d")}, PAGE)
    with pytest.raises(ValueError, match="page edge"):
        edit_copy_word._motion(_synthetic(), {0: ord("d")}, SimpleNamespace(crop=(0.0, 0.0, 148.0, 841.861)))
    with pytest.raises(ValueError, match="clip"):
        edit_copy_word._motion(_synthetic(clip=(0.0, 0.0, 144.0, 842.0)), {0: ord("d")}, PAGE)
    # An object in the swept band refuses whatever its kind or paint order; one clear of it does not.
    for kind in (edit_copy_word.raw.FPDF_PAGEOBJ_PATH, edit_copy_word.raw.FPDF_PAGEOBJ_TEXT):
        for box in ((146.0, 676.0, 166.0, 690.0), (100.0, 676.0, 114.0, 690.0), None):
            with pytest.raises(ValueError, match="lies where"):
                edit_copy_word._motion(_synthetic(band=[(kind, box)]), {0: ord("d")}, PAGE)
    clear = (edit_copy_word.raw.FPDF_PAGEOBJ_PATH, (200.0, 676.0, 220.0, 690.0))
    assert edit_copy_word._motion(_synthetic(band=[clear]), {0: ord("d")}, PAGE)["shifts"][1] > 3
    # No evidence on the line, no motion.
    bare = _synthetic()
    bare["fit"] = None
    with pytest.raises(ValueError, match="no measured room"):
        edit_copy_word._motion(bare, {0: ord("d")}, PAGE)


def test_new_codes_only_allows_a_width_change_that_the_line_offered():
    detail = _synthetic()
    detail["letters"] = {char: (ord(char), float(width), width * 2) for char, width in WIDTHS.items()}
    detail["slots"] = [{"code": ord(char), "letter": char} for char in "rate"]
    detail["start"] = 8
    detail["fit_letters"] = {}
    # Without evidence only equal advances pass, exactly as before.
    with pytest.raises(ValueError, match="advance"):
        edit_copy_word._new_codes(detail, "Invoice rate", "Invoice date")
    codes, wider = edit_copy_word._new_codes(detail, "Invoice rate", "Invoice rete")
    assert codes == {1: ord("e")} and wider is False
    # With it, only the letters it listed, and the flag says the width changes.
    detail["fit_letters"] = {"r": ["d"], "a": ["i"]}
    codes, wider = edit_copy_word._new_codes(detail, "Invoice rate", "Invoice date")
    assert codes == {0: ord("d")} and wider is True
    codes, wider = edit_copy_word._new_codes(detail, "Invoice rate", "Invoice rite")
    assert codes == {1: ord("i")} and wider is True
    # A letter of a different width that the line did not offer is still refused.
    with pytest.raises(ValueError, match="advance"):
        edit_copy_word._new_codes(detail, "Invoice rate", "Invoice fate")


# ---------------------------------------------------------------------------------------------
# Length change of the final word that keeps its leading letters (the lower "rate" gains a "d" or
# loses its "e"). The whole-word cases, where no leading letter survives, follow further below.
# Every reference below is a second Writer-style page built from scratch with the corrected word,
# never derived from the code under test. Fonts are the repo's bundled LiberationSans files.
# ---------------------------------------------------------------------------------------------

DPI_SCALES = (2, 3)  # PDFium scale 2 and 3 are 144 and 216 dpi.
# Characters that follow the lower run on the page: the lower neighbor, then the note line.
AFTER_RUN = 20


def _regular_codes(path: Path) -> dict[str, int]:
    with pikepdf.open(path) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(f for _, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        return _codes(regular)


def _same_chars(left: list, right: list) -> bool:
    return len(left) == len(right) and all(
        a[0] == b[0] and (a[1] is None) == (b[1] is None) and
        (a[1] is None or (abs(a[1][0] - b[1][0]) < .01 and abs(a[1][1] - b[1][1]) < .01))
        for a, b in zip(left, right))


@pytest.mark.parametrize("replacement, change", [("Invoice rated", 1), ("Invoice rat", -1)])
def test_suffix_length_change_matches_writers_own_corrected_line(tmp_path, replacement, change):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    _fit_page(source)
    _fit_page(reference, lower=replacement)
    original = source.read_bytes()
    codes = _regular_codes(source)

    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    assert upper["id"] != lower["id"] and lower["rect"][1] > upper["rect"][1]
    for target in (upper, lower):
        # Eligibility and limits are advertised: the appendable letters and the length range.
        limits = target["lengthChange"]
        assert target["fitQualified"] is True and target["replaceOnly"] is True
        assert "d" in limits["letters"] and "k" not in limits["letters"]
        assert limits["letters"] == sorted(set(limits["letters"])) and " " not in limits["letters"]
        assert limits["minLength"] == 1 and 4 < limits["maxLength"] <= edit_copy_word.MAX_WORD
    assert _word_targets(_list(source, fontStrategy="substitute-vera")) == []

    spec = _spec(source, listing, lower, replacement)
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Invoice rate" and preview["after"] == replacement
    assert preview["originalFontWord"] is True and preview["fitQualified"] is True
    assert preview["lengthChanged"] is True and "lengthChange" not in preview
    assert "fontStrategy" not in preview and preview["beforeImage"] != preview["afterImage"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".pdf" and "-base" not in p.name) == [
        "reference.pdf", "source.pdf"]

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"] and applied["lengthChanged"] is True
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # One drawing instruction differs, and only by the end of its last string. Every TJ number, the
    # initial "I" string and every retained letter byte are exactly as they were.
    before_ops, after_ops = _instructions(source), _instructions(output)
    differing = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(differing) == 1
    old, new = _items(source, differing[0]), _items(output, differing[0])
    assert [kind for kind, _ in old] == [kind for kind, _ in new] == ["s", "n", "s"]
    assert [v for k, v in old if k == "n"] == [v for k, v in new if k == "n"] == [float(PREFIX_ADJUSTMENT)]
    assert old[0] == new[0] and len(new[2][1]) == len(old[2][1]) + change
    assert new[2][1] == (old[2][1] + bytes([codes["d"]]) if change > 0 else old[2][1][:change])
    assert _font_digests(output) == _font_digests(source)

    # Pixel for pixel the page Writer itself writes for the corrected line, at 144 and 216 dpi.
    for scale in DPI_SCALES:
        assert ImageChops.difference(_render(output, 0, scale), _render(reference, 0, scale)).getbbox() is None
        assert ImageChops.difference(_render(output, 1, scale), _render(source, 1, scale)).getbbox() is None
    after_page, before_page = _render(output, 0), _render(source, 0)
    delta = ImageChops.difference(after_page, before_page).getbbox()
    assert delta is not None
    assert (delta[0] >= LOWER_WORD[0] and delta[2] <= LOWER_WORD[2] and
            delta[1] >= LOWER_WORD[1] and delta[3] <= LOWER_WORD[3])
    for box in (LOWER_NEIGHBOR, UPPER_LINE):
        assert ImageChops.difference(_crop(after_page, box), _crop(before_page, box)).getbbox() is None
        assert ImageChops.invert(_crop(before_page, box)).getbbox() is not None
    if shutil.which("pdftoppm"):
        for dpi in (144, 216):
            assert ImageChops.difference(_poppler(output, 1, tmp_path / f"po{dpi}", dpi),
                                         _poppler(reference, 1, tmp_path / f"pr{dpi}", dpi)).getbbox() is None

    # Extraction: Writer's own characters at Writer's own origins. PDFium numbers every character of
    # the page, so every character after the run sits one index further (or nearer) than in the source.
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert len(edited_chars) == len(reference_chars) == len(source_chars) + change
    assert _same_chars(edited_chars, reference_chars)
    assert [c for c, _ in edited_chars] != [c for c, _ in source_chars]
    assert _same_chars(edited_chars[:AFTER_RUN], source_chars[:AFTER_RUN])
    assert _same_chars(edited_chars[-AFTER_RUN:], source_chars[-AFTER_RUN:])

    # Occurrence: the lower line changed, the upper one did not.
    placed = _placement(output)
    assert len(placed.get(replacement, [])) == 1 and len(placed.get("Invoice rate", [])) == 1
    assert abs(placed["Invoice rate"][0] - upper["rect"][1]) < 2e-3
    assert abs(placed[replacement][0] - lower["rect"][1]) < 2e-3

    # The shifted characters are still discoverable and editable in the saved copy.
    again = _list(output)
    assert [t["text"] for t in _phrase(again, replacement)] == [replacement]
    assert _phrase(again, replacement)[0]["fitQualified"] is True
    assert len(_phrase(again, "Invoice rate")) == 1
    note_before, note_after = _phrase(listing, "Paid draft note"), _phrase(again, "Paid draft note")
    assert len(note_before) == len(note_after)
    for note in note_after:
        if "wordStart" in note:
            # The inner word "draft" is its own target: it never respells the final word.
            assert note["text"][note["wordStart"]:note["wordEnd"]] == "draft"
            with pytest.raises(ValueError, match="selected lowercase word"):
                edit_copy_preview(_spec(output, again, note, "Paid draft nate"))
            continue
        assert edit_copy_preview(_spec(output, again, note, "Paid draft nate"))["after"] == "Paid draft nate"
    assert [n for n in note_after if "wordStart" not in n]

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Invoice rate" and record["after"] == replacement
        assert record["targetId"] == lower["id"] and record["parentSha256"] == listing["sha256"]
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]


def test_a_length_change_by_several_letters_keeps_the_retained_letters_and_spacing(tmp_path):
    source, output, reference = (tmp_path / name for name in ("source.pdf", "edited.pdf", "reference.pdf"))
    _fit_page(source)
    _fit_page(reference, lower="Invoice ratedi")
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    spec = _spec(source, listing, lower, "Invoice ratedi")
    edit_copy_apply({**spec, "previewId": edit_copy_preview(spec)["previewId"], "output": str(output)})
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    assert _same_chars(edit_copy_word._page_chars(output.read_bytes(), 0),
                       edit_copy_word._page_chars(reference.read_bytes(), 0))
    # Shortening to a single kept letter, the smallest word there is.
    short = tmp_path / "short.pdf"
    spec = _spec(source, listing, lower, "Invoice r")
    edit_copy_apply({**spec, "previewId": edit_copy_preview(spec)["previewId"], "output": str(short)})
    _fit_page(reference.with_name("one.pdf"), lower="Invoice r")
    assert ImageChops.difference(_render(short, 0), _render(reference.with_name("one.pdf"), 0)).getbbox() is None


# ---------------------------------------------------------------------------------------------
# Whole-word length change: no leading letter of the old word has to survive ("rate" becomes
# "draft"). The reference is again a Writer-style page built from scratch with the corrected word.
# ---------------------------------------------------------------------------------------------

def _chars_text(chars: list) -> str:
    return "".join(chr(code) for code, _ in chars)


def _lower_run_start(chars: list) -> int:
    """Index of the lower line's "Invoice " in a page's extracted characters (the second occurrence)."""
    text = _chars_text(chars)
    upper = text.find("Invoice ")
    lower = text.find("Invoice ", upper + 1)
    assert 0 <= upper < lower
    return lower


def _ink_right_edge(path: Path, scale: int) -> float:
    """Right edge in points of the lower line's ink between x=100 and x=200 pt, measured from pixels."""
    image = _render(path, 0, scale).convert("L")
    band = image.crop((100 * scale, 140 * scale, 200 * scale, 170 * scale))
    box = ImageChops.invert(band).getbbox()
    assert box is not None
    return 100 + box[2] / scale


def test_the_whole_final_word_can_be_replaced_when_no_leading_letter_survives(tmp_path, monkeypatch):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    replacement = "Invoice draft"
    _fit_page(source)
    _fit_page(reference, lower=replacement)
    original = source.read_bytes()
    codes = _regular_codes(source)
    # Every letter of the new word is a glyph the source's own font already embeds.
    assert all(letter in codes for letter in "draft") and "k" not in codes

    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    for target in (upper, lower):
        limits = target["lengthChange"]
        assert target["fitQualified"] is True and set("draft") <= set(limits["letters"])
        assert limits["minLength"] == 1 and 5 <= limits["maxLength"] <= edit_copy_word.MAX_WORD

    # Spy on the per-letter ink proof: the original proves every letter it removes, the saved page
    # proves every letter it inserted (all five, since none is retained).
    proofs = []
    real_ink = edit_copy_word._verify_ink

    def spy(*args, **kwargs):
        proofs.append((args[8], list(args[9])))
        return real_ink(*args, **kwargs)

    monkeypatch.setattr(edit_copy_word, "_verify_ink", spy)
    spec = _spec(source, listing, lower, replacement)
    preview = edit_copy_preview(spec)
    monkeypatch.undo()
    assert proofs == [("original", [0, 1, 2, 3]), ("edited", [0, 1, 2, 3, 4])]
    assert preview["before"] == "Invoice rate" and preview["after"] == replacement
    assert preview["lengthChanged"] is True and preview["fitQualified"] is True
    assert "lengthChange" not in preview and preview["beforeImage"] != preview["afterImage"]

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"] and applied["lengthChanged"] is True
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # One drawing instruction differs, and only by the bytes of its last string's word. The "I" string,
    # the prefix adjustment of 2 and the bytes of "nvoice " are exactly as they were.
    before_ops, after_ops = _instructions(source), _instructions(output)
    differing = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(differing) == 1
    old, new = _items(source, differing[0]), _items(output, differing[0])
    assert [kind for kind, _ in old] == [kind for kind, _ in new] == ["s", "n", "s"]
    assert [v for k, v in old if k == "n"] == [v for k, v in new if k == "n"] == [float(PREFIX_ADJUSTMENT)]
    assert old[0] == new[0] and old[2][1][:7] == new[2][1][:7] == bytes(codes[c] for c in "nvoice ")
    assert old[2][1][7:] == bytes(codes[c] for c in "rate")
    assert new[2][1][7:] == bytes(codes[c] for c in "draft")
    assert _font_digests(output) == _font_digests(source)

    # Pixel for pixel the page Writer itself writes for the corrected line, at 144 and 216 dpi in
    # PDFium and, where it is installed, Poppler. The other page and every control are untouched.
    for scale in DPI_SCALES:
        assert ImageChops.difference(_render(output, 0, scale), _render(reference, 0, scale)).getbbox() is None
        assert ImageChops.difference(_render(output, 1, scale), _render(source, 1, scale)).getbbox() is None
    after_page, before_page = _render(output, 0), _render(source, 0)
    delta = ImageChops.difference(after_page, before_page).getbbox()
    assert delta is not None
    assert (delta[0] >= LOWER_WORD[0] and delta[2] <= LOWER_WORD[2] and
            delta[1] >= LOWER_WORD[1] and delta[3] <= LOWER_WORD[3])
    for box in (LOWER_NEIGHBOR, UPPER_LINE):
        assert ImageChops.difference(_crop(after_page, box), _crop(before_page, box)).getbbox() is None
        assert ImageChops.invert(_crop(before_page, box)).getbbox() is not None
    # The prefix "Invoice " of the lower line is pixel-identical on its own.
    prefix = (2 * 56, 280, 2 * 111, 335)
    assert ImageChops.difference(_crop(after_page, prefix), _crop(before_page, prefix)).getbbox() is None
    assert ImageChops.invert(_crop(before_page, prefix)).getbbox() is not None
    # The new word's ink ends at 143.76 pt, measured from rendered pixels and not from the engine.
    assert abs(_ink_right_edge(output, 4) - 143.76) < .5
    assert _ink_right_edge(source, 4) < 139.6
    if shutil.which("pdftoppm"):
        for dpi in (144, 216):
            assert ImageChops.difference(_poppler(output, 1, tmp_path / f"po{dpi}", dpi),
                                         _poppler(reference, 1, tmp_path / f"pr{dpi}", dpi)).getbbox() is None

    # Extraction: the same characters at the same origins as Writer's own page, one index further for
    # everything after the run, and each new letter at the origin its own advance predicts.
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert len(edited_chars) == len(reference_chars) == len(source_chars) + 1
    assert _same_chars(edited_chars, reference_chars)
    run = _lower_run_start(source_chars)
    assert _lower_run_start(edited_chars) == run
    word_at = run + 8
    assert _chars_text(source_chars[run:word_at + 4]) == "Invoice rate"
    assert _chars_text(edited_chars[run:word_at + 5]) == replacement
    assert _same_chars(edited_chars[:word_at], source_chars[:word_at])
    assert _same_chars(edited_chars[word_at + 5:], source_chars[word_at + 4:])
    assert len(edited_chars[word_at + 5:]) >= AFTER_RUN
    x = 56.8 + (WIDTHS["I"] - PREFIX_ADJUSTMENT + sum(WIDTHS[c] for c in "nvoice ")) * .016
    for number, letter in enumerate("draft"):
        code, origin = edited_chars[word_at + number]
        assert code == ord(letter) and origin is not None
        assert abs(origin[0] - x) < .01 and abs(origin[1] - LOWER_Y) < .01
        x += WIDTHS[letter] * .016

    # Occurrence: the lower line changed, the upper one did not.
    placed = _placement(output)
    assert len(placed.get(replacement, [])) == 1 and len(placed.get("Invoice rate", [])) == 1
    assert abs(placed["Invoice rate"][0] - upper["rect"][1]) < 2e-3
    assert abs(placed[replacement][0] - lower["rect"][1]) < 2e-3

    # The saved run is discoverable and editable again, on the same terms.
    again = _list(output)
    drafted = _phrase(again, replacement)
    assert len(drafted) == 1 and drafted[0]["fitQualified"] is True and "lengthChange" in drafted[0]
    assert edit_copy_preview(_spec(output, again, drafted[0], "Invoice rate"))["lengthChanged"] is True

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Invoice rate" and record["after"] == replacement
        assert record["targetId"] == lower["id"] and record["parentSha256"] == listing["sha256"]
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]


@pytest.mark.parametrize("replacement, change", [
    ("Invoice ate", -1), ("Invoice dat", -1), ("Invoice at", -2), ("Invoice fired", 1), ("Invoice d", -3)])
def test_other_whole_word_length_changes_match_writers_own_corrected_line(tmp_path, replacement, change):
    source, output, reference = (tmp_path / name for name in ("source.pdf", "edited.pdf", "reference.pdf"))
    _fit_page(source)
    _fit_page(reference, lower=replacement)
    original = source.read_bytes()
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    spec = _spec(source, listing, lower, replacement)
    preview = edit_copy_preview(spec)
    assert preview["lengthChanged"] is True and preview["after"] == replacement
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert source.read_bytes() == original
    for scale in DPI_SCALES:
        assert ImageChops.difference(_render(output, 0, scale), _render(reference, 0, scale)).getbbox() is None
        assert ImageChops.difference(_render(output, 1, scale), _render(source, 1, scale)).getbbox() is None
    after_page, before_page = _render(output, 0), _render(source, 0)
    for box in (LOWER_NEIGHBOR, UPPER_LINE):
        assert ImageChops.difference(_crop(after_page, box), _crop(before_page, box)).getbbox() is None
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert len(edited_chars) == len(reference_chars) == len(source_chars) + change
    assert _same_chars(edited_chars, reference_chars)
    word_at = _lower_run_start(source_chars) + 8
    new_word = replacement[8:]
    assert _same_chars(edited_chars[:word_at], source_chars[:word_at])
    assert _same_chars(edited_chars[word_at + len(new_word):], source_chars[word_at + 4:])
    assert _chars_text(edited_chars[word_at:word_at + len(new_word)]) == new_word
    placed = _placement(output)
    assert len(placed.get(replacement, [])) == 1 and len(placed.get("Invoice rate", [])) == 1


@pytest.mark.parametrize("name, options", [
    ("alone", {"neighbor": False}), ("close", {"neighbor_x": 142.0}),
    ("spacing-inside-the-word", {"word_gap": 15}), ("spacing-after-the-word", {"tail_gap": 5})])
def test_the_whole_word_option_stays_off_for_unqualified_lines(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    assert "lengthChange" not in lower
    for wrong in ("Invoice draft", "Invoice ate", "Invoice dat"):
        with pytest.raises(ValueError, match="same number of letters"):
            edit_copy_preview(_spec(source, listing, lower, wrong))
        with pytest.raises(ValueError, match="same number of letters"):
            edit_copy_apply({**_spec(source, listing, lower, wrong), "previewId": "0" * 64,
                             "output": str(tmp_path / "never.pdf")})
    assert not (tmp_path / "never.pdf").exists()


def test_a_whole_word_needs_every_letter_proven_and_the_old_word_proven_too(tmp_path):
    swapped = tmp_path / "swapped.pdf"
    # The code that draws a d is labeled f and the code that draws an f is labeled d, so neither is proven.
    _fit_page(swapped, mutate=_swap_labels("d", "f"))
    listing = _list(swapped)
    lower = _phrase(listing, "Invoice rate")[1]
    assert not {"d", "f"} & set(lower["lengthChange"]["letters"])
    for wrong in ("Invoice draft", "Invoice dat", "Invoice fired"):
        with pytest.raises(ValueError, match="no verified"):
            edit_copy_preview(_spec(swapped, listing, lower, wrong))
    # Letters that are proven still make a whole-word change on this very page.
    assert edit_copy_preview(_spec(swapped, listing, lower, "Invoice ate"))["lengthChanged"] is True
    # A word whose own letters are not proven offers no length change at all. The swapped labels make
    # the page's text read "Invoice tare" there, and the unproven r and t cannot be taken out.
    broken = tmp_path / "broken.pdf"
    _fit_page(broken, mutate=_swap_labels("r", "t"))
    listing = _list(broken)
    runs = [t for t in _word_targets(listing) if t["text"].startswith("Invoice ")]
    assert runs and all("lengthChange" not in target for target in runs)


@pytest.mark.parametrize("replacement, message", [
    ("Invoice rax", "no verified"),
    ("Invoice xate", "no verified"),
    ("Invoice drakt", "no verified"),
    ("Invoice", "final lowercase word"),
    ("Invoice ", "Replacement must be 1.160 printable BMP characters on one line"),
    ("Invoice draFt", "final lowercase word"),
    ("Invoice rateD", "final lowercase word"),
    ("Invoice rated!", "final lowercase word"),
    ("Invoicf rated", "final lowercase word"),
    ("Invoice rate" + "i" * 29, "at most 32"),
    ("Invoice rate" + "o" * 12, "too small"),
    ("Invoice " + "o" * 16, "too small"),
    ("Invoice " + "i" * 33, "at most 32"),
    ("Invoice ratek", "no verified"),
])
def test_length_requests_that_are_not_proven_are_refused(tmp_path, replacement, message):
    source = tmp_path / "source.pdf"
    _fit_page(source)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    spec = _spec(source, listing, lower, replacement)
    with pytest.raises(ValueError, match=message):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match=message):
        edit_copy_apply({**spec, "previewId": "0" * 64, "output": str(tmp_path / "never.pdf")})
    assert not (tmp_path / "never.pdf").exists()
    # The accepted length changes are still available beside the refusal.
    assert edit_copy_preview({**spec, "replacement": "Invoice rated"})["lengthChanged"] is True


@pytest.mark.parametrize("name, options", [
    ("later-right", {"extra": lambda r, b, rc, bc: "q\n0 g\n146 676 20 14 re f\nQ\n"}),
    ("earlier-right", {"prelude": "q\n0.9 g\n146 676 20 14 re f\nQ\n"}),
])
def test_an_object_where_a_longer_word_would_sweep_refuses_the_length_change(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    assert lower["lengthChange"]["letters"]
    with pytest.raises(ValueError, match="lies where"):
        edit_copy_preview(_spec(source, listing, lower, "Invoice rated"))
    # The same holds when no leading letter survives: the replaced word sweeps out to the object too.
    with pytest.raises(ValueError, match="lies where"):
        edit_copy_preview(_spec(source, listing, lower, "Invoice draft"))
    assert "fitQualified" not in edit_copy_preview(_spec(source, listing, lower, "Invoice rete"))


def test_a_neighbor_too_close_for_a_longer_word_still_allows_the_shorter_one(tmp_path):
    source = tmp_path / "tight.pdf"
    # About 7.5 pt of clear space: enough to qualify the line, not to absorb 8.9 pt of added letter.
    _fit_page(source, neighbor_x=147.0)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    # The word may now be replaced whole, so the ceiling counts from where it starts (111.9 pt): at
    # most eight of the narrowest letter, i, keep 6 pt clear of the neighbor at 147.
    assert lower["lengthChange"]["maxLength"] == 8
    for too_long in ("Invoice rated", "Invoice draft"):
        with pytest.raises(ValueError, match="too small"):
            edit_copy_preview(_spec(source, listing, lower, too_long))
    shorter = edit_copy_preview(_spec(source, listing, lower, "Invoice rat"))
    assert shorter["after"] == "Invoice rat" and shorter["lengthChanged"] is True
    # A different, shorter word that shares no leading letter fits in the same room.
    other = edit_copy_preview(_spec(source, listing, lower, "Invoice dat"))
    assert other["after"] == "Invoice dat" and other["lengthChanged"] is True


@pytest.mark.parametrize("name, options", [("alone", {"neighbor": False}), ("close", {"neighbor_x": 142.0})])
def test_lines_without_fit_evidence_offer_no_length_change(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    listing = _list(source)
    targets = _phrase(listing, "Invoice rate")
    assert len(targets) == 2
    assert all("lengthChange" not in target and "fitQualified" not in target for target in targets)
    spec = _spec(source, listing, targets[1])
    for wrong in ("Invoice rated", "Invoice rat", "Invoice draft", "Invoice ate"):
        with pytest.raises(ValueError, match="same number of letters"):
            edit_copy_preview({**spec, "replacement": wrong})
    assert edit_copy_preview({**spec, "replacement": "Invoice rete"})["after"] == "Invoice rete"


@pytest.mark.parametrize("name, options", [
    ("spacing-inside-the-word", {"word_gap": 15}),
    ("spacing-after-the-word", {"tail_gap": 5}),
])
def test_runs_with_spacing_inside_or_after_the_word_offer_no_length_change(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _fit_page(source, **options)
    listing = _list(source)
    targets = _phrase(listing, "Invoice rate")
    assert len(targets) == 2
    assert all("lengthChange" not in target for target in targets)
    lower = targets[1]
    for wrong in ("Invoice rated", "Invoice rat", "Invoice draft", "Invoice ate"):
        with pytest.raises(ValueError, match="same number of letters"):
            edit_copy_preview(_spec(source, listing, lower, wrong))


def test_length_preview_token_binds_occurrence_replacement_and_path(tmp_path, monkeypatch):
    source, other = tmp_path / "source.pdf", tmp_path / "other.pdf"
    _fit_page(source)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    longer = edit_copy_preview(_spec(source, listing, lower, "Invoice rated"))
    shorter = edit_copy_preview(_spec(source, listing, lower, "Invoice rat"))
    wider = edit_copy_preview(_spec(source, listing, lower, "Invoice date"))
    upper_longer = edit_copy_preview(_spec(source, listing, upper, "Invoice rated"))
    whole = edit_copy_preview(_spec(source, listing, lower, "Invoice draft"))
    upper_whole = edit_copy_preview(_spec(source, listing, upper, "Invoice draft"))
    assert len({longer["previewId"], shorter["previewId"], wider["previewId"], upper_longer["previewId"],
                whole["previewId"], upper_whole["previewId"]}) == 6
    spec = _spec(source, listing, lower, "Invoice rated")
    for wrong in ({**spec, "replacement": "Invoice rat"}, {**spec, "replacement": "Invoice date"},
                  {**spec, "replacement": "Invoice draft"}, {**_spec(source, listing, upper, "Invoice rated")}):
        with pytest.raises(ValueError, match="preview changed"):
            edit_copy_apply({**wrong, "previewId": longer["previewId"], "output": str(tmp_path / "wrong.pdf")})
    assert not (tmp_path / "wrong.pdf").exists()
    original = source.read_bytes()
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": longer["previewId"], "output": str(source)})
    other.write_bytes(b"keep me")
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": longer["previewId"], "output": str(other)})
    assert other.read_bytes() == b"keep me" and source.read_bytes() == original

    def changed(*_):
        raise ValueError("The source changed while applying. Preview again.")

    monkeypatch.setattr(edit_copy, "require_current_snapshot", changed)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": longer["previewId"], "output": str(tmp_path / "late.pdf")})
    monkeypatch.undo()
    assert not (tmp_path / "late.pdf").exists()

    # A source that changes after listing is refused, preview token or not.
    _fit_page(source, lower="Invoice rote")
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": longer["previewId"], "output": str(tmp_path / "stale.pdf")})
    assert not (tmp_path / "stale.pdf").exists()
    # The replaced-whole-word preview is stale on the same terms: the source no longer has its word.
    _fit_page(source)
    stale_listing = _list(source)
    stale_lower = _phrase(stale_listing, "Invoice rate")[1]
    stale_spec = _spec(source, stale_listing, stale_lower, "Invoice draft")
    stale_preview = edit_copy_preview(stale_spec)["previewId"]
    _fit_page(source, lower="Invoice rote")
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**stale_spec, "previewId": stale_preview, "output": str(tmp_path / "stale2.pdf")})
    assert not (tmp_path / "stale2.pdf").exists()


def _resizable(**options) -> dict:
    """The synthetic run "Invoice rate" with the facts a length change reads: the word sits at the end
    of the last string (array position 2), every letter is proven, and the line offered the option."""
    detail = _synthetic(**options)
    # Only lowercase letters are ever proven letters (the space is just a width in WIDTHS).
    detail["letters"] = {char: (ord(char), float(width), width * 2)
                         for char, width in WIDTHS.items() if char != " "}
    detail["slots"] = [{"string_pos": 2, "offset": 7 + number, "code": ord(char), "letter": char}
                       for number, char in enumerate("rate")]
    detail["word_text"] = "rate"
    detail["length"] = {"letters": sorted(detail["letters"]), "min": 1, "max": 32}
    return detail


def test_resize_plans_a_length_change_of_a_line_that_offered_it():
    detail = _resizable()
    # No leading letter has to survive: the whole word is taken out and the new one put in.
    whole = edit_copy_word._resize(detail, "Invoice rate", "Invoice draft")
    assert whole["keep"] == 0 and whole["tail"] == [ord(char) for char in "draft"]
    assert whole["word_codes"] == whole["tail"] and whole["shape"] == (b"I", 2.0, b"nvoice draft")
    # Letters both spellings share from the start are kept, wherever the rest differs.
    assert edit_copy_word._resize(detail, "Invoice rate", "Invoice ratifd")["keep"] == 3
    assert edit_copy_word._resize(detail, "Invoice rate", "Invoice ate")["keep"] == 0
    shifted = edit_copy_word._resize(detail, "Invoice rate", "Invoice dat")
    assert shifted["keep"] == 0 and shifted["shape"] == (b"I", 2.0, b"nvoice dat")
    assert edit_copy_word._resize(detail, "Invoice rate", "Invoice rd")["keep"] == 1
    longer = edit_copy_word._resize(detail, "Invoice rate", "Invoice rated")
    assert longer["keep"] == 4 and longer["tail"] == [ord("d")]
    assert longer["word_codes"] == [ord(char) for char in "rated"]
    assert longer["shape"] == (b"I", 2.0, b"nvoice rated")
    shorter = edit_copy_word._resize(detail, "Invoice rate", "Invoice rat")
    assert shorter["keep"] == 3 and shorter["tail"] == [] and shorter["shape"] == (b"I", 2.0, b"nvoice rat")
    several = edit_copy_word._resize(detail, "Invoice rate", "Invoice rateid")
    assert several["tail"] == [ord("i"), ord("d")] and several["shape"][-1] == b"nvoice rateid"
    assert edit_copy_word._resize(detail, "Invoice rate", "Invoice r")["word_codes"] == [ord("r")]
    for wrong in ("Invoice", "Invoice rateD", "Invoicf rated", "Invoice ra5", "Invoice ", "Invoice draFt"):
        with pytest.raises(ValueError, match="final lowercase word"):
            edit_copy_word._resize(detail, "Invoice rate", wrong)
    # A letter the font lacks is refused wherever it sits in the new word, even with no letter kept.
    for wrong in ("Invoice rax", "Invoice xrate", "Invoice drakt"):
        with pytest.raises(ValueError, match="no verified"):
            edit_copy_word._resize({**detail, "length": {**detail["length"],
                                                         "letters": [c for c in detail["length"]["letters"]
                                                                     if c not in "xk"]}},
                                   "Invoice rate", wrong)
    with pytest.raises(ValueError, match="at most 32"):
        edit_copy_word._resize(detail, "Invoice rate", "Invoice " + "a" * 33)
    # A letter the line did not offer (or one the font lacks) is never added.
    detail["length"]["letters"] = [char for char in detail["length"]["letters"] if char != "d"]
    with pytest.raises(ValueError, match="no verified"):
        edit_copy_word._resize(detail, "Invoice rate", "Invoice rated")
    detail["length"] = None
    with pytest.raises(ValueError, match="same number of letters"):
        edit_copy_word._resize(detail, "Invoice rate", "Invoice rated")
    # A run whose last string no longer ends with the word is stale, never guessed at.
    inner = _resizable()
    inner["shape"] = (b"I", 2.0, b"nvoice r", 15.0, b"ate")
    with pytest.raises(ValueError, match="source drawing instruction changed"):
        edit_copy_word._resize(inner, "Invoice rate", "Invoice rated")


def test_resized_motion_predicts_the_tail_and_proves_the_room():
    detail = _resizable()
    origins, end = edit_copy_word._pen(detail)
    longer = edit_copy_word._resize(detail, "Invoice rate", "Invoice rated")
    grown = edit_copy_word._motion(detail, {}, PAGE, longer)
    assert len(grown["new_origins"]) == 13 and grown["shifts"] == pytest.approx([0.0] * 4)
    assert grown["new_origins"][:12] == pytest.approx(origins) and grown["new_origins"][12] == pytest.approx(end)
    assert grown["new_end"] == pytest.approx(end + 8.896) and grown["rect_shift"] > 8
    assert set(grown["old_extents"]) == {"word"} and set(grown["new_extents"]) == {"word", 4}
    assert grown["new_extents"][4][0] == pytest.approx(end + 20 * .016)
    shorter = edit_copy_word._resize(detail, "Invoice rate", "Invoice rat")
    cut = edit_copy_word._motion(detail, {}, PAGE, shorter)
    assert len(cut["new_origins"]) == 11 and cut["new_end"] == pytest.approx(end - 8.896)
    assert set(cut["old_extents"]) == {"word", 3} and set(cut["new_extents"]) == {"word"}
    assert cut["rect_shift"] < -7 and cut["new_extents"]["word"][2] < grown["old_extents"]["word"][2]
    # The whole word replaced: nothing of it is retained, the prefix keeps every origin, and each
    # removed and each inserted letter carries its own predicted extent.
    whole = edit_copy_word._resize(detail, "Invoice rate", "Invoice draft")
    swapped = edit_copy_word._motion(detail, {}, PAGE, whole)
    assert len(swapped["new_origins"]) == 13 and swapped["shifts"] == []
    assert swapped["new_origins"][:8] == pytest.approx(origins[:8])
    assert swapped["new_origins"][8] == pytest.approx(origins[8])
    assert swapped["new_end"] == pytest.approx(end + 278 * .016) and swapped["rect_shift"] > 4
    assert set(swapped["old_extents"]) == {"word", 0, 1, 2, 3}
    assert set(swapped["new_extents"]) == {"word", 0, 1, 2, 3, 4}
    # "draft" is d r a f t: the t starts after 556 + 333 + 556 + 278 units from the word's start.
    assert swapped["new_extents"][4][0] == pytest.approx(origins[8] + (556 + 333 + 556 + 278 + 20) * .016)
    # Each proof refuses on its own for a longer word.
    with pytest.raises(ValueError, match="too small"):
        edit_copy_word._motion(_resizable(neighbor_left=145.0), {}, PAGE,
                               edit_copy_word._resize(_resizable(neighbor_left=145.0), "Invoice rate",
                                                      "Invoice rated"))
    with pytest.raises(ValueError, match="page edge"):
        edit_copy_word._motion(detail, {}, SimpleNamespace(crop=(0.0, 0.0, 150.0, 841.861)), longer)
    clipped = _resizable(clip=(0.0, 0.0, 146.0, 842.0))
    with pytest.raises(ValueError, match="clip"):
        edit_copy_word._motion(clipped, {}, PAGE,
                               edit_copy_word._resize(clipped, "Invoice rate", "Invoice rated"))
    blocked = _resizable(band=[(edit_copy_word.raw.FPDF_PAGEOBJ_PATH, (146.0, 676.0, 166.0, 690.0))])
    with pytest.raises(ValueError, match="lies where"):
        edit_copy_word._motion(blocked, {}, PAGE, edit_copy_word._resize(blocked, "Invoice rate",
                                                                        "Invoice rated"))
    # The same obstruction is not in the way of a word that does not grow past it.
    assert edit_copy_word._motion(blocked, {}, PAGE, edit_copy_word._resize(blocked, "Invoice rate",
                                                                           "Invoice rat"))["new_end"] < end
    # A TJ number before the word (not inside it) is retained and part of every later origin.
    spaced = _resizable()
    spaced["shape"] = (b"I", 2.0, b"nvoice ", 15.0, b"rate")
    spaced["slots"] = [{**slot, "string_pos": 4, "offset": number} for number, slot in enumerate(spaced["slots"])]
    spaced_origins, spaced_end = edit_copy_word._pen(spaced)
    assert spaced_end == pytest.approx(end - 15 * .016)
    plan = edit_copy_word._resize(spaced, "Invoice rate", "Invoice rated")
    assert plan["shape"] == (b"I", 2.0, b"nvoice ", 15.0, b"rated")
    moved = edit_copy_word._motion(spaced, {}, PAGE, plan)
    assert moved["new_origins"][:12] == pytest.approx(spaced_origins)
    assert moved["new_origins"][12] == pytest.approx(spaced_end)
    assert moved["new_end"] == pytest.approx(spaced_end + 8.896)


def test_resized_instruction_changes_only_the_last_strings_trailing_word():
    detail = _resizable()
    longer = edit_copy_word._resize(detail, "Invoice rate", "Invoice rated")
    shorter = edit_copy_word._resize(detail, "Invoice rate", "Invoice rat")
    operator = pikepdf.Operator("TJ")
    source = pikepdf.ContentStreamInstruction(
        [pikepdf.Array([String(b"I"), 2, String(b"nvoice rate")])], operator)
    changed = edit_copy_word._resize_instruction(source, detail, longer)
    items = list(changed.operands[0])
    assert (bytes(items[0]), float(items[1]), bytes(items[2])) == (b"I", 2.0, b"nvoice rated")
    items = list(edit_copy_word._resize_instruction(source, detail, shorter).operands[0])
    assert (bytes(items[0]), float(items[1]), bytes(items[2])) == (b"I", 2.0, b"nvoice rat")
    assert bytes(list(source.operands[0])[2]) == b"nvoice rate"
    # The whole word replaced: only its bytes change, the "I", the number and "nvoice " are carried over.
    for replacement, expected in (("Invoice draft", b"nvoice draft"), ("Invoice ate", b"nvoice ate"),
                                  ("Invoice d", b"nvoice d")):
        plan = edit_copy_word._resize(detail, "Invoice rate", replacement)
        items = list(edit_copy_word._resize_instruction(source, detail, plan).operands[0])
        assert len(items) == 3 and (bytes(items[0]), float(items[1]), bytes(items[2])) == (b"I", 2.0, expected)
    for items in ([String(b"I"), 2, String(b"nvoice rite")],       # not the word the listing saw
                  [String(b"I"), 2, String(b"nvoice rate"), 3],    # a number after the word
                  [String(b"I"), 2, String(b"nvoice rate"), String(b"")]):  # another string after it
        stale = pikepdf.ContentStreamInstruction([pikepdf.Array(items)], operator)
        with pytest.raises(ValueError, match="source drawing instruction changed"):
            edit_copy_word._resize_instruction(stale, detail, longer)
    plain = _resizable()
    plain["slots"] = [{**slot, "string_pos": None} for slot in plain["slots"]]
    shown = pikepdf.ContentStreamInstruction([String(b"Invoice rate")], pikepdf.Operator("Tj"))
    assert bytes(edit_copy_word._resize_instruction(shown, plain, shorter).operands[0]) == b"Invoice rat"
    with pytest.raises(ValueError, match="source drawing instruction changed"):
        edit_copy_word._resize_instruction(source, plain, longer)


def test_only_a_final_word_wholly_inside_the_last_string_can_take_a_length_change():
    detail = _resizable()
    info = {"boxes": dict(detail["glyph_boxes"]), "letters": dict(detail["letters"])}
    entry = {"shape": (b"I", 2.0, b"nvoice rate"), "strings": [(0, b"I"), (2, b"nvoice rate")]}
    letters = edit_copy_word._appendable(entry, info, detail["slots"])
    assert "d" in letters and " " not in letters and letters == sorted(letters)
    # A TJ number inside the word splits it over two strings.
    split = {"shape": (b"I", 2.0, b"nvoice r", 15.0, b"ate"),
             "strings": [(0, b"I"), (2, b"nvoice r"), (4, b"ate")]}
    slots = [{**slot, "string_pos": 2 if number == 0 else 4, "offset": 7 if number == 0 else number - 1}
             for number, slot in enumerate(detail["slots"])]
    assert edit_copy_word._appendable(split, info, slots) == []
    # A number after the last string leaves the word short of the end of the run.
    trailing = {"shape": (b"I", 2.0, b"nvoice rate", 5.0), "strings": [(0, b"I"), (2, b"nvoice rate")]}
    assert edit_copy_word._appendable(trailing, info, detail["slots"]) == []
    # A word that is not the end of its string, an unproven letter and a missing outline box all refuse.
    early = [{**slot, "offset": slot["offset"] - 1} for slot in detail["slots"]]
    assert edit_copy_word._appendable(entry, info, early) == []
    unproven = {**info, "letters": {k: v for k, v in info["letters"].items() if k != "a"}}
    assert edit_copy_word._appendable(entry, unproven, detail["slots"]) == []
    boxless = {**info, "boxes": {k: v for k, v in info["boxes"].items() if k != ord("t")}}
    assert edit_copy_word._appendable(entry, boxless, detail["slots"]) == []
    assert edit_copy_word._appendable(entry, {**info, "boxes": {}}, detail["slots"]) == []


def test_advertised_length_limits_are_a_ceiling_from_the_real_room():
    detail = _resizable()
    decoded = {"word": "rate", "start": 8, "appendable": detail["length"]["letters"]}
    info = {"letters": detail["letters"]}
    entry = {"size": 16.0}

    def fit(left):
        return {"neighbor": {"bounds": (left, 679.0, left + 75.0, 694.0)}, "end": 139.472}

    # The narrowest letter, i, is 222 units (3.552 pt). The word starts at 111.904 pt and no new word
    # may end within 6 pt of the neighbor, so (244 - 6 - 111.904) / 3.552 allows 35 letters, which the
    # word-size limit of 32 caps.
    wide = edit_copy_word._length_option(entry, info, decoded, fit(244.0), PAGE)
    assert wide == {"letters": detail["length"]["letters"], "min": 1, "max": edit_copy_word.MAX_WORD}
    # The whole word may be replaced, so the ceiling counts from where the word starts: with the
    # neighbor at 147, (147 - 6 - 111.904) / 3.552 allows 8 letters, the old four plus four more i.
    assert edit_copy_word._length_option(entry, info, decoded, fit(147.0), PAGE)["max"] == 8
    assert edit_copy_word._length_option(entry, info, decoded, fit(145.5), PAGE)["max"] == 7
    # A one-letter word can only become a longer one: it starts at 130.576 pt, and (147 - 6 - 130.576)
    # / 3.552 allows two letters, but when there is not room for two even of the narrowest letter,
    # nothing is offered.
    one = {**decoded, "word": "e"}
    assert edit_copy_word._length_option(entry, info, one, fit(147.0), PAGE)["max"] == 2
    assert edit_copy_word._length_option(entry, info, one, fit(143.0), PAGE) is None
    assert edit_copy_word._length_option(entry, info, {**decoded, "appendable": []}, fit(244.0), PAGE) is None


def _fake_page(detail: dict, origins: list[float], text: str) -> list:
    """Extracted characters of a page: the run, then a neighbor, a generated break and a note line."""
    return ([(ord(char), (origins[number], detail["y"])) for number, char in enumerate(text)] +
            [(ord("A"), (244.0, detail["y"])), (13, None), (ord("P"), (56.8, 646.0))])


def test_resized_extraction_expects_every_later_character_shifted_by_the_count_change(monkeypatch):
    detail = _resizable()
    detail["word_indexes"] = [8, 9, 10, 11]
    old_origins, _ = edit_copy_word._pen(detail)
    source_chars = _fake_page(detail, old_origins, "Invoice rate")

    def check(replacement, final_chars, indexes):
        resize = edit_copy_word._resize(detail, "Invoice rate", replacement)
        motion = edit_copy_word._motion(detail, {}, PAGE, resize)
        pages = {b"source": source_chars, b"final": final_chars(motion)}
        monkeypatch.setattr(edit_copy_word, "_page_chars", lambda data, index: pages[data])
        edit_copy_word._verify_resized_extraction(b"source", b"final", 0, detail, resize, motion, indexes)
        return resize, motion

    grown = lambda motion: _fake_page(detail, motion["new_origins"], "Invoice rated")
    check("Invoice rated", grown, [8, 9, 10, 11, 12])
    check("Invoice rat", lambda m: _fake_page(detail, m["new_origins"], "Invoice rat"), [8, 9, 10])
    # No letter kept: every index of the word is the new word's, and the characters after the run
    # sit one index further on at the same origins.
    check("Invoice draft", lambda m: _fake_page(detail, m["new_origins"], "Invoice draft"), [8, 9, 10, 11, 12])
    check("Invoice ate", lambda m: _fake_page(detail, m["new_origins"], "Invoice ate"), [8, 9, 10])

    def refused(replacement, final_chars, indexes, message):
        with pytest.raises(ValueError, match=message):
            check(replacement, final_chars, indexes)

    # A character after the run that moved, or one that changed, is refused at its shifted index.
    def moved(motion):
        chars = grown(motion)
        chars[-1] = (chars[-1][0], (chars[-1][1][0] + .5, chars[-1][1][1]))
        return chars

    def renamed(motion):
        chars = grown(motion)
        chars[-3] = (ord("B"), chars[-3][1])
        return chars

    def lost(motion):
        return grown(motion)[:-1]

    def misplaced(motion):
        chars = grown(motion)
        chars[12] = (ord("d"), (chars[12][1][0] + .5, chars[12][1][1]))
        return chars

    def wrong_letter(motion):
        chars = grown(motion)
        chars[12] = (ord("e"), chars[12][1])
        return chars

    def retained_moved(motion):
        chars = grown(motion)
        chars[10] = (chars[10][0], (chars[10][1][0] + .5, chars[10][1][1]))
        return chars

    refused("Invoice rated", moved, [8, 9, 10, 11, 12], "origin moved")
    refused("Invoice rated", renamed, [8, 9, 10, 11, 12], "origin moved")
    refused("Invoice rated", lost, [8, 9, 10, 11, 12], "lost or gained")
    refused("Invoice rated", misplaced, [8, 9, 10, 11, 12], "predict")
    refused("Invoice rated", wrong_letter, [8, 9, 10, 11, 12], "predict")
    refused("Invoice rated", retained_moved, [8, 9, 10, 11, 12], "origin moved")
    # The saved run must start where the source's did and be contiguous.
    refused("Invoice rated", grown, [9, 10, 11, 12, 13], "not where")
    refused("Invoice rated", grown, [8, 9, 10, 11], "not where")
    # A replaced word whose old letters are still extracted, or one that shows a letter other than the
    # requested one, is refused.
    refused("Invoice draft", lambda m: _fake_page(detail, old_origins, "Invoice rate"), [8, 9, 10, 11, 12],
            "lost or gained")

    def stayed(motion):
        chars = _fake_page(detail, motion["new_origins"], "Invoice draft")
        chars[8] = (ord("d"), (old_origins[8], chars[8][1][1]))
        chars[9] = (ord("r"), chars[9][1])
        chars[10] = (ord("x"), chars[10][1])
        return chars

    refused("Invoice draft", stayed, [8, 9, 10, 11, 12], "predict")
    # A deleted tail that is somehow still extracted leaves one character too many.
    refused("Invoice rat", lambda m: _fake_page(detail, old_origins, "Invoice rate"), [8, 9, 10],
            "lost or gained")


# ---------------------------------------------------------------------------------------------
# Initial capital of the final word (rate to Rate). The page is the Writer-style fixture above,
# plus an unrelated same-font note "Paid Rate note" that is the only place the capital R is
# embedded. The reference page is a second Writer-style page built from scratch with the
# corrected word, never derived from the code under test. No client file is used.
# ---------------------------------------------------------------------------------------------

CAPITAL_BASE = BASE_TEXT + " Rate"
CAPITAL_NOTE = "Paid Rate note"
# R (722) replaces r (333): a, t and e move right by 389 units at 16 pt.
CAPITAL_SHIFT = 389 * .016


def _capital_page(path: Path, **options) -> None:
    _fit_page(path, **{"base_text": CAPITAL_BASE, "note": CAPITAL_NOTE, **options})


def _ambiguous_label(letter: str):
    """A second code that /ToUnicode also labels with this letter."""
    def mutate(pdf, font, codes) -> None:
        _write_labels(font, {**_read_labels(font), 0xfe: letter})
    return mutate


def _offered_lowercase(target: dict) -> set[str]:
    found = _fit_offered(target) | {x for options in target.get("replacementLetters", {}).values()
                                    for x in options}
    return found | set(target.get("lengthChange", {}).get("letters", []))


def test_initial_capital_matches_writers_own_corrected_line(tmp_path):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    _capital_page(source)
    _capital_page(reference, lower="Invoice Rate")
    original = source.read_bytes()

    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    assert upper["id"] != lower["id"] and lower["rect"][1] > upper["rect"][1]
    for target in (upper, lower):
        assert target["fitQualified"] is True and target["initialCapital"] == "R"
        assert target["replaceOnly"] is True and target["originalFont"].endswith("+LiberationSans")
        # The capital is its own offer: no lowercase option can ever carry it.
        assert not {letter for letter in _offered_lowercase(target) if letter != letter.lower()}
        # The lowercase workflows are exactly as they were.
        assert "d" in target["fitLetters"]["r"] and "e" in target["replacementLetters"]["a"]
        assert "lengthChange" in target
        for forbidden in ("fontStrategy", "sourceFont", "replacementFont", "originalFontDigit"):
            assert forbidden not in target
    # The explicit substitution listing is a separate choice and never offers it.
    assert _word_targets(_list(source, fontStrategy="substitute-vera")) == []

    # The default original-font preview of the lower row's capital.
    spec = _spec(source, listing, lower, "Invoice Rate")
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Invoice rate" and preview["after"] == "Invoice Rate"
    assert preview["originalFontWord"] is True and preview["fitQualified"] is True
    for absent in ("fontStrategy", "initialCapital", "lengthChanged"):
        assert absent not in preview
    assert preview["beforeImage"] != preview["afterImage"]
    # A lowercase preview of the same row is a different, still available edit.
    lowercase = edit_copy_preview(_spec(source, listing, lower, "Invoice date"))
    assert lowercase["after"] == "Invoice date" and lowercase["previewId"] != preview["previewId"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".pdf" and "-base" not in p.name) == [
        "reference.pdf", "source.pdf"]

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"] and applied["fitQualified"] is True
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert output != source and source.read_bytes() == original

    # One drawing instruction differs: the first word byte only; every TJ number is intact.
    before_ops, after_ops = _instructions(source), _instructions(output)
    differing = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(differing) == 1
    old, new = _items(source, differing[0]), _items(output, differing[0])
    assert [kind for kind, _ in old] == [kind for kind, _ in new]
    assert [v for k, v in old if k == "n"] == [v for k, v in new if k == "n"] == [float(PREFIX_ADJUSTMENT)]
    old_bytes = b"".join(v for k, v in old if k == "s")
    new_bytes = b"".join(v for k, v in new if k == "s")
    assert [i for i, (a, b) in enumerate(zip(old_bytes, new_bytes)) if a != b] == [8]
    codes = _regular_codes(source)
    assert new_bytes[8] == codes["R"] and old_bytes[8] == codes["r"]
    assert _font_digests(output) == _font_digests(source)

    # Pixel for pixel the page Writer itself writes for the corrected line, and nothing else moved.
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    assert ImageChops.difference(_render(output, 1), _render(source, 1)).getbbox() is None
    after_page, before_page = _render(output, 0), _render(source, 0)
    delta = ImageChops.difference(after_page, before_page).getbbox()
    assert delta is not None
    assert (delta[0] >= LOWER_WORD[0] and delta[2] <= LOWER_WORD[2] + 20 and
            delta[1] >= LOWER_WORD[1] and delta[3] <= LOWER_WORD[3])
    for box in (LOWER_NEIGHBOR, UPPER_LINE):
        assert ImageChops.difference(_crop(after_page, box), _crop(before_page, box)).getbbox() is None
        assert ImageChops.invert(_crop(before_page, box)).getbbox() is not None

    # Same extracted characters at the same origins as Writer's own page; only the glyphs after the
    # capital move, each by the advance difference, and the baseline never moves.
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert len(edited_chars) == len(reference_chars) == len(source_chars)
    assert [c for c, _ in edited_chars] == [c for c, _ in reference_chars] != [c for c, _ in source_chars]
    for (_, here), (_, there) in zip(edited_chars, reference_chars):
        assert (here is None) == (there is None)
        assert here is None or (abs(here[0] - there[0]) < .01 and abs(here[1] - there[1]) < .01)
    for (_, here), (_, there) in zip(edited_chars, source_chars):
        assert here is None or abs(here[1] - there[1]) < .01
    moved = [here[0] - there[0] for (_, here), (_, there) in zip(edited_chars, source_chars)
             if here is not None and abs(here[0] - there[0]) >= .01]
    assert moved == pytest.approx([CAPITAL_SHIFT] * 3, abs=.01)
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler(output, 1, tmp_path / "po"),
                                     _poppler(reference, 1, tmp_path / "pr")).getbbox() is None

    # Occurrence: the lower row changed, the upper one did not, and the unrelated note is untouched.
    placed = _placement(output)
    assert len(placed.get("Invoice Rate", [])) == 1 and len(placed.get("Invoice rate", [])) == 1
    assert abs(placed["Invoice rate"][0] - upper["rect"][1]) < 2e-3
    assert abs(placed["Invoice Rate"][0] - lower["rect"][1]) < 2e-3
    assert len(placed.get(CAPITAL_NOTE, [])) == 1

    # The saved copy no longer ends in a lowercase word, so it offers no new edit of that run.
    again = _list(output)
    assert _phrase(again, "Invoice Rate") == [] and len(_phrase(again, "Invoice rate")) == 1

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Invoice rate" and record["after"] == "Invoice Rate"
        assert record["targetId"] == lower["id"] and record["parentSha256"] == listing["sha256"]
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]


@pytest.mark.parametrize("name, options", [
    ("missing", {"base_text": BASE_TEXT, "note": "Paid draft note"}),
    ("ambiguous", {"mutate": _ambiguous_label("R")}),
    ("mislabeled", {"mutate": _swap_labels("R", "P")}),
    ("no-neighbor", {"neighbor": False}),
    ("close-neighbor", {"neighbor_x": 142.0}),
])
def test_a_missing_ambiguous_or_unqualified_capital_is_never_offered_and_is_refused(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _capital_page(source, **options)
    if name == "missing":
        assert "R" not in _regular_codes(source)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    for target in (upper, lower):
        assert "initialCapital" not in target
    spec = _spec(source, listing, lower, "Invoice Rate")
    for call in (edit_copy_preview, edit_copy_apply):
        extra = {} if call is edit_copy_preview else {"previewId": "0" * 64, "output": str(tmp_path / "never.pdf")}
        with pytest.raises(ValueError, match="no verified"):
            call({**spec, **extra})
    assert not (tmp_path / "never.pdf").exists()
    # The lowercase, equal-width option beside it is untouched.
    assert edit_copy_preview({**spec, "replacement": "Invoice rete"})["after"] == "Invoice rete"


@pytest.mark.parametrize("replacement, message", [
    ("Invoice RATE", "final lowercase word"),
    ("Invoice RAte", "final lowercase word"),
    ("Invoice rAte", "final lowercase word"),
    ("Invoice raTe", "final lowercase word"),
    ("Invoice Rete", "final lowercase word"),
    ("Invoice Date", "final lowercase word"),
    ("Invoice Pate", "final lowercase word"),
    ("invoice Rate", "final lowercase word"),
    ("INVOICE Rate", "final lowercase word"),
    ("Invoice Rates", "final lowercase word"),
    ("Invoice Rat", "final lowercase word"),
    ("Invoice  Rate", "final lowercase word"),
    ("Invoice R", "final lowercase word"),
])
def test_only_the_initial_capital_alone_is_ever_accepted(tmp_path, replacement, message):
    source = tmp_path / "source.pdf"
    _capital_page(source)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    assert lower["initialCapital"] == "R"
    spec = _spec(source, listing, lower, replacement)
    with pytest.raises(ValueError, match=message):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match=message):
        edit_copy_apply({**spec, "previewId": "0" * 64, "output": str(tmp_path / "never.pdf")})
    assert not (tmp_path / "never.pdf").exists()
    # The accepted capital is still available beside the refusal.
    assert edit_copy_preview({**spec, "replacement": "Invoice Rate"})["after"] == "Invoice Rate"


def test_a_capital_that_leaves_too_little_clear_space_is_refused(tmp_path):
    source = tmp_path / "tight.pdf"
    # About 7.5 pt of clear space: enough to qualify the line, not to absorb 6.2 pt of widening.
    _capital_page(source, neighbor_x=147.0)
    listing = _list(source)
    lower = _phrase(listing, "Invoice rate")[1]
    assert lower["fitQualified"] is True and lower["initialCapital"] == "R"
    spec = _spec(source, listing, lower, "Invoice Rate")
    with pytest.raises(ValueError, match="too small"):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match="too small"):
        edit_copy_apply({**spec, "previewId": "0" * 64, "output": str(tmp_path / "never.pdf")})
    assert not (tmp_path / "never.pdf").exists()
    assert edit_copy_preview({**spec, "replacement": "Invoice rete"})["after"] == "Invoice rete"


@pytest.mark.parametrize("name, options", [
    ("later-right", {"extra": lambda r, b, rc, bc: "q\n0 g\n146 676 20 14 re f\nQ\n"}),
    ("earlier-right", {"prelude": "q\n0.9 g\n146 676 20 14 re f\nQ\n"}),
    ("earlier-left", {"prelude": "q\n0.9 g\n100 676 14 14 re f\nQ\n"}),
])
def test_objects_in_the_swept_band_refuse_a_capital_in_either_paint_order(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _capital_page(source, **options)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    spec = _spec(source, listing, lower, "Invoice Rate")
    with pytest.raises(ValueError, match="lies where"):
        edit_copy_preview(spec)
    # The upper row has nothing in its band, and the lowercase option stays available beside it.
    assert edit_copy_preview(_spec(source, listing, upper, "Invoice Rate"))["fitQualified"] is True
    assert "fitQualified" not in edit_copy_preview({**spec, "replacement": "Invoice rete"})


def test_capital_preview_token_binds_occurrence_replacement_and_output(tmp_path):
    source = tmp_path / "source.pdf"
    _capital_page(source)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice rate")
    spec = _spec(source, listing, lower, "Invoice Rate")
    preview = edit_copy_preview(spec)
    assert edit_copy_preview(_spec(source, listing, upper, "Invoice Rate"))["previewId"] != preview["previewId"]
    assert edit_copy_preview({**spec, "replacement": "Invoice date"})["previewId"] != preview["previewId"]
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**_spec(source, listing, upper, "Invoice Rate"), "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**spec, "replacement": "Invoice date", "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    assert not (tmp_path / "wrong.pdf").exists()
    original = source.read_bytes()
    with pytest.raises(FileExistsError, match="new filename"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(source)})
    assert source.read_bytes() == original


def test_capital_proof_has_its_own_reference_table_and_never_proves_lowercase(tmp_path):
    _need_fonts()
    reference = edit_copy_glyphs._load_letter_reference(REGULAR)
    assert reference is not None and "R" in reference.capitals
    assert set(reference.capitals) <= set(edit_copy_glyphs.CAPITALS)
    assert not set(reference.letters) & set(reference.capitals)
    assert reference.capitals["R"][1] != reference.letters["r"][1]
    assert len({outline for outline, _ in reference.capitals.values()}) == len(reference.capitals)

    source = tmp_path / "source.pdf"
    _capital_page(source)
    with pikepdf.open(source) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(f for _, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        program = regular.FontDescriptor.FontFile2.read_bytes()
        labels = _read_labels(regular)
        first = int(regular.FirstChar)
        widths = [float(width) for width in regular.Widths]
    codes = {char: code for code, char in labels.items()}
    capital_codes = {code: char for code, char in labels.items() if char.isupper()}
    lower_codes = {code: char for code, char in labels.items() if char.islower()}
    assert {"I", "P", "R"} <= set(capital_codes.values())
    proven = edit_copy_glyphs.verified_capital_codes(program, capital_codes, first, widths)
    assert set(proven) == set(capital_codes) and proven[codes["R"]] == reference.capitals["R"][1]
    # Each proof is its own: lowercase codes never prove as capitals, nor capitals as lowercase.
    assert edit_copy_glyphs.verified_capital_codes(program, lower_codes, first, widths) == {}
    assert edit_copy_glyphs.verified_letter_codes(program, capital_codes, first, widths) == {}
    assert codes["r"] in edit_copy_glyphs.verified_letter_codes(program, lower_codes, first, widths)
    # A label that names another capital's glyph, or a /Widths entry that disagrees, proves nothing.
    assert edit_copy_glyphs.verified_capital_codes(program, {codes["R"]: "P"}, first, widths) == {}
    wrong = list(widths)
    wrong[codes["R"] - first] += 5
    assert codes["R"] not in edit_copy_glyphs.verified_capital_codes(program, capital_codes, first, wrong)
    boxes = edit_copy_glyphs.glyph_boxes(program, [codes["R"], codes["r"]])
    assert boxes[codes["R"]][3] > boxes[codes["r"]][3] > 0 and boxes[codes["R"]][2] > boxes[codes["r"]][2]


def _capital_detail() -> dict:
    detail = _synthetic()
    detail["letters"] = {char: (ord(char), float(width), width * 2) for char, width in WIDTHS.items()}
    detail["slots"] = [{"code": ord(char), "letter": char} for char in "rate"]
    detail["fit_letters"] = {}
    detail["capital"] = "R"
    detail["capitals"] = {"R": (ord("R"), 722.0, 1444)}
    detail["widths"][ord("R") - detail["first"]] = 722.0
    detail["glyph_boxes"][ord("R")] = (20.0, 0.0, 700.0, 700.0)
    return detail


def test_requested_capital_must_be_the_offered_initial_letter_with_the_whole_fit_proof():
    detail = _capital_detail()
    codes, wider = edit_copy_word._new_codes(detail, "Invoice rate", "Invoice Rate")
    assert codes == {0: ord("R")} and wider is True
    origins, end = edit_copy_word._pen(detail)
    widened = edit_copy_word._motion(detail, codes, PAGE)
    assert widened["shifts"] == pytest.approx([0.0] + [CAPITAL_SHIFT] * 3)
    assert widened["new_end"] == pytest.approx(end + CAPITAL_SHIFT) and widened["rect_shift"] > 0
    assert widened["new_extents"][0][0] == pytest.approx(origins[8] + 20 * .016)
    with pytest.raises(ValueError, match="too small"):
        edit_copy_word._motion({**_capital_detail(), **{"fit": _synthetic(neighbor_left=145.0)["fit"]}},
                               codes, PAGE)
    # Anything but the offered capital alone is the old refusal.
    for wrong in ("Invoice RATE", "Invoice Rete", "Invoice Date", "Invoice rAte", "Invoice rate"):
        with pytest.raises(ValueError, match="final lowercase word|advance|changes the selected"):
            edit_copy_word._new_codes(detail, "Invoice rate", wrong)
    # Not offered, offered for another letter, no fit evidence, or no proven capital or box: refused.
    for name, change in (("not offered", {"capital": None}), ("another", {"capital": "D"}),
                         ("no fit", {"fit": None}), ("no capital", {"capitals": {}}),
                         ("no box", {"glyph_boxes": {k: v for k, v in detail["glyph_boxes"].items()
                                                     if k != ord("R")}}),
                         ("same code", {"capitals": {"R": (ord("r"), 722.0, 1444)}}),
                         ("unproven lowercase", {"letters": {}})):
        with pytest.raises(ValueError, match="no verified|advance"):
            edit_copy_word._new_codes({**detail, **change}, "Invoice rate", "Invoice Rate")
