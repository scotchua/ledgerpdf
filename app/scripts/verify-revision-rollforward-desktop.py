#!/usr/bin/env python3
"""Hidden Electron E2E test for Compare -> Document revision & workpaper rollforward.

Uses `hidden_cdp.py` with `WPT_DEV_SHOW_WINDOW=0` so zero visible windows appear
and the user's active window/focus is never interrupted.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
ENGINE_PY = REPO_ROOT / "engine" / ".venv" / "bin" / "python"
sys.path.insert(0, str(APP_DIR / "scripts" / "lib"))

from hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def _sha(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _build_fixtures(root: Path) -> dict[str, Path]:
    before = root / "FY2024-workpapers.pdf"
    after = root / "FY2025-revised-packet.pdf"
    prior_binder = root / "FY2024-binder.pdf"
    session_out = root / "comparison-session.json"
    roll_out = root / "FY2025-rollforward-binder.pdf"
    report_dir = root / "exported-reports"

    code = r"""
import sys
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from workpaper_engine import binder as binder_mod

before, after, prior_binder = sys.argv[1:]

cb = canvas.Canvas(before, pagesize=letter, invariant=1)
cb.drawString(54, 720, "Balance Sheet FY2024")
cb.drawString(54, 700, "Cash Reserve   $10,000.00   $9,500.00")
cb.drawString(54, 680, "Open Variance  $250.00      $0.00")
cb.showPage()
cb.drawString(54, 720, "Schedule B - Debt Rollforward")
cb.drawString(54, 700, "Term Loan A    $50,000.00   $55,000.00")
cb.showPage()
cb.save()

ca = canvas.Canvas(after, pagesize=letter, invariant=1)
ca.drawString(54, 720, "Cover Sheet - Revised Audit Packet")
ca.drawString(54, 700, "Prepared for Review")
ca.showPage()
ca.drawString(54, 720, "Balance Sheet FY2024")
ca.drawString(54, 700, "Cash Reserve   $10,000.01   $9,500.00")
ca.drawString(54, 680, "Open Variance  $250.00      $0.00")
ca.showPage()
ca.drawString(54, 720, "Schedule B - Debt Rollforward")
ca.drawString(54, 700, "Term Loan A    $50,000.00   $55,000.00")
ca.showPage()
ca.save()

