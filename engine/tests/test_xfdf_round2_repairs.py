"""Round 2 regression tests for XFDF comment exchange (XF-7, XF-8, XF-9, XF-10)."""

from __future__ import annotations

from pathlib import Path

from lxml import etree
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine.comment_status_copy import read_comment_statuses, set_comment_status_copy
from workpaper_engine.xfdf_exchange import IDENTITY_NS, XfdfRefusal, export_xfdf, import_xfdf

XFDF_NS = "http://ns.adobe.com/xfdf/"


def _blank_pdf(path: Path, pages: int = 1) -> Path:
    with pikepdf.Pdf.new() as pdf:
        for _ in range(pages):
            pdf.add_blank_page(page_size=(612, 792))
        pdf.save(path)
    return path


# ---- XF-7: Three-way origin (unknown / ledgerpdf / imported) in ONE file ----

def test_xf7_one_file_distinguishes_unknown_ledgerpdf_and_imported(tmp_path: Path):
    base = tmp_path / "base_acrobat.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        parent = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Check footing", T="Preparer", NM="p-1", P=pg.obj,
        ))
        # Acrobat-style unmarked Review status reply
        acrobat_status = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            IRT=parent, RT=Name("/R"), StateModel="Review", State="Rejected",
            T="Outside Person", M="D:20261220090000Z", NM="acrobat-status-1",
            Contents="Rejected set by Outside Person", P=pg.obj,
        ))
        pg.obj[Name("/Annots")] = Array([parent, acrobat_status])
        pdf.save(base)

    # Add a LedgerPDF-recorded status reply (human)
    with_lpdf = tmp_path / "with_lpdf.pdf"
    lpdf_res = set_comment_status_copy({
        "path": str(base),
        "output_path": str(with_lpdf),
        "page_index": 0,
        "parent_name": "p-1",
        "status": "Completed",
        "author": "Local Reviewer",
        "actor_kind": "human",
    })
    lpdf_nm = lpdf_res["statusAnnotationName"]

    # Import an XFDF status reply that tries to forge a LedgerPDF origin marker
    imp_xfdf = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<xfdf xmlns="{XFDF_NS}" xmlns:lpdf="{IDENTITY_NS}"><annots>'
        '<text page="0" name="imp-status-1" inreplyto="p-1" replyType="reply" '
        'rect="72,700,92,720" title="External Importer" date="D:20991231235959Z" '
        'statemodel="Review" state="Accepted" '
        'lpdf:origin="ledgerpdf" lpdf:recorded-by="person">'
        '<contents>Accepted via XFDF</contents></text>'
        '</annots></xfdf>'
    )
    final_pdf = tmp_path / "all_three.pdf"
    import_xfdf({
        "path": str(with_lpdf),
        "xfdf_xml": imp_xfdf,
        "output_path": str(final_pdf),
        "actor_kind": "agent",
    })

    st = read_comment_statuses({"path": str(final_pdf)})
    by_nm = {e["name"]: e for e in st["historyByParent"]["p-1"]}

    # 1. Acrobat-style unmarked status -> unknown
    assert by_nm["acrobat-status-1"]["origin"] == "unknown"
    assert by_nm["acrobat-status-1"]["imported"] is False
    assert by_nm["acrobat-status-1"]["importedBy"] is None
    assert by_nm["acrobat-status-1"]["recordedBy"] is None

    # 2. LedgerPDF status -> ledgerpdf with recordedBy="person"
    assert by_nm[lpdf_nm]["origin"] == "ledgerpdf"
    assert by_nm[lpdf_nm]["imported"] is False
    assert by_nm[lpdf_nm]["importedBy"] is None
    assert by_nm[lpdf_nm]["recordedBy"] == "person"

    # 3. Imported XFDF status -> imported with importedBy="agent" (never ledgerpdf)
    assert by_nm["imp-status-1"]["origin"] == "imported"
    assert by_nm["imp-status-1"]["imported"] is True
    assert by_nm["imp-status-1"]["importedBy"] == "agent"
    assert by_nm["imp-status-1"]["recordedBy"] is None

    # Verify latestStatusMetaByParent matches the latest reply (imp-status-1)
    meta = st["latestStatusMetaByParent"]["p-1"]
    assert meta["origin"] == "imported"
    assert meta["importedBy"] == "agent"
    assert meta["recordedBy"] is None

    # Verify XFDF import did NOT create /LedgerPDFReviewDecision on imp-status-1
    with pikepdf.open(final_pdf) as pdf:
        by_obj = {str(a.get("/NM", "")): a for a in pdf.pages[0].obj["/Annots"]}
        assert "/LedgerPDFReviewDecision" not in by_obj["imp-status-1"]
        assert "/LedgerPDFReviewDecision" in by_obj[lpdf_nm]
        assert "/LedgerPDFReviewDecision" not in by_obj["acrobat-status-1"]


