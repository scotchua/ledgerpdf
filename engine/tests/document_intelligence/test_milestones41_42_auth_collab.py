"""Milestones 41-42 tests: Parameter-bound single-use write authorization & human/agent collaboration."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.authorization import WriteAuthorizationManager
from workpaper_engine.document_intelligence.collaboration import CollaborationSession
from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter


def _make_pdf(path: Path, body: str) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 740, body)
    c.showPage()
    c.save()


class Milestones41and42Tests(unittest.TestCase):
    def test_milestone41_parameter_bound_write_tokens_block_all_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src1 = td_p / "a.pdf"
            src2 = td_p / "b.pdf"
            out1 = td_p / "out1.xlsx"
            out2 = td_p / "out2.xlsx"
            _make_pdf(src1, "Document A")
            _make_pdf(src2, "Document B")

            mgr = WriteAuthorizationManager(default_ttl_seconds=60.0)
            grant = mgr.issue_preview_grant(
                operation="document_export_excel",
                input_paths=[src1],
                output_path=out1,
                output_format="xlsx",
                overwrite=False,
                config={"profile": "editable_accounting"},
            )

            # 1. Changed destination MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c1:
                mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src1], output_path=out2, output_format="xlsx", overwrite=False, config={"profile": "editable_accounting"})
            self.assertEqual(c1.exception.code, "CONFIRM_DESTINATION_MISMATCH")

            # 2. Changed input file MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c2:
                mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src2], output_path=out1, output_format="xlsx", overwrite=False, config={"profile": "editable_accounting"})
            self.assertEqual(c2.exception.code, "CONFIRM_INPUT_MISMATCH")

            # 3. Changed config options MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c3:
                mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={"profile": "clean_analysis"})
            self.assertEqual(c3.exception.code, "CONFIRM_CONFIG_MISMATCH")

            # 4. Changed format MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c4:
                mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="csv", overwrite=False, config={"profile": "editable_accounting"})
            self.assertEqual(c4.exception.code, "CONFIRM_FORMAT_MISMATCH")

            # 5. Changed overwrite decision MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c5:
                mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=True, config={"profile": "editable_accounting"})
            self.assertEqual(c5.exception.code, "CONFIRM_OVERWRITE_MISMATCH")

            # 6. Changed operation MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c6:
                mgr.validate_and_consume(grant.token, operation="document_export_word", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={"profile": "editable_accounting"})
            self.assertEqual(c6.exception.code, "CONFIRM_OPERATION_MISMATCH")

            # 7. Exact match succeeds ONCE, then replay MUST fail!
            mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={"profile": "editable_accounting"})
            with self.assertRaises(DocumentIntelligenceError) as c7:
                mgr.validate_and_consume(grant.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={"profile": "editable_accounting"})
            self.assertEqual(c7.exception.code, "CONFIRM_TOKEN_REPLAYED")

            # 8. Concurrent file modification on disk after preview MUST fail!
            grant2 = mgr.issue_preview_grant(operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={})
            _make_pdf(src1, "Tampered Concurrently!")
            with self.assertRaises(DocumentIntelligenceError) as c8:
                mgr.validate_and_consume(grant2.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={})
            self.assertEqual(c8.exception.code, "CONFIRM_INPUT_MODIFIED_CONCURRENTLY")

            # 9. Expired token MUST fail!
            grant3 = mgr.issue_preview_grant(operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={}, ttl_seconds=0.01)
            time.sleep(0.03)
            with self.assertRaises(DocumentIntelligenceError) as c9:
                mgr.validate_and_consume(grant3.token, operation="document_export_excel", input_paths=[src1], output_path=out1, output_format="xlsx", overwrite=False, config={})
            self.assertEqual(c9.exception.code, "CONFIRM_TOKEN_EXPIRED")

    def test_milestone42_agent_cannot_impersonate_human_and_concurrency_guarded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sess = CollaborationSession("binder_2025_q4")
            p1 = sess.submit_agent_proposal(
                agent_id="gemini-docintel",
                target_key="table:t1:cell:3,2",
                current_value="($4,200.00)",
                proposed_value="-4200.00",
                explanation="Normalized parenthesized credit amount using exact Decimal.",
                confidence=0.92,
                escalated_ambiguity=False,
                expected_revision=1,
            )

            # Agent attempting to accept its own proposal MUST be rejected!
            with self.assertRaises(DocumentIntelligenceError) as c_imp:
                sess.human_decide(p1.proposal_id, reviewer_id="scott.cpa", actor_role="agent", decision="accept")
            self.assertEqual(c_imp.exception.code, "AGENT_CANNOT_IMPERSONATE_HUMAN")

            with self.assertRaises(DocumentIntelligenceError) as c_bot:
                sess.human_decide(p1.proposal_id, reviewer_id="agent-auto", actor_role="human", decision="accept")
            self.assertEqual(c_bot.exception.code, "INVALID_HUMAN_REVIEWER_ID")

            # Human accepts with edits -> advances revision from 1 to 2!
            decided = sess.human_decide(
                p1.proposal_id, reviewer_id="scott.edwards@1953.tax", actor_role="human",
                decision="accept_with_edits", edited_value="-4200.50", note="Verified against bank statement",
                expected_revision=1,
            )
            self.assertEqual(decided.status, "accepted_with_edits")
            self.assertEqual(decided.final_value, "-4200.50")
            self.assertEqual(sess.revision, 2)

            # Stale revision proposal from concurrent agent MUST fail!
            with self.assertRaises(DocumentIntelligenceError) as c_conc:
                sess.submit_agent_proposal(
                    agent_id="gemini-docintel", target_key="table:t1:cell:4,2",
                    current_value="0", proposed_value="10", explanation="stale", confidence=0.8, expected_revision=1,
                )
            self.assertEqual(c_conc.exception.code, "CONCURRENT_EDIT_CONFLICT")

            hist_file = sess.save(Path(td) / "collab_history.json")
            self.assertTrue(hist_file.exists())


if __name__ == "__main__":
    unittest.main()
