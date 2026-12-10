import json
from pathlib import Path
import subprocess
import sys

import pytest


ENGINE_ROOT = Path(__file__).resolve().parents[1]

_CLI_BOOTSTRAP = r"""
import runpy
import sys
import types


def install(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    sys.modules[name] = module


install("pikepdf", open=lambda _path: None)
install("workpaper_engine.session_store", clean_copy=lambda *_args: None)
install("workpaper_engine.binder", export_binder=lambda spec: spec)
install("workpaper_engine.probe", probe_pdf=lambda path: {"path": path})
install("workpaper_engine.sheets", read_cells=lambda path: {"path": path})
install("workpaper_engine.sources", materialize_source=lambda path: path)
install("workpaper_engine.text", extract_text=lambda spec: spec)
install("workpaper_engine.graphic_stamps",
        canonicalize_stamp=lambda cmd: {},
        normalized_asset=lambda asset: asset)
install("workpaper_engine.page_export",
        export_pages=lambda cmd: {"files": [], "pages": 0, "format": "png"})
runpy.run_module("workpaper_engine.cli", run_name="__main__")
"""


def run_cli(payload: str) -> tuple[subprocess.CompletedProcess[str], dict]:
    completed = subprocess.run(
        [sys.executable, "-c", _CLI_BOOTSTRAP],
        cwd=ENGINE_ROOT,
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    return completed, json.loads(completed.stdout)


def test_ping_exits_zero() -> None:
    completed, reply = run_cli('{"cmd":"ping"}')

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert reply["ok"] is True
    assert reply["engine"] == "workpaper_engine"


@pytest.mark.parametrize("payload", ["{", "[]", '"ping"', '{"cmd":"probe"}'])
def test_malformed_input_is_refused_with_failure_exit(payload: str) -> None:
    completed, reply = run_cli(payload)

    assert completed.returncode == 1
    assert completed.stderr == ""
    assert reply["ok"] is False
    assert reply["error"]


def test_unsupported_command_is_refused_with_failure_exit() -> None:
    completed, reply = run_cli('{"cmd":"not-a-command"}')

    assert completed.returncode == 1
    assert completed.stderr == ""
    assert reply == {"ok": False, "error": "unknown cmd: 'not-a-command'"}
