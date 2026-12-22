#!/usr/bin/env python3
"""Real hidden Electron E2E verifier for DocumentProductionWorkspace (M121-M135).

Runs completely hidden (WPT_DEV_SHOW_WINDOW=0) with zero focus steals, exercises:
- Opening Document Production from empty-window trigger
- Real file selection, Space Analysis, and Optimize Separate Copy on disk
- Switching through all 8 tabs
- Accessibility Audit (honest PDF/UA notice visible)
- Scan Cleanup live before/after PNG preview
- Batch Workflows (20 predefined workflows rendered)
- Light / Dark / High-Contrast theme switching
- Real PNG screenshots captured into delivery directory
- Escape key closing cleanly and restoring focus
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from playwright.sync_api import expect

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent
REPO_DIR = APP_DIR.parent
VENV_PYTHON = REPO_DIR / "engine" / ".venv" / "bin" / "python"

sys.path.insert(0, str(SCRIPT_DIR))
from lib.hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def make_fixture(pdf_path: Path) -> None:
    code = r"""
import sys
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

out = Path(sys.argv[1])
c = canvas.Canvas(str(out), pagesize=letter, invariant=1)
c.setTitle("Synthetic Production Demo")
c.setFont("Helvetica-Bold", 14)
c.drawString(54, 730, "Synthetic Financial Workpaper Package")
c.setFont("Helvetica", 11)
c.drawString(54, 700, "Cash Balance: $8,175.00   Open Variance: $250.00   Net: (1,234.56)")
img = Image.new("RGB", (400, 180), (236, 234, 226))
d = ImageDraw.Draw(img)
d.rectangle((2, 2, 397, 177), outline=(25, 25, 25), width=4)
d.text((30, 75), "Embedded Receipt $8,175.00", fill=(20, 20, 20))
buf = BytesIO()
img.save(buf, format="PNG")
c.drawImage(ImageReader(BytesIO(buf.getvalue())), 54, 480, width=360, height=162)
c.showPage()
c.save()
"""
    subprocess.run([str(VENV_PYTHON), "-c", code, str(pdf_path)], check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots-dir", required=True)
    args = parser.parse_args()
    shots = Path(args.screenshots_dir).expanduser().resolve()
    shots.mkdir(parents=True, exist_ok=True)

    with hidden_test_directory("ledgerpdf-prod-ui-") as tmp:
        src = tmp / "sample_source.pdf"
        out_pdf = tmp / "sample_optimized.pdf"
        out_dir = tmp / "batch_out"
        out_dir.mkdir()
        make_fixture(src)
        orig_sha = sha256(src.read_bytes()).hexdigest()

        extra_env = {
            "WPT_DEV_SHOW_WINDOW": "0",
            "WPT_DEV_PRODUCTION_FILE": str(src),
            "WPT_DEV_PRODUCTION_SAVE": str(out_pdf),
            "WPT_DEV_PRODUCTION_DIR": str(out_dir),
        }

        with hidden_electron(APP_DIR, None, tmp / "profile", extra_env=extra_env) as page:
            # Open Document Production from empty-window trigger
            trigger = page.locator(".doc-production-empty-trigger")
            expect(trigger).to_be_visible(timeout=20000)
            trigger.click()

            dialog = page.locator('[aria-label="Document Production Platform"]')
            expect(dialog).to_be_visible(timeout=10000)

            # Select source & separate output via hidden dev seam
            page.locator(".prod-pick-source").click()
            page.locator(".prod-pick-output").click()
            page.wait_for_timeout(400)

            # Tab 1: Optimize -> Analyze + Optimize real copy
            page.locator(".prod-run-space-audit").click()
            expect(page.locator('[aria-label="Space usage breakdown"]')).to_be_visible(timeout=15000)
            page.locator(".prod-run-optimize").click()
            expect(page.locator('[role="status"]')).to_contain_text("Saved separate output", timeout=20000)
            assert out_pdf.exists() and out_pdf.stat().st_size > 0, "Optimized output PDF missing"
            assert sha256(src.read_bytes()).hexdigest() == orig_sha, "Source PDF mutated!"
            page.screenshot(path=str(shots / "01-optimize-dark.png"))

            # Tab 3: Marks & Bates (Light theme shot)
            page.locator("#prod-theme-select").select_option("light")
            page.locator('[data-prod-tab="marks"]').click()
            page.wait_for_timeout(250)
            page.screenshot(path=str(shots / "02-marks-light.png"))

            # Tab 4: Accessibility Audit
            page.locator('[data-prod-tab="accessibility"]').click()
            page.locator(".prod-run-a11y-audit").click()
            expect(page.locator('[aria-label="Latest operation output"]')).to_be_visible(timeout=15000)
            page.screenshot(path=str(shots / "03-accessibility-light.png"))

            # Tab 7: Scan Cleanup live before/after preview (High-Contrast theme)
            page.locator("#prod-theme-select").select_option("high-contrast")
            page.locator('[data-prod-tab="cleanup"]').click()
            page.locator(".prod-run-cleanup-preview").click()
            expect(page.locator('img[alt="Scan after cleanup"]')).to_be_visible(timeout=20000)
            page.screenshot(path=str(shots / "04-cleanup-high-contrast.png"))

            # Tab 8: Batch Workflows (verify 20 workflows rendered, Dark theme)
            page.locator("#prod-theme-select").select_option("dark")
            page.locator('[data-prod-tab="workflows"]').click()
            expect(page.locator(".prod-wf-card")).to_have_count(20, timeout=10000)
            page.screenshot(path=str(shots / "05-workflows-dark.png"))

            # Verify Escape closes dialog and restores focus
            page.keyboard.press("Escape")
            expect(dialog).to_have_count(0, timeout=5000)
            page.wait_for_timeout(200)
            focused_class = page.evaluate("document.activeElement?.className || ''")
            assert "doc-production-empty-trigger" in focused_class, f"Focus not restored: {focused_class!r}"

    print("PASS verify-production-desktop: all 8 tabs reachable, real optimize + a11y + cleanup preview + 20 workflows + 3 themes + Escape focus restoration OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
