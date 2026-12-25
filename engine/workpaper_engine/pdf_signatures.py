"""Digital signature validation (SIG-01) and ephemeral synthetic incremental signing (SIG-02).

Design invariants:
- SIG-01 is strictly read-only and reports signer DN, serial, fingerprint, CMS
  `signingTime`, PDF `/M`, covered `ByteRange`, revision index, post-signature
  change classification (`/DocMDP` `/P`), cryptographic `integrityValid`, and
  `trustStatus` SEPARATELY (document integrity != certificate trust!).
- Never touches personal certificates, macOS Keychain, or OS trust stores.
- SIG-02 creates true PDF incremental updates preserving exact prior bytes so
  earlier valid signatures stay valid (supports sequential dual signatures!).
- Uses `adbe.pkcs7.detached` (SHA-256, RSA-2048) via `cryptography` (Apache-2.0 /
  BSD-3-Clause).
- Refuses signing over `/DocMDP /P 1` (no changes permitted), tampered sources,
  overwrite attempts, stale digests, and agent impersonation of a human signer.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256, sha384, sha512
from io import BytesIO
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12, pkcs7
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID, ObjectIdentifier
import pikepdf
from pikepdf import Array, Dictionary, Name

from .comment_status_copy import has_signed_field
from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import read_pdf_snapshot

MAX_FIELD_DEPTH = 64
MAX_FIELD_NODES = 10_000
MAX_SCAN_OBJECTS = 50_000

SIG_PLACEHOLDER_BYTES = 16384  # 32,768 hex chars — accommodates RSA-4096 + multi-cert chain + CMS attrs
MAX_PKCS12_BYTES = 4 * 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
EOF_RE = re.compile(rb"%%EOF\s*")
TRUST_DISCLOSURE_TEXT = (
    "Document integrity was checked cryptographically. "
    "Whether this certificate is trusted depends on the recipient reader's own trust list."
)
_ALLOWED_EKU_OIDS = frozenset({
    ExtendedKeyUsageOID.EMAIL_PROTECTION,
    ExtendedKeyUsageOID.CODE_SIGNING,
    ObjectIdentifier("1.3.6.1.5.5.7.3.36"),      # id-kp-documentSigning (RFC 9336)
    ObjectIdentifier("1.2.840.113583.1.1.5"),    # Adobe Authentic Documents Trust
    ObjectIdentifier("1.3.6.1.4.1.311.10.3.12"), # Microsoft Document Signing
})


class PdfSignatureRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"SIG_{code}: {message}")


# ---------------------------------------------------------------- minimal ASN.1 DER reader

def _der_read_tlv(data: bytes, offset: int) -> tuple[int, int, int, int]:
    """Return (tag, content_start, content_end, next_offset)."""
    tag = data[offset]
    pos = offset + 1
    length = data[pos]
    pos += 1
    if length & 0x80:
        num = length & 0x7F
        length = int.from_bytes(data[pos:pos + num], "big")
        pos += num
    end = pos + length
    return tag, pos, end, end


def _der_children(data: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    items: list[tuple[int, int, int]] = []
    pos = start
    while pos < end:
        tag, cs, ce, nxt = _der_read_tlv(data, pos)
        items.append((tag, cs, ce))
        pos = nxt
    return items


def _der_children_with_tlv(data: bytes, start: int, end: int) -> list[tuple[int, int, int, int]]:
    """Return list of (tag, tlv_start, content_start, content_end)."""
    items: list[tuple[int, int, int, int]] = []
    pos = start
    while pos < end:
        tag, cs, ce, nxt = _der_read_tlv(data, pos)
        items.append((tag, pos, cs, ce))
        pos = nxt
    return items


def _select_signer_cert(
    certs: list[x509.Certificate],
    der: bytes,
    sid_node: tuple[int, int, int, int],
) -> x509.Certificate | None:
    """Match SignerInfo.sid (IssuerAndSerialNumber or SubjectKeyIdentifier) to a certificate."""
    sid_tag, _, sid_cs, sid_ce = sid_node
    if sid_tag == 0x30:
        # IssuerAndSerialNumber ::= SEQUENCE { issuer Name, serialNumber CertificateSerialNumber }
        ias = _der_children_with_tlv(der, sid_cs, sid_ce)
        if len(ias) < 2 or ias[1][0] != 0x02:
            return None
        sid_issuer_der = der[ias[0][1]:ias[0][3]]
        sid_serial = int.from_bytes(der[ias[1][2]:ias[1][3]], "big", signed=True)
        for cert in certs:
            if cert.serial_number == sid_serial and cert.issuer.public_bytes() == sid_issuer_der:
                return cert
        return None
    if sid_tag == 0x80:
        # subjectKeyIdentifier [0] SubjectKeyIdentifier (IMPLICIT OCTET STRING)
        sid_ski = der[sid_cs:sid_ce]
        for cert in certs:
            try:
                ext = cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
                if ext.value.digest == sid_ski:
                    return cert
            except x509.ExtensionNotFound:
                continue
        return None
    return None


def _der_oid_to_str(raw: bytes) -> str:
    if not raw:
        return ""
    first = raw[0]
    parts = [first // 40, first % 40]
    val = 0
    for b in raw[1:]:
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            parts.append(val)
            val = 0
    return ".".join(str(p) for p in parts)


OID_SHA256 = "2.16.840.1.101.3.4.2.1"
OID_SHA384 = "2.16.840.1.101.3.4.2.2"
OID_SHA512 = "2.16.840.1.101.3.4.2.3"
OID_SHA1 = "1.3.14.3.2.26"
OID_MESSAGE_DIGEST = "1.2.840.113549.1.9.4"
OID_SIGNING_TIME = "1.2.840.113549.1.9.5"


def _parse_asn1_time(tag: int, raw: bytes) -> str | None:
    s = raw.decode("ascii", errors="ignore")
    try:
        if tag == 0x17:  # UTCTime YYMMDDHHMMSSZ
            dt = datetime.strptime(s, "%y%m%d%H%M%SZ").replace(tzinfo=timezone.utc)
        elif tag == 0x18:  # GeneralizedTime YYYYMMDDHHMMSSZ
            dt = datetime.strptime(s, "%Y%m%d%H%M%SZ").replace(tzinfo=timezone.utc)
        else:
            return None
        return dt.isoformat().replace("+00:00", "Z")
    except ValueError:
        return None


def _verify_cms_detached(der: bytes, signed_bytes: bytes) -> dict[str, Any]:
    """Verify detached PKCS#7 / CMS SignedData digest + signature + extract signingTime."""
    # Trim trailing zero padding typical of PDF /Contents placeholders
    tag, cs, ce, _ = _der_read_tlv(der, 0)
    if tag != 0x30:
        return {"integrityValid": False, "error": "Invalid CMS outer SEQUENCE."}
    der = der[:ce]

    certs = pkcs7.load_der_pkcs7_certificates(der)
    top = _der_children(der, cs, ce)
    if len(top) < 2 or top[1][0] != 0xA0:
        return {"integrityValid": False, "error": "CMS missing SignedData content."}
    sd_tag, sd_cs, sd_ce, _ = _der_read_tlv(der, top[1][1])
    if sd_tag != 0x30:
        return {"integrityValid": False, "error": "CMS SignedData malformed."}
    sd_items = _der_children(der, sd_cs, sd_ce)
    # SignerInfos is the last SET (0x31) in SignedData
    signer_infos_node = sd_items[-1]
    if signer_infos_node[0] != 0x31:
        return {"integrityValid": False, "error": "CMS missing SignerInfos."}
    si_list = _der_children(der, signer_infos_node[1], signer_infos_node[2])
    if not si_list:
        return {"integrityValid": False, "error": "CMS has no SignerInfo entries."}
    si_tag, si_cs, si_ce = si_list[0]
    si_children_tlv = _der_children_with_tlv(der, si_cs, si_ce)
    si_children = [(t, c_s, c_e) for t, _, c_s, c_e in si_children_tlv]
    if len(si_children) < 5:
        return {"integrityValid": False, "error": "CMS SignerInfo truncated."}
    sid_node = si_children_tlv[1]
    # version (0), sid (1), digestAlgorithm (2), [signedAttrs A0] (3), signatureAlgorithm, signature
    idx = 2
    alg_items = _der_children(der, si_children[idx][1], si_children[idx][2])
    digest_oid = _der_oid_to_str(der[alg_items[0][1]:alg_items[0][2]])
    idx += 1

    signed_attrs_raw: bytes | None = None
    msg_digest: bytes | None = None
    signing_time: str | None = None
    if idx < len(si_children) and si_children[idx][0] == 0xA0:
        attr_node = si_children[idx]
        # Per RFC 5652 §5.4, signature verifies over tag 0x31 (SET OF) encoding of signedAttrs
        signed_attrs_raw = b"\x31" + _encode_der_length(attr_node[2] - attr_node[1]) + der[attr_node[1]:attr_node[2]]
        for atag, acs, ace in _der_children(der, attr_node[1], attr_node[2]):
            if atag != 0x30:
                continue
            aparts = _der_children(der, acs, ace)
            if len(aparts) < 2:
                continue
            aoid = _der_oid_to_str(der[aparts[0][1]:aparts[0][2]])
            vals = _der_children(der, aparts[1][1], aparts[1][2])
            if not vals:
                continue
            if aoid == OID_MESSAGE_DIGEST and vals[0][0] == 0x04:
                msg_digest = der[vals[0][1]:vals[0][2]]
            elif aoid == OID_SIGNING_TIME:
                signing_time = _parse_asn1_time(vals[0][0], der[vals[0][1]:vals[0][2]])
        idx += 1

    # Skip signatureAlgorithm, grab signature OCTET STRING
    sig_alg_idx = idx
    sig_idx = idx + 1
    if sig_idx >= len(si_children):
        return {"integrityValid": False, "error": "CMS missing signature value."}
    sig_bytes = der[si_children[sig_idx][1]:si_children[sig_idx][2]]
    _ = sig_alg_idx

    if digest_oid == OID_SHA256:
        computed = sha256(signed_bytes).digest()
        hash_alg = hashes.SHA256()
        digest_name = "SHA-256"
    elif digest_oid == OID_SHA384:
        computed = sha384(signed_bytes).digest()
        hash_alg = hashes.SHA384()
        digest_name = "SHA-384"
    elif digest_oid == OID_SHA512:
        computed = sha512(signed_bytes).digest()
        hash_alg = hashes.SHA512()
        digest_name = "SHA-512"
    elif digest_oid == OID_SHA1:
        hash_alg = hashes.SHA1()  # type: ignore[assignment]
        import hashlib
        computed = hashlib.sha1(signed_bytes).digest()
        digest_name = "SHA-1 (weak)"
    else:
        return {"integrityValid": False, "error": f"Unsupported CMS digest OID {digest_oid}."}

    signer_cert = _select_signer_cert(certs, der, sid_node)
    sig_ok = False
    if signed_attrs_raw is not None:
        digest_ok = (msg_digest == computed) if msg_digest is not None else False
        if signer_cert is not None and digest_ok:
            pub = signer_cert.public_key()
            try:
                if isinstance(pub, rsa.RSAPublicKey):
                    pub.verify(sig_bytes, signed_attrs_raw, padding.PKCS1v15(), hash_alg)
                    sig_ok = True
                elif isinstance(pub, ec.EllipticCurvePublicKey):
                    pub.verify(sig_bytes, signed_attrs_raw, ec.ECDSA(hash_alg))
                    sig_ok = True
            except Exception:
                sig_ok = False
    else:
        # When signedAttrs are absent, verify the signature directly over the document bytes
        if signer_cert is not None:
            pub = signer_cert.public_key()
            try:
                if isinstance(pub, rsa.RSAPublicKey):
                    pub.verify(sig_bytes, signed_bytes, padding.PKCS1v15(), hash_alg)
                    sig_ok = True
                elif isinstance(pub, ec.EllipticCurvePublicKey):
                    pub.verify(sig_bytes, signed_bytes, ec.ECDSA(hash_alg))
                    sig_ok = True
            except Exception:
                sig_ok = False
        digest_ok = sig_ok

    cert_info = None
    if signer_cert is not None:
        self_signed = signer_cert.subject == signer_cert.issuer
        cn_attrs = signer_cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        cert_common_name = str(cn_attrs[0].value) if cn_attrs else None
        cert_info = {
            "subject": signer_cert.subject.rfc4514_string(),
            "commonName": cert_common_name,
            "issuer": signer_cert.issuer.rfc4514_string(),
            "serialNumber": hex(signer_cert.serial_number),
            "sha256Fingerprint": signer_cert.fingerprint(hashes.SHA256()).hex(),
            "notBefore": signer_cert.not_valid_before_utc.isoformat().replace("+00:00", "Z"),
            "notAfter": signer_cert.not_valid_after_utc.isoformat().replace("+00:00", "Z"),
            "selfSigned": self_signed,
        }
    return {
        "integrityValid": bool(digest_ok and sig_ok),
        "digestAlgorithm": digest_name,
        "digestMatches": digest_ok,
        "signatureMatches": sig_ok,
        "cmsSigningTime": signing_time,
        "certificate": cert_info,
        "certObject": signer_cert,
    }


