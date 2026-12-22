"""XFDF preserves independent comment threads when an unsupported thread is omitted."""

from pathlib import Path

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine.xfdf_exchange import XfdfRefusal, export_xfdf, import_xfdf


NS = "{http://ns.adobe.com/xfdf/}"
IDENTITY_NS = "urn:ledgerpdf:xfdf:identity:1"


def _pdf(path: Path, with_comments: bool = False) -> None:
    with pikepdf.Pdf.new() as pdf:
        first = pdf.add_blank_page()
        second = pdf.add_blank_page()
        if with_comments:
            def annot(name, subtype="/Text", parent=None):
                result = pdf.make_indirect(Dictionary(
                    Type=Name("/Annot"), Subtype=Name(subtype), NM=name,
                    Rect=Array([10, 20, 30, 40]), Contents=name,
                ))
                if parent is not None:
                    result.IRT = parent
                return result

            stamp = annot("parent", "/Stamp")
            reply = annot("reply", parent=stamp)
            note = annot("parent")
            first.Annots = Array([annot("nested", parent=reply), reply, stamp])
            second.Annots = Array([annot("keep", parent=note), note])
        pdf.save(path)


def _xfdf(annotations: str) -> str:
    return f'<xfdf xmlns="{NS[1:-1]}" xmlns:lpdf="{IDENTITY_NS}"><annots>{annotations}</annots></xfdf>'


def test_export_omits_stamp_reply_chain_but_keeps_independent_thread(tmp_path):
    source = tmp_path / "source.pdf"
    target = tmp_path / "target.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source, with_comments=True)
    _pdf(target)
    before = source.read_bytes()

    exported = export_xfdf({"path": str(source)})
    assert exported["exportedCount"] == 2
    assert exported["unsupportedCount"] == 3
    assert {(item["pageIndex"], item["slot"], item["subtype"], item.get("reason"))
            for item in exported["unsupported"]} == {
        (0, 0, "/Text", "unsupported-reply-parent"),
        (0, 1, "/Text", "unsupported-reply-parent"),
        (0, 2, "/Stamp", None),
    }
    rows = etree.fromstring(exported["xfdfXml"].encode()).find(f"{NS}annots")
    assert [(row.get("name"), row.get("inreplyto")) for row in rows] == [
        ("keep", "parent"), ("parent", None),
    ]
    imported = import_xfdf({"path": str(target), "xfdf_xml": exported["xfdfXml"], "output_path": str(output)})
    assert imported["importedCount"] == 2
    with pikepdf.open(output) as pdf:
        assert "/Annots" not in pdf.pages[0].obj
        reply, note = pdf.pages[1].Annots
        assert reply.IRT.objgen == note.objgen
    assert source.read_bytes() == before


def test_import_omits_forward_nested_replies_to_unsupported_parent(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source)
    before = source.read_bytes()
    xml = _xfdf("""
        <text page="1" name="nested" rect="10,20,30,40" inreplyto="reply"/>
        <text page="0" name="keep" rect="10,20,30,40" inreplyto="parent" lpdf:parent-page="1"/>
        <text page="0" name="reply" rect="10,20,30,40" inreplyto="parent" lpdf:parent-page="0"/>
        <stamp page="0" name="parent" rect="10,20,30,40"/>
        <text page="1" name="parent" rect="10,20,30,40"/>
    """)
    command = {"path": str(source), "xfdf_xml": xml, "output_path": str(output)}
    with pytest.raises(XfdfRefusal, match="UNSUPPORTED_ANNOTATION"):
        import_xfdf(command)
    assert not output.exists()

    imported = import_xfdf({**command, "strict": False})
    assert imported["importedCount"] == 2
    assert imported["unsupportedCount"] == 3
    assert {(item["tag"], item["name"], item["page"], item.get("reason"))
            for item in imported["unsupported"]} == {
        ("text", "nested", "1", "unsupported-reply-parent"),
        ("text", "reply", "0", "unsupported-reply-parent"),
        ("stamp", "parent", "0", None),
    }
    with pikepdf.open(output) as pdf:
        kept, = pdf.pages[0].Annots
        parent, = pdf.pages[1].Annots
        assert kept.NM == "keep"
        assert kept.IRT.objgen == parent.objgen
        assert parent.NM == "parent"
    assert source.read_bytes() == before


