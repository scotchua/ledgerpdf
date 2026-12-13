#!/usr/bin/env python3
"""Milestone 45: Cross-Platform Packaging, Path Hardening & Clean-Temp Verification Suite.

Exercises real packaging & runtime reliability edge cases on this Linux host and
provides the companion `verify_host_platform.py` runner for macOS (arm64/x64)
and Windows (x64) native host validation (honestly marked as unexecuted on Linux).
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, available_ocr_backends, resolve_ocr_backend


def _make_pdf(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(p), pagesize=letter)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(72, 740, "Income Statement — Client Peña & Sons (€)")
    c.setFont("Helvetica", 10)
    c.drawString(72, 700, "Revenue")
    c.drawRightString(480, 700, "$12,500.00")
    c.showPage()
    c.save()


class PackagingAndPathHardeningTests(unittest.TestCase):
    def test_paths_with_spaces_unicode_and_long_nested_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cases = [
                base / "Client Engagement 2025 (Final)" / "Q4 Financial Statement.pdf",
                base / "Cliente_Peña_2025_€_日本語" / "Declaración_2025.pdf",
                base / ("nested_folder_" + "a" * 35) / ("sub_" + "b" * 35) / ("workpaper_" + "c" * 35) / "statement.pdf",
            ]
            for pdf_p in cases:
                _make_pdf(pdf_p)
                model = analyze_pdf(str(pdf_p))
                self.assertEqual(model.page_count, 1)
                out_xlsx = pdf_p.with_suffix(".xlsx")
                rep = export_pdf_to_excel(pdf_p, out_xlsx, options=ExcelExportOptions(overwrite=True))
                self.assertTrue(Path(rep.output_path).exists())
                # Verify zero stray temp files left behind in target directory
                leftovers = [f.name for f in pdf_p.parent.iterdir() if f.name.startswith(".ledgerpdf_")]
                self.assertEqual(leftovers, [], f"Temp files leaked: {leftovers}")

    def test_graceful_unavailable_platform_backend_error(self) -> None:
        backends = available_ocr_backends()
        self.assertIsInstance(backends, list)
        if platform.system() != "Darwin":
            with self.assertRaises(DocumentIntelligenceError) as ctx:
                resolve_ocr_backend("macos-vision")
            self.assertEqual(ctx.exception.code, "OCR_BACKEND_UNAVAILABLE")
        if platform.system() != "Windows":
            with self.assertRaises(DocumentIntelligenceError) as ctx:
                resolve_ocr_backend("windows-ocr")
            self.assertEqual(ctx.exception.code, "OCR_BACKEND_UNAVAILABLE")

    def test_utf8_cli_roundtrip_with_unicode_paths(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            pdf_p = Path(td) / "Peña 2025 — Workpaper.pdf"
            _make_pdf(pdf_p)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT / "engine")
            proc = subprocess.run(
                [sys.executable, "-m", "workpaper_engine.cli"],
                input=json.dumps({
                    "cmd": "docintel_invoke",
                    "tool": "document_analyze",
                    "args": {"path": str(pdf_p)},
                    "approved_roots": [td],
                }).encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["result"]["result"]["pageCount"], 1)


if __name__ == "__main__":
    unittest.main()
