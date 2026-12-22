"""XF-11 tests: border width on ink/square/circle, opacity on every type, custom arrowhead warnings."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.xfdf_exchange import (
    SUBTYPE_TO_TAG,
    XfdfRefusal,
    export_xfdf,
    import_xfdf,
)


def _blank_pdf(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica", 11)
    c.drawString(54, 720, "XF-11 test page")
    c.showPage()
    c.save()
    return path


@pytest.mark.parametrize("subtype,tag,extra_pdf", [
    ("/Ink", "ink", {"InkList": Array([Array([100, 100, 150, 150])])}),
    ("/Square", "square", {}),
    ("/Circle", "circle", {}),
])
def test_xf11_width_roundtrip_replay_and_validation(tmp_path: Path, subtype: str, tag: str, extra_pdf: dict):
    src = _blank_pdf(tmp_path / "src.pdf")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name(subtype),
            Rect=Array([100, 100, 220, 180]),
            NM=f"nm-{tag}-w",
            BS=Dictionary(W=Decimal("3.5")),
            P=p0.obj,
            **extra_pdf,
        ))
        p0.obj[Name("/Annots")] = Array([annot])
        pdf.save(src)

    exp = export_xfdf({"path": str(src)})
    assert exp["exportedCount"] == 1
    assert exp["warningCount"] == 0
    xml = exp["xfdfXml"]
    assert 'width="3.5"' in xml

    blank = _blank_pdf(tmp_path / "blank.pdf")
    imported = tmp_path / "imported.pdf"
    res = import_xfdf({"path": str(blank), "xfdf_xml": xml, "output_path": str(imported)})
    assert res["importedCount"] == 1
    with pikepdf.open(imported) as pdf:
        a = pdf.pages[0].Annots[0]
        assert Decimal(str(a["/BS"]["/W"])) == Decimal("3.5")

    # Replay skips duplicate cleanly
    replayed = tmp_path / "replayed.pdf"
    rep = import_xfdf({"path": str(imported), "xfdf_xml": xml, "output_path": str(replayed)})
    assert rep["importedCount"] == 0
    assert rep["skippedDuplicatesCount"] == 1

    # Changed width triggers IDENTITY_CONFLICT
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({
            "path": str(imported),
            "xfdf_xml": xml.replace('width="3.5"', 'width="5"'),
            "output_path": str(tmp_path / "bad_conflict.pdf"),
        })

    # Invalid width triggers INVALID_GEOMETRY
    with pytest.raises(XfdfRefusal, match="INVALID_GEOMETRY"):
        import_xfdf({
            "path": str(blank),
            "xfdf_xml": xml.replace('width="3.5"', 'width="-2"'),
            "output_path": str(tmp_path / "bad_width.pdf"),
        })


@pytest.mark.parametrize("subtype", sorted(SUBTYPE_TO_TAG.keys()))
def test_xf11_opacity_roundtrip_all_supported_types(tmp_path: Path, subtype: str):
    tag = SUBTYPE_TO_TAG[subtype]
    src = _blank_pdf(tmp_path / "src.pdf")
    extra: dict = {}
    if subtype == "/Line":
        extra["L"] = Array([100, 100, 200, 150])
    elif subtype == "/Ink":
        extra["InkList"] = Array([Array([100, 100, 140, 140, 180, 120])])
    elif subtype in ("/Highlight", "/Underline", "/StrikeOut", "/Squiggly"):
        extra["QuadPoints"] = Array([100, 120, 200, 120, 100, 100, 200, 100])

    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name(subtype),
            Rect=Array([100, 100, 200, 150]),
            NM=f"nm-{tag}-op",
            CA=Decimal("0.45"),
            P=p0.obj,
            **extra,
        ))
        p0.obj[Name("/Annots")] = Array([annot])
        pdf.save(src)

    exp = export_xfdf({"path": str(src)})
    assert exp["exportedCount"] == 1
    assert exp["warningCount"] == 0
    xml = exp["xfdfXml"]
    assert 'opacity="0.45"' in xml

    blank = _blank_pdf(tmp_path / "blank.pdf")
    imported = tmp_path / "imported.pdf"
    res = import_xfdf({"path": str(blank), "xfdf_xml": xml, "output_path": str(imported)})
    assert res["importedCount"] == 1
    with pikepdf.open(imported) as pdf:
        a = pdf.pages[0].Annots[0]
        assert Decimal(str(a["/CA"])) == Decimal("0.45")

    # Replay skips duplicate
    rep = import_xfdf({"path": str(imported), "xfdf_xml": xml, "output_path": str(tmp_path / "rep.pdf")})
    assert rep["skippedDuplicatesCount"] == 1

    # Changed opacity raises IDENTITY_CONFLICT
    with pytest.raises(XfdfRefusal, match="IDENTITY_CONFLICT"):
        import_xfdf({
            "path": str(imported),
            "xfdf_xml": xml.replace('opacity="0.45"', 'opacity="0.7"'),
            "output_path": str(tmp_path / "conflict.pdf"),
        })

    # Out-of-range opacity raises INVALID_GEOMETRY
    with pytest.raises(XfdfRefusal, match="INVALID_GEOMETRY"):
        import_xfdf({
            "path": str(blank),
            "xfdf_xml": xml.replace('opacity="0.45"', 'opacity="1.5"'),
            "output_path": str(tmp_path / "oob.pdf"),
        })


def test_xf11_custom_arrowhead_warning_on_export_and_invalid_opacity_warning(tmp_path: Path):
    src = _blank_pdf(tmp_path / "src.pdf")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        p0 = pdf.pages[0]
        line_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Line"),
            Rect=Array([72, 200, 260, 240]),
            L=Array([72, 220, 260, 220]),
            LE=Array([Name("/CustomChevron"), Name("/OpenArrow")]),
            NM="line-custom-arrow",
            CA=Decimal("1.5"),
            P=p0.obj,
        ))
        stamp_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Stamp"),
            Rect=Array([72, 300, 180, 340]),
            NM="named-stamp-1",
            P=p0.obj,
        ))
        p0.obj[Name("/Annots")] = Array([line_annot, stamp_annot])
        pdf.save(src)

    exp = export_xfdf({"path": str(src)})
    assert exp["exportedCount"] == 1
    assert exp["unsupportedCount"] == 1
    assert exp["unsupported"][0]["name"] == "named-stamp-1"
    assert exp["warningCount"] == 2
    line_warn = next(w for w in exp["warnings"] if w["reason"] == "unsupported-line-style")
    assert "/LE:CustomChevron" in line_warn["unsupportedStyles"]
    assert any(w["reason"] == "invalid-opacity" for w in exp["warnings"])
