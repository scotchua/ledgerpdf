"""Round 1 regression tests for XFDF comment exchange (XF-1 through XF-6)."""

from __future__ import annotations

from io import BytesIO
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


def _shared_annots_direct_unnamed_pdf(path: Path) -> Path:
    """Two pages referencing the same indirect /Annots Array holding a direct unnamed /Text note."""
    with pikepdf.Pdf.new() as pdf:
        p0 = pdf.add_blank_page(page_size=(612, 792))
        p1 = pdf.add_blank_page(page_size=(612, 792))
        direct_note = Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([72, 700, 92, 720]),
            Contents="Direct unnamed note on shared array",
            T="Alice",
        )
        shared = pdf.make_indirect(Array([direct_note]))
        p0.obj[Name("/Annots")] = shared
        p1.obj[Name("/Annots")] = shared
        pdf.save(path)
    return path


# ---- XF-1: Shared indirect /Annots array containing direct unnamed note ----

def test_xf1_export_refuses_shared_annots_array_with_direct_unnamed_note(tmp_path: Path):
    src = _shared_annots_direct_unnamed_pdf(tmp_path / "shared_direct.pdf")
    out_xfdf = tmp_path / "out.xfdf"
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        export_xfdf({"path": str(src), "output_path": str(out_xfdf)})
    assert not out_xfdf.exists()


def test_xf1_import_refuses_shared_annots_array_with_direct_unnamed_note(tmp_path: Path):
    src = _shared_annots_direct_unnamed_pdf(tmp_path / "shared_direct.pdf")
    out_pdf = tmp_path / "imported.pdf"
    xfdf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        '<text page="0" name="new-note-1" rect="100,600,120,620" title="Bob">'
        '<contents>Added note</contents></text>'
        '</annots></xfdf>'
    )
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({"path": str(src), "xfdf_xml": xfdf, "output_path": str(out_pdf)})
    assert not out_pdf.exists()


# ---- XF-2: DOCTYPE / ENTITY in UTF-16, after >64 KiB comment, and allowed literal text ----

@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-16"])
def test_xf2_refuses_doctype_in_utf16(tmp_path: Path, encoding: str):
    src = _blank_pdf(tmp_path / "blank.pdf")
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<!DOCTYPE xfdf [<!ENTITY x "expanded">]>'
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        '<text page="0" name="n1" rect="10,10,30,30"><contents>&x;</contents></text>'
        '</annots></xfdf>'
    ).encode(encoding)
    xfdf_path = tmp_path / f"bad_{encoding}.xfdf"
    xfdf_path.write_bytes(xml)
    out = tmp_path / f"out_{encoding}.pdf"
    with pytest.raises(XfdfRefusal, match="UNSAFE_XML"):
        import_xfdf({"path": str(src), "xfdf_path": str(xfdf_path), "output_path": str(out)})
    assert not out.exists()


def test_xf2_refuses_doctype_after_large_comment(tmp_path: Path):
    src = _blank_pdf(tmp_path / "blank.pdf")
    padding = "A" * 70_000
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<!-- {padding} -->'
        '<!DOCTYPE xfdf [<!ENTITY x "expanded">]>'
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        '<text page="0" name="n1" rect="10,10,30,30"><contents>&x;</contents></text>'
        '</annots></xfdf>'
    ).encode("utf-8")
    xfdf_path = tmp_path / "late_doctype.xfdf"
    xfdf_path.write_bytes(xml)
    out = tmp_path / "out_late.pdf"
    with pytest.raises(XfdfRefusal, match="UNSAFE_XML"):
        import_xfdf({"path": str(src), "xfdf_path": str(xfdf_path), "output_path": str(out)})
    assert not out.exists()


def test_xf2_allows_doctype_word_in_comment_contents_and_cdata(tmp_path: Path):
    src = _blank_pdf(tmp_path / "blank.pdf")
    out = tmp_path / "allowed.pdf"
    xfdf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<xfdf xmlns="{XFDF_NS}"><annots>'
        '<text page="0" name="t1" rect="10,10,30,30">'
        '<contents>Please review DOCTYPE wording and &lt;!DOCTYPE&gt; note</contents></text>'
        '<text page="0" name="t2" rect="40,10,60,30">'
        '<contents><![CDATA[<!DOCTYPE example> inside CDATA]]></contents></text>'
        '</annots></xfdf>'
    )
    res = import_xfdf({"path": str(src), "xfdf_xml": xfdf, "output_path": str(out)})
    assert res["importedCount"] == 2


# ---- XF-3: Line /L, Ink /InkList geometry round-trip, validation, Polygon/PolyLine ----

