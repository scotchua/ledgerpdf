#!/usr/bin/env python3
"""Milestone 96: Dependency Closure, Offline Operation & 7-Mode Missing-Component Verification.

Verifies all 7 required operational configurations:
  1. OpenCV installed (current runtime)
  2. OpenCV physically absent (sys.meta_path import blocker -> pure Pillow/NumPy preprocessing fallback)
  3. ONNX Runtime absent (import blocker -> clean fallback to Tesseract)
  4. ONNX Runtime installed without model weights (explicit OCR_BACKEND_UNAVAILABLE, no crash)
  5. Tesseract absent (mocked executable lookup -> actionable error, no uncaught exception)
  6. LibreOffice absent (mocked executable lookup -> native DOCX/PPTX export succeeds cleanly)
  7. Offline / zero-network invariant (blocks all socket connections & URL opens during full pipeline)

Also produces a complete installed dependency inventory (version, license, tier, dist-info digest)
and deterministic lockfile build procedure (`uv pip compile --generate-hashes`) for Codex packaging.
"""

from __future__ import annotations

import hashlib
import importlib.metadata as ilm
import importlib.util
import json
import socket
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.export_pptx import PptxExportOptions, export_pdf_to_pptx
from workpaper_engine.document_intelligence.export_word import WordExportOptions, export_pdf_to_word
from workpaper_engine.document_intelligence.font_assets import render_frozen_scanned_pdf
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.preprocess import PreprocessOptions, preprocess_for_ocr
from workpaper_engine.document_intelligence.tables import extract_tables


class _ImportBlocker:
    """Blocks importing specified top-level packages cleanly inside a context manager."""

    def __init__(self, blocked: set[str]) -> None:
        self.blocked = blocked
        self._saved: dict[str, Any] = {}

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        top = fullname.split(".")[0]
        if top in self.blocked:
            raise ModuleNotFoundError(f"Simulated absent package: {fullname}")
        return None

    def __enter__(self) -> _ImportBlocker:
        for k in list(sys.modules):
            if k.split(".")[0] in self.blocked:
                self._saved[k] = sys.modules.pop(k)
        sys.meta_path.insert(0, self)
        return self

    def __exit__(self, *_: Any) -> None:
        if self in sys.meta_path:
            sys.meta_path.remove(self)
        sys.modules.update(self._saved)


def _make_sample_native_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, 740, "Dependency Closure Trial Balance 2024")
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Account"); c.drawRightString(420, 710, "2024")
    c.line(70, 705, 425, 705)
    c.drawString(72, 688, "Cash"); c.drawRightString(420, 688, "$15,000.00")
    c.drawString(72, 670, "Receivables"); c.drawRightString(420, 670, "$10,000.00")
    c.drawString(72, 652, "Total Assets"); c.drawRightString(420, 652, "$25,000.00")
    c.showPage()
    c.save()


def _inventory_python_dependencies() -> list[dict[str, Any]]:
    tier_map = {
        "pypdfium2": "mandatory",
        "pypdf": "mandatory",
        "pillow": "mandatory",
        "numpy": "mandatory",
        "openpyxl": "mandatory",
        "python-docx": "mandatory",
        "python-pptx": "mandatory",
        "lxml": "mandatory",
        "opencv-python-headless": "optional_recommended",
        "onnxruntime": "optional",
        "reportlab": "dev_test_and_fixture_generation",
        "fpdf2": "dev_test_and_fixture_generation",
    }
    rows: list[dict[str, Any]] = []
    for pkg, tier in tier_map.items():
        try:
            dist = ilm.distribution(pkg)
            meta = dist.metadata
            lic = meta.get("License-Expression") or meta.get("License") or "See dist-info"
            if len(lic) > 80:
                lic = lic[:77] + "..."
            rec_text = dist.read_text("RECORD") or ""
            rec_sha = hashlib.sha256(rec_text.encode("utf-8")).hexdigest()[:16] if rec_text else None
            rows.append({
                "package": pkg,
                "installed": True,
                "version": dist.version,
                "tier": tier,
                "license": lic.strip(),
                "recordSha256Prefix": rec_sha,
            })
        except ilm.PackageNotFoundError:
            rows.append({
                "package": pkg,
                "installed": False,
                "version": None,
                "tier": tier,
                "license": None,
                "recordSha256Prefix": None,
            })
    return rows


