#!/usr/bin/env python3
"""Real hidden Electron E2E acceptance test for DP-01, DP-02, and DP-03.

Run with system python3 (which has Playwright) — uses engine/.venv/bin/python
for fixture generation and independent pikepdf/pypdfium2 PDF inspection, and
Poppler CLI (`pdftotext`, `pdffonts`, `pdfsig`) for secondary independent checks.

Zero visible windows, zero focus changes, zero physical print jobs, zero external
PDF viewers. Every workflow is entered through real keyboard controls in the
running Electron app (`focus_pdf_tool` + `Enter`, `Tab`, `Escape`).
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from playwright.sync_api import expect

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent
REPO_DIR = APP_DIR.parent
VENV_PYTHON = REPO_DIR / "engine" / ".venv" / "bin" / "python"
FONT_PATH = APP_DIR / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf"

sys.path.insert(0, str(SCRIPT_DIR))
from lib.binder_toolbar import focus_pdf_tool  # noqa: E402
from lib.hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def run_venv_json(code: str, *args: str) -> dict:
    proc = subprocess.run(
        [str(VENV_PYTHON), "-c", code, *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def make_mixed_fixture(pdf_path: Path) -> dict:
    code = r"""
import json, sys
from pathlib import Path
import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

out = Path(sys.argv[1])
font_file = Path(sys.argv[2])
pdfmetrics.registerFont(TTFont("LibSans", str(font_file)))

tmp = out.with_suffix(".raw.pdf")
c = canvas.Canvas(str(tmp), pagesize=(612, 792), initialFontName="LibSans", initialFontSize=10, invariant=1)
c.setTitle("Synthetic Mixed Workpaper")
# Hairline vector grid + small 5pt type for vector print verification
c.setLineWidth(0.25)
for x in range(72, 273, 40):
    c.line(x, 620, x, 700)
for y in range(620, 701, 20):
    c.line(72, y, 272, y)
c.setFont("LibSans", 5)
c.drawString(76, 626, "HAIRLINE_5PT_VECTOR_LABEL")
c.setFont("LibSans", 11)
c.drawString(72, 560, "Schedule A: Synthetic Workpaper")
c.drawString(72, 535, "Taxpayer SSN: 123-45-6789")
c.drawString(72, 515, "Near-match ref: 123-45-6799")
c.drawString(72, 495, "Open variance: $250.00")
c.showPage()

# Page 2: Legal (612 x 1008 pt)
c.setPageSize((612, 1008))
c.setLineWidth(0.25)
c.line(72, 900, 540, 900)
c.setFont("LibSans", 11)
c.drawString(72, 870, "Page 2 Legal Size Support Schedule")
c.drawString(72, 845, "Retained amount: $8,175.00")
c.showPage()
c.save()

