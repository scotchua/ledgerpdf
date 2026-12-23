"""Phase 10 tests: atomic save recovery, TOCTOU, disk-full/permission-denied, CLI refusals, and 120-page benchmark."""

from __future__ import annotations

import errno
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
from workpaper_engine.document_intelligence.platform_utils import peak_rss_mb
from workpaper_engine.native_editor import content_parser
from workpaper_engine.native_editor.api import (
    RETAINED_HISTORY_NOTICE,
    _canonical_preview_id,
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


def test_permission_denied_output_dir(tmp_path: Path, monkeypatch):
    src = tmp_path / "src.pdf"
    sha_orig = _sample_pdf(src)
    insp = native_edit_inspect({"path": str(src), "pageIndex": 0, "includePageImage": False})
    pid = insp["page"]["paragraphs"][0]["id"]
    ops = [{"kind": "replace_paragraph", "paragraphId": pid, "text": "Updated line."}]
    prev = native_edit_preview({"path": str(src), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops})

    ro_dir = tmp_path / "ro"
    ro_dir.mkdir()
    output = ro_dir / "out.pdf"
    request = {
        "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
        "operations": ops, "previewId": prev["previewId"], "output": str(output),
    }

    def assert_save_refused():
        with pytest.raises(PermissionError) as failure:
            native_edit_apply(request)
        assert failure.value.errno == errno.EACCES
        assert not output.exists()
        assert not list(ro_dir.iterdir())
        assert sha256(src.read_bytes()).hexdigest() == sha_orig

    real_mkstemp = edit_copy_io.tempfile.mkstemp

    def deny_output_tempfile(*args, **kwargs):
        if kwargs.get("dir") == ro_dir and kwargs.get("prefix") == ".ledgerpdf-edit-":
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(ro_dir))
        return real_mkstemp(*args, **kwargs)

    with monkeypatch.context() as denied:
        denied.setattr(edit_copy_io.tempfile, "mkstemp", deny_output_tempfile)
        assert_save_refused()

    if os.name == "posix" and os.geteuid() != 0:
        ro_dir.chmod(0o555)
        try:
            assert_save_refused()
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

    rss_mb = peak_rss_mb()
    assert t_inspect < 3.0
    assert t_preview < 3.0
    assert t_apply < 3.0
    assert 0 < rss_mb < 768


def test_p02_image_swap_refusal_and_confidential_safe_provenance(tmp_path: Path):
    src = tmp_path / "src.pdf"
    sha_orig = _sample_pdf(src)
    img = tmp_path / "badge.png"
    from PIL import Image
    Image.new("RGB", (24, 24), (255, 0, 0)).save(img, format="PNG")

    ops_img = [{"kind": "insert_image", "imagePath": str(img), "spec": {"bbox": [72, 300, 120, 348]}}]
    prev_img = native_edit_preview({"path": str(src), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops_img})
    # Overwrite badge.png on disk with blue before apply -> MUST raise PREVIEW_MISMATCH
    Image.new("RGB", (24, 24), (0, 0, 255)).save(img, format="PNG")
    out_img = tmp_path / "out_img.pdf"
    with pytest.raises(NativeEditRefusal) as exc_swap:
        native_edit_apply({
            "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
            "operations": ops_img, "previewId": prev_img["previewId"], "output": str(out_img),
        })
    assert exc_swap.value.code == "PREVIEW_MISMATCH"
    assert not out_img.exists()

    # Confidential-safe provenance: sensitive deleted text must NOT appear verbatim in edit provenance
    insp = native_edit_inspect({"path": str(src), "pageIndex": 0, "includePageImage": False})
    pid = insp["page"]["paragraphs"][0]["id"]
    ops_p = [{"kind": "replace_paragraph", "paragraphId": pid, "text": "Redacted summary line."}]
    prev_p = native_edit_preview({"path": str(src), "expectedSha256": sha_orig, "pageIndex": 0, "operations": ops_p})
    out_p = tmp_path / "out_para.pdf"
    native_edit_apply({
        "path": str(src), "expectedSha256": sha_orig, "pageIndex": 0,
        "operations": ops_p, "previewId": prev_p["previewId"], "output": str(out_p),
    })
    raw_pdf_bytes = out_p.read_bytes()
    from workpaper_engine import edit_copy
    with pikepdf.open(out_p) as p_saved:
        prov = edit_copy.read_edit_provenance(p_saved)
        prov_str = json.dumps(prov)
        assert "Page 1 financial narrative line." not in prov_str
        assert "Redacted summary line." not in prov_str
    _ = raw_pdf_bytes



def _assert_partial_page_refuses_edit(request, output):
    with pytest.raises(NativeEditRefusal) as preview_error:
        native_edit_preview(request)
    assert preview_error.value.code == "PAGE_INSPECTION_INCOMPLETE"
    assert "simpler PDF export" in preview_error.value.message
    assert preview_error.value.details["warnings"]

    # Simulate a matching Preview ID issued before incomplete pages were blocked.
    preview_id = _canonical_preview_id(
        request["expectedSha256"], request["pageIndex"], request["operations"]
    )
    with pytest.raises(NativeEditRefusal) as apply_error:
        native_edit_apply({**request, "previewId": preview_id, "output": str(output)})
    assert apply_error.value.to_dict() == preview_error.value.to_dict()
    assert not output.exists()
    assert sha256(Path(request["path"]).read_bytes()).hexdigest() == request["expectedSha256"]