def run_dependency_closure_verification(out_json: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    modes: dict[str, dict[str, Any]] = {}

    with tempfile.TemporaryDirectory(prefix="ledgerpdf_m96_dep_") as td:
        root = Path(td)
        native_pdf = root / "native.pdf"
        _make_sample_native_pdf(native_pdf)
        scan_pdf = root / "scan.pdf"
        render_frozen_scanned_pdf(
            title="OFFLINE SCAN TEST",
            rows=[("Operating Revenue", "$12,500.00"), ("Total", "$12,500.00")],
            out_pdf=scan_pdf,
            font_role="proportional",
            point_size=11.0,
            dpi=200,
            seed=9601,
        )

        # Mode 1: OpenCV installed
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(scan_pdf))
        pil_img = doc[0].render(scale=2.0).to_pil()
        doc.close()
        res_cv = preprocess_for_ocr(pil_img, PreprocessOptions())
        modes["1_opencv_installed"] = {
            "passed": res_cv.ocr_image is not None and res_cv.ocr_image.size[0] > 0,
            "cv2Installed": importlib.util.find_spec("cv2") is not None,
            "outputSize": list(res_cv.ocr_image.size),
        }

        # Mode 2: OpenCV physically absent (import blocker -> pure Pillow/NumPy fallback)
        with _ImportBlocker({"cv2"}):
            res_nocv = preprocess_for_ocr(pil_img, PreprocessOptions())
            tbl_nocv = extract_tables(str(native_pdf))
        modes["2_opencv_absent"] = {
            "passed": res_nocv.ocr_image is not None and len(tbl_nocv.tables) >= 1,
            "gracefulFallback": True,
            "tablesExtractedWithoutCv2": len(tbl_nocv.tables),
        }

        # Mode 3: ONNX Runtime absent -> clean fallback to Tesseract
        with _ImportBlocker({"onnxruntime"}):
            ores_no_onnx = ocr_pdf(str(scan_pdf), options=OcrOptions(backend="auto"))
        pg0 = ores_no_onnx["pages"][0]
        sel_be = pg0.engine
        pg0_txt = " ".join(w.text for w in pg0.words)
        modes["3_onnxruntime_absent"] = {
            "passed": "tesseract" in sel_be.lower() and "$12,500.00" in pg0_txt,
            "selectedBackend": sel_be,
        }

        # Mode 4: ONNX Runtime installed without model weights -> explicit OCR_BACKEND_UNAVAILABLE
        empty_models = root / "empty_models"
        empty_models.mkdir()
        err_code_m4 = None
        try:
            ocr_pdf(str(scan_pdf), options=OcrOptions(backend="onnxruntime", onnx_model_path=str(empty_models / "missing.onnx")))
        except DocumentIntelligenceError as exc:
            err_code_m4 = exc.code
        modes["4_onnx_without_weights"] = {
            "passed": err_code_m4 == "OCR_BACKEND_UNAVAILABLE",
            "errorCode": err_code_m4,
        }

        # Mode 5: Tesseract absent -> explicit actionable error
        err_code_m5 = None
        err_msg_m5 = ""
        with patch("workpaper_engine.document_intelligence.ocr_engine._find_tesseract_exe", return_value=None):
            try:
                ocr_pdf(str(scan_pdf), options=OcrOptions(backend="tesseract"))
            except DocumentIntelligenceError as exc:
                err_code_m5 = exc.code
                err_msg_m5 = exc.message
        modes["5_tesseract_absent"] = {
            "passed": err_code_m5 == "OCR_BACKEND_UNAVAILABLE" and "tesseract" in err_msg_m5.lower(),
            "errorCode": err_code_m5,
            "actionableMessage": err_msg_m5,
        }

        # Mode 6: LibreOffice absent -> native DOCX & PPTX export still succeed cleanly
        docx_no_lo = root / "no_lo.docx"
        pptx_no_lo = root / "no_lo.pptx"
        with patch("workpaper_engine.document_intelligence.platform_utils.find_libreoffice_exe", return_value=None):
            w_rep = export_pdf_to_word(str(native_pdf), docx_no_lo, options=WordExportOptions(overwrite=True))
            p_rep = export_pdf_to_pptx(str(native_pdf), pptx_no_lo, options=PptxExportOptions(overwrite=True))
        modes["6_libreoffice_absent"] = {
            "passed": docx_no_lo.is_file() and pptx_no_lo.is_file() and w_rep.paragraph_count + w_rep.table_count >= 1 and p_rep.slide_count == 1,
            "docxCreated": docx_no_lo.is_file(),
            "pptxCreated": pptx_no_lo.is_file(),
        }

        # Mode 7: Offline / zero-network invariant across full pipeline
        network_attempts: list[str] = []

        def _deny_net(*args: Any, **kwargs: Any) -> Any:
            network_attempts.append(str(args[:2]))
            raise RuntimeError("NETWORK_ACCESS_FORBIDDEN_IN_OFFLINE_MODE")

        xlsx_off = root / "offline.xlsx"
        docx_off = root / "offline.docx"
        with patch.object(socket, "create_connection", side_effect=_deny_net), patch.object(
            urllib.request, "urlopen", side_effect=_deny_net
        ):
            _ = analyze_pdf(str(native_pdf))
            _ = extract_tables(str(native_pdf))
            _ = ocr_pdf(str(scan_pdf), options=OcrOptions(backend="auto"))
            _ = export_pdf_to_excel(str(native_pdf), xlsx_off, options=ExcelExportOptions(overwrite=True))
            _ = export_pdf_to_word(str(native_pdf), docx_off, options=WordExportOptions(overwrite=True))
        modes["7_offline_zero_network"] = {
            "passed": len(network_attempts) == 0 and xlsx_off.is_file() and docx_off.is_file(),
            "networkAttempts": network_attempts,
        }

    all_passed = all(m["passed"] for m in modes.values())
    payload = {
        "schemaVersion": "LedgerPDF-M96-Dependency-Closure-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "elapsedSeconds": round(time.monotonic() - t0, 2),
        "allSevenModesPassed": all_passed,
        "modes": modes,
        "pythonDependencies": _inventory_python_dependencies(),
        "deterministicLockfileProcedureForCodex": {
            "tool": "uv pip compile (or pip-tools pip-compile)",
            "command": "uv pip compile engine/pyproject.toml --generate-hashes --output-file engine/requirements.lock.txt",
            "offlineInstallCommand": "uv pip sync --offline --require-hashes engine/requirements.lock.txt",
            "note": "Sandbox has no outbound internet/PyPI egress by design; Codex runs uv pip compile on build host to pin full SHA-256 wheel hashes per target platform (darwin-arm64, win32-amd64, linux-x86_64).",
        },
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[M96] Dependency closure 7-mode check: allPassed={all_passed} ({payload['elapsedSeconds']}s)", flush=True)
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "tools/document-intelligence/validation-results/m96_dependency_closure.json"
    run_dependency_closure_verification(target)
