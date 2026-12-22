from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from workpaper_engine.xfdf_exchange import XfdfRefusal, import_xfdf


MODIFIED = "D:20251208121500-08'00'"
CREATED = "D:20251205081500+01'30'"
CONTENTS = "Review cutoff\r\nKeep open\rNext line"
RICH_TEXT = (
    '<body xmlns="http://www.w3.org/1999/xhtml">'
    '<p dir="ltr" style="color: #008000"><b>Review</b> cutoff</p>'
    '<p>Keep open</p><p>Next line</p></body>'
)
RESERIALIZED_RICH_TEXT = (
    '<html:body>'
    '<html:p style="color: #008000" dir="ltr"><html:b>Review</html:b> cutoff</html:p>'
    '<html:p>Keep open</html:p><html:p>Next line</html:p></html:body>'
)
XML_CONTENTS = "Review cutoff\nKeep open\nNext line"
XFA_NS = "http://www.xfa.org/schema/xfa-data/1.0/"
RICH_WITH_BLANK = (
    f'<body xmlns="http://www.w3.org/1999/xhtml" xmlns:xfa="{XFA_NS}" '
    'xfa:APIVersion="Acrobat:23.0.0"><p>Review cutoff</p><p></p><p>Keep open</p></body>'
)
ECHO_WITH_BLANK = (
    '<html:body data:APIVersion="Acrobat:23.0.0">'
    '<html:p>Review cutoff</html:p><html:p/><html:p>Keep open</html:p></html:body>'
)
PLAIN_WITH_BLANK = "Review cutoff\r\n\r\nKeep open"


def _source(path: Path, *, rich_text: str = RICH_TEXT, contents: str = CONTENTS) -> bytes:
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page()
        notes = Array([
            pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Text"), P=page.obj,
                Rect=Array([72, 710, 96, 734]), NM=name, T="Reviewer", F=12,
                M=MODIFIED, CreationDate=CREATED, Contents=contents, RC=rich_text,
            ))
            for name in ("decoy", "original")
        ])
        page.obj.Annots = notes
        pdf.save(path)
    return path.read_bytes()


def _echo(
    *,
    modified: str = MODIFIED,
    created: str = CREATED,
    contents: str | None = CONTENTS,
    rich_text: str = RICH_TEXT,
    flags: str = "NoZoom,PRINT",
) -> str:
    # Use character references for literal CR so the unmodified components can
    # be held constant while each equivalence rule is tested in isolation.
    plain = ""
    if contents is not None:
        contents = contents.replace("\r", "&#13;")
        plain = f"<contents>{contents}</contents>"
    return f"""<xfdf xmlns="http://ns.adobe.com/xfdf/" xmlns:html="http://www.w3.org/1999/xhtml"
      xmlns:unused="urn:synthetic:serialization" xmlns:data="{XFA_NS}" xml:space="preserve">
      <annots>
        <text page="0" name="original" rect="72,710,96,734" title="Reviewer"
          date="{modified}" creationdate="{created}" flags="{flags}">
          {plain}
          <contents-richtext>{rich_text}</contents-richtext>
        </text>
        <text page="0" name="reply" rect="100,710,124,734" flags="print,nozoom"
          inreplyto="original" replyType="reply"><contents>New reply</contents></text>
      </annots>
    </xfdf>"""


def _import(source: Path, output: Path, xfdf: str) -> dict:
    return import_xfdf({"path": str(source), "output_path": str(output), "xfdf_xml": xfdf})


@pytest.mark.parametrize("overrides", [
    {"contents": XML_CONTENTS},
    {"modified": "D:20251208201500Z", "created": "D:20251205064500+00'00'"},
    {"rich_text": RESERIALIZED_RICH_TEXT},
    {
        "modified": "D:20251208201500Z00'00'", "created": "D:20251205064500Z",
        "contents": XML_CONTENTS, "rich_text": RESERIALIZED_RICH_TEXT,
    },
], ids=["line-endings", "date-offsets", "xml-reserialization", "combined"])
def test_equivalent_parent_echo_keeps_original_and_adds_reply(tmp_path, overrides):
    source = tmp_path / "source.pdf"
    output = tmp_path / "merged.pdf"
    source_bytes = _source(source)

    result = _import(source, output, _echo(**overrides))

    assert (result["importedCount"], result["skippedDuplicatesCount"]) == (1, 1)
    assert source.read_bytes() == source_bytes
    with pikepdf.open(output) as pdf:
        decoy, original, reply = pdf.pages[0].Annots
        assert [str(note.NM) for note in (decoy, original, reply)] == ["decoy", "original", "reply"]
        for note in (decoy, original):
            assert (str(note.Contents), str(note.RC), str(note.M), str(note.CreationDate), note.F) == (
                CONTENTS, RICH_TEXT, MODIFIED, CREATED, 12,
            )
        assert str(reply.Contents) == "New reply"
        assert reply.F == 12
        assert reply.IRT.objgen == original.objgen != decoy.objgen
        assert reply.RT == Name("/R")

    replayed = tmp_path / "replayed.pdf"
    result = _import(output, replayed, _echo(**overrides))
    assert (result["importedCount"], result["skippedDuplicatesCount"]) == (0, 2)


