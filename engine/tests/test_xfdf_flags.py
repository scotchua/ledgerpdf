from decimal import Decimal

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine.xfdf_exchange import XfdfRefusal, export_xfdf, import_xfdf


NS = "{http://ns.adobe.com/xfdf/}"


def _source(path, flags=None):
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page()
        notes = Array()
        for name in ("original", "decoy"):
            note = Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Text"),
                Rect=Array([72, 710, 96, 734]), NM=name, P=page.obj,
                T="Reviewer", Contents="Existing note",
            )
            if flags is not None:
                note.F = flags
            notes.append(pdf.make_indirect(note))
        page.obj.Annots = notes
        pdf.save(path)


def _xfdf(path):
    document = etree.fromstring(export_xfdf({"path": str(path)})["xfdfXml"].encode())
    return document, document.find(f"{NS}annots")


def _import(source, destination, document):
    return import_xfdf({
        "path": str(source), "output_path": str(destination),
        "xfdf_xml": etree.tostring(document, encoding="unicode"),
    })


@pytest.mark.parametrize("echo", ["print,nozoom", " NoZoom, PRINT ", "12"])
def test_echoed_flags_keep_existing_note_and_add_reply_to_exact_parent(tmp_path, echo):
    source = tmp_path / "source.pdf"
    _source(source, 12)
    original_bytes = source.read_bytes()
    document, annots = _xfdf(source)
    assert [annotation.get("flags") for annotation in annots] == ["print,nozoom"] * 2
    annots[0].set("flags", echo)
    reply = etree.SubElement(
        annots, f"{NS}text", page="0", name="reply", rect="100,710,124,734",
        flags="print,nozoom", inreplyto="original", replyType="reply",
    )
    etree.SubElement(reply, f"{NS}contents").text = "New reply"

    output = tmp_path / "merged.pdf"
    result = _import(source, output, document)
    assert result["importedCount"] == 1
    assert result["skippedDuplicatesCount"] == 2

    blank = tmp_path / "blank.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        pdf.save(blank)
    imported = tmp_path / "populated.pdf"
    result = _import(blank, imported, document)
    assert result["importedCount"] == 3
    assert result["skippedDuplicatesCount"] == 0

    for path in (output, imported):
        with pikepdf.open(path) as pdf:
            parent, decoy, added_reply = pdf.pages[0].Annots
            assert [str(item.NM) for item in (parent, decoy, added_reply)] == ["original", "decoy", "reply"]
            assert parent.F == decoy.F == added_reply.F == 12
            assert parent.Contents == decoy.Contents == "Existing note"
            assert parent.T == decoy.T == "Reviewer"
            assert added_reply.Contents == "New reply"
            assert added_reply.IRT.objgen == parent.objgen != decoy.objgen
            assert added_reply.RT == Name("/R")
    assert source.read_bytes() == original_bytes


@pytest.mark.parametrize(("name", "bit"), [
    ("invisible", 1), ("hidden", 2), ("print", 4), ("nozoom", 8),
    ("norotate", 16), ("noview", 32), ("readonly", 64), ("locked", 128),
    ("togglenoview", 256), ("lockedcontents", 512),
])
def test_exported_flag_names_round_trip_exact_bits(tmp_path, name, bit):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _source(source, bit)
    document, annots = _xfdf(source)
    assert annots[0].get("flags") == name
    annots[0].set("name", "new-note")
    assert _import(source, output, document)["importedCount"] == 1
    with pikepdf.open(output) as pdf:
        assert pdf.pages[0].Annots[-1].F == bit


@pytest.mark.parametrize(("pdf_flags", "xml_flags"), [(None, "0"), (0, None)])
def test_absent_flags_and_zero_replay_without_rewriting_existing_flags(tmp_path, pdf_flags, xml_flags):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _source(source, pdf_flags)
    document, annots = _xfdf(source)
    assert annots[0].get("flags") is None
    if xml_flags is not None:
        annots[0].set("flags", xml_flags)
    result = _import(source, output, document)
    assert result["importedCount"] == 0
    assert result["skippedDuplicatesCount"] == 2
    with pikepdf.open(output) as pdf:
        assert pdf.pages[0].Annots[0].get("/F") == pdf_flags


@pytest.mark.parametrize("flags", [
    "", "print,unknown", "print,", "print nozoom", "print,8", "-1", "12.0", "1028", "4100",
])
def test_import_refuses_invalid_flags_without_publishing(tmp_path, flags):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _source(source, 12)
    before = source.read_bytes()
    document, annots = _xfdf(source)
    annots[-1].set("flags", flags)
    with pytest.raises(XfdfRefusal, match="XFDF_INVALID_FLAGS"):
        _import(source, output, document)
    assert not output.exists()
    assert source.read_bytes() == before


@pytest.mark.parametrize(("stored_flags", "exported_flags"), [
    (1028, "print"),
    (4100, "print"),
    (4096, None),
    (Decimal("4.000"), "print"),
    (Decimal("4108.00"), "print,nozoom"),
])
def test_export_and_replay_compare_supported_flags_without_rewriting_pdf_flags(
    tmp_path, stored_flags, exported_flags,
):
    source = tmp_path / "source.pdf"
    output = tmp_path / "replayed.pdf"
    _source(source, stored_flags)
    before = source.read_bytes()
    with pikepdf.open(source) as pdf:
        original = pdf.pages[0].Annots[0].F
        assert type(original) is type(stored_flags)
        assert original == stored_flags

    document, annots = _xfdf(source)
    assert [annot.get("flags") for annot in annots] == [exported_flags] * 2
    result = _import(source, output, document)
    assert result["importedCount"] == 0
    assert result["skippedDuplicatesCount"] == 2
    with pikepdf.open(output) as pdf:
        for annot in pdf.pages[0].Annots:
            assert type(annot.F) is type(original)
            assert annot.F == original
    assert source.read_bytes() == before


@pytest.mark.parametrize("flags", [-1, Decimal("-1.0"), Decimal("4.5"), True, "12"])
def test_export_refuses_invalid_pdf_flags_without_publishing(tmp_path, flags):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.xfdf"
    _source(source, flags)
    before = source.read_bytes()
    with pytest.raises(XfdfRefusal, match="XFDF_INVALID_FLAGS"):
        export_xfdf({"path": str(source), "output_path": str(output)})
    assert not output.exists()
    assert source.read_bytes() == before


@pytest.mark.parametrize("flags", [None, "print", "8"])
@pytest.mark.parametrize("stored_flags", [12, 4108])
def test_changed_flag_bits_are_an_identity_conflict(tmp_path, flags, stored_flags):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _source(source, stored_flags)
    before = source.read_bytes()
    document, annots = _xfdf(source)
    if flags is None:
        del annots[0].attrib["flags"]
    else:
        annots[0].set("flags", flags)
    with pytest.raises(XfdfRefusal, match="XFDF_IDENTITY_CONFLICT"):
        _import(source, output, document)
    assert not output.exists()
    assert source.read_bytes() == before


def test_import_does_not_replace_an_existing_empty_destination(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "reserved.pdf"
    _source(source, 12)
    output.touch()
    document, _ = _xfdf(source)
    with pytest.raises(XfdfRefusal, match="XFDF_OUTPUT_EXISTS"):
        _import(source, output, document)
    assert output.read_bytes() == b""
