"""Text and cells are read from the very bytes that were imported."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pikepdf
import pytest

from workpaper_engine import sources
from workpaper_engine.cli import handle


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _files(tmp_path: Path) -> list[Path]:
    csv, note, pdf = tmp_path / "tb.csv", tmp_path / "memo.md", tmp_path / "page.pdf"
    csv.write_text("Account,Amount\nCash,100.00\n")
    note.write_text("Cash is 100.00\n")
    with pikepdf.new() as made:
        made.add_blank_page(page_size=(612, 792))
        made.save(pdf)
    return [csv, note, pdf]


def test_unchanged_files_read_and_changed_files_are_refused(tmp_path: Path):
    for path in _files(tmp_path):
        spec = {"cmd": "text", "path": str(path), "imported_sha256": _digest(path)}
        assert len(handle(spec)["text"]["pages"]) == 1
        path.write_bytes(path.read_bytes() + b"\n")
        with pytest.raises(ValueError, match=f"{path.name} changed after it was added"):
            handle(spec)


def test_a_file_swapped_during_the_read_cannot_supply_the_figures(tmp_path: Path, monkeypatch):
    """The name points at other figures while the sheet is read, then back again."""
    csv = _files(tmp_path)[0]
    good = csv.read_bytes()
    from workpaper_engine import sheets
    real = sheets.read_grids

    def swapped(path):
        csv.write_bytes(good.replace(b"100.00", b"999.99"))
        try:
            return real(path)
        finally:
            csv.write_bytes(good)

    monkeypatch.setattr(sheets, "read_grids", swapped)
    got = handle({"cmd": "cells", "path": str(csv), "imported_sha256": _digest(csv)})
    assert got["cells"]["sheets"][0]["rows"][0]["cells"]["Amount"] == "100.00"


def test_no_copy_is_left_behind(tmp_path: Path):
    csv = _files(tmp_path)[0]
    with sources.as_imported(str(csv), _digest(csv)) as path:
        held = Path(path)
        assert held.name == csv.name and held.exists()
    assert not held.parent.exists()
