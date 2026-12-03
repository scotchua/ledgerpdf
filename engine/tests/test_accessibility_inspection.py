"""Static accessibility inspection returns bounded states, never PDF content."""

from __future__ import annotations

import json
from io import BytesIO
import os
import struct
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pikepdf
import pypdfium2 as pdfium
from pypdfium2 import raw as pdfium_raw
import pytest
from PIL import Image, ImageDraw
from pikepdf import Array, Dictionary, Name, String
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
import reportlab

from workpaper_engine import accessibility_inspection as inspection
from workpaper_engine import inspection_guard as guard
from workpaper_engine.cli import handle
from workpaper_engine.pdf_snapshot import MAX_SOURCE_BYTES


def _fixture(path: Path) -> None:
    raster = Image.new("RGB", (500, 120), "white")
    ImageDraw.Draw(raster).text((20, 30), "Raster words", fill="black")
    font = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    pdfmetrics.registerFont(TTFont("InspectionVera", str(font)))
    c = Canvas(str(path), pagesize=(612, 792), invariant=1)
    c.setTitle("Private résumé")
    c.setFont("InspectionVera", 16)
    c.drawString(60, 700, "Résumé Ω visible")
    c.showPage()
    c.drawImage(ImageReader(raster), 60, 600, width=500, height=120)
    c.showPage()
    c.showPage()
    hidden = c.beginText(60, 700)
    hidden.setTextRenderMode(3)
    hidden.textLine("Invisible OCR text")
    c.drawText(hidden)
    c.showPage()
    c.save()
    with pikepdf.open(path) as pdf:
        pdf.Root.Lang = String("en-US")
        pdf.Root.MarkInfo = Dictionary(Marked=True)
        child = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P))
        tree = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=child))
        child.P = tree
        pdf.Root.StructTreeRoot = tree
        amended = path.with_name("amended.pdf")
        pdf.save(amended)
    amended.replace(path)


def _inspect(path: Path, **kwargs) -> dict:
    return handle({"cmd": "inspect_pdf_accessibility", "path": str(path), **kwargs})["result"]


def test_scalar_only_states_and_page_cursor(tmp_path):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    first = _inspect(source, limit=2)
    assert set(first) == {"source_sha256", "page_count", "start_page_index", "limit",
                          "next_page_index", "title_state", "language_state",
                          "marked_state", "structure_tree_state", "pages"}
    assert first["page_count"] == 4
    assert first["next_page_index"] == 2
    assert (first["title_state"], first["language_state"],
            first["marked_state"], first["structure_tree_state"]) == (
                "present", "present", "marked", "present")
    assert first["pages"] == [{"page_index": 0, "text_state": "present"},
                              {"page_index": 1, "text_state": "none"}]
    second = _inspect(source, start_page_index=2, source_sha256=first["source_sha256"].upper())
    assert second["next_page_index"] is None
    assert second["pages"] == [{"page_index": 2, "text_state": "none"},
                               {"page_index": 3, "text_state": "present"}]
    serial = json.dumps([first, second])
    for private in ("Private", "résumé", "Résumé", "Raster words", "Invisible", "en-US", str(source)):
        assert private not in serial


