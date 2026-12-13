"""Milestone 20: Adversarial Security, Privacy & License-Compliance Hardening Tests.

Verifies all 13 security/privacy/integrity invariants + strict AGPL/GPL-free static audit.
"""

from __future__ import annotations

import ast
import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.batch_runner import run_accounting_pipeline_recipe
from workpaper_engine.document_intelligence.convert_to_pdf import convert_to_pdf
from workpaper_engine.document_intelligence.export_excel import (
    ExcelExportOptions,
    export_pdf_to_excel,
    sanitize_excel_text,
)
from workpaper_engine.document_intelligence.export_universal import (
    UniversalExportOptions,
    export_universal,
)
from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter
from workpaper_engine.document_intelligence.tax_forms import recognize_tax_form_pdf

FORBIDDEN_AGPL_GPL_MODULES = {"fitz", "pymupdf", "html2text", "ghostscript"}


def _make_pdf(path: Path, text: str = "Balance Sheet\nTotal Assets $10,000.00") -> str:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    y = 740
    for ln in text.splitlines():
        c.drawString(72, y, ln)
        y -= 20
    c.showPage()
    c.save()
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Milestone20SecurityHardeningTests(unittest.TestCase):
    def test_zero_agpl_gpl_imports_in_production_core(self) -> None:
        pkg_dir = Path(__file__).resolve().parents[2] / "workpaper_engine" / "document_intelligence"
        py_files = list(pkg_dir.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 14)
        for pf in py_files:
            tree = ast.parse(pf.read_text(encoding="utf-8"), filename=str(pf))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0].lower()
                        self.assertNotIn(top, FORBIDDEN_AGPL_GPL_MODULES, f"Forbidden AGPL/GPL import '{top}' in {pf.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0].lower()
                    self.assertNotIn(top, FORBIDDEN_AGPL_GPL_MODULES, f"Forbidden AGPL/GPL import '{top}' in {pf.name}")

    def test_original_preservation_collision_refusal_and_temp_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src = td_p / "original.pdf"
            sha_before = _make_pdf(src)

            # Refusal to overwrite original source PDF directly
            with self.assertRaises(DocumentIntelligenceError) as ctx:
                export_universal(src, src, options=UniversalExportOptions(fmt="txt", overwrite=True))
            self.assertEqual(ctx.exception.code, "ORIGINAL_PROTECTED")

            # Collision refusal when output exists and overwrite=False
            out = td_p / "out.xlsx"
            export_pdf_to_excel(src, out, options=ExcelExportOptions(overwrite=False))
            with self.assertRaises(DocumentIntelligenceError) as ctx2:
                export_pdf_to_excel(src, out, options=ExcelExportOptions(overwrite=False))
            self.assertEqual(ctx2.exception.code, "OUTPUT_EXISTS")

            # Original PDF bit-for-bit untouched
            sha_after = hashlib.sha256(src.read_bytes()).hexdigest()
            self.assertEqual(sha_before, sha_after)

            # Zero stray temp files remaining
            stray = [p.name for p in td_p.iterdir() if p.name.startswith(".ledgerpdf_")]
            self.assertEqual(stray, [])

    def test_path_traversal_symlink_escape_and_toctou_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root_ok = Path(td) / "allowed"
            root_no = Path(td) / "forbidden"
            root_ok.mkdir()
            root_no.mkdir()

            ok_pdf = root_ok / "ok.pdf"
            no_pdf = root_no / "secret.pdf"
            sha_ok = _make_pdf(ok_pdf)
            _make_pdf(no_pdf, "Secret Document")

            adapter = SecureMcpAdapter([root_ok])

            # 1. Explicit .. traversal
            trav = str(root_ok / ".." / "forbidden" / "secret.pdf")
            r1 = adapter.invoke("document_analyze", {"path": trav})
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error"]["code"], "PATH_OUTSIDE_APPROVED_ROOTS")

            # 2. Symlink escape
            link = root_ok / "sneaky_link.pdf"
            link.symlink_to(no_pdf)
            r2 = adapter.invoke("document_analyze", {"path": str(link)})
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error"]["code"], "PATH_OUTSIDE_APPROVED_ROOTS")

            # 3. TOCTOU silent file replacement caught by expected_sha256!
            _make_pdf(ok_pdf, "Tampered Content After Inspection")
            r3 = adapter.invoke("document_analyze", {"path": str(ok_pdf), "expected_sha256": sha_ok})
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["error"]["code"], "STALE_DOCUMENT_SHA256")

    def test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            # 1. Malformed/truncated PDF handled cleanly without crash
            bad = td_p / "corrupt.pdf"
            bad.write_bytes(b"%PDF-1.7\n%truncated-garbage")
            adapter = SecureMcpAdapter([td_p])
            r_bad = adapter.invoke("document_analyze", {"path": str(bad)})
            self.assertFalse(r_bad["ok"])

            # 2. Formula injection neutralization across all dangerous prefixes
            for payload in ("=1+1", "+CMD|' /C calc'!A0", "-2+3", "@SUM(A1:A2)", "\t=1", "\r=1"):
                san = sanitize_excel_text(payload)
                self.assertTrue(san.startswith("'"), f"Failed to neutralize {payload!r}")

            # 3. Macro-enabled & disguised VBA Office rejection
            for ext in (".docm", ".xlsm", ".pptm"):
                f = td_p / f"bad{ext}"
                f.write_bytes(b"PK\x03\x04")
                with self.assertRaises(DocumentIntelligenceError) as ctx:
                    convert_to_pdf(f, td_p / f"out{ext}.pdf")
                self.assertEqual(ctx.exception.code, "MACRO_BLOCKED")

            disguised = td_p / "trojan.docx"
            with zipfile.ZipFile(str(disguised), "w") as zf:
                zf.writestr("word/vbaProject.bin", b"VBA")
            with self.assertRaises(DocumentIntelligenceError) as ctx_vba:
                convert_to_pdf(disguised, td_p / "out_vba.pdf")
            self.assertEqual(ctx_vba.exception.code, "MACRO_BLOCKED")

            # 4. External remote resource & script blocking in HTML->PDF
            evil_html = td_p / "remote.html"
            evil_html.write_text(
                "<html><head><link rel='stylesheet' href='https://evil.example/a.css'></head>"
                "<body><script>fetch('https://evil.example')</script><img src='http://169.254.169.254/latest'><p>OK</p></body></html>",
                encoding="utf-8",
            )
            rep_h = convert_to_pdf(evil_html, td_p / "safe.pdf")
            self.assertGreaterEqual(rep_h.blocked_scripts, 2)
            self.assertGreaterEqual(rep_h.blocked_remote_resources, 1)

            # 5. PII-free audit logs and tax outputs
            w2 = td_p / "pii_w2.pdf"
            _make_pdf(w2, "Form W-2 Wage and Tax Statement 2025\nSSN 987-65-4321 EIN 98-7654321\nBox 1 Wages, tips, other compensation $55,000.00")
            r_tax = adapter.invoke("document_tax_recognize", {"path": str(w2)})
            self.assertTrue(r_tax["ok"])
            r_aud = adapter.invoke("document_extraction_audit", {})
            dumped = str(r_tax) + str(r_aud)
            self.assertNotIn("987-65-4321", dumped)
            self.assertNotIn("98-7654321", dumped)

            # 6. Cross-document failure isolation in batch runner
            good1 = td_p / "good1.pdf"
            good2 = td_p / "good2.pdf"
            _make_pdf(good1, "Income Statement\nAccount  2025\nAudit  $100.00\nTotal  $100.00")
            _make_pdf(good2, "Balance Sheet\nAccount  2025\nCash  $200.00\nTotal Assets  $200.00")
            brep = run_accounting_pipeline_recipe([good1, bad, good2], td_p / "batch_iso", max_workers=2)
            self.assertEqual(brep["counts"].get("completed", 0), 2)
            self.assertEqual(brep["counts"].get("failed", 0), 1)


if __name__ == "__main__":
    unittest.main()
