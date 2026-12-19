"""Tests for A11Y-02 accessible tagged PDF/UA-1 binder export and validation."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.accessible_export import (
    apply_accessible_tagging,
    validate_accessible_file,
    validate_pdfua_structural,
)
from workpaper_engine.binder import export_binder


def _make_source_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Trial Balance Summary — Open Variance ($250.00)")
    c.drawString(72, 696, "Account | Current Year | Prior Year")
    c.drawString(72, 676, "Cash    | $12,345.00   | $10,000.00")
    c.save()


def test_binder_accessible_export_creates_valid_structure_and_table_scopes(tmp_path: Path):
    src = tmp_path / "src.pdf"
    out = tmp_path / "binder_accessible.pdf"
    _make_source_pdf(src)

    result = export_binder({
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
    })
    assert out.exists()
    assert result.get("accessible", {}).get("profile") == "PDF/UA-1"

    val = validate_accessible_file({"path": str(out)})
    assert val["structuralValidation"]["passed"] is True
    assert val["independentValidator"]["status"] in ("RAN", "NOT_RUN")

    with pikepdf.open(out) as pdf:
        assert pdf.Root["/MarkInfo"]["/Marked"] is True
        assert str(pdf.Root["/Lang"]) == "en-US"
        assert pdf.Root["/ViewerPreferences"]["/DisplayDocTitle"] is True
        assert pdf.pages[0].obj["/Tabs"] == Name("/S")
        assert "/StructTreeRoot" in pdf.Root
        assert "/ParentTree" in pdf.Root["/StructTreeRoot"]


def test_accessible_invalid_controls_fail_validation(tmp_path: Path):
    # Control 1: Completely untagged PDF fails
    untagged = tmp_path / "untagged.pdf"
    _make_source_pdf(untagged)
    res_untagged = validate_pdfua_structural(untagged.read_bytes())
    assert res_untagged["passed"] is False
    failed_rules = {c["rule"] for c in res_untagged["checks"] if not c["passed"]}
    assert "mark_info_marked" in failed_rules
    assert "struct_tree_root" in failed_rules
    assert "xmp_pdfuaid_1" in failed_rules

    # Control 2: Table /TH missing /Scope attribute fails
    bad_tbl = tmp_path / "bad_table.pdf"
    with pikepdf.open(untagged) as pdf:
        apply_accessible_tagging(
            pdf,
            title="Bad Table Control",
            tables=[{"pageIndex": 0, "headers": ["Col A"], "rows": [["1"]]}],
        )
        # Strip /Scope from TH element
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and obj.get("/S") == Name("/TH") and "/A" in obj:
                del obj[Name("/A")]
        pdf.save(bad_tbl)
    res_bad_tbl = validate_pdfua_structural(bad_tbl.read_bytes())
    assert res_bad_tbl["passed"] is False
    assert any(c["rule"] == "table_headers_have_scope" and not c["passed"] for c in res_bad_tbl["checks"])