def test_absent_empty_and_malformed_structure_and_metadata(tmp_path):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    def absent(pdf):
        for key in (Name("/StructTreeRoot"), Name("/MarkInfo"), Name("/Lang")):
            if key in pdf.Root:
                del pdf.Root[key]
        if Name("/Info") in pdf.trailer:
            del pdf.trailer[Name("/Info")]

    def empty(pdf):
        pdf.Root.StructTreeRoot = pdf.make_indirect(
            Dictionary(Type=Name.StructTreeRoot, K=Array([])))

    def blank_unmarked(pdf):
        pdf.Root.MarkInfo = Dictionary(Marked=False)
        pdf.Root.Lang = String(" ")
        pdf.docinfo.Title = String("\t")

    def malformed(pdf):
        pdf.Root.StructTreeRoot = Dictionary(Type=Name.StructTreeRoot, K=3)
        pdf.Root.MarkInfo = Dictionary(Marked=Name.Yes)
        pdf.Root.Lang = Name.en
        pdf.docinfo.Title = Name.Bad

    def wrong_parent(pdf):
        tree = pdf.Root.StructTreeRoot
        child = tree.K
        child.P = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=child))

    def optional_child_type(pdf):
        del pdf.Root.StructTreeRoot.K[Name("/Type")]

    variants = [
        ("absent", absent, ("absent", "absent", "absent", "absent")),
        ("empty", empty, ("present", "present", "marked", "empty")),
        ("blank", blank_unmarked, ("absent", "absent", "unmarked", "present")),
        ("bad", malformed, ("unknown", "unknown", "unknown", "unknown")),
        ("wrong-parent", wrong_parent, ("present", "present", "marked", "unknown")),
        ("optional-child-type", optional_child_type,
         ("present", "present", "marked", "present")),
    ]
    for label, mutate, expected in variants:
        with pikepdf.open(source) as pdf:
            mutate(pdf)
            path = tmp_path / f"{label}.pdf"
            pdf.save(path)
        result = _inspect(path, limit=1)
        assert (result["title_state"], result["language_state"],
                result["marked_state"], result["structure_tree_state"]) == expected


@pytest.mark.parametrize("argument", [
    {"start_page_index": True}, {"start_page_index": -1},
    {"start_page_index": 4}, {"start_page_index": 1},
    {"limit": True}, {"limit": 0}, {"limit": 21},
    {"source_sha256": "not-a-digest"},
    {"source_sha256": "0" * 64},
])
def test_invalid_ranges_and_stale_digest_refused(tmp_path, argument):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    with pytest.raises(ValueError):
        _inspect(source, **argument)


def test_changed_source_during_work_fails_closed(tmp_path, monkeypatch):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    original = inspection.read_pdf_snapshot
    calls = 0

    def changed(*args, **kwargs):
        nonlocal calls
        calls += 1
        data, digest = original(*args, **kwargs)
        return data, ("0" * 64 if calls == 2 else digest)

    monkeypatch.setattr(inspection, "read_pdf_snapshot", changed)
    with pytest.raises(ValueError, match="changed while it was inspected"):
        _inspect(source)


def test_page_cap_and_locked_pdf_refuse_before_text_inspection(tmp_path, monkeypatch):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)

    class Oversized:
        is_encrypted = False
        pages = range(10_001)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(inspection.pikepdf, "open", lambda *_args, **_kwargs: Oversized())
    with pytest.raises(ValueError, match="10,000 pages"):
        _inspect(source)
    monkeypatch.undo()

    locked = tmp_path / "locked.pdf"
    with pikepdf.open(source) as pdf:
        pdf.save(locked, encryption=pikepdf.Encryption(owner="owner-secret", user="user-secret"))
    with pytest.raises(ValueError, match="cannot be inspected") as exc:
        _inspect(locked)
    assert "secret" not in str(exc.value) and str(locked) not in str(exc.value)


def test_corrupt_xref_is_not_rebuilt_for_inspection(tmp_path):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    raw = source.read_bytes()
    assert b"startxref" in raw
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(raw[:raw.rfind(b"startxref")])
    with pytest.raises(ValueError, match="cannot be inspected"):
        _inspect(damaged)


def test_large_source_and_cross_reader_page_disagreement_refuse(tmp_path, monkeypatch):
    oversized = tmp_path / "oversized.pdf"
    with oversized.open("wb") as stream:
        stream.write(b"%PDF-1.7\n")
        stream.truncate(MAX_SOURCE_BYTES + 1)  # sparse file; rejected before allocation
    with pytest.raises(ValueError, match="128 MiB"):
        _inspect(oversized)

    source = tmp_path / "ordinary.pdf"
    _fixture(source)

    class DisagreeingReader:
        raw = object()
        def __init__(self, _data):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def __len__(self):
            return 3

    monkeypatch.setattr(pdfium, "PdfDocument", DisagreeingReader)
    monkeypatch.setattr(pdfium_raw,
                        "FPDF_DocumentHasValidCrossReferenceTable", lambda _doc: 1)
    with pytest.raises(ValueError, match="readers disagree"):
        _inspect(source)


