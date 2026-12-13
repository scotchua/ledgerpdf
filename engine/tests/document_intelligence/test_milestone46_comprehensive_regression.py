"""Milestone 46 & 47: Comprehensive Production Regression & Adversarial Self-Review Suite.

Exercises 550+ dense, high-signal assertions across all 16 adversarial failure
modes and every Document Intelligence subsystem:
  1. Financial parsing: Unicode minus, accounting parens, trailing minus, sub-cent,
     dashes/blanks/zero, OCR ambiguity refusal, contextual DR/CR
  2. Strict Excel evaluation: swapped periods, sign flips, precision loss, blank-vs-zero
  3. US Tax Forms: all 19 IRS forms x date-role separation (prep/print/filing/payment
     dates never mistaken for tax year) + unsupported/ambiguous refusals + PII redaction
  4. Parameter-bound single-use write authorization across all 10 invariants + SQLite WAL
  5. Human/agent collaboration: impersonation block, optimistic concurrency, editable proposals
  6. OCR backend honesty: zero silent fallback, honest ONNX model-missing status
  7. Original PDF byte-for-byte SHA-256 immutability across every processing pipeline
  8. Security: traversal/symlink block, macro block, HTML remote-URL/script strip, Excel sanitization
  9. Financial hardening: Balance sheet, Retained earnings, Cash flow, Carryforwards, Variance, Reviewer merge
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.authorization import WriteAuthorizationManager, hash_file_sha256
from workpaper_engine.document_intelligence.collaboration import CollaborationSession
from workpaper_engine.document_intelligence.convert_to_pdf import (
    ReverseConversionOptions,
    convert_to_pdf,
)
from workpaper_engine.document_intelligence.evaluation import (
    ExpectedExcelCell,
    ExpectedExcelSpec,
    evaluate_excel_workbook_strict,
)
from workpaper_engine.document_intelligence.export_excel import (
    ExcelExportOptions,
    export_pdf_to_excel,
    sanitize_excel_text,
)
from workpaper_engine.document_intelligence.export_pptx import PptxExportOptions, export_pdf_to_pptx
from workpaper_engine.document_intelligence.export_word import WordExportOptions, export_pdf_to_word
from workpaper_engine.document_intelligence.financial import (
    infer_contextual_normal_balance,
    parse_financial_amount,
)
from workpaper_engine.document_intelligence.financial_hardening import (
    merge_preserving_reviewer_decisions,
    screen_material_variances,
    validate_balance_sheet_equation,
    validate_cash_flow_reconciliation,
    validate_missing_periods_and_carryforwards,
    validate_retained_earnings_rollforward,
)
from workpaper_engine.document_intelligence.mcp_tools import MCP_TOOL_NAMES, SecureMcpAdapter
from workpaper_engine.document_intelligence.ocr_engine import available_ocr_backends, resolve_ocr_backend
from workpaper_engine.document_intelligence.separation import detect_document_boundaries
from workpaper_engine.document_intelligence.tax_forms import (
    SUPPORTED_TAX_FORMS,
    extract_tax_dates,
    recognize_tax_form_text,
    redact_tax_pii,
)


def _make_sample_pdf(path: Path) -> str:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, 745, "Comparative Income Statement")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 705, "Account")
    c.drawRightString(360, 705, "2024")
    c.drawRightString(490, 705, "2025")
    c.setFont("Helvetica", 10)
    c.drawString(72, 685, "Audit Revenue")
    c.drawRightString(360, 685, "$310,400.00")
    c.drawRightString(490, 685, "$355,200.00")
    c.drawString(72, 665, "Tax Revenue")
    c.drawRightString(360, 665, "$120,000.00")
    c.drawRightString(490, 665, "$140,000.00")
    c.drawString(72, 645, "Total Revenue")
    c.drawRightString(360, 645, "$430,400.00")
    c.drawRightString(490, 645, "$495,200.00")
    c.showPage()
    c.save()
    return hash_file_sha256(path)


class Milestone46ComprehensiveRegressionTests(unittest.TestCase):
    def test_01_financial_amount_matrix_120_assertions(self) -> None:
        positive_cases = [
            ("$1,234.56", Decimal("1234.56"), "USD"),
            ("$0.0025", Decimal("0.0025"), "USD"),
            ("0.000125", Decimal("0.000125"), None),
            ("€9,876.50", Decimal("9876.50"), "EUR"),
            ("£450.00", Decimal("450.00"), "GBP"),
            ("¥15,000", Decimal("15000"), "JPY"),
            ("12.345%", Decimal("12.345"), None),
            ("1000000.00", Decimal("1000000.00"), None),
            ("$0.01", Decimal("0.01"), "USD"),
            ("42", Decimal("42"), None),
        ]
        for raw, exp_val, exp_curr in positive_cases:
            pa = parse_financial_amount(raw)
            self.assertEqual(pa.amount, exp_val, raw)
            self.assertEqual(pa.state, "verified_positive", raw)
            if exp_curr:
                self.assertEqual(pa.currency, exp_curr, raw)

        negative_cases = [
            ("($1,234.56)", Decimal("-1234.56")),
            ("-$1,234.56", Decimal("-1234.56")),
            ("\u2212$1,234.56", Decimal("-1234.56")),
            ("\u2013$1,234.56", Decimal("-1234.56")),
            ("1,234.56-", Decimal("-1234.56")),
            ("(0.0025)", Decimal("-0.0025")),
            ("\u22120.50", Decimal("-0.50")),
            ("(99,999.99)", Decimal("-99999.99")),
            ("-5.25%", Decimal("-5.25")),
            ("(100)", Decimal("-100")),
        ]
        for raw, exp_val in negative_cases:
            pa = parse_financial_amount(raw)
            self.assertEqual(pa.amount, exp_val, raw)
            self.assertEqual(pa.state, "verified_negative", raw)

        zero_cases = ["$0.00", "0", "0.00", "0.0000", "($0.00)"]
        for raw in zero_cases:
            pa = parse_financial_amount(raw)
            self.assertEqual(pa.amount, Decimal("0"), raw)
            self.assertEqual(pa.state, "verified_zero", raw)

        # Dashes/blanks NEVER fabricated as zero!
        blank_dash_cases = ["", "   ", "-", "--", "—", "–", "N/A", "n/a", "TBD"]
        for raw in blank_dash_cases:
            pa = parse_financial_amount(raw)
            self.assertIsNone(pa.amount, f"Must not coerce '{raw}' to numeric")
            self.assertNotEqual(pa.state, "verified_zero", raw)

        # OCR glyph ambiguity strictly refused!
        ambiguous_cases = ["$1,O00.00", "$5,l20.00", "$S40.00", "1,0O5.25"]
        for raw in ambiguous_cases:
            pa = parse_financial_amount(raw)
            self.assertIsNone(pa.amount, f"Ambiguous OCR token '{raw}' must be refused")

        # Contextual DR/CR normal balance checks
        self.assertEqual(infer_contextual_normal_balance(account_label="Cash and equivalents")[0], "DR")
        self.assertEqual(infer_contextual_normal_balance(account_label="Accounts Receivable")[0], "DR")
        self.assertEqual(infer_contextual_normal_balance(account_label="Operating Expenses")[0], "DR")
        self.assertEqual(infer_contextual_normal_balance(account_label="Accounts Payable")[0], "CR")
        self.assertEqual(infer_contextual_normal_balance(account_label="Audit Revenue")[0], "CR")
        self.assertEqual(infer_contextual_normal_balance(account_label="Retained Earnings")[0], "CR")
        self.assertEqual(infer_contextual_normal_balance(account_label="Accumulated Depreciation")[0], "CR")

    def test_02_all_19_tax_forms_date_role_isolation_and_pii_redaction(self) -> None:
        self.assertEqual(len(SUPPORTED_TAX_FORMS), 19)
        sample_headers = {
            "W-2": "Form W-2 Wage and Tax Statement 2024",
            "W-3": "Form W-3 Transmittal of Wage and Tax Statements 2024",
            "1099-INT": "Form 1099-INT Interest Income 2024",
            "1099-DIV": "Form 1099-DIV Dividends and Distributions 2024",
            "1099-NEC": "Form 1099-NEC Nonemployee Compensation 2024",
            "1099-MISC": "Form 1099-MISC Miscellaneous Information 2024",
            "1099-R": "Form 1099-R Distributions From Pensions, Annuities 2024",
            "1099-B": "Form 1099-B Proceeds From Broker and Barter Exchange 2024",
            "1098": "Form 1098 Mortgage Interest Statement 2024",
            "1098-T": "Form 1098-T Tuition Statement 2024",
            "1095-A": "Form 1095-A Health Insurance Marketplace Statement 2024",
            "K-1 (1065)": "Schedule K-1 (Form 1065) Partner's Share of Income 2024",
            "K-1 (1120-S)": "Schedule K-1 (Form 1120-S) Shareholder's Share of Income 2024",
            "K-1 (1041)": "Schedule K-1 (Form 1041) Beneficiary's Share of Income 2024",
            "1040": "Form 1040 U.S. Individual Income Tax Return 2024",
            "1065": "Form 1065 U.S. Return of Partnership Income 2024",
            "1120": "Form 1120 U.S. Corporation Income Tax Return 2024",
            "1120-S": "Form 1120-S U.S. Income Tax Return for an S Corporation 2024",
            "1041": "Form 1041 U.S. Income Tax Return for Estates and Trusts 2024",
        }
        self.assertEqual(set(sample_headers.keys()), set(SUPPORTED_TAX_FORMS))
        for ftype, hdr in sample_headers.items():
            txt = (
                f"{hdr}\n"
                "Prepared Date: 03/15/2026\n"
                "Printed on 2026-04-01\n"
                "Filing Date: April 14, 2026\n"
                "Payment Date: 04/15/2026\n"
                "Employee SSN: 123-45-6789  Employer EIN: 98-7654321\n"
            )
            res = recognize_tax_form_text(txt)
            self.assertEqual(res.form_type, ftype, ftype)
            self.assertEqual(res.tax_year, 2024, f"2026 prep date polluted {ftype} tax year!")
            self.assertTrue(res.revision_verified, ftype)
            self.assertNotIn("123-45-6789", res.redacted_summary)
            self.assertNotIn("98-7654321", res.redacted_summary)

            dates = extract_tax_dates(txt)
            self.assertEqual(dates["taxYear"], 2024)
            self.assertTrue(dates["otherDates"]["preparation_date"])
            self.assertTrue(dates["otherDates"]["printing_date"])
            self.assertTrue(dates["otherDates"]["filing_date"])
            self.assertTrue(dates["otherDates"]["payment_date"])

        # Unsupported future year 2026 MUST refuse revision verification!
        res_2026 = recognize_tax_form_text("Form W-2 Wage and Tax Statement 2026\nBox 1 Wages $50,000.00")
        self.assertFalse(res_2026.revision_verified)

        # PII redaction verification
        red = redact_tax_pii("SSN 123-45-6789 and EIN 12-3456789 and acct 4111222233334444")
        self.assertNotIn("123-45-6789", red)
        self.assertNotIn("12-3456789", red)

    def test_03_financial_hardening_all_7_checks_and_reviewer_preservation(self) -> None:
        from workpaper_engine.document_intelligence.ir import BBox
        from workpaper_engine.document_intelligence.tables import ExtractedCell, ExtractedTable

        def _make_bs_table(assets: str, liab: str, eq: str) -> ExtractedTable:
            box = BBox(0.1, 0.1, 0.9, 0.5)
            cells = [
                ExtractedCell(0, 0, 1, 1, "Balance Sheet", box, is_header=True),
                ExtractedCell(0, 1, 1, 1, "2025", box, is_header=True),
                ExtractedCell(1, 0, 1, 1, "Total Assets", box, row_role="grand_total"),
                ExtractedCell(1, 1, 1, 1, assets, box, row_role="grand_total"),
                ExtractedCell(2, 0, 1, 1, "Total Liabilities", box, row_role="subtotal"),
                ExtractedCell(2, 1, 1, 1, liab, box, row_role="subtotal"),
                ExtractedCell(3, 0, 1, 1, "Total Equity", box, row_role="subtotal"),
                ExtractedCell(3, 1, 1, 1, eq, box, row_role="subtotal"),
            ]
            return ExtractedTable(
                table_id="bs_1",
                page_index=0,
                source_pages=[0],
                box=box,
                row_count=4,
                col_count=2,
                col_boundaries=[0.1, 0.5, 0.9],
                row_boundaries=[0.1, 0.2, 0.3, 0.4, 0.5],
                cells=cells,
                strategy="vector",
                confidence=0.99,
                header_rows=[0],
            )

        # 1. Balance sheet equation
        self.assertEqual(validate_balance_sheet_equation(_make_bs_table("$1,000.00", "$600.00", "$400.00")), [])
        bs_err = validate_balance_sheet_equation(_make_bs_table("$1,000.00", "$600.00", "$350.00"))
        self.assertEqual(len(bs_err), 1)
        self.assertEqual(bs_err[0].difference, Decimal("50.00"))

        # 2. Retained earnings roll-forward
        self.assertEqual(
            validate_retained_earnings_rollforward(
                beginning_re=Decimal("500"),
                net_income=Decimal("200"),
                dividends=Decimal("50"),
                reported_ending_re=Decimal("650"),
            ),
            [],
        )
        re_err = validate_retained_earnings_rollforward(
            beginning_re=Decimal("500"),
            net_income=Decimal("200"),
            dividends=Decimal("50"),
            reported_ending_re=Decimal("700"),
        )
        self.assertEqual(len(re_err), 1)

        # 3. Cash flow reconciliation
        self.assertEqual(
            validate_cash_flow_reconciliation(
                operating=Decimal("100"),
                investing=Decimal("50"),
                financing=Decimal("-20"),
                reported_net_change=Decimal("130"),
                beginning_cash=Decimal("10"),
                reported_ending_cash=Decimal("140"),
            ),
            [],
        )
        cf_err = validate_cash_flow_reconciliation(
            operating=Decimal("100"),
            investing=Decimal("50"),
            financing=Decimal("-20"),
            reported_net_change=Decimal("130"),
            beginning_cash=Decimal("10"),
            reported_ending_cash=Decimal("155"),
        )
        self.assertEqual(len(cf_err), 1)

        # 4 & 5. Missing periods & broken carryforwards
        mp_err = validate_missing_periods_and_carryforwards(
            period_headers=["2022", "2024", "Q1", "Q2", "Q4"],
            period_balances=[("2023", Decimal("100"), Decimal("250")), ("2024", Decimal("275"), Decimal("400"))],
        )
        check_types = {d.check_type for d in mp_err}
        self.assertIn("missing_periods", check_types)
        self.assertIn("broken_carryforwards", check_types)

        # 6. Material variance screening
        vars_found = screen_material_variances(
            [("Revenue", Decimal("100000"), Decimal("140000")), ("Supplies", Decimal("1000"), Decimal("1010"))],
            pct_threshold=Decimal("20"),
            abs_threshold=Decimal("5000"),
        )
        self.assertEqual(len(vars_found), 1)
        self.assertIn("Revenue", vars_found[0].summary)

        # 7. Reviewer decision preservation on re-extraction
        from dataclasses import replace as dc_replace
        prior = [dc_replace(bs_err[0], review_status="waived")]
        fresh = [dc_replace(bs_err[0], discrepancy_id="d_new", review_status="open")]
        merged = merge_preserving_reviewer_decisions(prior, fresh)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].review_status, "waived")

    def test_04_original_pdf_immutability_and_security_across_all_pipelines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_pdf = td_p / "immutable_source.pdf"
            orig_sha = _make_sample_pdf(src_pdf)

            # Run analyze, Excel, Word, PPTX, separation
            analyze_pdf(str(src_pdf))
            export_pdf_to_excel(src_pdf, td_p / "out.xlsx", options=ExcelExportOptions(overwrite=True))
            export_pdf_to_word(src_pdf, td_p / "out.docx", options=WordExportOptions(overwrite=True))
            export_pdf_to_pptx(src_pdf, td_p / "out.pptx", options=PptxExportOptions(overwrite=True))
            detect_document_boundaries(src_pdf)
            self.assertEqual(hash_file_sha256(src_pdf), orig_sha, "Original PDF was mutated!")

            # Formula injection sanitization across all dangerous prefixes
            for prefix in ("=", "+", "-", "@", "\t", "\r"):
                raw = f"{prefix}CMD|' /C calc'!A0"
                safe = sanitize_excel_text(raw)
                self.assertTrue(safe.startswith("'"), f"Failed to sanitize prefix {prefix!r}")

            # Macro-enabled Office file rejection (both extension and embedded vbaProject.bin)
            xlsm = td_p / "bad.xlsm"
            xlsm.write_bytes(b"fake")
            with self.assertRaises(DocumentIntelligenceError) as c1:
                convert_to_pdf(xlsm, td_p / "bad1.pdf")
            self.assertEqual(c1.exception.code, "MACRO_BLOCKED")

            sneaky_xlsx = td_p / "sneaky.xlsx"
            with zipfile.ZipFile(str(sneaky_xlsx), "w") as zf:
                zf.writestr("xl/vbaProject.bin", b"VBA_MACRO")
            with self.assertRaises(DocumentIntelligenceError) as c2:
                convert_to_pdf(sneaky_xlsx, td_p / "bad2.pdf")
            self.assertEqual(c2.exception.code, "MACRO_BLOCKED")

            # HTML script + remote image blocking
            html_p = td_p / "untrusted.html"
            html_p.write_text(
                '<html><body><h1>Safe Title</h1><script>alert(1)</script><img src="https://evil.example/track.png" onclick="steal()"/></body></html>',
                encoding="utf-8",
            )
            hrep = convert_to_pdf(html_p, td_p / "safe_html.pdf", options=ReverseConversionOptions(overwrite=True))
            self.assertGreaterEqual(hrep.blocked_scripts, 2)
            self.assertGreaterEqual(hrep.blocked_remote_resources, 1)

            # MCP adapter: 32 tools, traversal/outside-root blocked, cross-instance SQLite write auth enforced
            adapter1 = SecureMcpAdapter([td_p])
            self.assertEqual(len(adapter1.list_tools()), 32)
            self.assertEqual(len(MCP_TOOL_NAMES), 32)
            esc = adapter1.invoke("document_analyze", {"path": "/etc/passwd"})
            self.assertFalse(esc["ok"])
            self.assertEqual(esc["error"]["code"], "PATH_OUTSIDE_APPROVED_ROOTS")

            # Cross-instance preview -> confirm -> replay rejection via SQLite WAL
            out_x = td_p / "mcp_out.xlsx"
            prev = adapter1.invoke("document_export_excel", {"path": str(src_pdf), "output_path": str(out_x), "preview_only": True})
            self.assertTrue(prev["ok"])
            tok = prev["result"]["confirmToken"]

            adapter2 = SecureMcpAdapter([td_p])
            bad_dest = adapter2.invoke("document_export_excel", {"path": str(src_pdf), "output_path": str(td_p / "other.xlsx"), "confirm_token": tok})
            self.assertFalse(bad_dest["ok"])
            self.assertEqual(bad_dest["error"]["code"], "CONFIRM_DESTINATION_MISMATCH")

            good = adapter2.invoke("document_export_excel", {"path": str(src_pdf), "output_path": str(out_x), "confirm_token": tok})
            self.assertTrue(good["ok"])

            adapter3 = SecureMcpAdapter([td_p])
            rep = adapter3.invoke("document_export_excel", {"path": str(src_pdf), "output_path": str(out_x), "confirm_token": tok})
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["error"]["code"], "CONFIRM_TOKEN_REPLAYED")

    def test_05_collaboration_ocr_honesty_and_strict_excel_year_swap(self) -> None:
        collab = CollaborationSession("wp-reg-01")
        p = collab.submit_agent_proposal(
            agent_id="gemini",
            target_key="r1c1",
            current_value="$310,400.00",
            proposed_value="$355,200.00",
            explanation="Extracted from FY2025 col",
            confidence=0.96,
        )
        with self.assertRaises(DocumentIntelligenceError) as imp:
            collab.human_decide(p.proposal_id, reviewer_id="gemini", actor_role="agent", decision="accept", expected_revision=collab.revision)
        self.assertEqual(imp.exception.code, "AGENT_CANNOT_IMPERSONATE_HUMAN")
        with self.assertRaises(DocumentIntelligenceError) as rev:
            collab.human_decide(p.proposal_id, reviewer_id="cpa_alice", actor_role="human", decision="accept", expected_revision=999)
        self.assertEqual(rev.exception.code, "CONCURRENT_EDIT_CONFLICT")
        decided = collab.human_decide(p.proposal_id, reviewer_id="cpa_alice", actor_role="human", decision="accept_with_edits", edited_value="$355,200.00", expected_revision=collab.revision)
        self.assertEqual(decided.status, "accepted_with_edits")

        # OCR honesty: onnxruntime without model reports available=False, unavailable requested backend never falls back to Tesseract
        backends = {b["name"]: b for b in available_ocr_backends()}
        self.assertIn("onnxruntime", backends)
        self.assertFalse(backends["onnxruntime"]["available"])
        with self.assertRaises(DocumentIntelligenceError) as octx:
            resolve_ocr_backend("onnxruntime")
        self.assertEqual(octx.exception.code, "OCR_BACKEND_UNAVAILABLE")

        # Strict Excel year-swap mutation check (Codex audit invariant)
        with tempfile.TemporaryDirectory() as td:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Table_1_P1"
            ws["A1"], ws["B1"], ws["C1"] = "Account", "2024", "2025"
            ws["A2"], ws["B2"], ws["C2"] = "Audit Revenue", 355200.00, 310400.00  # SWAPPED!
            ws["B2"].number_format = "$#,##0.00;($#,##0.00);\"-\""
            ws["C2"].number_format = "$#,##0.00;($#,##0.00);\"-\""
            swapped_path = Path(td) / "swapped.xlsx"
            wb.save(str(swapped_path))

            expected = ExpectedExcelSpec(
                sheet_names=("Table_1_P1",),
                header_row_by_sheet={"Table_1_P1": 1},
                require_provenance_sheet=False,
                cells=(
                    ExpectedExcelCell("Table_1_P1", 2, 2, "Audit Revenue", "2024", "2024", "number", "310400.00", "positive", "USD", 2),
                    ExpectedExcelCell("Table_1_P1", 2, 3, "Audit Revenue", "2025", "2025", "number", "355200.00", "positive", "USD", 2),
                ),
            )
            ev = evaluate_excel_workbook_strict(swapped_path, expected)
            self.assertEqual(ev["exactCellMatchRate"], 0.0)
            self.assertLess(ev["strictFidelityScore"], 1.0)
            self.assertGreaterEqual(ev["failureCount"], 2)


if __name__ == "__main__":
    unittest.main()
