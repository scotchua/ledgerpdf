"""The Tesseract that ships beside the packaged engine (Windows).

It is always the one used, so everyone gets the version the accuracy gate
measured. ``WPT_TESSERACT`` and a copy found on the PC count only when nothing
is bundled: either could be left over from an older install.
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


def _same_file(one: str, other: str) -> bool:
    # Windows opens one file under many spellings of its path.
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def tessdata_prefix(exe: str | None) -> str | None:
    """Language data for ``exe``.

    Older Tesseract installers set TESSDATA_PREFIX for the whole PC. Our copy
    must not read another version's data, so it always gets its own.
    """
    own = bundled_exe()
    if exe and own and _same_file(exe, own):
        return str(Path(own).parent / "tessdata")
    return os.environ.get("TESSDATA_PREFIX") or None