def test_pdfium_xref_validity_check_fails_closed(tmp_path, monkeypatch):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    monkeypatch.setattr(pdfium_raw,
                        "FPDF_DocumentHasValidCrossReferenceTable", lambda _doc: 0)
    with pytest.raises(ValueError, match="cross-reference table is invalid"):
        _inspect(source)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses a Job Object")
def test_native_peak_memory_checkpoint_refuses_more_work(monkeypatch):
    import resource
    peak = inspection.MAX_PEAK_RSS_BYTES + 1
    if sys.platform.startswith("linux"):
        peak = (peak + 1023) // 1024
    monkeypatch.setattr(resource, "getrusage",
                        lambda _who: SimpleNamespace(ru_maxrss=peak))
    with pytest.raises(ValueError, match="inspection memory budget"):
        inspection._check_peak_memory()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS footprint monitor")
def test_mac_monitor_starts_before_parsing_and_fails_closed(tmp_path, monkeypatch):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)

    def no_monitor(*_args, **_kwargs):
        raise OSError("synthetic unavailable monitor")

    monkeypatch.setattr(guard.subprocess, "Popen", no_monitor)
    with pytest.raises(ValueError, match="without its memory monitor"):
        _inspect(source)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS footprint monitor")
def test_mac_monitor_kills_only_isolated_over_budget_child():
    script = """
import os, subprocess, sys, time
from workpaper_engine.inspection_guard import _mac_footprint
parent = os.getpid()
start = _mac_footprint(parent)[1]
reader, writer = os.pipe()
code = ('from workpaper_engine.inspection_guard import watch_inspection_parent; '
        'import sys; sys.exit(watch_inspection_parent(int(sys.argv[1]), '
        'int(sys.argv[2]), int(sys.argv[3]), 1))')
watcher = subprocess.Popen([sys.executable, '-c', code, str(parent), str(start), str(reader)],
                           pass_fds=(reader,), stdout=subprocess.PIPE)
os.close(reader)
assert watcher.stdout.readline() == b'READY\\n'
time.sleep(3)
"""
    child = subprocess.run([sys.executable, "-c", script],
                           capture_output=True, timeout=6,
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    assert child.returncode == -9, (child.returncode, child.stdout, child.stderr)
    assert child.stdout == b""  # An OOM exit cannot resemble a success envelope.


def test_guard_module_loads_without_pdf_parsers():
    child = subprocess.run([sys.executable, "-c",
                            "import sys, workpaper_engine.inspection_guard; "
                            "print(int('pikepdf' in sys.modules), "
                            "int('pypdfium2' in sys.modules), "
                            "int('workpaper_engine.cli' in sys.modules))"],
                           capture_output=True, text=True, check=True,
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    assert child.stdout.strip() == "0 0 0"
    sidecar = Path(__file__).parents[1] / "workpaper_sidecar.py"
    launched = subprocess.run([sys.executable, "-X", "importtime", str(sidecar),
                               "--watch-inspection-parent", "2", "1", "999"],
                              capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    assert launched.returncode != 0
    assert "pikepdf" not in launched.stderr
    assert "workpaper_engine.cli" not in launched.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS footprint monitor")
def test_manual_watch_invocation_without_private_pipe_cannot_signal_parent():
    start = guard._mac_footprint(os.getpid())[1]
    child = subprocess.run([sys.executable, "-m", "workpaper_engine.inspection_guard",
                            "--watch-inspection-parent", str(os.getpid()),
                            str(start), "999"], capture_output=True, timeout=3,
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    assert child.returncode != 0 and b"READY" not in child.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS footprint monitor")
def test_dead_monitor_prevents_successful_report(tmp_path, monkeypatch):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)

    class FakeMonitor:
        def __init__(self):
            self.stdout = BytesIO(b"READY\n")
            self.polls = 0

        def poll(self):
            self.polls += 1
            return None if self.polls == 1 else 1

        def wait(self, timeout=None):
            return 1

        def kill(self):
            pass

        def terminate(self):
            pass

    class FakeSelector:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def register(self, *_args):
            pass

        def select(self, timeout=None):
            return [(None, None)]

    monkeypatch.setattr(guard.subprocess, "Popen", lambda *_a, **_k: FakeMonitor())
    monkeypatch.setattr(guard.selectors, "DefaultSelector", FakeSelector)
    with pytest.raises(ValueError, match="monitor stopped unexpectedly"):
        _inspect(source, limit=1)


def test_windows_job_memory_limit_abi_and_failure_cleanup():
    class Fn:
        def __init__(self, callback):
            self.callback = callback

        def __call__(self, *args):
            return self.callback(*args)

    class Kernel:
        def __init__(self, assign=True):
            self.closed = []
            self.raw_info = None
            self.error_mode = 1
            self.GetErrorMode = Fn(lambda: self.error_mode)
            self.SetErrorMode = Fn(lambda flags: setattr(self, "error_mode", flags))
            self.CreateJobObjectW = Fn(lambda _security, _name: 123)
            self.GetCurrentProcess = Fn(lambda: 456)
            self.SetInformationJobObject = Fn(self.set_info)
            self.AssignProcessToJobObject = Fn(lambda _job, _process: int(assign))
            self.CloseHandle = Fn(lambda handle: self.closed.append(handle) or 1)

        def set_info(self, _job, _class, info, size):
            self.raw_info = (size, bytes(guard.ctypes.string_at(info, size)))
            return 1

    kernel = Kernel()
    returned, handle = guard._attach_windows_job(kernel)
    assert returned is kernel and handle == 123
    assert kernel.error_mode == 3
    size, raw = kernel.raw_info
    assert size == 144
    assert struct.unpack_from("<I", raw, 16)[0] == 0x100
    assert struct.unpack_from("<Q", raw, 112)[0] == inspection.MAX_PEAK_RSS_BYTES
    assert kernel.closed == []
    kernel.CloseHandle(handle)
    assert kernel.closed == [123]

    denied = Kernel(assign=False)
    with pytest.raises(ValueError, match="without a memory limit"):
        guard._attach_windows_job(denied)
    assert denied.closed == [123]


def test_linux_limit_and_windows_job_cleanup_are_explicit(monkeypatch):
    resource = pytest.importorskip("resource")
    original_platform = guard.sys.platform
    try:
        recorded = []
        calls = []
        def prctl(command, value, *_unused):
            calls.append((command, value))
            return 1 if command == 3 else 0
        monkeypatch.setattr(guard.ctypes, "CDLL", lambda *_a, **_k: SimpleNamespace(prctl=prctl))
        monkeypatch.setattr(resource, "getrlimit", lambda _kind: (-1, -1))
        monkeypatch.setattr(resource, "setrlimit",
                            lambda kind, limits: recorded.append((kind, limits)))
        monkeypatch.setattr(guard.sys, "platform", "linux")
        with guard._memory_guard():
            pass
        assert recorded == [(resource.RLIMIT_CORE, (0, -1)), (resource.RLIMIT_AS, (2 * 1024 * 1024 * 1024, -1)),
                            (resource.RLIMIT_AS, (-1, -1)), (resource.RLIMIT_CORE, (-1, -1))]
        assert calls == [(3, 0), (4, 0), (4, 1)]
        monkeypatch.setattr(guard.sys, "platform", "win32")
        closed = []
        monkeypatch.setattr(guard, "_attach_windows_job",
                            lambda: (SimpleNamespace(CloseHandle=lambda h: closed.append(h)), 123))
        with guard._memory_guard():
            pass
        assert closed == [123]
    finally:
        monkeypatch.setattr(guard.sys, "platform", original_platform)


def test_read_only_source_remains_byte_identical(tmp_path):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    source.chmod(0o444)
    before = sha256(source.read_bytes()).hexdigest()
    assert _inspect(source, limit=1)["source_sha256"] == before
    assert sha256(source.read_bytes()).hexdigest() == before
    assert source.stat().st_mode & 0o222 == 0


def test_text_prefix_cap_and_reader_failures_are_truthful(monkeypatch):
    class TextPage:
        def __init__(self, count, sample):
            self.count, self.sample = count, sample

        def count_chars(self):
            return self.count

        def get_text_range(self, start, length):
            assert start == 0 and length <= 4
            return self.sample

        def close(self):
            closed.append("text")

    class Page:
        def __init__(self, text_page):
            self.text_page = text_page

        def get_textpage(self):
            return self.text_page

        def close(self):
            closed.append("page")

    class Doc:
        def __init__(self, page):
            self.page = page

        def __getitem__(self, index):
            assert index == 0
            return self.page

    closed = []
    monkeypatch.setattr(inspection, "MAX_TEXT_CHARS", 4)
    assert inspection._text_state(Doc(Page(TextPage(5, "    "))), 0) == "unknown"
    assert inspection._text_state(Doc(Page(TextPage(4, "    "))), 0) == "none"
    assert inspection._text_state(Doc(Page(TextPage(4, "  "))), 0) == "unknown"
    assert inspection._text_state(Doc(Page(TextPage(5, "Ω   "))), 0) == "present"
    assert inspection._text_state(Doc(Page(TextPage(1, "\ue000"))), 0) == "unknown"
    assert inspection._text_state(Doc(Page(TextPage(1, "\u200b"))), 0) == "unknown"
    assert inspection._text_state(Doc(Page(TextPage(1, "\ufffd"))), 0) == "unknown"
    assert inspection._text_state(Doc(Page(TextPage(1, "\x01"))), 0) == "none"
    assert closed.count("page") == closed.count("text") == 8

    class BrokenPage:
        def get_textpage(self):
            raise ValueError("bad native page")

        def close(self):
            closed.append("broken page")

    assert inspection._text_state(Doc(BrokenPage()), 0) == "unknown"
    assert closed[-1] == "broken page"


def test_cli_envelope_and_no_content_leak(tmp_path):
    source = tmp_path / "ordinary.pdf"
    _fixture(source)
    proc = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"],
                          input=json.dumps({"cmd": "inspect_pdf_accessibility",
                                            "path": str(source), "limit": 1}),
                          text=True, capture_output=True, check=True)
    reply = json.loads(proc.stdout)
    assert reply["ok"] is True
    assert reply["result"]["pages"] == [{"page_index": 0, "text_state": "present"}]
    assert "résumé" not in proc.stdout and "Private" not in proc.stdout
    damaged = tmp_path / "canary-secret.pdf"
    damaged.write_bytes(source.read_bytes()[:source.read_bytes().rfind(b"startxref")])
    refused = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"],
                             input=json.dumps({"cmd": "inspect_pdf_accessibility",
                                               "path": str(damaged)}),
                             text=True, capture_output=True)
    assert refused.returncode != 0
    refusal = json.loads(refused.stdout)
    assert refusal == {"ok": False, "error": "ACCESSIBILITY_OPERATION_REFUSED"}
    assert "canary-secret" not in refused.stdout
    stale = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"],
                           input=json.dumps({"cmd": "inspect_pdf_accessibility",
                                             "path": str(source),
                                             "source_sha256": "0" * 64}),
                           text=True, capture_output=True)
    assert json.loads(stale.stdout) == {"ok": False,
                                        "error": "ACCESSIBILITY_SOURCE_CHANGED"}