def _encode_der_length(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _find_tag_offset(data: bytes, content_start: int) -> int:
    for back in range(2, 6):
        off = content_start - back
        if off >= 0 and data[off] == 0xA0:
            return off
    return max(0, content_start - 2)


def _docmdp_permission(sig_dict: Dictionary) -> int | None:
    refs = sig_dict.get("/Reference")
    if not isinstance(refs, Array):
        return None
    for ref in refs:
        if not isinstance(ref, Dictionary):
            continue
        if ref.get("/TransformMethod") == Name("/DocMDP"):
            tp = ref.get("/TransformParams")
            if isinstance(tp, Dictionary) and "/P" in tp:
                try:
                    return int(tp["/P"])
                except (TypeError, ValueError):
                    return None
    return None


def _count_revisions(data: bytes) -> list[int]:
    return [m.end() for m in EOF_RE.finditer(data)]


def _collect_signed_fields(pdf: pikepdf.Pdf) -> list[tuple[str, Dictionary]]:
    """Collect signed fields at any nesting depth with inherited /FT and qualified names (SIGN-1)."""
    results: list[tuple[str, Dictionary]] = []
    visited_nodes: set[tuple[int, int]] = set()
    seen_field_objgens: set[tuple[int, int]] = set()
    seen_sig_objgens: set[tuple[int, int]] = set()
    node_count = 0

    def _record(qualified_name: str, field: Dictionary, sig_val: Dictionary) -> None:
        fg = field.objgen
        vg = sig_val.objgen
        if fg != (0, 0) and fg in seen_field_objgens:
            return
        if vg != (0, 0) and vg in seen_sig_objgens:
            return
        if fg != (0, 0):
            seen_field_objgens.add(fg)
        if vg != (0, 0):
            seen_sig_objgens.add(vg)
        results.append((qualified_name, field))

    def _walk(node: Any, prefix: str, inherited_ft: Any, depth: int) -> None:
        nonlocal node_count
        if depth > MAX_FIELD_DEPTH:
            raise PdfSignatureRefusal("UNACCOUNTED_SIGNATURE_DATA", "Form field nesting exceeds safe inspection depth.")
        if not isinstance(node, Dictionary):
            return
        node_count += 1
        if node_count > MAX_FIELD_NODES:
            raise PdfSignatureRefusal("UNACCOUNTED_SIGNATURE_DATA", "Form field count exceeds safe inspection limit.")
        og = node.objgen
        if og != (0, 0):
            if og in visited_nodes:
                return
            visited_nodes.add(og)

        ft = node.get("/FT", inherited_ft)
        leaf = str(node["/T"]) if "/T" in node else ""
        full = f"{prefix}.{leaf}" if (prefix and leaf) else (leaf or prefix)
        # SIGN-1a: Record a parent field that holds /V itself before inspecting /Kids.
        val = node.get("/V")
        if ft == Name("/Sig") and isinstance(val, Dictionary):
            _record(full, node, val)
        kids = node.get("/Kids")
        if isinstance(kids, Array) and len(kids) > 0:
            for k in kids:
                _walk(k, full, ft, depth + 1)

    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, Dictionary) and isinstance(acro.get("/Fields"), Array):
        for f in acro["/Fields"]:
            _walk(f, "", None, 0)

    # Also check page annotations for signed widgets not reachable from /AcroForm /Fields
    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if not isinstance(annots, Array):
            continue
        for annot in annots:
            if not isinstance(annot, Dictionary):
                continue
            if annot.get("/Subtype") != Name("/Widget"):
                continue
            parts: list[str] = []
            ft = annot.get("/FT")
            found_field: Dictionary | None = None
            found_val: Dictionary | None = None
            cur: Any = annot
            chain_seen: set[tuple[int, int]] = set()
            depth = 0
            while isinstance(cur, Dictionary) and depth <= MAX_FIELD_DEPTH:
                cog = cur.objgen
                if cog != (0, 0):
                    if cog in chain_seen:
                        break
                    chain_seen.add(cog)
                if "/T" in cur:
                    parts.append(str(cur["/T"]))
                if ft is None and "/FT" in cur:
                    ft = cur.get("/FT")
                if found_val is None and isinstance(cur.get("/V"), Dictionary):
                    found_field = cur
                    found_val = cur.get("/V")
                cur = cur.get("/Parent")
                depth += 1
            if ft == Name("/Sig") and found_field is not None and found_val is not None:
                qname = ".".join(reversed(parts)) if parts else ""
                _record(qname, found_field, found_val)

    return results


