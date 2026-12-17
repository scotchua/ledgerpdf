"""Original-font inner-word correction: listing, offsets, proofs, refusals, occurrences and restore.

The fixture is an ordinary Writer-style page (one content stream, a neutral full-page clip, separate
q/rg/BT/Td/Tf/TJ/ET/Q blocks) drawn with the freely bundled LiberationSans font, with /Widths written as
Writer writes them (integer advances). The same line "Invoice note note note due" appears twice: high on
the page as one string, and low on the page split over three strings with TJ adjustments inside the
middle and the last "note". The middle "note" of a line has an identical word on both sides. Expected
pages are written independently by the same generator with the corrected text. No file from any client
or source document is used.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Array, Dictionary, Name, String
from PIL import Image, ImageChops
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import edit_copy, edit_copy_digit, edit_copy_word
from workpaper_engine.edit_copy import (
    edit_copy_apply, edit_copy_preview, edit_copy_targets, read_edit_provenance,
)
from workpaper_engine.edit_copy_restore import restore_edit_copy
from workpaper_engine.geometry import page_geom

FONTS = Path(__file__).resolve().parents[2] / "app/node_modules/pdfjs-dist/standard_fonts"
REGULAR, BOLD = FONTS / "LiberationSans-Regular.ttf", FONTS / "LiberationSans-Bold.ttf"
CLIP = "0 0.028 595.219 841.833 re W* n"
PAGE_W = 595.247
UPPER_Y, LOWER_Y = 738.311, 600.0
LINE = "Invoice note note note due"
EDITED = "Invoice note date note due"
FIRST, MIDDLE, LAST = (8, 12), (13, 17), (18, 22)
BASE_TEXT = "Invoice note note note due Paid draft"


def _need_fonts() -> None:
    if not REGULAR.exists() or not BOLD.exists():
        pytest.skip("The existing pdfjs standard font package is not installed")
    pdfmetrics.registerFont(TTFont("LedgerInnerRegular", str(REGULAR)))
    pdfmetrics.registerFont(TTFont("LedgerInnerBold", str(BOLD)))


def _codes(font) -> dict[str, int]:
    labels = edit_copy._simple_to_unicode(font.ToUnicode.read_bytes().decode("latin-1"))
    return {char: code for code, char in labels.items()}


def _writer_widths(font) -> None:
    widths = font.Widths
    for position in range(len(widths)):
        widths[position] = int(round(float(widths[position])))


def _hex(codes: dict[str, int], text: str) -> str:
    return "<" + "".join(f"{codes[char]:02x}" for char in text) + ">"


def _split(codes: dict[str, int], text: str) -> str:
    """The lower line as Writer might draw it: TJ adjustments inside the middle and the last word."""
    assert len(text) == len(LINE)
    return f"[{_hex(codes, text[:14])} 1 {_hex(codes, text[14:20])} -2 {_hex(codes, text[20:])}]"


def _block(font: str, size, x, y, body: str) -> str:
    return f"q\n0 0 0 rg\nBT\n{x} {y} Td\n/{font} {size} Tf\n{body} TJ\nET\nQ\n"


def _page(path: Path, *, upper=LINE, lower=LINE, upper_body=None, lower_y=LOWER_Y, prelude="",
          mutate=None) -> None:
    """`upper_body(codes, width)` may replace the upper line's TJ operand; `width(char)` is its /Widths."""
    _need_fonts()
    base = path.with_name(path.stem + "-base.pdf")
    canvas = Canvas(str(base), pagesize=(PAGE_W, 841.861), invariant=1)
    canvas.setFont("LedgerInnerRegular", 12)
    canvas.drawString(40, 700, BASE_TEXT)
    canvas.setFont("LedgerInnerBold", 16)
    canvas.drawString(40, 650, "HEADING")
    canvas.showPage()
    canvas.setFont("LedgerInnerRegular", 12)
    canvas.drawString(40, 700, "Untouched control note")
    canvas.save()
    with pikepdf.open(base) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        regular = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans"))
        bold = next(n for n, f in fonts.items() if str(f.BaseFont).endswith("+LiberationSans-Bold"))
        _writer_widths(fonts[regular])
        _writer_widths(fonts[bold])
        rc, bc = _codes(fonts[regular]), _codes(fonts[bold])
        first = int(fonts[regular].FirstChar)

        def width(char: str) -> int:
            return int(fonts[regular].Widths[rc[char] - first])

        r, b = regular.lstrip("/"), bold.lstrip("/")
        content = f"0.1 w\nq\n{CLIP}\n{prelude}"
        content += _block(b, 16.1, 56.8, 790.0, f"[{_hex(bc, 'HEADING')}]")
        content += _block(r, 12, 56.8, UPPER_Y,
                          upper_body(rc, width) if upper_body is not None else f"[{_hex(rc, upper)}]")
        content += _block(r, 12, 56.8, lower_y, _split(rc, lower))
        content += "Q\n"
        pdf.pages[0].obj.Contents = pdf.make_stream(content.encode("ascii"))
        if mutate is not None:
            mutate(pdf, fonts[regular], rc)
        pdf.save(path)


