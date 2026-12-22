#!/usr/bin/env python3
"""Hidden Electron E2E verifier for CommentExchangeWorkspace (XFDF landing brief).

Checks:
1. Generates a synthetic PDF holding all three decision origins:
   - LedgerPDF human decision ("Recorded in LedgerPDF by a person")
   - Imported agent decision ("Imported by an agent")
   - Unmarked Acrobat/legacy decision ("Source not recorded")
2. Generates a synthetic XFDF file holding a new review decision ("Accepted").
3. Opens hidden Electron (WPT_DEV_SHOW_WINDOW=0), launches CommentExchangeWorkspace
   via focus_pdf_tool + Enter, reads and asserts all three origin labels on screen
   (both next to latest status and inside expanded history lines).
4. Clicks "Import XFDF…", verifies imported review decision count on screen,
   clicks "Reload statuses", verifies reloaded statuses include the newly imported
   decision ("Imported by a person") alongside prior decisions.
5. Saves one screenshot at the requested path.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import expect

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent
REPO_DIR = APP_DIR.parent
VENV_PYTHON = REPO_DIR / "engine" / ".venv" / "bin" / "python"

sys.path.insert(0, str(SCRIPT_DIR))
from lib.binder_toolbar import focus_pdf_tool  # noqa: E402
from lib.hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def make_fixtures(src_pdf: Path, xfdf_file: Path) -> None:
    code = r"""
import sys
from pathlib import Path
import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

out_pdf = Path(sys.argv[1])
out_xfdf = Path(sys.argv[2])
raw = out_pdf.with_suffix(".raw.pdf")

c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
c.setTitle("XFDF Desktop Check Fixture")
c.setFont("Helvetica-Bold", 14)
c.drawString(54, 730, "Synthetic Workpaper — Comment Exchange Landing Check")
c.setFont("Helvetica", 11)
c.drawString(54, 700, "Cash Balance: $8,175.00   Open Variance: $250.00")
c.showPage()
c.save()

