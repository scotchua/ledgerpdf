"""The packaged Windows engine brings its own Tesseract and must use that one."""

from __future__ import annotations

import os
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
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(engine / "workpaper-engine"))
    monkeypatch.setenv("PATH", str(other))
    monkeypatch.setenv("TESSDATA_PREFIX", str(other / "old-tessdata"))
    monkeypatch.delenv("WPT_TESSERACT", raising=False)
    return engine / "tesseract" / name, other / name


@pytest.mark.parametrize("find", [ocr._tesseract_exe, ocr_engine._find_tesseract_exe])
def test_bundled_copy_wins_over_one_on_the_pc(packaged, find):
    assert os.path.samefile(find(), packaged[0])


@pytest.mark.parametrize("find", [ocr._tesseract_exe, ocr_engine._find_tesseract_exe])
def test_an_explicit_choice_still_wins(packaged, monkeypatch, find):
    monkeypatch.setenv("WPT_TESSERACT", str(packaged[1]))
    assert os.path.samefile(find(), packaged[1])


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

    def fake_run(command, **options):
        seen.update(exe=command[0], prefix=options["env"]["TESSDATA_PREFIX"])
        return subprocess.CompletedProcess(command, 0, "List of available languages (2):\neng\nosd\n", "")

    monkeypatch.setattr(ocr_engine.subprocess, "run", fake_run)
    tesseract = next(b for b in ocr_engine.available_ocr_backends() if b["name"] == "tesseract")
    assert os.path.samefile(seen["exe"], packaged[0])
    assert os.path.samefile(os.path.dirname(seen["prefix"]), packaged[0].parent)
    assert tesseract["languages"] == ["eng", "osd"]


def test_source_checkout_has_no_bundled_copy(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert bundled_tesseract.bundled_exe() is None