def test_partial_page_blocks_transform_and_insert_but_complete_page_is_editable(tmp_path, monkeypatch):
    monkeypatch.setattr(content_parser, "MAX_PAGE_OPERATORS", 32)
    source = tmp_path / "partly-inspectable.pdf"
    with pikepdf.Pdf.new() as pdf:
        first_image = pdf.make_stream(
            bytes([240, 66, 90]), Type=Name.XObject, Subtype=Name.Image,
            Width=1, Height=1, ColorSpace=Name.DeviceRGB, BitsPerComponent=8,
        )
        second_image = pdf.make_stream(
            bytes([10, 20, 255]), Type=Name.XObject, Subtype=Name.Image,
            Width=1, Height=1, ColorSpace=Name.DeviceRGB, BitsPerComponent=8,
        )
        nonpainting_form = pdf.make_stream(
            b"q Q\n" * 16, Type=Name.XObject, Subtype=Name.Form,
            BBox=Array([0, 0, 300, 300]), Resources=Dictionary(),
        )
        for between in (b"/Padding Do\n", b""):
            page = pdf.add_blank_page(page_size=(300, 300))
            page.Resources = Dictionary(XObject=Dictionary(
                First=first_image, Second=second_image, Padding=nonpainting_form,
            ))
            page.Contents = pdf.make_stream(
                b"q 30 0 0 30 100 100 cm /First Do Q\n" + between
                + b"q 30 0 0 30 140 100 cm /Second Do Q\n"
            )
        pdf.save(source)

    request = {"path": str(source), "pageIndex": 0, "includePageImage": False}
    inspection = native_edit_inspect(request)
    partial = inspection["page"]
    assert partial["truncated"]
    assert len(partial["images"]) == 1
    request["expectedSha256"] = inspection["sha256"]

    transform = {
        "kind": "transform_image", "objectId": partial["images"][0]["id"],
        "patch": {"dxPt": 40}, "refuseOverlap": True,
    }
    insert = {"kind": "insert_vector", "spec": {
        "shape": "rectangle", "bbox": [40, 40, 60, 60], "fillRgb": [0, 1, 0],
    }}
    for op in (transform, insert):
        _assert_partial_page_refuses_edit({**request, "operations": [op]}, tmp_path / "blocked.pdf")

    complete_request = {**request, "pageIndex": 1}
    complete = native_edit_inspect(complete_request)["page"]
    assert not complete["truncated"]
    assert len(complete["images"]) == 2
    with pytest.raises(NativeEditRefusal) as overlap:
        native_edit_preview({
            **complete_request, "operations": [{**transform, "objectId": complete["images"][0]["id"]}],
        })
    assert overlap.value.code == "OBJECT_OVERLAP_REFUSED"

    complete_request["operations"] = [insert]
    preview = native_edit_preview(complete_request)
    saved = tmp_path / "complete-page-edit.pdf"
    native_edit_apply({
        **complete_request, "output": str(saved), "previewId": preview["previewId"],
        "expectedEditedSha256": preview["editedSha256"],
    })
    assert native_edit_inspect({**complete_request, "path": str(saved), "expectedSha256": None})[
        "page"
    ]["vectors"]
    assert sha256(source.read_bytes()).hexdigest() == request["expectedSha256"]


def test_edit_batch_refuses_when_previous_operation_exceeds_page_inspection_limit(tmp_path, monkeypatch):
    source = tmp_path / "batch.pdf"
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(300, 300))
        page.Contents = pdf.make_stream(b"q Q")
        pdf.save(source)

    monkeypatch.setattr(content_parser, "MAX_PAGE_OPERATORS", 2)
    operations = [
        {"kind": "insert_vector", "spec": {
            "shape": "rectangle", "bbox": [x, 40, x + 20, 60], "fillRgb": [0, 1, 0],
        }}
        for x in (40, 100)
    ]
    request = {"path": str(source), "pageIndex": 0, "includePageImage": False}
    inspection = native_edit_inspect(request)
    assert not inspection["page"]["truncated"]
    request["expectedSha256"] = inspection["sha256"]
    _assert_partial_page_refuses_edit({**request, "operations": operations}, tmp_path / "blocked-batch.pdf")


@pytest.mark.parametrize("skipped_content", ["deep_form", "invalid_stream_entry"])
def test_skipped_content_sets_truncated_on_read_only_inspection(tmp_path, monkeypatch, skipped_content):
    source = tmp_path / "skipped.pdf"
    monkeypatch.setattr(content_parser, "MAX_FORM_DEPTH", 1)
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(300, 300))
        if skipped_content == "deep_form":
            inner = pdf.make_stream(
                b"q Q", Subtype=Name.Form, BBox=Array([0, 0, 300, 300]),
            )
            outer = pdf.make_stream(
                b"/Inner Do", Subtype=Name.Form, BBox=Array([0, 0, 300, 300]),
                Resources=Dictionary(XObject=Dictionary(Inner=inner)),
            )
            page.Resources = Dictionary(XObject=Dictionary(Outer=outer))
            page.Contents = pdf.make_stream(b"/Outer Do")
            warning = "deeply nested Form XObject"
        else:
            page.Contents = Array([pdf.make_stream(b"q Q"), 7])
            warning = "entries that are not streams"
        pdf.save(source)

    result = native_edit_inspect({"path": str(source), "includePageImage": False})["page"]
    assert result["truncated"]
    assert any(warning in message for message in result["warnings"])
