"""Live Acrobat checks for SIG-01 (damage is found) and SIG-02 (certificate signing keeps earlier signatures)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import tempfile

from acrobat_driver import main, run

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.pdf_signatures import sign_pdf_copy

PASSWORD = "made-up-test-only"  # for the throwaway certificate files written below
# signatureValidate: 2 = changed or damaged, 3 = intact but the signer is not on this Mac's trusted list,
# 4 = intact and trusted. A made-up certificate can only ever reach 3.
READ = ("var o=[];for(var i=0;i<this.numFields;i++){var f=this.getField(this.getNthFieldName(i));"
        "if(f.type=='signature'){var c=f.signatureValidate(),s=f.signatureInfo();"
        "o.push([f.name,c,s.name||'']);}}return o;")


def make_p12(path: Path, name: str) -> Path:
    """A throwaway certificate file, the same kind of file a person signs with."""
    now = datetime.now(timezone.utc)
    key = rsa.generate_private_key(65537, 2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    usage = dict.fromkeys(("key_encipherment", "data_encipherment", "key_agreement", "key_cert_sign",
                           "crl_sign", "encipher_only", "decipher_only"), False)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, **usage), critical=True)
            .sign(key, hashes.SHA256()))
    path.write_bytes(pkcs12.serialize_key_and_certificates(
        name.encode(), key, cert, None, serialization.BestAvailableEncryption(PASSWORD.encode())))
    return path


def _base(path: Path) -> Path:
    canvas = Canvas(str(path), invariant=1)
    canvas.drawString(72, 740, "Made-up engagement letter")
    canvas.save()
    return path


def _sign(src: Path, out: Path, name: str, field: str) -> Path:
    p12 = make_p12(out.with_suffix(".p12"), name)
    sign_pdf_copy({"path": str(src), "output_path": str(out), "certificate_path": str(p12),
                   "certificate_password": PASSWORD, "field_name": field})
    return out


def _pdfsig(path: Path, count: int) -> None:
    if shutil.which("pdfsig"):
        text = subprocess.run(["pdfsig", "-nocert", str(path)], capture_output=True, text=True).stdout
        assert text.count("Signature is Valid.") == count, text


def sig02_two_certificate_signatures_stay_valid():
    with tempfile.TemporaryDirectory(prefix="lpdf-sig02-") as folder:
        first = _sign(_base(Path(folder) / "letter.pdf"), Path(folder) / "one.pdf", "Made-up Preparer", "Preparer")
        both = _sign(first, Path(folder) / "two.pdf", "Made-up Reviewer", "Reviewer")
        seen = run(both, READ)
        assert seen == [["Preparer", 3, "Made-up Preparer"], ["Reviewer", 3, "Made-up Reviewer"]], seen
        _pdfsig(both, 2)
        return seen


def sig02_signature_made_in_acrobat_stays_valid():
    with tempfile.TemporaryDirectory(prefix="lpdf-sig02-") as folder:
        letter = _base(Path(folder) / "letter.pdf")
        p12 = make_p12(Path(folder) / "client.p12", "Made-up Client")
        run(letter, "var f=this.addField('Client','signature',0,[72,200,300,150]);"
                    f"var h=security.getHandler('Adobe.PPKLite');h.login({{cPassword:{PASSWORD!r},cDIPath:{str(p12)!r}}});"
                    f"f.signatureSign({{oSig:h,oInfo:{{password:{PASSWORD!r}}},bUI:false}});h.logout();")
        both = _sign(letter, Path(folder) / "two.pdf", "Made-up Preparer", "Preparer")
        seen = run(both, READ)
        assert sorted(seen) == [["Client", 3, "Made-up Client"], ["Preparer", 3, "Made-up Preparer"]], seen
        _pdfsig(both, 2)
        return seen


def sig01_damage_is_found():
    with tempfile.TemporaryDirectory(prefix="lpdf-sig01-") as folder:
        signed = _sign(_base(Path(folder) / "letter.pdf"), Path(folder) / "one.pdf", "Made-up Preparer", "Preparer")
        damaged = Path(folder) / "damaged.pdf"
        data = signed.read_bytes()
        assert data.count(b"Approved synthetic") == 1
        damaged.write_bytes(data.replace(b"Approved synthetic", b"Xpproved synthetic"))
        seen = run(damaged, READ)
        assert seen[0][1] == 2, seen
        return seen


if __name__ == "__main__":
    raise SystemExit(main("Acrobat signatures", [
        sig02_two_certificate_signatures_stay_valid, sig02_signature_made_in_acrobat_stays_valid,
        sig01_damage_is_found]))
