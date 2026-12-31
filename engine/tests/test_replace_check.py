from hashlib import sha256
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, AttachedFileSpec, Dictionary, Name, String

from workpaper_engine.replace_check import replace_check


def _check(tmp_path: Path, change=None, **extra):
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    pdf.add_blank_page()
    if change:
        change(pdf)
    target = tmp_path / "Synthetic.pdf"
    pdf.save(target)
    before = target.read_bytes()
    out = replace_check({"path": str(target), "expected_sha256": sha256(before).hexdigest(), **extra})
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


def _outside_the_form(pdf):
    pdf.Root.Synthetic = pdf.make_indirect(Dictionary(Type=Name.Sig, ByteRange=Array([0, 1, 2, 3])))


def _empty_box(pdf):
    pdf.pages[1].obj.Annots = Array([pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Widget, FT=Name.Sig, T=String("Sign here"), Rect=Array([10, 10, 90, 30])))])


@pytest.mark.parametrize("change", [_outside_the_form, _empty_box])
def test_a_signature_edit_pdf_refuses_is_refused_here_too(tmp_path, change):
    from workpaper_engine.native_editor.content_parser import validate_editable_pdf
    from workpaper_engine.native_editor.models import NativeEditRefusal
    assert _check(tmp_path, change)["signed"] is True
    with pikepdf.open(tmp_path / "Synthetic.pdf") as pdf, pytest.raises(NativeEditRefusal) as refused:
        validate_editable_pdf(pdf)
    assert refused.value.code == "UNSUPPORTED_SIGNED"


def _page_file(direct):
    def change(pdf):
        data = pdf.make_stream(b"synthetic")
        spec = Dictionary(Type=Name.Filespec, F=String("note.txt"), EF=Dictionary(F=data))
        note = Dictionary(Type=Name.Annot, Subtype=Name.FileAttachment, Rect=Array([10, 10, 30, 30]),
                          FS=spec if direct else pdf.make_indirect(spec))
        pdf.pages[1].obj.Annots = Array([note if direct else pdf.make_indirect(note)])
    return change


@pytest.mark.parametrize("direct", [False, True])
def test_a_file_attached_to_a_page_goes_with_that_page(tmp_path, direct):
    """Nothing in the catalog mentions it, so only the page can say it is there."""
    lost = {"signed": False, "blocked": ["attached files"], "dropped": []}
    assert _check(tmp_path, _page_file(direct), kept_pages=[0]) == lost
    assert _check(tmp_path, _page_file(direct)) == lost
    assert _check(tmp_path, _page_file(direct), kept_pages=[0, 1])["blocked"] == []


def test_one_file_attached_under_two_names_is_two_attachments(tmp_path):
    def change(pdf):
        data = pdf.make_stream(b"synthetic")
        for page, name in zip(pdf.pages, ("January.txt", "February.txt")):
            page.obj.Annots = Array([pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.FileAttachment, Rect=Array([10, 10, 30, 30]),
                FS=pdf.make_indirect(Dictionary(Type=Name.Filespec, F=String(name), EF=Dictionary(F=data)))))])
    for kept in ([0], [1]):
        assert _check(tmp_path, change, kept_pages=kept)["blocked"] == ["attached files"]
    assert _check(tmp_path, change, kept_pages=[0, 1])["blocked"] == []


def test_an_editable_save_keeps_a_file_attached_to_a_kept_page(tmp_path):
    from workpaper_engine.binder import export_binder
    _check(tmp_path, _page_file(False))
    source, out = tmp_path / "Synthetic.pdf", tmp_path / "Saved.pdf"
    pages = [{"id": f"p{index}", "source": "s1", "index": index} for index in range(2)]
    session = {"formatVersion": 1, "sources": [{"id": "s1", "path": str(source), "name": "Synthetic.pdf", "nPages": 2}],
               "pages": pages}
    export_binder({"output": str(out), "sources": {"s1": str(source)}, "pages": pages, "marks": [], "session": session})
    with pikepdf.open(out) as saved:
        note, = [a for a in saved.pages[1].obj.Annots if a.Subtype == Name.FileAttachment]
        assert note.FS.EF.F.read_bytes() == b"synthetic"


def test_changed_bytes_are_refused(tmp_path):
    target = tmp_path / "Synthetic.pdf"
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    pdf.save(target)
    with pytest.raises(ValueError, match="REPLACE_SOURCE_CHANGED"):
        replace_check({"path": str(target), "expected_sha256": "f" * 64})
