"""Tests for A11Y-02 accessible tagged PDF/UA-1 binder export and validation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
from PIL import ImageChops
from pypdf import PdfReader
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import workpaper_engine.accessible_export as accessible_export
from workpaper_engine.accessible_export import (
    AccessibleExportRefusal,
    apply_accessible_tagging,
    parse_verapdf_json,
    validate_accessible_file,
    validate_pdfua_structural,
)
from workpaper_engine.binder import export_binder
from workpaper_engine.pdfa_export import _find_verapdf

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"
EMBEDDED_FONT_NAME = "LibSansPdfUA"


def _verapdf_required() -> bool:
    # The Linux and macOS accessibility step sets this after installing veraPDF. The general engine
    # run comes before that step, and Windows has no veraPDF, so CI alone does not require it.
    return os.environ.get("WPT_REQUIRE_VERAPDF", "").lower() in ("1", "true")


def _register_embedded_font() -> str:
    if EMBEDDED_FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(EMBEDDED_FONT_NAME, str(LIBERATION_TTF)))
    return EMBEDDED_FONT_NAME


def _make_source_pdf(path: Path) -> None:
    """Legacy unembedded Standard-14 Helvetica fixture (kept for refusal and untagged controls)."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Trial Balance Summary — Open Variance ($250.00)")
    c.drawString(72, 696, "Account | Current Year | Prior Year")
    c.drawString(72, 676, "Cash    | $12,345.00   | $10,000.00")
    c.save()


def _make_embedded_source_pdf(path: Path) -> None:
    """Genuine embedded-font workpaper fixture using repo-owned LiberationSans-Regular.ttf."""
    font_name = _register_embedded_font()
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=font_name, initialFontSize=11)
    c.setTitle("Synthetic Workpaper Lead Sheet")
    c.setAuthor("LedgerPDF Synthetic Test")
    c.setFillColorRGB(0.1, 0.1, 0.1)
    c.setFont(font_name, 14)
    c.drawString(72, 740, "Lead Sheet A-1")
    c.setFont(font_name, 11)
    c.drawString(72, 716, "Trial Balance Summary — Open Variance ($250.00)")
    c.drawString(72, 688, "Trial Balance")
    c.drawString(72, 668, "Account")
    c.drawString(240, 668, "Current Year")
    c.drawString(390, 668, "Prior Year")
    c.drawString(72, 648, "Cash")
    c.drawString(240, 648, "$12,345.00")
    c.drawString(390, 648, "$10,000.00")
    c.drawString(72, 616, "Prepared for FY2026 workpaper review.")
    c.save()