def _has_unaccounted_signature_data(
    pdf: pikepdf.Pdf,
    raw_data: bytes,
    sig_entries: list[tuple[str, Dictionary]],
) -> bool:
    """Return True if the PDF contains signature structures not accounted for by sig_entries (SIGN-1)."""
    accounted_sig_objgens = {
        field["/V"].objgen
        for _, field in sig_entries
        if isinstance(field.get("/V"), Dictionary) and field["/V"].objgen != (0, 0)
    }
    accounted_field_objgens = {
        field.objgen for _, field in sig_entries if field.objgen != (0, 0)
    }

    # Check /Root /Perms entries
    perms = pdf.Root.get("/Perms")
    if perms is not None:
        if not isinstance(perms, Dictionary):
            return True
        for pkey in ("/DocMDP", "/UR", "/UR3"):
            pval = perms.get(pkey)
            if pval is not None:
                if not isinstance(pval, Dictionary) or pval.objgen not in accounted_sig_objgens:
                    return True

    # Bounded object scan for orphan /Sig dicts or /ByteRange+/Contents dicts or uncollected signed fields
    scanned = 0
    for obj in pdf.objects:
        scanned += 1
        if scanned > MAX_SCAN_OBJECTS:
            return True
        if not isinstance(obj, Dictionary):
            continue
        og = obj.objgen
        if og != (0, 0) and (og in accounted_sig_objgens or og in accounted_field_objgens):
            continue
        if obj.get("/Type") == Name("/Sig"):
            return True
        if "/ByteRange" in obj and "/Contents" in obj:
            return True
        if obj.get("/FT") == Name("/Sig") and isinstance(obj.get("/V"), Dictionary):
            return True

    if not sig_entries:
        if has_signed_field(pdf):
            return True
        if rb"/ByteRange" in raw_data:
            return True
    return False