with pikepdf.open(raw) as pdf:
    p0 = pdf.pages[0]

    # Parent 1: recorded in LedgerPDF by a person
    parent1 = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"),
        Rect=Array([480, 700, 504, 724]), P=p0.obj,
        NM="parent-lpdf", T="Alice", Contents="Verify cash tie-out", M="D:20261220100000Z",
    ))
    st1 = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"),
        Rect=Array([480, 700, 504, 724]), P=p0.obj,
        NM="st-lpdf-human", T="Alice", Contents="Accepted set by Alice",
        IRT=parent1, RT=Name("/R"), StateModel="Review", State="Accepted",
        M="D:20261220100500Z",
        LedgerPDFReviewDecision=Dictionary(Origin=Name("/LedgerPDF"), RecordedBy=Name("/Person")),
    ))

    # Parent 2: imported by an agent
    parent2 = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"),
        Rect=Array([480, 650, 504, 674]), P=p0.obj,
        NM="parent-agent", T="Bob", Contents="Check variance memo", M="D:20261220101000Z",
    ))
    st2 = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"),
        Rect=Array([480, 650, 504, 674]), P=p0.obj,
        NM="st-imported-agent", T="AgentBot", Contents="Completed via XFDF",
        IRT=parent2, RT=Name("/R"), StateModel="Review", State="Completed",
        M="D:20261220101500Z",
        LedgerPDFImportedReview=Dictionary(Origin=Name("/XFDF"), ImportedBy=Name("/Agent")),
    ))

    # Parent 3: unknown / unmarked origin (e.g. Acrobat or legacy)
    parent3 = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"),
        Rect=Array([480, 600, 504, 624]), P=p0.obj,
        NM="parent-unknown", T="Carol", Contents="Legacy review note", M="D:20261220102000Z",
    ))
    st3 = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"), Subtype=Name("/Text"),
        Rect=Array([480, 600, 504, 624]), P=p0.obj,
        NM="st-unknown-origin", T="Carol", Contents="Rejected set by Carol",
        IRT=parent3, RT=Name("/R"), StateModel="Review", State="Rejected",
        M="D:20261220102500Z",
    ))

    p0.obj[Name("/Annots")] = Array([parent1, st1, parent2, st2, parent3, st3])
    pdf.save(out_pdf, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
raw.unlink(missing_ok=True)

# XFDF containing a new human-imported decision replying to parent3
xfdf_xml = '''<?xml version="1.0" encoding="UTF-8"?>
<xfdf xmlns="http://ns.adobe.com/xfdf/" xml:space="preserve">
  <annots>
    <text page="0" name="st-imported-fresh" rect="480,600,504,624" title="Reviewer"
          date="D:20261222120000Z" inreplyto="parent-unknown" replyType="reply"
          statemodel="Review" state="Accepted">
      <contents>Accepted set by Reviewer</contents>
    </text>
  </annots>
</xfdf>
'''
out_xfdf.write_text(xfdf_xml, encoding="utf-8")
"""
    subprocess.run([str(VENV_PYTHON), "-c", code, str(src_pdf), str(xfdf_file)], check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", required=True)
    args = parser.parse_args()
    shot_path = Path(args.screenshot).expanduser().resolve()
    shot_path.parent.mkdir(parents=True, exist_ok=True)

    with hidden_test_directory("ledgerpdf-xfdf-desktop-") as tmp:
        src_pdf = tmp / "fixture.pdf"
        xfdf_file = tmp / "decision.xfdf"
        imported_pdf = tmp / "fixture_imported.pdf"
        make_fixtures(src_pdf, xfdf_file)
        orig_sha = sha256(src_pdf.read_bytes()).hexdigest()

        extra_env = {
            "WPT_DEV_SHOW_WINDOW": "0",
            "WPT_DEV_DELIVERY_XFDF_SOURCE": str(xfdf_file),
            "WPT_DEV_DELIVERY_SAVE_SEQUENCE": json.dumps([str(imported_pdf)]),
        }

        with hidden_electron(APP_DIR, src_pdf, tmp / "profile", extra_env=extra_env) as page:
            # Open CommentExchangeWorkspace through the real PDF tools menu
            focus_pdf_tool(page, ".comment-exchange-trigger")
            page.keyboard.press("Enter")

            dialog = page.locator('[aria-label="Comment Status and XFDF Exchange"]')
            expect(dialog).to_be_visible(timeout=15000)
            expect(dialog.locator('[aria-label="Review status reply controls"]')).to_contain_text(
                "Recorded in LedgerPDF by a person", timeout=15000
            )
            expect(dialog).to_contain_text("Imported by an agent")
            expect(dialog).to_contain_text("Source not recorded")

            # Expand every history <details> so provenance labels on history lines are also checked & visible
            dialog.locator("details summary").evaluate_all("els => els.forEach(el => el.click())")
            history_labels = dialog.locator('[data-origin-label="history"]').all_inner_texts()
            assert "Recorded in LedgerPDF by a person" in history_labels, history_labels
            assert "Imported by an agent" in history_labels, history_labels
            assert "Source not recorded" in history_labels, history_labels

            # Import XFDF decision
            dialog.get_by_role("button", name="Import XFDF…").click()
            import_sec = dialog.locator('[aria-label="XFDF import saved"]')
            expect(import_sec).to_be_visible(timeout=15000)
            expect(import_sec).to_contain_text("1 review decision(s) imported")
            assert imported_pdf.exists() and imported_pdf.stat().st_size > 0
            assert sha256(src_pdf.read_bytes()).hexdigest() == orig_sha, "Source PDF must remain untouched"

            # Reload statuses from saved copy
            dialog.get_by_role("button", name="Reload statuses").click()
            reloaded = dialog.locator('[aria-label="Reloaded statuses"]')
            expect(reloaded).to_be_visible(timeout=15000)
            expect(reloaded).to_contain_text("Imported by a person")
            expect(reloaded).to_contain_text("Recorded in LedgerPDF by a person")
            expect(reloaded).to_contain_text("Imported by an agent")

            reloaded.locator("details summary").evaluate_all("els => els.forEach(el => el.click())")
            page.wait_for_timeout(200)
            page.screenshot(path=str(shot_path))

    print(f"PASS verify-comment-exchange-desktop: all 3 origins + XFDF import + reload verified; screenshot saved to {shot_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
