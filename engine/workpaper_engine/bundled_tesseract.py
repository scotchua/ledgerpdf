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
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

# Everything the program reads, with the SHA-256 it shipped with. The models are
# the ones pinned in app/scripts/lib/tesseract-sources.json. A repair or a copied
# folder can leave another version under the same name.
DATA = {
    "eng.traineddata": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
    "osd.traineddata": "9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff",
    "configs/tsv": "59d079bb75d8b3d7c839a3564580cb559e362c93a9d70f234e421c0c3e767e04",
}

try:
    # build-engine.mjs writes this module when it freezes the Windows engine: the
    # program is compiled for each build, so its SHA-256 is not known before that.
    from workpaper_tesseract_pin import PROGRAM_SHA256 as PROGRAM  # type: ignore[import-not-found]
except ImportError:
    PROGRAM = None

DAMAGED = "LedgerPDF's own Tesseract is missing or damaged. Reinstall LedgerPDF to read scans"


def ours_only() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def _folder() -> Path:
    return Path(sys.executable).resolve().parent / "tesseract"


@lru_cache(maxsize=16)
def _digest(file: str, _size: int, _changed: int) -> str:
    return sha256(Path(file).read_bytes()).hexdigest()


def _as_shipped(file: Path, digest: str | None) -> bool:
    try:
        now = file.stat()
        # Read again only when the file has changed: this runs for every page.
        return _digest(str(file), now.st_size, now.st_mtime_ns) == digest
    except OSError:
        return False


def find(otherwise: Callable[[], str | None]) -> str | None:
    """The Tesseract to run. ``otherwise`` finds one where none is bundled."""
    if not ours_only():
        return otherwise()
    exe = _folder() / "tesseract.exe"
    data = _folder() / "tessdata"
    intact = _as_shipped(exe, PROGRAM) and all(_as_shipped(data / name, digest) for name, digest in DATA.items())
    return str(exe) if intact else None


def data_args() -> list[str]:
    """Goes right after the program's name in every command.

    Named this way, the folder is the only one Tesseract looks in, even if the
    data disappears before it starts. It ignores a TESSDATA_PREFIX whose folder
    is gone and looks elsewhere.
    """
    return ["--tessdata-dir", str(_folder() / "tessdata")] if ours_only() else []
