"""Tests for SIG-01 signature validation and SIG-02 ephemeral incremental signing."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.pdf_signatures import (
    PdfSignatureRefusal,
    sign_pdf_copy,
    validate_pdf_signatures,
)


def _make_base_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Synthetic Workpaper Deliverable — Net Total $45,000.00")
    c.save()


def _pdfsig_required() -> bool:
    # The Windows build of Poppler has no pdfsig, so Linux and macOS CI do the independent check.
    in_ci = os.environ.get("CI", "").lower() in ("1", "true") and sys.platform != "win32"
    return in_ci or os.environ.get("WPT_REQUIRE_PDFSIG", "").lower() in ("1", "true")


def _run_pdfsig_required(pdf_path: Path) -> str | None:
    """Run Poppler pdfsig -nocert; fail instead of skipping in Linux or macOS CI, or when WPT_REQUIRE_PDFSIG=1."""
    pdfsig = shutil.which("pdfsig")
    if not pdfsig:
        if _pdfsig_required():
            raise AssertionError(
                "pdfsig is required (CI=true or WPT_REQUIRE_PDFSIG=1) but was not found on PATH."
            )
        return None
    proc = subprocess.run([pdfsig, "-nocert", str(pdf_path)], capture_output=True, text=True, check=False)
    return proc.stdout + proc.stderr


def test_single_and_dual_sequential_signatures_and_poppler_pdfsig(tmp_path: Path):
    base = tmp_path / "base.pdf"
    sig1_pdf = tmp_path / "signed_1.pdf"
    sig2_pdf = tmp_path / "signed_2.pdf"
    _make_base_pdf(base)
    base_bytes = base.read_bytes()

    # Signature 1 (certifying with /DocMDP /P 2: form fill & additional signatures allowed)
    r1 = sign_pdf_copy({
        "path": str(base),
        "output_path": str(sig1_pdf),
        "signer_name": "Preparer Synthetic Cert",
        "reason": "Initial workpaper certification",
        "field_name": "PreparerSig",
        "docmdp_p": 2,
    })
    assert base.read_bytes() == base_bytes
    assert r1["ephemeralSyntheticIdentity"] is True
    v1 = validate_pdf_signatures({"path": str(sig1_pdf)})
    assert v1["signatureCount"] == 1
    assert v1["allIntegritiesValid"] is True
    assert v1["signatures"][0]["integrityValid"] is True
    assert v1["signatures"][0]["coversWholeDocument"] is True
    assert v1["signatures"][0]["changeStatus"] == "no_changes"
    # Integrity != Trust! Self-signed ephemeral cert MUST be reported untrusted without explicit anchor
    assert v1["signatures"][0]["trustStatus"] == "untrusted_self_signed"
    assert v1["signatures"][0]["docMdpP"] == 2

    # With explicit caller test anchor, trust reports trusted_by_caller_anchor
    v1_anchored = validate_pdf_signatures({"path": str(sig1_pdf), "trust_anchor_pem": r1["ephemeralCertPem"]})
    assert v1_anchored["signatures"][0]["trustStatus"] == "trusted_by_caller_anchor"

    # Signature 2 (incremental countersignature preserving Signature 1 bytes verbatim!)
    sig1_bytes = sig1_pdf.read_bytes()
    r2 = sign_pdf_copy({
        "path": str(sig1_pdf),
        "output_path": str(sig2_pdf),
        "signer_name": "Reviewer Synthetic Cert",
        "reason": "Final review approval",
        "field_name": "ReviewerSig",
    })
    assert sig2_pdf.read_bytes().startswith(sig1_bytes)
    assert r2["validation"]["signatureCount"] == 2

    v2 = validate_pdf_signatures({"path": str(sig2_pdf)})
    assert v2["signatureCount"] == 2
    assert v2["allIntegritiesValid"] is True
    assert v2["signatures"][0]["integrityValid"] is True
    assert v2["signatures"][0]["changeStatus"] == "permitted_incremental_update"
    assert v2["signatures"][1]["integrityValid"] is True
    assert v2["signatures"][1]["changeStatus"] == "no_changes"
    assert v2["signatures"][1]["trustStatus"] == "untrusted_self_signed"

    # Independent Poppler pdfsig cross-check
    out = _run_pdfsig_required(sig2_pdf)
    if out is not None:
        assert "Signature #1:" in out
        assert "Signature #2:" in out
        assert out.count("Signature is Valid.") == 2, out


def test_tampering_docmdp_p1_cancellation_and_agent_refusal(tmp_path: Path):
    base = tmp_path / "base.pdf"
    _make_base_pdf(base)

    # Cancellation creates no file
    cancel = sign_pdf_copy({
        "path": str(base), "output_path": str(tmp_path / "canceled.pdf"), "cancelled": True,
    })
    assert cancel["cancelled"] is True
    assert not (tmp_path / "canceled.pdf").exists()

    # Agent impersonation refusal
    with pytest.raises(PdfSignatureRefusal, match="IMPERSONATION_REFUSED"):
        sign_pdf_copy({
            "path": str(base), "output_path": str(tmp_path / "agent.pdf"),
            "signer_name": "Human CPA", "actor_kind": "agent",
        })

    # /DocMDP /P 1 forbids second signature!
    locked = tmp_path / "locked_p1.pdf"
    sign_pdf_copy({
        "path": str(base), "output_path": str(locked),
        "signer_name": "Certifier P1", "docmdp_p": 1,
    })
    with pytest.raises(PdfSignatureRefusal, match="FORBIDDEN_BY_DOCMDP"):
        sign_pdf_copy({
            "path": str(locked), "output_path": str(tmp_path / "second.pdf"),
            "signer_name": "Unauthorized Countersigner",
        })

    # 1-byte tamper inside covered /Reason breaks integrity cleanly while keeping PDF readable
    tampered = tmp_path / "tampered.pdf"
    raw = bytearray(locked.read_bytes())
    target_idx = raw.find(b"Approved synthetic")
    assert target_idx > 0
    raw[target_idx] = ord("X")
    tampered.write_bytes(bytes(raw))

    vt = validate_pdf_signatures({"path": str(tampered)})
    assert vt["allIntegritiesValid"] is False
    assert vt["signatures"][0]["integrityValid"] is False
    assert vt["signatures"][0]["changeStatus"] == "tampered_bytes"
    assert vt["signatures"][0]["trustStatus"] == "not_evaluated_invalid_integrity"

    with pytest.raises(PdfSignatureRefusal, match="TAMPERED_SOURCE"):
        sign_pdf_copy({
            "path": str(tampered), "output_path": str(tmp_path / "after_tamper.pdf"),
            "signer_name": "Later Signer",
        })


def test_cms_selects_signer_cert_by_sid_when_intermediate_first_and_no_signed_attrs():
    """LPDF-DP-10: Select signer cert by SignerInfo sid (not certs[0]) and support absent signedAttrs."""
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs7
    from cryptography.x509.oid import NameOID
    from workpaper_engine.pdf_signatures import _der_children_with_tlv, _der_read_tlv, _verify_cms_detached

    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Intermediate CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Leaf Signer")])
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )

    payload = b"Synthetic detached PDF byte range payload"
    cms_der = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(payload)
        .add_signer(leaf_cert, leaf_key, hashes.SHA256())
        .add_certificate(ca_cert)
        .sign(
            serialization.Encoding.DER,
            [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary],
        )
    )

    # Ensure the intermediate CA certificate is listed FIRST in the CMS certificates [0] container
    certs_before = pkcs7.load_der_pkcs7_certificates(cms_der)
    assert len(certs_before) == 2
    if certs_before[0].serial_number != ca_cert.serial_number:
        _, cs, ce, _ = _der_read_tlv(cms_der, 0)
        top = _der_children_with_tlv(cms_der, cs, ce)
        _, sd_cs, sd_ce, _ = _der_read_tlv(cms_der, top[1][2])
        sd_items = _der_children_with_tlv(cms_der, sd_cs, sd_ce)
        cert_node = next(item for item in sd_items if item[0] == 0xA0)
        c_children = _der_children_with_tlv(cms_der, cert_node[2], cert_node[3])
        c0 = cms_der[c_children[0][1]:c_children[0][3]]
        c1 = cms_der[c_children[1][1]:c_children[1][3]]
        cms_der = cms_der[:cert_node[2]] + c1 + c0 + cms_der[cert_node[3]:]
        assert pkcs7.load_der_pkcs7_certificates(cms_der)[0].serial_number == ca_cert.serial_number

    res = _verify_cms_detached(cms_der, payload)
    assert res["integrityValid"] is True
    assert res["certificate"]["serialNumber"] == hex(leaf_cert.serial_number)

    # Also verify detached CMS signature with NO signedAttrs (PKCS7Options.NoAttributes)
    cms_no_attrs = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(payload)
        .add_signer(leaf_cert, leaf_key, hashes.SHA256())
        .add_certificate(ca_cert)
        .sign(
            serialization.Encoding.DER,
            [
                pkcs7.PKCS7Options.DetachedSignature,
                pkcs7.PKCS7Options.Binary,
                pkcs7.PKCS7Options.NoAttributes,
            ],
        )
    )
    res_no_attrs = _verify_cms_detached(cms_no_attrs, payload)
    assert res_no_attrs["integrityValid"] is True
    assert res_no_attrs["certificate"]["serialNumber"] == hex(leaf_cert.serial_number)

    res_tampered = _verify_cms_detached(cms_no_attrs, b"Tampered detached PDF byte range payload")
    assert res_tampered["integrityValid"] is False


def test_cryptography_declared_in_requirements():
    """LPDF-DP-14: cryptography imported by pdf_signatures.py must be declared in engine/requirements.txt."""
    req_path = Path(__file__).resolve().parents[1] / "requirements.txt"
    lines = [
        ln.split("#", 1)[0].strip().lower()
        for ln in req_path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(ln.startswith("cryptography") for ln in lines), "cryptography missing from engine/requirements.txt"


# ---------------------------------------------------------------- Part C: real .p12/.pfx signing (SG-1..SG-9)

def _build_synthetic_ca():
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Test CA"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LedgerPDF Synthetic CA"),
    ])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return ca_key, ca_cert


def _issue_ee_p12(
    path: Path,
    ca_key,
    ca_cert,
    *,
    cn: str = "Synthetic Preparer",
    password: str | None = "Test-Pass-123!",
    key_type: str = "rsa",
    days_before: int = 1,
    days_after: int = 90,
    is_ca: bool = False,
    digital_signature: bool = True,
    content_commitment: bool = True,
    eku_oids: list | None = None,
    include_key: bool = True,
) -> Path:
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    now = datetime.now(timezone.utc)
    if key_type == "ec":
        key = ec.generate_private_key(ec.SECP256R1())
    else:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=days_before))
        .not_valid_after(now + timedelta(days=days_after))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=digital_signature,
                content_commitment=content_commitment,
                key_encipherment=not digital_signature and not is_ca,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=is_ca,
                crl_sign=is_ca,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    )
    if eku_oids is not None:
        builder = builder.add_extension(x509.ExtendedKeyUsage(eku_oids), critical=False)
    cert = builder.sign(ca_key, hashes.SHA256())

    enc = (
        serialization.BestAvailableEncryption(password.encode("utf-8"))
        if password
        else serialization.NoEncryption()
    )
    data = pkcs12.serialize_key_and_certificates(
        name=b"synthetic",
        key=key if include_key else None,
        cert=cert,
        cas=[ca_cert],
        encryption_algorithm=enc,
    )
    path.write_bytes(data)
    return path


def test_real_p12_rsa_and_ecdsa_dual_signatures_and_pdfsig(tmp_path: Path):
    """SG-1, SG-4, SG-8: Real CA-issued .p12/.pfx (RSA + ECDSA) sequential signing & pdfsig check."""
    ca_key, ca_cert = _build_synthetic_ca()
    p12_rsa = _issue_ee_p12(tmp_path / "preparer.p12", ca_key, ca_cert, cn="Preparer RSA", password="Pw-RSA-1!", key_type="rsa")
    p12_ec = _issue_ee_p12(tmp_path / "reviewer.pfx", ca_key, ca_cert, cn="Reviewer ECDSA", password="Pw-EC-2!", key_type="ec")

    base = tmp_path / "base.pdf"
    s1 = tmp_path / "signed_rsa.pdf"
    s2 = tmp_path / "signed_dual.pdf"
    _make_base_pdf(base)
    base_bytes = base.read_bytes()

    r1 = sign_pdf_copy({
        "path": str(base),
        "output_path": str(s1),
        "certificate_path": str(p12_rsa),
        "certificate_password": "Pw-RSA-1!",
        "reason": "First real cert signature",
        "field_name": "PreparerCertSig",
        "docmdp_p": 2,
    })
    assert base.read_bytes() == base_bytes
    assert r1["ephemeralSyntheticIdentity"] is False
    assert "ephemeralCertPem" not in r1
    assert "Synthetic Test CA" in r1["certificateIssuer"]
    assert "trust list" in r1["trustDisclosure"].lower()
    # SG-8: integrity valid != trusted
    sig0 = r1["validation"]["signatures"][0]
    assert sig0["integrityValid"] is True
    assert sig0["trustStatus"] == "untrusted_no_trust_store_configured"
    assert "Synthetic Test CA" in sig0["certificate"]["issuer"]

    s1_bytes = s1.read_bytes()
    r2 = sign_pdf_copy({
        "path": str(s1),
        "output_path": str(s2),
        "certificate_path": str(p12_ec),
        "certificate_password": "Pw-EC-2!",
        "reason": "Second ECDSA countersignature",
        "field_name": "ReviewerCertSig",
    })
    assert s2.read_bytes().startswith(s1_bytes)
    assert r2["validation"]["signatureCount"] == 2
    assert r2["validation"]["allIntegritiesValid"] is True
    assert r2["validation"]["signatures"][0]["changeStatus"] == "permitted_incremental_update"
    assert r2["validation"]["signatures"][1]["changeStatus"] == "no_changes"

    out = _run_pdfsig_required(s2)
    if out is not None:
        assert "Signature #1:" in out and "Signature #2:" in out, out
        assert out.count("Signature is Valid.") == 2, out


def test_p12_unsuitable_certificates_and_wrong_password_refusals(tmp_path: Path):
    """SG-5: Expired, not-yet-valid, wrong password, no private key, CA, KeyUsage, and EKU refusals."""
    from cryptography.x509.oid import ExtendedKeyUsageOID

    ca_key, ca_cert = _build_synthetic_ca()
    base = tmp_path / "base.pdf"
    _make_base_pdf(base)

    good = _issue_ee_p12(tmp_path / "good.p12", ca_key, ca_cert, password="RightPassword!")
    expired = _issue_ee_p12(tmp_path / "expired.p12", ca_key, ca_cert, days_before=30, days_after=-1)
    future = _issue_ee_p12(tmp_path / "future.p12", ca_key, ca_cert, days_before=-10, days_after=90)
    no_key = _issue_ee_p12(tmp_path / "nokey.p12", ca_key, ca_cert, include_key=False)
    ca_p12 = _issue_ee_p12(tmp_path / "ca.p12", ca_key, ca_cert, is_ca=True)
    bad_ku = _issue_ee_p12(tmp_path / "badku.p12", ca_key, ca_cert, digital_signature=False, content_commitment=False)
    bad_eku = _issue_ee_p12(tmp_path / "badeku.p12", ca_key, ca_cert, eku_oids=[ExtendedKeyUsageOID.SERVER_AUTH])

    cases = [
        (good, "WrongPassword-99!", "INVALID_PASSWORD_OR_PKCS12"),
        (expired, "Test-Pass-123!", "CERT_EXPIRED"),
        (future, "Test-Pass-123!", "CERT_NOT_YET_VALID"),
        (no_key, "Test-Pass-123!", "NO_PRIVATE_KEY"),
        (ca_p12, "Test-Pass-123!", "UNSUITABLE_CERT"),
        (bad_ku, "Test-Pass-123!", "UNSUITABLE_CERT"),
        (bad_eku, "Test-Pass-123!", "UNSUITABLE_CERT"),
    ]
    for idx, (cert_file, pw, expected_code) in enumerate(cases):
        out_pdf = tmp_path / f"should_not_exist_{idx}.pdf"
        with pytest.raises(PdfSignatureRefusal, match=expected_code) as exc_info:
            sign_pdf_copy({
                "path": str(base),
                "output_path": str(out_pdf),
                "certificate_path": str(cert_file),
                "certificate_password": pw,
                "reason": "Test refusal",
            })
        assert pw not in str(exc_info.value)
        assert not out_pdf.exists()


def test_secret_password_hygiene_and_agent_refusal_via_cli(tmp_path: Path):
    """SG-2 & SG-3: Sentinel password never appears in CLI stdout/stderr/errors or PDF bytes; agents cannot sign."""
    import json
    import sys

    sentinel = "S3cr3t-P@ss-Sentinel-991"
    ca_key, ca_cert = _build_synthetic_ca()
    p12 = _issue_ee_p12(tmp_path / "signer.p12", ca_key, ca_cert, password=sentinel)
    base = tmp_path / "base.pdf"
    _make_base_pdf(base)

    # 1. Wrong password via CLI subprocess
    bad_cmd = {
        "cmd": "sign_pdf_copy",
        "path": str(base),
        "output_path": str(tmp_path / "fail.pdf"),
        "certificate_path": str(p12),
        "certificate_password": f"{sentinel}-WRONG",
        "actor_kind": "human",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "workpaper_engine.cli"],
        input=json.dumps(bad_cmd),
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert proc.returncode == 1
    assert sentinel not in proc.stdout and sentinel not in proc.stderr
    assert "INVALID_PASSWORD_OR_PKCS12" in proc.stdout

    # 2. Agent refusal even with valid cert + password
    with pytest.raises(PdfSignatureRefusal, match="IMPERSONATION_REFUSED"):
        sign_pdf_copy({
            "path": str(base),
            "output_path": str(tmp_path / "agent_cert.pdf"),
            "certificate_path": str(p12),
            "certificate_password": sentinel,
            "actor_kind": "agent",
        })

    # 3. Successful signing never embeds password bytes
    ok_out = tmp_path / "ok_signed.pdf"
    sign_pdf_copy({
        "path": str(base),
        "output_path": str(ok_out),
        "certificate_path": str(p12),
        "certificate_password": sentinel,
        "reason": "Hygiene check",
    })
    assert sentinel.encode("utf-8") not in ok_out.read_bytes()


def test_unicode_reason_and_signer_name_roundtrip(tmp_path: Path):
    """SG-6 (SIG-TEXT-01): En dash, em dash, Chinese, parentheses, and backslash survive signing and validation."""
    ca_key, ca_cert = _build_synthetic_ca()
    p12 = _issue_ee_p12(tmp_path / "unicode.p12", ca_key, ca_cert, cn="审阅人 – Reviewer (CPA)")
    base = tmp_path / "base.pdf"
    signed = tmp_path / "unicode_signed.pdf"
    _make_base_pdf(base)

    tricky_name = "Alice – 张三 (CPA) \\ Lead"
    tricky_reason = "Final review – — 审阅批准 (draft) C:\\work\\test"
    sign_pdf_copy({
        "path": str(base),
        "output_path": str(signed),
        "certificate_path": str(p12),
        "certificate_password": "Test-Pass-123!",
        "signer_name": tricky_name,
        "reason": tricky_reason,
        "field_name": "UnicodeSig_1",
    })

    v = validate_pdf_signatures({"path": str(signed)})
    assert v["allIntegritiesValid"] is True
    s = v["signatures"][0]
    assert s["signerName"] == tricky_name
    assert s["reason"] == tricky_reason
    assert s["fieldName"] == "UnicodeSig_1"

    out = _run_pdfsig_required(signed)
    if out is not None:
        assert "Signature is Valid." in out, out


def test_duplicate_field_name_refused_with_no_output(tmp_path: Path):
    """SG-7 (SIG-FIELD-01): Reusing an existing signature field name refuses cleanly with no output."""
    ca_key, ca_cert = _build_synthetic_ca()
    p12 = _issue_ee_p12(tmp_path / "dup.p12", ca_key, ca_cert)
    base = tmp_path / "base.pdf"
    s1 = tmp_path / "s1.pdf"
    dup_out = tmp_path / "dup_out.pdf"
    _make_base_pdf(base)

    sign_pdf_copy({
        "path": str(base),
        "output_path": str(s1),
        "certificate_path": str(p12),
        "certificate_password": "Test-Pass-123!",
        "field_name": "ApprovalSig",
        "docmdp_p": 2,
    })
    with pytest.raises(PdfSignatureRefusal, match="DUPLICATE_FIELD_NAME"):
        sign_pdf_copy({
            "path": str(s1),
            "output_path": str(dup_out),
            "certificate_path": str(p12),
            "certificate_password": "Test-Pass-123!",
            "field_name": "ApprovalSig",
        })
    assert not dup_out.exists()


def test_checked_in_synthetic_signed_sample_valid():
    """SG-9: Verify checked-in synthetic sample has 2 valid signatures, distinct issuer, and Unicode reason."""
    sample = Path(__file__).resolve().parents[2] / "docs" / "delivery-prep" / "samples" / "synthetic-signed-sample.pdf"
    assert sample.is_file(), f"Missing sample: {sample}"
    v = validate_pdf_signatures({"path": str(sample)})
    assert v["signatureCount"] == 2
    assert v["allIntegritiesValid"] is True
    assert v["signatures"][0]["changeStatus"] == "permitted_incremental_update"
    assert v["signatures"][1]["changeStatus"] == "no_changes"
    assert v["signatures"][1]["reason"] == "Final review \u2013 \u5ba1\u9605\u6279\u51c6 (draft) C:\\work\\test"
    for s in v["signatures"]:
        assert s["trustStatus"] == "untrusted_no_trust_store_configured"
        assert "Synthetic Test CA" in s["certificate"]["issuer"]
    out = _run_pdfsig_required(sample)
    if out is not None:
        assert out.count("Signature is Valid.") == 2, out
