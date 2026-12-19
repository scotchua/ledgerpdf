"""Tests for MK-05 offline XFDF import/export with identity, replies, statuses, Unicode, rotation, and XXE refusal."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.comment_status_copy import read_comment_statuses, set_comment_status_copy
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
