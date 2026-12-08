"""Original-font final-word correction: structure, proofs, refusals, occurrences and restore.

Fixtures reproduce an ordinary Writer-style page (one content stream, a neutral
full-page clip, separate q/rg/BT/Td/Tf/TJ/ET/Q blocks) with the freely bundled
LiberationSans font. The acceptance page has the same phrase twice, once high and once
low on the page, plus a third run ("Paid draft") that already embeds the letters d and
a. No file from any client or source document is used.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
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

from workpaper_engine import edit_copy, edit_copy_digit, edit_copy_glyphs, edit_copy_word
from workpaper_engine.edit_copy import (
    edit_copy_apply, edit_copy_preview, edit_copy_targets, read_edit_provenance,
)
from workpaper_engine.edit_copy_restore import restore_edit_copy
from workpaper_engine.geometry import page_geom

FONTS = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
REGULAR, BOLD = FONTS / "LiberationSans-Regular.ttf", FONTS / "LiberationSans-Bold.ttf"
CLIP = "0 0.028 595.219 841.833 re W* n"
UPPER_Y, LOWER_Y = 738.311, 600.0
BASE_TEXT = "Invoice note Paid draft"


def _need_fonts() -> None:
    if not REGULAR.exists() or not BOLD.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerWordRegular", str(REGULAR)))
    pdfmetrics.registerFont(TTFont("LedgerWordBold", str(BOLD)))


def _read_labels(font) -> dict[int, str]:
    return edit_copy._simple_to_unicode(font.ToUnicode.read_bytes().decode("latin-1"))


def _codes(font) -> dict[str, int]:
    return {char: code for code, char in _read_labels(font).items()}


def _write_labels(font, mapping: dict[int, str]) -> None:
    """Replace the font's /ToUnicode with a standalone bfchar map whose count matches its entries."""
    lines = [f"<{code:02x}> <{ord(char):04x}>" for code, char in sorted(mapping.items())]
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            "1 begincodespacerange <00> <ff> endcodespacerange\n"
            f"{len(lines)} beginbfchar\n" + "\n".join(lines) + "\nendbfchar\nendcmap\n")
    font.ToUnicode.write(cmap.encode("ascii"))


def _without_letter(letter: str):
    """The synthetic fixture's map genuinely lacks this letter."""
    def mutate(pdf, font, codes) -> None:
        _write_labels(font, {code: char for code, char in _read_labels(font).items() if char != letter})
        assert letter not in _read_labels(font).values()
    return mutate


def _swap_labels(first: str, second: str):
    """A /ToUnicode that names each of two letters' codes with the other's letter."""
    def mutate(pdf, font, codes) -> None:
        swapped = {code: second if char == first else first if char == second else char
                   for code, char in _read_labels(font).items()}
        _write_labels(font, swapped)
    return mutate


def _unequal_width(letter: str):
    def mutate(pdf, font, codes) -> None:
        font.Widths[codes[letter] - int(font.FirstChar)] = 600
    return mutate


def _ambiguous(letter: str):
    """A second code that /ToUnicode also labels with this letter."""
    def mutate(pdf, font, codes) -> None:
        _write_labels(font, {**_read_labels(font), 0xfe: letter})
    return mutate


def _drop_final_restore(pdf, font, codes) -> None:
    page = pdf.pages[0].obj
    page.Contents = pdf.make_stream(page.Contents.read_bytes().rstrip()[:-1])


def _hex(codes: dict[str, int], text: str) -> str:
    return "<" + "".join(f"{codes[char]:02x}" for char in text) + ">"


def _split(codes: dict[str, int], text: str, gap: int = 1) -> str:
    """The lower run as Writer might draw it: the word spread over strings, with TJ adjustments.

    `gap` is the adjustment before the second word letter (positive pulls that letter left).
    """
    assert len(text) == 12
    return (f"[{_hex(codes, text[:9])} {gap} {_hex(codes, text[9])} -2 {_hex(codes, text[10])} "
            f"1 {_hex(codes, text[11])}]")


def _block(font: str, size, x, y, body: str, *, inside: str = "", position: str | None = None,
           show: str = "TJ") -> str:
    place = position if position is not None else f"{x} {y} Td"
    return f"q\n0 0 0 rg\nBT\n{place}\n/{font} {size} Tf\n{inside}{body} {show}\nET\nQ\n"


