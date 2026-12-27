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
    body = (
        '(function(expected,devicePath){'
        'if(this.path!==expected && this.path!==devicePath)return "WRONG_DOCUMENT";'
        'var r;try{r={ok:true,value:(function(){' + code + '}).call(this)};}'
        'catch(e){r={ok:false,error:String(e)};}'
        'return (r.ok?"OK:":"JS:")+escape(JSON.stringify(r));'
        '}).call(this,' + json.dumps(str(pdf)) + ','
    )
    close_body = (
        '(function(paths){'
        'if(paths.indexOf(this.path)!==-1){this.closeDoc(true);return "CLOSED";}'
        'var docs=app.activeDocs||[];'
        'for(var i=0;i<docs.length;i++){'
        'if(paths.indexOf(docs[i].path)!==-1){docs[i].closeDoc(true);return "CLOSED";}'
        '}return "NOT_FOUND";'
        '}).call(this,['
    )
    output_setup = ""
    save = ""
    if save_as is not None:
        output = Path(save_as).resolve()
        output_setup = f'''set outputPath to {_script_string(str(output))}
set outputDirAlias to (POSIX file {_script_string(str(output.parent))}) as alias
set outputDevicePath to "/" & my replaceText(outputDirAlias as text, ":", "/") & {_script_string(output.name)}
set closeAfterSaveScript to closePrefix & "," & my jsString(outputPath) & "," & my jsString(outputDevicePath) & "]);"
'''
        save = '''
    if answer starts with "OK:" then
      set activePath to do script "this.path"
      considering case
        if activePath is not sourcePath and activePath is not devicePath then error "Acrobat's source document changed."
      end considering
      set cleanupScript to closeAfterSaveScript
      save active doc to (POSIX file outputPath)
      set activePath to do script "this.path"
      considering case
        if activePath is not outputPath and activePath is not outputDevicePath then error "Acrobat did not save the requested PDF."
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
set sourcePath to {source_path}
set sourceAlias to (POSIX file sourcePath) as alias
set devicePath to "/" & my replaceText(sourceAlias as text, ":", "/")
set javascript to {_script_string(body)} & my jsString(devicePath) & ");"
set closePrefix to {_script_string(close_body)} & my jsString(sourcePath) & "," & my jsString(devicePath)
set cleanupScript to closePrefix & "]);"
{output_setup}tell application "{ACROBAT_APP}"
  if (count of documents) is not 0 then error "Acrobat has a document open. Close it and run this again."
  try
    open sourceAlias invisible yes
    set answer to do script javascript
    if answer does not start with "OK:" and answer does not start with "JS:" then error "Acrobat did not open the requested PDF."
    {save}
    if (do script cleanupScript) is not "CLOSED" then error "Acrobat could not find the opened PDF to close it."
    return text 4 thru -1 of answer
  on error errorMessage number errorNumber
    try
      if (count of documents) is not 0 then do script cleanupScript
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
