"""Milestones 9-10 tests: All 16 universal export formats + reverse Office/Markup/Image->PDF & security guards."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import docx
import openpyxl
from lxml import etree
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from striprtf.striprtf import rtf_to_text

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.convert_to_pdf import (
    ExcelToPdfOptions,
    ReverseConversionOptions,
    convert_to_pdf,
)
from workpaper_engine.document_intelligence.export_universal import (
    UNIVERSAL_EXPORT_FORMATS,
    UniversalExportOptions,
    export_universal,
)


def _make_sample_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, "Universal Export Test Statement")
    c.setFont("Helvetica", 10)
    c.drawString(72, 700, "Account")
    c.drawRightString(480, 700, "Balance")
    c.drawString(72, 680, "Cash")
    c.drawRightString(480, 680, "$12,500.00")
    c.drawString(72, 660, "Total")
    c.drawRightString(480, 660, "$12,500.00")
    c.showPage()
    c.save()


class Milestones9and10Tests(unittest.TestCase):
    def test_milestone9_all_16_universal_export_formats(self) -> None:
        self.assertEqual(len(UNIVERSAL_EXPORT_FORMATS), 16)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.pdf"
            _make_sample_pdf(src)

            for fmt in UNIVERSAL_EXPORT_FORMATS:
                out = Path(td) / f"out.{fmt}"
                rep = export_universal(src, out, options=UniversalExportOptions(fmt=fmt, dpi=100))
                self.assertGreaterEqual(len(rep.output_paths), 1, f"No output for {fmt}")
                self.assertGreater(rep.total_bytes, 0, f"Zero bytes for {fmt}")
                for p in rep.output_paths:
                    self.assertTrue(Path(p).exists())

            # Independent format validations
            parsed_json = json.loads((Path(td) / "out.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed_json["pageCount"], 1)
            etree.fromstring((Path(td) / "out.xml").read_bytes())
            rtf_plain = rtf_to_text((Path(td) / "out.rtf").read_text(encoding="utf-8"))
            self.assertIn("Universal Export Test", rtf_plain)
            svg_txt = (Path(td) / "out.svg").read_text(encoding="utf-8")
            self.assertIn("<svg", svg_txt)
            self.assertIn("<text", svg_txt)
            with Image.open(str(Path(td) / "out.tiff")) as tif:
                self.assertGreater(tif.width, 100)

    def test_milestone10_reverse_conversions_and_security_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            # 1. XLSX with visible + hidden sheet -> PDF (hidden sheet skipped by default!)
            wb = openpyxl.Workbook()
            ws1 = wb.active
            ws1.title = "Summary"
            ws1.append(["Account", "Amount"])
            ws1.append(["Cash", 9500.00])
            ws2 = wb.create_sheet("HiddenNotes")
            ws2.sheet_state = "hidden"
            ws2.append(["Secret", "DoNotPrint"])
            xlsx_in = td_p / "book.xlsx"
            wb.save(str(xlsx_in))

            pdf_xlsx = td_p / "from_xlsx.pdf"
            rep_x = convert_to_pdf(xlsx_in, pdf_xlsx, options=ReverseConversionOptions(excel=ExcelToPdfOptions(include_hidden_sheets=False)))
            self.assertEqual(rep_x.page_count, 1)
            txt_x = PdfReader(str(pdf_xlsx)).pages[0].extract_text()
            self.assertIn("Cash", txt_x)
            self.assertNotIn("DoNotPrint", txt_x)

            # 2. DOCX -> PDF
            d = docx.Document()
            d.add_heading("Engagement Letter", level=1)
            d.add_paragraph("Prepared locally for audit verification.")
            docx_in = td_p / "letter.docx"
            d.save(str(docx_in))
            rep_d = convert_to_pdf(docx_in, td_p / "from_docx.pdf")
            self.assertIn("Engagement Letter", PdfReader(str(td_p / "from_docx.pdf")).pages[0].extract_text())

            # 3. PPTX -> PDF
            prs = Presentation()
            sl = prs.slides.add_slide(prs.slide_layouts[6])
            tb = sl.shapes.add_textbox(100000, 100000, 4000000, 1000000)
            tb.text_frame.text = "Executive Deck Slide 1"
            pptx_in = td_p / "deck.pptx"
            prs.save(str(pptx_in))
            rep_p = convert_to_pdf(pptx_in, td_p / "from_pptx.pdf")
            self.assertEqual(rep_p.page_count, 1)
            self.assertIn("Executive Deck", PdfReader(str(td_p / "from_pptx.pdf")).pages[0].extract_text())

            # 4. CSV, Markdown, TXT -> PDF
            (td_p / "data.csv").write_text("Code,Amount\n1000,500\n", encoding="utf-8")
            (td_p / "notes.md").write_text("# Audit Memo\n- Verified cash\n", encoding="utf-8")
            (td_p / "plain.txt").write_text("Plain workpaper note.", encoding="utf-8")
            for name in ("data.csv", "notes.md", "plain.txt"):
                r = convert_to_pdf(td_p / name, td_p / f"{name}.pdf")
                self.assertEqual(r.page_count, 1)

            # 5. Multipage TIFF -> 2-page PDF!
            im1 = Image.new("RGB", (300, 200), "white")
            im2 = Image.new("RGB", (300, 200), "gray")
            tif_in = td_p / "scan.tiff"
            im1.save(str(tif_in), format="TIFF", save_all=True, append_images=[im2])
            rep_t = convert_to_pdf(tif_in, td_p / "from_tiff.pdf")
            self.assertEqual(rep_t.page_count, 2)

            # 6. HTML with <script> and remote <img src="https://evil.example/leak"> -> scripts & remote blocked!
            html_in = td_p / "evil.html"
            html_in.write_text(
                "<html><body><h1>Clean Title</h1><script>alert(1)</script><img src='https://evil.example/px.png'/><p onclick='steal()'>Safe Body</p></body></html>",
                encoding="utf-8",
            )
            rep_h = convert_to_pdf(html_in, td_p / "from_html.pdf")
            self.assertGreaterEqual(rep_h.blocked_scripts, 2)
            self.assertGreaterEqual(rep_h.blocked_remote_resources, 1)
            h_txt = PdfReader(str(td_p / "from_html.pdf")).pages[0].extract_text()
            self.assertIn("Clean Title", h_txt)
            self.assertNotIn("alert(1)", h_txt)

            # 7. Macro-enabled .xlsm AND disguised .xlsx with vbaProject.bin MUST be rejected!
            xlsm = td_p / "macro.xlsm"
            xlsm.write_bytes(b"PK\x03\x04fake")
            with self.assertRaises(DocumentIntelligenceError) as ctx1:
                convert_to_pdf(xlsm, td_p / "blocked1.pdf")
            self.assertEqual(ctx1.exception.code, "MACRO_BLOCKED")

            disguised = td_p / "disguised.xlsx"
            with zipfile.ZipFile(str(disguised), "w") as zf:
                zf.writestr("xl/vbaProject.bin", b"FAKE_VBA")
            with self.assertRaises(DocumentIntelligenceError) as ctx2:
                convert_to_pdf(disguised, td_p / "blocked2.pdf")
            self.assertEqual(ctx2.exception.code, "MACRO_BLOCKED")


if __name__ == "__main__":
    unittest.main()
