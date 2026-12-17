"""Inner word correction where a dropped letter's /Widths advance is fractional.

The bundled LiberationSans subset gives t a nominal advance of 277.832 glyph units, but PDFium
draws it at 277. The temporary ink proof drops the word's letters and leaves their advances behind
as TJ adjustments; leaving 278 (rounded) shifted the rest of the run by 0.012pt, while 277
(truncated) matched PDFium within 0.00002pt. The edited page must still equal a page written with
the corrected run from the start. Fixtures reuse the synthetic Writer-style page from
test_edit_copy_word; no client document is used.
"""
from __future__ import annotations

from hashlib import sha256
import shutil

import pikepdf
import pytest
from PIL import ImageChops

from workpaper_engine.edit_copy import edit_copy_apply, edit_copy_preview

import test_edit_copy_word as base

INNER_Y = 420.0
SOURCE_RUN, EDITED_RUN = "Invoice note note draft", "Invoice note date draft"


def _inner(text: str):
    """One more text-showing block on the page: a single TJ drawing `text` at (56.8, 420)."""
    def extra(r, b, rc, bc) -> str:
        return base._block(r, 12, 56.8, INNER_Y, f"[{base._hex(rc, text)}]")
    return extra


def _t_width(path) -> float:
    with pikepdf.open(path) as pdf:
        fonts = pdf.pages[0].obj.Resources.Font
        font = next(f for f in fonts.values() if str(f.BaseFont).endswith("+LiberationSans"))
        code = base._codes(font)["t"]
        return float(font.Widths[code - int(font.FirstChar)])


def test_inner_word_with_a_fractional_advance_matches_an_independent_reference(tmp_path):
    source, output, reference = (tmp_path / name for name in ("source.pdf", "edited.pdf", "reference.pdf"))
    base._page(source, extra=_inner(SOURCE_RUN))
    base._page(reference, extra=_inner(EDITED_RUN))
    original = source.read_bytes()

    # The regression only exists while t's nominal advance is fractional.
    width = _t_width(source)
    assert width == pytest.approx(277.832, abs=1e-3) and width != int(width)

    listing = base._list(source)
    inner = [t for t in base._word_targets(listing)
             if t["text"] == SOURCE_RUN and t.get("wordStart") == 13 and t.get("wordEnd") == 17]
    assert len(inner) == 1, [(t["text"], t.get("wordStart"), t.get("wordEnd"))
                             for t in base._word_targets(listing)]
    target = inner[0]

    spec = base._spec(source, listing, target, EDITED_RUN)
    preview = edit_copy_preview(spec)
    assert preview["before"] == SOURCE_RUN and preview["after"] == EDITED_RUN
    applied = edit_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original

    # One instruction differs, and only the n and o of the second note (run bytes 13 and 14).
    before_ops, after_ops = base._instructions(source), base._instructions(output)
    changed = [i for i, (a, b) in enumerate(zip(before_ops, after_ops)) if a != b]
    assert len(before_ops) == len(after_ops) and len(changed) == 1
    old, new = base._items(source, changed[0]), base._items(output, changed[0])
    assert [kind for kind, _ in old] == [kind for kind, _ in new]
    assert [value for kind, value in old if kind == "n"] == [value for kind, value in new if kind == "n"]
    old_bytes = b"".join(value for kind, value in old if kind == "s")
    new_bytes = b"".join(value for kind, value in new if kind == "s")
    assert len(old_bytes) == len(new_bytes) == len(SOURCE_RUN)
    assert [i for i, (a, b) in enumerate(zip(old_bytes, new_bytes)) if a != b] == [13, 14]

    # The saved page equals the independently written reference, pixel for pixel.
    assert ImageChops.difference(base._render(output, 0), base._render(reference, 0)).getbbox() is None
    assert ImageChops.difference(base._render(output, 1), base._render(source, 1)).getbbox() is None
    assert ImageChops.difference(base._render(output, 0), base._render(source, 0)).getbbox() is not None
    if shutil.which("pdftoppm"):
        assert ImageChops.difference(base._poppler(output, 1, tmp_path / "po"),
                                     base._poppler(reference, 1, tmp_path / "pr")).getbbox() is None
        assert ImageChops.difference(base._poppler(output, 2, tmp_path / "po2"),
                                     base._poppler(source, 2, tmp_path / "ps2")).getbbox() is None

    # The other runs are untouched: both Invoice note phrases and the edited run in its place.
    placed = base._placement(output)
    assert len(placed.get(EDITED_RUN, [])) == 1 and SOURCE_RUN not in placed
    assert len(placed.get("Invoice note", [])) == 2
    assert source.read_bytes() == original
