"""The Tesseract that ships beside the packaged engine (Windows).

The packaged Windows app uses this copy and no other, so everyone gets the
version the accuracy gate measured. ``WPT_TESSERACT``, PATH and the usual
install folders are not consulted there. If this copy is missing or damaged,
the app says to reinstall LedgerPDF: another program or another version's
language data could misread a figure without anyone noticing.

Everywhere else nothing is bundled, and Tesseract is found as it always was.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

# Everything the program reads. build-tesseract.mjs refuses a build without them.
DATA = ("eng.traineddata", "osd.traineddata", "configs/tsv")

DAMAGED = "LedgerPDF's own Tesseract is missing or damaged. Reinstall LedgerPDF to read scans"


def ours_only() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def _folder() -> Path:
    return Path(sys.executable).resolve().parent / "tesseract"


def find(otherwise: Callable[[], str | None]) -> str | None:
    """The Tesseract to run. ``otherwise`` finds one where none is bundled."""
    if not ours_only():
        return otherwise()
    exe = _folder() / "tesseract.exe"
    complete = exe.is_file() and all((_folder() / "tessdata" / name).is_file() for name in DATA)
    return str(exe) if complete else None


def data_args() -> list[str]:
    """Goes right after the program's name in every command.

    Named this way, the folder is the only one Tesseract looks in, even if the
    data disappears before it starts. It ignores a TESSDATA_PREFIX whose folder
    is gone and looks elsewhere.
    """
    return ["--tessdata-dir", str(_folder() / "tessdata")] if ours_only() else []
