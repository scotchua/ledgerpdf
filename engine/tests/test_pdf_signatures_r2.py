"""Round-2 regression tests for certificate signing (SIGN-1a, SIGN-2a, SIGN-2b)."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.pdf_signatures import (
    generate_ephemeral_identity,
    sign_pdf_copy,
    validate_pdf_signatures,
)


def _make_base_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Synthetic Signing R2 Workpaper — Total $12,345.67")
    c.save()


def _make_pdf_with_parent_sig_and_widget_child(path: Path) -> None:
    """Create a valid signed PDF where the parent field holds /V and /Kids holds a separate widget with no /V."""
    base = path.with_suffix(".unsigned.pdf")
    _make_base_pdf(base)
    raw = base.read_bytes()
    base.unlink(missing_ok=True)

    with pikepdf.open(BytesIO(raw), attempt_recovery=False) as pdf:
        tmp = BytesIO()
        pdf.save(tmp, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
        work = tmp.getvalue()

    key, cert = generate_ephemeral_identity("Parent Field Signer")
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
    widget_num = prev_size + 2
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

    page_text = re.sub(r">>\s*$", f" /Annots [{widget_num} 0 R] >>", page0_raw.decode("latin1").strip(), count=1)
    add_obj(page0_num, page0_gen, page_text.encode("latin1"))

    add_obj(acro_num, 0, f"<< /Fields [{parent_num} 0 R] /SigFlags 3 >>".encode("ascii"))
    # Parent holds /FT /Sig, /T, and /V; child widget holds /Parent and NO /V.
    add_obj(
        parent_num,
        0,
        f"<< /FT /Sig /T (ParentSigField) /V {sig_num} 0 R /Kids [{widget_num} 0 R] >>".encode("ascii"),
    )
    add_obj(
        widget_num,
        0,
        f"<< /Type /Annot /Subtype /Widget /Parent {parent_num} 0 R "
        f"/Rect [0 0 0 0] /F 132 /P {page0_num} {page0_gen} R >>".encode("ascii"),
    )

    placeholder_bytes = 16384
    br_placeholder = b"[0000000000 0000000000 0000000000 0000000000]"
    offsets[sig_num] = len(buf)
    buf.extend(f"{sig_num} 0 obj\n".encode("ascii"))
    buf.extend(
        b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
        b"/Name (Parent Field Signer) /Reason (Parent-held signature value) "
        b"/M (D:20261223000000Z) /ByteRange "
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
    to_sign = bytes(buf[b0:b0 + l0]) + bytes(buf[b1:b1 + l1])
    cms_der = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(to_sign)
        .add_signer(cert, key, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    )
    buf[lt_pos + 1:gt_pos] = cms_der.hex().encode("ascii").ljust(placeholder_bytes * 2, b"0")
    path.write_bytes(bytes(buf))


def _pdfsig_required(pdf_path: Path) -> str | None:
    import tests.test_pdf_signatures as base_tests

    return base_tests._run_pdfsig_required(pdf_path)


def test_sign1a_parent_sig_field_with_widget_child_detected_once_and_countersigned(tmp_path: Path):
    src = tmp_path / "parent_sig.pdf"
    out = tmp_path / "parent_sig_countersigned.pdf"
    _make_pdf_with_parent_sig_and_widget_child(src)
    src_bytes = src.read_bytes()

    v1 = validate_pdf_signatures({"path": str(src)})
    assert v1["signed"] is True
    assert v1["signatureCount"] == 1
    assert v1["unaccountedSignatureData"] is False
    assert v1["allIntegritiesValid"] is True
    assert v1["signatures"][0]["fieldName"] == "ParentSigField"

    r2 = sign_pdf_copy({
        "path": str(src),
        "output_path": str(out),
        "signer_name": "Countersigner",
        "reason": "Countersign parent-held sig",
        "field_name": "SecondSig",
    })
    assert out.read_bytes().startswith(src_bytes)
    assert r2["validation"]["signatureCount"] == 2
    assert r2["validation"]["unaccountedSignatureData"] is False
    assert r2["validation"]["allIntegritiesValid"] is True
    assert r2["validation"]["signatures"][0]["fieldName"] == "ParentSigField"

    src_out, sig_out = _pdfsig_required(src), _pdfsig_required(out)
    if src_out is not None and sig_out is not None:
        before = src_out.count("Signature is Valid.")
        # Older Poppler (22.02 on the Linux runner) reports a value held by the parent field as not signed.
        assert before == 1 or "signature form field is not signed" in src_out, src_out
        assert sig_out.count("Signature is Valid.") == before + 1, sig_out


def test_sign1a_unaccounted_signature_data_warns_in_validation_and_never_says_unsigned(tmp_path: Path):
    orphan_pdf = tmp_path / "orphan_sig.pdf"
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

    val = validate_pdf_signatures({"path": str(orphan_pdf)})
    assert val["unaccountedSignatureData"] is True
    warning = val.get("unaccountedSignatureWarning")
    assert isinstance(warning, str) and "account" in warning.lower()
    summary = val.get("summary", "")
    assert isinstance(summary, str) and "unaccounted" in summary.lower()
    assert "no digital signatures" not in summary.lower()
    assert "unaccounted" in val.get("note", "").lower()


def test_sign2a_decimal_values_in_page_catalog_and_acroform_preserved(tmp_path: Path):
    base = tmp_path / "base.pdf"
    _make_base_pdf(base)

    # Test page /UserUnit, catalog real, and AcroForm real both individually and together.
    cases = [
        ("page_user_unit", True, False, False),
        ("catalog_decimal", False, True, False),
        ("acroform_decimal", False, False, True),
        ("all_three", True, True, True),
    ]
    for label, add_page, add_cat, add_acro in cases:
        src = tmp_path / f"{label}.pdf"
        out = tmp_path / f"{label}_signed.pdf"
        with pikepdf.open(base) as pdf:
            if add_page:
                pdf.pages[0].obj[Name("/UserUnit")] = Decimal("1.5")
            if add_cat:
                pdf.Root[Name("/LedgerCatalogScale")] = Decimal("2.25")
            if add_acro:
                pdf.Root[Name("/AcroForm")] = pdf.make_indirect(Dictionary(
                    Fields=Array([]),
                    LedgerFormRatio=Decimal("0.75"),
                ))
            pdf.save(src, object_stream_mode=pikepdf.ObjectStreamMode.disable)

        sign_pdf_copy({
            "path": str(src),
            "output_path": str(out),
            "signer_name": "Decimal Signer",
            "reason": f"Preserve decimals ({label})",
            "field_name": f"DecSig_{label}",
        })

        with pikepdf.open(out, attempt_recovery=False) as pdf:
            assert list(pdf.get_warnings()) == []
            assert pdf.check_pdf_syntax() == []
            if add_page:
                assert pdf.pages[0].obj[Name("/UserUnit")] == Decimal("1.5")
            if add_cat:
                assert pdf.Root[Name("/LedgerCatalogScale")] == Decimal("2.25")
            if add_acro:
                assert pdf.Root[Name("/AcroForm")][Name("/LedgerFormRatio")] == Decimal("0.75")

        sig_out = _pdfsig_required(out)
        if sig_out is not None:
            assert "Signature is Valid." in sig_out, sig_out


def test_a_document_id_with_bytes_outside_ascii_can_be_signed(tmp_path: Path):
    # A mostly readable ID is written as text, with its other bytes as they are, not as hex.
    file_id = b"ReadableFileId\xeb!"
    src = tmp_path / "id.pdf"
    out = tmp_path / "id_signed.pdf"
    _make_base_pdf(tmp_path / "base.pdf")
    with pikepdf.open(tmp_path / "base.pdf") as pdf:
        pdf.trailer[Name("/ID")] = Array([String(file_id), String(file_id)])
        pdf.save(src, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    with pikepdf.open(src) as pdf:
        assert bytes(pdf.trailer[Name("/ID")][0]) == file_id
        assert b"\xeb" in pdf.trailer[Name("/ID")].unparse(resolved=False)

    sign_pdf_copy({
        "path": str(src),
        "output_path": str(out),
        "signer_name": "Id Signer",
        "reason": "Keep the document ID",
        "field_name": "IdSig",
    })

    with pikepdf.open(out, attempt_recovery=False) as pdf:
        assert list(pdf.get_warnings()) == []
        # The first half stays for the life of the file. The second changes with each save.
        assert bytes(pdf.trailer[Name("/ID")][0]) == file_id
    sig_out = _pdfsig_required(out)
    if sig_out is not None:
        assert "Signature is Valid." in sig_out, sig_out


def test_sign2b_keys_with_spaces_delimiters_and_non_ascii_preserved_cleanly(tmp_path: Path):
    src = tmp_path / "special_keys.pdf"
    out = tmp_path / "special_keys_signed.pdf"
    _make_base_pdf(src)

    k_space = Name("/My Key")
    k_delim = Name("/Key(1)")
    k_page = Name("/Page Key")
    k_acro = Name("/Form Key/2")

    with pikepdf.open(src) as pdf:
        pdf.Root[k_space] = String("catalog space value")
        pdf.Root[k_delim] = String("catalog delim value")
        pdf.pages[0].obj[k_page] = String("page space value")
        pdf.Root[Name("/AcroForm")] = pdf.make_indirect(Dictionary({
            "/Fields": Array([]),
            "/Form Key/2": String("acro space value"),
        }))
        pdf.save(src.with_suffix(".in.pdf"), object_stream_mode=pikepdf.ObjectStreamMode.disable)
    src = src.with_suffix(".in.pdf")

    sign_pdf_copy({
        "path": str(src),
        "output_path": str(out),
        "signer_name": "Key Escape Signer",
        "reason": "Preserve escaped PDF names",
        "field_name": "EscapedKeySig",
    })

    with pikepdf.open(out, attempt_recovery=False) as pdf:
        assert list(pdf.get_warnings()) == []
        assert pdf.check_pdf_syntax() == []
        assert str(pdf.Root[k_space]) == "catalog space value"
        assert str(pdf.Root[k_delim]) == "catalog delim value"
        assert str(pdf.pages[0].obj[k_page]) == "page space value"
        assert str(pdf.Root[Name("/AcroForm")][k_acro]) == "acro space value"

    sig_out = _pdfsig_required(out)
    if sig_out is not None:
        assert "Dictionary key must be a name object" not in sig_out, sig_out
        assert "Signature is Valid." in sig_out, sig_out
