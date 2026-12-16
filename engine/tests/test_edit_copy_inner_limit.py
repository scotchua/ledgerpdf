"""Interior-word discovery stops at the engine's replacement limit.

Synthetic only: the run is built from the word fixture's own LiberationSans subset. It reads
"Invoice note " then many narrow lowercase i letters then " draft", drawn small enough to fit
the page. At 160 characters the interior word note is offered; one character more, or nine more,
and no interior word of that run is offered.
"""
from __future__ import annotations

from reportlab.pdfbase import pdfmetrics

import test_edit_copy_word as fixture
from workpaper_engine import edit_copy

SIZE = 10
RUN_X, RUN_Y = 56.8, 400.0


def _run(length: int) -> str:
    head, tail = "Invoice note ", " draft"
    return head + "i" * (length - len(head) - len(tail)) + tail


def _interior(path, length: int) -> list[dict]:
    text = _run(length)
    assert len(text) == length and text[8:12] == "note"
    fixture._need_fonts()
    # The whole run must sit on the page, clear of the clip edge.
    assert RUN_X + pdfmetrics.stringWidth(text, "LedgerWordRegular", SIZE) < 560
    fixture._page(path, extra=lambda r, b, rc, bc: fixture._block(r, SIZE, RUN_X, RUN_Y,
                                                                    f"[{fixture._hex(rc, text)}]"))
    listing = fixture._list(path)
    return [t for t in fixture._word_targets(listing) if t["text"] == text and "wordStart" in t]


def test_interior_word_is_offered_up_to_the_replacement_limit_and_not_beyond(tmp_path):
    assert edit_copy.MAX_REPLACEMENT == 160
    at_limit = _interior(tmp_path / "run-160.pdf", 160)
    assert [(t["wordStart"], t["wordEnd"]) for t in at_limit if t["wordStart"] == 8] == [(8, 12)]
    for length in (161, 169):
        assert _interior(tmp_path / f"run-{length}.pdf", length) == [], length