def _serialize_dict_with_overrides(
    src: Dictionary | None,
    overrides: dict[str, bytes | None],
) -> bytes:
    """Serialize a PDF dictionary using pikepdf's QPDF writer, applying raw-byte overrides (SIGN-2a/2b)."""
    copy_d = Dictionary()
    if src is not None:
        for key in src.keys():
            if str(key) in overrides:
                continue
            copy_d[key] = src[key]
    raw = copy_d.unparse(resolved=False).rstrip()
    assert raw.endswith(b">>")
    extra = [
        Name(kstr).unparse(resolved=False) + b" " + val_bytes
        for kstr, val_bytes in overrides.items()
        if val_bytes is not None
    ]
    if not extra:
        return raw
    inner = raw[:-2].rstrip()
    sep = b"" if inner.endswith(b"<<") else b" "
    return inner + sep + b" ".join(extra) + b" >>"


def _serialize_array_items(items: list[Any], extra_raw: list[bytes] | None = None) -> bytes:
    """Serialize a PDF array using pikepdf's QPDF writer while preserving indirect refs (SIGN-2a/2b)."""
    raw = Array(items).unparse(resolved=False).rstrip()
    assert raw.endswith(b"]")
    if not extra_raw:
        return raw
    inner = raw[:-1].rstrip()
    sep = b"" if inner.endswith(b"[") else b" "
    return inner + sep + b" ".join(extra_raw) + b"]"


def validate_pdf_signatures(command: dict[str, Any]) -> dict[str, Any]:
    """SIG-01: Read-only signature validation separating integrity from certificate trust."""
    path = command.get("path")
    anchor_pem = command.get("trust_anchor_pem")  # Optional explicit synthetic anchor PEM for tests only
    if not isinstance(path, str) or not path:
        raise PdfSignatureRefusal("INVALID_PATH", "Provide a source PDF path.")
    try:
        data, digest = read_pdf_snapshot(path, operation="Validate PDF signatures")
    except (OSError, ValueError):
        raise PdfSignatureRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
    expected = command.get("expected_sha256")
    if expected is not None and expected != digest:
        raise PdfSignatureRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before validating signatures.")

    anchor_cert = None
    if isinstance(anchor_pem, str) and anchor_pem.strip():
        anchor_cert = x509.load_pem_x509_certificate(anchor_pem.encode("utf-8"))

    revisions = _count_revisions(data)
    sigs_out: list[dict[str, Any]] = []
    highest_docmdp_p: int | None = None

    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        sig_entries = _collect_signed_fields(pdf)
        unaccounted_sig_data = _has_unaccounted_signature_data(pdf, data, sig_entries)

        # Sort signatures by ByteRange end so revision order is deterministic
        def _sort_key(entry: tuple[str, Dictionary]) -> int:
            br = entry[1]["/V"].get("/ByteRange")
            if isinstance(br, Array) and len(br) == 4:
                return int(br[2]) + int(br[3])
            return 0

        sig_entries.sort(key=_sort_key)

        for idx, (qualified_name, field) in enumerate(sig_entries):
            v = field["/V"]
            br_arr = v.get("/ByteRange")
            contents_obj = v.get("/Contents")
            field_name = qualified_name or f"Signature{idx + 1}"
            pdf_m = str(v.get("/M", ""))
            subfilter = str(v.get("/SubFilter", ""))
            docmdp_p = _docmdp_permission(v)
            if docmdp_p is not None:
                highest_docmdp_p = docmdp_p if highest_docmdp_p is None else min(highest_docmdp_p, docmdp_p)

            if not isinstance(br_arr, Array) or len(br_arr) != 4 or contents_obj is None:
                sigs_out.append({
                    "fieldName": field_name,
                    "subFilter": subfilter,
                    "integrityValid": False,
                    "trustStatus": "unknown",
                    "changeStatus": "tampered_bytes",
                    "error": "Missing or malformed /ByteRange or /Contents.",
                })
                continue

            b0, l0, b1, l1 = (int(br_arr[i]) for i in range(4))
            if b0 < 0 or l0 < 0 or b1 < b0 + l0 or b1 + l1 > len(data):
                sigs_out.append({
                    "fieldName": field_name,
                    "subFilter": subfilter,
                    "byteRange": [b0, l0, b1, l1],
                    "integrityValid": False,
                    "trustStatus": "unknown",
                    "changeStatus": "tampered_bytes",
                    "error": "ByteRange extends outside file boundaries.",
                })
                continue

            signed_bytes = data[b0:b0 + l0] + data[b1:b1 + l1]
            cms_der = bytes(contents_obj)
            covered_end = b1 + l1
            covers_whole = (b0 == 0 and covered_end == len(data))

            cms = _verify_cms_detached(cms_der, signed_bytes)
            integrity_valid = cms.get("integrityValid", False)

            # Separate trust status from integrity!
            cert_obj = cms.pop("certObject", None)
            if not integrity_valid:
                trust_status = "not_evaluated_invalid_integrity"
            elif anchor_cert is not None and cert_obj is not None:
                try:
                    pub = anchor_cert.public_key()
                    if isinstance(pub, rsa.RSAPublicKey):
                        pub.verify(cert_obj.signature, cert_obj.tbs_certificate_bytes, padding.PKCS1v15(), cert_obj.signature_hash_algorithm)
                        trust_status = "trusted_by_caller_anchor"
                    elif isinstance(pub, ec.EllipticCurvePublicKey):
                        pub.verify(cert_obj.signature, cert_obj.tbs_certificate_bytes, ec.ECDSA(cert_obj.signature_hash_algorithm))
                        trust_status = "trusted_by_caller_anchor"
                    else:
                        trust_status = "untrusted_no_matching_anchor"
                except Exception:
                    trust_status = "untrusted_no_matching_anchor"
            elif cms.get("certificate", {}) and cms["certificate"].get("selfSigned"):
                trust_status = "untrusted_self_signed"
            else:
                trust_status = "untrusted_no_trust_store_configured"

            # Classify changes after this signature's covered revision
            if not integrity_valid:
                change_status = "tampered_bytes"
            elif covers_whole:
                change_status = "no_changes"
            elif docmdp_p == 1:
                change_status = "forbidden_modification"
            elif idx < len(sig_entries) - 1:
                change_status = "permitted_incremental_update"
            else:
                change_status = "unverified_trailing_changes"

            rev_idx = next((ri + 1 for ri, end in enumerate(revisions) if abs(end - covered_end) <= 4), None)
            typed_name = str(v["/Name"]) if "/Name" in v else None
            cert_info = cms.get("certificate")
            cert_cn = cert_info.get("commonName") if isinstance(cert_info, dict) else None
            cert_subj = cert_info.get("subject") if isinstance(cert_info, dict) else None
            if typed_name is None or not typed_name.strip():
                typed_matches = True
            else:
                norm_typed = typed_name.strip().casefold()
                candidates = [c.strip().casefold() for c in (cert_cn, cert_subj) if isinstance(c, str) and c.strip()]
                typed_matches = norm_typed in candidates if candidates else False
            sig_reason = str(v["/Reason"]) if "/Reason" in v else None
            sigs_out.append({
                "fieldName": field_name,
                "signerName": typed_name,
                "typedName": typed_name,
                "typedNameMatchesCertificate": typed_matches,
                "reason": sig_reason,
                "subFilter": subfilter.lstrip("/"),
                "pdfSigningTime": pdf_m,
                "cmsSigningTime": cms.get("cmsSigningTime"),
                "digestAlgorithm": cms.get("digestAlgorithm"),
                "byteRange": [b0, l0, b1, l1],
                "coveredBytes": l0 + l1,
                "totalBytes": len(data),
                "coversWholeDocument": covers_whole,
                "revisionIndex": rev_idx,
                "docMdpP": docmdp_p,
                "integrityValid": integrity_valid,
                "digestMatches": cms.get("digestMatches", False),
                "signatureMatches": cms.get("signatureMatches", False),
                "trustStatus": trust_status,
                "trustDisclosure": TRUST_DISCLOSURE_TEXT,
                "changeStatus": change_status,
                "certificate": cms.get("certificate"),
            })

    unaccounted_warning = (
        "This PDF contains unaccounted signature data that LedgerPDF could not safely verify. "
        "Do not treat this document as unsigned; signing is refused."
        if unaccounted_sig_data
        else None
    )
    if unaccounted_sig_data:
        summary = "Unaccounted signature data detected. This document is not treated as unsigned, and signing is refused."
    elif len(sigs_out) > 0:
        summary = f"{len(sigs_out)} digital signature(s) found."
    else:
        summary = "No digital signatures found."
    base_note = (
        "Document integrity and certificate trust are reported separately. "
        "Certificate trust depends on the recipient reader's own trust list; "
        "LedgerPDF never claims a certificate is trusted when only integrity was checked."
    )
    return {
        "source_sha256": digest,
        "signed": len(sigs_out) > 0,
        "signatureCount": len(sigs_out),
        "unaccountedSignatureData": unaccounted_sig_data,
        "unaccountedSignatureWarning": unaccounted_warning,
        "summary": summary,
        "revisionCount": len(revisions),
        "highestDocMdpP": highest_docmdp_p,
        "allIntegritiesValid": all(s["integrityValid"] for s in sigs_out) if sigs_out else True,
        "signatures": sigs_out,
        "note": f"{unaccounted_warning} {base_note}" if unaccounted_warning else base_note,
    }


