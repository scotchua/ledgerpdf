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
