"""The Tesseract that ships beside the packaged engine (Windows).

It is always the one used, so everyone gets the version the accuracy gate
measured. ``WPT_TESSERACT`` and a copy found on the PC count only when nothing
is bundled: either could be left over from an older install.

A damaged installation can keep the program and lose some of its data. The
program would then look for that data in the folder it is started from, so an
incomplete copy counts as none.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


# Everything the program reads. build-tesseract.mjs refuses a build without them.
DATA = ("eng.traineddata", "osd.traineddata", "configs/tsv")


def bundled_exe() -> str | None:
    if not getattr(sys, "frozen", False):
        return None
    name = "tesseract.exe" if os.name == "nt" else "tesseract"
    exe = Path(sys.executable).resolve().parent / "tesseract" / name
    complete = exe.is_file() and all((exe.parent / "tessdata" / name).is_file() for name in DATA)
    return str(exe) if complete else None


def _same_file(one: str, other: str) -> bool:
    # Windows opens one file under many spellings of its path.
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def is_bundled(exe: str | None) -> bool:
    own = bundled_exe()
    return bool(exe and own and _same_file(exe, own))


def tessdata_prefix(exe: str | None) -> str | None:
    """Language data for ``exe``.

    Older Tesseract installers set TESSDATA_PREFIX for the whole PC. Our copy
    must not read another version's data, so it always gets its own.
    """
    if exe and is_bundled(exe):
        return str(Path(exe).resolve().parent / "tessdata")
    return os.environ.get("TESSDATA_PREFIX") or None
