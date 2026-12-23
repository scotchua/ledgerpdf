#!/usr/bin/env python3
"""Stage 1 Acceptance Test (C3): Agent MCP -> shared handoff queue -> Hidden Electron Approve & Run -> real output PDF.

Runs completely hidden (WPT_DEV_SHOW_WINDOW=0) with zero focus steals.
"""

from __future__ import annotations

from hashlib import sha256
import json
import os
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


def main() -> int:
    with hidden_test_directory("ledgerpdf-s1-handoff-") as tmp:
        approved = tmp / "approved"
        approved.mkdir()
        # Isolated fake HOME so liveDir() -> agent-roots.json AND production-handoffs.json are shared cleanly
        fake_home = tmp / "fake_home"
        fake_home.mkdir()
        if sys.platform == "darwin":
            live_dir = fake_home / "Library" / "Application Support" / "workpaper-binder"
        elif sys.platform == "win32":
            live_dir = fake_home / "workpaper-binder"
        else:
            live_dir = fake_home / ".config" / "workpaper-binder"
        live_dir.mkdir(parents=True)
        (live_dir / "agent-roots.json").write_text(
            json.dumps({"roots": [str(approved.resolve())]}, indent=2) + "\n",
            encoding="utf-8",
        )
        handoff_file = live_dir / "production-handoffs.json"

        src = approved / "handoff_src.pdf"
        out_pdf = approved / "handoff_out.pdf"
        subprocess.run(
            [
                str(VENV_PYTHON),
                "-c",
                "from reportlab.pdfgen.canvas import Canvas; import sys; "
                "c=Canvas(sys.argv[1], invariant=1); c.setFont('Helvetica',11); "
                "c.drawString(54,720,'Handoff Balance $8,175.00'); c.showPage(); c.save()",
                str(src),
            ],
            check=True,
        )
        orig_sha = sha256(src.read_bytes()).hexdigest()

        # 1. Real stdio MCP proposes an optimization into the shared handoff file
        node_script = """
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
const [server, src, out] = process.argv.slice(1);
const client = new Client({ name: 'handoff-proposer', version: '1.0.0' });
await client.connect(new StdioClientTransport({
  command: process.execPath,
  args: [server],
  env: { ...process.env, WPT_NO_LIVE: '1' }
}));
const reply = await client.callTool({
  name: 'production_handoff_propose',
  arguments: {
    operation: 'production_optimize',
    path: src,
    output: out,
    reason: 'Stage 1 E2E handoff test',
    params: { profile: 'office' }
  }
});
if (reply.isError) {
  console.error(reply.content.map(c => c.text).join('\\n'));
  process.exit(1);
}
console.log(reply.content.map(c => c.text).join(''));
await client.close();
"""
        env_mcp = {
            **os.environ,
            "HOME": str(fake_home),
            "APPDATA": str(fake_home),
            "XDG_CONFIG_HOME": str(fake_home / ".config"),
            "WPT_PRODUCTION_HANDOFF_FILE": str(handoff_file),
        }
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", node_script, str(APP_DIR / "out" / "mcp-server.cjs"), str(src), str(out_pdf)],
            cwd=str(APP_DIR),
            env=env_mcp,
            capture_output=True,
            text=True,
            check=True,
        )
        proposed = json.loads(proc.stdout.strip())
        assert proposed["queued"] is True
        handoff_id = proposed["handoff"]["id"]
        assert handoff_file.exists()
        assert not out_pdf.exists(), "Agent proposal must NOT write output file before human approval"

        # 2. Hidden Electron opens Document Production -> Workflows -> sees proposal -> Approve & Run
        extra_env = {
            "WPT_DEV_SHOW_WINDOW": "0",
            "HOME": str(fake_home),
            "APPDATA": str(fake_home),
            "XDG_CONFIG_HOME": str(fake_home / ".config"),
            "WPT_PRODUCTION_HANDOFF_FILE": str(handoff_file),
        }
        with hidden_electron(APP_DIR, None, tmp / "profile", extra_env=extra_env) as page:
            trigger = page.locator(".doc-production-empty-trigger")
            expect(trigger).to_be_visible(timeout=20000)
            trigger.click()
            page.locator('[data-prod-tab="workflows"]').click()

            row = page.locator(f'tr[data-handoff-id="{handoff_id}"]')
            expect(row).to_be_visible(timeout=10000)
            expect(row).to_contain_text("production_optimize")
            expect(row).to_contain_text("handoff_src.pdf")
            expect(row).to_contain_text("handoff_out.pdf")
            expect(row).to_contain_text("office")

            row.locator(".prod-handoff-approve").click()
            expect(row).to_have_attribute("data-handoff-status", "executed", timeout=20000)

        # 3. Verify real output PDF content and untouched original
        assert out_pdf.exists() and out_pdf.stat().st_size > 0
        assert sha256(src.read_bytes()).hexdigest() == orig_sha
        check = subprocess.run(
            [
                str(VENV_PYTHON),
                "-c",
                "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                "from workpaper_engine.production.common import extract_all_text; "
                "txt = ''.join(extract_all_text(Path(sys.argv[2]).read_bytes())); "
                "assert '$8,175.00' in txt, f'Missing amount: {txt!r}'; print('TEXT_OK')",
                str(REPO_DIR / "engine"),
                str(out_pdf),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "TEXT_OK" in check.stdout
        print(f"PASS verify-production-stage1-handoff: {handoff_id} proposed by MCP -> approved in hidden Electron -> real PDF verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