with pikepdf.open(tmp) as pdf:
    p0 = pdf.pages[0]
    ap_stream = pdf.make_indirect(pikepdf.Stream(
        pdf,
        b"q 0.95 0.85 0.2 rg 0 0 24 24 re f Q",
        Type=Name("/XObject"),
        Subtype=Name("/Form"),
        BBox=Array([0, 0, 24, 24]),
    ))
    annot = pdf.make_indirect(Dictionary(
        Type=Name("/Annot"),
        Subtype=Name("/Text"),
        Rect=Array([480, 520, 504, 544]),
        P=p0.obj,
        NM="lpdf-synth-1",
        T="Alice Reviewer",
        Contents="Verify revenue cutoff synthetic note",
        Name=Name("/Comment"),
        M="D:20261218120000Z",
        AP=Dictionary(N=ap_stream),
    ))
    p0.obj[Name("/Annots")] = Array([annot])
    pdf.save(out, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
tmp.unlink(missing_ok=True)
print(json.dumps({"ok": True, "pages": 2}))
"""
    return run_venv_json(code, str(pdf_path), str(FONT_PATH))


def verify_spool_pdf(spool_path: Path, expected_label: str) -> dict:
    txt = subprocess.run(["pdftotext", str(spool_path), "-"], capture_output=True, text=True, check=True).stdout
    fonts = subprocess.run(["pdffonts", str(spool_path)], capture_output=True, text=True, check=True).stdout
    code = r"""
import json, sys, pikepdf
p = sys.argv[1]
with pikepdf.open(p) as pdf:
    sizes = [[round(float(pg.mediabox[2] - pg.mediabox[0]), 1), round(float(pg.mediabox[3] - pg.mediabox[1]), 1)] for pg in pdf.pages]
    has_paths = False
    has_text = False
    images = 0
    for pg in pdf.pages:
        ops = [str(op) for _, op in pikepdf.parse_content_stream(pg)]
        if any(o in ("m", "l", "S", "s", "re") for o in ops):
            has_paths = True
        if any(o in ("Tj", "TJ") for o in ops):
            has_text = True
        res = pg.obj.get("/Resources")
        if res and "/XObject" in res:
            for _, xo in res["/XObject"].items():
                if xo.get("/Subtype") == pikepdf.Name("/Image"):
                    images += 1
    print(json.dumps({"pages": len(pdf.pages), "sizes": sizes, "hasPaths": has_paths, "hasText": has_text, "imageCount": images}))
"""
    info = run_venv_json(code, str(spool_path))
    assert expected_label in txt, f"Missing vector text '{expected_label}' in {spool_path}"
    assert info["hasPaths"] and info["hasText"], f"Spool lacks vector paths/text: {info}"
    assert info["imageCount"] == 0, f"Spool unexpectedly contains raster images: {info}"
    info["pdffonts"] = fonts.strip().splitlines()
    return info


def verify_pdfa_file(pdf_path: Path) -> dict:
    code = r"""
import json, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    oi = pdf.Root.get("/OutputIntents")
    oi_subtypes = [str(item.get("/S")) for item in oi] if oi else []
    meta = bytes(pdf.Root["/Metadata"].read_bytes()).decode("utf-8", errors="replace") if "/Metadata" in pdf.Root else ""
    print(json.dumps({
        "outputIntents": oi_subtypes,
        "hasPdfaidPart2": "pdfaid:part>2" in meta,
        "hasPdfaidConfB": "pdfaid:conformance>B" in meta,
    }))
"""
    res = run_venv_json(code, str(pdf_path))
    assert "/GTS_PDFA1" in res["outputIntents"], res
    assert res["hasPdfaidPart2"] and res["hasPdfaidConfB"], res
    return res


def verify_redacted_file(pdf_path: Path, secret: str, near_match: str) -> dict:
    poppler_txt = subprocess.run(["pdftotext", str(pdf_path), "-"], capture_output=True, text=True, check=True).stdout
    raw_bytes = pdf_path.read_bytes()
    code = r"""
import json, sys, pypdfium2 as pdfium, pikepdf
path, secret, near_match = sys.argv[1], sys.argv[2], sys.argv[3]
doc = pdfium.PdfDocument(path)
texts = []
for i in range(len(doc)):
    pg = doc[i]
    tp = pg.get_textpage()
    texts.append(tp.get_text_range())
    tp.close()
    pg.close()
doc.close()
joined = "\n".join(texts)
with pikepdf.open(path) as pdf:
    imgs = 0
    for pg in pdf.pages:
        res = pg.obj.get("/Resources")
        if res and "/XObject" in res:
            for _, xo in res["/XObject"].items():
                if xo.get("/Subtype") == pikepdf.Name("/Image"):
                    imgs += 1
print(json.dumps({"secretInPdfium": secret in joined, "nearMatchInPdfium": near_match in joined, "imageCount": imgs, "pageCount": len(texts)}))
"""
    info = run_venv_json(code, str(pdf_path), secret, near_match)
    assert secret not in poppler_txt, "Secret leaked in pdftotext"
    assert secret.encode("ascii") not in raw_bytes, "Secret leaked in raw PDF bytes"
    assert not info["secretInPdfium"], "Secret leaked in pypdfium2"
    assert near_match in poppler_txt and info["nearMatchInPdfium"], "Near match lost!"
    assert info["imageCount"] == info["pageCount"], f"Every page should be one picture: {info}"
    info["secretInPoppler"] = False
    info["secretInRawBytes"] = False
    info["nearMatchInPoppler"] = True
    return info


def verify_status_pdf(pdf_path: Path) -> dict:
    code = r"""
import json, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    found = []
    for pg in pdf.pages:
        for a in pg.obj.get("/Annots", []):
            if a.get("/StateModel") and str(a.get("/StateModel")) == "Review":
                found.append({"state": str(a.get("/State")), "author": str(a.get("/T", "")), "hasIRT": "/IRT" in a})
    print(json.dumps({"statuses": found}))
"""
    info = run_venv_json(code, str(pdf_path))
    assert any(s["state"] == "Accepted" and s["hasIRT"] for s in info["statuses"]), info
    return info


def verify_signed_pdf(pdf_path: Path) -> dict:
    pdfsig = subprocess.run(["pdfsig", str(pdf_path)], capture_output=True, text=True, check=False)
    code = r"""
import json, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    acro = pdf.Root.get("/AcroForm")
    fields = list(acro.get("/Fields", [])) if acro else []
    sigs = [str(f.get("/T")) for f in fields if f.get("/FT") == pikepdf.Name("/Sig")]
    print(json.dumps({"sigFields": sigs}))
"""
    info = run_venv_json(code, str(pdf_path))
    assert len(info["sigFields"]) == 1, info
    info["pdfsigExit"] = pdfsig.returncode
    info["pdfsigOutput"] = (pdfsig.stdout + pdfsig.stderr).strip()[:600]
    return info


def verify_accessible_pdf(pdf_path: Path) -> dict:
    code = r"""
import json, sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    mi = pdf.Root.get("/MarkInfo")
    vp = pdf.Root.get("/ViewerPreferences")
    meta = bytes(pdf.Root["/Metadata"].read_bytes()).decode("utf-8", errors="replace") if "/Metadata" in pdf.Root else ""
    tabs = [str(pg.obj.get("/Tabs")) for pg in pdf.pages]
    print(json.dumps({
        "marked": bool(mi and mi.get("/Marked") is True),
        "lang": str(pdf.Root.get("/Lang", "")),
        "displayDocTitle": bool(vp and vp.get("/DisplayDocTitle") is True),
        "hasStructTreeRoot": "/StructTreeRoot" in pdf.Root,
        "tabs": tabs,
        "hasPdfuaidPart1": "pdfuaid:part>1" in meta,
    }))
"""
    info = run_venv_json(code, str(pdf_path))
    assert info["marked"] and info["hasStructTreeRoot"] and info["displayDocTitle"] and info["hasPdfuaidPart1"], info
    assert all(t == "/S" for t in info["tabs"]), info
    return info


def list_print_tmpdirs() -> set[str]:
    td = Path(tempfile.gettempdir())
    return {p.name for p in td.iterdir() if p.name.startswith("ledgerpdf-print-")}


def open_tool_by_keyboard(page, selector: str) -> None:
    item = focus_pdf_tool(page, selector)
    item.press("Enter")


def assert_focus_restored_to_tools_trigger(page) -> None:
    active_cls = page.evaluate("() => document.activeElement?.className ?? ''")
    assert "pdf-tools-trigger" in active_cls, f"Expected focus on .pdf-tools-trigger, got {active_cls!r}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args()

    before_tmp = list_print_tmpdirs()
    results: dict = {"ok": False, "workflows": {}, "axTreeDialogs": {}, "pendingValidators": ["veraPDF 2b", "veraPDF ua1", "live VoiceOver/NVDA", "Windows native"]}

    with hidden_test_directory("lpdf-dp-e2e-") as work:
        userdata = work / "userdata"
        userdata.mkdir(parents=True, exist_ok=True)
        src_pdf = work / "mixed_workpaper.pdf"
        stale_pdf = work / "stale_copy.pdf"
        make_mixed_fixture(src_pdf)
        shutil.copy2(src_pdf, stale_pdf)
        src_hash_before = file_sha256(src_pdf)

        spool_300 = work / "spool-300.pdf"
        spool_600 = work / "spool-600.pdf"
        pdfa_out = work / "export-pdfa.pdf"
        redact_out = work / "export-redacted.pdf"
        status_out = work / "export-status.pdf"
        rejected_status_out = work / "export-rejected-status.pdf"
        xfdf_out = work / "export-comments.xfdf"
        xfdf_import_out = work / "export-xfdf-imported.pdf"
        signed_out = work / "export-signed.pdf"
        accessible_out = work / "export-accessible.pdf"
        cert_p12 = work / "dp01_signer.p12"
        cert_pw = "Dp01-Synthetic-Pass!"
        run_venv_json(
            r"""
import json, sys
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
p12_path, pw = sys.argv[1], sys.argv[2]
now = datetime.now(timezone.utc)
ca_key = rsa.generate_private_key(65537, 2048)
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DP01 Synthetic CA")])
ca_cert = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
    .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .sign(ca_key, hashes.SHA256()))