def test_xf3_line_and_ink_geometry_round_trip_and_conflict(tmp_path: Path):
    src = tmp_path / "geom_src.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        line_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Line"),
            Rect=Array([70, 648, 243, 712]),
            L=Array([72.25, 650.5, 240.75, 710.125]),
            NM="line-1",
            T="Alice",
            Contents="Line callout",
            P=pg.obj,
        ))
        ink_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Ink"),
            Rect=Array([10, 20, 140, 140]),
            InkList=Array([
                Array([10, 20, 30.5, 40.25, 50, 60]),
                Array([100, 110, 120.75, 130.5]),
            ]),
            NM="ink-1",
            T="Bob",
            Contents="Ink signature mark",
            P=pg.obj,
        ))
        pg.obj[Name("/Annots")] = Array([line_annot, ink_annot])
        pdf.save(src)

    exp = export_xfdf({"path": str(src)})
    assert exp["exportedCount"] == 2
    assert exp["unsupportedCount"] == 0
    xml_text = exp["xfdfXml"]
    root = etree.fromstring(xml_text.encode("utf-8"))
    line_el = root.find(f".//{{{XFDF_NS}}}line")
    ink_el = root.find(f".//{{{XFDF_NS}}}ink")
    assert line_el is not None
    assert line_el.get("start") == "72.25,650.5"
    assert line_el.get("end") == "240.75,710.125"
    assert ink_el is not None
    gestures = ink_el.findall(f"{{{XFDF_NS}}}inklist/{{{XFDF_NS}}}gesture")
    assert len(gestures) == 2

    blank = _blank_pdf(tmp_path / "blank_target.pdf")
    imp1 = tmp_path / "imp1.pdf"
    r1 = import_xfdf({"path": str(blank), "xfdf_xml": xml_text, "output_path": str(imp1)})
    assert r1["importedCount"] == 2

    with pikepdf.open(imp1) as pdf:
        by_nm = {str(a["/NM"]): a for a in pdf.pages[0].obj["/Annots"]}
        got_l = [float(v) for v in by_nm["line-1"]["/L"]]
        for g, e in zip(got_l, [72.25, 650.5, 240.75, 710.125]):
            assert abs(g - e) <= 0.01
        got_ink = [[float(v) for v in st] for st in by_nm["ink-1"]["/InkList"]]
        assert len(got_ink) == 2
        for gs, es in zip(got_ink, [[10, 20, 30.5, 40.25, 50, 60], [100, 110, 120.75, 130.5]]):
            assert len(gs) == len(es)
            for g, e in zip(gs, es):
                assert abs(g - e) <= 0.01

    # Second import adds 0
    imp2 = tmp_path / "imp2.pdf"
    r2 = import_xfdf({"path": str(imp1), "xfdf_xml": xml_text, "output_path": str(imp2)})
    assert r2["importedCount"] == 0
    assert r2["skippedDuplicatesCount"] == 2

    # Changed line endpoint must raise IDENTITY_CONFLICT
    bad_line_xml = xml_text.replace('end="240.75,710.125"', 'end="250.75,710.125"')
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({"path": str(imp1), "xfdf_xml": bad_line_xml, "output_path": str(tmp_path / "conflict_line.pdf")})

    # Changed ink coordinate must raise IDENTITY_CONFLICT
    bad_ink_xml = xml_text.replace("120.75,130.5", "125.75,130.5")
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({"path": str(imp1), "xfdf_xml": bad_ink_xml, "output_path": str(tmp_path / "conflict_ink.pdf")})


@pytest.mark.parametrize("bad_xml", [
    f'<xfdf xmlns="{XFDF_NS}"><annots><line page="0" name="l1" rect="0,0,10,10" start="1,2"/></annots></xfdf>',
    f'<xfdf xmlns="{XFDF_NS}"><annots><line page="0" name="l1" rect="0,0,10,10" start="1,2,3" end="4,5"/></annots></xfdf>',
    f'<xfdf xmlns="{XFDF_NS}"><annots><ink page="0" name="i1" rect="0,0,10,10"/></annots></xfdf>',
    f'<xfdf xmlns="{XFDF_NS}"><annots><ink page="0" name="i1" rect="0,0,10,10"><inklist><gesture>1,2,3</gesture></inklist></ink></annots></xfdf>',
])
def test_xf3_invalid_geometry_refused(tmp_path: Path, bad_xml: str):
    src = _blank_pdf(tmp_path / "blank.pdf")
    out = tmp_path / "bad.pdf"
    with pytest.raises(XfdfRefusal, match="INVALID_GEOMETRY"):
        import_xfdf({"path": str(src), "xfdf_xml": bad_xml, "output_path": str(out)})
    assert not out.exists()


