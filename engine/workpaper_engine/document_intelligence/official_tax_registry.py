"""Milestone 93: Explicit Official IRS Tax Form Supported-Revision Registry.

Strictly distinguishes four verification tiers and NEVER misrepresents synthetic
testing as official IRS blank-form verification:
  - OFFICIAL_FORM_VERIFIED: Verified against an actual retrieved blank IRS PDF with
    recorded URL, retrieval date, source file SHA-256, page count, and AcroForm/box geometry.
  - SYNTHETIC_TESTED: Verified against independent synthetic IRS specification fixtures
    (tools/document-intelligence/independent_tax_oracle.py), NOT yet verified against
    downloaded official IRS blank PDFs in this air-gapped environment.
  - EXPERIMENTAL: Partial support; requires mandatory human review.
  - UNSUPPORTED: Refused by production tax recognizer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
from typing import Any

import pypdf

VERIFICATION_TIERS: tuple[str, ...] = (
    "OFFICIAL_FORM_VERIFIED",
    "SYNTHETIC_TESTED",
    "EXPERIMENTAL",
    "UNSUPPORTED",
)


@dataclass(frozen=True)
class TaxFormRevisionEntry:
    form_code: str
    official_name: str
    revision_year: int
    verification_status: str  # One of VERIFICATION_TIERS
    official_source_url: str
    omb_control_no: str
    retrieval_date: str | None = None
    source_file_sha256: str | None = None
    page_count: int | None = None
    key_boxes: tuple[str, ...] = ()
    interpretation_rules: tuple[str, ...] = ()
    known_limitations: str = "Verified on independent synthetic fixtures only in offline sandbox; run verify_official_irs_forms.py with blank IRS PDFs on a connected host for OFFICIAL_FORM_VERIFIED status."

    def to_dict(self) -> dict[str, Any]:
        return {
            "formCode": self.form_code,
            "officialName": self.official_name,
            "revisionYear": self.revision_year,
            "verificationStatus": self.verification_status,
            "officialSourceUrl": self.official_source_url,
            "ombControlNo": self.omb_control_no,
            "retrievalDate": self.retrieval_date,
            "sourceFileSha256": self.source_file_sha256,
            "pageCount": self.page_count,
            "keyBoxes": list(self.key_boxes),
            "interpretationRules": list(self.interpretation_rules),
            "knownLimitations": self.known_limitations,
        }


_CORE_IRS_FORMS: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("W-2", "Form W-2 Wage and Tax Statement", "1545-0008", "https://www.irs.gov/pub/irs-pdf/fw2.pdf", ("1", "2", "3", "4", "5", "6")),
    ("W-3", "Form W-3 Transmittal of Wage and Tax Statements", "1545-0008", "https://www.irs.gov/pub/irs-pdf/fw3.pdf", ("1", "2")),
    ("1099-INT", "Form 1099-INT Interest Income", "1545-0112", "https://www.irs.gov/pub/irs-pdf/f1099int.pdf", ("1", "4", "8")),
    ("1099-DIV", "Form 1099-DIV Dividends and Distributions", "1545-0110", "https://www.irs.gov/pub/irs-pdf/f1099div.pdf", ("1a", "1b", "2a")),
    ("1099-NEC", "Form 1099-NEC Nonemployee Compensation", "1545-0116", "https://www.irs.gov/pub/irs-pdf/f1099nec.pdf", ("1", "4")),
    ("1099-MISC", "Form 1099-MISC Miscellaneous Information", "1545-0115", "https://www.irs.gov/pub/irs-pdf/f1099msc.pdf", ("1", "2", "3")),
    ("1099-R", "Form 1099-R Distributions From Pensions", "1545-0119", "https://www.irs.gov/pub/irs-pdf/f1099r.pdf", ("1", "2a")),
    ("1099-B", "Form 1099-B Proceeds From Broker", "1545-0715", "https://www.irs.gov/pub/irs-pdf/f1099b.pdf", ("1d", "1e")),
    ("1098", "Form 1098 Mortgage Interest Statement", "1545-1380", "https://www.irs.gov/pub/irs-pdf/f1098.pdf", ("1", "2")),
    ("1098-T", "Form 1098-T Tuition Statement", "1545-1574", "https://www.irs.gov/pub/irs-pdf/f1098t.pdf", ("1", "5")),
    ("1095-A", "Form 1095-A Health Insurance Marketplace Statement", "1545-2232", "https://www.irs.gov/pub/irs-pdf/f1095a.pdf", ("33A", "33B")),
    ("K-1 (1065)", "Schedule K-1 (Form 1065) Partner's Share of Income", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1065sk1.pdf", ("1", "4c")),
    ("K-1 (1120-S)", "Schedule K-1 (Form 1120-S) Shareholder's Share of Income", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1120ssk.pdf", ("1", "16")),
    ("K-1 (1041)", "Schedule K-1 (Form 1041) Beneficiary's Share of Income", "1545-0092", "https://www.irs.gov/pub/irs-pdf/f1041sk1.pdf", ("1", "2a")),
    ("1040", "Form 1040 U.S. Individual Income Tax Return", "1545-0074", "https://www.irs.gov/pub/irs-pdf/f1040.pdf", ("1z", "11", "15")),
    ("1065", "Form 1065 U.S. Return of Partnership Income", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1065.pdf", ("1a", "22")),
    ("1120", "Form 1120 U.S. Corporation Income Tax Return", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1120.pdf", ("1a", "30")),
    ("1120-S", "Form 1120-S U.S. Income Tax Return for an S Corporation", "1545-0123", "https://www.irs.gov/pub/irs-pdf/f1120s.pdf", ("1a", "21")),
    ("1041", "Form 1041 U.S. Income Tax Return for Estates and Trusts", "1545-0092", "https://www.irs.gov/pub/irs-pdf/f1041.pdf", ("9", "23")),
)


def build_supported_revision_registry() -> list[TaxFormRevisionEntry]:
    """Return the complete honest revision registry separating SYNTHETIC_TESTED from UNSUPPORTED & OFFICIAL_FORM_VERIFIED."""
    entries: list[TaxFormRevisionEntry] = []
    for code, name, omb, url, boxes in _CORE_IRS_FORMS:
        for yr in (2023, 2024, 2025):
            entries.append(
                TaxFormRevisionEntry(
                    form_code=code,
                    official_name=name,
                    revision_year=yr,
                    verification_status="SYNTHETIC_TESTED",
                    official_source_url=url,
                    omb_control_no=omb,
                    key_boxes=boxes,
                    interpretation_rules=(
                        "Scrub non-tax-year dates (Prepared/Printed/Filed/Date Signed) before tax-year selection",
                        "Refuse ambiguous competing tax years rather than guessing",
                        "Redact SSN/EIN/ITIN from logs and summaries",
                    ),
                )
            )
        entries.append(
            TaxFormRevisionEntry(
                form_code=code,
                official_name=name,
                revision_year=2019,
                verification_status="UNSUPPORTED",
                official_source_url=url,
                omb_control_no=omb,
                key_boxes=boxes,
                known_limitations="Historical pre-2023 revision explicitly refused by production recognizer.",
            )
        )
    return entries


def inspect_official_blank_irs_pdf(
    pdf_path: str | Path,
    *,
    form_code: str,
    revision_year: int,
    official_source_url: str,
    retrieval_date: str,
) -> dict[str, Any]:
    """Deterministically inspect a genuine downloaded blank IRS PDF and record its exact provenance & AcroForm geometry."""
    p = Path(pdf_path)
    raw_bytes = p.read_bytes()
    file_sha = hashlib.sha256(raw_bytes).hexdigest()
    reader = pypdf.PdfReader(str(p))
    fields = reader.get_fields() or {}
    field_names = sorted(fields.keys())
    return {
        "formCode": form_code,
        "revisionYear": revision_year,
        "officialSourceUrl": official_source_url,
        "retrievalDate": retrieval_date,
        "sourceFileSha256": file_sha,
        "pageCount": len(reader.pages),
        "acroFormFieldCount": len(field_names),
        "fieldNamesSample": field_names[:40],
        "verificationStatus": "OFFICIAL_FORM_VERIFIED",
    }