@pytest.mark.parametrize("parent, qualifier, extra", [
    ("missing", "", ""),
    ("parent", 'lpdf:parent-page="3"', ""),
    ("parent", "", '<text page="1" name="parent" rect="10,20,30,40"/>'),
    ("parent", "", '<stamp page="0" name="parent" rect="10,20,30,40"/>'),
])
def test_non_strict_import_refuses_unresolved_or_ambiguous_parent(tmp_path, parent, qualifier, extra):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source)
    before = source.read_bytes()
    with pytest.raises(XfdfRefusal, match="UNRESOLVED_REPLY"):
        import_xfdf({
            "path": str(source), "output_path": str(output), "strict": False,
            "xfdf_xml": _xfdf(f'''
                <text page="0" name="reply" rect="10,20,30,40" inreplyto="{parent}" {qualifier}/>
                <stamp page="0" name="parent" rect="10,20,30,40"/>
                {extra}
            '''),
        })
    assert not output.exists()
    assert source.read_bytes() == before


def test_non_strict_import_preserves_existing_thread_and_checks_replay(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source, with_comments=True)
    before = source.read_bytes()
    xml = _xfdf("""
        <text page="0" name="nested" rect="10,20,30,40" inreplyto="reply">
            <contents>nested</contents>
        </text>
        <text page="0" name="reply" rect="10,20,30,40" inreplyto="parent" lpdf:parent-page="0">
            <contents>reply</contents>
        </text>
        <stamp page="0" name="parent" rect="10,20,30,40"/>
        <text page="1" name="independent" rect="10,20,30,40"/>
    """)
    command = {"path": str(source), "xfdf_xml": xml, "output_path": str(output), "strict": False}
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({**command, "xfdf_xml": xml.replace(">nested</contents>", ">changed</contents>")})
    assert not output.exists()

    imported = import_xfdf(command)
    assert imported["unsupportedCount"] == 1
    assert imported["importedCount"] == 1
    assert imported["skippedDuplicatesCount"] == 2
    with pikepdf.open(output) as pdf:
        nested, reply, stamp = pdf.pages[0].Annots
        assert stamp.Subtype == Name("/Stamp")
        assert nested.IRT.objgen == reply.objgen
        assert reply.IRT.objgen == stamp.objgen
        assert [str(annot.NM) for annot in pdf.pages[1].Annots] == ["keep", "parent", "independent"]
    assert source.read_bytes() == before


@pytest.mark.parametrize("stamp_page", ["", 'page="invalid"', 'page="2"'])
def test_unplaced_unsupported_name_cannot_redirect_to_existing_parent(tmp_path, stamp_page):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source, with_comments=True)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        del pdf.pages[0].obj["/Annots"]
        pdf.save(source)
    before = source.read_bytes()
    xml = _xfdf(f"""
        <stamp {stamp_page} name="parent" rect="10,20,30,40"/>
        <text page="0" name="reply" rect="10,20,30,40" inreplyto="parent"/>
    """)
    with pytest.raises(XfdfRefusal, match="UNRESOLVED_REPLY"):
        import_xfdf({
            "path": str(source), "xfdf_xml": xml, "output_path": str(output), "strict": False,
        })
    assert not output.exists()
    assert source.read_bytes() == before


def test_named_unsupported_parent_cannot_redirect_to_same_page_existing_note(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source, with_comments=True)
    before = source.read_bytes()
    xml = _xfdf("""
        <stamp page="1" name="parent" rect="10,20,30,40"/>
        <text page="0" name="new" rect="10,20,30,40" inreplyto="parent" lpdf:parent-page="1"/>
    """)
    result = import_xfdf({
        "path": str(source), "xfdf_xml": xml, "output_path": str(output), "strict": False,
    })
    assert result["importedCount"] == 0
    assert result["unsupportedCount"] == 2
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages[0].Annots) == 3
        keep, original_parent = pdf.pages[1].Annots
        assert original_parent.Subtype == Name("/Text")
        assert keep.IRT.objgen == original_parent.objgen
    assert source.read_bytes() == before