key = rsa.generate_private_key(65537, 2048)
ee_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DP01 Synthetic Signer")])
ee_cert = (x509.CertificateBuilder().subject_name(ee_name).issuer_name(ca_name)
    .public_key(key.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
        encipher_only=False, decipher_only=False), critical=True)
    .sign(ca_key, hashes.SHA256()))
open(p12_path, "wb").write(pkcs12.serialize_key_and_certificates(
    b"dp01", key, ee_cert, [ca_cert], serialization.BestAvailableEncryption(pw.encode("utf-8"))))
print(json.dumps({"ok": True}))
""",
            str(cert_p12),
            cert_pw,
        )

        extra_env = {
            "WPT_DEV_OPEN": str(src_pdf),
            "WPT_DEV_CERT_PATH": str(cert_p12),
            "WPT_DEV_PRINT_CAPTURE_SEQUENCE": json.dumps([str(spool_300), str(spool_600)]),
            "WPT_DEV_DELIVERY_SAVE_SEQUENCE": json.dumps([
                None,
                str(pdfa_out),
                str(redact_out),
                str(status_out),
                str(xfdf_out),
                None,
                str(src_pdf),
                str(xfdf_import_out),
                str(rejected_status_out),
                str(signed_out),
            ]),
            "WPT_DEV_DELIVERY_XFDF_SOURCE": str(xfdf_out),
            "WPT_DEV_BINDER_SAVE_SEQUENCE": json.dumps([str(accessible_out)]),
        }

        with hidden_electron(APP_DIR, None, userdata, extra_env=extra_env) as page:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 2", timeout=45000)
            cdp = page.context.new_cdp_session(page)

            def check_ax_dialog(name: str) -> int:
                tree = cdp.send("Accessibility.getFullAXTree")
                dialogs = [n for n in tree.get("nodes", []) if n.get("role", {}).get("value") == "dialog"]
                assert dialogs, f"No AX dialog role found for {name}"
                results["axTreeDialogs"][name] = len(dialogs)
                return len(dialogs)

            # 1. Print Preflight (DP-02): keyboard open, Escape cancel, 300 DPI, 600 DPI, headless viewer refusal
            open_tool_by_keyboard(page, ".print-binder-trigger")
            dlg = page.get_by_role("dialog", name="Vector Print Preflight Report")
            expect(dlg).to_be_visible(timeout=20000)
            expect(dlg).to_contain_text("Mixed page sizes")
            check_ax_dialog("PrintPreflightWorkspace")
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            assert_focus_restored_to_tools_trigger(page)

            # 300 DPI capture
            open_tool_by_keyboard(page, ".print-binder-trigger")
            expect(dlg).to_be_visible(timeout=20000)
            dlg.get_by_role("button", name="Save vector spool (300 DPI)…").click()
            expect(dlg).to_contain_text("Outcome: virtual_captured", timeout=30000)
            expect(dlg).to_contain_text("Physical print job submitted: No")
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            assert_focus_restored_to_tools_trigger(page)

            # 600 DPI capture
            open_tool_by_keyboard(page, ".print-binder-trigger")
            expect(dlg).to_be_visible(timeout=20000)
            dlg.get_by_role("combobox", name="Virtual spool resolution").select_option("600")
            dlg.get_by_role("button", name="Save vector spool (600 DPI)…").click()
            expect(dlg).to_contain_text("Outcome: virtual_captured", timeout=30000)
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)

            # Headless system_viewer refusal
            open_tool_by_keyboard(page, ".print-binder-trigger")
            expect(dlg).to_be_visible(timeout=20000)
            dlg.get_by_role("button", name="Open print dialog…").click()
            expect(dlg).to_contain_text("Outcome: failed", timeout=20000)
            expect(dlg).to_contain_text("disabled in background/headless mode")
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)

            results["workflows"]["DP-02_print"] = {
                "spool300": verify_spool_pdf(spool_300, "HAIRLINE_5PT_VECTOR_LABEL"),
                "spool600": verify_spool_pdf(spool_600, "HAIRLINE_5PT_VECTOR_LABEL"),
                "headlessViewerRefused": True,
                "cancelFocusRestored": True,
            }

            # 2. PDF/A-2b Export (DP-01)
            open_tool_by_keyboard(page, ".pdfa-export-trigger")
            dlg = page.get_by_role("dialog", name="PDF/A-2b Export")
            expect(dlg).to_be_visible(timeout=20000)
            expect(dlg).to_contain_text("Source Preflight", timeout=20000)
            check_ax_dialog("PdfAExportWorkspace")
            dlg.get_by_role("button", name="Cancel").click()
            expect(dlg).to_be_hidden(timeout=10000)
            assert_focus_restored_to_tools_trigger(page)

            open_tool_by_keyboard(page, ".pdfa-export-trigger")
            expect(dlg).to_contain_text("Source Preflight", timeout=20000)
            # First save click hits scripted save-dialog cancel (None) — zero output written
            dlg.get_by_role("button", name="Save PDF/A-2b copy…").click()
            expect(page.locator("footer.statusbar")).to_contain_text("PDF/A-2b export cancelled", timeout=15000)
            assert not pdfa_out.exists(), "Cancelled PDF/A save unexpectedly created output!"
            # Second save click writes separate PDF/A-2b copy
            dlg.get_by_role("button", name="Save PDF/A-2b copy…").click()
            expect(dlg).to_contain_text("NOT_RUN", timeout=30000)
            dlg.get_by_role("button", name="Re-inspect saved copy").click()
            expect(dlg).to_contain_text("Reloaded Saved Copy", timeout=20000)
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            results["workflows"]["DP-01_pdfa"] = verify_pdfa_file(pdfa_out)

            # 3. Vector Text Redaction (DP-01) — selective partial redaction preserving near-match
            open_tool_by_keyboard(page, ".text-redaction-trigger")
            dlg = page.get_by_role("dialog", name="Vector Text Redaction")
            expect(dlg).to_be_visible(timeout=20000)
            check_ax_dialog("TextRedactionWorkspace")
            dlg.get_by_role("button", name="Search & preview").click()
            expect(dlg).to_contain_text("Matches (2)", timeout=20000)
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            assert_focus_restored_to_tools_trigger(page)

            open_tool_by_keyboard(page, ".text-redaction-trigger")
            expect(dlg).to_be_visible(timeout=20000)
            dlg.get_by_role("button", name="Search & preview").click()
            expect(dlg).to_contain_text("Matches (2)", timeout=20000)
            # Uncheck the near-match so only 123-45-6789 is excised
            dlg.get_by_role("checkbox", name="Page 1 · *******6799 (pattern:ssn)").uncheck()
            dlg.get_by_role("button", name="Save redacted copy…").click()
            expect(dlg).to_contain_text("Redacted copy saved", timeout=120000)
            expect(dlg).to_contain_text("One match was blacked out.")
            expect(dlg).to_contain_text("The search can miss a number,")
            if os.environ.get("WPT_LOOK_SHOT"):
                dlg.screenshot(path=os.environ["WPT_LOOK_SHOT"].replace(".png", "-report.png"))
            # Looking over the pages is offered, never required.
            dlg.get_by_role("button", name="Look over the pages").click()
            expect(dlg.get_by_role("img", name="Page 1 of the redacted copy")).to_be_visible(timeout=20000)
            shown = dlg.get_by_role("img", name="Page 1 of the redacted copy")
            for _ in range(100):
                if shown.evaluate("canvas => canvas.width") > 400:
                    break
                page.wait_for_timeout(200)
            else:
                raise AssertionError("The page of the saved copy was not drawn.")
            if os.environ.get("WPT_LOOK_SHOT"):
                page.wait_for_timeout(500)
                dlg.screenshot(path=os.environ["WPT_LOOK_SHOT"])
            dlg.get_by_role("button", name="Back to the report").click()
            dlg.get_by_role("button", name="Re-check saved copy").click()
            expect(dlg).to_contain_text("Matches found when the saved copy was searched again: 1", timeout=60000)
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            results["workflows"]["DP-01_redaction"] = verify_redacted_file(redact_out, "123-45-6789", "123-45-6799")

            # 4. Comment Status & XFDF (DP-01)
            open_tool_by_keyboard(page, ".comment-exchange-trigger")
            dlg = page.get_by_role("dialog", name="Comment Status and XFDF Exchange")
            expect(dlg).to_be_visible(timeout=20000)
            expect(dlg).to_contain_text("Existing Comments (1)", timeout=20000)
            check_ax_dialog("CommentExchangeWorkspace")
            dlg.get_by_role("button", name="Cancel").click()
            expect(dlg).to_be_hidden(timeout=10000)
            assert_focus_restored_to_tools_trigger(page)

            open_tool_by_keyboard(page, ".comment-exchange-trigger")
            expect(dlg).to_contain_text("Existing Comments (1)", timeout=20000)
            dlg.get_by_role("button", name="Save status reply copy…").click()
            expect(dlg).to_contain_text("Review Status Reply Saved", timeout=30000)
            reload_button = dlg.get_by_role("button", name="Reload statuses")
            reloaded = dlg.get_by_role("region", name="Reloaded statuses")
            reload_button.click()
            expect(reloaded).to_contain_text("Accepted", timeout=20000)

            dlg.get_by_role("button", name="Export XFDF…").click()
            expect(dlg).to_contain_text("XFDF Export Saved", timeout=20000)
            expect(reloaded).to_contain_text("Accepted")
            dlg.get_by_role("button", name="Import XFDF…").click()
            expect(page.locator("footer.statusbar")).to_contain_text("XFDF import cancelled.")
            expect(reloaded).to_contain_text("Accepted")
            dlg.get_by_role("button", name="Import XFDF…").click()
            expect(dlg.get_by_role("alert")).to_contain_text("Choose a separate output file")
            expect(reloaded).to_contain_text("Accepted")
            reload_button.click()
            expect(reload_button).to_be_enabled(timeout=20000)
            expect(dlg.get_by_role("alert")).to_be_hidden()
            expect(reloaded).to_contain_text("Accepted")

            dlg.get_by_role("button", name="Import XFDF…").click()
            expect(dlg).to_contain_text("XFDF Import Saved", timeout=20000)
            expect(reloaded).to_be_hidden()
            reload_button.click()
            expect(reloaded.get_by_text("None", exact=True)).to_be_visible(timeout=20000)

            dlg.get_by_label("Review status", exact=True).select_option("Rejected")
            dlg.get_by_role("button", name="Save status reply copy…").click()
            expect(dlg.get_by_role("status", name="Status reply saved")).to_contain_text(
                "Rejected", timeout=30000
            )
            expect(reloaded).to_be_hidden()
            reload_button.click()
            expect(reloaded).to_contain_text("Rejected", timeout=20000)
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            results["workflows"]["DP-01_comments"] = {
                **verify_status_pdf(status_out),
                "xfdfExists": xfdf_out.exists(),
                "xfdfBytes": xfdf_out.stat().st_size,
                "xfdfImportExists": xfdf_import_out.exists(),
            }

            # 5. Digital Signatures (DP-01)
            open_tool_by_keyboard(page, ".pdf-signatures-trigger")
            dlg = page.get_by_role("dialog", name="Digital Signatures")
            expect(dlg).to_be_visible(timeout=20000)
            expect(dlg).to_contain_text("no digital signatures", timeout=20000)
            check_ax_dialog("SignatureWorkspace")
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            assert_focus_restored_to_tools_trigger(page)

            open_tool_by_keyboard(page, ".pdf-signatures-trigger")
            expect(dlg).to_contain_text("no digital signatures", timeout=20000)
            dlg.get_by_role("button", name="Choose .p12 / .pfx certificate…").click()
            expect(dlg).to_contain_text("dp01_signer.p12", timeout=10000)
            dlg.get_by_label("Certificate password").fill(cert_pw)
            dlg.get_by_role("button", name="Sign separate copy…").click()
            expect(dlg).to_contain_text("Integrity: VALID", timeout=30000)
            expect(dlg).to_contain_text("Trust:")
            expect(dlg).to_contain_text("Issuer:")
            expect(dlg).to_contain_text("DP01 Synthetic CA")
            dlg.get_by_role("button", name="Re-validate saved copy").click()
            expect(dlg).to_contain_text("Integrity: VALID", timeout=20000)
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            results["workflows"]["DP-01_signatures"] = verify_signed_pdf(signed_out)

            # 6. Accessible Tagged Binder Export via SendOutPreflight (DP-03)
            page.keyboard.press("ControlOrMeta+e")
            dlg = page.get_by_role("dialog", name="Send-out readiness")
            expect(dlg).to_be_visible(timeout=20000)
            cb = dlg.get_by_label("Include accessible PDF/UA structure tags", exact=False)
            cb.check()
            expect(dlg).to_contain_text("Conformance pending independent veraPDF ua1 validation")
            check_ax_dialog("SendOutPreflight")
            if dlg.get_by_role("button", name="Continue to save").is_visible():
                dlg.get_by_role("button", name="Continue to save").click()
            else:
                dlg.get_by_role("button", name="Send anyway…").click()
                dlg.get_by_role("button", name="Send anyway — choose file").click()
            expect(page.locator("footer.statusbar")).to_contain_text("PDF/UA tags written", timeout=30000)
            results["workflows"]["DP-03_accessible"] = verify_accessible_pdf(accessible_out)

            # Check original file unchanged across all 6 workflows
            src_hash_after = file_sha256(src_pdf)
            assert src_hash_after == src_hash_before, "Original source PDF hash changed!"
            results["originalHashPreserved"] = True
            results["originalSha256"] = src_hash_after

        # Verify stale-source refusal via real Electron UI in a second quick launch
        stale_out = work / "stale-out.pdf"
        with hidden_electron(
            APP_DIR,
            None,
            work / "userdata-stale",
            extra_env={
                "WPT_DEV_OPEN": str(stale_pdf),
                "WPT_DEV_DELIVERY_SAVE_SEQUENCE": json.dumps([str(stale_out)]),
            },
        ) as page2:
            page2.set_viewport_size({"width": 1280, "height": 800})
            page2.wait_for_function("() => document.querySelectorAll('.page-slot').length === 2", timeout=45000)
            open_tool_by_keyboard(page2, ".pdfa-export-trigger")
            dlg2 = page2.get_by_role("dialog", name="PDF/A-2b Export")
            expect(dlg2).to_contain_text("Source Preflight", timeout=20000)
            # Mutate the source PDF on disk after preview captured source_sha256
            stale_pdf.write_bytes(stale_pdf.read_bytes() + b"\n% stale mutation\n")
            dlg2.get_by_role("button", name="Save PDF/A-2b copy…").click()
            expect(dlg2).to_contain_text("SOURCE_CHANGED", timeout=20000)
            assert not stale_out.exists(), "Stale-source export unexpectedly wrote output!"
            results["staleSourceRefused"] = True

    after_tmp = list_print_tmpdirs()
    leaked = sorted(after_tmp - before_tmp)
    assert not leaked, f"Leaked print temp directories: {leaked}"
    results["leakedPrintTempDirs"] = 0
    results["ok"] = True

    out_text = json.dumps(results, indent=2)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(out_text + "\n", encoding="utf-8")
    print(out_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
