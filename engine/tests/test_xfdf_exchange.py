"""Tests for MK-05 offline XFDF import/export with identity, replies, statuses, Unicode, rotation, and XXE refusal."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.comment_status_copy import read_comment_statuses, set_comment_status_copy
from workpaper_engine.source_comments import source_comments
from workpaper_engine.xfdf_exchange import XfdfRefusal, export_xfdf, import_xfdf


def _make_rich_comment_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, "Page 1 comments corpus")
    c.showPage()
    c.drawString(72, 720, "Page 2 rotated 90 comments corpus")
    c.showPage()
    c.save()

    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[1].obj[Name("/Rotate")] = 90
        p1_note1 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Duplicate review note — café €100", T="Reviewer 日本語", NM="dup-nm-1", P=pdf.pages[0].obj,
        ))
        p1_note2 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([120, 700, 140, 720]),
            Contents="Duplicate review note — café €100", T="Reviewer 2", NM="dup-nm-2", P=pdf.pages[0].obj,
        ))
        reply = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([78, 694, 98, 714]),
            Contents="Confirmed — open $250 exception remains", T="Preparer", NM="reply-nm-1",
            IRT=p1_note1, RT=Name("/R"), P=pdf.pages[0].obj,
        ))
        p2_note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([100, 500, 120, 520]),
            Contents="Rotated page note", T="Reviewer 2", NM="rot-nm-1", P=pdf.pages[1].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([p1_note1, p1_note2, reply])
        pdf.pages[1].obj[Name("/Annots")] = Array([p2_note])
        pdf.save(path)


def test_xfdf_round_trip_unicode_duplicates_rotation_status_and_idempotent_reimport(tmp_path: Path):
    src = tmp_path / "src.pdf"
    with_status = tmp_path / "with_status.pdf"
    xfdf = tmp_path / "comments.xfdf"
    target = tmp_path / "blank_target.pdf"
    imported1 = tmp_path / "imported1.pdf"
    imported2 = tmp_path / "imported2.pdf"

    _make_rich_comment_pdf(src)
    set_comment_status_copy({
        "path": str(src), "output_path": str(with_status),
        "page_index": 0, "parent_name": "dup-nm-1",
        "status": "Accepted", "author": "Manager A",
    })

    exp = export_xfdf({"path": str(with_status), "output_path": str(xfdf)})
    assert exp["exportedCount"] == 5  # 2 dup + 1 reply + 1 rotated + 1 status reply
    assert exp["unsupportedCount"] == 0

    # Create blank target PDF with matching 2 pages
    c = canvas.Canvas(str(target), pagesize=letter)
    c.drawString(72, 720, "Target p1")
    c.showPage()
    c.drawString(72, 720, "Target p2")
    c.showPage()
    c.save()

    imp1 = import_xfdf({"path": str(target), "xfdf_path": str(xfdf), "output_path": str(imported1)})
    assert imp1["importedCount"] == 5
    assert imp1["skippedDuplicatesCount"] == 0

    # Repeat import MUST be idempotent (0 new, 5 skipped duplicates)
    imp2 = import_xfdf({"path": str(imported1), "xfdf_path": str(xfdf), "output_path": str(imported2)})
    assert imp2["importedCount"] == 0
    assert imp2["skippedDuplicatesCount"] == 5

    # Verify Unicode, distinct duplicates, /IRT reply link, and Review status survived
    statuses = read_comment_statuses({"path": str(imported2)})
    assert statuses["latestStatusByParent"]["dup-nm-1"] == "Accepted"
    with pikepdf.open(imported2) as pdf:
        p1_annots = pdf.pages[0].obj["/Annots"]
        names = [str(a["/NM"]) for a in p1_annots]
        assert "dup-nm-1" in names and "dup-nm-2" in names and "reply-nm-1" in names
        n1 = next(a for a in p1_annots if str(a["/NM"]) == "dup-nm-1")
        assert "café €100" in str(n1["/Contents"])
        assert "日本語" in str(n1["/T"])
        rep = next(a for a in p1_annots if str(a["/NM"]) == "reply-nm-1")
        assert rep["/IRT"].objgen == n1.objgen


@pytest.mark.parametrize("has_reply", [False, True])
@pytest.mark.parametrize("parent_name", [None, "   "])
def test_reimport_after_status_copy_preserves_unnamed_parent_and_history(
    tmp_path: Path, parent_name: str | None, has_reply: bool,
):
    source = tmp_path / "source.pdf"
    _make_rich_comment_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        first, second, reply = pdf.pages[0].Annots
        if parent_name is None:
            del first["/NM"]
        else:
            first.NM = parent_name
        pdf.pages[0].Annots = Array([second, first, reply] if has_reply else [second, first])
        pdf.save(source)

    original_bytes = source.read_bytes()
    xfdf = tmp_path / "original.xfdf"
    exported_count = 4 if has_reply else 3
    assert export_xfdf({"path": str(source), "output_path": str(xfdf)})["exportedCount"] == exported_count
    notes = etree.parse(str(xfdf)).getroot().find("{*}annots")
    exported_parent = notes[1].get("name")
    if has_reply:
        assert notes[2].get("inreplyto") == exported_parent

    status_copy = tmp_path / "status.pdf"
    listing = source_comments({
        "path": str(source), "pages": [0], "expected_sha256": sha256(original_bytes).hexdigest(),
    })
    parent = next(row for row in listing["pages"][0]["rows"] if row["slot"] == 1)
    set_comment_status_copy({
        "path": str(source), "output_path": str(status_copy),
        "page_index": 0, "parent_id": parent["id"],
        "status": "Accepted", "author": "Synthetic reviewer",
    })

    reopened = tmp_path / "reopened.pdf"
    result = import_xfdf({"path": str(status_copy), "xfdf_path": str(xfdf), "output_path": str(reopened)})
    assert result["importedCount"] == 0
    assert result["skippedDuplicatesCount"] == exported_count
    with pikepdf.open(reopened) as pdf:
        other, parent, *replies = pdf.pages[0].Annots
        assert str(other.NM) == "dup-nm-2"
        assert str(parent.NM) == exported_parent
        assert len(replies) == (2 if has_reply else 1)
        assert all(reply.IRT.objgen == parent.objgen for reply in replies)

    statuses = read_comment_statuses({"path": str(reopened)})
    assert statuses["latestStatusByParent"] == {exported_parent: "Accepted"}
    entry, = statuses["historyByParent"][exported_parent]
    assert (entry["parentSlot"], entry["state"], entry["author"]) == (1, "Accepted", "Synthetic reviewer")
    assert source.read_bytes() == original_bytes


def test_xfdf_refuses_xxe_doctype_and_unsupported_annotations(tmp_path: Path):
    src = tmp_path / "src.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.drawString(72, 720, "Clean")
    c.save()

    xxe = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><xfdf xmlns="http://ns.adobe.com/xfdf/"><annots/></xfdf>'
    with pytest.raises(XfdfRefusal, match="UNSAFE_XML"):
        import_xfdf({"path": str(src), "xfdf_xml": xxe, "output_path": str(tmp_path / "o1.pdf")})

    bad_annot = '<?xml version="1.0"?><xfdf xmlns="http://ns.adobe.com/xfdf/"><annots><sound page="0" name="s1" rect="10,10,30,30"/></annots></xfdf>'
    with pytest.raises(XfdfRefusal, match="UNSUPPORTED_ANNOTATION"):
        import_xfdf({"path": str(src), "xfdf_xml": bad_annot, "output_path": str(tmp_path / "o2.pdf"), "strict": True})
    assert not (tmp_path / "o2.pdf").exists()


def test_export_xfdf_refuses_source_overwrite_and_existing_output(tmp_path: Path):
    """LPDF-DP-6: export_xfdf must refuse overwriting source PDF or any existing output file."""
    src = tmp_path / "src.pdf"
    _make_rich_comment_pdf(src)
    src_bytes = src.read_bytes()

    with pytest.raises(XfdfRefusal, match="OVERWRITE_REFUSED"):
        export_xfdf({"path": str(src), "output_path": str(src)})
    assert src.read_bytes() == src_bytes

    existing = tmp_path / "already_exists.xfdf"
    existing.write_text("keep-me", encoding="utf-8")
    with pytest.raises(XfdfRefusal, match="OUTPUT_EXISTS"):
        export_xfdf({"path": str(src), "output_path": str(existing)})
    assert existing.read_text(encoding="utf-8") == "keep-me"


def test_import_xfdf_acrobat_contents_richtext(tmp_path: Path):
    """LPDF-DP-13: Import must extract plain text from <contents-richtext> for /Contents and keep /RC."""
    src = tmp_path / "target.pdf"
    out = tmp_path / "imported_rc.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.drawString(72, 720, "Target page")
    c.save()

    acrobat_xfdf = """<?xml version="1.0" encoding="UTF-8"?>
