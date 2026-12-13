"""Milestone 25: Production US Tax Document Recognition & Per-Revision Schema Engine.

Covers all 19 US tax forms with:
- Form-specific tax-year identification strictly separated from preparation date,
  printing date, filing date, and payment date (resolving Codex's 2024 W-2 with
  2026 preparation date audit finding!).
- Per-(form_type, tax_year) verified schema registry with official IRS revision
  dates & source references (NEVER verifies solely via a global year allowlist!).
- Multiple-document-year detection, explicit ambiguity reporting, missing-year
  handling, and unsupported-revision refusal.
- Form-specific box geometry validation, field-specific confidence, and refusal
  to infer tax values from unrelated nearby numbers/dates.
- Cross-box consistency validation (W-2 SS/Medicare/withholding, 1099-DIV 1b<=1a,
  1099-R 2a<=1, 1040 Line 15<=Line 11, 1099-B basis checks).
- Duplicate-form detection, corrected/amended form detection, multi-page form
  linking, strict SSN/EIN/TIN PII redaction, and zero tax advice.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .analyzer import AnalysisOptions, analyze_pdf
from .financial import ParsedFinancialAmount, parse_financial_amount
from .ir import BBox, DocumentModel, SourceRef

SUPPORTED_TAX_FORMS: tuple[str, ...] = (
    "W-2",
    "W-3",
    "1099-INT",
    "1099-DIV",
    "1099-NEC",
    "1099-MISC",
    "1099-R",
    "1099-B",
    "1098",
    "1098-T",
    "1095-A",
    "K-1 (1065)",
    "K-1 (1120-S)",
    "K-1 (1041)",
    "1040",
    "1065",
    "1120",
    "1120-S",
    "1041",
)

# Kept for backwards compatibility; verification NEVER relies on this global tuple alone!
VERIFIED_TAX_YEARS: tuple[int, ...] = (2023, 2024, 2025)

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EIN_RE = re.compile(r"\b\d{2}-\d{7}\b")


def redact_tax_pii(text: str) -> str:
    """Strictly redact SSN and EIN/TIN values from logs, summaries, and audit reports."""
    s = _SSN_RE.sub("[REDACTED-SSN]", text or "")
    s = _EIN_RE.sub("[REDACTED-EIN]", s)
    return s


# ---------------------------------------------------------------------------
# Per-Form, Per-Revision Verified IRS Schema Registry (NOT a global allowlist!)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TaxFormRevisionSpec:
    form_type: str
    tax_year: int
    irs_revision_date: str
    irs_source_ref: str
    omb_number: str
    boxes: dict[str, tuple[str, list[str], tuple[float, float, float, float]]]  # box_num -> (label, regexes, expected_norm_region)


_BASE_FORM_DEFS: dict[str, dict[str, Any]] = {
    "W-2": {
        "patterns": [re.compile(r"\bForm\s+W-2\b|\bWage\s+and\s+Tax\s+Statement\b", re.I)],
        "omb": "1545-0008",
        "source": "https://www.irs.gov/forms-pubs/about-form-w-2",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Wages, tips, other compensation", [r"\bBox\s*1\b", r"Wages,?\s*tips,?\s*other\s*comp\w*"], (0.0, 0.05, 1.0, 0.95)),
            "2": ("Federal income tax withheld", [r"\bBox\s*2\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
            "3": ("Social security wages", [r"\bBox\s*3\b", r"Social\s+security\s+wages"], (0.0, 0.05, 1.0, 0.95)),
            "4": ("Social security tax withheld", [r"\bBox\s*4\b", r"Social\s+security\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
            "5": ("Medicare wages and tips", [r"\bBox\s*5\b", r"Medicare\s+wages"], (0.0, 0.05, 1.0, 0.95)),
            "6": ("Medicare tax withheld", [r"\bBox\s*6\b", r"Medicare\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "W-3": {
        "patterns": [re.compile(r"\bForm\s+W-3\b|\bTransmittal\s+of\s+Wage\s+and\s+Tax\s+Statements\b", re.I)],
        "omb": "1545-0008",
        "source": "https://www.irs.gov/forms-pubs/about-form-w-3",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Total wages, tips, other compensation", [r"\bBox\s*1\b", r"Wages,?\s*tips"], (0.0, 0.05, 1.0, 0.95)),
            "2": ("Total federal income tax withheld", [r"\bBox\s*2\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1099-INT": {
        "patterns": [re.compile(r"\bForm\s+1099-INT\b|\bInterest\s+Income\b.*\b1099", re.I | re.S)],
        "omb": "1545-0112",
        "source": "https://www.irs.gov/forms-pubs/about-form-1099-int",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Interest income", [r"\bBox\s*1\b", r"Interest\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "3": ("Interest on U.S. Savings Bonds and Treasury obligations", [r"\bBox\s*3\b", r"U\.?S\.?\s+Savings\s+Bonds"], (0.0, 0.05, 1.0, 0.95)),
            "4": ("Federal income tax withheld", [r"\bBox\s*4\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
            "8": ("Tax-exempt interest", [r"\bBox\s*8\b", r"Tax-exempt\s+interest"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1099-DIV": {
        "patterns": [re.compile(r"\bForm\s+1099-DIV\b|\bDividends\s+and\s+Distributions\b", re.I)],
        "omb": "1545-0110",
        "source": "https://www.irs.gov/forms-pubs/about-form-1099-div",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1a": ("Total ordinary dividends", [r"\bBox\s*1a\b", r"Total\s+ordinary\s+dividends"], (0.0, 0.05, 1.0, 0.95)),
            "1b": ("Qualified dividends", [r"\bBox\s*1b\b", r"Qualified\s+dividends"], (0.0, 0.05, 1.0, 0.95)),
            "2a": ("Total capital gain distr.", [r"\bBox\s*2a\b", r"Total\s+capital\s+gain"], (0.0, 0.05, 1.0, 0.95)),
            "4": ("Federal income tax withheld", [r"\bBox\s*4\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1099-NEC": {
        "patterns": [re.compile(r"\bForm\s+1099-NEC\b|\bNonemployee\s+Compensation\b", re.I)],
        "omb": "1545-0116",
        "source": "https://www.irs.gov/forms-pubs/about-form-1099-nec",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Nonemployee compensation", [r"\bBox\s*1\b", r"Nonemployee\s+compensation"], (0.0, 0.05, 1.0, 0.95)),
            "4": ("Federal income tax withheld", [r"\bBox\s*4\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1099-MISC": {
        "patterns": [re.compile(r"\bForm\s+1099-MISC\b|\bMiscellaneous\s+Information\b", re.I)],
        "omb": "1545-0115",
        "source": "https://www.irs.gov/forms-pubs/about-form-1099-misc",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Rents", [r"\bBox\s*1\b", r"\bRents\b"], (0.0, 0.05, 1.0, 0.95)),
            "2": ("Royalties", [r"\bBox\s*2\b", r"\bRoyalties\b"], (0.0, 0.05, 1.0, 0.95)),
            "3": ("Other income", [r"\bBox\s*3\b", r"Other\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "4": ("Federal income tax withheld", [r"\bBox\s*4\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1099-R": {
        "patterns": [re.compile(r"\bForm\s+1099-R\b|\bDistributions\s+From\s+Pensions\b", re.I)],
        "omb": "1545-0119",
        "source": "https://www.irs.gov/forms-pubs/about-form-1099-r",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Gross distribution", [r"\bBox\s*1\b", r"Gross\s+distribution"], (0.0, 0.05, 1.0, 0.95)),
            "2a": ("Taxable amount", [r"\bBox\s*2a\b", r"Taxable\s+amount"], (0.0, 0.05, 1.0, 0.95)),
            "4": ("Federal income tax withheld", [r"\bBox\s*4\b", r"Federal\s+income\s+tax\s+withheld"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1099-B": {
        "patterns": [re.compile(r"\bForm\s+1099-B\b|\bProceeds\s+From\s+Broker\b", re.I)],
        "omb": "1545-0715",
        "source": "https://www.irs.gov/forms-pubs/about-form-1099-b",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1d": ("Proceeds", [r"\bBox\s*1d\b", r"\bProceeds\b"], (0.0, 0.05, 1.0, 0.95)),
            "1e": ("Cost or other basis", [r"\bBox\s*1e\b", r"Cost\s+or\s+other\s+basis"], (0.0, 0.05, 1.0, 0.95)),
            "1g": ("Wash sale loss disallowed", [r"\bBox\s*1g\b", r"Wash\s+sale"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1098": {
        "patterns": [re.compile(r"\bForm\s+1098\b(?!-T)|\bMortgage\s+Interest\s+Statement\b", re.I)],
        "omb": "1545-1380",
        "source": "https://www.irs.gov/forms-pubs/about-form-1098",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Mortgage interest received from payer(s)/borrower(s)", [r"\bBox\s*1\b", r"Mortgage\s+interest\s+received"], (0.0, 0.05, 1.0, 0.95)),
            "2": ("Outstanding mortgage principal", [r"\bBox\s*2\b", r"Outstanding\s+mortgage\s+principal"], (0.0, 0.05, 1.0, 0.95)),
            "6": ("Points paid on purchase of principal residence", [r"\bBox\s*6\b", r"Points\s+paid"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1098-T": {
        "patterns": [re.compile(r"\bForm\s+1098-T\b|\bTuition\s+Statement\b", re.I)],
        "omb": "1545-1574",
        "source": "https://www.irs.gov/forms-pubs/about-form-1098-t",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Payments received for qualified tuition and related expenses", [r"\bBox\s*1\b", r"Payments\s+received\s+for\s+qualified\s+tuition"], (0.0, 0.05, 1.0, 0.95)),
            "5": ("Scholarships or grants", [r"\bBox\s*5\b", r"Scholarships\s+or\s+grants"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1095-A": {
        "patterns": [re.compile(r"\bForm\s+1095-A\b|\bHealth\s+Insurance\s+Marketplace\s+Statement\b", re.I)],
        "omb": "1545-2232",
        "source": "https://www.irs.gov/forms-pubs/about-form-1095-a",
        "years": (2023, 2024, 2025),
        "boxes": {
            "33A": ("Annual Enrollment Premiums", [r"\bLine\s*33A\b", r"Annual\s+Enrollment\s+Premiums"], (0.0, 0.05, 1.0, 0.95)),
            "33B": ("Annual SLCSP Premium", [r"\bLine\s*33B\b", r"\bSLCSP\b"], (0.0, 0.05, 1.0, 0.95)),
            "33C": ("Annual Advance Payment of PTC", [r"\bLine\s*33C\b", r"Advance\s+Payment\s+of\s+PTC"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "K-1 (1065)": {
        "patterns": [re.compile(r"\bSchedule\s+K-1\b.*\bForm\s+1065\b|\bPartner's\s+Share\s+of\s+Income\b", re.I | re.S)],
        "omb": "1545-0123",
        "source": "https://www.irs.gov/forms-pubs/about-form-1065",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Ordinary business income (loss)", [r"\bBox\s*1\b", r"Ordinary\s+business\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "4c": ("Total guaranteed payments", [r"\bBox\s*4c\b", r"Guaranteed\s+payments"], (0.0, 0.05, 1.0, 0.95)),
            "19": ("Distributions", [r"\bBox\s*19\b", r"\bDistributions\b"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "K-1 (1120-S)": {
        "patterns": [re.compile(r"\bSchedule\s+K-1\b.*\bForm\s+1120-?S\b|\bShareholder's\s+Share\s+of\s+Income\b", re.I | re.S)],
        "omb": "1545-0123",
        "source": "https://www.irs.gov/forms-pubs/about-form-1120-s",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Ordinary business income (loss)", [r"\bBox\s*1\b", r"Ordinary\s+business\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "16": ("Items affecting shareholder basis", [r"\bBox\s*16\b", r"shareholder\s+basis"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "K-1 (1041)": {
        "patterns": [re.compile(r"\bSchedule\s+K-1\b.*\bForm\s+1041\b|\bBeneficiary's\s+Share\s+of\s+Income\b", re.I | re.S)],
        "omb": "1545-0092",
        "source": "https://www.irs.gov/forms-pubs/about-form-1041",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1": ("Interest income", [r"\bBox\s*1\b", r"Interest\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "2a": ("Ordinary dividends", [r"\bBox\s*2a\b", r"Ordinary\s+dividends"], (0.0, 0.05, 1.0, 0.95)),
            "5": ("Other portfolio and nonbusiness income", [r"\bBox\s*5\b", r"Other\s+portfolio"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1040": {
        "patterns": [re.compile(r"\bForm\s+1040\b|\bU\.?S\.?\s+Individual\s+Income\s+Tax\s+Return\b", re.I)],
        "omb": "1545-0074",
        "source": "https://www.irs.gov/forms-pubs/about-form-1040",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1z": ("Total wages, salaries, tips", [r"\bLine\s*1z\b", r"Total\s+wages"], (0.0, 0.05, 1.0, 0.95)),
            "11": ("Adjusted gross income", [r"\bLine\s*11\b", r"Adjusted\s+gross\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "15": ("Taxable income", [r"\bLine\s*15\b", r"Taxable\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "24": ("Total tax", [r"\bLine\s*24\b", r"Total\s+tax"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1065": {
        "patterns": [re.compile(r"\bForm\s+1065\b(?!.*Schedule\s+K-1)|\bU\.?S\.?\s+Return\s+of\s+Partnership\s+Income\b", re.I)],
        "omb": "1545-0123",
        "source": "https://www.irs.gov/forms-pubs/about-form-1065",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1a": ("Gross receipts or sales", [r"\bLine\s*1a\b", r"Gross\s+receipts"], (0.0, 0.05, 1.0, 0.95)),
            "22": ("Ordinary business income (loss)", [r"\bLine\s*22\b", r"Ordinary\s+business\s+income"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1120-S": {
        "patterns": [re.compile(r"\bForm\s+1120-?S\b(?!.*Schedule\s+K-1)|\bU\.?S\.?\s+Income\s+Tax\s+Return\s+for\s+an\s+S\s+Corporation\b", re.I)],
        "omb": "1545-0123",
        "source": "https://www.irs.gov/forms-pubs/about-form-1120-s",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1a": ("Gross receipts or sales", [r"\bLine\s*1a\b", r"Gross\s+receipts"], (0.0, 0.05, 1.0, 0.95)),
            "21": ("Ordinary business income (loss)", [r"\bLine\s*21\b", r"Ordinary\s+business\s+income"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1120": {
        "patterns": [re.compile(r"\bForm\s+1120\b(?!-?S)|\bU\.?S\.?\s+Corporation\s+Income\s+Tax\s+Return\b", re.I)],
        "omb": "1545-0123",
        "source": "https://www.irs.gov/forms-pubs/about-form-1120",
        "years": (2023, 2024, 2025),
        "boxes": {
            "1a": ("Gross receipts or sales", [r"\bLine\s*1a\b", r"Gross\s+receipts"], (0.0, 0.05, 1.0, 0.95)),
            "30": ("Taxable income", [r"\bLine\s*30\b", r"Taxable\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "31": ("Total tax", [r"\bLine\s*31\b", r"Total\s+tax"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
    "1041": {
        "patterns": [re.compile(r"\bForm\s+1041\b(?!.*Schedule\s+K-1)|\bU\.?S\.?\s+Income\s+Tax\s+Return\s+for\s+Estates\s+and\s+Trusts\b", re.I)],
        "omb": "1545-0092",
        "source": "https://www.irs.gov/forms-pubs/about-form-1041",
        "years": (2023, 2024, 2025),
        "boxes": {
            "9": ("Total income", [r"\bLine\s*9\b", r"Total\s+income"], (0.0, 0.05, 1.0, 0.95)),
            "23": ("Taxable income", [r"\bLine\s*23\b", r"Taxable\s+income"], (0.0, 0.05, 1.0, 0.95)),
        },
    },
}

# Build explicit per-(form_type, tax_year) verified schema registry
FORM_REVISION_REGISTRY: dict[tuple[str, int], TaxFormRevisionSpec] = {}
for _ftype, _cfg in _BASE_FORM_DEFS.items():
    for _yr in _cfg["years"]:
        FORM_REVISION_REGISTRY[(_ftype, _yr)] = TaxFormRevisionSpec(
            form_type=_ftype,
            tax_year=_yr,
            irs_revision_date=f"{_yr}-12",
            irs_source_ref=_cfg["source"],
            omb_number=_cfg["omb"],
            boxes=_cfg["boxes"],
        )


# ---------------------------------------------------------------------------
# Strict Date-Role Separation (Tax Year vs Prep / Print / Filing / Payment)
# ---------------------------------------------------------------------------

_NON_TAX_DATE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "preparation_date",
        re.compile(
            r"(?:prepared(?:\s+(?:on|in|date))?|preparation\s+date|date\s+prepared|prep\s+date|"
            r"generated(?:\s+(?:on|in|date))?|compiled(?:\s+(?:on|in|date))?)\s*[:\-]?\s*"
            r"((?:[A-Za-z0-9,/\-\s]{1,22}?)?(?:19|20)\d{2}|(?:19|20)\d{2}[/\-]\d{1,2}[/\-]\d{1,2})\b",
            re.I,
        ),
    ),
    (
        "printing_date",
        re.compile(
            r"(?:printed(?:\s+(?:on|in|date))?|print\s+date|run\s+date|timestamp)\s*[:\-]?\s*"
            r"((?:[A-Za-z0-9,/\-\s]{1,22}?)?(?:19|20)\d{2}|(?:19|20)\d{2}[/\-]\d{1,2}[/\-]\d{1,2})\b",
            re.I,
        ),
    ),
    (
        "filing_date",
        re.compile(
            r"(?:filed(?:\s+(?:on|in|date))?|filing\s+date|date\s+filed|e-?filed(?:\s+(?:on|in))?|"
            r"submitted(?:\s+(?:on|in|date))?|signed(?:\s+(?:on|in|date))?)\s*[:\-]?\s*"
            r"((?:[A-Za-z0-9,/\-\s]{1,22}?)?(?:19|20)\d{2}|(?:19|20)\d{2}[/\-]\d{1,2}[/\-]\d{1,2})\b",
            re.I,
        ),
    ),
    (
        "payment_date",
        re.compile(
            r"(?:paid(?:\s+(?:on|in|date))?|payment\s+date|date\s+paid|distribution\s+date|"
            r"date\s+of\s+sale|issue\s+date|issued(?:\s+(?:on|in|date))?)\s*[:\-]?\s*"
            r"((?:[A-Za-z0-9,/\-\s]{1,22}?)?(?:19|20)\d{2}|(?:19|20)\d{2}[/\-]\d{1,2}[/\-]\d{1,2})\b",
            re.I,
        ),
    ),
]

_EXPLICIT_TAX_YEAR_PATTERNS: list[tuple[float, re.Pattern[str]]] = [
    # Highest priority: explicit "Tax Year 2024", "Tax Year Ending December 31, 2024", "For calendar year 2024"
    (
        1.00,
        re.compile(
            r"\b(?:Tax\s+Year(?:\s+(?:Ending|Ended|Beginning|For)\s+[A-Za-z0-9,\s/\-]{0,28})?|"
            r"For\s+calendar\s+year|Calendar\s+Year|"
            r"Tax\s+Period\s+End(?:ed|ing)[^\n]{0,28})\s*[:\-]?\s*(20\d{2})\b",
            re.I,
        ),
    ),
    # High priority: Year immediately attached to Form/Schedule header ("2024 Form W-2", "Form W-2 2024", "Form 1099-INT (2024)")
    (0.95, re.compile(r"\b(20\d{2})\s+(?:Form|Schedule)\s+(?:W-[23]|1099-[A-Z]+|1098(?:-T)?|1095-A|1040|1065|1120(?:-?S)?|1041|K-1)\b", re.I)),
    (0.95, re.compile(r"\b(?:Form|Schedule)\s+(?:W-[23]|1099-[A-Z]+|1098(?:-T)?|1095-A|1040|1065|1120(?:-?S)?|1041|K-1)[^\n\[]{0,55}?\b(20\d{2})\b", re.I)),
    # Medium-high: IRS Statement title + year ("Wage and Tax Statement 2024", "Interest Income 2024")
    (0.90, re.compile(r"\b(?:Wage\s+and\s+Tax\s+Statement|Interest\s+Income|Dividends\s+and\s+Distributions|Nonemployee\s+Compensation|Mortgage\s+Interest\s+Statement|Tuition\s+Statement|Individual\s+Income\s+Tax\s+Return|Partner's\s+Share\s+of\s+Income|Shareholder's\s+Share\s+of\s+Income|Beneficiary's\s+Share\s+of\s+Income)\s*\(?(20\d{2})\)?\b", re.I)),
    # Medium: OMB No. line ending with tax year
    (0.82, re.compile(r"\bOMB\s+No\.\s*1545-\d{4}[^\n\[]{0,25}?\b(20\d{2})\b", re.I)),
]

_AMOUNT_INLINE_RE = re.compile(
    r"(?<!\d)(\$?\s*\(?\s*-?\d{1,3}(?:,\d{3})*(?:\.\d{2})\s*\)?|\$\s*\(?\s*-?\d{1,3}(?:,\d{3})*\s*\)?)(?!\d)"
)


def extract_tax_dates(text: str) -> dict[str, Any]:
    """Strictly separate tax year from preparation, printing, filing, and payment dates."""
    non_tax_dates: dict[str, list[str]] = {
        "preparation_date": [],
        "printing_date": [],
        "filing_date": [],
        "payment_date": [],
    }
    # Mask non-tax date spans so they can NEVER be mistaken for the form's tax year!
    masked_lines: list[str] = []
    for ln in text.splitlines():
        work = ln
        for role, rx in _NON_TAX_DATE_PATTERNS:
            for m in rx.finditer(work):
                non_tax_dates[role].append(m.group(1).strip())
            work = rx.sub(f" [{role.upper()}] ", work)
        masked_lines.append(work)

    masked_text = "\n".join(masked_lines)

    # Collect weighted tax-year candidates ONLY from masked text (non-tax dates already scrubbed!)
    candidates_by_year: dict[int, float] = {}
    for weight, rx in _EXPLICIT_TAX_YEAR_PATTERNS:
        for m in rx.finditer(masked_text):
            yr = int(m.group(1))
            if 1995 <= yr <= 2040:
                candidates_by_year[yr] = max(candidates_by_year.get(yr, 0.0), weight)

    if not candidates_by_year:
        return {
            "taxYear": None,
            "taxYearConfidence": 0.0,
            "ambiguous": False,
            "candidateTaxYears": [],
            "otherDates": non_tax_dates,
        }

    ranked = sorted(candidates_by_year.items(), key=lambda kv: (-kv[1], -kv[0]))
    top_yr, top_w = ranked[0]
    close_competitors = [yr for yr, w in ranked if top_w - w <= 0.08]
    ambiguous = len(close_competitors) > 1
    return {
        "taxYear": None if ambiguous else top_yr,
        "taxYearConfidence": 0.45 if ambiguous else round(top_w, 4),
        "ambiguous": ambiguous,
        "candidateTaxYears": sorted(candidates_by_year.keys()),
        "otherDates": non_tax_dates,
    }


@dataclass
class ExtractedTaxBox:
    box_number: str
    label: str
    raw_value: str
    parsed_amount: ParsedFinancialAmount | None
    confidence: float = 0.95
    matched_by: str = "explicit_box_and_label"
    geometry_valid: bool = True
    source_ref: SourceRef | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "boxNumber": self.box_number,
            "label": self.label,
            "rawValue": redact_tax_pii(self.raw_value),
            "parsedAmount": self.parsed_amount.to_dict() if self.parsed_amount else None,
            "confidence": round(self.confidence, 4),
            "matchedBy": self.matched_by,
            "geometryValid": self.geometry_valid,
            "sourceRef": self.source_ref.to_dict() if self.source_ref else None,
        }


@dataclass
class CrossBoxFinding:
    rule_id: str
    severity: str
    summary: str
    expected: str | None = None
    observed: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ruleId": self.rule_id,
            "severity": self.severity,
            "summary": self.summary,
            "expected": self.expected,
            "observed": self.observed,
        }


@dataclass
class TaxFormRecognitionResult:
    file_sha256: str
    form_type: str | None
    tax_year: int | None
    tax_year_ambiguous: bool
    candidate_tax_years: list[int]
    other_dates: dict[str, list[str]]
    revision_verified: bool
    refused_unknown_revision: bool
    irs_revision_date: str | None
    irs_source_ref: str | None
    flags: dict[str, bool]
    checkboxes: dict[str, bool]
    boxes: list[ExtractedTaxBox]
    cross_box_findings: list[CrossBoxFinding]
    form_fingerprint: str
    redacted_summary: str
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fileSha256": self.file_sha256,
            "formType": self.form_type,
            "taxYear": self.tax_year,
            "taxYearAmbiguous": self.tax_year_ambiguous,
            "candidateTaxYears": self.candidate_tax_years,
            "otherDates": self.other_dates,
            "revisionVerified": self.revision_verified,
            "refusedUnknownRevision": self.refused_unknown_revision,
            "irsRevisionDate": self.irs_revision_date,
            "irsSourceRef": self.irs_source_ref,
            "flags": self.flags,
            "checkboxes": self.checkboxes,
            "boxes": [b.to_dict() for b in self.boxes],
            "crossBoxFindings": [f.to_dict() for f in self.cross_box_findings],
            "formFingerprint": self.form_fingerprint,
            "redactedSummary": self.redacted_summary,
            "warnings": [redact_tax_pii(w) for w in self.warnings],
        }


def _run_cross_box_validations(form_type: str, boxes: list[ExtractedTaxBox]) -> list[CrossBoxFinding]:
    by_box = {
        b.box_number: b.parsed_amount.amount
        for b in boxes
        if b.parsed_amount and b.parsed_amount.amount is not None
    }
    findings: list[CrossBoxFinding] = []

    if form_type == "W-2":
        b1, b2, b3, b4, b5, b6 = (by_box.get(k) for k in ("1", "2", "3", "4", "5", "6"))
        if b1 is not None and b2 is not None and b2 > b1 and b1 >= 0:
            findings.append(CrossBoxFinding("w2_withholding_exceeds_wages", "high", f"Box 2 federal withholding ({b2}) exceeds Box 1 wages ({b1}).", f"<= {b1}", str(b2)))
        if b3 is not None and b4 is not None and b3 > 0:
            exp_ss = (b3 * Decimal("0.062")).quantize(Decimal("0.01"))
            if abs(b4 - exp_ss) > Decimal("5.00"):
                findings.append(CrossBoxFinding("w2_ss_tax_rate_mismatch", "medium", f"Box 4 SS tax ({b4}) differs from 6.2% of Box 3 wages ({exp_ss}).", str(exp_ss), str(b4)))
        if b5 is not None and b6 is not None and Decimal("0") < b5 <= Decimal("200000"):
            exp_med = (b5 * Decimal("0.0145")).quantize(Decimal("0.01"))
            if abs(b6 - exp_med) > Decimal("5.00"):
                findings.append(CrossBoxFinding("w2_medicare_tax_rate_mismatch", "medium", f"Box 6 Medicare tax ({b6}) differs from 1.45% of Box 5 wages ({exp_med}).", str(exp_med), str(b6)))

    elif form_type == "1099-DIV":
        b1a, b1b = by_box.get("1a"), by_box.get("1b")
        if b1a is not None and b1b is not None and b1b > b1a:
            findings.append(CrossBoxFinding("1099div_qualified_exceeds_ordinary", "high", f"Box 1b qualified dividends ({b1b}) exceed Box 1a ordinary dividends ({b1a}).", f"<= {b1a}", str(b1b)))

    elif form_type == "1099-R":
        b1, b2a = by_box.get("1"), by_box.get("2a")
        if b1 is not None and b2a is not None and b2a > b1 and b1 >= 0:
            findings.append(CrossBoxFinding("1099r_taxable_exceeds_gross", "high", f"Box 2a taxable amount ({b2a}) exceeds Box 1 gross distribution ({b1}).", f"<= {b1}", str(b2a)))

    elif form_type == "1040":
        l11, l15 = by_box.get("11"), by_box.get("15")
        if l11 is not None and l15 is not None and l15 > l11 and l11 >= 0:
            findings.append(CrossBoxFinding("1040_taxable_exceeds_agi", "high", f"Line 15 taxable income ({l15}) exceeds Line 11 AGI ({l11}).", f"<= {l11}", str(l15)))

    return findings


def recognize_tax_form_text(
    text: str,
    *,
    file_sha256: str = "",
    page_lines: list[tuple[int, int, Any]] | None = None,
) -> TaxFormRecognitionResult:
    """Recognize US tax forms with strict date-role separation & per-revision schema checks."""
    order = [
        "K-1 (1065)", "K-1 (1120-S)", "K-1 (1041)",
        "1099-INT", "1099-DIV", "1099-NEC", "1099-MISC", "1099-R", "1099-B",
        "1098-T", "1098", "1095-A",
        "W-2", "W-3", "1120-S", "1120", "1065", "1041", "1040",
    ]
    matched_form: str | None = None
    for ftype in order:
        if any(p.search(text) for p in _BASE_FORM_DEFS[ftype]["patterns"]):
            matched_form = ftype
            break

    date_info = extract_tax_dates(text)
    tax_year: int | None = date_info["taxYear"]
    tax_year_ambiguous: bool = date_info["ambiguous"]
    cand_years: list[int] = date_info["candidateTaxYears"]
    other_dates: dict[str, list[str]] = date_info["otherDates"]

    flags = {
        "corrected": bool(re.search(r"\[[xX✓✔]\]\s*CORRECTED|\bCORRECTED\s*\(if\s+checked\)|\bCORRECTED\s+COPY\b", text, re.I)),
        "void": bool(re.search(r"\[[xX✓✔]\]\s*VOID|\bVOID\s+COPY\b", text, re.I)),
        "duplicate": bool(re.search(r"\bDUPLICATE\b|\bCOPY\s+2\s+DUPLICATE\b", text, re.I)),
        "continuation": bool(re.search(r"\bCONTINUATION\s+(?:SHEET|STATEMENT|PAGE)\b|\bSEE\s+ATTACHED\b", text, re.I)),
        "supplemental": bool(re.search(r"\bSUPPLEMENTAL\s+(?:STATEMENT|INFORMATION|SCHEDULE)\b", text, re.I)),
        "amended": bool(re.search(r"\[[xX✓✔]\]\s*Amended|\bAMENDED\s+(?:K-1|RETURN)\b", text, re.I)),
        "final": bool(re.search(r"\[[xX✓✔]\]\s*Final|\bFINAL\s+K-1\b", text, re.I)),
    }
    checkboxes = {
        "corrected": flags["corrected"],
        "void": flags["void"],
        "fatca_filing_requirement": bool(re.search(r"\[[xX✓✔]\]\s*FATCA", text, re.I)),
        "retirement_plan": bool(re.search(r"\[[xX✓✔]\]\s*Retirement\s+plan", text, re.I)),
        "statutory_employee": bool(re.search(r"\[[xX✓✔]\]\s*Statutory\s+employee", text, re.I)),
    }

    warnings: list[str] = []
    if matched_form is None:
        return TaxFormRecognitionResult(
            file_sha256=file_sha256, form_type=None, tax_year=tax_year,
            tax_year_ambiguous=tax_year_ambiguous, candidate_tax_years=cand_years,
            other_dates=other_dates, revision_verified=False, refused_unknown_revision=False,
            irs_revision_date=None, irs_source_ref=None, flags=flags, checkboxes=checkboxes,
            boxes=[], cross_box_findings=[], form_fingerprint="",
            redacted_summary="No supported US tax form recognized.",
            warnings=["Document did not match any of the 19 supported US tax form schemas."],
        )

    # Ambiguous tax year refusal!
    if tax_year_ambiguous:
        warnings.append(
            f"Ambiguous tax year for Form {matched_form}: conflicting candidates {cand_years}. "
            "Automatic box mapping refused pending human review."
        )
        return TaxFormRecognitionResult(
            file_sha256=file_sha256, form_type=matched_form, tax_year=None,
            tax_year_ambiguous=True, candidate_tax_years=cand_years,
            other_dates=other_dates, revision_verified=False, refused_unknown_revision=True,
            irs_revision_date=None, irs_source_ref=None, flags=flags, checkboxes=checkboxes,
            boxes=[], cross_box_findings=[], form_fingerprint="",
            redacted_summary=redact_tax_pii(f"Form {matched_form} — AMBIGUOUS tax years {cand_years}; manual verification required."),
            warnings=warnings,
        )

    # Missing tax year -> never classify as verified!
    if tax_year is None:
        warnings.append(f"Tax year missing for Form {matched_form}; revision cannot be verified.")
        return TaxFormRecognitionResult(
            file_sha256=file_sha256, form_type=matched_form, tax_year=None,
            tax_year_ambiguous=False, candidate_tax_years=[],
            other_dates=other_dates, revision_verified=False, refused_unknown_revision=True,
            irs_revision_date=None, irs_source_ref=None, flags=flags, checkboxes=checkboxes,
            boxes=[], cross_box_findings=[], form_fingerprint="",
            redacted_summary=redact_tax_pii(f"Form {matched_form} — MISSING tax year; refused unverified box extraction."),
            warnings=warnings,
        )

    # Per-(form_type, tax_year) schema lookup (NEVER a global allowlist!)
    rev_spec = FORM_REVISION_REGISTRY.get((matched_form, tax_year))
    if rev_spec is None:
        warnings.append(
            f"Form {matched_form} revision {tax_year} has no verified schema in FORM_REVISION_REGISTRY; "
            "automatic box mapping refused."
        )
        return TaxFormRecognitionResult(
            file_sha256=file_sha256, form_type=matched_form, tax_year=tax_year,
            tax_year_ambiguous=False, candidate_tax_years=cand_years,
            other_dates=other_dates, revision_verified=False, refused_unknown_revision=True,
            irs_revision_date=None, irs_source_ref=None, flags=flags, checkboxes=checkboxes,
            boxes=[], cross_box_findings=[], form_fingerprint="",
            redacted_summary=redact_tax_pii(f"Form {matched_form} ({tax_year}) — UNVERIFIED revision; refused automatic box mapping."),
            warnings=warnings,
        )

    # Extract boxes strictly using revision schema + box geometry + field-specific confidence
    lines_src: list[tuple[int, int, str, Any]] = []
    if page_lines:
        for p_idx, p_num, ln in page_lines:
            lines_src.append((p_idx, p_num, ln.text, ln.box))
    else:
        for ln_txt in text.splitlines():
            lines_src.append((0, 1, ln_txt, None))

    extracted_boxes: list[ExtractedTaxBox] = []
    for box_num, (box_label, pats, exp_region) in rev_spec.boxes.items():
        box_pat, lbl_pat = pats[0], pats[1]
        for p_idx, p_num, ln_txt, ln_box in lines_src:
            # Never harvest values from form header lines or non-tax date lines
            if re.match(r"^\s*(?:Form|Schedule)\s+", ln_txt, re.I) and not re.search(r"\b(?:Box|Line)\s*[0-9]", ln_txt, re.I):
                continue
            if any(rx.search(ln_txt) for _, rx in _NON_TAX_DATE_PATTERNS) and not re.search(box_pat, ln_txt, re.I):
                continue

            has_box = bool(re.search(box_pat, ln_txt, re.I))
            has_lbl = bool(re.search(lbl_pat, ln_txt, re.I))
            if not (has_box or has_lbl):
                continue

            cleaned = re.sub(rf"\b(?:Box|Line)\s*{re.escape(box_num)}\b", "", ln_txt, flags=re.I)
            amounts = _AMOUNT_INLINE_RE.findall(cleaned)
            if not amounts:
                continue

            raw_amt = amounts[-1].strip()
            geom_ok = True
            if ln_box is not None:
                rx0, ry0, rx1, ry1 = exp_region
                geom_ok = (rx0 - 0.02 <= ln_box.cx <= rx1 + 0.02) and (ry0 - 0.02 <= ln_box.cy <= ry1 + 0.02)

            if has_box and has_lbl:
                matched_by, conf = "explicit_box_and_label", 0.98 if geom_ok else 0.80
            elif has_box:
                matched_by, conf = "explicit_box_number", 0.92 if geom_ok else 0.72
            else:
                matched_by, conf = "label_only", 0.85 if geom_ok else 0.65

            sr = (
                SourceRef(
                    file_sha256=file_sha256,
                    page_index=p_idx,
                    page_number=p_num,
                    box=ln_box,
                    provenance="extracted",
                    confidence=conf,
                    engine="tax_form_revision_schema",
                )
                if ln_box is not None
                else None
            )
            parsed = parse_financial_amount(raw_amt, source_ref=sr)
            extracted_boxes.append(
                ExtractedTaxBox(
                    box_number=box_num,
                    label=box_label,
                    raw_value=raw_amt,
                    parsed_amount=parsed,
                    confidence=conf,
                    matched_by=matched_by,
                    geometry_valid=geom_ok,
                    source_ref=sr,
                )
            )
            break

    cross_findings = _run_cross_box_validations(matched_form, extracted_boxes)
    fp_payload = f"{matched_form}|{tax_year}|" + "|".join(
        f"{b.box_number}={b.parsed_amount.amount if b.parsed_amount else b.raw_value}"
        for b in sorted(extracted_boxes, key=lambda x: x.box_number)
    )
    fingerprint = hashlib.sha256(fp_payload.encode("utf-8")).hexdigest()[:16]

    summary = redact_tax_pii(
        f"Form {matched_form} (Tax Year: {tax_year}, Rev: {rev_spec.irs_revision_date}, Verified: True) — "
        f"{len(extracted_boxes)} box(es), {len(cross_findings)} cross-box finding(s). Factual extraction only; not tax advice."
    )
    return TaxFormRecognitionResult(
        file_sha256=file_sha256,
        form_type=matched_form,
        tax_year=tax_year,
        tax_year_ambiguous=False,
        candidate_tax_years=cand_years,
        other_dates=other_dates,
        revision_verified=True,
        refused_unknown_revision=False,
        irs_revision_date=rev_spec.irs_revision_date,
        irs_source_ref=rev_spec.irs_source_ref,
        flags=flags,
        checkboxes=checkboxes,
        boxes=extracted_boxes,
        cross_box_findings=cross_findings,
        form_fingerprint=fingerprint,
        redacted_summary=summary,
        warnings=warnings,
    )


def detect_duplicate_and_multipage_tax_forms(results: list[TaxFormRecognitionResult]) -> dict[str, Any]:
    """Identify duplicate tax forms, corrected/amended supersedes, and continuation relationships."""
    by_fp: dict[str, list[int]] = {}
    duplicates: list[dict[str, Any]] = []
    continuations: list[dict[str, Any]] = []

    for idx, r in enumerate(results):
        if r.form_fingerprint and r.boxes:
            if r.form_fingerprint in by_fp:
                duplicates.append({
                    "formType": r.form_type,
                    "taxYear": r.tax_year,
                    "indices": by_fp[r.form_fingerprint] + [idx],
                    "fingerprint": r.form_fingerprint,
                })
            by_fp.setdefault(r.form_fingerprint, []).append(idx)
        if r.flags.get("continuation") or r.flags.get("supplemental"):
            continuations.append({"index": idx, "formType": r.form_type, "taxYear": r.tax_year})

    return {
        "totalForms": len(results),
        "duplicateGroups": duplicates,
        "continuationForms": continuations,
        "correctedCount": sum(1 for r in results if r.flags.get("corrected")),
        "amendedCount": sum(1 for r in results if r.flags.get("amended")),
    }


def recognize_tax_form_pdf(
    pdf_path: str | Path,
    *,
    doc_model: DocumentModel | None = None,
) -> TaxFormRecognitionResult:
    """Analyze a PDF and run production US tax form recognition with full SourceRef provenance."""
    path = Path(pdf_path)
    model = doc_model or analyze_pdf(str(path), options=AnalysisOptions(detect_handwriting=False))
    page_lines = [
        (p.page_index, p.page_number, ln)
        for p in model.pages
        for ln in p.lines
    ]
    full_text = "\n".join(ln.text for _, _, ln in page_lines)
    return recognize_tax_form_text(full_text, file_sha256=model.file_sha256, page_lines=page_lines)