def _page(path: Path, *, upper="Invoice note", lower="Invoice note", clip=CLIP, prelude="",
          extra=None, mutate=None, upper_y=UPPER_Y, lower_y=LOWER_Y, gap=1, **block) -> None:
    """A page shaped like Writer's untagged export with the same phrase high and low."""
    _need_fonts()
    base = path.with_name(path.stem + "-base.pdf")
    canvas = Canvas(str(base), pagesize=(595.247, 841.861), invariant=1)
    canvas.setFont("LedgerWordRegular", 12)
    canvas.drawString(40, 700, BASE_TEXT)
    canvas.setFont("LedgerWordBold", 16)
    canvas.drawString(40, 650, "HEADING")
    canvas.showPage()
    canvas.setFont("LedgerWordRegular", 12)
    canvas.drawString(40, 700, "Untouched control note")
    canvas.save()
    with pikepdf.open(base) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        bold = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans-Bold"))
        rc, bc = _codes(fonts[regular]), _codes(fonts[bold])
        r, b = regular.lstrip("/"), bold.lstrip("/")
        content = f"0.1 w\nq\n{clip}\n{prelude}"
        content += _block(b, 16.1, 56.8, 790.0, f"[{_hex(bc, 'HEADING')}]")
        content += _block(r, 12, 56.8, upper_y, f"[{_hex(rc, upper)}]", **block)
        content += _block(r, 12, 56.8, lower_y, _split(rc, lower, gap), **block)
        content += _block(r, 12, 56.8, 500.0, f"[{_hex(rc, 'Paid draft')}]")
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


def _render(path: Path, index: int) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        return document[index].render(scale=2).to_pil().convert("RGB")


def _poppler(path: Path, page: int, stem: Path) -> Image.Image:
    subprocess.run(["pdftoppm", "-r", "100", "-f", str(page), "-l", str(page), "-png", "-singlefile",
                    str(path), str(stem)], check=True, capture_output=True)
    return Image.open(str(stem) + ".png").convert("RGB")


def _poppler_words(path: Path) -> list[str]:
    done = subprocess.run(["pdftotext", "-bbox", "-f", "1", "-l", "1", str(path), "-"], check=True,
                          capture_output=True, text=True)
    return re.findall(r"<word [^>]*>[^<]*</word>", done.stdout)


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


def _lower_only(path: Path, upper_y: float, lower_y: float) -> bool:
    """The acceptance check: the lower phrase says date, the upper one still says note."""
    placed = _placement(path)
    # A glyph's own box can move a run's reported top by a fraction of a point; the two
    # occurrences are far more than that apart.
    return (len(placed.get("Invoice date", [])) == 1 and len(placed.get("Invoice note", [])) == 1 and
            abs(placed["Invoice date"][0] - lower_y) < 2e-3 and abs(placed["Invoice note"][0] - upper_y) < 2e-3)


