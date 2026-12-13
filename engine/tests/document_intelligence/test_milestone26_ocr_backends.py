"""Milestone 26 tests: Genuine OCR backend selection (ZERO silent Tesseract fallback!), multi-engine compare, dual-renderer appearance check."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.ocr_engine import (
    OcrOptions,
    available_ocr_backends,
    compare_ocr_results_for_review,
    create_searchable_pdf,
    ocr_image_region,
    ocr_pdf,
    resolve_ocr_backend,
    verify_searchable_pdf_appearance,
)


def _make_scan_pdf(path: Path, lines: list[str]) -> None:
    tmp = path.with_suffix(".tmp.pdf")
    c = canvas.Canvas(str(tmp), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    y = 720
    for ln in lines:
        c.drawString(72, y, ln)
        y -= 28
    c.showPage()
    c.save()
    doc = pdfium.PdfDocument(str(tmp))
    pil = doc[0].render(scale=200 / 72.0).to_pil().convert("RGB")
    doc.close()
    pil.save(str(path), "PDF", resolution=200.0)
    tmp.unlink()


class Milestone26OcrBackendTests(unittest.TestCase):
    def test_unavailable_backends_raise_explicitly_never_silently_run_tesseract(self) -> None:
        """Selecting any unavailable backend (e.g. onnxruntime without model, or cross-OS native backend) MUST raise OCR_BACKEND_UNAVAILABLE!"""
        import sys
        from unittest.mock import patch

        inv = {b["name"]: b for b in available_ocr_backends()}
        self.assertTrue(inv["tesseract"]["available"])
        self.assertFalse(inv["onnxruntime"]["available"])  # No .onnx model configured!
        self.assertFalse(inv["onnxruntime"]["modelReady"])
        if sys.platform != "darwin":
            self.assertFalse(inv["macos-vision"]["available"])
        if sys.platform != "win32":
            self.assertFalse(inv["windows-ocr"]["available"])

        img = Image.new("RGB", (300, 100), "white")
        # Every genuinely unavailable backend on this OS MUST raise OCR_BACKEND_UNAVAILABLE
        unavailable_here = [name for name in ("macos-vision", "onnxruntime", "windows-ocr") if not inv[name]["available"]]
        self.assertGreaterEqual(len(unavailable_here), 2)
        for unavailable in unavailable_here:
            with self.assertRaises(DocumentIntelligenceError) as ctx:
                ocr_image_region(img, file_sha256="a" * 64, page_index=0, options=OcrOptions(backend=unavailable))
            self.assertEqual(ctx.exception.code, "OCR_BACKEND_UNAVAILABLE", f"Backend '{unavailable}' silently fell back!")

        # Also verify via controlled test double that macos-vision raises when unavailable on any host
        with patch("workpaper_engine.document_intelligence.ocr_engine._macos_vision_available", return_value=False):
            with self.assertRaises(DocumentIntelligenceError) as ctx_mv:
                ocr_image_region(img, file_sha256="a" * 64, page_index=0, options=OcrOptions(backend="macos-vision"))
            self.assertEqual(ctx_mv.exception.code, "OCR_BACKEND_UNAVAILABLE")

        with self.assertRaises(DocumentIntelligenceError) as ctx_u:
            resolve_ocr_backend("nonexistent_engine")
        self.assertEqual(ctx_u.exception.code, "UNKNOWN_OCR_BACKEND")

    def test_per_page_backend_selection_and_dot_matrix_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "fin_scan.pdf"
            _make_scan_pdf(pdf, ["Net Income ($12,345.67)", "Operating Cash Flow $8,900.05"])

            # Page 0 explicitly requests an unavailable backend (onnxruntime with no model) -> MUST fail instead of falling back!
            with self.assertRaises(DocumentIntelligenceError) as ctx:
                ocr_pdf(str(pdf), options=OcrOptions(backend="auto", backend_by_page={0: "onnxruntime"}))
            self.assertEqual(ctx.exception.code, "OCR_BACKEND_UNAVAILABLE")

            # Explicit tesseract + dot_matrix_mode preserves decimal points & parentheses
            res = ocr_pdf(str(pdf), options=OcrOptions(backend="tesseract", dot_matrix_mode=True))
            pg = res["pages"][0]
            self.assertEqual(pg.engine, "tesseract")
            self.assertIn("dot_matrix_and_faint_punctuation_recovery", pg.preprocess_steps)
            full_txt = " ".join(w.text for w in pg.words)
            self.assertIn("12,345.67", full_txt)

            # Multi-engine / multi-profile comparison surfaces reviewable agreement & conflicts
            res2 = ocr_pdf(str(pdf), options=OcrOptions(backend="tesseract", psm=4))
            cmp = compare_ocr_results_for_review(pg, res2["pages"][0])
            self.assertGreaterEqual(cmp["agreedWords"], 3)

    def test_searchable_pdf_verified_by_two_independent_renderers_and_duplicate_prevented(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            orig = Path(td) / "scan.pdf"
            srch = Path(td) / "scan_searchable.pdf"
            _make_scan_pdf(orig, ["Audit Trail Verification $4,500.00"])

            create_searchable_pdf(str(orig), str(srch))
            ver = verify_searchable_pdf_appearance(orig, srch)
            self.assertIn("pypdfium2", ver["engines"])
            self.assertIn("poppler_pdftoppm", ver["engines"])
            self.assertTrue(ver["allRenderersPreserved"], ver)

            # Re-running OCR on already-searchable PDF preserves existing OCR layer (prevents duplicate layer)
            r_dup = ocr_pdf(str(srch), options=OcrOptions(replace_existing_ocr=False))
            self.assertTrue(r_dup["pages"][0].had_existing_ocr_layer)


if __name__ == "__main__":
    unittest.main()
