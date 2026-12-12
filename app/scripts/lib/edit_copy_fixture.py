"""Create a disposable editable binder for desktop PDF editing checks."""

from pathlib import Path
import re
import shutil
import subprocess


def make_edit_binder(app, root):
    built = subprocess.run(['npm', 'run', 'build:mcp'], cwd=app, text=True, capture_output=True, timeout=60)
    assert built.returncode == 0, built.stderr or built.stdout
    made = subprocess.run(['node', 'scripts/verify-tape-clipboard.mjs'], cwd=app,
                          text=True, capture_output=True, timeout=120)
    assert made.returncode == 0, made.stderr or made.stdout
    match = re.search(r'PASS tape clipboard MCP: (.+)', made.stdout)
    assert match, made.stdout
    binder = root / 'open-binder.pdf'
    shutil.copyfile(Path(match.group(1).strip()) / 'editable.pdf', binder)
    print('Using generated tape clipboard binder', flush=True)
    return binder
