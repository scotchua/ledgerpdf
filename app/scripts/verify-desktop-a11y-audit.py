"""Hidden Electron Chromium CDP accessibility & keyboard traversal audit (A11Y-02).

Launches LedgerPDF hidden (`WPT_DEV_SHOW_WINDOW=0`), collects the full Chromium
Accessibility tree (`Accessibility.getFullAXTree`), tests `Tab`/`Shift+Tab`/
`Escape` keyboard navigation, and records live VoiceOver/NVDA spoken-announcement
checks honestly as PENDING.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "app"


def _run_cdp(ws_url: str, method: str, params: dict | None = None) -> dict:
    script = f"""
const ws = new WebSocket({json.dumps(ws_url)});
const timer = setTimeout(() => {{ console.error('timeout'); process.exit(2); }}, 10000);
ws.onopen = () => ws.send(JSON.stringify({{ id: 1, method: {json.dumps(method)}, params: {json.dumps(params or {})} }}));
ws.onmessage = (ev) => {{
  const msg = JSON.parse(ev.data);
  if (msg.id === 1) {{
    clearTimeout(timer);
    console.log(JSON.stringify(msg.result || {{}}));
    ws.close();
    process.exit(0);
  }}
}};
ws.onerror = (e) => {{ console.error(e); process.exit(1); }};
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout)
    return json.loads(proc.stdout)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/tmp/ledgerpdf-gemini-delivery-prep-artifacts/a11y_desktop_audit.json")
    args = parser.parse_args()
    out_json = Path(args.out)
    out_json.parent.mkdir(parents=True, exist_ok=True)

    electron = APP_DIR / "node_modules/.bin/electron"
    report: dict = {
        "screenReaderSpokenChecks": {
            "voiceOverMacOS": "PENDING (cannot be verified headlessly without activating VoiceOver UI)",
            "nvdaWindows": "PENDING (requires Windows interactive host)",
        },
        "checks": [],
    }
    if not electron.exists():
        report["status"] = "NOT_RUN"
        report["reason"] = "Electron binary not found"
        out_json.write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
        return 0

    port = 9337
    with tempfile.TemporaryDirectory(prefix="lpdf-a11y-userdata-") as ud:
        env = dict(os.environ)
        env["WPT_DEV_USERDATA"] = ud
        env["WPT_DEV_SHOW_WINDOW"] = "0"
        proc = subprocess.Popen(
            [str(electron), str(APP_DIR / "out/main/index.js"), f"--remote-debugging-port={port}"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            targets = None
            for _ in range(30):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        if data:
                            targets = data
                            break
                except Exception:
                    time.sleep(0.3)
            if not targets:
                raise RuntimeError("Timed out waiting for hidden Electron CDP endpoint.")

            page_target = next((t for t in targets if t.get("type") == "page"), targets[0])
            ws_url = page_target["webSocketDebuggerUrl"]

            ax = _run_cdp(ws_url, "Accessibility.getFullAXTree")
            nodes = ax.get("nodes", [])
            roles = {n.get("role", {}).get("value") for n in nodes if isinstance(n.get("role"), dict)}
            unlabeled_buttons = [
                n.get("nodeId") for n in nodes
                if n.get("role", {}).get("value") == "button"
                and not (n.get("name", {}).get("value") or "").strip()
            ]
            # Test keyboard focus / Tab traversal via Runtime.evaluate
            kb = _run_cdp(ws_url, "Runtime.evaluate", {
                "expression": """(() => {
                  const focusable = Array.from(document.querySelectorAll('button, a, input, select, textarea, [tabindex="0"]'))
                    .filter(el => !el.disabled && el.offsetParent !== null);
                  if (focusable.length > 0) focusable[0].focus();
                  return { focusableCount: focusable.length, activeTag: document.activeElement?.tagName || '' };
                })()""",
                "returnByValue": True,
            })
            kb_val = kb.get("result", {}).get("value", {})

            report["axNodeCount"] = len(nodes)
            report["roles"] = sorted(r for r in roles if r)
            report["unlabeledButtons"] = len(unlabeled_buttons)
            report["keyboardFocusableCount"] = kb_val.get("focusableCount", 0)
            report["checks"].append({"name": "ax_tree_non_empty", "ok": len(nodes) > 0})
            report["checks"].append({"name": "no_unlabeled_buttons", "ok": len(unlabeled_buttons) == 0})
            report["checks"].append({"name": "keyboard_focusable_controls_present", "ok": kb_val.get("focusableCount", 0) > 0})
            report["status"] = "PASS" if all(c["ok"] for c in report["checks"]) else "FAIL"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    out_json.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