@pytest.mark.parametrize("qualified", [False, True])
def test_non_strict_import_binds_new_forward_reply_chain_to_existing_stamp(tmp_path, qualified):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    replayed = tmp_path / "replayed.pdf"
    _pdf(source, with_comments=True)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Annots = Array([pdf.pages[0].Annots[2]])
        if not qualified:
            del pdf.pages[1].obj["/Annots"]
        pdf.save(source)
    before = source.read_bytes()
    qualifier = 'lpdf:parent-page="0"' if qualified else ""
    xml = _xfdf(f"""
        <text page="0" name="nested" rect="10,20,30,40" inreplyto="new">
            <contents>Nested reply</contents>
        </text>
        <text page="0" name="new" rect="10,20,30,40" inreplyto="parent" {qualifier}>
            <contents>New reply</contents>
        </text>
        <stamp page="0" name="parent" rect="150,150,180,180">
            <contents>Unimported echoed stamp body</contents>
        </stamp>
    """)
    command = {"path": str(source), "xfdf_xml": xml, "output_path": str(output)}
    with pytest.raises(XfdfRefusal, match="UNSUPPORTED_ANNOTATION"):
        import_xfdf(command)
    assert not output.exists()

    result = import_xfdf({**command, "strict": False})
    assert result["importedCount"] == 2
    assert result["unsupported"] == [{"tag": "stamp", "name": "parent", "page": "0"}]
    output_bytes = output.read_bytes()
    replay = import_xfdf({**command, "path": str(output), "output_path": str(replayed), "strict": False})
    assert replay["importedCount"] == 0
    assert replay["skippedDuplicatesCount"] == 2
    assert replay["unsupported"] == result["unsupported"]
    for path in (output, replayed):
        with pikepdf.open(path) as pdf:
            stamp, nested, reply = pdf.pages[0].Annots
            assert stamp.Subtype == Name("/Stamp")
            assert str(stamp.Contents) == "parent"
            assert list(stamp.Rect) == [10, 20, 30, 40]
            assert str(nested.NM) == "nested" and str(reply.NM) == "new"
            assert nested.IRT.objgen == reply.objgen
            assert reply.IRT.objgen == stamp.objgen
            if qualified:
                assert reply.IRT.objgen != pdf.pages[1].Annots[1].objgen
    assert output.read_bytes() == output_bytes
    assert source.read_bytes() == before


@pytest.mark.parametrize("shape", [
    "multiple-objects", "multiple-placements", "direct", "wrong-stamp-page", "multiple-echoes",
])
def test_existing_stamp_reply_parent_must_have_one_exact_indirect_placement(tmp_path, shape):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source, with_comments=True)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        stamp = pdf.pages[0].Annots[2]
        page = "0"
        if shape == "multiple-objects":
            other = pdf.make_indirect(Dictionary(stamp))
            pdf.pages[0].Annots = Array([stamp, other])
        elif shape == "multiple-placements":
            pdf.pages[0].Annots = Array([stamp])
            pdf.pages[1].Annots.append(stamp)
        elif shape == "direct":
            pdf.pages[0].Annots = Array([Dictionary(stamp)])
        else:
            pdf.pages[0].Annots = Array([stamp])
            if shape == "wrong-stamp-page":
                page = "1"
        pdf.save(source)
    before = source.read_bytes()
    extra = '<sound page="0" name="parent"/>' if shape == "multiple-echoes" else ""
    xml = _xfdf(f"""
        <stamp page="{page}" name="parent" rect="10,20,30,40"/>
        <text page="0" name="new" rect="10,20,30,40" inreplyto="parent" lpdf:parent-page="{page}"/>
        {extra}
    """)
    command = {"path": str(source), "xfdf_xml": xml, "output_path": str(output), "strict": False}
    if shape == "wrong-stamp-page":
        result = import_xfdf(command)
        assert result["importedCount"] == 0
        assert result["unsupportedCount"] == 2
        with pikepdf.open(output) as pdf:
            assert len(pdf.pages[0].Annots) == 1
    else:
        with pytest.raises(XfdfRefusal, match="UNRESOLVED_REPLY"):
            import_xfdf(command)
        assert not output.exists()
    assert source.read_bytes() == before


def test_long_forward_chain_omits_all_descendants_without_recursion(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "output.pdf"
    _pdf(source)
    chain = [
        f'<text page="0" name="node-{i}" rect="10,20,30,40" inreplyto="node-{i - 1}"/>'
        for i in range(1200, 0, -1)
    ]
    xml = _xfdf("".join(chain) + '<stamp page="0" name="node-0" rect="10,20,30,40"/>')
    result = import_xfdf({
        "path": str(source), "xfdf_xml": xml, "output_path": str(output), "strict": False,
    })
    assert result["importedCount"] == 0
    assert result["unsupportedCount"] == 1201
    assert all(item.get("reason") == "unsupported-reply-parent"
               for item in result["unsupported"] if item["tag"] == "text")
    with pikepdf.open(output) as pdf:
        assert all("/Annots" not in page.obj for page in pdf.pages)
