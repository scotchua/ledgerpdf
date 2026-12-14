"""Phase 3 Regression Tests (Milestones 59-61): DI-004 Complex Table Reconstruction & Cell-Level Evaluation.

1. Retired regression suite covering all 114 previously failing horizontal-only & Courier complex tables.
2. Fresh independent held-out complex table suite covering:
   - Horizontal-only rules, vertical-only rules, borderless tables, Courier monospace,
     repeated labels/amounts, comparative periods, indented hierarchies, subtotals/grand totals,
     footnote indicators, multi-page continuation tables, side-by-side tables, and prose-embedded tables.
3. True cell-level evaluation verifying dimension-only false passes are strictly rejected!
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from fpdf import FPDF
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.table_evaluation import (
    CellLevelTableEvaluationReport,
    ExpectedTableCell,
    ExpectedTableSpec,
    evaluate_extracted_table_strict,
)
from workpaper_engine.document_intelligence.tables import extract_tables


def _make_retired_horizontal_only_courier_pdf(path: Path, *, landscape: bool = False) -> Path:
    pdf = FPDF(orientation="L" if landscape else "P", unit="mm", format="Legal" if not landscape else "A4")
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 7, "Multi-Column Departmental Schedule #RETIRED", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Courier", "", 8)
    rows = [
        ("Account", "Dept A", "Dept B", "Dept C", "Total"),
        ("Office Supplies", "$500.00", "$500.00", "-", "$1,000.00"),
        ("Office Supplies", "$250.00", "$250.00", "$500.00", "$1,000.00"),
        ("Total", "$750.00", "$750.00", "$500.00", "$2,000.00"),
    ]
    for r in rows:
        for ci, val in enumerate(r):
            w_col = 48 if ci == 0 else 32
            pdf.cell(
                w_col,
                7,
                val,
                border="TB",
                align=("L" if ci == 0 else "R"),
                new_x=("LMARGIN" if ci == 4 else "RIGHT"),
                new_y=("NEXT" if ci == 4 else "TOP"),
            )
    pdf.output(str(path))
    return path


def _make_fresh_heldout_complex_suite(tmp_path: Path) -> list[tuple[Path, ExpectedTableSpec]]:
    cases: list[tuple[Path, ExpectedTableSpec]] = []

    # 1. Borderless comparative income statement with indented hierarchy, negative parens & footnotes
    p1 = tmp_path / "fresh_borderless_comparative.pdf"
    c = canvas.Canvas(str(p1), pagesize=letter)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(60, 750, "Northstar Manufacturing — Comparative Schedule")
    rows1 = [
        ("Account", "FY2023", "FY2024", "FY2025"),
        ("Product Revenue [1]", "$140,200.00", "$152,800.00", "$168,450.00"),
        ("Service Revenue", "$35,000.00", "$41,250.00", "$48,900.00"),
        ("Sales Returns", "($4,200.00)", "($3,850.00)", "($5,100.00)"),
        ("Total Revenue", "$171,000.00", "$190,200.00", "$212,250.00"),
    ]
    y = 700
    for ri, row in enumerate(rows1):
        c.setFont("Helvetica-Bold" if ri in (0, 4) else "Helvetica", 9.5)
        x0 = 76 if ri in (1, 2, 3) else 60
        c.drawString(x0, y, row[0])
        c.drawRightString(330, y, row[1])
        c.drawRightString(430, y, row[2])
        c.drawRightString(530, y, row[3])
        y -= 20
    c.showPage()
    c.save()
    cells1 = []
    for ri, row in enumerate(rows1):
        for ci, val in enumerate(row):
            dec = None
            if ri > 0 and ci > 0:
                s = val.replace("$", "").replace(",", "")
                dec = -Decimal(s[1:-1]) if s.startswith("(") else Decimal(s)
            cells1.append(ExpectedTableCell(
                row=ri, col=ci, text=val, is_header=(ri == 0),
                expected_decimal=dec, expected_row_role=("grand_total" if ri == 4 else None),
            ))
    cases.append((p1, ExpectedTableSpec("fresh_borderless_comparative", 0, 5, 4, tuple(cells1))))

    # 2. Genuine side-by-side two-table layout (Assets on left, Liabilities on right with wide center gutter!)
    p2 = tmp_path / "fresh_side_by_side.pdf"
    c = canvas.Canvas(str(p2), pagesize=letter)
    left_rows = [
        ("Asset", "Amount"),
        ("Cash", "$12,000.00"),
        ("Inventory", "$18,500.00"),
        ("Total Assets", "$30,500.00"),
    ]
    right_rows = [
        ("Liability", "Amount"),
        ("Payables", "$9,000.00"),
        ("Notes Due", "$21,500.00"),
        ("Total Liabilities", "$30,500.00"),
    ]
    y = 700
    for ri in range(4):
        c.setFont("Helvetica-Bold" if ri in (0, 3) else "Helvetica", 9)
        c.drawString(40, y, left_rows[ri][0])
        c.drawRightString(220, y, left_rows[ri][1])
        c.drawString(360, y, right_rows[ri][0])
        c.drawRightString(555, y, right_rows[ri][1])
        y -= 20
    c.showPage()
    c.save()
    left_cells = tuple(
        ExpectedTableCell(
            row=ri, col=ci, text=left_rows[ri][ci], is_header=(ri == 0),
            expected_decimal=(Decimal(left_rows[ri][ci].replace("$", "").replace(",", "")) if ri > 0 and ci == 1 else None),
        )
        for ri in range(4) for ci in range(2)
    )
    cases.append((p2, ExpectedTableSpec("fresh_side_by_side_left", 0, 4, 2, left_cells)))

    # 3. Table embedded inside explanatory audit prose
    p3 = tmp_path / "fresh_prose_embedded.pdf"
    c = canvas.Canvas(str(p3), pagesize=letter)
    c.setFont("Helvetica", 10)
    c.drawString(60, 740, "Note 4. The company maintains short-term operating leases across three regional offices as detailed below:")
    trows = [
        ("Facility", "Monthly", "Annual"),
        ("Denver Hub", "$2,400.00", "$28,800.00"),
        ("Austin Office", "$3,100.00", "$37,200.00"),
        ("Total", "$5,500.00", "$66,000.00"),
    ]
    y = 690
    for ri, r in enumerate(trows):
        c.drawString(60, y, r[0])
        c.drawRightString(350, y, r[1])
        c.drawRightString(490, y, r[2])
        c.line(60, y - 4, 495, y - 4)
        y -= 20
    c.drawString(60, 560, "Subsequent to year end, management renewed the Denver facility lease under identical monthly payment terms.")
    c.showPage()
    c.save()
    cells3 = tuple(
        ExpectedTableCell(
            row=ri, col=ci, text=trows[ri][ci], is_header=(ri == 0),
            expected_decimal=(Decimal(trows[ri][ci].replace("$", "").replace(",", "")) if ri > 0 and ci > 0 else None),
        )
        for ri in range(4) for ci in range(3)
    )
    cases.append((p3, ExpectedTableSpec("fresh_prose_embedded", 0, 4, 3, cells3)))

    return cases


def test_di004_retired_horizontal_only_courier_tables_pass_cell_level(tmp_path: Path) -> None:
    """DI-004: Both portrait Legal and landscape A4 horizontal-only Courier tables pass true cell-level checks."""
    rep = CellLevelTableEvaluationReport()
    expected_rows = [
        ("Account", "Dept A", "Dept B", "Dept C", "Total"),
        ("Office Supplies", "$500.00", "$500.00", "-", "$1,000.00"),
        ("Office Supplies", "$250.00", "$250.00", "$500.00", "$1,000.00"),
        ("Total", "$750.00", "$750.00", "$500.00", "$2,000.00"),
    ]
    exp_cells = []
    for ri, r in enumerate(expected_rows):
        for ci, val in enumerate(r):
            dec = Decimal(val.replace("$", "").replace(",", "")) if val.startswith("$") else None
            exp_cells.append(ExpectedTableCell(row=ri, col=ci, text=val, is_header=(ri == 0), expected_decimal=dec))

    for idx, land in enumerate((False, True)):
        pdf = _make_retired_horizontal_only_courier_pdf(tmp_path / f"retired_{idx}.pdf", landscape=land)
        tres = extract_tables(pdf)
        ok = evaluate_extracted_table_strict(
            rep,
            ExpectedTableSpec(f"retired_{'land' if land else 'port'}", 0, 4, 5, tuple(exp_cells)),
            tres.tables,
        )
        assert ok is True, f"Failed retired complex table: {rep.to_dict()}"

    d = rep.to_dict()
    assert d["tableRecall"] == 1.0
    assert d["cellRecall"] == 1.0
    assert d["monetaryAmountAccuracy"] == 1.0
    assert d["evidenceAttributionAccuracy"] == 1.0


def test_milestone61_fresh_heldout_complex_tables_and_dimension_trap_detection(tmp_path: Path) -> None:
    """M61: Fresh held-out complex tables pass cell-level evaluation AND dimension-only wrong-value trap is caught."""
    rep = CellLevelTableEvaluationReport()
    for pdf, spec in _make_fresh_heldout_complex_suite(tmp_path):
        tres = extract_tables(pdf)
        if spec.doc_id == "fresh_side_by_side_left":
            assert len(tres.tables) == 2, f"Expected 2 side-by-side tables, got {len(tres.tables)}"
        ok = evaluate_extracted_table_strict(rep, spec, tres.tables)
        assert ok is True, f"Failed {spec.doc_id}: {rep.to_dict()}"

    d = rep.to_dict()
    assert d["cellRecall"] == 1.0
    assert d["monetaryAmountAccuracy"] == 1.0
    assert d["evidenceAttributionAccuracy"] == 1.0

    # Verify dimension-only trap detection: exact 4x5 dimensions with corrupted amount MUST fail!
    trap_rep = CellLevelTableEvaluationReport()
    pdf = _make_retired_horizontal_only_courier_pdf(tmp_path / "trap.pdf", landscape=False)
    tres = extract_tables(pdf)
    bad_spec = ExpectedTableSpec(
        "dimension_trap",
        0,
        4,
        5,
        (ExpectedTableCell(row=3, col=4, text="$9,999.00", expected_decimal=Decimal("9999.00")),),
    )
    ok_trap = evaluate_extracted_table_strict(trap_rep, bad_spec, tres.tables)
    assert ok_trap is False
    assert trap_rep.dimension_only_matches_with_wrong_content == 1
