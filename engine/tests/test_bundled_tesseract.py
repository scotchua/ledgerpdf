"""The packaged Windows engine brings its own Tesseract and must use that one."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from workpaper_engine import bundled_tesseract, ocr
from workpaper_engine.document_intelligence import ocr_engine


@pytest.fixture
def packaged(tmp_path, monkeypatch):
    """A packaged engine folder with a bundled Tesseract, on a PC that has another."""
    name = "tesseract.exe" if os.name == "nt" else "tesseract"
    engine = tmp_path / "engine"
    other = tmp_path / "other"
    for folder in (engine / "tesseract", other):
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"")
        (folder / name).chmod(0o755)
    for data in bundled_tesseract.DATA:
        (engine / "tesseract" / "tessdata" / data).parent.mkdir(parents=True, exist_ok=True)
        (engine / "tesseract" / "tessdata" / data).write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable_for_test", sys.executable, raising=False)
    monkeypatch.setattr(sys, "executable", str(engine / "workpaper-engine"))
    monkeypatch.setenv("PATH", str(other))
    monkeypatch.setenv("TESSDATA_PREFIX", str(other / "old-tessdata"))
    monkeypatch.delenv("WPT_TESSERACT", raising=False)
    return engine / "tesseract" / name, other / name


@pytest.mark.parametrize("find", [ocr._tesseract_exe, ocr_engine._find_tesseract_exe])
def test_bundled_copy_wins_over_one_on_the_pc(packaged, find):
    assert os.path.samefile(find(), packaged[0])


@pytest.mark.parametrize("find", [ocr._tesseract_exe, ocr_engine._find_tesseract_exe])
@pytest.mark.parametrize("left_over", ["another copy", "a copy since removed"])
def test_a_setting_from_an_older_install_changes_nothing(packaged, monkeypatch, find, left_over):
    monkeypatch.setenv("WPT_TESSERACT", str(packaged[1]))
    if left_over == "a copy since removed":
        packaged[1].unlink()
    assert os.path.samefile(find(), packaged[0])


def test_without_a_bundled_copy_each_route_chooses_as_it_always_did(packaged, monkeypatch, tmp_path):
    packaged[0].unlink()
    chosen = tmp_path / "chosen"
    chosen.write_bytes(b"")
    monkeypatch.setenv("WPT_TESSERACT", str(chosen))
    assert ocr._tesseract_exe() == str(chosen)
    assert os.path.samefile(ocr_engine._find_tesseract_exe(), packaged[1])


def test_any_spelling_of_the_bundled_program_gets_its_own_data(packaged):
    exe = packaged[0]
    spellings = [exe.parent / ".." / "tesseract" / exe.name, exe.parent.with_name("TESSERACT") / exe.name.upper()]
    for spelled in spellings:
        if spelled.exists():  # the second only where names ignore case, as on Windows
            assert os.path.samefile(os.path.dirname(bundled_tesseract.tessdata_prefix(str(spelled))), exe.parent)


@pytest.mark.parametrize("find", [ocr._tesseract_exe, ocr_engine._find_tesseract_exe])
def test_falls_back_when_nothing_is_bundled(packaged, find):
    packaged[0].unlink()
    assert os.path.samefile(find(), packaged[1])


@pytest.mark.parametrize("environment", [ocr._tesseract_env, ocr_engine._tesseract_env])
def test_bundled_copy_never_reads_another_versions_data(packaged, environment, tmp_path):
    own = environment(str(tmp_path / "page.png"), bundled_tesseract.bundled_exe())
    assert os.path.samefile(os.path.dirname(own["TESSDATA_PREFIX"]), packaged[0].parent)
    other = environment(str(tmp_path / "page.png"), str(packaged[1]))
    assert other["TESSDATA_PREFIX"] == os.environ["TESSDATA_PREFIX"]


def test_language_list_comes_from_the_bundled_data(packaged, monkeypatch):
    seen = {}

    run = subprocess.run

    def fake_run(command, **options):
        seen.update(exe=command[0], prefix=options["env"]["TESSDATA_PREFIX"])
        # What it prints from a folder such as C:\\Users\\\u0141ukasz, in UTF-8. Byte 0x81 is one code page 1252 cannot read.
        says = "List of available languages in \u0141\u0141ukasz\u0141/tessdata (2):\neng\nosd\n".encode()
        assert b"\x81" in says
        code = f"import sys; sys.stdout.buffer.write({says!r})"
        return run([sys.executable_for_test, "-c", code], **{**options, "env": None})

    monkeypatch.setattr(ocr_engine.subprocess, "run", fake_run)
    # The encoding Python uses on such a PC when a call does not name one.
    monkeypatch.setattr("locale.getencoding", lambda: "cp1252")
    monkeypatch.setattr("subprocess._text_encoding", lambda: "cp1252")
    tesseract = next(b for b in ocr_engine.available_ocr_backends() if b["name"] == "tesseract")
    assert os.path.samefile(seen["exe"], packaged[0])
    assert os.path.samefile(os.path.dirname(seen["prefix"]), packaged[0].parent)
    assert tesseract["languages"] == ["eng", "osd"]


def test_another_copys_language_list_is_read_as_it_always_was(packaged, monkeypatch):
    packaged[0].unlink()
    seen = {}

    def fake_run(command, **options):
        seen.update(options, exe=command[0])
        return subprocess.CompletedProcess(command, 0, "List:\neng\n", "")

    monkeypatch.setattr(ocr_engine.subprocess, "run", fake_run)
    ocr_engine.available_ocr_backends()
    assert os.path.samefile(seen.pop("exe"), packaged[1])
    assert seen == {"capture_output": True, "text": True, "timeout": 10}


@pytest.mark.parametrize("lost", [*bundled_tesseract.DATA, "everything"])
def test_a_bundled_copy_that_lost_its_data_is_not_used(packaged, lost):
    """It would read whatever language data is in the folder it is started from."""
    data = packaged[0].parent / "tessdata"
    shutil.rmtree(data) if lost == "everything" else (data / lost).unlink()
    assert bundled_tesseract.bundled_exe() is None
    for find in (ocr._tesseract_exe, ocr_engine._find_tesseract_exe):
        assert os.path.samefile(find(), packaged[1])


@pytest.fixture
def damaged(packaged, monkeypatch):
    """Our copy lost its data, and both PATH and an old setting still lead to it."""
    (packaged[0].parent / "tessdata" / "eng.traineddata").unlink()
    monkeypatch.setenv("WPT_TESSERACT", str(packaged[0].parent / ".." / "tesseract" / packaged[0].name))
    monkeypatch.setenv("PATH", os.pathsep.join([str(packaged[0].parent), str(packaged[1].parent)]))
    monkeypatch.setenv("ProgramFiles", str(packaged[0].parents[1]))
    return packaged


FINDERS = [ocr._tesseract_exe, ocr_engine._find_tesseract_exe, bundled_tesseract.on_path]


@pytest.mark.parametrize("find", FINDERS)
def test_nothing_on_the_pc_can_bring_a_damaged_copy_back(damaged, find):
    assert os.path.samefile(find(), damaged[1])


@pytest.mark.parametrize("find", FINDERS)
@pytest.mark.parametrize("path", ["ours twice", "ours only", "empty"])
def test_with_no_other_copy_a_damaged_one_is_reported_missing(damaged, monkeypatch, find, path):
    ours = str(damaged[0].parent)
    monkeypatch.setenv("PATH", {"ours twice": os.pathsep.join([ours, os.path.join(ours, "")]), "ours only": ours, "empty": ""}[path])
    is_file = ocr_engine.Path.is_file
    # This computer may have a Tesseract of its own in one of the usual places.
    monkeypatch.setattr(ocr_engine.Path, "is_file", lambda self: is_file(self) and damaged[0].parents[2] in self.parents)
    assert find() is None
    assert ocr._tesseract_available() is False


def test_a_setting_by_name_leads_past_a_damaged_copy(damaged, monkeypatch):
    monkeypatch.setenv("WPT_TESSERACT", "tesseract")
    assert os.path.samefile(ocr._tesseract_exe(), damaged[1])


def test_source_checkout_has_no_bundled_copy(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert bundled_tesseract.bundled_exe() is None
    # Everything else is taken as it is found.
    assert bundled_tesseract.another("anything") == "anything"
    assert bundled_tesseract.on_path() == shutil.which("tesseract")
