"""Standalone runner for the FORM-05 tax round trip check.

Runs engine/tests/test_form_tax_roundtrip.py with pytest. Needs the engine dependencies only.
It never launches Acrobat and never executes PDF JavaScript.

Usage: python tools/forms_validation/check_tax_roundtrip.py [extra pytest args]
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEST_FILE = ROOT / "engine" / "tests" / "test_form_tax_roundtrip.py"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    return int(pytest.main([
        str(TEST_FILE), "-p", "no:cacheprovider", "--rootdir", str(ROOT / "engine"),
        "-c", str(ROOT / "engine" / "pytest.ini"), *args,
    ]))


if __name__ == "__main__":
    raise SystemExit(main())
