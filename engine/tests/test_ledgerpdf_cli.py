"""The ledgerpdf command-line wrapper runs the same engine entry point as the app."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from reportlab.pdfgen import canvas

WRAPPER = Path(__file__).resolve().parents[1] / "ledgerpdf"


def _run(*args: str) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, str(WRAPPER), *args], capture_output=True, encoding="utf-8")
    return proc.returncode, json.loads(proc.stdout)


def _pdf(path: Path) -> None:
    c = canvas.Canvas(str(path))
    c.drawString(72, 720, "Cash 1,250.00")
    c.showPage()
    c.save()


def test_list_names_engine_commands():
    code, reply = _run("--list")
    assert code == 0 and reply["ok"] is True
    for name in ("probe", "stamp_copy", "table_export", "searchable_copy_batch", "page_export"):
        assert name in reply["commands"]


def test_key_value_arguments_reach_the_engine(tmp_path):
    src = tmp_path / "s.pdf"
    _pdf(src)
    out = tmp_path / "out.pdf"
    code, reply = _run("stamp_copy", f"path={src}", f"output_path={out}",
                       'footer={"center": "Page {page} of {pages}"}')
    assert code == 0, reply
    assert reply["ok"] is True and out.exists()
    assert reply["result"]["page_count"] == 1


def test_json_merge_and_refusal_exit_code(tmp_path):
    src = tmp_path / "s.pdf"
    _pdf(src)
    code, reply = _run("stamp_copy", "--json", json.dumps({"path": str(src), "output_path": str(tmp_path / "o.pdf")}))
    assert code == 1 and reply["ok"] is False
    assert "trace" not in reply


def test_bad_arguments_exit_two():
    code, reply = _run("probe", "not-a-pair")
    assert code == 2 and reply["ok"] is False