# ---------------------------------------------------------------- SIG-02 Ephemeral synthetic signing

def generate_ephemeral_identity(common_name: str = "LedgerPDF Synthetic Signer") -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    """Generate an in-memory ephemeral self-signed RSA-2048 X.509 test identity."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LedgerPDF Synthetic Test Identity"),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=True, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _find_prev_startxref(data: bytes) -> int:
    m = list(re.finditer(rb"startxref\s+(\d+)\s+%%EOF", data))
    if not m:
        raise PdfSignatureRefusal("UNSUPPORTED_PDF", "Source PDF is missing a standard startxref table.")
    return int(m[-1].group(1))


def _encode_pdf_text_string(text: str) -> bytes:
    """Encode arbitrary Unicode text safely for a PDF dictionary string value (SG-6 / SIG-TEXT-01).

    Printable ASCII uses escaped literal string `(...)`; anything outside printable ASCII
    (en dashes, em dashes, CJK, accented characters, etc.) uses UTF-16BE with BOM `<FEFF...>`.
    """
    if all(0x20 <= ord(ch) <= 0x7E for ch in text):
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        return f"({escaped})".encode("ascii")
    raw = b"\xfe\xff" + text.encode("utf-16-be")
    return b"<" + raw.hex().upper().encode("ascii") + b">"


def _zero_bytearray(buf: bytearray | None) -> None:
    if buf is None:
        return
    for i in range(len(buf)):
        buf[i] = 0


def _collect_existing_field_names(pdf: pikepdf.Pdf) -> set[str]:
    """Collect all existing AcroForm field names (qualified + leaf) and page widget /T names (SG-7)."""
    names: set[str] = set()
    visited: set[tuple[int, int]] = set()

    def _walk(node: Any, prefix: str = "") -> None:
        if not isinstance(node, Dictionary):
            return
        og = node.objgen
        if og != (0, 0):
            if og in visited:
                return
            visited.add(og)
        leaf = str(node["/T"]) if "/T" in node else ""
        full = f"{prefix}.{leaf}" if (prefix and leaf) else (leaf or prefix)
        if leaf:
            names.add(leaf)
        if full:
            names.add(full)
        kids = node.get("/Kids")
        if isinstance(kids, Array):
            for k in kids:
                _walk(k, full)

    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, Dictionary) and isinstance(acro.get("/Fields"), Array):
        for f in acro["/Fields"]:
            _walk(f, "")

    for page in pdf.pages:
        annots = page.obj.get("/Annots")
        if isinstance(annots, Array):
            for annot in annots:
                if isinstance(annot, Dictionary) and "/T" in annot:
                    names.add(str(annot["/T"]))
    return names


def _load_and_validate_pkcs12(
    cert_path: str,
    password: str | None,
) -> tuple[Any, x509.Certificate, list[x509.Certificate]]:
    """Load and validate a user-supplied .p12/.pfx archive without logging or leaking secrets."""
    p = Path(cert_path)
    if not cert_path or "\x00" in cert_path or not p.is_file():
        raise PdfSignatureRefusal("CERT_FILE_UNREADABLE", "The selected certificate file could not be read.")
    if p.suffix.lower() not in (".p12", ".pfx"):
        raise PdfSignatureRefusal("CERT_FILE_UNSUPPORTED", "Choose a PKCS#12 certificate file (.p12 or .pfx).")
    size = p.stat().st_size
    if size == 0 or size > MAX_PKCS12_BYTES:
        raise PdfSignatureRefusal("CERT_FILE_UNSUPPORTED", "The selected certificate file is empty or exceeds the 4 MB limit.")

    p12_buf: bytearray | None = None
    pwd_buf: bytearray | None = None
    try:
        p12_buf = bytearray(p.read_bytes())
        if isinstance(password, str) and password != "":
            pwd_buf = bytearray(password.encode("utf-8"))
        elif isinstance(password, str):
            pwd_buf = bytearray()
        else:
            pwd_buf = None

        pwd_bytes = bytes(pwd_buf) if pwd_buf else None
        try:
            key, cert, additional = pkcs12.load_key_and_certificates(bytes(p12_buf), pwd_bytes)
        except (ValueError, TypeError):
            if pwd_buf is not None and len(pwd_buf) == 0:
                try:
                    key, cert, additional = pkcs12.load_key_and_certificates(bytes(p12_buf), b"")
                except (ValueError, TypeError):
                    raise PdfSignatureRefusal(
                        "INVALID_PASSWORD_OR_PKCS12",
                        "Could not unlock the certificate file. Check the password and confirm the file is a valid .p12 or .pfx archive.",
                    ) from None
            else:
                raise PdfSignatureRefusal(
                    "INVALID_PASSWORD_OR_PKCS12",
                    "Could not unlock the certificate file. Check the password and confirm the file is a valid .p12 or .pfx archive.",
                ) from None
    finally:
        _zero_bytearray(p12_buf)
        _zero_bytearray(pwd_buf)

    if key is None:
        raise PdfSignatureRefusal(
            "NO_PRIVATE_KEY",
            "The selected certificate file does not contain a private key suitable for signing.",
        )
    if cert is None:
        raise PdfSignatureRefusal(
            "NO_CERTIFICATE",
            "The selected certificate file does not contain a signing certificate.",
        )

    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            raise PdfSignatureRefusal(
                "UNSUITABLE_KEY",
                "The certificate uses an RSA key shorter than 2048 bits, which is not supported for PDF signing.",
            )
    elif isinstance(key, ec.EllipticCurvePrivateKey):
        if key.curve.key_size < 256:
            raise PdfSignatureRefusal(
                "UNSUITABLE_KEY",
                "The certificate uses an elliptic-curve key smaller than 256 bits, which is not supported for PDF signing.",
            )
    else:
        raise PdfSignatureRefusal(
            "UNSUITABLE_KEY",
            "The certificate's private key type is not supported for PDF signing. Use an RSA (2048+) or ECDSA (P-256+) key.",
        )

    now = datetime.now(timezone.utc)
    if now > cert.not_valid_after_utc:
        raise PdfSignatureRefusal(
            "CERT_EXPIRED",
            f"The selected certificate expired on {cert.not_valid_after_utc.date().isoformat()} and cannot be used to sign.",
        )
    if now < cert.not_valid_before_utc:
        raise PdfSignatureRefusal(
            "CERT_NOT_YET_VALID",
            f"The selected certificate is not valid until {cert.not_valid_before_utc.date().isoformat()}.",
        )

    try:
        bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        if bc.ca:
            raise PdfSignatureRefusal(
                "UNSUITABLE_CERT",
                "CA certificates cannot be used directly to sign documents. Choose an end-entity signing certificate.",
            )
    except x509.ExtensionNotFound:
        pass

    try:
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        if not (ku.digital_signature or ku.content_commitment):
            raise PdfSignatureRefusal(
                "UNSUITABLE_CERT",
                "Certificate KeyUsage does not permit digital signatures.",
            )
    except x509.ExtensionNotFound:
        pass

    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if not any(oid in _ALLOWED_EKU_OIDS for oid in eku):
            raise PdfSignatureRefusal(
                "UNSUITABLE_CERT",
                "Certificate ExtendedKeyUsage does not permit document signing.",
            )
    except x509.ExtensionNotFound:
        pass

    return key, cert, list(additional or [])


def _append_incremental_signature(
    orig_data: bytes,
    signer_key: Any,
    signer_cert: x509.Certificate,
    field_name: str,
    reason: str,
    docmdp_p: int | None,
    *,
    additional_certs: list[x509.Certificate] | None = None,
    signer_display_name: str | None = None,
) -> bytes:
    """Append a true incremental PDF update with a valid `adbe.pkcs7.detached` signature."""
    # Ensure original ends with newline and has classic xref table / readable Root & Page 0
    with pikepdf.open(BytesIO(orig_data), attempt_recovery=False) as pdf:
        root_obj = pdf.Root
        root_num, root_gen = root_obj.objgen
        page0_obj = pdf.pages[0].obj
        page0_num, page0_gen = page0_obj.objgen
        prev_size = int(pdf.trailer.get("/Size", 0))
        max_objnum = max(
            (int(obj.objgen[0]) for obj in pdf.objects if getattr(obj, "objgen", (0, 0)) != (0, 0)),
            default=0,
        )
        next_obj = max(prev_size, max_objnum + 1, root_num + 1, page0_num + 1)

        existing_acro = root_obj.get("/AcroForm")
        if isinstance(existing_acro, Dictionary) and "/XFA" in existing_acro and existing_acro.get("/XFA") is not None:
            raise PdfSignatureRefusal(
                "UNSUPPORTED_XFA",
                "XFA forms are not supported for signing because LedgerPDF cannot safely preserve XFA payloads.",
            )
        acro_dict = existing_acro if isinstance(existing_acro, Dictionary) else None
        existing_fields_raw = list(acro_dict["/Fields"]) if acro_dict is not None and isinstance(acro_dict.get("/Fields"), Array) else []
        existing_sig_flags = 0
        if acro_dict is not None:
            sf_val = acro_dict.get("/SigFlags", 0)
            if isinstance(sf_val, int) and not isinstance(sf_val, bool):
                existing_sig_flags = sf_val

        existing_annots_raw = list(page0_obj["/Annots"]) if isinstance(page0_obj.get("/Annots"), Array) else []

        prev_info_ref = pdf.trailer.get("/Info")
        info_ref_str = (
            f"/Info {prev_info_ref.objgen[0]} {prev_info_ref.objgen[1]} R "
            if prev_info_ref is not None and getattr(prev_info_ref, "objgen", (0, 0)) != (0, 0)
            else ""
        )
        prev_id = pdf.trailer.get("/ID")
        id_bytes = b"/ID " + prev_id.unparse(resolved=False) + b" " if prev_id is not None else b""

        acro_num = next_obj
        sig_num = next_obj + 1
        field_num = next_obj + 2
        new_size = next_obj + 3

        # 1. Updated Root dict referencing updated AcroForm (preserving all other Root entries!)
        root_overrides: dict[str, bytes | None] = {
            "/AcroForm": f"{acro_num} 0 R".encode("ascii"),
        }
        if docmdp_p is not None:
            existing_perms = root_obj.get("/Perms")
            perms_dict = existing_perms if isinstance(existing_perms, Dictionary) else None
            root_overrides["/Perms"] = _serialize_dict_with_overrides(
                perms_dict,
                {"/DocMDP": f"{sig_num} 0 R".encode("ascii")},
            )
        updated_root_bytes = _serialize_dict_with_overrides(root_obj, root_overrides)

        # 2. Updated Page 0 dict preserving inline and indirect annotations, appending widget ref
        updated_page_bytes = _serialize_dict_with_overrides(
            page0_obj,
            {"/Annots": _serialize_array_items(existing_annots_raw, [f"{field_num} 0 R".encode("ascii")])},
        )

        # 3. Updated AcroForm dict preserving /DA, /DR, /CO, /NeedAppearances, inline fields, etc.
        updated_acro_bytes = _serialize_dict_with_overrides(
            acro_dict,
            {
                "/Fields": _serialize_array_items(existing_fields_raw, [f"{field_num} 0 R".encode("ascii")]),
                "/SigFlags": str(existing_sig_flags | 3).encode("ascii"),
            },
        )

    prev_xref = _find_prev_startxref(orig_data)

    now = datetime.now(timezone.utc)
    pdf_m = now.strftime("D:%Y%m%d%H%M%SZ")
    if isinstance(signer_display_name, str) and signer_display_name.strip():
        display_cn = signer_display_name.strip()
    else:
        cn_attrs = signer_cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        display_cn = str(cn_attrs[0].value) if cn_attrs else signer_cert.subject.rfc4514_string()
    encoded_cn = _encode_pdf_text_string(display_cn)
    encoded_reason = _encode_pdf_text_string(reason)
    encoded_field = _encode_pdf_text_string(field_name)

    # Build incremental byte buffer WITHOUT altering a single byte of orig_data!
    buf = bytearray(orig_data)
    if not buf.endswith(b"\n"):
        buf.extend(b"\n")

    offsets: dict[int, int] = {}

    def add_obj(num: int, gen: int, body: bytes) -> None:
        offsets[num] = len(buf)
        buf.extend(f"{num} {gen} obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    add_obj(root_num, root_gen, updated_root_bytes)
    add_obj(page0_num, page0_gen, updated_page_bytes)
    add_obj(acro_num, 0, updated_acro_bytes)

    # 4. Signature dictionary with exact fixed-width /ByteRange and /Contents placeholder
    br_placeholder = b"[0000000000 0000000000 0000000000 0000000000]"
    hex_placeholder = b"0" * (SIG_PLACEHOLDER_BYTES * 2)
    docmdp_ref = (
        f" /Reference [<< /Type /SigRef /TransformMethod /DocMDP /DigestMethod /SHA256 "
        f"/TransformParams << /Type /TransformParams /P {docmdp_p} /V /1.2 >> >>]"
        if docmdp_p is not None else ""
    ).encode("ascii")
    sig_body_prefix = (
        b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached /Name "
        + encoded_cn
        + b" /Reason "
        + encoded_reason
        + f" /M ({pdf_m})".encode("ascii")
        + docmdp_ref
        + b" /ByteRange "
    )
    offsets[sig_num] = len(buf)
    buf.extend(f"{sig_num} 0 obj\n".encode("ascii"))
    buf.extend(sig_body_prefix)
    br_pos = len(buf)
    buf.extend(br_placeholder)
    buf.extend(b" /Contents <")
    contents_lt_pos = len(buf) - 1
    buf.extend(hex_placeholder)
    contents_gt_pos = len(buf)
    buf.extend(b"> >>\nendobj\n")

    # 5. Signature widget field annotation
    field_body = (
        b"<< /Type /Annot /Subtype /Widget /FT /Sig /T "
        + encoded_field
        + f" /Rect [0 0 0 0] /F 132 /P {page0_num} {page0_gen} R /V {sig_num} 0 R >>".encode("ascii")
    )
    add_obj(field_num, 0, field_body)

    # 6. Incremental classic xref table & trailer
    xref_pos = len(buf)
    buf.extend(b"xref\n")
    for obj_num in sorted(offsets.keys()):
        gen = root_gen if obj_num == root_num else (page0_gen if obj_num == page0_num else 0)
        buf.extend(f"{obj_num} 1\n{offsets[obj_num]:010d} {gen:05d} n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {new_size} /Root {root_num} {root_gen} R {info_ref_str}".encode("ascii")
        + id_bytes
        + f"/Prev {prev_xref} >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )

    # Compute exact /ByteRange covering everything except `<hex>`
    b0 = 0
    l0 = contents_lt_pos
    b1 = contents_gt_pos + 1
    l1 = len(buf) - b1
    br_actual = f"[{b0:010d} {l0:010d} {b1:010d} {l1:010d}]".encode("ascii")
    assert len(br_actual) == len(br_placeholder)
    buf[br_pos:br_pos + len(br_placeholder)] = br_actual

    # Sign exact bytes [0:l0] + [b1:b1+l1]
    to_sign = bytes(buf[b0:b0 + l0]) + bytes(buf[b1:b1 + l1])
    builder = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(to_sign)
        .add_signer(signer_cert, signer_key, hashes.SHA256())
    )
    for extra in additional_certs or []:
        builder = builder.add_certificate(extra)
    cms_der = builder.sign(
        serialization.Encoding.DER,
        [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary],
    )
    if len(cms_der) > SIG_PLACEHOLDER_BYTES:
        raise PdfSignatureRefusal("SIG_TOO_LARGE", "CMS signature exceeds reserved placeholder size.")
    hex_sig = cms_der.hex().encode("ascii").ljust(SIG_PLACEHOLDER_BYTES * 2, b"0")
    buf[contents_lt_pos + 1:contents_gt_pos] = hex_sig
    return bytes(buf)


def sign_pdf_copy(command: dict[str, Any]) -> dict[str, Any]:
    """SIG-02: Sign a separate copy using a user-supplied .p12/.pfx or ephemeral synthetic identity."""
    # Immediately pop password from command dict so it cannot leak through logs or error traces (SG-2).
    cert_password = command.pop("certificate_password", None)
    cert_path = command.get("certificate_path")
    path = command.get("path")
    output_path = command.get("output_path")
    raw_signer_name = command.get("signer_name")
    reason = command.get("reason", "Approved synthetic delivery copy")
    raw_field_name = command.get("field_name")
    docmdp_p = command.get("docmdp_p")  # Optional 1, 2, or 3 for certifying signature
    actor_kind = command.get("actor_kind", "human")
    expected_sha = command.get("expected_sha256")
    try:
        if command.get("cancelled") is True:
            return {"cancelled": True, "output_path": None}

        if actor_kind == "agent":
            raise PdfSignatureRefusal("IMPERSONATION_REFUSED", "An agent may not sign as a human signer.")
        if not isinstance(path, str) or not path:
            raise PdfSignatureRefusal("INVALID_PATH", "Provide a source PDF path.")
        if not isinstance(output_path, str) or not output_path:
            raise PdfSignatureRefusal("INVALID_OUTPUT", "Provide a separate output PDF path.")
        if Path(path).resolve() == Path(output_path).resolve():
            raise PdfSignatureRefusal("OVERWRITE_REFUSED", "Signing must write to a separate copy.")
        if docmdp_p is not None and docmdp_p not in (1, 2, 3):
            raise PdfSignatureRefusal("INVALID_DOCMDP", "docmdp_p must be 1, 2, or 3.")

        field_name = f"Sig_{uuid4().hex[:8]}" if raw_field_name is None else str(raw_field_name).strip()
        if not field_name:
            raise PdfSignatureRefusal("INVALID_FIELD_NAME", "Provide a non-empty signature field name.")

        try:
            data, digest = read_pdf_snapshot(path, operation="Sign PDF copy")
        except (OSError, ValueError):
            raise PdfSignatureRefusal("UNSUPPORTED_PDF", "Source PDF could not be read.") from None
        if expected_sha is not None and expected_sha != digest:
            raise PdfSignatureRefusal("SOURCE_CHANGED", "Source PDF changed. Reload before signing.")

        # Inspect prior signatures first — refuse signing if unaccounted, tampered, locked, or invalid DocMDP request
        prior = validate_pdf_signatures({"path": path})
        if prior.get("unaccountedSignatureData"):
            raise PdfSignatureRefusal(
                "UNACCOUNTED_SIGNATURE_DATA",
                "Source PDF contains signature data that LedgerPDF cannot safely account for; refusing to sign.",
            )
        if not prior["allIntegritiesValid"]:
            raise PdfSignatureRefusal("TAMPERED_SOURCE", "Source has an invalid/tampered signature; refusing countersignature.")
        if prior["highestDocMdpP"] == 1:
            raise PdfSignatureRefusal("FORBIDDEN_BY_DOCMDP", "Prior certifying signature (/DocMDP /P 1) forbids further changes.")
        if docmdp_p is not None and prior["signatureCount"] > 0:
            raise PdfSignatureRefusal(
                "DOCMDP_REQUIRES_UNSIGNED",
                "Certification locking (DocMDP) can only be set on the first signature of an unsigned PDF. Clear DocMDP to add an approval countersignature.",
            )

        # SG-7: Refuse duplicate signature/form field name and XFA forms before creating any output.
        with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
            if pdf.is_encrypted:
                raise PdfSignatureRefusal("ENCRYPTED_PDF", "Encrypted PDFs cannot be signed.")
            acro = pdf.Root.get("/AcroForm")
            if isinstance(acro, Dictionary) and "/XFA" in acro and acro.get("/XFA") is not None:
                raise PdfSignatureRefusal(
                    "UNSUPPORTED_XFA",
                    "XFA forms are not supported for signing because LedgerPDF cannot safely preserve XFA payloads.",
                )
            existing_names = _collect_existing_field_names(pdf)
            if field_name in existing_names:
                raise PdfSignatureRefusal(
                    "DUPLICATE_FIELD_NAME",
                    f"Signature field name '{field_name}' is already in use. Choose a unique field name.",
                )

        # Normalize source ONLY when completely unsigned (no signatures, no unaccounted markers, no /ByteRange bytes)
        work_data = data
        if prior["signatureCount"] == 0 and not prior.get("unaccountedSignatureData") and rb"/ByteRange" not in data:
            with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
                tmp = BytesIO()
                pdf.save(tmp, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
                work_data = tmp.getvalue()

        using_real_cert = isinstance(cert_path, str) and bool(cert_path.strip())
        key: Any = None
        cert: x509.Certificate | None = None
        additional_certs: list[x509.Certificate] = []
        try:
            if using_real_cert:
                key, cert, additional_certs = _load_and_validate_pkcs12(
                    cert_path.strip(),
                    cert_password if isinstance(cert_password, str) else None,
                )
                signer_display = raw_signer_name.strip() if isinstance(raw_signer_name, str) and raw_signer_name.strip() else None
            else:
                signer_display = str(raw_signer_name) if isinstance(raw_signer_name, str) and raw_signer_name.strip() else "LedgerPDF Synthetic Signer"
                key, cert = generate_ephemeral_identity(signer_display)

            signed_bytes = _append_incremental_signature(
                work_data,
                key,
                cert,
                field_name,
                str(reason),
                docmdp_p,
                additional_certs=additional_certs,
                signer_display_name=signer_display,
            )
            cert_issuer = cert.issuer.rfc4514_string()
            cert_subject = cert.subject.rfc4514_string()
            cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
            resolved_cn = str(cn_attrs[0].value) if cn_attrs else cert_subject
            ephemeral_pem = None if using_real_cert else cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
        finally:
            key = None
            cert = None
            additional_certs = []

        try:
            published = publish_new_pdf(output_path, signed_bytes)
        except FileExistsError:
            raise PdfSignatureRefusal("OUTPUT_EXISTS", "Choose a new output PDF filename.") from None
        except (OSError, ValueError):
            raise PdfSignatureRefusal("WRITE_FAILED", "Could not save signed PDF copy.") from None

        # SG-8: Never pass trust_anchor_pem automatically; integrity != trust.
        validation = validate_pdf_signatures({"path": published})
        result: dict[str, Any] = {
            "source_sha256": digest,
            "output_path": published,
            "output_sha256": sha256(signed_bytes).hexdigest(),
            "ephemeralSyntheticIdentity": not using_real_cert,
            "fieldName": field_name,
            "signerCommonName": resolved_cn,
            "certificateIssuer": cert_issuer,
            "certificateSubject": cert_subject,
            "trustDisclosure": TRUST_DISCLOSURE_TEXT,
            "docMdpP": docmdp_p,
            "validation": validation,
        }
        if ephemeral_pem is not None:
            result["ephemeralCertPem"] = ephemeral_pem
        return result
    finally:
        cert_password = None