def _list(path: Path, **extra) -> dict:
    return edit_copy_targets({"path": str(path), "pageIndex": 0, **extra})


def _inner(listing: dict) -> list[dict]:
    return [t for t in listing["targets"] if t.get("originalFontWord") and "wordStart" in t]


def _word(listing: dict, span: tuple[int, int], *, lower: bool = True, text: str = LINE) -> dict:
    """The inner target at `span` of the lower (or upper) line showing `text`."""
    found = sorted((t for t in _inner(listing)
                    if (t["wordStart"], t["wordEnd"]) == span and t["text"] == text),
                   key=lambda t: t["rect"][1])
    assert len(found) == 2, found
    return found[1] if lower else found[0]


def _spec(path: Path, listing: dict, target: dict, replacement: str = EDITED) -> dict:
    return {"path": str(path), "pageIndex": 0, "expectedSha256": listing["sha256"],
            "targetId": target["id"], "replacement": replacement}


def _render(path: Path, index: int) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        return document[index].render(scale=2).to_pil().convert("RGB")


def _render_bytes(data: bytes, index: int) -> Image.Image:
    with pdfium.PdfDocument(data) as document:
        return document[index].render(scale=2).to_pil().convert("RGB")


def _poppler(path: Path, page: int, stem: Path) -> Image.Image:
    subprocess.run(["pdftoppm", "-r", "100", "-f", str(page), "-l", str(page), "-png", "-singlefile",
                    str(path), str(stem)], check=True, capture_output=True)
    return Image.open(str(stem) + ".png").convert("RGB")


def _instructions(path: Path) -> list[bytes]:
    with pikepdf.open(path) as pdf:
        return [pikepdf.unparse_content_stream([i]) for i in pikepdf.parse_content_stream(pdf.pages[0])]


def _items(path: Path, index: int) -> list[tuple]:
    with pikepdf.open(path) as pdf:
        operand = list(pikepdf.parse_content_stream(pdf.pages[0]))[index].operands[0]
        return [("s", bytes(i)) if isinstance(i, String) else ("n", float(i)) for i in operand]


def _placement(path: Path) -> dict[str, list[float]]:
    found: dict[str, list[float]] = {}
    for obj in edit_copy_digit._snapshot(path.read_bytes(), 0):
        found.setdefault(obj["text"], []).append(obj["rect"][1])
    return found


def _drawn(data: bytes) -> list[tuple[int, tuple[float, float]]]:
    """Every drawn (not generated) character of page 0 with its glyph origin."""
    return [(code, origin) for code, origin in edit_copy_word._page_chars(data, 0) if origin is not None]


def _same_origins(left, right) -> bool:
    return len(left) == len(right) and all(
        a == b and abs(p[0] - q[0]) < .01 and abs(p[1] - q[1]) < .01 for (a, p), (b, q) in zip(left, right))


def _link(rect):
    def mutate(pdf, font, codes) -> None:
        annot = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array(rect), Border=Array([0, 0, 0]),
            A=Dictionary(S=Name.URI, URI=String("https://example.invalid/ledger"))))
        pdf.pages[0].obj.Annots = Array([annot])
    return mutate


