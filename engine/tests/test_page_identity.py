"""Marks stay with their physical page when another program changes the page order."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array

from workpaper_engine import binder, cli, session_store
from workpaper_engine.binder import export_binder
from workpaper_engine.session_store import WPT_PAGE, clean_copy, read_session


def _binder(tmp_path: Path, sizes=((612, 792), (612, 792), (612, 792)), **extra) -> Path:
    source, out = tmp_path / "source.pdf", tmp_path / "Binder.pdf"
    with pikepdf.new() as pdf:
        for size in sizes:
            pdf.add_blank_page(page_size=size)
        pdf.save(source)
    pages = [{"id": f"pg_{i}", "source": "s", "index": i, "rotate": 0, "w": w, "h": h}
             for i, (w, h) in enumerate(sizes)]
    tick = {"kind": "tick", "page": "pg_0", "nx": 0.2, "ny": 0.3, "size": 16}
    session = {"formatVersion": 16, "seq": 3, "pages": pages, "marks": [{"id": "m", **tick}],
               "sources": [{"id": "s", "name": "source.pdf", "kind": "pdf", "path": str(source),
                            "nPages": len(sizes), "outline": []}]}
    export_binder({"output": str(out), "sources": {"s": str(source)}, "pages": pages, "annotations": [tick],
                   **({} if extra.get("flatten") else {"session": session}), **extra})
    return out


def _reorder(path: Path, order: list[int]) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        kids = list(pdf.Root.Pages.Kids)
        pdf.Root.Pages.Kids = Array([kids[i] for i in order])
        pdf.save(path)


@pytest.mark.parametrize("sizes", [((612, 792),) * 3, ((612, 792), (792, 612), (400, 400))])
def test_marks_follow_pages_reordered_elsewhere(tmp_path: Path, sizes):
    path = _binder(tmp_path, sizes)
    _reorder(path, [2, 0, 1])
    with pikepdf.open(path) as pdf:
        found = read_session(pdf)
        marked = [i for i, page in enumerate(pdf.pages) if "/Annots" in page.obj]
    ids = [page["id"] for page in found["session"]["pages"]]
    assert ids == ["pg_2", "pg_0", "pg_1"]
    assert marked == [ids.index(found["session"]["marks"][0]["page"])] == [1]
    assert found["pages_reordered"] is True and found["geometry_matches"] is True


def test_untouched_binder_reports_no_reorder(tmp_path: Path):
    with pikepdf.open(_binder(tmp_path)) as pdf:
        found = read_session(pdf)
    assert found["pages_reordered"] is False and found["geometry_matches"] is True


def test_a_replaced_page_is_flagged(tmp_path: Path):
    """Same size, same count, but the marked page is a different sheet."""
    path = _binder(tmp_path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        del pdf.pages[1]
        pdf.add_blank_page(page_size=(612, 792))
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        assert read_session(pdf)["geometry_matches"] is False


def test_an_older_binder_without_page_names_still_opens(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(session_store.secrets, "token_hex", lambda _size: "")
    path = _binder(tmp_path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for page in pdf.pages:
            del page.obj[WPT_PAGE]
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        found = read_session(pdf)
    assert found["geometry_matches"] is True and found["pages_reordered"] is False


def test_page_names_never_leave_in_a_copy_to_send(tmp_path: Path):
    working = tmp_path / "working.pdf"
    clean_copy(str(_binder(tmp_path)), str(working))
    out = tmp_path / "copy.pdf"
    export_binder({"output": str(out), "sources": {"b": str(working)}, "flatten": True,
                   "pages": [{"id": "x", "source": "b", "index": 1, "rotate": 0}]})
    with pikepdf.open(out) as pdf:
        assert all(WPT_PAGE not in page.obj for page in pdf.pages)


def test_a_replaced_page_names_only_the_sheets_still_known(tmp_path: Path):
    path = _binder(tmp_path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        del pdf.pages[1]
        pdf.add_blank_page(page_size=(612, 792))
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        assert read_session(pdf)["page_ids"] == ["pg_0", "pg_2", None]


def test_a_repeated_page_is_not_guessed(tmp_path: Path):
    path = _binder(tmp_path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages.append(pdf.pages[0])
        del pdf.pages[1]
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        assert read_session(pdf)["page_ids"] == [None, "pg_2", None]


def test_page_ids_are_only_reported_when_pages_were_replaced(tmp_path: Path):
    path = _binder(tmp_path)
    _reorder(path, [2, 0, 1])
    with pikepdf.open(path) as pdf:
        assert "page_ids" not in read_session(pdf)


def test_marks_and_pages_come_from_one_version_of_the_binder(tmp_path: Path):
    path, working = _binder(tmp_path), tmp_path / "working.pdf"
    opened = cli.handle({"cmd": "open_binder", "path": str(path)})["binder"]
    _reorder(path, [2, 0, 1])
    with pytest.raises(ValueError, match="changed this binder"):
        clean_copy(str(path), str(working), opened["file_sha256"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Binder.pdf", "source.pdf"]


def test_the_working_copy_of_one_binder_is_always_the_same_bytes(tmp_path: Path):
    path = _binder(tmp_path)
    for name in ("one.pdf", "two.pdf"):
        clean_copy(str(path), str(tmp_path / name))
    assert (tmp_path / "one.pdf").read_bytes() == (tmp_path / "two.pdf").read_bytes()


def test_a_page_from_another_binder_is_not_taken_for_ours(tmp_path: Path):
    """Short page ids repeat: every binder has a pg_1."""
    ours, theirs = tmp_path / "ours", tmp_path / "theirs"
    ours.mkdir(), theirs.mkdir()
    path, other = _binder(ours), _binder(theirs)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf, pikepdf.open(other) as foreign:
        pdf.pages[0] = foreign.pages[0]
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        found = read_session(pdf)
    assert found["geometry_matches"] is False and found["page_ids"] == [None, "pg_1", "pg_2"]


def test_a_first_format_save_still_matches_its_file(tmp_path: Path):
    source, out = tmp_path / "source.pdf", tmp_path / "Binder.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        pdf.save(source)
    export_binder({"output": str(out), "sources": {"s": str(source)}, "annotations": [],
                   "pages": [{"id": "pg_0", "source": "s", "index": 0, "rotate": 0}],
                   "session": {"formatVersion": 1, "marks": [],
                               "binder_pages": [{"id": "pg_0", "binder_index": 0}]}})
    with pikepdf.open(out) as pdf:
        found = read_session(pdf)
        assert not any(WPT_PAGE in page.obj for page in pdf.pages)
    assert found["geometry_matches"] is True and found["pages_reordered"] is False


def test_pages_that_all_lost_their_names_are_flagged(tmp_path: Path):
    path = _binder(tmp_path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for page in pdf.pages:
            del page.obj[WPT_PAGE]
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        found = read_session(pdf)
    assert found["geometry_matches"] is False and "page_ids" not in found


def test_the_session_and_its_digest_come_from_one_read(tmp_path: Path, monkeypatch):
    path = _binder(tmp_path)
    first = hashlib.sha256(path.read_bytes()).hexdigest()
    real = session_store.read_version

    def then_changed(name: str):
        got = real(name)
        _reorder(path, [2, 0, 1])
        return got

    monkeypatch.setattr(session_store, "read_version", then_changed)
    opened = cli.handle({"cmd": "open_binder", "path": str(path)})["binder"]
    assert opened["file_sha256"] == first and opened["pages_reordered"] is False


@pytest.mark.parametrize("one_step", [True, False])
def test_a_file_that_takes_the_name_at_the_last_moment_is_kept(tmp_path: Path, monkeypatch, one_step):
    real = binder._publish_exclusively
    out = tmp_path / "Binder.pdf"

    def beaten(temporary, output):
        out.write_bytes(b"someone else's file")
        if not one_step:
            raise ValueError("this volume cannot do that")
        real(temporary, output)

    monkeypatch.setattr(binder, "_publish_exclusively", beaten)
    with pytest.raises(ValueError, match="export destination appeared"):
        _binder(tmp_path, output_guard={"must_not_exist": True})
    assert out.read_bytes() == b"someone else's file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Binder.pdf", "source.pdf"]


@pytest.mark.parametrize("taken", ["nobody", "written into", "replaced", "replaced before"])
def test_a_failed_save_leaves_no_empty_file_and_no_one_elses_gone(tmp_path: Path, monkeypatch, taken):
    out = tmp_path / "Binder.pdf"
    theirs = b"someone else's file"

    def unsupported(_temporary, _output):
        raise ValueError("this volume cannot do that")

    def someone_else():
        if taken == "written into":
            out.write_bytes(theirs)
        elif taken.startswith("replaced"):
            other = tmp_path / "other"
            other.write_bytes(theirs)
            real_replace(other, out)

    def refused(_source, _target):
        assert out.stat().st_size == 0
        someone_else()
        raise PermissionError("the volume refused")

    real_replace, real_close = os.replace, os.close

    def closed(descriptor):
        real_close(descriptor)
        if out.exists() and out.stat().st_size == 0:
            someone_else()

    monkeypatch.setattr(binder, "_publish_exclusively", unsupported)
    if taken == "replaced before":
        monkeypatch.setattr(binder.os, "close", closed)
        expected = pytest.raises(ValueError, match="export destination appeared")
    else:
        monkeypatch.setattr(binder.os, "replace", refused)
        expected = pytest.raises(PermissionError)
    with expected:
        _binder(tmp_path, output_guard={"must_not_exist": True})
    monkeypatch.undo()
    if taken == "nobody":
        assert not out.exists()
    else:
        assert out.read_bytes() == theirs
    assert not [p.name for p in tmp_path.iterdir() if p.name not in ("Binder.pdf", "source.pdf")]


def test_another_programs_empty_file_is_not_filled(tmp_path: Path, monkeypatch):
    out = tmp_path / "Binder.pdf"
    other = tmp_path / "other"
    other.touch()
    real_close = os.close
    theirs = []

    def unsupported(_temporary, _output):
        raise ValueError("this volume cannot do that")

    def closed(descriptor):
        real_close(descriptor)
        if not theirs and out.exists() and out.stat().st_size == 0:
            theirs.append(other.stat().st_ino)
            os.replace(other, out)

    monkeypatch.setattr(binder, "_publish_exclusively", unsupported)
    monkeypatch.setattr(binder.os, "close", closed)
    with pytest.raises(ValueError, match="export destination appeared"):
        _binder(tmp_path, output_guard={"must_not_exist": True})
    monkeypatch.undo()
    assert out.stat().st_size == 0 and [out.stat().st_ino] == theirs
    assert not [p.name for p in tmp_path.iterdir() if p.name not in ("Binder.pdf", "source.pdf")]


def test_a_reservation_that_is_gone_is_not_filled(tmp_path: Path, monkeypatch):
    out = tmp_path / "Binder.pdf"
    real_close, real_replace = os.close, os.replace
    gone = []

    def unsupported(_temporary, _output):
        raise ValueError("this volume cannot do that")

    def closed(descriptor):
        real_close(descriptor)
        if not gone and out.exists() and out.stat().st_size == 0:
            out.unlink()
            gone.append(True)

    def replace(source, target):
        if gone and Path(target) == out:
            out.write_bytes(b"someone else's file")
        real_replace(source, target)

    monkeypatch.setattr(binder, "_publish_exclusively", unsupported)
    monkeypatch.setattr(binder.os, "close", closed)
    monkeypatch.setattr(binder.os, "replace", replace)
    with pytest.raises(ValueError, match="export destination appeared"):
        _binder(tmp_path, output_guard={"must_not_exist": True})
    monkeypatch.undo()
    assert gone and not out.exists()


def test_a_volume_without_a_one_step_rename_still_saves(tmp_path: Path, monkeypatch):
    def unsupported(_temporary, _output):
        raise ValueError("this volume cannot do that")

    monkeypatch.setattr(binder, "_publish_exclusively", unsupported)
    with pikepdf.open(_binder(tmp_path, output_guard={"must_not_exist": True})) as pdf:
        assert len(pdf.pages) == 3