session = {
    "formatVersion": 15,
    "pages": [
        {"id": "p0", "source": "B", "index": 0, "rot": 0},
        {"id": "p1", "source": "B", "index": 1, "rot": 0},
    ],
    "bookmarks": [{"title": "Balance Sheet", "page": "p0"}],
    "marks": [{"id": "m1", "kind": "tick", "page": "p0", "nx": 0.5, "ny": 0.25, "note": "Agreed"}],
    "links": [],
    "footingExceptions": [
        {"id": "exc_250", "page": "p0", "status": "open", "amountCents": 25000, "detail": "Open $250 variance"},
    ],
    "waivers": [{"id": "w1", "page": "p0", "reason": "Prior waiver"}],
    "signoffs": [{"id": "so_1", "page": "p0", "role": "reviewer", "initials": "SE"}],
}
binder_mod.export_binder({
    "sources": {"B": before},
    "pages": session["pages"],
    "bookmarks": session["bookmarks"],
    "annotations": [],
    "links": [],
    "flatten": False,
    "session": session,
    "output": prior_binder,
})
"""
    proc = subprocess.run(
        [str(ENGINE_PY), "-c", code, str(before), str(after), str(prior_binder)],
        cwd=str(REPO_ROOT / "engine"),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Fixture generation failed:\n{proc.stderr or proc.stdout}")
    return {
        "before": before,
        "after": after,
        "prior_binder": prior_binder,
        "session_out": session_out,
        "roll_out": roll_out,
        "report_dir": report_dir,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots-dir", type=Path, required=True)
    parser.add_argument("--result-out", type=Path, required=True)
    args = parser.parse_args()
    args.screenshots_dir.mkdir(parents=True, exist_ok=True)
    args.result_out.parent.mkdir(parents=True, exist_ok=True)

    with hidden_test_directory("lpdf-rev-desktop-") as td:
        fx = _build_fixtures(td)
        orig_b = _sha(fx["before"])
        orig_a = _sha(fx["after"])
        userdata = td / "userdata"
        extra_env = {
            "WPT_DEV_COMPARE_BEFORE": str(fx["before"]),
            "WPT_DEV_COMPARE_AFTER": str(fx["after"]),
            "WPT_DEV_REVISION_SESSION_SAVE": str(fx["session_out"]),
            "WPT_DEV_REVISION_SESSION_LOAD": str(fx["session_out"]),
            "WPT_DEV_REVISION_PRIOR_BINDER": str(fx["prior_binder"]),
            "WPT_DEV_REVISION_ROLLFORWARD_OUT": str(fx["roll_out"]),
            "WPT_DEV_REVISION_REPORT_DIR": str(fx["report_dir"]),
        }
        with hidden_electron(APP_DIR, None, userdata, extra_env=extra_env) as page:
            page.wait_for_selector(".app", timeout=30000)

            # Open Compare pages dialog via menu / keyboard / toolbar button
            compare_btn = page.get_by_role("button", name="Compare pages").first
            if compare_btn.count() == 0:
                # Open Tools menu if collapsed
                tools_btn = page.get_by_role("button", name="PDF tools").first
                if tools_btn.count() > 0:
                    tools_btn.click()
                    page.get_by_role("menuitem", name="Compare pages").first.click()
            else:
                compare_btn.click()

            page.wait_for_selector(".compare-workspace", timeout=15000)
            page.get_by_role("button", name="Choose before PDF…").click()
            page.wait_for_selector('text="FY2024-workpapers.pdf"', timeout=15000)
            page.get_by_role("button", name="Choose after PDF…").click()
            page.wait_for_selector('text="FY2025-revised-packet.pdf"', timeout=15000)

            # Switch to Document revision mode
            page.get_by_role("button", name="Document revision").click()
            page.wait_for_selector(".compare-revision-root", timeout=10000)
            page.get_by_role("button", name="Align documents").click()
            page.wait_for_selector(".compare-revision-summary", timeout=30000)
            summary_text = page.locator(".compare-revision-summary").inner_text()
            page.screenshot(path=str(args.screenshots_dir / "01-revision-alignment.png"))

            # Click first aligned row and inspect evidence + one-cent change
            page.locator(".compare-revision-list button").first.click()
            page.wait_for_selector(".compare-revision-evidence", timeout=20000)
            page.screenshot(path=str(args.screenshots_dir / "02-revision-evidence.png"))

            # Pin + Undo check
            page.get_by_role("button", name="Pin", exact=True).click()
            page.wait_for_selector('button:has-text("History (1)")', timeout=15000)
            page.get_by_role("button", name="Undo", exact=True).click()
            page.wait_for_selector('button:has-text("History (0)")', timeout=15000)

            # Save session + Open session
            page.get_by_role("button", name="Save session…").click()
            page.wait_for_timeout(800)
            assert fx["session_out"].is_file(), "Session JSON was not saved"

            # Rollforward preview + select eligible items (uncertain items are never auto-checked!) + apply
            page.get_by_role("tab", name="Rollforward").click()
            page.wait_for_selector('table[aria-label="Rollforward inventory"]', timeout=15000)
            checkboxes = page.locator('table[aria-label="Rollforward inventory"] input[type="checkbox"]:not([disabled])')
            for i in range(checkboxes.count()):
                if not checkboxes.nth(i).is_checked():
                    checkboxes.nth(i).check()
            page.screenshot(path=str(args.screenshots_dir / "03-revision-rollforward.png"))
            apply_btn = page.locator('button:has-text("Apply")').first
            apply_btn.click()
            page.wait_for_selector('text=reopen-verified', timeout=20000)
            assert fx["roll_out"].is_file(), "Rollforward binder PDF was not saved"

            # Reports preview + export
            page.get_by_role("tab", name="Reports").click()
            page.wait_for_selector('button:has-text("Export PDF, Excel")', timeout=15000)
            page.get_by_role("button", name="Export PDF, Excel & JSON…").click()
            page.wait_for_selector('text=COUNTS VERIFIED', timeout=20000)
            page.screenshot(path=str(args.screenshots_dir / "04-revision-reports.png"))
            assert (fx["report_dir"] / "revision-report.pdf").is_file()
            assert (fx["report_dir"] / "revision-report.xlsx").is_file()
            assert (fx["report_dir"] / "revision-report.json").is_file()

        result = {
            "ok": True,
            "summaryText": summary_text,
            "sessionSaved": fx["session_out"].is_file(),
            "rollforwardSaved": fx["roll_out"].is_file(),
            "reportsExported": True,
            "originalsUntouched": _sha(fx["before"]) == orig_b and _sha(fx["after"]) == orig_a,
        }
        args.result_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