def _positive_binder_spec(src: Path, out: Path) -> dict:
    return {
        "sources": {"A": str(src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [{"title": "Lead Sheet A-1", "page": "p1"}],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {
            "title": "FY2026 Accessible Workpaper Binder",
            "lang": "en-US",
            "headings": [{"level": 1, "text": "Lead Sheet A-1", "pageIndex": 0}],
            "tables": [{
                "pageIndex": 0,
                "caption": "Trial Balance",
                "headers": ["Account", "Current Year", "Prior Year"],
                "rows": [["Cash", "$12,345.00", "$10,000.00"]],
            }],
        },
        "output": str(out),
    }


def _extract_pdfium_text(path: Path, page_index: int = 0) -> str:
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[page_index]
        tp = page.get_textpage()
        try:
            n = tp.count_chars()
            return tp.get_text_range(0, n) if n > 0 else ""
        finally:
            tp.close()
            page.close()
    finally:
        doc.close()


def _render_pdfium_page(path: Path, page_index: int = 0, scale: float = 1.5):
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[page_index]
        try:
            return page.render(scale=scale).to_pil().convert("RGB")
        finally:
            page.close()
    finally:
        doc.close()


def test_binder_accessible_export_creates_valid_structure_and_table_scopes(tmp_path: Path):
    src = tmp_path / "src_embedded.pdf"
    out = tmp_path / "binder_accessible.pdf"
    _make_embedded_source_pdf(src)
    src_bytes_before = src.read_bytes()

    result = export_binder(_positive_binder_spec(src, out))
    assert out.exists()
    assert src.read_bytes() == src_bytes_before
    acc = result.get("accessible", {})
    assert acc.get("profile") == "PDF/UA-1"
    assert acc.get("fontsVerifiedEmbedded") is True
    assert acc.get("mcidCount") == 10
    assert acc.get("complianceVerified") is False

    val = validate_accessible_file({"path": str(out)})
    assert val["structuralValidation"]["passed"] is True
    ind = val["independentValidator"]
    if _verapdf_required():
        assert ind["status"] == "RAN", f"veraPDF is required in CI (WPT_REQUIRE_VERAPDF=1): {ind}"
        assert ind["passed"] is True, ind
        assert val["verifiedCompliant"] is True
    else:
        assert ind["status"] in ("RAN", "NOT_RUN")
        if ind["status"] == "NOT_RUN":
            assert val["verifiedCompliant"] is False
        else:
            assert ind["passed"] is True
            assert val["verifiedCompliant"] is True

    with pikepdf.open(out) as pdf:
        assert pdf.Root["/MarkInfo"]["/Marked"] is True
        assert str(pdf.Root["/Lang"]) == "en-US"
        assert pdf.Root["/ViewerPreferences"]["/DisplayDocTitle"] is True
        assert str(pdf.docinfo["/Title"]) == "FY2026 Accessible Workpaper Binder"
        assert pdf.pages[0].obj["/Tabs"] == Name("/S")
        assert int(pdf.pages[0].obj["/StructParents"]) == 0
        assert "/StructTreeRoot" in pdf.Root

        tree = pdf.Root["/StructTreeRoot"]
        assert "/ParentTree" in tree
        doc_elem = tree["/K"][0]
        assert doc_elem["/S"] == Name("/Document")
        sect = doc_elem["/K"][0]
        assert sect["/S"] == Name("/Sect")

        # Reading order inside /Sect: H1 -> P -> Table -> P
        sect_tags = [k["/S"] for k in sect["/K"]]
        assert sect_tags == [Name("/H1"), Name("/P"), Name("/Table"), Name("/P")]

        h1_elem, p1_elem, tbl_elem, p2_elem = list(sect["/K"])
        assert int(h1_elem["/K"]) == 0
        assert int(p1_elem["/K"]) == 1
        assert int(p2_elem["/K"]) == 9
        # No fabricated placeholder ActualText on leaf nodes
        for leaf in (h1_elem, p1_elem, p2_elem):
            assert "/ActualText" not in leaf

        # Table hierarchy: Caption -> TR(3 TH w/ Scope) -> TR(3 TD)
        tbl_tags = [k["/S"] for k in tbl_elem["/K"]]
        assert tbl_tags == [Name("/Caption"), Name("/TR"), Name("/TR")]
        cap_elem, tr_head, tr_data = list(tbl_elem["/K"])
        assert int(cap_elem["/K"]) == 2
        assert [c["/S"] for c in tr_head["/K"]] == [Name("/TH"), Name("/TH"), Name("/TH")]
        assert [int(c["/K"]) for c in tr_head["/K"]] == [3, 4, 5]
        for th in tr_head["/K"]:
            assert th["/A"]["/O"] == Name("/Table")
            assert th["/A"]["/Scope"] == Name("/Column")
            assert "/ActualText" not in th
        assert [c["/S"] for c in tr_data["/K"]] == [Name("/TD"), Name("/TD"), Name("/TD")]
        assert [int(c["/K"]) for c in tr_data["/K"]] == [6, 7, 8]

        # ParentTree maps 0..9 back to exact owning StructElems
        nums = tree["/ParentTree"]["/Nums"]
        assert int(nums[0]) == 0
        pt_arr = nums[1]
        assert len(pt_arr) == 10
        expected_owners = [
            h1_elem, p1_elem, cap_elem,
            tr_head["/K"][0], tr_head["/K"][1], tr_head["/K"][2],
            tr_data["/K"][0], tr_data["/K"][1], tr_data["/K"][2],
            p2_elem,
        ]
        assert [e.objgen for e in pt_arr] == [e.objgen for e in expected_owners]

        # Content stream has real BDC/MCID sequences and zero /Artifact wrappers on real content
        stream_mcids = []
        saw_artifact = False
        for operands, operator in pikepdf.parse_content_stream(pdf.pages[0]):
            op = str(operator)
            if op == "BDC":
                if operands[0] == Name("/Artifact"):
                    saw_artifact = True
                if isinstance(operands[1], Dictionary) and "/MCID" in operands[1]:
                    stream_mcids.append(int(operands[1]["/MCID"]))
            elif op == "BMC" and operands and operands[0] == Name("/Artifact"):
                saw_artifact = True
        assert saw_artifact is False
        assert sorted(stream_mcids) == list(range(10))

    # Extractable text preserved across independent readers (pypdfium2 & pypdf)
    expected_snippets = [
        "Lead Sheet A-1",
        "Trial Balance Summary",
        "Open Variance ($250.00)",
        "Trial Balance",
        "Account",
        "Current Year",
        "Prior Year",
        "Cash",
        "$12,345.00",
        "$10,000.00",
        "Prepared for FY2026 workpaper review.",
    ]
    pdfium_text = _extract_pdfium_text(out, 0)
    pypdf_text = PdfReader(str(out)).pages[0].extract_text() or ""
    for snippet in expected_snippets:
        assert snippet in pdfium_text
        assert snippet in pypdf_text

    # Visual rendering preserved pixel-for-pixel
    img_src = _render_pdfium_page(src, 0)
    img_out = _render_pdfium_page(out, 0)
    assert img_src.size == img_out.size
    assert ImageChops.difference(img_src, img_out).getbbox() is None


def test_accessible_export_refuses_unembedded_fonts_before_writing(tmp_path: Path):
    """Unembedded Standard-14 fonts (clause 7.21.4.1) are refused cleanly before writing any output."""
    src = tmp_path / "src_unembedded.pdf"
    out = tmp_path / "refused_accessible.pdf"
    _make_source_pdf(src)
    src_bytes_before = src.read_bytes()

    with pytest.raises(AccessibleExportRefusal, match=r"PDFUA_UNEMBEDDED_FONT.*Helvetica"):
        export_binder({
            "sources": {"A": str(src)},
            "pages": [{"id": "p1", "source": "A", "index": 0}],
            "annotations": [],
            "links": [],
            "bookmarks": [],
            "flatten": True,
            "accessible": True,
            "accessible_meta": {"title": "Unembedded Font Refusal", "lang": "en-US"},
            "output": str(out),
        })
    assert not out.exists()
    assert src.read_bytes() == src_bytes_before


def test_accessible_invalid_controls_fail_validation(tmp_path: Path):
    # Control 1: Completely untagged Helvetica PDF fails
    untagged = tmp_path / "untagged.pdf"
    _make_source_pdf(untagged)
    res_untagged = validate_pdfua_structural(untagged.read_bytes())
    assert res_untagged["passed"] is False
    failed_rules = {c["rule"] for c in res_untagged["checks"] if not c["passed"]}
    assert "mark_info_marked" in failed_rules
    assert "struct_tree_root" in failed_rules
    assert "xmp_pdfuaid_1" in failed_rules
    assert "all_fonts_embedded" in failed_rules
    assert "no_untagged_content" in failed_rules
    assert "mcid_parent_tree_consistent" in failed_rules

    # Build a genuinely tagged embedded-font baseline for structural mutation controls
    embedded = tmp_path / "embedded.pdf"
    _make_embedded_source_pdf(embedded)

    # Control 2: Table /TH missing /Scope attribute fails
    bad_tbl = tmp_path / "bad_table.pdf"
    with pikepdf.open(embedded) as pdf:
        apply_accessible_tagging(
            pdf,
            title="Bad Table Control",
            tables=[{
                "pageIndex": 0,
                "caption": "Trial Balance",
                "headers": ["Account", "Current Year", "Prior Year"],
                "rows": [["Cash", "$12,345.00", "$10,000.00"]],
            }],
        )
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and obj.get("/S") == Name("/TH") and "/A" in obj:
                del obj[Name("/A")]
        pdf.save(bad_tbl)
    res_bad_tbl = validate_pdfua_structural(bad_tbl.read_bytes())
    assert res_bad_tbl["passed"] is False
    assert any(c["rule"] == "table_headers_have_scope" and not c["passed"] for c in res_bad_tbl["checks"])

    # Control 3: Marked PDF with untagged content stream ops (regression for clause 7.1) fails
    untagged_stream = tmp_path / "untagged_stream.pdf"
    with pikepdf.open(embedded) as pdf:
        apply_accessible_tagging(pdf, title="Stripped BDC Control")
        stripped = [
            (list(operands), operator)
            for operands, operator in pikepdf.parse_content_stream(pdf.pages[0])
            if str(operator) not in ("BDC", "BMC", "EMC")
        ]
        pdf.pages[0].obj[Name("/Contents")] = pdf.make_indirect(
            Stream(pdf, pikepdf.unparse_content_stream(stripped))
        )
        pdf.save(untagged_stream)
    res_stripped = validate_pdfua_structural(untagged_stream.read_bytes())
    assert res_stripped["passed"] is False
    stripped_failed = {c["rule"] for c in res_stripped["checks"] if not c["passed"]}
    assert "no_untagged_content" in stripped_failed
    assert "mcid_parent_tree_consistent" in stripped_failed

    # Control 4: Broken /ParentTree fails mcid_parent_tree_consistent
    bad_pt = tmp_path / "bad_parent_tree.pdf"
    with pikepdf.open(embedded) as pdf:
        apply_accessible_tagging(pdf, title="Broken ParentTree Control")
        pdf.Root["/StructTreeRoot"]["/ParentTree"][Name("/Nums")] = Array([])
        pdf.save(bad_pt)
    res_bad_pt = validate_pdfua_structural(bad_pt.read_bytes())
    assert res_bad_pt["passed"] is False
    assert any(c["rule"] == "mcid_parent_tree_consistent" and not c["passed"] for c in res_bad_pt["checks"])


def test_accessible_reading_order_out_of_order_stream_and_multipage(tmp_path: Path):
    """Reading order follows visual top-to-bottom layout even when stream paint order is reversed."""
    font_name = _register_embedded_font()
    src = tmp_path / "multipage_ooo.pdf"
    out = tmp_path / "multipage_accessible.pdf"

    c = canvas.Canvas(str(src), pagesize=letter, initialFontName=font_name, initialFontSize=11)
    # Page 1: Paint bottom footer FIRST, top heading SECOND, middle body THIRD
    c.setFont(font_name, 11)
    c.drawString(72, 120, "Footer: Confidential workpaper.")
    c.setFont(font_name, 15)
    c.drawString(72, 740, "Section 1: Overview")
    c.setFont(font_name, 11)
    tx = c.beginText(72, 700)
    tx.setFont(font_name, 11)
    tx.setLeading(14)
    tx.textLine("First wrapped body line of the overview paragraph.")
    tx.textLine("Second wrapped body line of the overview paragraph.")
    c.drawText(tx)
    c.showPage()

    # Page 2: H2 heading and 2-row table
    c.setFont(font_name, 13)
    c.drawString(72, 740, "Section 1.1: Cash Schedule")
    c.setFont(font_name, 11)
    c.drawString(72, 700, "Account")
    c.drawString(260, 700, "Ending Balance")
    c.drawString(72, 680, "Operating")
    c.drawString(260, 680, "$5,000.00")
    c.drawString(72, 660, "Savings")
    c.drawString(260, 660, "$7,345.00")
    c.save()

    export_binder({
        "sources": {"A": str(src)},
        "pages": [
            {"id": "p1", "source": "A", "index": 0},
            {"id": "p2", "source": "A", "index": 1},
        ],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {
            "title": "Two-Page Accessible Binder",
            "lang": "en-US",
            "headings": [
                {"level": 1, "text": "Section 1: Overview", "pageIndex": 0},
                {"level": 2, "text": "Section 1.1: Cash Schedule", "pageIndex": 1},
            ],
            "tables": [{
                "pageIndex": 1,
                "headers": ["Account", "Ending Balance"],
                "rows": [["Operating", "$5,000.00"], ["Savings", "$7,345.00"]],
            }],
        },
        "output": str(out),
    })

    val = validate_accessible_file({"path": str(out)})
    assert val["structuralValidation"]["passed"] is True

    with pikepdf.open(out) as pdf:
        doc_elem = pdf.Root["/StructTreeRoot"]["/K"][0]
        assert len(doc_elem["/K"]) == 2
        sect0, sect1 = doc_elem["/K"][0], doc_elem["/K"][1]
        # Page 1 visual reading order: H1 (MCID 0) -> body P (MCID 1) -> footer P (MCID 2)
        assert [k["/S"] for k in sect0["/K"]] == [Name("/H1"), Name("/P"), Name("/P")]
        assert [int(k["/K"]) for k in sect0["/K"]] == [0, 1, 2]

        # Page 1 content stream kept exact original paint order (footer MCID 2 first, H1 MCID 0 second, body MCID 1 third)
        p0_stream_mcids = [
            int(operands[1]["/MCID"])
            for operands, operator in pikepdf.parse_content_stream(pdf.pages[0])
            if str(operator) == "BDC" and isinstance(operands[1], Dictionary) and "/MCID" in operands[1]
        ]
        assert p0_stream_mcids == [2, 0, 1]

        # Page 2 visual reading order: H2 -> Table
        assert [k["/S"] for k in sect1["/K"]] == [Name("/H2"), Name("/Table")]

    # Visual preservation on both pages
    for idx in (0, 1):
        assert ImageChops.difference(
            _render_pdfium_page(src, idx),
            _render_pdfium_page(out, idx),
        ).getbbox() is None


def test_accessible_refuses_mismatches_heading_skips_and_untagged_graphics(tmp_path: Path):
    font_name = _register_embedded_font()
    src = tmp_path / "src_embedded.pdf"
    _make_embedded_source_pdf(src)

    # 1. Table metadata that does not match real page text is refused (never emits placeholder ActualText)
    out_tbl = tmp_path / "refused_table.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_TABLE_CONTENT_MISMATCH"):
        export_binder({
            "sources": {"A": str(src)},
            "pages": [{"id": "p1", "source": "A", "index": 0}],
            "annotations": [],
            "links": [],
            "bookmarks": [],
            "flatten": True,
            "accessible": True,
            "accessible_meta": {
                "title": "Mismatch Table",
                "tables": [{"pageIndex": 0, "headers": ["Phantom Col"], "rows": [["999"]]}],
            },
            "output": str(out_tbl),
        })
    assert not out_tbl.exists()

    # 2. Heading metadata not found on page is refused
    out_head = tmp_path / "refused_heading.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_HEADING_CONTENT_MISMATCH"):
        export_binder({
            "sources": {"A": str(src)},
            "pages": [{"id": "p1", "source": "A", "index": 0}],
            "annotations": [],
            "links": [],
            "bookmarks": [],
            "flatten": True,
            "accessible": True,
            "accessible_meta": {
                "title": "Mismatch Heading",
                "headings": [{"level": 1, "text": "Nonexistent Heading", "pageIndex": 0}],
            },
            "output": str(out_head),
        })
    assert not out_head.exists()

    # 3. Skipped heading level (H1 -> H3) is refused per ISO 14289-1 §7.4.2
    out_skip = tmp_path / "refused_skip.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_INVALID_HEADING_HIERARCHY"):
        export_binder({
            "sources": {"A": str(src)},
            "pages": [{"id": "p1", "source": "A", "index": 0}],
            "annotations": [],
            "links": [],
            "bookmarks": [],
            "flatten": True,
            "accessible": True,
            "accessible_meta": {
                "title": "Skipped Heading",
                "headings": [
                    {"level": 1, "text": "Lead Sheet A-1", "pageIndex": 0},
                    {"level": 3, "text": "Trial Balance", "pageIndex": 0},
                ],
            },
            "output": str(out_skip),
        })
    assert not out_skip.exists()

    # 4. Untagged vector path graphic is refused rather than labeled Artifact or blanket-wrapped
    gfx_src = tmp_path / "src_graphic.pdf"
    c = canvas.Canvas(str(gfx_src), pagesize=letter, initialFontName=font_name, initialFontSize=11)
    c.drawString(72, 740, "Chart Heading")
    c.setFillColorRGB(0.2, 0.4, 0.7)
    c.rect(72, 620, 120, 60, fill=1, stroke=0)
    c.save()

    out_gfx = tmp_path / "refused_graphic.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_UNSUPPORTED_CONTENT"):
        export_binder({
            "sources": {"A": str(gfx_src)},
            "pages": [{"id": "p1", "source": "A", "index": 0}],
            "annotations": [],
            "links": [],
            "bookmarks": [],
            "flatten": True,
            "accessible": True,
            "accessible_meta": {"title": "Graphic Refusal"},
            "output": str(out_gfx),
        })
    assert not out_gfx.exists()


