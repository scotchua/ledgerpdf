"""Phase 6 Release Engineering Tests (Milestones 70-73: DI-007, DI-013, DI-014, DI-016)."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from workpaper_engine.document_intelligence.platform_utils import (
    canonical_path,
    find_libreoffice_exe,
    ru_maxrss_to_mb,
    verify_sha256sums_file,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_di013_every_third_party_import_declared_in_requirements_and_sbom() -> None:
    """DI-013: Every non-optional third-party import in document_intelligence (including pdfplumber)
    must be explicitly declared in engine/requirements.txt and tracked in audit_sbom_licenses.py.
    """
    sys.path.insert(0, str(REPO_ROOT / "tools/document-intelligence"))
    import audit_sbom_licenses as sbom_mod

    req_text = (REPO_ROOT / "engine/requirements.txt").read_text(encoding="utf-8")
    declared = set()
    for line in req_text.splitlines():
        clean = line.split("#", 1)[0].strip()
        if not clean:
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)", clean)
        if m:
            declared.add(m.group(1).lower().replace("_", "-"))

    # pdfplumber MUST be explicitly declared!
    assert "pdfplumber" in declared, "DI-013: pdfplumber missing from engine/requirements.txt!"
    tracked_lower = {p.lower().replace("_", "-") for p in sbom_mod.TRACKED_PYTHON_PACKAGES}
    assert "pdfplumber" in tracked_lower and "pdfminer.six" in tracked_lower

    # AST scan all production modules under engine/workpaper_engine/document_intelligence
    stdlib = set(sys.stdlib_module_names)
    pkg_dir = REPO_ROOT / "engine/workpaper_engine/document_intelligence"
    missing_from_reqs: list[str] = []
    missing_from_sbom: list[str] = []
    for py in sorted(pkg_dir.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module.split(".")[0]]
            for top in mods:
                if top in stdlib or top == "workpaper_engine":
                    continue
                dist = sbom_mod.IMPORT_TO_DIST.get(top, top)
                norm = dist.lower().replace("_", "-")
                if top not in sbom_mod.OPTIONAL_IMPORTS and norm not in declared:
                    missing_from_reqs.append(f"{py.name}:{top}->{dist}")
                if top != "winsdk" and norm not in tracked_lower:
                    missing_from_sbom.append(f"{py.name}:{top}->{dist}")

    assert not missing_from_reqs, f"Undeclared production imports in engine/requirements.txt: {missing_from_reqs}"
    assert not missing_from_sbom, f"Untracked imports in audit_sbom_licenses.py: {missing_from_sbom}"


def test_di016_physical_opencv_free_isolated_execution_and_packaging_flag() -> None:
    """DI-016: Verify the entire Document Intelligence pipeline works when `import cv2` physically
    raises ModuleNotFoundError (with LEDGERPDF_NO_OPENCV unset!), and verify build-engine.mjs --no-opencv.
    """
    build_script = (REPO_ROOT / "app/scripts/build-engine.mjs").read_text(encoding="utf-8")
    assert "--no-opencv" in build_script
    assert "'--exclude-module', 'cv2'" in build_script
    assert "libavcodec" in build_script

    runner_code = r"""
import importlib.abc
import os
import sys
import tempfile
from pathlib import Path

# Physically block ANY import of cv2 or opencv_python_headless even with LEDGERPDF_NO_OPENCV unset!
os.environ.pop("LEDGERPDF_NO_OPENCV", None)
for k in list(sys.modules):
    if k == "cv2" or k.startswith("cv2.") or "opencv" in k:
        del sys.modules[k]

class BlockCv2Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "cv2" or fullname.startswith("cv2.") or "opencv" in fullname:
            raise ModuleNotFoundError(f"Physically absent in OpenCV-free distribution: {fullname}")
        return None

sys.meta_path.insert(0, BlockCv2Finder())

# Confirm cv2 physically fails to import
try:
    import cv2  # noqa: F401
    raise AssertionError("cv2 must raise ModuleNotFoundError in isolated OpenCV-free test")
