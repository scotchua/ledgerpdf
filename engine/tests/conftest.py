"""Make fixture generators available after the normal engine dependencies."""
from pathlib import Path
import sys


validation = Path(__file__).resolve().parents[1] / ".venv" / "validation"
if validation.is_dir():
    sys.path.append(str(validation))