def _links(path: Path) -> list[tuple]:
    with pikepdf.open(path) as pdf:
        return [(str(a.Subtype), [float(v) for v in a.Rect], str(a.A.URI))
                for a in pdf.pages[0].obj.get(Name("/Annots"), [])]


def test_middle_note_becomes_date_with_its_suffix_and_repeated_neighbors_kept(tmp_path):
    source, output, restored = (tmp_path / name for name in ("source.pdf", "edited.pdf", "restored.pdf"))
    reference = tmp_path / "reference.pdf"
    _page(source, mutate=_link([400, 100, 500, 120]))
    _page(reference, lower=EDITED, mutate=_link([400, 100, 500, 120]))
    original = source.read_bytes()

    listing = _list(source)
    target = _word(listing, MIDDLE)
    assert target["text"] == LINE and target["text"][13:17] == "note"
    assert target["wordStart"] == 13 and target["wordEnd"] == 17
    assert target["originalFontWord"] is True and target["replaceOnly"] is True
    assert target["originalFont"].endswith("+LiberationSans")
    assert "d" in target["replacementLetters"]["n"] and "a" in target["replacementLetters"]["o"]
    assert "r" not in target["replacementLetters"]["n"]
    for forbidden in ("fitQualified", "fitLetters", "lengthChange", "initialCapital", "fontStrategy",
                      "sourceFont", "replacementFont", "originalFontDigit"):
        assert forbidden not in target

    preview = edit_copy_preview(_spec(source, listing, target))
    assert preview["before"] == LINE and preview["after"] == EDITED
    assert preview["wordStart"] == 13 and preview["wordEnd"] == 17
    assert preview["rect"] == target["rect"] and preview["runRect"] == target["runRect"]
    assert preview["originalFontWord"] is True and "fitQualified" not in preview
    assert preview["beforeImage"] != preview["afterImage"]
    assert not output.exists()

    applied = edit_copy_apply({**_spec(source, listing, target), "previewId": preview["previewId"],
                               "output": str(output), "actor": "agent"})
    assert applied["wordStart"] == 13 and applied["wordEnd"] == 17 and applied["previewId"] == preview["previewId"]
    assert applied["affectedLinks"] == 0
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # One drawing instruction differs, in exactly the n and o bytes; every TJ number is intact.
    before_ops, after_ops = _instructions(source), _instructions(output)
    changed = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(changed) == 1
    old, new = _items(source, changed[0]), _items(output, changed[0])
    assert [v for k, v in old if k == "n"] == [v for k, v in new if k == "n"] == [1.0, -2.0]
    assert [len(v) for k, v in old if k == "s"] == [len(v) for k, v in new if k == "s"]
    old_bytes = b"".join(v for k, v in old if k == "s")
    new_bytes = b"".join(v for k, v in new if k == "s")
    assert [i for i, (a, b) in enumerate(zip(old_bytes, new_bytes)) if a != b] == [13, 14]
    assert old_bytes[:13] == new_bytes[:13] and old_bytes[15:] == new_bytes[15:]

    # The same page written independently with the correction, pixel for pixel and glyph for glyph.
    assert ImageChops.difference(_render(output, 0), _render(reference, 0)).getbbox() is None
    assert ImageChops.difference(_render(output, 1), _render(source, 1)).getbbox() is None
    assert ImageChops.difference(_render(output, 0), _render(source, 0)).getbbox() is not None
    edited_chars = edit_copy_word._page_chars(output.read_bytes(), 0)
    reference_chars = edit_copy_word._page_chars(reference.read_bytes(), 0)
    source_chars = edit_copy_word._page_chars(original, 0)
    assert [c for c, _ in edited_chars] == [c for c, _ in reference_chars] != [c for c, _ in source_chars]
    for compared in (reference_chars, source_chars):
        assert len(compared) == len(edited_chars)
        for (_, here), (_, there) in zip(edited_chars, compared):
            assert (here is None) == (there is None)
            assert here is None or (abs(here[0] - there[0]) < .01 and abs(here[1] - there[1]) < .01)
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(_poppler(output, 1, tmp_path / "po"),
                                     _poppler(reference, 1, tmp_path / "pr")).getbbox() is None

    # Occurrence: only the lower line changed; the upper duplicate still reads note note note.
    placed = _placement(output)
    assert len(placed.get(EDITED, [])) == 1 and len(placed.get(LINE, [])) == 1
    assert abs(placed[EDITED][0] - target["runRect"][1]) < 2e-3
    assert abs(placed[LINE][0] - _word(listing, MIDDLE, lower=False)["runRect"][1]) < 2e-3
    # The unrelated link is preserved exactly.
    assert _links(output) == _links(source) and len(_links(output)) == 1

    with pikepdf.open(output) as pdf:
        record = read_edit_provenance(pdf)
        assert record["before"] == LINE and record["after"] == EDITED
        assert record["targetId"] == target["id"] and record["parentSha256"] == listing["sha256"]
        assert record["actor"] == "agent"
    result = restore_edit_copy({"path": str(output), "expectedSha256": applied["outputSha256"],
                                "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original and result["outputSha256"] == listing["sha256"]

    # The edited line offers its inner words again, at the same offsets.
    again = _list(output)
    assert sorted((t["wordStart"], t["wordEnd"]) for t in _inner(again) if t["text"] == EDITED) == [
        FIRST, MIDDLE, LAST]


def test_targets_are_unique_with_word_rects_and_final_word_targets_are_unchanged(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _page(source)
    listing = _list(source)
    inner = _inner(listing)
    assert len(inner) == 6 and len({t["id"] for t in inner}) == 6
    # Additional targets come after every existing target, in run then offset order.
    first_inner = listing["targets"].index(inner[0])
    assert all("wordStart" in t for t in listing["targets"][first_inner:])
    assert all("wordStart" not in t for t in listing["targets"][:first_inner])
    # With inner words switched off the listing is exactly the leading part of today's listing.
    monkeypatch.setattr(edit_copy_word, "MAX_INNER_TARGETS", 0)
    legacy = _list(source)
    monkeypatch.undo()
    assert legacy["targets"] == listing["targets"][:first_inner] and legacy["targets"]
    finals = [t for t in legacy["targets"] if t.get("originalFontWord")]
    assert sorted(t["text"] for t in finals) == [LINE, LINE]

    width = lambda text: pdfmetrics.stringWidth(text, "LedgerInnerRegular", 12)  # noqa: E731
    for lower in (False, True):
        run = sorted(finals, key=lambda t: t["rect"][1])[1 if lower else 0]
        words = [_word(listing, span, lower=lower) for span in (FIRST, MIDDLE, LAST)]
        for span, word in zip((FIRST, MIDDLE, LAST), words):
            assert word["runRect"] == run["rect"] and word["text"][span[0]:span[1]] == "note"
            # The word's own rect: inside its run, from the word's first glyph to its last one.
            assert run["rect"][0] <= word["rect"][0] < word["rect"][2] <= run["rect"][2]
            # Discovery admits a glyph box up to 0.5 pt beyond the run's reported bounds.
            slack = .5 / 841.861
            assert run["rect"][1] - slack <= word["rect"][1] < word["rect"][3] <= run["rect"][3] + slack
            assert abs(word["rect"][0] * PAGE_W - (56.8 + width(LINE[:span[0]]))) < 1.2
            assert abs(word["rect"][2] * PAGE_W - (56.8 + width(LINE[:span[1]]))) < 1.2
        assert words[0]["rect"][2] < words[1]["rect"][0] and words[1]["rect"][2] < words[2]["rect"][0]
    assert _word(listing, MIDDLE)["id"] != _word(listing, MIDDLE, lower=False)["id"]
    # Listing twice gives the very same targets.
    assert [t["id"] for t in _list(source)["targets"]] == [t["id"] for t in listing["targets"]]
    # The explicit substitution listing never offers the option.
    assert _inner(_list(source, fontStrategy="substitute-vera")) == []


@pytest.mark.parametrize("replacement, message", [
    ("Invoice note date note dux", "selected lowercase word"),
    ("Invoice note date nate due", "selected lowercase word"),
    ("Invoice note note nate due", "selected lowercase word"),
    ("Invoice nate date note due", "selected lowercase word"),
    ("Invoice note dates note due", "selected lowercase word"),
    ("Invoice note dat note due", "selected lowercase word"),
    ("Invoice note  note due", "selected lowercase word"),
    ("Invoice note Date note due", "lowercase letters only"),
    ("Invoice note d4te note due", "lowercase letters only"),
    ("Invoice note da e note due", "lowercase letters only"),
    ("Invoice note rote note due", "same advance"),
    ("Invoice note note note due", "changes the selected text"),
])
def test_altered_suffix_or_prefix_resize_case_and_unequal_width_are_refused(tmp_path, replacement, message):
    source = tmp_path / "source.pdf"
    _page(source)
    listing = _list(source)
    target = _word(listing, MIDDLE)
    with pytest.raises(ValueError, match=message):
        edit_copy_preview(_spec(source, listing, target, replacement))
    output = tmp_path / "out.pdf"
    with pytest.raises(ValueError):
        edit_copy_apply({**_spec(source, listing, target, replacement), "previewId": "0" * 64,
                         "output": str(output)})
    assert not output.exists()


def test_unequal_width_in_the_pdf_is_not_offered_or_accepted(tmp_path):
    def wider_d(pdf, font, codes) -> None:
        font.Widths[codes["d"] - int(font.FirstChar)] = 600

    source = tmp_path / "source.pdf"
    _page(source, mutate=wider_d)
    listing = _list(source)
    target = _word(listing, MIDDLE)
    assert "d" not in {x for options in target["replacementLetters"].values() for x in options}
    with pytest.raises(ValueError, match="no verified|advance"):
        edit_copy_preview(_spec(source, listing, target))
    # The equal-advance letter that remains proven still works on the same word.
    assert edit_copy_preview(_spec(source, listing, target, "Invoice note nate note due"))["after"] == (
        "Invoice note nate note due")


def test_offsets_are_bound_to_the_target_and_wrong_or_stale_selections_are_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source)
    listing = _list(source)
    middle, first = _word(listing, MIDDLE), _word(listing, FIRST)
    upper = _word(listing, MIDDLE, lower=False)
    # Offsets from the request never move the edit: other offsets are refused, the target's own accepted.
    for wrong in ({"wordStart": 8, "wordEnd": 12}, {"wordStart": 13, "wordEnd": 18}, {"wordStart": "13"}):
        with pytest.raises(ValueError, match="does not match this target"):
            edit_copy_preview({**_spec(source, listing, middle), **wrong})
    assert edit_copy_preview({**_spec(source, listing, middle), "wordStart": 13, "wordEnd": 17})["after"] == EDITED
    # The first word's target cannot change the middle word.
    with pytest.raises(ValueError, match="selected lowercase word"):
        edit_copy_preview(_spec(source, listing, first))
    assert edit_copy_preview(_spec(source, listing, first, "Invoice date note note due"))["wordStart"] == 8
    # A preview binds its occurrence: the upper duplicate's target cannot use it.
    preview = edit_copy_preview(_spec(source, listing, middle))
    with pytest.raises(ValueError, match="preview changed"):
        edit_copy_apply({**_spec(source, listing, upper), "previewId": preview["previewId"],
                         "output": str(tmp_path / "wrong.pdf")})
    assert not (tmp_path / "wrong.pdf").exists()
    with pytest.raises(ValueError, match="Remove"):
        edit_copy_preview({k: v for k, v in {**_spec(source, listing, middle), "operation": "remove"}.items()
                           if k != "replacement"})
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**_spec(source, listing, middle), "fontStrategy": "substitute-vera"})

    # Stale: the page changed after listing.
    _page(source, lower="Invoice note nope note due")
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_preview(_spec(source, listing, middle))
    with pytest.raises(ValueError, match="source changed"):
        edit_copy_apply({**_spec(source, listing, middle), "previewId": preview["previewId"],
                         "output": str(tmp_path / "stale.pdf")})
    assert not (tmp_path / "stale.pdf").exists()
    fresh = _list(source)
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**_spec(source, fresh, middle)})
    # Same words, moved line: the old target is gone too.
    _page(source, lower_y=590.0)
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview({**_spec(source, _list(source), middle)})


