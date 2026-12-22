#!/usr/bin/env python3
"""Stage 1 Round 3 hidden Electron E2E check with 3 required screenshots (E1, R2)."""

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
from lib.hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def make_pdf(pdf_path: Path, title: str, text: str) -> None:
    code = r"""
import sys
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
c = canvas.Canvas(str(Path(sys.argv[1])), pagesize=letter, invariant=1)
c.setTitle(sys.argv[2])
c.setAuthor("Synthetic Author")
c.setFont("Helvetica", 12)
c.drawString(54, 720, sys.argv[3])
c.showPage()
c.save()
"""
    subprocess.run([str(VENV_PYTHON), "-c", code, str(pdf_path), title, text], check=True)


def make_rich_with_att(pdf_path: Path) -> None:
    code = r"""
import sys, pikepdf
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
raw = Path(sys.argv[1]).with_suffix(".raw.pdf")
c = canvas.Canvas(str(raw), pagesize=letter, invariant=1)
c.setTitle("Rich Workpaper")
c.setAuthor("Alice Auditor")
c.setFont("Helvetica", 12)
c.drawString(54, 720, "Cash $8,175.00 Variance $250.00")
c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    pdf.attachments["support.txt"] = b"SUPPORT_BYTES"
    pdf.save(sys.argv[1])
raw.unlink(missing_ok=True)
"""
    subprocess.run([str(VENV_PYTHON), "-c", code, str(pdf_path)], check=True)


