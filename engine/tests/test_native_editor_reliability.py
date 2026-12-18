"""Phase 10 tests: atomic save recovery, TOCTOU, disk-full/permission-denied, CLI refusals, and 120-page benchmark."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine import edit_copy_io
from workpaper_engine.document_intelligence.platform_utils import measured_peak_rss_mb
from workpaper_engine.native_editor.api import (
    RETAINED_HISTORY_NOTICE,
    native_edit_apply,
    native_edit_inspect,
    native_edit_preview,
)
from workpaper_engine.native_editor.models import NativeEditRefusal


def _sample_pdf(path: Path, pages: int = 1) -> str:
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    for i in range(pages):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.Resources = Dictionary(Font=Dictionary(F1=font))
        pg.Contents = pdf.make_stream(
            f"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Page {i + 1} financial narrative line.) Tj ET".encode("ascii")
        )
    pdf.save(path)
    return sha256(path.read_bytes()).hexdigest()


def test_atomic_write_interruption_toctou_existing_dest_and_enospc(tmp_path: Path, monkeypatch):
    src = tmp_path / "src.pdf"
    sha_orig = _sample_pdf(src)
    insp = native_edit_inspect({"path": str(src), "pageIndex": 0, "includePageImage": False})
    pid = insp["page"]["paragraphs"][0]["id"]
    ops = [{"kind": "replace_paragraph", "paragraphId": pid, "text": "Updated line.", "allowExpandIntoClearSpace": True}]
    prev = native_edit_preview({"path": str(src), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops})

    # 1. Existing destination file refusal
    dest_exists = tmp_path / "exists.pdf"
    dest_exists.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        native_edit_apply({
            "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
            "operations": ops, "previewId": prev["previewId"], "output": str(dest_exists),
        })
    assert dest_exists.read_bytes() == b"original"

    # 2. Simulated interrupted publish (ENOSPC / I/O failure mid-write) leaves zero partial output
    dest_fail = tmp_path / "fail_enospc.pdf"
    def boom(*_args, **_kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(edit_copy_io, "_publish_exclusively", boom)
    with pytest.raises(OSError):
        native_edit_apply({
            "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
            "operations": ops, "previewId": prev["previewId"], "output": str(dest_fail),
        })
    assert not dest_fail.exists()
    assert not list(tmp_path.glob(".ledgerpdf-edit-*"))
    monkeypatch.undo()

    # 3. Preview ID mismatch refusal (parameter tampering)
    with pytest.raises(NativeEditRefusal) as exc_pm:
        native_edit_apply({
            "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
            "operations": [{"kind": "replace_paragraph", "paragraphId": pid, "text": "Tampered!"}],
            "previewId": prev["previewId"], "output": str(tmp_path / "tampered.pdf"),
        })
    assert exc_pm.value.code == "PREVIEW_MISMATCH"

    # 4. Overwrite source refusal
    with pytest.raises(NativeEditRefusal) as exc_ow:
        native_edit_apply({
            "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
            "operations": ops, "previewId": prev["previewId"], "output": str(src),
        })
    assert exc_ow.value.code == "OVERWRITE_REFUSED"

    # 5. Source TOCTOU change between preview and apply
    _sample_pdf(src)  # mutates src bytes? Wait: change text so digest differs
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    pdf.save(src)
    with pytest.raises(NativeEditRefusal) as exc_toctou:
        native_edit_apply({
            "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
            "operations": ops, "previewId": prev["previewId"], "output": str(tmp_path / "toctou.pdf"),
        })
    assert exc_toctou.value.code == "SOURCE_CHANGED"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX directory mode 0555 does not deny file creation on Windows (needs an ACL-based test)",
)
def test_permission_denied_output_dir(tmp_path: Path):
    if os.geteuid() == 0:
        pytest.skip("Running as root ignores chmod 0555")
    src = tmp_path / "src.pdf"
    sha_orig = _sample_pdf(src)
    insp = native_edit_inspect({"path": str(src), "pageIndex": 0, "includePageImage": False})
    pid = insp["page"]["paragraphs"][0]["id"]
    ops = [{"kind": "replace_paragraph", "paragraphId": pid, "text": "Updated line."}]
    prev = native_edit_preview({"path": str(src), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops})

    ro_dir = tmp_path / "ro"
    ro_dir.mkdir()
    ro_dir.chmod(0o555)
    try:
        with pytest.raises(PermissionError):
            native_edit_apply({
                "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
                "operations": ops, "previewId": prev["previewId"], "output": str(ro_dir / "out.pdf"),
            })
    finally:
        ro_dir.chmod(0o755)


def test_cli_subprocess_boundary_and_retained_history_disclosure(tmp_path: Path):
    src = tmp_path / "cli_src.pdf"
    sha_orig = _sample_pdf(src)

    def run_cli(payload: dict) -> tuple[int, dict]:
        proc = subprocess.run(
            [sys.executable, "-m", "workpaper_engine.cli"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            cwd=str(Path(__file__).resolve().parents[1]),
            check=False,
        )
        return proc.returncode, json.loads(proc.stdout)

    rc, insp = run_cli({"cmd": "native_edit_inspect", "path": str(src), "pageIndex": 0, "includePageImage": False})
    assert rc == 0 and insp["ok"] is True
    assert insp["result"]["retainedHistoryNotice"] == RETAINED_HISTORY_NOTICE
    pid = insp["result"]["page"]["paragraphs"][0]["id"]

    ops = [{"kind": "replace_paragraph", "paragraphId": pid, "text": "CLI edited line."}]
    rc_p, prev = run_cli({"cmd": "native_edit_preview", "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops})
    assert rc_p == 0 and prev["ok"] is True

    out_pdf = tmp_path / "cli_out.pdf"
    rc_a, app = run_cli({
        "cmd": "native_edit_apply",
        "path": str(src),
        "expectedSha256": sha_orig,
        "pageIndex": 0,
        "operations": ops,
        "previewId": prev["result"]["previewId"],
        "output": str(out_pdf),
    })
    assert rc_a == 0 and app["ok"] is True
    assert out_pdf.is_file()

    # Corrupt file via CLI produces safe NativeEditRefusal JSON
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.7\ngarbage")
    rc_bad, err_bad = run_cli({"cmd": "native_edit_inspect", "path": str(corrupt), "pageIndex": 0})
    assert rc_bad == 1 and err_bad["ok"] is False and err_bad["code"] == "CORRUPT_PDF"


def test_large_document_performance_and_memory_profile(tmp_path: Path):
    big_pdf = tmp_path / "large_120p.pdf"
    sha_big = _sample_pdf(big_pdf, pages=120)

    t0 = time.perf_counter()
    insp = native_edit_inspect({"path": str(big_pdf), "pageIndex": 60, "includePageImage": False})
    t_inspect = time.perf_counter() - t0
    pid = insp["page"]["paragraphs"][0]["id"]

    ops = [{"kind": "replace_paragraph", "paragraphId": pid, "text": "Page 61 updated text."}]
    t1 = time.perf_counter()
    prev = native_edit_preview({"path": str(big_pdf), "expectedSha256": sha_big, "pageIndex": 60, "operations": ops})
    t_preview = time.perf_counter() - t1

    out_big = tmp_path / "large_120p_out.pdf"
    t2 = time.perf_counter()
    native_edit_apply({
        "path": str(big_pdf), "expectedSha256": sha_big, "pageIndex": 60,
        "operations": ops, "previewId": prev["previewId"], "output": str(out_big),
    })
    t_apply = time.perf_counter() - t2

    # macOS ru_maxrss bytes, Linux ru_maxrss KiB, Windows PeakWorkingSetSize bytes.
    # Raises rather than returning a placeholder if the peak cannot be read.
    rss_mb = measured_peak_rss_mb()
    assert rss_mb > 0
    assert t_inspect < 3.0
    assert t_preview < 3.0
    assert t_apply < 3.0
    assert rss_mb < 768
