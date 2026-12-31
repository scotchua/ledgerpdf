"""The packaged Windows app brings its own Tesseract and uses that one or none."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image

from workpaper_engine import bundled_tesseract, ocr
from workpaper_engine.document_intelligence import ocr_engine

PYTHON = sys.executable
FINDERS = [ocr._tesseract_exe, ocr_engine._find_tesseract_exe, lambda: bundled_tesseract.find(lambda: shutil.which("tesseract"))]


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A PC with a working Tesseract that PATH and every setting lead to. Nothing is bundled yet."""
    other = tmp_path / "other" / "Tesseract-OCR"
    other.mkdir(parents=True)
    exe = other / ("tesseract.exe" if os.name == "nt" else "tesseract")
    exe.write_bytes(b"")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(other))
    monkeypatch.setenv("WPT_TESSERACT", str(exe))
    monkeypatch.setenv("TESSDATA_PREFIX", str(other / "old-tessdata"))
    monkeypatch.setenv("ProgramFiles", str(other.parent))
    return exe


@pytest.fixture
def packaged(pc, tmp_path, monkeypatch):
    """The packaged Windows app on that PC, with its own Tesseract."""
    own = tmp_path / "engine" / "tesseract"
    (own / "tessdata" / "configs").mkdir(parents=True)
    for name in ("tesseract.exe", *(f"tessdata/{data}" for data in bundled_tesseract.DATA)):
        (own / name).write_bytes(b"")
    # Empty stand-ins for the shipped files.
    monkeypatch.setattr(bundled_tesseract, "DATA", dict.fromkeys(bundled_tesseract.DATA, sha256(b"").hexdigest()))
    monkeypatch.setattr(bundled_tesseract, "PROGRAM", sha256(b"").hexdigest())
    monkeypatch.setattr(sys, "executable", str(own.parent / "workpaper-engine.exe"))
    monkeypatch.setattr(bundled_tesseract, "ours_only", lambda: True)
    return own


@pytest.mark.parametrize("find", FINDERS)
def test_the_packaged_app_uses_its_own_copy(packaged, find):
    assert os.path.samefile(find(), packaged / "tesseract.exe")


@pytest.mark.parametrize("find", FINDERS)
@pytest.mark.parametrize("lost", ["tesseract.exe", "tessdata", *(f"tessdata/{data}" for data in bundled_tesseract.DATA)])
def test_a_damaged_copy_is_never_replaced_by_another(packaged, find, lost):
    gone = packaged / lost
    shutil.rmtree(gone) if gone.is_dir() else gone.unlink()
    assert find() is None
    assert ocr._tesseract_available() is False


@pytest.mark.parametrize("find", FINDERS)
@pytest.mark.parametrize("name", ["tesseract.exe", *(f"tessdata/{data}" for data in bundled_tesseract.DATA)])
def test_a_file_that_is_not_the_one_we_shipped_counts_as_damaged(packaged, find, name):
    assert find()
    (packaged / name).write_bytes(b"another version, or half a file")
    assert find() is None
    assert ocr._tesseract_available() is False
    (packaged / name).write_bytes(b"")
    assert find()


@pytest.mark.parametrize("find", FINDERS)
def test_an_engine_that_does_not_know_its_program_reads_nothing(packaged, find, monkeypatch):
    monkeypatch.setattr(bundled_tesseract, "PROGRAM", None)
    assert find() is None


def test_the_models_expected_are_the_ones_the_build_downloads():
    pins = json.loads((Path(__file__).parents[2] / "app/scripts/lib/tesseract-sources.json").read_text())
    models = {name: digest for name, digest in bundled_tesseract.DATA.items() if name.endswith(".traineddata")}
    assert models == {pin["name"]: pin["sha256"] for pin in pins["data"]}


def test_a_damaged_copy_says_to_reinstall(packaged, monkeypatch):
    (packaged / "tessdata" / "eng.traineddata").unlink()
    monkeypatch.setattr(ocr, "_BACKENDS", (("tesseract", ocr._tesseract_available, ocr._tesseract_read),))
    words, problem, backend = ocr.ocr_page(None)
    assert (words, backend) == ([], None)
    assert problem.startswith("no OCR backend: ") and "Reinstall LedgerPDF" in problem
    with pytest.raises(ocr_engine.DocumentIntelligenceError, match="Reinstall LedgerPDF") as refused:
        ocr_engine.candidate_ocr_backends("tesseract")
    assert refused.value.code == "OCR_BACKEND_UNAVAILABLE"


