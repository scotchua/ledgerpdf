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


def _script_string(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r").replace("\n", "\\n")
    return '"' + escaped + '"'


def run(pdf: Path, code: str, save_as: Path | None = None):
    """Open one file out of view, run JavaScript in it, optionally save a copy, close it."""
    pdf = Path(pdf).resolve()
    source_path = _script_string(str(pdf))
    # Acrobat's JavaScript path may include a volume name. Supply the full path in both forms.
    body = (
        '(function(expected,devicePath){'
        'if(this.path!==expected && this.path!==devicePath)return "WRONG_DOCUMENT";'
        'var r;try{r={ok:true,value:(function(){' + code + '}).call(this)};}'
        'catch(e){r={ok:false,error:String(e)};}'
        'return (r.ok?"OK:":"JS:")+escape(JSON.stringify(r));'
        '}).call(this,' + json.dumps(str(pdf)) + ','
    )
    save = ""
    if save_as is not None:
        output_path = _script_string(str(Path(save_as).resolve()))
        save = f'''
    if answer starts with "OK:" then
      set targetDoc to my documentAtPath(sourcePath)
      if targetDoc is missing value then error "Acrobat's source document changed."
      save targetDoc to (POSIX file {output_path})
      considering case
        if (POSIX path of (file alias of targetDoc)) is {output_path} then set savedPath to {output_path}
      end considering
    end if'''
    raw = osascript(r'''
on replaceText(valueText, beforeText, afterText)
  set oldDelimiters to AppleScript's text item delimiters
  set AppleScript's text item delimiters to beforeText
  set pieces to text items of valueText
  set AppleScript's text item delimiters to afterText
  set joinedText to pieces as text
  set AppleScript's text item delimiters to oldDelimiters
  return joinedText
end replaceText

on jsString(valueText)
  set escapedText to my replaceText(valueText, "\\", "\\\\")
  set escapedText to my replaceText(escapedText, "\"", "\\\"")
  set escapedText to my replaceText(escapedText, linefeed, "\\n")
  set escapedText to my replaceText(escapedText, return, "\\r")
  return "\"" & escapedText & "\""
end jsString
''' + f'''
on documentAtPath(targetPath)
  tell application "{ACROBAT_APP}"
    repeat with docIndex from 1 to (count of documents)
      set candidate to a reference to document docIndex
      try
        considering case
          if (POSIX path of (file alias of candidate)) is targetPath then return candidate
        end considering
      end try
    end repeat
  end tell
  return missing value
end documentAtPath

on closeSource(sourcePath, savedPath)
  tell application "{ACROBAT_APP}"
    set targetDoc to missing value
    if savedPath is not missing value then set targetDoc to my documentAtPath(savedPath)
    if targetDoc is missing value then set targetDoc to my documentAtPath(sourcePath)
    if targetDoc is not missing value then close targetDoc saving no
  end tell
end closeSource

set sourcePath to {source_path}
set sourceAlias to (POSIX file sourcePath) as alias
set devicePath to "/" & my replaceText(sourceAlias as text, ":", "/")
set javascript to {_script_string(body)} & my jsString(devicePath) & ");"
set savedPath to missing value
tell application "{ACROBAT_APP}"
  if (count of documents) is not 0 then error "Acrobat has a document open. Close it and run this again."
  open sourceAlias invisible yes
  try
    set targetDoc to my documentAtPath(sourcePath)
    if targetDoc is missing value then error "Acrobat did not open the requested PDF."
    considering case
      if (POSIX path of (file alias of (active doc))) is not sourcePath then error "Acrobat's active document changed."
    end considering
    set answer to do script javascript
    if answer does not start with "OK:" and answer does not start with "JS:" then error "Acrobat's active document changed."
    {save}
    my closeSource(sourcePath, savedPath)
    return text 4 thru -1 of answer
  on error errorMessage number errorNumber
    try
      my closeSource(sourcePath, savedPath)
    end try
    error errorMessage number errorNumber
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