def test_lower_phrase_final_word_is_corrected_and_the_upper_duplicate_stays(tmp_path):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference, upper_only = tmp_path / "reference.pdf", tmp_path / "upper-only.pdf"
    _page(source)
    _page(reference, lower="Invoice date")
    _page(upper_only, upper="Invoice date")
    original = source.read_bytes()

    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice note")
    assert upper["id"] != lower["id"] and lower["rect"][1] > upper["rect"][1]
    for target in (upper, lower):
        assert target["replaceOnly"] is True and target["originalFont"].endswith("+LiberationSans")
        assert "d" in target["replacementLetters"]["n"] and "a" in target["replacementLetters"]["o"]
        assert "n" not in target["replacementLetters"]["n"] and "t" not in target["replacementLetters"]["n"]
        assert "originalFontDigit" not in target and "replacementDigits" not in target
        for forbidden in ("fontStrategy", "sourceFont", "replacementFont"):
            assert forbidden not in target
    assert [t["id"] for t in _list(source)["targets"]] == [t["id"] for t in listing["targets"]]
    # The explicit substitution listing is a separate choice and never offers this option.
    opt_in = _list(source, fontStrategy="substitute-vera")
    assert _word_targets(opt_in) == []
    assert {upper["id"], lower["id"]}.isdisjoint({t["id"] for t in opt_in["targets"]})

    spec = _spec(source, listing, lower)
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Invoice note" and preview["after"] == "Invoice date"
    assert preview["originalFontWord"] is True and "fontStrategy" not in preview
    assert preview["beforeImage"] != preview["afterImage"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".pdf" and "-base" not in p.name) == [
        "reference.pdf", "source.pdf", "upper-only.pdf"]

    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output),
                               "actor": "agent"})
    assert applied["previewId"] == preview["previewId"]
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # Exactly one drawing instruction differs: only the two changed letter bytes, adjustments intact.
    before_ops, after_ops = _instructions(source), _instructions(output)
    changed = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(changed) == 1
    old, new = _items(source, changed[0]), _items(output, changed[0])
    assert [kind for kind, _ in old] == [kind for kind, _ in new]
    assert [value for kind, value in old if kind == "n"] == [value for kind, value in new if kind == "n"]
    assert [len(value) for kind, value in old if kind == "s"] == [len(value) for kind, value in new if kind == "s"]
    old_bytes = b"".join(value for kind, value in old if kind == "s")
    new_bytes = b"".join(value for kind, value in new if kind == "s")
    assert [i for i, (a, b) in enumerate(zip(old_bytes, new_bytes)) if a != b] == [8, 9]
    assert _font_digests(output) == _font_digests(source)

    # Same page as a Writer-style document written with the lower phrase corrected, pixel for pixel.
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    assert ImageChops.difference(_render(output, 1), _render(source, 1)).getbbox() is None
    assert ImageChops.difference(_render(output, 0), _render(source, 0)).getbbox() is not None
    # Same extracted characters at the same glyph origins as the reference.
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert len(edited_chars) == len(reference_chars) == len(source_chars)
    assert [c for c, _ in edited_chars] == [c for c, _ in reference_chars]
    assert [c for c, _ in edited_chars] != [c for c, _ in source_chars]
    assert [i for i, ((a, _), (b, _)) in enumerate(zip(edited_chars, source_chars)) if a != b] == [
        i for i, ((a, _), (b, _)) in enumerate(zip(reference_chars, source_chars)) if a != b]
    for compared in (reference_chars, source_chars):
        for (_, here), (_, there) in zip(edited_chars, compared):
            assert (here is None) == (there is None)
            assert here is None or (abs(here[0] - there[0]) < .01 and abs(here[1] - there[1]) < .01)
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler(output, 1, tmp_path / "po"),
                                     _poppler(reference, 1, tmp_path / "pr")).getbbox() is None
        assert ImageChops.difference(_poppler(output, 2, tmp_path / "po2"),
                                     _poppler(source, 2, tmp_path / "ps2")).getbbox() is None
    if shutil.which("pdftotext"):
        assert _poppler_words(output) == _poppler_words(reference) != _poppler_words(source)

    # Occurrence: the lower phrase changed and the upper one did not.
    assert _lower_only(output, upper["rect"][1], lower["rect"][1])
    assert _lower_only(reference, upper["rect"][1], lower["rect"][1])
    counts = {phrase: len(places) for phrase, places in _placement(output).items()}
    assert counts == {phrase: len(places) for phrase, places in _placement(upper_only).items()}
    assert counts["Invoice date"] == counts["Invoice note"] == 1
    assert _placement(upper_only)["Invoice date"] != _placement(output)["Invoice date"]
    assert not _lower_only(upper_only, upper["rect"][1], lower["rect"][1])
    assert ImageChops.difference(_render(output, 0), _render(upper_only, 0)).getbbox() is not None
    assert [t["rect"] for t in _phrase(_list(output), "Invoice note")] == [upper["rect"]]

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == "Invoice note" and record["after"] == "Invoice date"
        assert record["targetId"] == lower["id"] and record["parentSha256"] == listing["sha256"]
        assert record["actor"] == "agent"
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]

    # The edited copy offers the new run on the same terms.
    assert [t["text"] for t in _phrase(_list(output), "Invoice date")] == ["Invoice date"]


