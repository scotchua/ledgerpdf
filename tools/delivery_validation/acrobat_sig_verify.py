"""Live background Adobe Acrobat DC verifier for SIG-01 & SIG-02."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.pdf_signatures import sign_pdf_copy

ACROBAT_APP = "/Applications/Adobe Acrobat DC/Adobe Acrobat.app"


def _osascript(script: str, timeout: int = 30) -> str:
    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"osascript failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def _acrobat_sig_inspect(in_pdf: Path) -> dict:
    assert in_pdf.exists() and in_pdf.stat().st_size > 0
    doc_name = in_pdf.name
    js = (
        "var out = []; "
        "for (var i=0; i<this.numFields; i++) { "
        "  var fn = this.getNthFieldName(i); "
        "  var f = this.getField(fn); "
        "  if (f && f.type === 'signature') { "
        "    var st = -99; "
        "    var info = {}; "
        "    try { st = f.signatureValidate(); } catch (e) { st = -98; } "
        "    try { info = f.signatureInfo() || {}; } catch (e) {} "
        "    out.push({name: fn, validateCode: st, status: info.status || 0, statusText: info.statusText || '', nameInfo: info.name || ''}); "
        "  } "
        "} "
        "JSON.stringify({numFields: this.numFields, signatures: out});"
    )
    escaped_js = js.replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
tell application "{ACROBAT_APP}"
  set opened to false
  try
    open (POSIX file "{in_pdf}") invisible yes
    set opened to true
    set res to do script "{escaped_js}"
    close (document "{doc_name}")
    set opened to false
    return res
  on error errMsg number errNum
    if opened then
      try
        close (document "{doc_name}")
      end try
    end if
    error errMsg number errNum
  end try
end tell
'''
    return json.loads(_osascript(script, timeout=45))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/tmp/ledgerpdf-gemini-delivery-prep-artifacts/acrobat_sig_results.json")
    args = parser.parse_args()
    out_json = Path(args.out)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    report: dict = {"app": ACROBAT_APP, "tests": [], "passed": 0, "failed": 0}

    count_str = _osascript(f'tell application "{ACROBAT_APP}" to count of documents', timeout=20)
    if int(count_str) != 0:
        report["status"] = "SKIPPED_PREEXISTING_DOCS"
        report["reason"] = f"{count_str} pre-existing docs open"
        out_json.write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
        return 2

    with tempfile.TemporaryDirectory(prefix="lpdf-acrobat-sig-") as td:
        d = Path(td)
        base = d / "sig_base.pdf"
        s1 = d / "sig_one.pdf"
        s2 = d / "sig_two.pdf"
        tampered = d / "sig_tampered.pdf"
        c = canvas.Canvas(str(base), pagesize=letter)
        c.drawString(72, 720, "Acrobat SIG-01/SIG-02 Dual Signature Verification — $45,000.00")
        c.save()

        sign_pdf_copy({
            "path": str(base), "output_path": str(s1),
            "signer_name": "Preparer Ephemeral", "field_name": "PreparerSig", "docmdp_p": 2,
        })
        sign_pdf_copy({
            "path": str(s1), "output_path": str(s2),
            "signer_name": "Reviewer Ephemeral", "field_name": "ReviewerSig",
        })
        raw = bytearray(s2.read_bytes())
        idx = raw.find(b"Approved synthetic")
        assert idx > 0
        raw[idx] = ord("X")
        tampered.write_bytes(bytes(raw))

        # Test 1: Acrobat validates dual signature doc (statusCode 3 = valid integrity / unknown signer trust!)
        res_dual = _acrobat_sig_inspect(s2)
        sigs = res_dual.get("signatures", [])
        ok_dual = len(sigs) == 2 and all(s.get("validateCode") in (3, 4) for s in sigs)
        report["tests"].append({"name": "sig02_dual_signature_acrobat", "ok": ok_dual, "acrobat": res_dual})

        # Test 2: Acrobat detects tampered document (Acrobat JS signatureValidate: 0=blank, 1=unknown, 2=invalid, 3=valid/unknown trust, 4=valid/trusted)
        res_tamp = _acrobat_sig_inspect(tampered)
        ok_tamp = any(s.get("validateCode") == 2 for s in res_tamp.get("signatures", []))
        report["tests"].append({"name": "sig01_tamper_detection_acrobat", "ok": ok_tamp, "acrobat": res_tamp})

        # Cross-check Poppler pdfsig version
        if shutil.which("pdfsig"):
            ps = subprocess.run(["pdfsig", "-nocert", str(s2)], capture_output=True, text=True)
            report["popplerPdfsigOk"] = ps.stdout.count("Signature is Valid.") == 2

        report["acrobatVersion"] = _osascript(f'tell application "{ACROBAT_APP}" to version')
        report["remainingOpenDocs"] = int(_osascript(f'tell application "{ACROBAT_APP}" to count of documents'))

    report["passed"] = sum(1 for t in report["tests"] if t.get("ok"))
    report["failed"] = sum(1 for t in report["tests"] if not t.get("ok"))
    report["status"] = "PASS" if report["failed"] == 0 else "FAIL"
    out_json.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
