"""The Tesseract that ships beside the packaged engine (Windows).

It wins over a copy found on the PC, so everyone gets the version the accuracy
gate measured. ``WPT_TESSERACT`` still overrides it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def bundled_exe() -> str | None:
    if not getattr(sys, "frozen", False):
        return None
    name = "tesseract.exe" if os.name == "nt" else "tesseract"
    exe = Path(sys.executable).resolve().parent / "tesseract" / name
    return str(exe) if exe.is_file() else None


def tessdata_prefix(exe: str | None) -> str | None:
    """Language data for ``exe``.

    Older Tesseract installers set TESSDATA_PREFIX for the whole PC. Our copy
    must not read another version's data, so it always gets its own.
    """
    if exe and exe == bundled_exe():
        return str(Path(exe).parent / "tessdata")
    return os.environ.get("TESSDATA_PREFIX") or None