def test_the_upper_occurrence_can_be_corrected_on_its_own(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "edited.pdf"
    upper_only = tmp_path / "upper-only.pdf"
    _page(source)
    _page(upper_only, upper="Invoice date")
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice note")
    spec = _spec(source, listing, upper)
    edit_copy_apply({**spec, "previewId": edit_copy_preview(spec)["previewId"], "output": str(output)})
    assert ImageChops.difference(_render(output, 0), _render(upper_only, 0)).getbbox() is None
    assert not _lower_only(output, upper["rect"][1], lower["rect"][1])
    assert _placement(output)["Invoice note"] == [pytest.approx(lower["rect"][1], abs=1e-4)]


def test_unequal_advance_and_missing_glyph_are_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source, mutate=_without_letter("z"))
    listing = _list(source)
    lower = _phrase(listing, "Invoice note")[1]
    assert "z" not in {x for options in lower["replacementLetters"].values() for x in options}
    spec = _spec(source, listing, lower)
    assert edit_copy_preview(spec)["after"] == "Invoice date"
    # r (333) is embedded and verified, but its advance differs from n (556).
    with pytest.raises(ValueError, match="advance"):
        edit_copy_preview({**spec, "replacement": "Invoice rate"})
    # z was never embedded, so it cannot be added.
    with pytest.raises(ValueError, match="no verified"):
        edit_copy_preview({**spec, "replacement": "Invoice zone"})
    assert "r" not in lower["replacementLetters"]["n"]


@pytest.mark.parametrize("wrong, message", [
    ("Invoice note", "changes the selected text"),
    ("Invoice dat", "final lowercase word"),
    ("Invoice dates", "final lowercase word"),
    ("Invoice Date", "final lowercase word"),
    ("Invoice d4te", "final lowercase word"),
    ("Invoice da e", "final lowercase word"),
    ("Invoicf date", "final lowercase word"),
    ("Invoice-date", "final lowercase word"),
    ("Voice date", "final lowercase word"),
])
def test_requests_that_are_not_a_same_length_final_word_are_refused(tmp_path, wrong, message):
    source = tmp_path / "source.pdf"
    _page(source)
    listing = _list(source)
    lower = _phrase(listing, "Invoice note")[1]
    spec = _spec(source, listing, lower)
    edit_copy_preview(spec)
    with pytest.raises(ValueError, match=message):
        edit_copy_preview({**spec, "replacement": wrong})


def test_requests_outside_the_word_option_are_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source)
    listing = _list(source)
    lower = _phrase(listing, "Invoice note")[1]
    spec = _spec(source, listing, lower)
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


def test_preview_token_binds_occurrence_and_output_is_never_clobbered(tmp_path, monkeypatch):
    source, other = tmp_path / "source.pdf", tmp_path / "other.pdf"
    _page(source)
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice note")
    spec = _spec(source, listing, lower)
    preview = edit_copy_preview(spec)
    upper_preview = edit_copy_preview(_spec(source, listing, upper))
    assert upper_preview["previewId"] != preview["previewId"]
    # A token for one occurrence or one replacement never applies to another.
    for wrong in ({"targetId": upper["id"]}, {"replacement": "Invoice data"}):
        with pytest.raises(ValueError, match="preview changed|no verified|advance|changes the selected"):
            edit_copy_apply({**spec, **wrong, "previewId": preview["previewId"],
                             "output": str(tmp_path / "wrong.pdf")})
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**_spec(source, listing, upper), "previewId": preview["previewId"],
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

    # A source that changes after listing is refused, preview token or not.
    _page(source, lower="Invoice rate")
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview(spec)
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(tmp_path / "stale.pdf")})
    assert not (tmp_path / "stale.pdf").exists()


def test_word_and_digit_options_stay_separate(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source)
    listing = _list(source)
    assert [t for t in listing["targets"] if t.get("originalFontDigit")] == []
    assert all("replacementDigits" not in t for t in listing["targets"])
    with pikepdf.open(source) as pdf:
        geom = page_geom(pdf.pages[0].obj)
    with pdfium.PdfDocument(source.read_bytes()) as document:
        page = document[0]
        textpage = page.get_textpage()
        try:
            assert edit_copy_digit.discover(source.read_bytes(), 0, listing["sha256"], page, textpage, geom) == []
            assert len(edit_copy_word.discover(source.read_bytes(), 0, listing["sha256"], page, textpage,
                                               geom)) == len(_word_targets(listing))
        finally:
            textpage.close()