<xfdf xmlns="http://ns.adobe.com/xfdf/" xml:space="preserve">
  <annots>
    <text page="0" name="acro-rt-1" rect="72,680,92,700" title="Synthetic Reviewer">
      <contents-richtext>
        <body xmlns="http://www.w3.org/1999/xhtml" xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/" xfa:APIVersion="Acrobat:23.0.0">
          <p dir="ltr"><span>Verify <b>cutoff</b> date</span></p>
        </body>
      </contents-richtext>
    </text>
  </annots>
</xfdf>"""

    res = import_xfdf({"path": str(src), "xfdf_xml": acrobat_xfdf, "output_path": str(out)})
    assert res["importedCount"] == 1
    with pikepdf.open(out) as pdf:
        annot = pdf.pages[0].obj["/Annots"][0]
        assert str(annot["/Contents"]) == "Verify cutoff date"
        assert "/RC" in annot
        rc = str(annot["/RC"])
        assert "<body" in rc and "<b>cutoff</b>" in rc


def _inventory(path: Path) -> tuple:
    with pikepdf.open(path) as pdf:
        targets = {
            annot.objgen: (page_idx, slot)
            for page_idx, page in enumerate(pdf.pages)
            for slot, annot in enumerate(page.obj.get("/Annots", []))
        }
        return tuple(
            (int(page.obj.get("/Rotate", 0)), tuple(
                (
                    str(annot.Subtype), tuple(annot.Rect), str(annot.Contents), str(annot.T),
                    str(annot.get("/State", "")), str(annot.get("/RT", "")),
                    targets[annot.IRT.objgen] if "/IRT" in annot else None,
                )
                for annot in page.obj.get("/Annots", [])
            ))
            for page in pdf.pages
        )


@pytest.mark.parametrize("mode", ["distinct", "unnamed", "repeated"])
@pytest.mark.parametrize("target_kind", ["original", "blank"])
def test_annotation_identities_and_reply_objects_survive_replay(tmp_path: Path, mode: str, target_kind: str):
    original = tmp_path / "original.pdf"
    _make_rich_comment_pdf(original)
    with pikepdf.open(original, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Annots[0].Rect = pikepdf.Object.parse(b"[72.12345678 700 92 720]")
        if mode == "unnamed":
            del pdf.pages[0].Annots[0]["/NM"]
        elif mode == "repeated":
            pdf.pages[1].Annots[0].NM = "dup-nm-1"
        pdf.save(original)

    source = original
    if mode != "unnamed":
        for page_idx, decision in enumerate(("Accepted", "Rejected")):
            updated = tmp_path / f"{decision}.pdf"
            set_comment_status_copy({
                "path": str(source), "output_path": str(updated), "page_index": page_idx,
                "parent_name": "rot-nm-1" if page_idx and mode == "distinct" else "dup-nm-1",
                "status": decision, "author": "Reviewer 日本語",
            })
            source = updated
        result = read_comment_statuses({"path": str(source)})
        history = {entries[0]["parentPageIndex"]: entries for entries in result["historyByParent"].values()}
        assert [[entry["state"] for entry in history[page]] for page in (0, 1)] == [["Accepted"], ["Rejected"]]
        assert history[0][0]["parentId"] != history[1][0]["parentId"]
        assert sorted(result["latestStatusByParent"].values()) == ["Accepted", "Rejected"]

    xfdf = tmp_path / "comments.xfdf"
    assert export_xfdf({"path": str(source), "output_path": str(xfdf)})["exportedCount"] == (4 if mode == "unnamed" else 6)
    expected = _inventory(source)
    target = original
    if target_kind == "blank":
        target = tmp_path / "blank.pdf"
        with pikepdf.open(original) as pdf:
            for page in pdf.pages:
                del page.obj["/Annots"]
            pdf.save(target)
    originals = {path: sha256(path.read_bytes()).hexdigest() for path in (original, source, target, xfdf)}
    first_import_count = sum(len(rows) for _, rows in expected)
    if target_kind == "original":
        first_import_count -= 4
    for attempt in range(2):
        output = tmp_path / f"imported-{attempt}.pdf"
        result = import_xfdf({"path": str(target), "xfdf_path": str(xfdf), "output_path": str(output)})
        assert _inventory(output) == expected
        assert result["importedCount"] == (0 if attempt else first_import_count)
        target = output
    assert all(sha256(path.read_bytes()).hexdigest() == checksum for path, checksum in originals.items())


def test_resolves_a_unique_cross_page_parent_in_standard_xfdf(tmp_path: Path):
    source = tmp_path / "original.pdf"
    _make_rich_comment_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Annots[2].IRT = pdf.pages[1].Annots[0]
        pdf.save(source)
    target = tmp_path / "blank.pdf"
    with pikepdf.open(source) as pdf:
        for page in pdf.pages:
            del page.obj["/Annots"]
        pdf.save(target)

    document = export_xfdf({"path": str(source)})["xfdfXml"]
    assert 'inreplyto="rot-nm-1"' in document
    assert "parent-page" not in document
    output = tmp_path / "imported.pdf"
    import_xfdf({"path": str(target), "xfdf_xml": document, "output_path": str(output)})
    assert _inventory(output) == _inventory(source)


def test_export_refuses_ambiguous_same_page_names(tmp_path: Path):
    source = tmp_path / "original.pdf"
    _make_rich_comment_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Annots[1].NM = "dup-nm-1"
        pdf.save(source)
    before = sha256(source.read_bytes()).hexdigest()
    xfdf = tmp_path / "refused.xfdf"
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        export_xfdf({"path": str(source), "output_path": str(xfdf)})
    assert not xfdf.exists()
    assert sha256(source.read_bytes()).hexdigest() == before


def test_exchange_refuses_multiple_placements_of_an_indirect_annotation(tmp_path: Path):
    source = tmp_path / "original.pdf"
    _make_rich_comment_pdf(source)
    standard = export_xfdf({"path": str(source)})["xfdfXml"]
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[1].Annots.append(pdf.pages[0].Annots[0])
        pdf.save(source)
    before = sha256(source.read_bytes()).hexdigest()
    xfdf = tmp_path / "refused.xfdf"
    output = tmp_path / "refused.pdf"
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        export_xfdf({"path": str(source), "output_path": str(xfdf)})
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({"path": str(source), "xfdf_xml": standard, "output_path": str(output)})
    assert not xfdf.exists() and not output.exists()
    assert sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("change,code", [
    ("body", "IDENTITY_CONFLICT"),
    ("parent", "IDENTITY_CONFLICT"),
    ("unqualified", "UNRESOLVED_REPLY"),
    ("missing", "UNRESOLVED_REPLY"),
    ("duplicate", "IDENTITY_CONFLICT"),
])
def test_import_refuses_a_changed_or_unresolved_identity_without_output(tmp_path: Path, change: str, code: str):
    source = tmp_path / "original.pdf"
    _make_rich_comment_pdf(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.pages[1].Annots[0].NM = "dup-nm-1"
        pdf.save(source)
    document = etree.fromstring(export_xfdf({"path": str(source)})["xfdfXml"].encode())
    annots = document.find("{http://ns.adobe.com/xfdf/}annots")
    parent_page = "{urn:ledgerpdf:xfdf:identity:1}parent-page"
    if change == "body":
        annots[0][0].text = "Revised evidence"
    elif change == "parent":
        annots[2].set(parent_page, "1")
    elif change == "unqualified":
        del annots[2].attrib[parent_page]
    elif change == "missing":
        annots[2].set("inreplyto", "missing-note")
    else:
        annots.append(etree.fromstring(etree.tostring(annots[0])))
    xfdf = tmp_path / "conflict.xfdf"
    xfdf.write_bytes(etree.tostring(document))
    before = [sha256(path.read_bytes()).hexdigest() for path in (source, xfdf)]
    output = tmp_path / "refused.pdf"
    with pytest.raises(XfdfRefusal, match=code):
        import_xfdf({"path": str(source), "xfdf_path": str(xfdf), "output_path": str(output)})
    assert not output.exists()
    assert before == [sha256(path.read_bytes()).hexdigest() for path in (source, xfdf)]