def commands(monkeypatch, tmp_path):
    """Every command each route starts, with its environment."""
    started = []

    def fake_run(command, **options):
        started.append((command, options.get("env")))
        return subprocess.CompletedProcess(command, 0, "", "")

    page = tmp_path / "page.png"
    Image.new("L", (40, 40), 255).save(page)
    exe = ocr._tesseract_exe()
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", fake_run)
        ocr._tesseract_pass(str(page))
        ocr_engine._tesseract_osd(exe, str(page))
        ocr_engine._run_tesseract_tsv(exe, Image.open(page), lang="eng", psm=6)
        ocr_engine.available_ocr_backends()
    assert len(started) >= 4
    return started


def test_every_command_names_our_data_even_if_it_has_just_gone(packaged, monkeypatch, tmp_path):
    find = bundled_tesseract.find

    def find_then_lose(otherwise):
        found = find(otherwise) or str(packaged / "tesseract.exe")
        shutil.rmtree(packaged / "tessdata", ignore_errors=True)
        return found

    monkeypatch.setattr(bundled_tesseract, "find", find_then_lose)
    for command, env in commands(monkeypatch, tmp_path):
        assert os.path.dirname(command[0]) == str(packaged.resolve()) or os.path.dirname(command[0]) == str(packaged)
        assert command[1:3] == ["--tessdata-dir", str(packaged.resolve() / "tessdata")]
        assert "TESSDATA_PREFIX" not in env


def test_elsewhere_commands_and_data_are_as_they_were(pc, monkeypatch, tmp_path):
    for command, env in commands(monkeypatch, tmp_path):
        assert os.path.samefile(command[0], pc)
        assert "--tessdata-dir" not in command
        assert env is None or env["TESSDATA_PREFIX"] == os.environ["TESSDATA_PREFIX"]


def test_elsewhere_each_route_chooses_as_it_always_did(pc, monkeypatch, tmp_path):
    chosen = tmp_path / "chosen"
    chosen.write_bytes(b"")
    monkeypatch.setenv("WPT_TESSERACT", str(chosen))
    assert ocr._tesseract_exe() == str(chosen)
    assert os.path.samefile(ocr_engine._find_tesseract_exe(), pc)


def languages(monkeypatch, says):
    seen = {}
    run = subprocess.run

    def fake_run(command, **options):
        seen.update(options)
        return run([PYTHON, "-c", f"import sys; sys.stdout.buffer.write({says!r})"], **{**options, "env": None})

    monkeypatch.setattr(ocr_engine.subprocess, "run", fake_run)
    # The encoding Python uses on a western PC when a call does not name one.
    monkeypatch.setattr("locale.getencoding", lambda: "cp1252")
    monkeypatch.setattr("subprocess._text_encoding", lambda: "cp1252")
    found = next(b for b in ocr_engine.available_ocr_backends() if b["name"] == "tesseract")
    return found["languages"], seen


def test_our_language_list_is_read_as_utf8(packaged, monkeypatch):
    # What it prints from a folder such as C:\\Users\\\u0141ukasz. Byte 0x81 is one code page 1252 cannot read.
    says = "List of available languages in \u0141\u0141ukasz\u0141/tessdata (2):\neng\nosd\n".encode()
    assert b"\x81" in says
    assert languages(monkeypatch, says)[0] == ["eng", "osd"]


def test_another_copys_language_list_is_read_as_it_always_was(pc, monkeypatch):
    found, options = languages(monkeypatch, "List:\neng\nfran\u00e7ais\n".encode("cp1252"))
    assert found == ["eng", "fran\u00e7ais"]
    assert options == {"capture_output": True, "text": True, "timeout": 10}


@pytest.mark.parametrize("platform, frozen, expected",
                         [("win32", True, True), ("win32", False, False), ("darwin", True, False), ("linux", True, False)])
def test_only_the_packaged_windows_app_is_limited_to_its_own(monkeypatch, platform, frozen, expected):
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", platform)
        patch.setattr(sys, "frozen", frozen, raising=False)
        limited = bundled_tesseract.ours_only()
    assert limited is expected