@pytest.mark.parametrize("name, options", [
    ("arbitrary-clip", {"clip": "0 0 300 800 re W* n"}),
    ("clip-not-covering-page", {"clip": "10 10 500 700 re W* n"}),
    ("compound-clip", {"clip": "5 5 20 20 re 0 0.028 595.219 841.833 re W* n"}),
    ("unbalanced-save", {"mutate": _drop_final_restore}),
    ("transform", {"prelude": "1 0 0 1 0 0 cm\n"}),
    ("character-spacing", {"inside": "0.5 Tc\n"}),
    ("word-spacing", {"inside": "2 Tw\n"}),
    ("horizontal-scaling", {"inside": "90 Tz\n"}),
    ("render-mode", {"inside": "7 Tr\n"}),
    ("text-matrix", {"position": "1 0 0 1 56.8 738.311 Tm"}),
    ("graphics-state", {"prelude": "/GS0 gs\n"}),
    ("marked-content", {"prelude": "/Span BMC\n"}),
])
def test_unsupported_layout_state_and_clips_offer_no_word(tmp_path, name, options):
    source = tmp_path / f"{name}.pdf"
    _page(source, **options)
    assert _word_targets(_list(source)) == [], name
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**_spec(source, _list(source), {"id": "0" * 32}), "replacement": "Invoice date"})


def test_neutral_clip_and_no_clip_both_qualify(tmp_path):
    for name, clip in (("none", ""), ("rounded", CLIP), ("exact", "0 0 595.247 841.861 re W n")):
        source = tmp_path / f"{name}.pdf"
        _page(source, clip=clip)
        assert len(_phrase(_list(source), "Invoice note")) == 2, name


def test_exact_duplicate_at_the_same_place_offers_neither(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source, lower_y=UPPER_Y)
    assert _phrase(_list(source), "Invoice note") == []
    # The unrelated run is unaffected.
    assert [t["text"] for t in _word_targets(_list(source))] == ["Paid draft"]


def test_overlapping_or_covering_objects_refuse_only_the_touched_word(tmp_path):
    clean = tmp_path / "clean.pdf"
    _page(clean)
    upper, lower = _phrase(_list(clean), "Invoice note")
    # A later text run over the word, and a later white box over it.
    over = tmp_path / "over.pdf"
    _page(over, extra=lambda r, b, rc, bc: _block(r, 12, 105.0, LOWER_Y, f"[{_hex(rc, 'te')}]"))
    cover = tmp_path / "cover.pdf"
    _page(cover, extra=lambda r, b, rc, bc: "q\n1 g\n90 590 50 25 re f\nQ\n")
    for path in (over, cover):
        assert [t["rect"] for t in _phrase(_list(path), "Invoice note")] == [upper["rect"]], path.name
    # A background rectangle underneath is not ambiguous: the renders prove nothing else moved.
    shaded = tmp_path / "shaded.pdf"
    _page(shaded, prelude="q\n0.9 g\n40 585 200 30 re f\nQ\n")
    listing = _list(shaded)
    assert len(_phrase(listing, "Invoice note")) == 2
    output = tmp_path / "shaded-edited.pdf"
    spec = _spec(shaded, listing, _phrase(listing, "Invoice note")[1])
    edit_copy_apply({**spec, "previewId": edit_copy_preview(spec)["previewId"], "output": str(output)})
    assert _lower_only(output, upper["rect"][1], lower["rect"][1])


def _behind_the_n(gap: int = 60) -> dict:
    """A page whose lower n is wholly invisible: a rectangle of the text's own color sits exactly
    behind it, and the next letter is pulled toward it by a modest positive TJ adjustment."""
    _need_fonts()
    left = 56.8 + pdfmetrics.stringWidth("Invoice ", "LedgerWordRegular", 12)
    cell = pdfmetrics.stringWidth("n", "LedgerWordRegular", 12)
    return {"gap": gap, "prelude": f"q\n0 g\n{left - .5:.3f} {LOWER_Y - 3} {cell + .5:.3f} 12 re f\nQ\n"}


def test_a_letter_hidden_behind_matching_ink_is_never_proven_by_its_neighbor(tmp_path):
    source = tmp_path / "hidden-n.pdf"
    _page(source, **_behind_the_n())
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice note")
    # The word does paint ink (o, t and e), so it is listed, but n has none of its own.
    spec = _spec(source, listing, lower)
    for replacement in ("Invoice date", "Invoice dote"):
        with pytest.raises(ValueError, match="no visible ink of its own"):
            edit_copy_preview({**spec, "replacement": replacement})
    # The other occurrence has no such background and is still corrected.
    upper_spec = _spec(source, listing, upper)
    assert edit_copy_preview(upper_spec)["after"] == "Invoice date"