@pytest.mark.parametrize("overrides", [
    {"contents": "Review cutoff\nKeep open\nNext line "},
    {"modified": "D:20251208201501Z"},
    {"modified": "D:20251208121500"},
    {"created": "D:202512050645Z"},
    {"created": "D:20251305064500Z"},
    {"rich_text": RICH_TEXT.replace(" cutoff", "cutoff")},
    {"rich_text": RICH_TEXT.replace("#008000", "#000080")},
    {"rich_text": RICH_TEXT.replace("<b>Review</b>", "<i>Review</i>")},
    {"rich_text": RICH_TEXT.replace("dir=\"ltr\"", "dir=\"rtl\"")},
    {"flags": "print"},
], ids=[
    "changed-plain-content", "different-instant", "no-timezone", "partial-date",
    "invalid-date", "inline-space", "style", "markup", "direction", "flag-bits",
])
def test_different_parent_payload_is_still_a_conflict(tmp_path, overrides):
    source = tmp_path / "source.pdf"
    output = tmp_path / "merged.pdf"
    source_bytes = _source(source)

    with pytest.raises(XfdfRefusal, match="XFDF_IDENTITY_CONFLICT"):
        _import(source, output, _echo(**overrides))

    assert source.read_bytes() == source_bytes
    assert not output.exists()


def test_pdf_rich_text_dtd_is_not_used_to_match_a_replay(tmp_path):
    source = tmp_path / "source.pdf"
    output = tmp_path / "merged.pdf"
    rich_text = (
        '<!DOCTYPE body [<!ENTITY label "Review">]>'
        + RICH_TEXT.replace(">Review<", ">&label;<")
    )
    source_bytes = _source(source, rich_text=rich_text)

    with pytest.raises(XfdfRefusal, match="XFDF_IDENTITY_CONFLICT"):
        _import(source, output, _echo())

    assert source.read_bytes() == source_bytes
    assert not output.exists()


@pytest.mark.parametrize(("prolog", "contents"), [
    ('<?xml version="1.0"?>', PLAIN_WITH_BLANK),
    ("\ufeff \n<?xml version='1.0' encoding='UTF-16' standalone='no'?>\n", PLAIN_WITH_BLANK),
    ("", None),
    (' \ufeff\n<?xml version="1.0" encoding="UTF-8"?>\n', None),
], ids=["declaration", "bom-and-encoding", "rich-only", "combined"])
def test_rich_parent_echo_preserves_blank_plain_lines_and_reply(tmp_path, prolog, contents):
    source = tmp_path / "source.pdf"
    output = tmp_path / "merged.pdf"
    replayed = tmp_path / "replayed.pdf"
    stored_rich = prolog + RICH_WITH_BLANK
    original_bytes = _source(source, rich_text=stored_rich, contents=PLAIN_WITH_BLANK)
    xfdf = _echo(contents=contents, rich_text=ECHO_WITH_BLANK)

    result = _import(source, output, xfdf)
    assert (result["importedCount"], result["skippedDuplicatesCount"]) == (1, 1)
    result = _import(output, replayed, xfdf)
    assert (result["importedCount"], result["skippedDuplicatesCount"]) == (0, 2)

    for path in (output, replayed):
        with pikepdf.open(path) as pdf:
            decoy, original, reply = pdf.pages[0].Annots
            assert str(original.Contents) == PLAIN_WITH_BLANK
            assert str(original.RC) == stored_rich
            assert original.F == reply.F == 12
            assert reply.IRT.objgen == original.objgen != decoy.objgen
            assert reply.RT == Name("/R")
    assert source.read_bytes() == original_bytes


@pytest.mark.parametrize(("prolog", "contents", "rich_text"), [
    ('<?xml version="1.0"?>', "Review cutoff\nKeep open", ECHO_WITH_BLANK),
    ('<?xml version="1.0"?>', "", ECHO_WITH_BLANK),
    ('<?xml version="1.0"?>', None, ECHO_WITH_BLANK.replace("23.0.0", "24.0.0")),
    ('<?xml version="1.0"?>', None, ECHO_WITH_BLANK.replace("<html:p/>", "")),
    ('<?xml version="1.0"?><!DOCTYPE body SYSTEM "urn:offline:unresolved">', None, ECHO_WITH_BLANK),
    ('<?xml version="1.0" invalid="yes"?>', None, ECHO_WITH_BLANK),
], ids=["explicit-plain-edit", "explicit-empty", "xfa-value", "paragraph", "doctype", "malformed-declaration"])
def test_rich_parent_echo_refuses_real_changes_and_unsafe_prolog(tmp_path, prolog, contents, rich_text):
    source = tmp_path / "source.pdf"
    output = tmp_path / "merged.pdf"
    original_bytes = _source(source, rich_text=prolog + RICH_WITH_BLANK, contents=PLAIN_WITH_BLANK)

    with pytest.raises(XfdfRefusal, match="XFDF_IDENTITY_CONFLICT"):
        _import(source, output, _echo(contents=contents, rich_text=rich_text))

    assert not output.exists()
    assert source.read_bytes() == original_bytes