# ---- XF-8: Line endings (head, tail), width, duplicate conflicts, uncarried styles ----

def test_xf8_line_endings_and_width_round_trip_and_conflict(tmp_path: Path):
    src = tmp_path / "arrow_line.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        line_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Line"),
            Rect=Array([70, 648, 243, 712]),
            L=Array([72, 650, 240, 710]),
            LE=Array([Name("/OpenArrow"), Name("/ClosedArrow")]),
            BS=Dictionary(W=2.5),
            NM="arrow-1",
            T="Alice",
            Contents="Directional callout",
            P=pg.obj,
        ))
        pg.obj[Name("/Annots")] = Array([line_annot])
        pdf.save(src)

    exp = export_xfdf({"path": str(src)})
    assert exp["exportedCount"] == 1
    assert exp["warningCount"] == 0
    root = etree.fromstring(exp["xfdfXml"].encode("utf-8"))
    el = root.find(f".//{{{XFDF_NS}}}line")
    assert el is not None
    assert el.get("head") == "OpenArrow"
    assert el.get("tail") == "ClosedArrow"
    assert el.get("width") == "2.5"

    blank = _blank_pdf(tmp_path / "blank_target.pdf")
    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(blank), "xfdf_xml": exp["xfdfXml"], "output_path": str(imp1)})
    assert r1["importedCount"] == 1
    with pikepdf.open(imp1) as pdf:
        a = pdf.pages[0].obj["/Annots"][0]
        assert [str(v) for v in a["/LE"]] == ["/OpenArrow", "/ClosedArrow"]
        assert abs(float(a["/BS"]["/W"]) - 2.5) < 0.001

    # Replay identical -> 0 added
    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_xml": exp["xfdfXml"], "output_path": str(imp2)})
    assert r2["importedCount"] == 0
    assert r2["skippedDuplicatesCount"] == 1

    # Changed head, tail, and width must each raise IDENTITY_CONFLICT
    for old, new in [
        ('head="OpenArrow"', 'head="Diamond"'),
        ('tail="ClosedArrow"', 'tail="None"'),
        ('width="2.5"', 'width="4"'),
    ]:
        bad_xml = exp["xfdfXml"].replace(old, new)
        with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
            import_xfdf({"path": str(imp1), "xfdf_xml": bad_xml, "output_path": str(tmp_path / "conflict.pdf")})


@pytest.mark.parametrize("bad_attr", ['head="BogusArrow"', 'tail="Invalid"', 'width="-1"', 'width="abc"'])
def test_xf8_invalid_line_style_refused(tmp_path: Path, bad_attr: str):
    src = _blank_pdf(tmp_path / "blank.pdf")
    xml = (
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        f'<line page="0" name="l1" rect="0,0,50,50" start="0,0" end="40,40" {bad_attr}/>'
        '</annots></xfdf>'
    )
    with pytest.raises(XfdfRefusal, match="INVALID_GEOMETRY"):
        import_xfdf({"path": str(src), "xfdf_xml": xml, "output_path": str(tmp_path / "bad.pdf")})