def test_a_partially_invisible_word_can_change_only_its_visible_letter(tmp_path):
    source, output = tmp_path / "hidden-n.pdf", tmp_path / "edited.pdf"
    _page(source, **_behind_the_n())
    listing = _list(source)
    upper, lower = _phrase(listing, "Invoice note")
    spec = _spec(source, listing, lower, "Invoice nate")
    preview = edit_copy_preview(spec)
    assert preview["before"] == "Invoice note" and preview["after"] == "Invoice nate"
    edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    placed = _placement(output)
    assert len(placed.get("Invoice nate", [])) == 1 and len(placed.get("Invoice note", [])) == 1
    assert abs(placed["Invoice nate"][0] - lower["rect"][1]) < 2e-3
    assert abs(placed["Invoice note"][0] - upper["rect"][1]) < 2e-3
    assert ImageChops.difference(_render(output, 1), _render(source, 1)).getbbox() is None
    # Only the changed letter's byte differs and every adjustment is intact.
    before_ops, after_ops = _instructions(source), _instructions(output)
    changed = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(changed) == 1
    old, new = _items(source, changed[0]), _items(output, changed[0])
    assert [v for k, v in old if k == "n"] == [v for k, v in new if k == "n"] == [60.0, -2.0, 1.0]


def test_a_dropped_letter_leaves_its_advance_so_nothing_else_moves():
    instruction = pikepdf.ContentStreamInstruction([String(b"abc")], pikepdf.Operator("Tj"))
    removals = {(None, 1): (0x62, edit_copy_word._adjustment(556.0))}
    items = list(edit_copy_word._omit(instruction, removals).operands[0])
    assert bytes(items[0]) == b"a" and int(items[1]) == -556 and bytes(items[2]) == b"c"
    with pytest.raises(ValueError, match="changed"):
        edit_copy_word._omit(instruction, {(None, 1): (0x63, -556)})
    shown = pikepdf.ContentStreamInstruction([Array([String(b"ab"), 7, String(b"c")])], pikepdf.Operator("TJ"))
    items = list(edit_copy_word._omit(shown, {(0, 0): (0x61, -250)}).operands[0])
    assert [int(i) for i in items if not isinstance(i, String)] == [-250, 7]
    assert bytes(items[1]) == b"b"


def test_runs_too_close_to_the_page_edge_are_not_offered(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source, upper_y=830, lower_y=700)
    phrases = _phrase(_list(source), "Invoice note")
    # Only the run clear of the clip edge remains; the page grows downward in these rects.
    assert len(phrases) == 1 and phrases[0]["rect"][1] > .1


def test_a_mislabeled_glyph_is_not_offered_even_when_its_text_extracts_correctly(tmp_path):
    # The code that draws a d is labeled a, and the code that draws an a is labeled d.
    swapped = tmp_path / "swapped.pdf"
    _page(swapped, mutate=_swap_labels("d", "a"))
    lower = _phrase(_list(swapped), "Invoice note")[1]
    offered = {x for options in lower["replacementLetters"].values() for x in options}
    assert "e" in offered or "o" in offered
    assert not {"a", "d"} & offered
    with pytest.raises(ValueError, match="no verified"):
        edit_copy_preview(_spec(swapped, _list(swapped), lower))

    # The same page with honest labels is offered.
    honest = tmp_path / "honest.pdf"
    _page(honest)
    assert len(_phrase(_list(honest), "Invoice note")) == 2


def test_unequal_widths_and_ambiguous_codes_are_not_offered(tmp_path):
    for name, mutate, missing in (("unequal", _unequal_width("a"), "a"), ("ambiguous", _ambiguous("a"), "a")):
        source = tmp_path / f"{name}.pdf"
        _page(source, mutate=mutate)
        listing = _list(source)
        lower = _phrase(listing, "Invoice note")[1]
        assert missing not in {x for options in lower["replacementLetters"].values() for x in options}, name
        assert "d" in lower["replacementLetters"]["n"], name
        with pytest.raises(ValueError, match="no verified|advance"):
            edit_copy_preview(_spec(source, listing, lower))


