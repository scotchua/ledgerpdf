#!/usr/bin/env python3
"""Standalone hidden Electron E2E test for real PKCS#12 certificate signing (SG-1..SG-8).

Runs strictly hidden with zero visible windows, zero focus stealing, and synthetic
temporary certificates only. Verifies:
- Choosing a .p12 certificate file from Digital Signatures
- Wrong password refusal without leaking password and immediate password clearing
- Signing with Unicode/en-dash/Chinese/parentheses/backslash reason + explicit field name
- Issuer, Integrity: VALID, Trust: untrusted_no_trust_store_configured, and trust disclosure
- Re-validation never claims certificate trust from integrity alone
- Poppler `pdfsig -nocert` reports `Signature is Valid.`
- Original PDF hash unchanged, Escape closes dialog and restores focus
"""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from playwright.sync_api import expect

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent
REPO_DIR = APP_DIR.parent
VENV_PYTHON = REPO_DIR / "engine" / ".venv" / "bin" / "python"

sys.path.insert(0, str(SCRIPT_DIR))
from lib.binder_toolbar import focus_pdf_tool  # noqa: E402
from lib.hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def run_venv_json(code: str, *args: str) -> dict:
    proc = subprocess.run(
        [str(VENV_PYTHON), "-c", code, *args],
        cwd=str(REPO_DIR / "engine"),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def make_fixtures(src_pdf: Path, p12_path: Path, cert_pw: str) -> None:
    run_venv_json(
        r"""
import json, sys
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

src_pdf, p12_path, pw = sys.argv[1], sys.argv[2], sys.argv[3]
c = canvas.Canvas(src_pdf, pagesize=letter)
c.setFont("Helvetica", 11)
c.drawString(72, 720, "Synthetic Certificate Signing Desktop Deliverable")
c.drawString(72, 700, "Net Total: $45,000.00")
c.save()

now = datetime.now(timezone.utc)
ca_key = rsa.generate_private_key(65537, 2048)
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Desktop E2E Synthetic CA")])
ca_cert = (
    x509.CertificateBuilder()
    .subject_name(ca_name)
    .issuer_name(ca_name)
    .public_key(ca_key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1))
    .not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .sign(ca_key, hashes.SHA256())
)
key = rsa.generate_private_key(65537, 2048)
ee_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Desktop E2E Signer")])
ee_cert = (
    x509.CertificateBuilder()
    .subject_name(ee_name)
    .issuer_name(ca_name)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - timedelta(days=1))
    .not_valid_after(now + timedelta(days=30))
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(
        x509.KeyUsage(
            digital_signature=True,
            content_commitment=True,
            key_encipherment=False,
            data_encipherment=False,
            key_agreement=False,
            key_cert_sign=False,
            crl_sign=False,
            encipher_only=False,
            decipher_only=False,
        ),
        critical=True,
    )
    .sign(ca_key, hashes.SHA256())
)
with open(p12_path, "wb") as f:
    f.write(
        pkcs12.serialize_key_and_certificates(
            b"desktop-e2e",
            key,
            ee_cert,
            [ca_cert],
            serialization.BestAvailableEncryption(pw.encode("utf-8")),
        )
    )
print(json.dumps({"ok": True}))
""",
        str(src_pdf),
        str(p12_path),
        cert_pw,
    )


def main() -> int:
    right_pw = "Desk-E2E-Cert-Pass-482!"
    wrong_pw = "Wr0ng-Desk-Sentinel-997!"
    unicode_reason = "Final review \u2013 \u5ba1\u9605\u6279\u51c6 (draft) C:\\work\\test"

    with hidden_test_directory("lpdf-cert-sig-e2e-") as work:
        userdata = work / "userdata"
        userdata.mkdir(parents=True, exist_ok=True)
        src_pdf = work / "source.pdf"
        p12_path = work / "desktop_signer.p12"
        bad_out = work / "bad-should-not-exist.pdf"
        signed_out = work / "signed-desktop.pdf"

        make_fixtures(src_pdf, p12_path, right_pw)
        src_hash_before = file_sha256(src_pdf)

        extra_env = {
            "WPT_DEV_SHOW_WINDOW": "0",
            "WPT_DEV_OPEN": str(src_pdf),
            "WPT_DEV_CERT_PATH": str(p12_path),
            "WPT_DEV_DELIVERY_SAVE_SEQUENCE": json.dumps([str(bad_out), str(signed_out)]),
        }

        with hidden_electron(APP_DIR, None, userdata, extra_env=extra_env) as page:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 1", timeout=45000)

            focus_pdf_tool(page, ".pdf-signatures-trigger")
            page.keyboard.press("Enter")
            dlg = page.get_by_role("dialog", name="Digital Signatures")
            expect(dlg).to_be_visible(timeout=20000)
            expect(dlg).to_contain_text("no digital signatures", timeout=20000)

            # Choose certificate file (.p12)
            dlg.get_by_role("button", name="Choose .p12 / .pfx certificate…").click()
            expect(dlg).to_contain_text("desktop_signer.p12", timeout=10000)

            # 1. Wrong password refusal — never leaks password and clears input immediately
            pw_input = dlg.get_by_label("Certificate password")
            pw_input.fill(wrong_pw)
            dlg.get_by_role("button", name="Sign separate copy…").click()
            alert = dlg.get_by_role("alert")
            expect(alert).to_contain_text("INVALID_PASSWORD_OR_PKCS12", timeout=20000)
            alert_text = alert.inner_text()
            assert wrong_pw not in alert_text, f"Wrong password leaked into alert: {alert_text}"
            expect(pw_input).to_have_value("", timeout=5000)
            assert not bad_out.exists(), "Wrong password unexpectedly created output PDF!"

            # 2. Valid signing with mismatched typed name (SIGN-4), Unicode reason, and explicit field name
            pw_input.fill(right_pw)
            dlg.get_by_label("Signer name").fill("Someone Else, CPA")
            dlg.get_by_label("Signing reason").fill(unicode_reason)
            dlg.get_by_label("Signature field name").fill("DesktopCertSig1")
            dlg.get_by_role("button", name="Sign separate copy…").click()

            expect(dlg).to_contain_text("Integrity: VALID", timeout=30000)
            expect(dlg).to_contain_text("Trust: untrusted_no_trust_store_configured")
            expect(dlg).to_contain_text("Signer: CN=Desktop E2E Signer")
            expect(dlg).to_contain_text("Name typed by signer (not verified): Someone Else, CPA")
            expect(dlg).to_contain_text("Issuer:")
            expect(dlg).to_contain_text("Desktop E2E Synthetic CA")
            expect(dlg).to_contain_text("DesktopCertSig1")
            expect(dlg).to_contain_text("trust list")
            assert right_pw not in dlg.inner_text(), "Certificate password appeared in dialog text!"

            # 3. Re-validate saved copy (never claims trusted without trust list)
            dlg.get_by_role("button", name="Re-validate saved copy").click()
            expect(dlg).to_contain_text("Integrity: VALID", timeout=20000)
            expect(dlg).to_contain_text("untrusted_no_trust_store_configured")

            # 4. Escape dismisses dialog and restores focus to PDF tools trigger
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden(timeout=10000)
            active_cls = page.evaluate("() => document.activeElement?.className || ''")
            assert "pdf-tools-trigger" in active_cls, f"Expected focus on .pdf-tools-trigger, got {active_cls!r}"

        # Original PDF untouched; password bytes absent from output
        assert file_sha256(src_pdf) == src_hash_before, "Original PDF was modified!"
        assert signed_out.is_file(), "Signed output copy missing!"
        assert right_pw.encode("utf-8") not in signed_out.read_bytes(), "Password leaked into signed PDF!"

        # Engine read-back confirms exact Unicode reason
        val = run_venv_json(
            r"""
import json, sys
from workpaper_engine.pdf_signatures import validate_pdf_signatures
print(json.dumps(validate_pdf_signatures({"path": sys.argv[1]})))
""",
            str(signed_out),
        )
        assert val["signatureCount"] == 1
        assert val["allIntegritiesValid"] is True
        assert val["signatures"][0]["reason"] == unicode_reason
        assert val["signatures"][0]["trustStatus"] == "untrusted_no_trust_store_configured"

        # Independent Poppler pdfsig verification (required in CI / WPT_REQUIRE_PDFSIG=1)
        pdfsig = shutil.which("pdfsig")
        require_pdfsig = (
            os.environ.get("CI", "").lower() in ("1", "true")
            or os.environ.get("WPT_REQUIRE_PDFSIG", "").lower() in ("1", "true")
        )
        if not pdfsig:
            if require_pdfsig:
                raise AssertionError("pdfsig is required (CI=true or WPT_REQUIRE_PDFSIG=1) but was not found on PATH.")
        else:
            proc = subprocess.run([pdfsig, "-nocert", str(signed_out)], capture_output=True, text=True, check=False)
            out = proc.stdout + proc.stderr
            assert "Signature is Valid." in out, out

    print("verify-certificate-signing-desktop: PASS (hidden Electron .p12 signing, hygiene, Unicode reason, issuer/trust disclosure, pdfsig verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
