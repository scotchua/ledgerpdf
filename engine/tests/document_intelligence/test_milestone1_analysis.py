"""Milestone 1 tests: Universal PDF analysis engine & versioned IR across all document/page traits."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import unittest

from PIL import Image, ImageDraw
import pypdf
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NumberObject, TextStringObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import CancelledError, DocumentIntelligenceError, IR_SCHEMA_VERSION
from workpaper_engine.document_intelligence.analyzer import AnalysisOptions, analyze_pdf


def _make_scan_png(text: str = "SCANNED RECEIPT STORE #42") -> BytesIO:
    img = Image.new("RGB", (600, 800), (250, 250, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 560, 110], outline=(30, 30, 30), width=3)
    draw.text((60, 65), text, fill=(10, 10, 10))
    draw.text((60, 160), "TOTAL: $142.50", fill=(10, 10, 10))
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _make_mixed_document(path: Path) -> Path:
    """Create a 7-page synthetic PDF covering born-digital, scan, existing OCR, rotated, multi-col, invoice, tax, CAD."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792), invariant=1, pageCompression=0)

    # Page 0: Born-digital Financial Statement with headers, footers, vector grid, amounts
    c.setFont("Helvetica", 9)
    c.drawString(54, 760, "Acme Holdings LLC — FY2025 Financial Package")
    c.setFont("Helvetica-Bold", 16)
    c.drawString(54, 710, "Balance Sheet — As of December 31, 2025")
    c.setFont("Helvetica", 11)
    c.line(54, 690, 558, 690)
    rows = [
        ("Operating Cash", "$125,400.00"),
        ("Accounts Receivable", "$84,250.00"),
        ("Prepaid Expenses", "$12,100.00"),
        ("Total Assets", "$221,750.00"),
        ("Total Liabilities", "$95,000.00"),
    ]
    y = 660
    for lbl, amt in rows:
        c.drawString(60, y, lbl)
        c.drawRightString(540, y, amt)
        c.line(54, y - 5, 558, y - 5)
        y -= 24
    c.line(54, 690, 54, y + 19)
    c.line(420, 690, 420, y + 19)
    c.line(558, 690, 558, y + 19)
    c.setFont("Helvetica", 8)
    c.drawString(54, 30, "Confidential Workpaper — Page 1 of 7")
    c.showPage()

    # Page 1: Scanned image-only page (full-bleed raster image, zero text layer)
    c.setPageSize((612, 792))
    c.drawImage(ImageReader(_make_scan_png()), 0, 0, width=612, height=792)
    c.showPage()

    # Page 2: Existing invisible OCR layer (render mode 3) over full-page scan image
    c.setPageSize((612, 792))
    c.drawImage(ImageReader(_make_scan_png("FORM W-2 WAGE STATEMENT")), 0, 0, width=612, height=792)
    t = c.beginText(60, 700)
    t.setTextRenderMode(3)  # Invisible OCR layer
    t.setFont("Helvetica", 12)
    t.textLine("Form W-2 Wage and Tax Statement 2025 Internal Revenue Service")
    t.textLine("Box 1 Wages $92,500.00")
    c.drawText(t)
    c.showPage()

    # Page 3: Multi-column business letter (2 columns separated by clear center gutter)
    c.setPageSize((612, 792))
    c.setFont("Helvetica-Bold", 14)
    c.drawString(54, 730, "Client Engagement Memorandum")
    c.setFont("Helvetica", 10)
    left_lines = [
        "Dear Client, thank you for your",
        "continued trust in our practice.",
        "This letter summarizes the scope",
        "of our annual tax engagement.",
        "We will prepare your federal and",
        "state income tax returns based on",
        "the records you supply to our",
        "team prior to the March deadline.",
        "Sincerely, Partner Tax Group",
    ]
    right_lines = [
        "Please retain all supporting bank",
        "statements, receipts, and payroll",
        "registers for at least seven years",
        "following filing of the return.",
        "Estimated tax payments should be",
        "remitted electronically through",
        "the federal EFTPS portal before",
        "each quarterly due date shown",
        "on the enclosed payment schedule.",
    ]
    for idx, (ll, rl) in enumerate(zip(left_lines, right_lines)):
        c.drawString(54, 670 - idx * 24, ll)
        c.drawString(330, 670 - idx * 24, rl)
    c.showPage()

    # Page 4: Landscape Engineering Drawing (many vector lines, CAD keywords)
    c.setPageSize((792, 612))
    c.setFont("Helvetica-Bold", 12)
    c.drawString(40, 570, "Drawing No. DWG-404 · Scale: 1:50 · Section A-A · Rev. B")
    for k in range(25):
        c.line(60 + k * 25, 100, 60 + k * 25, 500)
        c.line(60, 100 + k * 16, 680, 100 + k * 16)
    c.showPage()

    # Page 5: Invoice with damaged encoding marker + fill-in blanks (form)
    c.setPageSize((612, 792))
    c.setFont("Helvetica-Bold", 14)
    c.drawString(54, 720, "INVOICE #99421 — Bill To: Acme Corp")
    c.setFont("Helvetica", 10)
    c.drawString(54, 680, "Payment Terms: Net 30   Amount Due: $4,250.00   Subtotal: $4,250.00")
    c.drawString(54, 640, "Customer Sign-Off: _____________________  Date: ____________")
    c.drawString(54, 600, "Corrupt glyph sample: (cid:142) (cid:143)")
    c.showPage()

    # Page 6: Rotated page (will get /Rotate 90 + Annotation via pypdf)
    c.setPageSize((612, 792))
    c.setFont("Helvetica", 12)
    c.drawString(72, 700, "Store #18 Receipt — Visa Card Ending 4421 — Sales Tax $8.25 — Thank you for shopping")
    c.showPage()
    c.save()

    reader = pypdf.PdfReader(BytesIO(buf.getvalue()))
    writer = pypdf.PdfWriter()
    for idx, page in enumerate(reader.pages):
        if idx == 6:
            page.rotate(90)
            annot = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Text"),
                    NameObject("/Rect"): ArrayObject([FloatObject(400), FloatObject(650), FloatObject(424), FloatObject(674)]),
                    NameObject("/Contents"): TextStringObject("Verify receipt amount"),
                    NameObject("/T"): TextStringObject("Reviewer"),
                }
            )
            page[NameObject("/Annots")] = ArrayObject([writer._add_object(annot)])
        writer.add_page(page)
    with path.open("wb") as fh:
        writer.write(fh)
    return path