def test_reference_fonts_fail_closed_and_only_full_regular_liberation_sans_counts(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _page(source)
    assert len(_phrase(_list(source), "Invoice note")) == 2
    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    for name, paths in (("none", []), ("missing", [tmp_path / "absent.ttf"]), ("bold", [BOLD]),
                        ("other-family", [vera])):
        monkeypatch.setattr(edit_copy_glyphs, "reference_paths", lambda paths=paths: paths)
        assert edit_copy_glyphs.letter_references() == [], name
        assert _word_targets(_list(source)) == [], name
    monkeypatch.setattr(edit_copy_glyphs, "reference_paths", lambda: [REGULAR])
    assert len(edit_copy_glyphs.letter_references()) == 1
    assert len(_phrase(_list(source), "Invoice note")) == 2


def test_letter_reference_resolves_each_lowercase_letter_from_ascii():
    _need_fonts()
    reference = edit_copy_glyphs._load_letter_reference(REGULAR)
    assert reference is not None and set(reference.letters) <= set("abcdefghijklmnopqrstuvwxyz")
    assert {"a", "d", "n", "o", "r", "t", "e"} <= set(reference.letters)
    assert reference.letters["n"][1] == reference.letters["d"][1] == reference.letters["a"][1]
    assert reference.letters["r"][1] != reference.letters["n"][1]
    assert len({outline for outline, _ in reference.letters.values()}) == len(reference.letters)


def test_contents_array_and_encoding_override_offer_no_word(tmp_path):
    def split(pdf, font, codes):
        page = pdf.pages[0].obj
        page.Contents = Array([pdf.make_stream(page.Contents.read_bytes()), pdf.make_stream(b"\n")])

    def encoded(pdf, font, codes):
        font.Encoding = Name("/WinAnsiEncoding")

    for name, mutate in (("array", split), ("encoding", encoded)):
        source = tmp_path / f"{name}.pdf"
        _page(source, mutate=mutate)
        assert _word_targets(_list(source)) == [], name


def test_only_a_whole_final_lowercase_word_qualifies():
    assert edit_copy_word._FINAL_WORD.search("Invoice Note") is None
    assert edit_copy_word._FINAL_WORD.search("Invoice no2") is None
    assert edit_copy_word._FINAL_WORD.search("Invoice-note") is None
    assert edit_copy_word._FINAL_WORD.search("note.") is None
    assert edit_copy_word._FINAL_WORD.search("Invoice note").group(0) == "note"
    assert edit_copy_word._FINAL_WORD.search("note").group(0) == "note"


def test_content_stream_work_is_bounded_before_parsing(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _page(source)
    assert len(_phrase(_list(source), "Invoice note")) == 2
    monkeypatch.setattr(edit_copy_digit, "MAX_CONTENT_BYTES", 64)
    assert _word_targets(_list(source)) == []
    monkeypatch.undo()
    monkeypatch.setattr(edit_copy_digit, "MAX_CONTENT_OPERATIONS", 5)
    assert _word_targets(_list(source)) == []
    monkeypatch.undo()
    monkeypatch.setattr(edit_copy_word, "MAX_PAGE_OBJECTS", 2)
    assert _word_targets(_list(source)) == []


def test_letter_alternatives_need_exactly_equal_proven_advances():
    letters = {"n": (1, 556.0, 1139), "d": (2, 556.0, 1139), "o": (3, 556.0, 1139),
               "r": (4, 333.0, 682), "e": (5, 556.0, 1139), "x": (6, 500.0, 1024)}
    assert edit_copy_word._alternatives(letters, "n") == ["d", "e", "o"]
    assert edit_copy_word._alternatives(letters, "r") == []
    assert edit_copy_word._alternatives(letters, "z") == []
    # The same /Widths advance with a different hmtx advance is not equal.
    assert edit_copy_word._alternatives({**letters, "e": (5, 556.0, 1140)}, "n") == ["d", "o"]
    assert edit_copy_word._alternatives({**letters, "e": (5, 555.0, 1139)}, "n") == ["d", "o"]


def test_patching_checks_the_old_byte_and_drops_only_listed_bytes():
    changes = {(0, 1): (0x41, 0x42), (2, 0): (0x43, None)}
    assert edit_copy_word._patched(b"\x40\x41", 0, changes) == b"\x40\x42"
    assert edit_copy_word._patched(b"\x43\x44", 2, changes) == b"\x44"
    assert edit_copy_word._patched(b"\x40\x41", 1, changes) == b"\x40\x41"
    with pytest.raises(ValueError, match="changed"):
        edit_copy_word._patched(b"\x40\x40", 0, changes)
