"""Tests for Phase 4 (Milestones 36-39): Separation, Multi-Page Templates, 8 Pipelines, Crash-Safe Batch."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.batch_runner import (
    BatchQueueRunner,
    LocalBatchScheduleConfig,
    check_disk_space_preflight,
    transactional_publish_dir,
)
from workpaper_engine.document_intelligence.ir import BBox
from workpaper_engine.document_intelligence.pipelines import (
    ACCOUNTING_PIPELINES,
    run_accounting_pipeline,
)
from workpaper_engine.document_intelligence.separation import (
    SeparationReviewSession,
    detect_document_boundaries,
)
from workpaper_engine.document_intelligence.templates import (
    ExtractionTemplate,
    TemplateAnchor,
    TemplateFieldSpec,
    apply_template,
    compare_templates,
    export_template_bundle,
    import_template_bundle,
    migrate_template,
)


def _make_simple_table_pdf(path: Path, title: str, rows: list[tuple[str, str]]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 745, title)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 705, "Account")
    c.drawRightString(490, 705, "Amount")
    c.setFont("Helvetica", 10)
    y = 685
    for lbl, amt in rows:
        c.drawString(72, y, lbl)
        c.drawRightString(490, y, amt)
        y -= 20
    c.showPage()
    c.save()


def _make_packet_with_duplicate_page(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    # Page 1: W-2 2025
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 745, "Form W-2 Wage and Tax Statement 2025")
    c.setFont("Helvetica", 10)
    c.drawString(72, 715, "Box 1 Wages, tips, other compensation $91,200.00")
    c.showPage()
    # Page 2: Exact duplicate of Page 1!
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 745, "Form W-2 Wage and Tax Statement 2025")
    c.setFont("Helvetica", 10)
    c.drawString(72, 715, "Box 1 Wages, tips, other compensation $91,200.00")
    c.showPage()
    # Page 3: Blank separator
    c.showPage()
    # Page 4: 1099-INT 2025
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 745, "Form 1099-INT Interest Income 2025")
    c.setFont("Helvetica", 10)
    c.drawString(72, 715, "Box 1 Interest income $1,840.00")
    c.showPage()
    c.save()


def _make_two_page_invoice(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, 740, "ACME VENDOR INVOICE")
    c.setFont("Helvetica", 10)
    c.drawString(72, 700, "Invoice Number:")
    c.drawString(220, 700, "INV-2025-0088")
    c.showPage()
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, 740, "REMITTANCE SUMMARY")
    c.setFont("Helvetica", 10)
    c.drawString(72, 700, "Amount Due:")
    c.drawString(220, 700, "$4,250.00")
    c.showPage()
    c.save()


class Milestones36to39AutomationTests(unittest.TestCase):
    def test_milestone36_duplicate_pages_and_configurable_naming_template(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pkt = Path(td) / "tax_pkt.pdf"
            _make_packet_with_duplicate_page(pkt)
            sep = detect_document_boundaries(pkt)
            self.assertEqual(len(sep.duplicate_pages), 1)
            self.assertEqual(sep.duplicate_pages[0].page_index, 1)
            self.assertEqual(sep.duplicate_pages[0].duplicate_of_page_index, 0)
            self.assertGreaterEqual(len(sep.groups), 2)

            sess = SeparationReviewSession(sep)
            exp = sess.export_split_packets(
                Path(td) / "out",
                organize_by_category=True,
                naming_template="{index:02d}_{category}_{year}_{title}.pdf",
            )
            self.assertGreaterEqual(len(exp["documents"]), 2)
            for doc in exp["documents"]:
                self.assertTrue(Path(doc["outputFile"]).exists())
                self.assertEqual(len(doc["outputSha256"]), 64)
                self.assertIn("2025", Path(doc["outputFile"]).name)

    def test_milestone37_multipage_template_migration_diff_and_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            inv = Path(td) / "inv_2p.pdf"
            _make_two_page_invoice(inv)

            tpl_v1 = ExtractionTemplate(
                template_id="acme_inv",
                name="Acme 2-Page Invoice",
                version="1.0.0",
                document_type="invoice",
                match_keywords=["ACME VENDOR INVOICE", "REMITTANCE"],
                anchors=[
                    TemplateAnchor("p1_hdr", "ACME VENDOR INVOICE", BBox(0.11, 0.04, 0.45, 0.09), max_drift=0.10, page_index=0),
                    TemplateAnchor("p2_hdr", "REMITTANCE SUMMARY", BBox(0.11, 0.04, 0.45, 0.09), max_drift=0.10, page_index=1),
                ],
                fields=[
                    TemplateFieldSpec("inv_no", "text", page_index=0, region=BBox(0.32, 0.09, 0.65, 0.14), required=True),
                    TemplateFieldSpec("amt_due", "currency", page_index=1, region=BBox(0.32, 0.09, 0.65, 0.14), required=True),
                ],
            )
            res = apply_template(inv, tpl_v1)
            self.assertFalse(res.refused, f"Unexpected drift: {res.drift_details}")
            self.assertEqual(res.fields["inv_no"].raw_value, "INV-2025-0088")
            self.assertEqual(res.fields["amt_due"].parsed_value, "4250.00")

            tpl_v2 = migrate_template(
                tpl_v1,
                "2.0.0",
                field_renames={"inv_no": "invoice_number"},
                add_fields=[TemplateFieldSpec("notes", "text", page_index=1, region=BBox(0.1, 0.2, 0.8, 0.3))],
            )
            diff = compare_templates(tpl_v1, tpl_v2)
            self.assertFalse(diff["identical"])
            self.assertEqual(diff["addedFields"], ["invoice_number", "notes"])
            self.assertEqual(diff["removedFields"], ["inv_no"])

            bundle_path = export_template_bundle([tpl_v1, tpl_v2], Path(td) / "bundle.json")
            reloaded = import_template_bundle(bundle_path)
            self.assertEqual(len(reloaded), 2)
            self.assertEqual(reloaded[1].version, "2.0.0")

    def test_milestone38_all_8_accounting_pipelines_with_preview_and_approval(self) -> None:
        self.assertEqual(len(ACCOUNTING_PIPELINES), 8)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            prior_pdf = td_p / "prior_2024.pdf"
            curr_pdf = td_p / "curr_2025.pdf"
            pkt_pdf = td_p / "tax_packet.pdf"
            _make_simple_table_pdf(prior_pdf, "Income Statement 2024", [("Revenue", "$100,000.00"), ("Rent", "$24,000.00")])
            _make_simple_table_pdf(curr_pdf, "Income Statement 2025", [("Revenue", "$135,000.00"), ("Rent", "$24,500.00")])
            _make_packet_with_duplicate_page(pkt_pdf)

            for pname in ACCOUNTING_PIPELINES:
                out_dir = td_p / f"pipe_{pname}"
                inputs = [prior_pdf, curr_pdf] if pname == "prior_vs_current_variance_analysis" else ([pkt_pdf] if pname == "tax_package_to_indexed_binder" else [curr_pdf])
                prev = run_accounting_pipeline(pname, inputs, out_dir, preview_only=True)
                self.assertEqual(prev.status, "preview")
                self.assertIsNotNone(prev.confirm_token)
                # Confirm & execute
                done = run_accounting_pipeline(pname, inputs, out_dir, preview_only=False, confirm_token=prev.confirm_token)
                self.assertEqual(done.status, "completed", f"Pipeline {pname} errors: {done.errors}")
                self.assertGreaterEqual(len(done.outputs), 2)
                for op in done.outputs:
                    self.assertTrue(Path(op).exists(), f"Missing output {op} for {pname}")

    def test_milestone39_disk_guard_transactional_publish_and_crash_restart_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Disk space pre-flight guard
            info = check_disk_space_preflight(td_p, min_free_mb=1.0)
            self.assertTrue(info["ok"])
            with self.assertRaises(DocumentIntelligenceError) as ctx:
                check_disk_space_preflight(td_p, min_free_mb=info["freeMb"] + 10_000.0)
            self.assertEqual(ctx.exception.code, "INSUFFICIENT_DISK_SPACE")

            # Transactional publish
            stg = td_p / "staging"
            stg.mkdir()
            (stg / "result.json").write_text('{"ok": true}', encoding="utf-8")
            final = transactional_publish_dir(stg, td_p / "published")
            self.assertTrue((final / "result.json").exists())
            self.assertFalse(stg.exists())

            # Disabled-by-default local schedule config
            sched = LocalBatchScheduleConfig("s1", "invoices_to_excel", str(td_p), str(td_p / "out"))
            self.assertFalse(sched.enabled)
            self.assertTrue(sched.require_approval_before_write)

            # Crash-restart stress test: simulate 5 PDFs where 2 completed & 1 was mid-flight ('running') during crash!
            pdfs = []
            for i in range(5):
                p = td_p / f"doc_{i}.pdf"
                _make_simple_table_pdf(p, f"Doc {i}", [("Cash", f"${(i + 1) * 100}.00")])
                pdfs.append(p)

            db = td_p / "crash_recovery.sqlite"
            runner1 = BatchQueueRunner(db, max_workers=2)
            runner1.enqueue(pdfs)
            # Simulate partial crash state directly in SQLite WAL
            with closing(sqlite3.connect(str(db))) as conn:
                rows = conn.execute("SELECT item_id FROM batch_items ORDER BY item_id").fetchall()
                conn.execute("UPDATE batch_items SET status = 'completed', result_json = '{\"pre\": 1}' WHERE item_id IN (?, ?)", (rows[0][0], rows[1][0]))
                conn.execute("UPDATE batch_items SET status = 'running', attempts = 1 WHERE item_id = ?", (rows[2][0],))
                conn.commit()

            processed_on_restart: list[str] = []
            runner2 = BatchQueueRunner(db, max_workers=2, max_retries=2)
            summary = runner2.run(lambda fp: (processed_on_restart.append(fp.name), {"recovered": True})[1], deduplicate=False)
            self.assertEqual(summary["counts"].get("completed"), 5)
            # Crucially: the 2 already-completed items were NOT re-run; only the 1 crashed ('running') + 2 pending = 3 items ran!
            self.assertEqual(len(processed_on_restart), 3)


if __name__ == "__main__":
    unittest.main()
