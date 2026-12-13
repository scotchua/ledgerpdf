"""Milestone 2 tests: OpenCV preprocessing, real Tesseract 5.3 OCR, searchable PDF appearance preservation, QA, and reversible corrections."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont
import pypdfium2 as pdfium
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.ir import BBox
from workpaper_engine.document_intelligence.ocr_engine import (
    OcrCorrectionHistory,
    OcrOptions,
    available_ocr_backends,
    create_searchable_pdf,
    export_ocr_text,
    ocr_batch,
    ocr_pdf,
)
from workpaper_engine.document_intelligence.preprocess import PreprocessOptions, estimate_skew_angle, preprocess_for_ocr


def _make_clean_scanned_page_image(*, skew_deg: float = 0.0, inverted: bool = False, shadow: bool = False) -> Image.Image:
    from workpaper_engine.document_intelligence.font_assets import load_verified_font

    w, h = 1200, 1550
    bg_val = 250
    fg_val = 15
    img = Image.new("RGB", (w, h), (bg_val, bg_val, bg_val))
    draw = ImageDraw.Draw(img)
    font_lg, _ = load_verified_font("proportional_bold", pixel_size=44)
    font_md, _ = load_verified_font("proportional", pixel_size=34)

    draw.text((90, 110), "ACME HOLDINGS TAX RECEIPT", fill=(fg_val, fg_val, fg_val), font=font_lg)
    draw.text((90, 220), "Invoice Number: 98421", fill=(fg_val, fg_val, fg_val), font=font_md)
    draw.text((90, 300), "Repairs and Maintenance: $8,175.00", fill=(fg_val, fg_val, fg_val), font=font_md)
    draw.text((90, 380), "Total Due: $8,175.00", fill=(fg_val, fg_val, fg_val), font=font_md)

    if shadow:
        arr = np.asarray(img, dtype=np.float32)
        grad = np.linspace(0.55, 1.0, w, dtype=np.float32)[None, :, None]
        arr = np.clip(arr * grad, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr, mode="RGB")

    if inverted:
        arr = 255 - np.asarray(img, dtype=np.uint8)
        img = Image.fromarray(arr, mode="RGB")

    if abs(skew_deg) > 0.1:
        img = img.rotate(skew_deg, expand=False, fillcolor=(250, 250, 250) if not inverted else (5, 5, 5))

    return img


def _write_scan_pdf(path: Path, images: list[Image.Image], *, add_digital_page: bool = False) -> Path:
    c = canvas.Canvas(str(path), pagesize=(612, 792), invariant=1)
    for img in images:
        buf = BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        c.drawImage(ImageReader(buf), 0, 0, width=612, height=792)
        c.showPage()
    if add_digital_page:
        c.setFont("Helvetica-Bold", 14)
        c.drawString(72, 700, "Trustworthy Born-Digital Page — $12,345.67")
        c.showPage()
    c.save()
    return path


class Milestone2OcrTests(unittest.TestCase):
    def test_backend_inventory_reports_tesseract_apache2(self) -> None:
        backends = available_ocr_backends()
        tess = next(b for b in backends if b["name"] == "tesseract")
        self.assertTrue(tess["available"])
        self.assertEqual(tess["license"], "Apache-2.0")
        self.assertIn("eng", tess["languages"])

    def test_preprocessing_deskews_shadow_and_inverted_scans(self) -> None:
        skewed = _make_clean_scanned_page_image(skew_deg=4.5, shadow=True)
        res = preprocess_for_ocr(skewed, PreprocessOptions(deskew=True, reduce_shadows=True))
        self.assertGreater(abs(res.skew_angle_deg), 2.0)
        self.assertTrue(any("deskewed" in s for s in res.steps))
        self.assertTrue(any("shadow" in s for s in res.steps))

        inv = _make_clean_scanned_page_image(inverted=True)
        res_inv = preprocess_for_ocr(inv, PreprocessOptions(handle_inverted=True))
        self.assertTrue(res_inv.inverted_detected)
        self.assertGreater(float(np.mean(np.asarray(res_inv.ocr_image))), 180.0)

    def test_real_tesseract_ocr_region_batch_searchable_pdf_and_reversible_corrections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scan_img = _make_clean_scanned_page_image()
            pdf_path = _write_scan_pdf(root / "scan.pdf", [scan_img], add_digital_page=True)
            orig_sha = sha256(pdf_path.read_bytes()).hexdigest()

            # 1. Explicit Tesseract test preserves trustworthy born-digital page 2 while OCRing scanned page 1
            run = ocr_pdf(str(pdf_path), options=OcrOptions(backend="tesseract", preserve_native_text=True))
            self.assertEqual(len(run["pages"]), 2)
            p0, p1 = run["pages"]
            self.assertEqual(p0.engine, "tesseract")
            self.assertFalse(p0.skipped_native_text)
            self.assertTrue(p1.skipped_native_text)
            self.assertIn("8,175.00", p0.text)
            self.assertIn("98421", p0.text)
            self.assertGreater(p0.page_confidence, 75.0)
            self.assertTrue(all(w.source_ref is not None and w.source_ref.provenance == "ocr" for w in p0.words))

            # 2. Export OCR-only text
            exported = export_ocr_text(run)
            self.assertIn("Page 1", exported)
            self.assertIn("8,175.00", exported)

            # 3. Selected-region OCR
            reg_run = ocr_pdf(
                str(pdf_path),
                options=OcrOptions(backend="tesseract", page_indices=(0,), region=BBox(0.0, 0.12, 1.0, 0.35)),
            )
            self.assertIn("8,175.00", reg_run["pages"][0].text)

            # 4. Reversible human correction workflow (apply -> undo -> redo)
            hist = OcrCorrectionHistory()
            target_word = next(w for w in p0.words if "8,175.00" in w.text)
            hist.apply(p0, target_word.word_id, "$8,125.00", reviewer="CPA", reason="Verified against source")
            self.assertIn("$8,125.00", p0.text)
            self.assertTrue(hist.undo(p0))
            self.assertIn("8,175.00", p0.text)
            self.assertTrue(hist.redo(p0))
            self.assertIn("$8,125.00", p0.text)
            self.assertEqual(len(hist.history), 3)

            # 5. Appearance-preserving Searchable PDF creation
            out_pdf = root / "scan_searchable.pdf"
            created = create_searchable_pdf(str(pdf_path), str(out_pdf))
            self.assertTrue(out_pdf.is_file())
            self.assertEqual(created["pagesWithNewOcrLayer"], 1)
            # Re-analyze searchable copy: page 0 now has an existing invisible OCR layer with text!
            reanalyzed = analyze_pdf(str(out_pdf))
            self.assertTrue(reanalyzed.pages[0].classification.has_existing_ocr_layer)
            self.assertTrue(any("8,175.00" in w.text for w in reanalyzed.pages[0].words))
            # Visually compare original vs searchable copy page 0 -> appearance preserved (0 pixel diff!)
            with pdfium.PdfDocument(pdf_path.read_bytes()) as d_orig, pdfium.PdfDocument(out_pdf.read_bytes()) as d_new:
                im1 = d_orig[0].render(scale=1.0).to_pil().convert("RGB")
                im2 = d_new[0].render(scale=1.0).to_pil().convert("RGB")
                diff_bbox = ImageChops.difference(im1, im2).getbbox()
                self.assertIsNone(diff_bbox, "Invisible OCR layer must not alter visible PDF appearance")

            # 6. Multi-doc batch OCR
            batch_out = ocr_batch([str(pdf_path), str(root / "missing.pdf")])
            self.assertTrue(batch_out[0]["ok"])
            self.assertFalse(batch_out[1]["ok"])

            # Original PDF completely unchanged
            self.assertEqual(sha256(pdf_path.read_bytes()).hexdigest(), orig_sha)


if __name__ == "__main__":
    unittest.main()