except ModuleNotFoundError:
    pass

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.export_pptx import PptxExportOptions, export_pdf_to_pptx
from workpaper_engine.document_intelligence.export_word import WordExportOptions, export_pdf_to_word
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.preprocess import PreprocessOptions, preprocess_for_ocr
from workpaper_engine.document_intelligence.tables import extract_tables
from workpaper_engine.document_intelligence.tax_forms import recognize_tax_form_pdf

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    dig = root / "digital.pdf"
    c = canvas.Canvas(str(dig), pagesize=letter)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(72, 740, "Form W-2 Wage and Tax Statement 2024")
    c.setFont("Helvetica", 10)
    c.drawString(72, 705, "Account")
    c.drawRightString(420, 705, "Amount")
    c.drawString(72, 685, "Box 1 Wages, tips, other compensation")
    c.drawRightString(420, 685, "$85,000.00")
    c.drawString(72, 665, "Total")
    c.drawRightString(420, 665, "$85,000.00")
    c.showPage()
    c.save()

    scan = root / "scan.pdf"
    img = Image.new("RGB", (900, 300), (252, 252, 252))
    d = ImageDraw.Draw(img)
    d.text((40, 40), "RECEIPT TOTAL $1,250.00", fill=(10, 10, 10))
    img.save(str(scan), "PDF", resolution=150.0)

    # Exercise ALL core Document Intelligence workflows with cv2 physically absent!
    model = analyze_pdf(str(dig))
    assert model.page_count == 1
    prep = preprocess_for_ocr(img, PreprocessOptions())
    assert prep.ocr_image.size[0] > 0
    ores = ocr_pdf(str(scan), options=OcrOptions(backend="tesseract"))
    assert len(ores["pages"]) == 1
    tbls = extract_tables(str(dig))
    assert len(tbls.tables) >= 1
    export_pdf_to_excel(str(dig), root / "out.xlsx", options=ExcelExportOptions(overwrite=True))
    export_pdf_to_word(str(dig), root / "out.docx", options=WordExportOptions(overwrite=True))
    export_pdf_to_pptx(str(dig), root / "out.pptx", options=PptxExportOptions(overwrite=True))
    tax = recognize_tax_form_pdf(str(dig))
    assert tax.form_type == "W-2" and tax.tax_year == 2024

assert "cv2" not in sys.modules, "cv2 must NEVER be loaded in OpenCV-free mode!"
print("OPENCV_FREE_ISOLATED_OK")
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "engine")
    env.pop("LEDGERPDF_NO_OPENCV", None)
    proc = subprocess.run([sys.executable, "-c", runner_code], capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, f"OpenCV-free isolated subprocess failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    assert "OPENCV_FREE_ISOLATED_OK" in proc.stdout


def test_di014_macos_ru_maxrss_bytes_vs_linux_kib_units() -> None:
    """DI-014: macOS getrusage().ru_maxrss is in BYTES, while Linux is in KiB (1024x difference)."""
    # 100 MiB = 104,857,600 bytes (macOS) = 102,400 KiB (Linux)
    assert ru_maxrss_to_mb(104_857_600, "darwin") == 100.0
    assert ru_maxrss_to_mb(102_400, "linux") == 100.0
    # Ensure Darwin is NOT inflated by 1024x!
    assert ru_maxrss_to_mb(104_857_600, "darwin") < 1000.0


def test_di014_windows_peak_memory_passes_a_full_width_process_handle(monkeypatch) -> None:
    """DI-014: an undeclared handle is cut to 32 bits, and the reading was then always zero."""
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace

    from workpaper_engine.document_intelligence import platform_utils

    class Call:
        argtypes = restype = None

        def __init__(self, body):
            self.body = body

        def __call__(self, *args):
            return self.body(*args)

    def fill(_handle, counters, _size):
        counters._obj.PeakWorkingSetSize = 100 * 1024 * 1024
        return 1

    current, read = Call(lambda: 2**64 - 1), Call(fill)
    monkeypatch.setattr(platform_utils, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(GetCurrentProcess=current),
        psapi=SimpleNamespace(GetProcessMemoryInfo=read)), raising=False)
    assert platform_utils.peak_rss_mb() == 100.0
    assert current.restype is wintypes.HANDLE
    assert read.argtypes[0] is wintypes.HANDLE


def test_di007_cross_platform_sha256sums_canonical_path_and_libreoffice_lookup() -> None:
    """DI-007: Pure-Python SHA256SUMS verifier, symlink canonicalization, and env-overridable LibreOffice lookup."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        f1 = root / "sample.txt"
        f1.write_text("ledgerpdf cross-platform check", encoding="utf-8")
        h1 = hashlib.sha256(f1.read_bytes()).hexdigest()
        sums = root / "SHA256SUMS.txt"
        sums.write_text(f"{h1}  sample.txt\n", encoding="utf-8")

        checked, errs = verify_sha256sums_file(sums)
        assert checked == 1 and errs == []

        # Tampering must be caught deterministically without relying on Linux `sha256sum`
        f1.write_text("TAMPERED", encoding="utf-8")
        checked2, errs2 = verify_sha256sums_file(sums)
        assert checked2 == 1 and len(errs2) == 1 and errs2[0].startswith("MISMATCH:")

        # Symlink canonicalization (parallels macOS /var -> /private/var)
        link = root / "alias_sample.txt"
        link.symlink_to(f1)
        assert canonical_path(link) == canonical_path(f1)

        # Env override for LibreOffice path discovery
        fake_lo = root / "soffice"
        fake_lo.write_text("#!/bin/sh\n", encoding="utf-8")
        prev = os.environ.get("WPT_LIBREOFFICE")
        try:
            os.environ["WPT_LIBREOFFICE"] = str(fake_lo)
            assert find_libreoffice_exe() == str(fake_lo)
        finally:
            if prev is None:
                os.environ.pop("WPT_LIBREOFFICE", None)
            else:
                os.environ["WPT_LIBREOFFICE"] = prev
