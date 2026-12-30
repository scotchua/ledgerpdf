from hashlib import sha256
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, AttachedFileSpec, Dictionary, Name, String

from workpaper_engine.replace_check import replace_check


def _check(tmp_path: Path, change=None):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    if change:
        change(pdf)
    target = tmp_path / "Synthetic.pdf"
    pdf.save(target)
    before = target.read_bytes()
    out = replace_check({"path": str(target), "expected_sha256": sha256(before).hexdigest()})
    assert target.read_bytes() == before
    return out


def test_a_plain_pdf_loses_nothing(tmp_path):
    assert _check(tmp_path) == {"signed": False, "blocked": [], "dropped": []}


def test_content_a_save_would_destroy_is_named(tmp_path):
    def change(pdf):
        pdf.attachments["note.txt"] = AttachedFileSpec(pdf, b"synthetic", filename="note.txt")
        layer = pdf.make_indirect(Dictionary(Type=Name.OCG, Name=String("Draft")))
        pdf.Root.OCProperties = Dictionary(OCGs=Array([layer]), D=Dictionary(OFF=Array([layer])))
        pdf.Root.StructTreeRoot = Dictionary(Type=Name.StructTreeRoot)
        pdf.Root.Lang = String("en-US")
    out = _check(tmp_path, change)
    assert out["blocked"] == ["attached files", "layers"]
    assert out["dropped"] == ["accessibility tags", "its title and language settings"]


def test_a_signed_pdf_is_reported(tmp_path):
    def change(pdf):
        field = pdf.make_indirect(Dictionary(FT=Name.Sig, T=String("Signature1"),
                                             V=Dictionary(Type=Name.Sig, ByteRange=Array([0, 1, 2, 3]))))
        pdf.Root.AcroForm = Dictionary(Fields=Array([field]), SigFlags=3)
    assert _check(tmp_path, change)["signed"] is True


def test_changed_bytes_are_refused(tmp_path):
    target = tmp_path / "Synthetic.pdf"
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    pdf.save(target)
    with pytest.raises(ValueError, match="REPLACE_SOURCE_CHANGED"):
        replace_check({"path": str(target), "expected_sha256": "f" * 64})