class Milestone1AnalysisTests(unittest.TestCase):
    def test_universal_analysis_classifies_all_traits_and_preserves_original(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = _make_mixed_document(Path(tmp) / "mixed.pdf")
            orig_sha = sha256(pdf_path.read_bytes()).hexdigest()

            progress_steps = []
            model = analyze_pdf(
                str(pdf_path),
                options=AnalysisOptions(include_chars=True),
                progress_cb=lambda done, total, phase: progress_steps.append((done, total, phase)),
            )

            self.assertEqual(model.schema_version, IR_SCHEMA_VERSION)
            self.assertEqual(model.file_sha256, orig_sha)
            self.assertEqual(model.page_count, 7)
            self.assertEqual(model.document_kind, "hybrid")
            self.assertEqual(len(progress_steps), 7)

            # Page 0: Born-digital financial statement + table + headers/footers + vectors + chars
            p0 = model.pages[0]
            self.assertEqual(p0.classification.source_kind, "born_digital")
            self.assertEqual(p0.classification.orientation, "portrait")
            self.assertIn("financial_statement", p0.classification.document_types)
            self.assertIn("table", p0.classification.document_types)
            self.assertTrue(len(p0.headers) >= 1)
            self.assertTrue(len(p0.footers) >= 1)
            self.assertTrue(len(p0.vectors) >= 5)
            self.assertTrue(len(p0.chars) > 10)
            self.assertEqual(p0.source_ref.provenance, "extracted")

            # Page 1: Scanned image-only
            p1 = model.pages[1]
            self.assertIn(p1.classification.source_kind, ("scanned", "image_only"))
            self.assertEqual(len(p1.words), 0)
            self.assertEqual(len(p1.images), 1)

            # Page 2: Existing invisible OCR layer + tax document
            p2 = model.pages[2]
            self.assertTrue(p2.classification.has_existing_ocr_layer)
            self.assertIn("tax_document", p2.classification.document_types)
            self.assertTrue(all(w.is_invisible_ocr for w in p2.words))

            # Page 3: Multi-column letter
            p3 = model.pages[3]
            self.assertTrue(p3.classification.is_multi_column)
            self.assertGreaterEqual(p3.classification.estimated_columns, 2)
            self.assertIn("letter", p3.classification.document_types)

            # Page 4: Landscape engineering drawing
            p4 = model.pages[4]
            self.assertEqual(p4.classification.orientation, "landscape")
            self.assertIn("engineering_drawing", p4.classification.document_types)

            # Page 5: Invoice + form + damaged encoding
            p5 = model.pages[5]
            self.assertIn("invoice", p5.classification.document_types)
            self.assertIn("form", p5.classification.document_types)
            self.assertTrue(p5.classification.damaged_encoding)
            self.assertTrue(p5.classification.defective_text_layer)
            self.assertTrue(any("cid:" in w for w in p5.warnings))

            # Page 6: Rotated 90° + receipt + annotation
            p6 = model.pages[6]
            self.assertTrue(p6.classification.is_rotated)
            self.assertEqual(p6.rotation, 90)
            self.assertIn("receipt", p6.classification.document_types)
            self.assertEqual(len(p6.annotations), 1)
            self.assertEqual(p6.annotations[0].contents, "Verify receipt amount")

            # JSON serialization works cleanly (iPad/TS portable IR)
            serialized = model.to_dict()
            self.assertEqual(serialized["schema_version"], IR_SCHEMA_VERSION)
            self.assertEqual(len(serialized["pages"]), 7)

            # Original file untouched byte-for-byte
            self.assertEqual(sha256(pdf_path.read_bytes()).hexdigest(), orig_sha)

    def test_cancellation_and_corrupt_encrypted_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = _make_mixed_document(root / "mixed.pdf")

            cancel = threading.Event()
            with self.assertRaises(CancelledError):
                analyze_pdf(
                    str(pdf_path),
                    progress_cb=lambda done, _tot, _ph: cancel.set() if done >= 2 else None,
                    cancel=cancel,
                )

            corrupt = root / "corrupt.pdf"
            corrupt.write_bytes(b"%PDF-1.7\nbroken xref\n")
            with self.assertRaises(DocumentIntelligenceError) as ctx_c:
                analyze_pdf(str(corrupt))
            self.assertEqual(ctx_c.exception.code, "CORRUPT_PDF")

            # Encrypted PDF
            reader = pypdf.PdfReader(str(pdf_path))
            writer = pypdf.PdfWriter()
            writer.add_page(reader.pages[0])
            writer.encrypt("secret")
            enc = root / "enc.pdf"
            with enc.open("wb") as fh:
                writer.write(fh)
            with self.assertRaises(DocumentIntelligenceError) as ctx_e:
                analyze_pdf(str(enc))
            self.assertEqual(ctx_e.exception.code, "ENCRYPTED_PDF")


if __name__ == "__main__":
    unittest.main()
