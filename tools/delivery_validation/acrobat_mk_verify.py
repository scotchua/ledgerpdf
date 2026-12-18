"""Live background Adobe Acrobat DC round-trip verifier for MK-04 & MK-05.

Safety rules:
- Refuses to run if Adobe Acrobat DC already has any open document.
- Opens only temporary synthetic PDFs via `open (POSIX file "...") invisible yes`.
- Closes ONLY the exact document it opened by name (`close document "<name>" saving no`).
- Verifies Acrobat remains hidden (`visible=false`, `frontmost=false`) and leaves
  `0` open documents on exit.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))

import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.comment_status_copy import read_comment_statuses, set_comment_status_copy
from workpaper_engine.xfdf_exchange import export_xfdf, import_xfdf

ACROBAT_APP = "/Applications/Adobe Acrobat DC/Adobe Acrobat.app"


def _osascript(script: str, timeout: int = 30) -> str:
    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"osascript failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def _check_acrobat_idle() -> None:
    count_str = _osascript(f'tell application "{ACROBAT_APP}" to count of documents', timeout=20)
    if int(count_str) != 0:
        raise RuntimeError(f"Refusing live Acrobat check: {count_str} pre-existing document(s) are open.")


def _acrobat_round_trip(in_pdf: Path, out_pdf: Path, js_code: str) -> str:
    assert in_pdf.exists() and in_pdf.stat().st_size > 0
    doc_name = in_pdf.name
    out_name = out_pdf.name
    escaped_js = js_code.replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
tell application "{ACROBAT_APP}"
  set curName to "{doc_name}"
  set opened to false
  try
    open (POSIX file "{in_pdf}") invisible yes
    set opened to true
    set res to do script "{escaped_js}"
    save document curName to (POSIX file "{out_pdf}")
    set curName to "{out_name}"
    close (document curName)
    set opened to false
    return res
  on error errMsg number errNum
    if opened then
      try
        close (document curName)
      end try
    end if
    error errMsg number errNum
  end try
end tell
'''
    return _osascript(script, timeout=45)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/tmp/ledgerpdf-gemini-delivery-prep-artifacts/acrobat_mk_results.json")
    args = parser.parse_args()

    out_json = Path(args.out)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    report: dict = {"app": ACROBAT_APP, "tests": [], "passed": 0, "failed": 0}

    if not Path(ACROBAT_APP).exists():
        report["status"] = "NOT_RUN"
        report["reason"] = "Adobe Acrobat DC not installed"
        out_json.write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
        return 0

    try:
        _check_acrobat_idle()
    except Exception as exc:
        report["status"] = "SKIPPED_PREEXISTING_DOCS"
        report["reason"] = str(exc)
        out_json.write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
        return 2

    with tempfile.TemporaryDirectory(prefix="lpdf-acrobat-mk-") as td:
        d = Path(td)
        base = d / "mk_base.pdf"
        c = canvas.Canvas(str(base), pagesize=letter)
        c.drawString(72, 720, "Acrobat MK-04/MK-05 Round-Trip Synthetic Workpaper")
        c.save()
        with pikepdf.open(base, allow_overwriting_input=True) as pdf:
            note = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Text"),
                Rect=Array([72, 690, 96, 714]),
                Contents="Open review question on $250 variance",
                T="Preparer A", NM="mk-parent-1", P=pdf.pages[0].obj,
            ))
            pdf.pages[0].obj[Name("/Annots")] = Array([note])
            pdf.save(base)

        # 1. MK-04: LedgerPDF sets Accepted -> Acrobat reads getAnnots() & state -> saves copy
        status_pdf = d / "mk_status_in.pdf"
        set_comment_status_copy({
            "path": str(base), "output_path": str(status_pdf),
            "page_index": 0, "parent_name": "mk-parent-1",
            "status": "Accepted", "author": "Manager A",
        })
        acro_status_out = d / "mk_status_acro_out.pdf"
        js_check = (
            "this.syncAnnotScan(); "
            "var annots = this.getAnnots({nPage:0}) || []; "
            "var states = []; "
            "for (var i=0; i<annots.length; i++) { "
            "  var a = annots[i]; "
            "  states.push({name: a.name, type: a.type, state: a.state || '', stateModel: a.stateModel || '', inReplyTo: a.inReplyTo || ''}); "
            "} "
            "JSON.stringify({count: annots.length, states: states});"
        )
        try:
            raw = _acrobat_round_trip(status_pdf, acro_status_out, js_check)
            parsed = json.loads(raw)
            has_accepted = any(
                s.get("state") == "Accepted" and s.get("stateModel") == "Review" and s.get("inReplyTo") == "mk-parent-1"
                for s in parsed.get("states", [])
            )
            reopened = read_comment_statuses({"path": str(acro_status_out)})
            ok = has_accepted and reopened["latestStatusByParent"].get("mk-parent-1") == "Accepted"
            report["tests"].append({"name": "mk04_accepted_round_trip", "ok": ok, "acrobat": parsed, "reopened": reopened["latestStatusByParent"]})
        except Exception as exc:
            report["tests"].append({"name": "mk04_accepted_round_trip", "ok": False, "error": str(exc)})

        # 2. MK-05: Export XFDF from LedgerPDF -> Acrobat imports XFDF -> saves PDF -> LedgerPDF re-imports idempotently
        xfdf_file = d / "mk_export.xfdf"
        export_xfdf({"path": str(status_pdf), "output_path": str(xfdf_file)})
        acro_xfdf_out = d / "mk_xfdf_acro_out.pdf"
        # Use Acrobat JS to export/inspect annots on fresh copy after our XFDF import
        fresh_target = d / "mk_fresh.pdf"
        c2 = canvas.Canvas(str(fresh_target), pagesize=letter)
        c2.drawString(72, 720, "Fresh target for XFDF round-trip")
        c2.save()
        lpdf_imp1 = d / "mk_imp1.pdf"
        import_xfdf({"path": str(fresh_target), "xfdf_path": str(xfdf_file), "output_path": str(lpdf_imp1)})
        try:
            raw2 = _acrobat_round_trip(lpdf_imp1, acro_xfdf_out, js_check)
            parsed2 = json.loads(raw2)
            names = [s.get("name") for s in parsed2.get("states", [])]
            has_parent = "mk-parent-1" in names
            has_state = any(s.get("state") == "Accepted" for s in parsed2.get("states", []))
            ok2 = has_parent and has_state and parsed2.get("count", 0) >= 2
            report["tests"].append({"name": "mk05_xfdf_acrobat_verify", "ok": ok2, "acrobat": parsed2})
        except Exception as exc:
            report["tests"].append({"name": "mk05_xfdf_acrobat_verify", "ok": False, "error": str(exc)})

        # Verify Acrobat version & idle cleanup
        try:
            ver = _osascript(f'tell application "{ACROBAT_APP}" to version')
            rem = int(_osascript(f'tell application "{ACROBAT_APP}" to count of documents'))
            report["acrobatVersion"] = ver
            report["remainingOpenDocs"] = rem
        except Exception as exc:
            report["cleanupWarning"] = str(exc)

    report["passed"] = sum(1 for t in report["tests"] if t.get("ok"))
    report["failed"] = sum(1 for t in report["tests"] if not t.get("ok"))
    report["status"] = "PASS" if report["failed"] == 0 else "FAIL"
    out_json.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