def test_verapdf_json_parser_and_honest_unverified_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    compliant_json = json.dumps({
        "report": {
            "batchSummary": {"failedToParse": 0, "encrypted": 0, "outOfMemory": 0, "veraExceptions": 0},
            "jobs": [{
                "validationResult": [{
                    "profileName": "PDF/UA-1 validation profile",
                    "compliant": True,
                    "details": {
                        "passedRules": 108,
                        "failedRules": 0,
                        "passedChecks": 532,
                        "failedChecks": 0,
                        "ruleSummaries": [],
                    },
                }]
            }],
        }
    })
    parsed_ok = parse_verapdf_json(compliant_json)
    assert parsed_ok["parsed"] is True
    assert parsed_ok["compliant"] is True
    assert parsed_ok["failedRules"] == 0
    assert parsed_ok["failedChecks"] == 0
    assert parsed_ok["failedClauses"] == []

    failing_json = json.dumps({
        "report": {
            "batchSummary": {"failedToParse": 0, "encrypted": 0, "outOfMemory": 0, "veraExceptions": 0},
            "jobs": [{
                "validationResult": [{
                    "profileName": "PDF/UA-1 validation profile",
                    "compliant": False,
                    "details": {
                        "passedRules": 106,
                        "failedRules": 2,
                        "passedChecks": 500,
                        "failedChecks": 4,
                        "ruleSummaries": [
                            {"ruleStatus": "FAILED", "clause": "7.1", "testNumber": 3, "failedChecks": 3, "description": "Untagged content"},
                            {"ruleStatus": "FAILED", "clause": "7.21.4.1", "testNumber": 1, "failedChecks": 1, "description": "Font not embedded"},
                        ],
                    },
                }]
            }],
        }
    })
    parsed_fail = parse_verapdf_json(failing_json)
    assert parsed_fail["parsed"] is True
    assert parsed_fail["compliant"] is False
    assert {c["clause"] for c in parsed_fail["failedClauses"]} == {"7.1", "7.21.4.1"}

    parsed_bad = parse_verapdf_json("not json")
    assert parsed_bad["parsed"] is False
    assert parsed_bad["compliant"] is False

    # Never represent an unverified file as compliant when veraPDF is NOT_RUN
    src = tmp_path / "src_embedded.pdf"
    out = tmp_path / "binder_unverified.pdf"
    _make_embedded_source_pdf(src)
    export_binder(_positive_binder_spec(src, out))

    monkeypatch.setattr(
        accessible_export,
        "run_verapdf",
        lambda _path, flavour="ua1": {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "NOT_RUN",
            "reason": "veraPDF unavailable in test",
            "passed": None,
        },
    )
    val = validate_accessible_file({"path": str(out)})
    assert val["structuralValidation"]["passed"] is True
    assert val["independentValidator"]["status"] == "NOT_RUN"
    assert val["verifiedCompliant"] is False


