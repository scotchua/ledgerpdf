#!/usr/bin/env python3
"""Milestone 66 (DI-011 & DI-012): Independent US IRS Tax-Form Validation Oracle.

CRITICAL INTEGRITY INVARIANT:
This module NEVER imports `FORM_REVISION_REGISTRY`, `_BASE_FORM_DEFS`, or any
field/box/year registry from `workpaper_engine.document_intelligence.tax_forms`
to generate expected answers! All official IRS form definitions, OMB control
numbers, box numbers, labels, amended/corrected markers, and multi-page
relationships are encoded independently from public IRS form instructions.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from fpdf import FPDF
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))


@dataclass(frozen=True)
class IndependentIrsFormSpec:
    form_code: str
    official_title: str
    omb_control_no: str
    irs_pub_url: str
    supported_revisions: tuple[int, ...]
    prefix: str  # "Box" or "Line"
    key_boxes: tuple[tuple[str, str], ...]  # (box_id, official_label)


# Independently authored from public IRS forms & instructions (ZERO imports from production tax_forms.py!)
INDEPENDENT_IRS_CATALOG: tuple[IndependentIrsFormSpec, ...] = (
    IndependentIrsFormSpec("W-2", "Form W-2 Wage and Tax Statement", "1545-0008", "https://www.irs.gov/pub/irs-pdf/fw2.pdf", (2023, 2024, 2025), "Box", (("1", "Wages, tips, other compensation"), ("2", "Federal income tax withheld"), ("3", "Social security wages"), ("4", "Social security tax withheld"))),
    IndependentIrsFormSpec("W-3", "Form W-3 Transmittal of Wage and Tax Statements", "1545-0008", "https://www.irs.gov/pub/irs-pdf/fw3.pdf", (2023, 2024, 2025), "Box", (("1", "Wages, tips, other compensation"), ("2", "Federal income tax withheld"))),
    IndependentIrsFormSpec("1099-INT", "Form 1099-INT Interest Income", "1545-0112", "https://www.irs.gov/pub/irs-pdf/f1099int.pdf", (2023, 2024, 2025), "Box", (("1", "Interest income"), ("4", "Federal income tax withheld"), ("8", "Tax-exempt interest"))),
    IndependentIrsFormSpec("1099-DIV", "Form 1099-DIV Dividends and Distributions", "1545-0110", "https://www.irs.gov/pub/irs-pdf/f1099div.pdf", (2023, 2024, 2025), "Box", (("1a", "Total ordinary dividends"), ("1b", "Qualified dividends"), ("2a", "Total capital gain distr."))),
    IndependentIrsFormSpec("1099-NEC", "Form 1099-NEC Nonemployee Compensation", "1545-0116", "https://www.irs.gov/pub/irs-pdf/f1099nec.pdf", (2023, 2024, 2025), "Box", (("1", "Nonemployee compensation"), ("4", "Federal income tax withheld"))),
    IndependentIrsFormSpec("1099-MISC", "Form 1099-MISC Miscellaneous Information", "1545-0115", "https://www.irs.gov/pub/irs-pdf/f1099msc.pdf", (2023, 2024, 2025), "Box", (("1", "Rents"), ("2", "Royalties"), ("3", "Other income"))),
    IndependentIrsFormSpec("1099-R", "Form 1099-R Distributions From Pensions", "1545-0119", "https://www.irs.gov/pub/irs-pdf/f1099r.pdf", (2023, 2024, 2025), "Box", (("1", "Gross distribution"), ("2a", "Taxable amount"))),
    IndependentIrsFormSpec("1099-B", "Form 1099-B Proceeds From Broker", "1545-0715", "https://www.irs.gov/pub/irs-pdf/f1099b.pdf", (2023, 2024, 2025), "Box", (("1d", "Proceeds"), ("1e", "Cost or other basis"))),
    IndependentIrsFormSpec("1098", "Form 1098 Mortgage Interest Statement", "1545-1380", "https://www.irs.gov/pub/irs-pdf/f1098.pdf", (2023, 2024, 2025), "Box", (("1", "Mortgage interest received"), ("2", "Outstanding mortgage principal"))),
    IndependentIrsFormSpec("1098-T", "Form 1098-T Tuition Statement", "1545-1574", "https://www.irs.gov/pub/irs-pdf/f1098t.pdf", (2023, 2024, 2025), "Box", (("1", "Payments received for qualified tuition"), ("5", "Scholarships or grants"))),
    IndependentIrsFormSpec("1095-A", "Form 1095-A Health Insurance Marketplace Statement", "1545-2232", "https://www.irs.gov/pub/irs-pdf/f1095a.pdf", (2023, 2024, 2025), "Line", (("33A", "Annual Enrollment Premiums"), ("33B", "Annual SLCSP Premium"))),
    IndependentIrsFormSpec("K-1 (1065)", "Schedule K-1 (Form 1065) Partner's Share of Income", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1065sk1.pdf", (2023, 2024, 2025), "Box", (("1", "Ordinary business income"), ("4c", "Guaranteed payments"))),
    IndependentIrsFormSpec("K-1 (1120-S)", "Schedule K-1 (Form 1120-S) Shareholder's Share of Income", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1120ssk.pdf", (2023, 2024, 2025), "Box", (("1", "Ordinary business income"), ("16", "Items affecting shareholder basis"))),
    IndependentIrsFormSpec("K-1 (1041)", "Schedule K-1 (Form 1041) Beneficiary's Share of Income", "1545-0092", "https://www.irs.gov/pub/irs-pdf/f1041sk1.pdf", (2023, 2024, 2025), "Box", (("1", "Interest income"), ("2a", "Ordinary dividends"))),
    IndependentIrsFormSpec("1040", "Form 1040 U.S. Individual Income Tax Return", "1545-0074", "https://www.irs.gov/pub/irs-pdf/f1040.pdf", (2023, 2024, 2025), "Line", (("1z", "Total wages"), ("11", "Adjusted gross income"), ("15", "Taxable income"))),
    IndependentIrsFormSpec("1065", "Form 1065 U.S. Return of Partnership Income", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1065.pdf", (2023, 2024, 2025), "Line", (("1a", "Gross receipts"), ("22", "Ordinary business income"))),
    IndependentIrsFormSpec("1120", "Form 1120 U.S. Corporation Income Tax Return", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1120.pdf", (2023, 2024, 2025), "Line", (("1a", "Gross receipts"), ("30", "Taxable income"))),
    IndependentIrsFormSpec("1120-S", "Form 1120-S U.S. Income Tax Return for an S Corporation", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1120s.pdf", (2023, 2024, 2025), "Line", (("1a", "Gross receipts"), ("21", "Ordinary business income"))),
    IndependentIrsFormSpec("1041", "Form 1041 U.S. Income Tax Return for Estates and Trusts", "1545-0092", "https://www.irs.gov/pub/irs-pdf/f1041.pdf", (2023, 2024, 2025), "Line", (("9", "Total income"), ("23", "Taxable income"))),
)

# Challenging date traps specified in Milestone 66 / DI-012
DATE_TRAP_CASES: tuple[dict[str, Any], ...] = (
    {
        "caseId": "codex_di012_bare_year_traps",
        "lines": [
            "2024 Form W-2",
            "Prepared 2026",
            "Printed 2025",
            "Preparation Date: 03/15/2026",
            "Filed 2025",
            "Tax Year Ending December 31, 2024",
            "Box 1 Wages, tips, other compensation $84,500.00",
            "Box 2 Federal income tax withheld $12,400.00",
        ],
        "expectedForm": "W-2",
        "expectedTaxYear": 2024,
        "expectedVerified": True,
        "expectedAmbiguous": False,
        "expectedBox1": Decimal("84500.00"),
    },
    {
        "caseId": "corrected_amended_form_with_2026_print",
        "lines": [
            "CORRECTED (if checked) [X]",
            "2023 Form 1099-DIV Dividends and Distributions",
            "Prepared in 2026   Printed 2026   Filed on 02/14/2026",
            "Box 1a Total ordinary dividends $4,820.00",
            "Box 1b Qualified dividends $3,150.00",
        ],
        "expectedForm": "1099-DIV",
        "expectedTaxYear": 2023,
        "expectedVerified": True,
        "expectedAmbiguous": False,
        "expectedCorrected": True,
        "expectedBox1a": Decimal("4820.00"),
    },
    {
        "caseId": "genuinely_ambiguous_competing_tax_years",
        "lines": [
            "Form W-2 Wage and Tax Statement",
            "Tax Year 2023",
            "Tax Year 2024",
            "Box 1 Wages, tips, other compensation $55,000.00",
        ],
        "expectedForm": "W-2",
        "expectedTaxYear": None,
        "expectedVerified": False,
        "expectedAmbiguous": True,
    },
    {
        "caseId": "unsupported_historical_revision_2018",
        "lines": [
            "2018 Form 1099-INT Interest Income",
            "Prepared 2026",
            "Box 1 Interest income $912.30",
        ],
        "expectedForm": "1099-INT",
        "expectedTaxYear": 2018,
        "expectedVerified": False,
        "expectedAmbiguous": False,
    },
    {
        "caseId": "missing_tax_year_with_only_prep_dates",
        "lines": [
            "Form 1099-NEC Nonemployee Compensation",
            "Prepared 2026",
            "Printed 2025",
            "Filed 2025",
            "Box 1 Nonemployee compensation $18,000.00",
        ],
        "expectedForm": "1099-NEC",
        "expectedTaxYear": None,
        "expectedVerified": False,
        "expectedAmbiguous": False,
    },
)


def _write_lines_pdf(path: Path, lines: list[str], *, use_fpdf: bool = False) -> Path:
    if use_fpdf:
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", "", 10)
        for ln in lines:
            pdf.cell(0, 8, ln.encode("latin-1", "replace").decode("latin-1"), new_x="LMARGIN", new_y="NEXT")
        pdf.output(str(path))
        return path
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 10)
    y = 740
    for ln in lines:
        c.drawString(64, y, ln)
        y -= 20
    c.showPage()
    c.save()
    return path


def run_independent_tax_oracle() -> dict[str, Any]:
    """Evaluate production recognize_tax_form_pdf ONLY at runtime against our independent IRS catalog."""
    from workpaper_engine.document_intelligence.tax_forms import recognize_tax_form_pdf

    total = 0
    passed = 0
    failures: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="ledgerpdf-tax-oracle-") as td:
        root = Path(td)

        # 1. All 19 official IRS forms x 3 supported revisions (57 cases) + 19 unsupported 2019 revisions = 76 cases
        for idx, spec in enumerate(INDEPENDENT_IRS_CATALOG):
            for yr in (*spec.supported_revisions, 2019):
                total += 1
                box_id, box_lbl = spec.key_boxes[0]
                amt = Decimal("12500.00") + Decimal(idx * 175)
                lines = [
                    f"{yr} {spec.official_title}",
                    f"OMB No. {spec.omb_control_no}",
                    "Prepared 2026   Printed 2026   Filed 2026",
                    f"{spec.prefix} {box_id} {box_lbl} ${amt:,.2f}",
                ]
                pdf = _write_lines_pdf(root / f"{spec.form_code.replace(' ', '_')}_{yr}.pdf", lines, use_fpdf=(idx % 2 == 1))
                res = recognize_tax_form_pdf(pdf)
                exp_ver = yr in spec.supported_revisions
                if exp_ver:
                    b = next((x for x in res.boxes if x.box_number == box_id), None)
                    ok = (
                        res.form_type == spec.form_code
                        and res.tax_year == yr
                        and res.revision_verified is True
                        and b is not None
                        and b.parsed_amount is not None
                        and b.parsed_amount.amount == amt
                    )
                else:
                    ok = (
                        res.form_type == spec.form_code
                        and res.tax_year == yr
                        and res.revision_verified is False
                        and res.refused_unknown_revision is True
                    )
                if ok:
                    passed += 1
                else:
                    failures.append({
                        "case": f"{spec.form_code}_{yr}",
                        "expected": {"form": spec.form_code, "year": yr, "verified": exp_ver, "box": box_id, "amt": str(amt)},
                        "got": {"form": res.form_type, "year": res.tax_year, "verified": res.revision_verified, "refused": res.refused_unknown_revision, "boxes": [(x.box_number, x.raw_value) for x in res.boxes]},
                    })

        # 2. All challenging DI-012 date trap cases
        for tc in DATE_TRAP_CASES:
            total += 1
            pdf = _write_lines_pdf(root / f"{tc['caseId']}.pdf", tc["lines"], use_fpdf=True)
            res = recognize_tax_form_pdf(pdf)
            ok = (
                res.form_type == tc["expectedForm"]
                and res.tax_year == tc["expectedTaxYear"]
                and res.revision_verified == tc["expectedVerified"]
                and res.tax_year_ambiguous == tc["expectedAmbiguous"]
            )
            if tc.get("expectedCorrected"):
                ok = ok and bool(res.flags.get("corrected"))
            if "expectedBox1" in tc:
                b1 = next((x for x in res.boxes if x.box_number == "1"), None)
                ok = ok and b1 is not None and b1.parsed_amount is not None and b1.parsed_amount.amount == tc["expectedBox1"]
            if "expectedBox1a" in tc:
                b1a = next((x for x in res.boxes if x.box_number == "1a"), None)
                ok = ok and b1a is not None and b1a.parsed_amount is not None and b1a.parsed_amount.amount == tc["expectedBox1a"]
            if ok:
                passed += 1
            else:
                failures.append({
                    "case": tc["caseId"],
                    "expected": {k: str(v) for k, v in tc.items() if k.startswith("expected")},
                    "got": {
                        "form": res.form_type,
                        "year": res.tax_year,
                        "verified": res.revision_verified,
                        "ambiguous": res.tax_year_ambiguous,
                        "candidates": res.candidate_tax_years,
                        "otherDates": res.other_dates,
                    },
                })

    return {
        "oracleImportsProductionRegistry": False,
        "formsCovered": len(INDEPENDENT_IRS_CATALOG),
        "totalCases": total,
        "passedCases": passed,
        "passRate": round(passed / max(1, total), 5),
        "failures": failures,
    }


if __name__ == "__main__":
    print(json.dumps(run_independent_tax_oracle(), indent=2))