def test_xf8_reports_uncarried_leader_lines_and_caption(tmp_path: Path):
    src = tmp_path / "leader.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Line"), Rect=Array([10, 10, 100, 100]),
            L=Array([10, 10, 90, 90]), LL=18, LLE=6, Cap=True, NM="leader-1", P=pg.obj,
        ))])
        pdf.save(src)

    exp = export_xfdf({"path": str(src)})
    assert exp["warningCount"] == 1
    assert exp["warnings"][0]["reason"] == "unsupported-line-style"
    assert "/LL" in exp["warnings"][0]["unsupportedStyles"]

    blank = _blank_pdf(tmp_path / "blank.pdf")
    imp_xml = (
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        '<line page="0" name="leader-imp" rect="10,10,100,100" start="10,10" end="90,90" '
        'leaderLength="18" caption="yes"/>'
        '</annots></xfdf>'
    )
    imp = import_xfdf({"path": str(blank), "xfdf_xml": imp_xml, "output_path": str(tmp_path / "imp.pdf")})
    assert imp["warningCount"] == 1
    assert imp["warnings"][0]["reason"] == "unsupported-line-style"
    assert "leaderLength" in imp["warnings"][0]["unsupportedStyles"]


# ---- XF-9: Refuse importing a new comment onto a page sharing /Annots even when all existing are named ----

def test_xf9_refuses_adding_comment_to_shared_annots_even_when_all_named(tmp_path: Path):
    src = tmp_path / "shared_named.pdf"
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page(page_size=(612, 792))
        p1 = pdf.add_blank_page(page_size=(612, 792))
        named = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 700, 92, 720]),
            Contents="Named existing note", T="Alice", NM="named-1", P=p0.obj,
        ))
        shared = pdf.make_indirect(Array([named]))
        p0.obj[Name("/Annots")] = shared
        p1.obj[Name("/Annots")] = shared
        pdf.save(src)

    out = tmp_path / "should_refuse.pdf"
    xfdf = (
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        '<text page="0" name="brand-new" rect="120,600,140,620"><contents>New</contents></text>'
        '</annots></xfdf>'
    )
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({"path": str(src), "xfdf_xml": xfdf, "output_path": str(out)})
    assert not out.exists()


# ---- XF-10: /Perms and SigFlags append-only bit (2), allowing SigFlags==1 unsigned placeholder ----

def test_xf10_refuses_perms_and_sigflags_append_only_allows_sigflags_1_unsigned(tmp_path: Path):
    xfdf = f'<xfdf xmlns="{XFDF_NS}"><annots><text page="0" name="n1" rect="10,10,30,30"><contents>ok</contents></text></annots></xfdf>'

    # /Perms without /AcroForm
    perms_pdf = tmp_path / "perms.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=Dictionary(Type=Name("/Sig")))
        pdf.save(perms_pdf)
    with pytest.raises(XfdfRefusal, match="SIGNED_PDF"):
        import_xfdf({"path": str(perms_pdf), "xfdf_xml": xfdf, "output_path": str(tmp_path / "o1.pdf")})

    # SigFlags = 3 (and 2) with empty /Fields
    for sf in (2, 3):
        sf_pdf = tmp_path / f"sf_{sf}.pdf"
        with pikepdf.Pdf.new() as pdf:
            pdf.add_blank_page(page_size=(612, 792))
            pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([]), SigFlags=sf)
            pdf.save(sf_pdf)
        with pytest.raises(XfdfRefusal, match="SIGNED_PDF"):
            import_xfdf({"path": str(sf_pdf), "xfdf_xml": xfdf, "output_path": str(tmp_path / f"o_sf_{sf}.pdf")})

    # SigFlags = 1 with unsigned placeholder only -> MUST SUCCEED
    sf1_pdf = tmp_path / "sf_1_unsigned.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        placeholder = pdf.make_indirect(Dictionary(FT=Name("/Sig"), T="UnsignedSlot"))
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([placeholder]), SigFlags=1)
        pdf.save(sf1_pdf)
    out_ok = tmp_path / "ok_sf1.pdf"
    res = import_xfdf({"path": str(sf1_pdf), "xfdf_xml": xfdf, "output_path": str(out_ok)})
    assert res["importedCount"] == 1