def test_verapdf_ua1_independent_json_validation_when_present(tmp_path: Path):
    """Independent veraPDF --flavour ua1 JSON check (required in CI, skipped locally without veraPDF)."""
    if _find_verapdf() is None:
        if _verapdf_required():
            pytest.fail("veraPDF CLI is required in CI (WPT_REQUIRE_VERAPDF=1) but was not found")
        pytest.skip("veraPDF CLI not installed on this host")

    src = tmp_path / "src_embedded.pdf"
    out = tmp_path / "binder_verapdf_ua1.pdf"
    _make_embedded_source_pdf(src)
    export_binder(_positive_binder_spec(src, out))

    val = validate_accessible_file({"path": str(out)})
    assert val["structuralValidation"]["passed"] is True

    ind = val["independentValidator"]
    assert ind["status"] == "RAN"
    assert ind["exitCode"] == 0, f"veraPDF failed: {ind.get('reportRaw') or ind.get('stderr')}"

    payload = json.loads(ind["reportRaw"])
    jobs = payload["report"]["jobs"]
    assert len(jobs) == 1
    vr = jobs[0]["validationResult"]
    results = vr if isinstance(vr, list) else [vr]
    assert len(results) >= 1
    first = results[0]
    assert first["compliant"] is True, f"veraPDF ua1 non-compliant: {first.get('details')}"
    assert first["details"]["failedRules"] == 0
    assert first["details"]["failedChecks"] == 0
    assert ind["parsedReport"]["compliant"] is True
    assert ind["passed"] is True
    assert val["verifiedCompliant"] is True