def test_an_annotation_over_the_run_refuses_the_edit(tmp_path):
    source = tmp_path / "source.pdf"
    _page(source, mutate=_link([150, LOWER_Y - 2, 170, LOWER_Y + 8]))
    listing = _list(source)
    with pytest.raises(ValueError, match="annotation overlaps"):
        edit_copy_preview(_spec(source, listing, _word(listing, MIDDLE)))


def test_a_letter_hidden_behind_matching_ink_is_never_proven_by_its_neighbors(tmp_path):
    _need_fonts()
    left = 56.8 + pdfmetrics.stringWidth(LINE[:13], "LedgerInnerRegular", 12)
    cell = pdfmetrics.stringWidth("n", "LedgerInnerRegular", 12)
    source = tmp_path / "hidden.pdf"
    _page(source, prelude=f"q\n0 g\n{left - .3:.3f} {LOWER_Y - 3} {cell + .3:.3f} 12 re f\nQ\n")
    listing = _list(source)
    with pytest.raises(ValueError, match="no visible ink of its own"):
        edit_copy_preview(_spec(source, listing, _word(listing, MIDDLE)))
    assert edit_copy_preview(_spec(source, listing, _word(listing, MIDDLE, lower=False)))["after"] == EDITED


def test_isolation_render_keeps_every_neighbor_glyph_and_its_ink(tmp_path):
    """Hiding the middle word leaves its advance behind: the evidence page equals a page written
    independently with that word replaced by one TJ gap of the same width.

    PDFium advances each glyph by its integral /Widths value, so the independent reference gap is
    the sum of those integral advances (rounded half up), not the fractional widths ReportLab writes.
    """
    source, expected = tmp_path / "source.pdf", tmp_path / "expected.pdf"
    _page(source)
    _page(expected, upper_body=lambda rc, width: (
        f"[{_hex(rc, LINE[:13])} {-sum(int(width(c) + 0.5) for c in 'note')} {_hex(rc, LINE[17:])}]"))
    data = source.read_bytes()
    listing = _list(source)
    target = _word(listing, MIDDLE, lower=False)
    with pikepdf.open(source) as pdf:
        geom = page_geom(pdf.pages[0].obj)
    with pdfium.PdfDocument(data) as document:
        page = document[0]
        textpage = page.get_textpage()
        try:
            found = edit_copy_word.discover(data, 0, listing["sha256"], page, textpage, geom)
        finally:
            textpage.close()
    detail = next(d for item, d in found if item["id"] == target["id"])
    assert detail["inner"] and (detail["start"], detail["end"]) == MIDDLE
    advances = {n: detail["widths"][slot["code"] - detail["first"]] for n, slot in enumerate(detail["slots"])}
    evidence = edit_copy_word._without_letters(data, 0, detail, {}, range(4), advances)
    assert ImageChops.difference(_render_bytes(evidence, 0), _render(expected, 0)).getbbox() is None
    assert _same_origins(_drawn(evidence), _drawn(expected.read_bytes()))
    # Against the source: only the four hidden glyphs are gone, and every other visible (non-space)
    # glyph keeps its code and origin. PDFium collapses the two spaces around the gap in extraction.
    gone = set(detail["word_indexes"])
    kept = [char for position, char in enumerate(edit_copy_word._page_chars(data, 0))
            if position not in gone and char[1] is not None and char[0] != 32]
    assert kept and _same_origins([char for char in _drawn(evidence) if char[0] != 32], kept)
    edit_copy_word._verify_unmoved(data, evidence, 0, detail, range(4), "original")
    # Without the compensating advance the suffix would move, which the engine refuses.
    shifted = edit_copy_word._without_letters(data, 0, detail, {}, range(4), None)
    with pytest.raises(ValueError, match="keep every other character in place"):
        edit_copy_word._verify_unmoved(data, shifted, 0, detail, range(4), "original")
