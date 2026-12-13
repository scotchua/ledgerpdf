"""Phase 4 RC2 Tests (Milestones 91-94): Commercial & Client-Facing Excel, Official Tax Registry, & Office Reconstruction."""

from __future__ import annotations

import tempfile
from pathlib import Path

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence.export_excel import EXCEL_PROFILES, ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.official_tax_registry import (
    VERIFICATION_TIERS,
    build_supported_revision_registry,
    inspect_official_blank_irs_pdf,
)


def _make_pdf(path: Path) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(72, 745, "Client Financial Schedule — FY2024")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 710, "Account"); c.drawRightString(360, 710, "2023"); c.drawRightString(490, 710, "2024")
    c.line(70, 704, 495, 704)
    c.setFont("Helvetica", 10)
    c.drawString(72, 686, "Cash"); c.drawRightString(360, 686, "$25,000.00"); c.drawRightString(490, 686, "$31,500.00")
    c.drawString(72, 668, "Receivables"); c.drawRightString(360, 668, "$15,000.00"); c.drawRightString(490, 668, "$18,500.00")
    c.line(70, 660, 495, 660)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(72, 646, "Total"); c.drawRightString(360, 646, "$40,000.00"); c.drawRightString(490, 646, "$50,000.00")
    c.line(70, 640, 495, 640)
    c.showPage()
    c.save()
    return path


def test_m92_client_facing_profile_excludes_internal_workpaper_sheets_and_metadata() -> None:
    """M92: client_facing Excel export excludes Reconciliation/Source_Provenance & private metadata while keeping commercial print setup."""
    assert "client_facing" in EXCEL_PROFILES
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        pdf = _make_pdf(root / "sched.pdf")
        out_client = root / "client.xlsx"
        out_workpaper = root / "workpaper.xlsx"

        export_pdf_to_excel(pdf, out_client, options=ExcelExportOptions(profile="client_facing", include_reconciliation_sheet=True, include_provenance_sheet=True, overwrite=True))
        export_pdf_to_excel(pdf, out_workpaper, options=ExcelExportOptions(profile="evidence_linked", overwrite=True))

        wb_c = openpyxl.load_workbook(out_client)
        assert "Reconciliation" not in wb_c.sheetnames
        assert "Source_Provenance" not in wb_c.sheetnames
        assert (wb_c.properties.creator or "") == ""
        ws = wb_c.active
        assert ws.sheet_properties.pageSetUpPr.fitToPage is True
        assert ws.page_setup.fitToWidth == 1
        assert ws.auto_filter.ref is not None
        wb_c.close()

        wb_w = openpyxl.load_workbook(out_workpaper)
        assert "Reconciliation" in wb_w.sheetnames
        assert "Source_Provenance" in wb_w.sheetnames
        wb_w.close()


def test_m93_official_tax_registry_honestly_separates_synthetic_from_official() -> None:
    """M93: Registry distinguishes OFFICIAL_FORM_VERIFIED, SYNTHETIC_TESTED, EXPERIMENTAL, UNSUPPORTED and never fakes official verification."""
    assert set(VERIFICATION_TIERS) == {"OFFICIAL_FORM_VERIFIED", "SYNTHETIC_TESTED", "EXPERIMENTAL", "UNSUPPORTED"}
    entries = build_supported_revision_registry()
    assert len(entries) == 19 * 4
    # In offline build, ZERO entries may claim OFFICIAL_FORM_VERIFIED without an ingested blank IRS PDF!
    assert all(e.verification_status != "OFFICIAL_FORM_VERIFIED" for e in entries)
    assert sum(1 for e in entries if e.verification_status == "SYNTHETIC_TESTED") == 19 * 3
    assert sum(1 for e in entries if e.verification_status == "UNSUPPORTED") == 19

    # Deterministic official-form inspector works when given a local PDF
    with tempfile.TemporaryDirectory() as td:
        p = _make_pdf(Path(td) / "blank_w2.pdf")
        insp = inspect_official_blank_irs_pdf(p, form_code="W-2", revision_year=2024, official_source_url="https://www.irs.gov/pub/irs-pdf/fw2.pdf", retrieval_date="2026-12-13")
        assert insp["verificationStatus"] == "OFFICIAL_FORM_VERIFIED"
        assert len(insp["sourceFileSha256"]) == 64 and insp["pageCount"] == 1
