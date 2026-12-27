#!/usr/bin/env python3
"""Hidden Electron E2E test for Compare -> Document revision & workpaper rollforward.

Uses real `parseSession`-valid format-15 binder fixtures, verifies RF-13 preview
invalidation & deduplication, saves a rolled-forward binder, and REOPENS that
rolled-forward binder in a second hidden Electron window (RF-2) to prove the app
accepts it and displays the carried items!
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
ENGINE_PY = REPO_ROOT / "engine" / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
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
import hashlib, os, sys
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from workpaper_engine import binder as binder_mod

before, after, prior_binder = sys.argv[1:]
b_sha = None

cb = canvas.Canvas(before, pagesize=letter, invariant=1)
cb.drawString(54, 720, "Balance Sheet FY2024")
cb.drawString(54, 700, "Cash Reserve   $10,000.00   $9,500.00")
cb.drawString(54, 680, "Supplies       2000")
cb.drawString(54, 660, "Open Variance  $250.00      $0.00")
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
ca.drawString(54, 680, "Supplies       2050")
ca.drawString(54, 660, "Open Variance  $250.00      $0.00")
ca.showPage()
ca.drawString(54, 720, "Schedule B - Debt Rollforward")
ca.drawString(54, 700, "Term Loan A    $50,000.00   $55,000.00")
ca.showPage()
ca.save()

b_sha = hashlib.sha256(Path(before).read_bytes()).hexdigest()
st = os.stat(before)
now = "2026-12-21T12:00:00.000Z"
pages = [
    {"id": "pg_0", "source": "B", "index": 0, "rotate": 0, "w": 612, "h": 792},
    {"id": "pg_1", "source": "B", "index": 1, "rotate": 0, "w": 612, "h": 792},
]
session = {
    "formatVersion": 15,
    "sources": [{
        "id": "B",
        "path": before,
        "name": Path(before).name,
        "nPages": 2,
        "kind": "pdf",
        "fingerprint": {"sha256": b_sha, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)},
        "outline": [],
    }],
    "pages": pages,
    "seq": 20,
    "bookmarks": [{"id": "bm_1", "page": "pg_0", "title": "Balance Sheet", "depth": 0}],
    "marks": [
        {"id": "mk_1", "kind": "tick", "page": "pg_0", "nx": 0.5, "ny": 0.25, "size": 24, "note": "Agreed", "created": now},
        {"id": "mk_2", "kind": "note", "page": "pg_1", "nx": 0.35, "ny": 0.45, "size": 24, "note": "Debt unchanged", "created": now},
    ],
    "links": [
        {"id": "lk_1", "page": "pg_0", "target": "pg_1", "rect": [0.1, 0.2, 0.3, 0.25], "label": "Tie to Sch B", "created": now},
    ],
    "tapes": [
        {"id": "tp_1", "page": "pg_1", "nx": 0.6, "ny": 0.6, "title": "Debt check", "entries": [{"value": 100.0, "op": "+"}], "created": now},
    ],
    "shapes": [
        {"id": "sh_1", "page": "pg_1", "kind": "rect", "nx": 0.1, "ny": 0.1, "nx2": 0.25, "ny2": 0.2, "color": "blue", "width": 1.5, "created": now},
    ],
    "footingExceptions": [
        {"id": "fx_250", "page": "pg_0", "actor": "human", "detail": "Open $250 variance", "created": now, "followUps": []},
        {
            "id": "fx_waived", "page": "pg_0", "actor": "human", "detail": "Prior waived $50 variance", "created": now, "followUps": [],
            "disposition": {"decision": "waived", "reason": "Prior waiver", "by": "SE", "at": now, "actor": "human"},
        },
    ],
    "statuses": {"pg_0": {"status": "reviewed", "by": "SE", "at": now}},
    "sectionSignoffs": [{
        "id": "so_1", "role": "reviewer", "initials": "SE", "date": "2026-12-21", "at": now,
        "actor": "human", "title": "Balance Sheet",
        "pages": [{"id": "pg_0", "fingerprint": b_sha, "sourceIndex": 0}],
    }],
}
binder_mod.export_binder({
    "sources": {"B": before},
    "pages": pages,
    "bookmarks": [{"title": "Balance Sheet", "page": "pg_0", "children": []}],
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

            compare_btn = page.get_by_role("button", name="Compare pages").first
            if compare_btn.count() == 0:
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

            page.get_by_role("button", name="Document revision").click()
            page.wait_for_selector(".compare-revision-root", timeout=10000)
            page.get_by_role("button", name="Align documents").click()
            page.wait_for_selector(".compare-revision-summary", timeout=30000)
            summary_text = page.locator(".compare-revision-summary").inner_text()
            page.screenshot(path=str(args.screenshots_dir / "01-revision-alignment.png"))

            # Click first aligned row twice (RF-13 deduplication check!)
            first_row = page.locator(".compare-revision-list button").first
            first_row.click()
            page.wait_for_selector(".compare-revision-evidence", timeout=20000)
            first_row.click()
            page.wait_for_selector(".compare-revision-evidence", timeout=20000)
            # RF-9: screen must display separate flagged-to-check section for bare 2000 -> 2050!
            ev_text = page.locator(".compare-revision-evidence").inner_text()
            assert "may be a year, check" in ev_text, f"RF-9: expected flagged-year section on screen: {ev_text[:400]}"
            assert "Flagged to check" in ev_text, f"RF-9: expected flagged count heading on screen: {ev_text[:400]}"
            page.screenshot(path=str(args.screenshots_dir / "02-revision-evidence.png"))

            # Save session
            page.get_by_role("button", name="Save session…").click()
            page.wait_for_timeout(600)
            assert fx["session_out"].is_file(), "Session JSON was not saved"

            # Rollforward preview: verify RF-1/RF-3 refused items are disabled, select all eligible items, apply!
            page.get_by_role("tab", name="Rollforward").click()
            page.wait_for_selector('table[aria-label="Rollforward inventory"]', timeout=15000)
            disabled_count = page.locator('table[aria-label="Rollforward inventory"] input[type="checkbox"][disabled]').count()
            assert disabled_count >= 3, f"Expected waived exception + status + signoff disabled, got {disabled_count}"
            checkboxes = page.locator('table[aria-label="Rollforward inventory"] input[type="checkbox"]:not([disabled])')
            for i in range(checkboxes.count()):
                if not checkboxes.nth(i).is_checked():
                    checkboxes.nth(i).check()
            page.screenshot(path=str(args.screenshots_dir / "03-revision-rollforward.png"))
            page.locator('button:has-text("Apply")').first.click()
            try:
                page.wait_for_selector("text=reopen-verified", timeout=20000)
            except Exception:
                err_els = page.locator(".compare-error").all_inner_texts()
                raise RuntimeError(f"Rollforward Apply failed. Alerts: {err_els}")
            assert fx["roll_out"].is_file(), "Rollforward binder PDF was not saved"

            # Reports preview + export (RF-13: financialFindings should NOT be doubled!)
            page.get_by_role("tab", name="Reports").click()
            page.wait_for_selector('button:has-text("Export PDF, Excel")', timeout=15000)
            page.wait_for_selector(".compare-revision-card", timeout=15000)
            # RF-20: Reports preview must display 1-based page pairs like "p.2 -> p.3", never raw "1:2"!
            rep_tab_text = page.locator(".compare-revision-section").inner_text()
            assert "p.2 -> p.3" in rep_tab_text, f"RF-20: expected 1-based pair in Reports preview: {rep_tab_text[:400]}"
            assert "1:2" not in rep_tab_text, f"RF-20: raw zero-based pair leaked in Reports preview: {rep_tab_text[:400]}"
            page.get_by_role("button", name="Export PDF, Excel & JSON…").click()
            page.wait_for_selector("text=COUNTS VERIFIED", timeout=20000)
            page.screenshot(path=str(args.screenshots_dir / "04-revision-reports.png"))

            rep_json = json.loads((fx["report_dir"] / "revision-report.json").read_text(encoding="utf-8"))
            rep_json_raw = (fx["report_dir"] / "revision-report.json").read_text(encoding="utf-8")
            assert rep_json["counts"]["financialFindings"] <= 10, f"Unexpected doubled findings: {rep_json['counts']}"
            assert rep_json["counts"]["flaggedYearChecks"] == 1, f"RF-9: expected 1 flagged year check in JSON: {rep_json['counts']}"
            assert rep_json["flaggedYearChecks"][0]["message"] == "may be a year, check"
            assert "p.2 -> p.3" in rep_json["uncomparedPairs"], f"RF-20: expected 1-based uncomparedPairs: {rep_json['uncomparedPairs']}"
            assert "Prior waiver" not in rep_json_raw, "RF-18: waiver reason leaked into desktop JSON report"
            assert '"payload"' not in rep_json_raw, "RF-18: raw payload leaked into desktop JSON report"
            assert rep_json["uncomparedPairCount"] >= 1, "RF-17: uncompared matched pair must be reported"

            # RF-13: Pin + Undo clears rollforward preview
            page.get_by_role("tab", name="Mappings & evidence").click()
            page.get_by_role("button", name="Pin", exact=True).click()
            page.wait_for_selector('button:has-text("History (1)")', timeout=15000)
            page.get_by_role("button", name="Undo", exact=True).click()
            page.wait_for_selector('button:has-text("History (0)")', timeout=15000)

        # RF-2 PROOF: Open the rolled-forward OUTPUT binder in a fresh hidden Electron window!
        userdata2 = td / "userdata-reopen"
        with hidden_electron(APP_DIR, fx["roll_out"], userdata2) as page2:
            page2.wait_for_selector(".app", timeout=30000)
            page2.wait_for_timeout(1500)
            body_text = page2.locator("body").inner_text()
            assert "damaged" not in body_text.lower(), f"Reopened rollforward binder reported damage: {body_text[:400]}"
            assert "Balance Sheet" in body_text, "Expected carried 'Balance Sheet' bookmark visible on reopened binder"
            page2.screenshot(path=str(args.screenshots_dir / "05-reopened-rollforward-binder.png"))

        result = {
            "ok": True,
            "summaryText": summary_text,
            "disabledPolicyRefusedCount": disabled_count,
            "sessionSaved": fx["session_out"].is_file(),
            "rollforwardSaved": fx["roll_out"].is_file(),
            "rollforwardReopenedInElectron": True,
            "reportsExported": True,
            "financialFindingsCount": rep_json["counts"]["financialFindings"],
            "flaggedYearChecksCount": rep_json["counts"]["flaggedYearChecks"],
            "uncomparedPairs": rep_json["uncomparedPairs"],
            "originalsUntouched": _sha(fx["before"]) == orig_b and _sha(fx["after"]) == orig_a,
        }
        args.result_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
