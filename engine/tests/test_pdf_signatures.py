"""Tests for SIG-01 signature validation and SIG-02 ephemeral incremental signing."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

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
    if shutil.which("pdfsig"):
        proc = subprocess.run(["pdfsig", "-nocert", str(sig2_pdf)], capture_output=True, text=True)
        out = proc.stdout + proc.stderr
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