def test_xf3_missing_geometry_and_polygon_polyline_reported_unsupported(tmp_path: Path):
    src = tmp_path / "unsup.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Annots")] = Array([
            pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Line"), Rect=Array([10, 10, 50, 50]), NM="l-bad", P=pg.obj)),
            pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Ink"), Rect=Array([10, 10, 50, 50]), NM="i-bad", P=pg.obj)),
            pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Polygon"), Rect=Array([10, 10, 50, 50]), NM="poly-1", P=pg.obj)),
            pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/PolyLine"), Rect=Array([10, 10, 50, 50]), NM="pl-1", P=pg.obj)),
        ])
        pdf.save(src)
    exp = export_xfdf({"path": str(src)})
    assert exp["exportedCount"] == 0
    assert exp["unsupportedCount"] == 4
    subtypes = sorted(u["subtype"] for u in exp["unsupported"])
    assert subtypes == ["/Ink", "/Line", "/PolyLine", "/Polygon"]


# ---- XF-5: Nested signed fields, inherited /FT & /V, cycles, unsigned placeholder ----

@pytest.mark.parametrize("mode", ["child_ft_and_v", "inherited_ft", "inherited_ft_and_v"])
def test_xf5_refuses_nested_signed_field(tmp_path: Path, mode: str):
    src = tmp_path / f"nested_sig_{mode}.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        sig_val = pdf.make_indirect(Dictionary(Type=Name("/Sig"), Filter=Name("/Adobe.PPKLite")))
        child = Dictionary(T="ChildSig")
        parent = Dictionary(T="ParentGroup")
        if mode == "child_ft_and_v":
            child[Name("/FT")] = Name("/Sig")
            child[Name("/V")] = sig_val
        elif mode == "inherited_ft":
            parent[Name("/FT")] = Name("/Sig")
            child[Name("/V")] = sig_val
        else:
            parent[Name("/FT")] = Name("/Sig")
            parent[Name("/V")] = sig_val
        parent[Name("/Kids")] = Array([pdf.make_indirect(child)])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([pdf.make_indirect(parent)]))
        pdf.save(src)

    out = tmp_path / "should_fail.pdf"
    xfdf = f'<xfdf xmlns="{XFDF_NS}"><annots><text page="0" name="n1" rect="10,10,30,30"><contents>x</contents></text></annots></xfdf>'
    with pytest.raises(XfdfRefusal, match="SIGNED_PDF"):
        import_xfdf({"path": str(src), "xfdf_xml": xfdf, "output_path": str(out)})
    assert not out.exists()


def test_xf5_allows_cyclic_unsigned_placeholder_field(tmp_path: Path):
    src = tmp_path / "unsigned_cycle.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        parent = pdf.make_indirect(Dictionary(T="SigContainer", FT=Name("/Sig")))
        child = pdf.make_indirect(Dictionary(T="UnsignedPlaceholder"))
        parent[Name("/Kids")] = Array([child])
        child[Name("/Kids")] = Array([parent])  # cycle!
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent]))
        pdf.save(src)

    out = tmp_path / "ok.pdf"
    xfdf = f'<xfdf xmlns="{XFDF_NS}"><annots><text page="0" name="n1" rect="10,10,30,30"><contents>ok</contents></text></annots></xfdf>'
    res = import_xfdf({"path": str(src), "xfdf_xml": xfdf, "output_path": str(out)})
    assert res["importedCount"] == 1


# ---- XF-6: XML comment/PI under root + control character refusal on export ----

def test_xf6_ignores_root_comments_and_processing_instructions(tmp_path: Path):
    src = _blank_pdf(tmp_path / "blank.pdf")
    out = tmp_path / "out.pdf"
    xfdf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<xfdf xmlns="{XFDF_NS}"><!-- header comment --><?custom-pi hello?>'
        '<annots><text page="0" name="c1" rect="10,10,30,30"><contents>ok</contents></text></annots>'
        '<!-- trailing comment --></xfdf>'
    )
    res = import_xfdf({"path": str(src), "xfdf_xml": xfdf, "output_path": str(out)})
    assert res["importedCount"] == 1


@pytest.mark.parametrize("bad_char", ["\x00", "\x07"])
def test_xf6_export_control_char_raises_xfdf_refusal(tmp_path: Path, bad_char: str):
    src = tmp_path / "ctrl.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([10, 10, 30, 30]),
            NM="ctrl-1",
            Contents=f"bad{bad_char}text",
            P=pg.obj,
        ))])
        pdf.save(src)
    with pytest.raises(XfdfRefusal, match="UNEXPORTABLE_TEXT"):
        export_xfdf({"path": str(src)})


# ---- XF-4: Durable non-forgeable imported Review status marker ----

