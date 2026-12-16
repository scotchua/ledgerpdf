"""Frozen-build reference font: the packaged copy under _MEIPASS alone enables original-font editing.

The synthetic page and the regular LiberationSans file are the PDF.js standard-font fixture used by
test_edit_copy_word_inner. Every standard fallback location (the two repo-relative pdfjs paths and the
LibreOffice path) is redirected to an absent directory, and the glyph caches are fresh per test and
restored afterwards, so the only reference the engine can load is the one placed in the bundle.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import struct
import sys

import pytest

from workpaper_engine import edit_copy_glyphs
from workpaper_engine.edit_copy import edit_copy_apply, edit_copy_preview

from test_edit_copy_word_inner import (
    EDITED, LINE, MIDDLE, REGULAR, _inner, _list, _need_fonts, _page, _spec, _word,
)

CACHES = ("_REFERENCES", "_VERIFIED", "_LETTER_REFERENCES", "_VERIFIED_LETTERS")
PDFJS_TAILS = ("app/node_modules/pdfjs-dist/standard_fonts", "app/src/renderer/public/pdfjs/standard_fonts")


def _fresh_caches(monkeypatch) -> None:
    for name in CACHES:
        monkeypatch.setattr(edit_copy_glyphs, name, {})


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """(source page, the standard fallback paths), with every fallback absent and fresh caches."""
    _need_fonts()
    _fresh_caches(monkeypatch)
    absent = tmp_path / "no standard fonts"
    monkeypatch.setattr(edit_copy_glyphs, "__file__",
                        str(absent / "engine" / "workpaper_engine" / "edit_copy_glyphs.py"))
    libreoffice = absent / "LibreOffice" / "LiberationSans-Regular.ttf"
    monkeypatch.setattr(edit_copy_glyphs, "_libreoffice_paths", lambda: [libreoffice])
    fallbacks = [absent.resolve() / tail / "LiberationSans-Regular.ttf" for tail in PDFJS_TAILS] + [libreoffice]
    assert not any(path.exists() for path in fallbacks)
    source = tmp_path / "source.pdf"
    _page(source)
    return source, fallbacks


def _bundle(tmp_path: Path, name: str, content: bytes) -> tuple[Path, Path]:
    """A private PyInstaller-style bundle root whose path has spaces and non-ASCII characters."""
    bundle = tmp_path / "Program Files ü" / f"Ledger Café 帳簿 {name}" / "_MEI 4821"
    packaged = bundle / "workpaper_engine" / "reference_fonts" / "LiberationSans-Regular.ttf"
    packaged.parent.mkdir(parents=True)
    packaged.write_bytes(content)
    return bundle, packaged


def _freeze(monkeypatch, bundle: Path) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)


def _zero_glyf(content: bytes) -> bytes:
    for index in range(struct.unpack_from(">H", content, 4)[0]):
        tag, _, offset, length = struct.unpack_from(">4sIII", content, 12 + 16 * index)
        if tag == b"glyf":
            return content[:offset] + bytes(length) + content[offset + length:]
    raise AssertionError("fixture has no glyf table")


def _no_original_font_targets(listing: dict) -> bool:
    return not any(target.get("originalFontWord") for target in listing["targets"])


def test_packaged_reference_alone_enables_inner_word_edit(tmp_path, monkeypatch, isolated):
    source, fallbacks = isolated
    bundle, packaged = _bundle(tmp_path, "good", REGULAR.read_bytes())
    _freeze(monkeypatch, bundle)

    assert edit_copy_glyphs._packaged_path() == packaged
    assert edit_copy_glyphs.reference_paths() == [packaged, *fallbacks]
    letters = edit_copy_glyphs.letter_references()
    assert [reference.path for reference in letters] == [str(packaged)]
    assert letters[0].digest == sha256(REGULAR.read_bytes()).digest()
    assert [reference.path for reference in edit_copy_glyphs.references()] == [str(packaged)]

    listing = _list(source)
    assert len(_inner(listing)) == 6
    target = _word(listing, MIDDLE)
    assert target["originalFontWord"] is True and target["originalFont"].endswith("+LiberationSans")
    assert "d" in target["replacementLetters"]["n"] and "a" in target["replacementLetters"]["o"]
    assert list(edit_copy_glyphs._LETTER_REFERENCES) == [str(packaged)]

    preview = edit_copy_preview(_spec(source, listing, target))
    assert preview["before"] == LINE and preview["after"] == EDITED
    output = tmp_path / "edited.pdf"
    applied = edit_copy_apply({**_spec(source, listing, target), "previewId": preview["previewId"],
                               "output": str(output), "actor": "agent"})
    assert applied["outputSha256"] == sha256(output.read_bytes()).hexdigest()
    assert any(t["text"] == EDITED for t in _inner(_list(output)))


@pytest.mark.parametrize("corrupt", [
    lambda content: content[:len(content) // 2],
    _zero_glyf,
    lambda content: b"",
], ids=["truncated", "zeroed-glyf", "empty"])
def test_corrupted_packaged_reference_without_fallback_enables_nothing(tmp_path, monkeypatch, isolated,
                                                                       corrupt):
    source, fallbacks = isolated
    good, _ = _bundle(tmp_path, "good", REGULAR.read_bytes())
    _freeze(monkeypatch, good)
    listing = _list(source)
    target = _word(listing, MIDDLE)

    bundle, packaged = _bundle(tmp_path, "corrupt", corrupt(REGULAR.read_bytes()))
    _fresh_caches(monkeypatch)
    _freeze(monkeypatch, bundle)
    assert edit_copy_glyphs.reference_paths() == [packaged, *fallbacks]
    assert edit_copy_glyphs.letter_references() == [] and edit_copy_glyphs.references() == []
    # The corrupted file itself was read and rejected; nothing else was loaded.
    assert edit_copy_glyphs._LETTER_REFERENCES[str(packaged)][1] is None
    assert list(edit_copy_glyphs._LETTER_REFERENCES) == [str(packaged)]

    again = _list(source)
    assert _inner(again) == [] and _no_original_font_targets(again)
    with pytest.raises(ValueError, match="not editable"):
        edit_copy_preview(_spec(source, listing, target))
    output = tmp_path / "refused.pdf"
    with pytest.raises(ValueError):
        edit_copy_apply({**_spec(source, listing, target), "previewId": "0" * 64, "output": str(output)})
    assert not output.exists()


@pytest.mark.parametrize("frozen", ["absent", False])
def test_non_frozen_engine_ignores_meipass(tmp_path, monkeypatch, isolated, frozen):
    source, fallbacks = isolated
    bundle, packaged = _bundle(tmp_path, "unfrozen", REGULAR.read_bytes())
    _freeze(monkeypatch, bundle)
    if frozen == "absent":
        monkeypatch.delattr(sys, "frozen")
    else:
        monkeypatch.setattr(sys, "frozen", frozen)

    assert edit_copy_glyphs._packaged_path() is None
    assert edit_copy_glyphs.reference_paths() == fallbacks
    assert edit_copy_glyphs.letter_references() == [] and edit_copy_glyphs.references() == []
    listing = _list(source)
    assert _inner(listing) == [] and _no_original_font_targets(listing)
    assert edit_copy_glyphs._LETTER_REFERENCES == {} and edit_copy_glyphs._REFERENCES == {}

    # Control: the very same bundle is valid once the engine is frozen.
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert edit_copy_glyphs.reference_paths()[0] == packaged
    assert len(_inner(_list(source))) == 6
