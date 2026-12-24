"""Local Python bridge for the isolated Document Intelligence UI harness.

Reads a single JSON command on stdin and prints a single JSON result on stdout.
Uses the real `SecureMcpAdapter` and `pypdfium2` page renderer with zero network calls.
"""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
from pathlib import Path

import pypdfium2 as pdfium

from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter


def main() -> None:
    payload = json.loads(sys.stdin.read())
    approved_roots = payload.get("approvedRoots", [])
    action = payload.get("action")

    # Each call is its own process, so preview tokens need one fixed folder to outlive it.
    state_dir = Path(tempfile.gettempdir()) / "ledgerpdf_ui_harness_state"
    adapter = SecureMcpAdapter(approved_roots, state_dir=state_dir)

    if action == "invoke":
        res = adapter.invoke(payload["tool"], payload.get("args", {}))
        sys.stdout.write(json.dumps(res))
        return

    if action == "render_page":
        path = adapter._assert_approved_path(payload["path"])
        page_index = int(payload.get("pageIndex", 0))
        doc = pdfium.PdfDocument(str(path))
        try:
            idx = max(0, min(len(doc) - 1, page_index))
            pil = doc[idx].render(scale=120 / 72.0).to_pil().convert("RGB")
            buf = io.BytesIO()
            pil.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            sys.stdout.write(json.dumps({"ok": True, "dataUrl": f"data:image/png;base64,{b64}", "pageCount": len(doc)}))
        finally:
            doc.close()
        return

    sys.stdout.write(json.dumps({"ok": False, "error": {"code": "UNKNOWN_ACTION", "message": str(action)}}))


if __name__ == "__main__":
    main()