def test_xf4_imported_review_status_marker_persists_and_cannot_be_forged(tmp_path: Path):
    src = tmp_path / "parent.pdf"
    with pikepdf.Pdf.new() as pdf:
        pg = pdf.add_blank_page(page_size=(612, 792))
        p_note = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([72, 700, 92, 720]),
            Contents="Check balance",
            T="Preparer",
            NM="parent-1",
            P=pg.obj,
        ))
        pg.obj[Name("/Annots")] = Array([p_note])
        pdf.save(src)

    # First create a genuine native LedgerPDF Review decision
    native_pdf = tmp_path / "native_status.pdf"
    set_comment_status_copy({
        "path": str(src),
        "output_path": str(native_pdf),
        "page_index": 0,
        "parent_name": "parent-1",
        "status": "Completed",
        "author": "Local Reviewer",
        "actor_kind": "human",
    })
    native_statuses = read_comment_statuses({"path": str(native_pdf)})
    native_entry = native_statuses["historyByParent"]["parent-1"][0]
    assert native_entry["origin"] == "ledgerpdf"
    assert native_entry["imported"] is False
    assert native_entry["importedBy"] is None

    # Crafted XFDF tries to forge imported-review="false" and imported-by="person" while caller is agent
    forged_xfdf = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<xfdf xmlns="{XFDF_NS}" xmlns:lpdf="{IDENTITY_NS}"><annots>'
        '<text page="0" name="ext-status-agent" inreplyto="parent-1" replyType="reply" '
        'rect="72,700,92,720" title="External Reviewer" date="D:20991231235959Z" '
        'statemodel="Review" state="Accepted" '
        'lpdf:imported-review="false" lpdf:imported-by="person">'
        '<contents>Accepted externally</contents></text>'
        '</annots></xfdf>'
    )
    imp_agent = tmp_path / "imp_agent.pdf"
    r_agent = import_xfdf({
        "path": str(native_pdf),
        "xfdf_xml": forged_xfdf,
        "output_path": str(imp_agent),
        "actor_kind": "agent",
    })
    assert r_agent["importedCount"] == 1
    assert r_agent["importedBy"] == "agent"
    assert r_agent["importedReviewDecisionsCount"] == 1

    # Verify durable marker in read_comment_statuses (while native entry stays ledgerpdf)
    st_after = read_comment_statuses({"path": str(imp_agent)})
    by_nm = {e["name"]: e for e in st_after["historyByParent"]["parent-1"]}
    assert by_nm["ext-status-agent"]["origin"] == "imported"
    assert by_nm["ext-status-agent"]["imported"] is True
    assert by_nm["ext-status-agent"]["importedBy"] == "agent"
    assert by_nm["ext-status-agent"]["author"] == "External Reviewer"
    assert by_nm["ext-status-agent"]["state"] == "Accepted"
    assert by_nm["ext-status-agent"]["date"] == "D:20991231235959Z"
    assert st_after["latestStatusMetaByParent"]["parent-1"]["origin"] == "imported"
    assert st_after["latestStatusMetaByParent"]["parent-1"]["importedBy"] == "agent"

    native_nm = native_entry["name"]
    assert by_nm[native_nm]["origin"] == "ledgerpdf"
    assert by_nm[native_nm]["imported"] is False
    assert by_nm[native_nm]["importedBy"] is None

    # Export preserves imported-review marker attributes
    exp = export_xfdf({"path": str(imp_agent)})
    root = etree.fromstring(exp["xfdfXml"].encode("utf-8"))
    ext_el = next(el for el in root.findall(f".//{{{XFDF_NS}}}text") if el.get("name") == "ext-status-agent")
    assert ext_el.get(f"{{{IDENTITY_NS}}}imported-review") == "true"
    assert ext_el.get(f"{{{IDENTITY_NS}}}imported-by") == "agent"

    # Repeat import with stripped attributes adds 0 and keeps original marker intact
    clean_replay_xfdf = forged_xfdf.replace('lpdf:imported-review="false" lpdf:imported-by="person"', "")
    imp_repeat = tmp_path / "imp_repeat.pdf"
    r_rep = import_xfdf({
        "path": str(imp_agent),
        "xfdf_xml": clean_replay_xfdf,
        "output_path": str(imp_repeat),
        "actor_kind": "human",
    })
    assert r_rep["importedCount"] == 0
    assert r_rep["skippedDuplicatesCount"] == 1
    st_rep = read_comment_statuses({"path": str(imp_repeat)})
    by_nm_rep = {e["name"]: e for e in st_rep["historyByParent"]["parent-1"]}
    assert by_nm_rep["ext-status-agent"]["origin"] == "imported"
    assert by_nm_rep["ext-status-agent"]["importedBy"] == "agent"
