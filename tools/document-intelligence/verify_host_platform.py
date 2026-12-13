#!/usr/bin/env python3
"""Milestone 45: Native macOS (arm64/x64) & Windows (x64) Host Verification Script.

Run this script on a target macOS or Windows workstation after bundling LedgerPDF
to verify host-specific OCR backends (Apple Vision on macOS, Windows.Media.Ocr
on Windows), Electron sidecar UTF-8 stdio pipes, and filesystem path semantics.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))


def main() -> int:
    from workpaper_engine.document_intelligence.ocr_engine import available_ocr_backends
    info = {
        "os": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "ocrBackends": available_ocr_backends(),
    }
    print(json.dumps(info, indent=2))
    # Run packaging checks
    proc = subprocess.run([sys.executable, str(Path(__file__).parent / "packaging_checks.py"), "-v"])
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
