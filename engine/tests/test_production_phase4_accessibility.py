"""Phase 4 tests: accessibility audit, structure tree inspector, reading-order editor, tagging repair."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import subprocess

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.production.accessibility import (
    audit_accessibility,
    inspect_structure_tree,
    repair_accessibility,
)
from workpaper_engine.production.common import build_accounting_regression_binder


def _make_untagged_pdf(path: Path) -> Path:
    img = Image.new("RGB", (120, 60), (40, 90, 140))
    buf = BytesIO()
    img.save(buf, format="PNG")
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(54, 738, "Quarterly Financial Summary")
    c.setFont("Helvetica", 10)
    c.drawString(54, 710, "Cash Balance  $8,175.00")
    c.drawImage(ImageReader(BytesIO(buf.getvalue())), 54, 580, width=120, height=60)
    c.showPage()
    c.save()
    with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
        # Remove /Title so audit detects it
        if "/Info" in pdf.trailer and "/Title" in pdf.trailer["/Info"]:
            del pdf.trailer["/Info"]["/Title"]
        # Add an unlabelled link and unlabelled widget
        link = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([54, 500, 180, 520]),
            A=Dictionary(S=Name("/URI"), URI=pikepdf.String("https://example.invalid")),
        ))
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"), FT=Name("/Tx"),
            T=pikepdf.String("Variance"), Rect=Array([54, 460, 180, 480]),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([link, widget])
        pdf.save(str(path))
    return path


def test_audit_detects_all_major_defects(tmp_path: Path):
    src = _make_untagged_pdf(tmp_path / "untagged.pdf")
    audit = audit_accessibility(src)
    codes = {f["code"] for f in audit["findings"]}
    assert audit["isTagged"] is False
    assert "DOCUMENT_UNTAGGED" in codes
    assert "MISSING_TITLE" in codes
    assert "MISSING_LANGUAGE" in codes
    assert "IMAGE_MISSING_ALT" in codes
    assert "LINK_MISSING_DESCRIPTION" in codes
    assert "FORM_FIELD_MISSING_TOOLTIP" in codes
    # Never claim PDF/UA compliance without independent veraPDF pass!
    assert audit["pdfUaCompliant"] is False
    assert audit["independentValidator"]["status"] == "NOT_RUN"


def test_repair_builds_real_structure_tree_parent_tree_tables_and_lists(tmp_path: Path):
    src = _make_untagged_pdf(tmp_path / "src.pdf")
    out = tmp_path / "repaired.pdf"
    blocks = [
        {"page": 1, "role": "H1", "text": "Quarterly Financial Summary"},
        {"page": 1, "role": "P", "text": "Cash Balance $8,175.00"},
        {"page": 1, "role": "LI", "text": "Item one"},
        {"page": 1, "role": "LI", "text": "Item two"},
        {"page": 1, "role": "Table", "rows": [["Account", "Amount"], ["Cash", "$8,175.00"]]},
    ]
    res = repair_accessibility(
        src, out,
        title="Quarterly Financial Summary",
        language="en-US",
        reading_order_blocks=blocks,
        figure_alts={"page:1": "Blue synthetic summary chart"},
        widget_tooltips={"Variance": "Enter footing variance amount"},
    )
    assert res["afterErrors"] < res["beforeErrors"]
    assert res["afterErrors"] == 0, f"Remaining errors: {res['afterFindings']}"
    assert res["pdfUaCompliant"] is False

    # Inspect saved PDF structure tree + reading order
    insp = inspect_structure_tree(out)
    assert insp["isTagged"] is True
    roles = [item["role"] for item in insp["readingOrder"]]
    assert "H1" in roles and "P" in roles and "LI" in roles and "TH" in roles and "TD" in roles and "Figure" in roles

    with pikepdf.open(str(out)) as pdf:
        assert "/StructTreeRoot" in pdf.Root
        assert "/ParentTree" in pdf.Root["/StructTreeRoot"]
        assert str(pdf.Root["/Lang"]) == "en-US"
        assert bool(pdf.Root["/MarkInfo"]["/Marked"]) is True

    # Independent pdftotext confirms text survives intact
    txt = subprocess.run(["pdftotext", str(out), "-"], capture_output=True, text=True, check=True).stdout
    assert "$8,175.00" in txt


def test_repair_detects_heading_skip_and_preserves_accounting_binder(tmp_path: Path):
    src = _make_untagged_pdf(tmp_path / "skip.pdf")
    out_skip = tmp_path / "skip_tagged.pdf"
    repair_accessibility(src, out_skip, reading_order_blocks=[
        {"page": 1, "role": "H1", "text": "Top"},
        {"page": 1, "role": "H3", "text": "Skipped H2"},
    ])
    audit = audit_accessibility(out_skip)
    assert any(f["code"] == "HEADING_HIERARCHY_SKIP" for f in audit["findings"])

    fx = build_accounting_regression_binder(tmp_path / "bfx")
    out_b = tmp_path / "binder_tagged.pdf"
    res = repair_accessibility(fx["binderPath"], out_b, title="Accounting Regression Binder", language="en-US")
    assert res["sessionPreserved"] is True
    # B7: Missing alt text on scanned receipt page 3 stays an error until caller supplies real alt text.
    remaining_codes = {f["code"] for f in res["afterFindings"]}
    assert "IMAGE_MISSING_ALT" in remaining_codes
    assert res["afterErrors"] >= 1

    out_b_alt = tmp_path / "binder_tagged_alt.pdf"
    res_alt = repair_accessibility(
        fx["binderPath"],
        out_b_alt,
        title="Accounting Regression Binder",
        language="en-US",
        figure_alts={"page:3": "Scanned receipt supporting $8,175.00 balance"},
    )
    assert res_alt["sessionPreserved"] is True
    assert res_alt["afterErrors"] == 0