def make_corrupt_pdf(pdf_path: Path) -> None:
    # Starts with PDF header so file picker/stat accepts it, fails cleanly inside pikepdf step
    pdf_path.write_bytes(b"%PDF-1.4\nBROKEN_CORRUPT_BODY_FOR_BATCH_TEST\n%%EOF\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots-dir", required=True)
    args = parser.parse_args()
    shots = Path(args.screenshots_dir).expanduser().resolve()
    shots.mkdir(parents=True, exist_ok=True)

    with hidden_test_directory("ledgerpdf-prod-s1r3-") as tmp:
        approved = tmp.resolve()
        good = approved / "good_stmt.pdf"
        bad = approved / "bad_corrupt.pdf"
        rich = approved / "rich_warn.pdf"
        out_dir = approved / "wf_out"
        out_dir.mkdir()
        handoff_file = approved / "handoffs.json"

        make_pdf(good, "Good Statement", "Cash $8,175.00")
        make_corrupt_pdf(bad)
        make_rich_with_att(rich)

        # Seed a pending handoff proposal for cleanup with adaptiveBw (triggers warning + requiredConfirmations!)
        warn_out = approved / "warn_cleaned.pdf"
        rich_sha = sha256(rich.read_bytes()).hexdigest()
        handoff_file.write_text(json.dumps([{
            "id": "hoff_warn_demo",
            "operation": "production_cleanup_apply",
            "sourcePath": str(rich),
            "sourceSha256": rich_sha,
            "outputPath": str(warn_out),
            "destination": str(warn_out),
            "inputHashes": {str(rich): rich_sha},
            "willChange": [],
            "potentialLosses": [],
            "params": {
                "path": str(rich),
                "output": str(warn_out),
                "options": {"adaptiveBw": True},
                "confirm_destructive": False,
            },
            "reason": "Demo warning + confirmation on approval screen",
            "proposedAt": "2026-12-22T12:00:00.000Z",
            "status": "pending",
        }], indent=2) + "\n", encoding="utf-8")

        # 1) Configure isolated fake HOME so liveDir()/agent-roots.json matches Electron main!
        fake_home = approved / "fake_home"
        fake_home.mkdir()
        if sys.platform == "darwin":
            live_dir = fake_home / "Library" / "Application Support" / "workpaper-binder"
        elif sys.platform == "win32":
            live_dir = fake_home / "workpaper-binder"
        else:
            live_dir = fake_home / ".config" / "workpaper-binder"
        live_dir.mkdir(parents=True)
        (live_dir / "agent-roots.json").write_text(
            json.dumps({"roots": [str(approved)]}, indent=2) + "\n",
            encoding="utf-8",
        )
        profile_dir = approved / "profile"
        profile_dir.mkdir()

        # Screenshot 1: Run the SAME workflow TWICE into one folder
        extra_env = {
            "HOME": str(fake_home),
            "XDG_CONFIG_HOME": str(fake_home / ".config"),
            "WPT_DEV_SHOW_WINDOW": "0",
            "WPT_DEV_PRODUCTION_FILE": str(good),
            "WPT_DEV_PRODUCTION_FILES": json.dumps([str(good)]),
            "WPT_DEV_PRODUCTION_DIR": str(out_dir),
            "WPT_PRODUCTION_HANDOFF_FILE": str(handoff_file),
        }

        with hidden_electron(APP_DIR, None, profile_dir, extra_env=extra_env) as page:
            page.locator(".doc-production-empty-trigger").click()
            expect(page.locator('[aria-label="Document Production Platform"]')).to_be_visible(timeout=10000)

            page.locator(".prod-pick-source").click()
            page.locator(".prod-pick-dir").click()
            page.locator('[data-prod-tab="workflows"]').click()
            expect(page.locator(".prod-wf-card")).to_have_count(20, timeout=10000)

            # Uncheck dry-run so workflow executes for real
            dry_chk = page.locator('input[type="checkbox"]').first
            if dry_chk.is_checked():
                dry_chk.uncheck()

            # Run #1
            page.get_by_role("button", name="Execute Workflow").click()
            expect(page.locator('[role="status"]')).to_contain_text("done:", timeout=20000)

            # Run #2 into the SAME folder (E1: MUST succeed because default checkpoint was deleted!)
            page.get_by_role("button", name="Execute Workflow").click()
            expect(page.locator('[role="status"]')).to_contain_text("done:", timeout=20000)
            page.screenshot(path=str(shots / "stage1-r3-repeat-workflow.png"))

            # Screenshot 3: Approval of a proposal that has a warning (check warnings & confirmation box!)
            warn_row = page.locator('[data-handoff-id="hoff_warn_demo"]')
            expect(warn_row).to_be_visible(timeout=15000)
            page.wait_for_timeout(400)
            warn_row.scroll_into_view_if_needed()
            # Ensure warning and confirmation checkbox are visible (or dump row text on failure)
            row_text = warn_row.inner_text()
            has_warning = warn_row.locator('[data-handoff-warnings="true"]').count() > 0
            assert has_warning, f"Expected warnings to be displayed on approval row! Row text: {row_text!r}"
            confirm_cb = warn_row.locator('input[type="checkbox"]')
            expect(confirm_cb).to_be_visible(timeout=10000)
            confirm_cb.check()
            page.screenshot(path=str(shots / "stage1-r3-approve-warning.png"))
            warn_row.locator(".prod-handoff-approve").click()
            expect(page.locator('[data-handoff-id="hoff_warn_demo"]')).to_have_attribute("data-handoff-status", "executed", timeout=20000)

        # Screenshot 2: Batch with one bad file (partly done naming failed file)
        out_dir2 = approved / "wf_batch_bad"
        out_dir2.mkdir()
        extra_env2 = {
            "HOME": str(fake_home),
            "XDG_CONFIG_HOME": str(fake_home / ".config"),
            "WPT_DEV_SHOW_WINDOW": "0",
            "WPT_DEV_PRODUCTION_FILE": str(good),
            "WPT_DEV_PRODUCTION_FILES": json.dumps([str(good), str(bad)]),
            "WPT_DEV_PRODUCTION_DIR": str(out_dir2),
            "WPT_PRODUCTION_HANDOFF_FILE": str(handoff_file),
        }
        with hidden_electron(APP_DIR, None, profile_dir, extra_env=extra_env2) as page:
            page.locator(".doc-production-empty-trigger").click()
            expect(page.locator('[aria-label="Document Production Platform"]')).to_be_visible(timeout=10000)
            page.get_by_role("button", name="Choose Multiple PDFs…").click()
            page.locator(".prod-pick-dir").click()
            page.locator('[data-prod-tab="workflows"]').click()
            expect(page.locator(".prod-wf-card")).to_have_count(20, timeout=10000)
            dry_chk = page.locator('input[type="checkbox"]').first
            if dry_chk.is_checked():
                dry_chk.uncheck()
            page.get_by_role("button", name="Execute Workflow").click()
            # T5: Preview isolates bad_corrupt.pdf as a per-file error; confirm runs good_stmt.pdf and reports "partly done".
            confirm_btn = page.locator(".prod-confirm-write")
            confirm_btn.wait_for(state="visible", timeout=15000)
            confirm_btn.click()
            status_el = page.locator('[role="status"]')
            expect(status_el).to_contain_text("partly done", timeout=20000)
            status_text = status_el.inner_text()
            assert "bad_corrupt.pdf" in status_text, f"Expected bad_corrupt.pdf in status: {status_text!r}"
            written_good = [p for p in out_dir2.iterdir() if p.is_file() and p.name.startswith("good_stmt") and p.suffix == ".pdf"]
            assert len(written_good) == 1, f"Expected good_stmt output PDF in {out_dir2}, found: {list(out_dir2.iterdir())}"
            page.screenshot(path=str(shots / "stage1-r3-batch-one-bad-file.png"))

    print("PASS verify-production-stage1-round3-desktop: 3 screenshots captured")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
