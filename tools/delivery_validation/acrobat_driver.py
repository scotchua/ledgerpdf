"""Drive Adobe Acrobat on this Mac for the live checks in this folder.

Only made-up temporary files are opened, always out of view. Nothing starts while Acrobat has a
document open, and only a document opened here is ever closed.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "engine"))
ACROBAT_APP = "/Applications/Adobe Acrobat DC/Adobe Acrobat.app"
# Acrobat may only write a file from JavaScript inside its own container.
ACROBAT_TEMP = Path.home() / "Library/Containers/com.adobe.Acrobat.Pro/Data/tmp"


def osascript(script: str, timeout: int = 45) -> str:
    done = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or done.stdout.strip())
    return done.stdout.strip()


def open_documents() -> int:
    return int(osascript(f'tell application "{ACROBAT_APP}" to count of documents', 20))


def run(pdf: Path, code: str, save_as: Path | None = None):
    """Open one file out of view, run JavaScript in it, optionally save a copy, close it."""
    pdf = Path(pdf).resolve()
    if open_documents():
        raise RuntimeError("Acrobat has a document open. Close it and run this again.")
    # AppleScript turns letters outside the Mac's own character set into dots, so text comes back escaped.
    body = ("(function(){var r;try{r={ok:true,value:(function(){" + code + "}).call(this)};}"
            "catch(e){r={ok:false,error:String(e)};}return escape(JSON.stringify(r));}).call(this);")
    quoted = body.replace("\\", "\\\\").replace('"', '\\"')
    save = ""
    if save_as is not None:
        save_as = Path(save_as).resolve()
        save = f'save document openName to (POSIX file "{save_as}")\n    set openName to "{save_as.name}"'
    raw = osascript(f'''
tell application "{ACROBAT_APP}"
  set openName to "{pdf.name}"
  open (POSIX file "{pdf}") invisible yes
  try
    set answer to do script "{quoted}"
    {save}
    close (document openName) saving no
    return answer
  on error message number code
    try
      close (document openName) saving no
    end try
    error message number code
  end try
end tell''')
    answer = json.loads(re.sub(r"%u([0-9A-Fa-f]{4})|%([0-9A-Fa-f]{2})",
                               lambda m: chr(int(m[1] or m[2], 16)), raw))
    if not answer["ok"]:
        raise RuntimeError("Acrobat JavaScript: " + answer["error"])
    return answer.get("value")


def main(name: str, checks) -> int:
    """Run each check, print one JSON report and optionally save it with --out."""
    import argparse
    parser = argparse.ArgumentParser(description=name)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report: dict = {"check": name, "tests": []}
    if not Path(ACROBAT_APP).exists():
        report["status"] = "NOT_RUN"
    elif open_documents():
        report["status"] = "SKIPPED_PREEXISTING_DOCS"
    else:
        report["acrobatVersion"] = osascript(f'tell application "{ACROBAT_APP}" to version')
        for check in checks:
            try:
                report["tests"].append({"name": check.__name__, "ok": True, "seen": check()})
            except Exception as exc:
                report["tests"].append({"name": check.__name__, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        report["remainingOpenDocs"] = open_documents()
        report["status"] = "PASS" if all(t["ok"] for t in report["tests"]) and not report["remainingOpenDocs"] else "FAIL"
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return {"PASS": 0, "FAIL": 1}.get(report["status"], 2)
