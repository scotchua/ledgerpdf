"""Round-1 regression tests for certificate signing (SIGN-1..SIGN-6)."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.pdf_signatures import (
    PdfSignatureRefusal,
    _append_incremental_signature,
    generate_ephemeral_identity,
    sign_pdf_copy,
    validate_pdf_signatures,
)


REPO_DIR = Path(__file__).resolve().parents[2]


def _make_base_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Synthetic Signing R1 Workpaper — Total $45,000.00")
    c.save()


def _make_pdf_with_nested_signature(path: Path) -> None:
    """Create a valid signed PDF whose signature field lives under a parent /Kids field."""
    base = path.with_suffix(".unsigned.pdf")
    _make_base_pdf(base)
    raw = base.read_bytes()
    base.unlink(missing_ok=True)

    with pikepdf.open(BytesIO(raw), attempt_recovery=False) as pdf:
        tmp = BytesIO()
        pdf.save(tmp, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        work = tmp.getvalue()

    key, cert = generate_ephemeral_identity("Nested Parent Signer")
    # Build an incremental update with ParentField -> Kids [InnerSigField]
    with pikepdf.open(BytesIO(work), attempt_recovery=False) as pdf:
        root_num, root_gen = pdf.Root.objgen
        page0_num, page0_gen = pdf.pages[0].obj.objgen
        prev_size = int(pdf.trailer.get("/Size", len(pdf.objects) + 1))
        root_raw = pdf.Root.unparse(resolved=True)
        page0_raw = pdf.pages[0].obj.unparse(resolved=True)

    m = list(re.finditer(rb"startxref\s+(\d+)\s+%%EOF", work))
    prev_xref = int(m[-1].group(1))
    acro_num = prev_size
    parent_num = prev_size + 1
    child_num = prev_size + 2
    sig_num = prev_size + 3
    new_size = prev_size + 4

    buf = bytearray(work)
    if not buf.endswith(b"\n"):
        buf.extend(b"\n")
    offsets: dict[int, int] = {}

    def add_obj(num: int, gen: int, body: bytes) -> None:
        offsets[num] = len(buf)
        buf.extend(f"{num} {gen} obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    root_text = re.sub(r">>\s*$", f" /AcroForm {acro_num} 0 R >>", root_raw.decode("latin1").strip(), count=1)
    add_obj(root_num, root_gen, root_text.encode("latin1"))

    page_text = re.sub(r">>\s*$", f" /Annots [{child_num} 0 R] >>", page0_raw.decode("latin1").strip(), count=1)
    add_obj(page0_num, page0_gen, page_text.encode("latin1"))

    add_obj(acro_num, 0, f"<< /Fields [{parent_num} 0 R] /SigFlags 3 >>".encode("ascii"))
    add_obj(parent_num, 0, f"<< /T (ApprovalGroup) /Kids [{child_num} 0 R] >>".encode("ascii"))
    add_obj(
        child_num,
        0,
        f"<< /Type /Annot /Subtype /Widget /FT /Sig /Parent {parent_num} 0 R "
        f"/T (InnerSig) /Rect [0 0 0 0] /F 132 /P {page0_num} {page0_gen} R /V {sig_num} 0 R >>".encode("ascii"),
    )

    placeholder_bytes = 16384
    br_placeholder = b"[0000000000 0000000000 0000000000 0000000000]"
    offsets[sig_num] = len(buf)
    buf.extend(f"{sig_num} 0 obj\n".encode("ascii"))
    buf.extend(
        b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
        b"/Name (Nested Parent Signer) /Reason (Initial nested signature) "
        b"/M (D:20261222000000Z) /ByteRange "
    )
    br_pos = len(buf)
    buf.extend(br_placeholder)
    buf.extend(b" /Contents <")
    lt_pos = len(buf) - 1
    buf.extend(b"0" * (placeholder_bytes * 2))
    gt_pos = len(buf)
    buf.extend(b"> >>\nendobj\n")

    xref_pos = len(buf)
    buf.extend(b"xref\n")
    for obj_num in sorted(offsets):
        gen = root_gen if obj_num == root_num else (page0_gen if obj_num == page0_num else 0)
        buf.extend(f"{obj_num} 1\n{offsets[obj_num]:010d} {gen:05d} n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {new_size} /Root {root_num} {root_gen} R /Prev {prev_xref} >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )

    b0, l0, b1 = 0, lt_pos, gt_pos + 1
    l1 = len(buf) - b1
    buf[br_pos:br_pos + len(br_placeholder)] = f"[{b0:010d} {l0:010d} {b1:010d} {l1:010d}]".encode("ascii")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.serialization import pkcs7

    to_sign = bytes(buf[b0:b0 + l0]) + bytes(buf[b1:b1 + l1])
    cms_der = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(to_sign)
        .add_signer(cert, key, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    )
    buf[lt_pos + 1:gt_pos] = cms_der.hex().encode("ascii").ljust(placeholder_bytes * 2, b"0")
    path.write_bytes(bytes(buf))


def _pdfsig_lines(pdf_path: Path) -> str | None:
    import tests.test_pdf_signatures as base_tests

    return base_tests._run_pdfsig_required(pdf_path)


def _build_ca_and_p12(path: Path, cn: str, password: str = "Pw-R1-123!") -> Path:
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(65537, 2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "R1 Synthetic CA")])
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
    ee_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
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
    path.write_bytes(
        pkcs12.serialize_key_and_certificates(
            b"r1",
            key,
            ee_cert,
            [ca_cert],
            serialization.BestAvailableEncryption(password.encode("utf-8")),
        )
    )
    return path


def test_sign1_nested_signature_under_parent_field_preserved_and_valid_in_pdfsig(tmp_path: Path):
    nested = tmp_path / "nested_signed.pdf"
    countersigned = tmp_path / "nested_countersigned.pdf"
    _make_pdf_with_nested_signature(nested)
    nested_bytes = nested.read_bytes()

    v1 = validate_pdf_signatures({"path": str(nested)})
    assert v1["signed"] is True
    assert v1["signatureCount"] == 1
    assert v1["allIntegritiesValid"] is True
    assert v1["signatures"][0]["fieldName"] == "ApprovalGroup.InnerSig"

    r2 = sign_pdf_copy({
        "path": str(nested),
        "output_path": str(countersigned),
        "signer_name": "Second Reviewer",
        "reason": "Countersign nested approval",
        "field_name": "OuterReviewSig",
    })
    assert countersigned.read_bytes().startswith(nested_bytes)
    assert r2["validation"]["signatureCount"] == 2
    assert r2["validation"]["allIntegritiesValid"] is True
    assert r2["validation"]["signatures"][0]["fieldName"] == "ApprovalGroup.InnerSig"
    assert r2["validation"]["signatures"][0]["integrityValid"] is True
    assert r2["validation"]["signatures"][1]["integrityValid"] is True

    out = _pdfsig_lines(countersigned)
    if out is not None:
        assert out.count("Signature is Valid.") == 2, out


def test_sign1_unaccounted_signature_data_is_refused(tmp_path: Path):
    orphan_pdf = tmp_path / "orphan_sig.pdf"
    out_pdf = tmp_path / "orphan_out.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        orphan = pdf.make_indirect(Dictionary(
            Type=Name("/Sig"),
            Filter=Name("/Adobe.PPKLite"),
            SubFilter=Name("/adbe.pkcs7.detached"),
            ByteRange=Array([0, 10, 20, 10]),
            Contents=String(b"\x30\x00"),
        ))
        pdf.Root["/LedgerTestOrphanSig"] = orphan
        pdf.save(orphan_pdf, object_stream_mode=pikepdf.ObjectStreamMode.disable)

    with pytest.raises(PdfSignatureRefusal, match="UNACCOUNTED_SIGNATURE_DATA"):
        sign_pdf_copy({
            "path": str(orphan_pdf),
            "output_path": str(out_pdf),
            "signer_name": "Should Refuse",
            "reason": "Orphan sig present",
        })
    assert not out_pdf.exists()


def test_sign2_inline_link_and_inline_note_survive_with_clean_syntax(tmp_path: Path):
    for kind in ("link", "note"):
        src = tmp_path / f"inline_{kind}.pdf"
        out = tmp_path / f"inline_{kind}_signed.pdf"
        _make_base_pdf(src)
        with pikepdf.open(src) as pdf:
            if kind == "link":
                annot = Dictionary(
                    Type=Name("/Annot"),
                    Subtype=Name("/Link"),
                    Rect=Array([72, 700, 220, 725]),
                    A=Dictionary(S=Name("/URI"), URI=String("https://example.com/workpaper")),
                )
            else:
                annot = Dictionary(
                    Type=Name("/Annot"),
                    Subtype=Name("/Text"),
                    Rect=Array([300, 700, 324, 724]),
                    Contents=String("Review inline note"),
                    T=String("Reviewer"),
                )
            pdf.pages[0].obj["/Annots"] = Array([annot])
            pdf.save(src.with_suffix(".annot.pdf"), object_stream_mode=pikepdf.ObjectStreamMode.disable)
        src = src.with_suffix(".annot.pdf")

        sign_pdf_copy({
            "path": str(src),
            "output_path": str(out),
            "signer_name": "Syntax Signer",
            "reason": f"Preserve inline {kind}",
            "field_name": f"Inline_{kind}_Sig",
        })

        with pikepdf.open(out, attempt_recovery=False) as pdf:
            warnings = list(pdf.get_warnings())
            assert warnings == [], f"Syntax warnings after signing inline {kind}: {warnings}"
            checks = pdf.check_pdf_syntax()
            assert checks == [], f"PDF syntax errors after signing inline {kind}: {checks}"
            assert "/MediaBox" in pdf.pages[0].obj
            annots = pdf.pages[0].obj.get("/Annots")
            assert isinstance(annots, Array) and len(annots) == 2
            subtypes = [str(a.get("/Subtype")) for a in annots]
            expected_subtype = "/Link" if kind == "link" else "/Text"
            assert expected_subtype in subtypes
            assert "/Widget" in subtypes

        out_sig = _pdfsig_lines(out)
        if out_sig is not None:
            assert "Signature is Valid." in out_sig, out_sig


def test_sign3_indirect_and_inline_acroform_settings_and_inline_fields_preserved_and_xfa_refused(tmp_path: Path):
    # 1. Indirect /AcroForm with /DA, /DR, /CO, /NeedAppearances and an inline field dict
    src_indirect = tmp_path / "acro_indirect.pdf"
    out_indirect = tmp_path / "acro_indirect_signed.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        inline_field = Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Tx"),
            T=String("InlineTextField"),
            V=String("42"),
            Rect=Array([72, 650, 200, 670]),
        )
        dr_dict = pdf.make_indirect(Dictionary(Font=Dictionary()))
        acro = pdf.make_indirect(Dictionary(
            Fields=Array([inline_field]),
            DA=String("/Helv 10 Tf 0 g"),
            DR=dr_dict,
            CO=Array([String("InlineTextField")]),
            NeedAppearances=True,
        ))
        pdf.Root["/AcroForm"] = acro
        page.obj["/Annots"] = Array([inline_field])
        pdf.save(src_indirect, object_stream_mode=pikepdf.ObjectStreamMode.disable)

    sign_pdf_copy({
        "path": str(src_indirect),
        "output_path": str(out_indirect),
        "signer_name": "Form Signer",
        "reason": "Keep form settings",
        "field_name": "FormSigIndirect",
    })
    with pikepdf.open(out_indirect, attempt_recovery=False) as pdf:
        assert list(pdf.get_warnings()) == []
        acro = pdf.Root["/AcroForm"]
        assert str(acro.get("/DA")) == "/Helv 10 Tf 0 g"
        assert "/DR" in acro
        assert "/CO" in acro and len(acro["/CO"]) == 1
        assert bool(acro.get("/NeedAppearances")) is True
        names = [str(f.get("/T")) for f in acro["/Fields"]]
        assert "InlineTextField" in names
        assert "FormSigIndirect" in names

    # 2. Inline /AcroForm inside Catalog must yield EXACTLY one /AcroForm key
    src_inline = tmp_path / "acro_inline.pdf"
    out_inline = tmp_path / "acro_inline_signed.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        inline_field = Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Tx"),
            T=String("CatalogInlineField"),
            V=String("100"),
            Rect=Array([72, 650, 200, 670]),
        )
        pdf.Root["/AcroForm"] = Dictionary(
            Fields=Array([inline_field]),
            DA=String("/Helv 12 Tf 0 g"),
            NeedAppearances=True,
        )
        pdf.save(src_inline, object_stream_mode=pikepdf.ObjectStreamMode.disable)

    sign_pdf_copy({
        "path": str(src_inline),
        "output_path": str(out_inline),
        "signer_name": "Inline Form Signer",
        "reason": "Single AcroForm key",
        "field_name": "FormSigInline",
    })
    raw_bytes = out_inline.read_bytes()
    with pikepdf.open(out_inline, attempt_recovery=False) as pdf:
        root_num, root_gen = pdf.Root.objgen
        # Extract the latest serialized Catalog body from raw bytes
        matches = list(re.finditer(rb"%d %d obj\s*(.*?)\s*endobj" % (root_num, root_gen), raw_bytes, re.S))
        assert matches
        latest_catalog = matches[-1].group(1)
        assert latest_catalog.count(b"/AcroForm") == 1, latest_catalog
        acro = pdf.Root["/AcroForm"]
        assert str(acro.get("/DA")) == "/Helv 12 Tf 0 g"
        assert bool(acro.get("/NeedAppearances")) is True
        names = [str(f.get("/T")) for f in acro["/Fields"]]
        assert "CatalogInlineField" in names
        assert "FormSigInline" in names

    # 3. /XFA form is refused explicitly (no silent drop)
    src_xfa = tmp_path / "acro_xfa.pdf"
    out_xfa = tmp_path / "acro_xfa_signed.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        xfa_stream = Stream(pdf, b"<xdp:xdp/>")
        pdf.Root["/AcroForm"] = pdf.make_indirect(Dictionary(Fields=Array([]), XFA=xfa_stream))
        pdf.save(src_xfa, object_stream_mode=pikepdf.ObjectStreamMode.disable)

    with pytest.raises(PdfSignatureRefusal, match="UNSUPPORTED_XFA"):
        sign_pdf_copy({
            "path": str(src_xfa),
            "output_path": str(out_xfa),
            "signer_name": "XFA Signer",
            "reason": "Should refuse XFA",
        })
    assert not out_xfa.exists()


def test_sign4_certificate_subject_is_signer_and_mismatched_typed_name_labeled_separately(tmp_path: Path):
    p12 = _build_ca_and_p12(tmp_path / "avery.p12", cn="Avery Real Certificate")
    src = tmp_path / "base.pdf"
    out = tmp_path / "mismatch_signed.pdf"
    _make_base_pdf(src)

    res = sign_pdf_copy({
        "path": str(src),
        "output_path": str(out),
        "certificate_path": str(p12),
        "certificate_password": "Pw-R1-123!",
        "signer_name": "Someone Else, CPA",
        "reason": "Mismatch check",
        "field_name": "MismatchSig",
    })
    assert res["signerCommonName"] == "Avery Real Certificate"
    sig = res["validation"]["signatures"][0]
    assert sig["certificate"]["commonName"] == "Avery Real Certificate"
    assert sig["typedName"] == "Someone Else, CPA"
    assert sig["typedNameMatchesCertificate"] is False


def test_sign5_docmdp_on_already_signed_pdf_is_refused(tmp_path: Path):
    src = tmp_path / "base.pdf"
    s1 = tmp_path / "signed_1.pdf"
    _make_base_pdf(src)
    sign_pdf_copy({
        "path": str(src),
        "output_path": str(s1),
        "signer_name": "First Signer",
        "field_name": "Sig1",
        "docmdp_p": 2,
    })

    for level in (1, 2):
        out = tmp_path / f"signed_docmdp_{level}.pdf"
        with pytest.raises(PdfSignatureRefusal, match="DOCMDP_REQUIRES_UNSIGNED"):
            sign_pdf_copy({
                "path": str(s1),
                "output_path": str(out),
                "signer_name": "Second Signer",
                "field_name": f"Sig2_{level}",
                "docmdp_p": level,
            })
        assert not out.exists()


def test_sign6_missing_pdfsig_fails_in_ci_mode(monkeypatch: pytest.MonkeyPatch):
    import workpaper_engine.pdf_signatures as mod
    import tests.test_pdf_signatures as base_tests

    monkeypatch.setenv("WPT_REQUIRE_PDFSIG", "1")
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    assert hasattr(base_tests, "_run_pdfsig_required"), "Missing _run_pdfsig_required helper in test_pdf_signatures.py"
    with pytest.raises(AssertionError, match="pdfsig"):
        base_tests._run_pdfsig_required(REPO_DIR / "docs" / "delivery-prep" / "samples" / "synthetic-signed-sample.pdf")

    pkg = json.loads((REPO_DIR / "app" / "package.json").read_text(encoding="utf-8"))
    assert "verify:certificate-signing-ipc" in pkg["scripts"]
    assert "verify:certificate-signing-desktop" in pkg["scripts"]

    linux_yml = (REPO_DIR / ".github" / "workflows" / "linux.yml").read_text(encoding="utf-8")
    macos_yml = (REPO_DIR / ".github" / "workflows" / "macos.yml").read_text(encoding="utf-8")
    for name, text in (("linux.yml", linux_yml), ("macos.yml", macos_yml)):
        assert "verify:certificate-signing-ipc" in text, f"{name} missing verify:certificate-signing-ipc"
        assert "verify:certificate-signing-desktop" in text, f"{name} missing verify:certificate-signing-desktop"
        assert "test_pdf_signatures_r1.py" in text, f"{name} missing test_pdf_signatures_r1.py"
        assert "WPT_REQUIRE_PDFSIG" in text, f"{name} missing WPT_REQUIRE_PDFSIG"
    _ = mod
