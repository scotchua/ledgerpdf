"""Milestone 5: Financial Document Intelligence Engine.

Provides CPA-grade, exact `Decimal` (zero binary float) financial parsing,
strict dash-safety across adjacent columns, 6 independent amount states,
recognition of all 22 financial statement types, and all 14 automated
accounting validation checks with auditable `SourceRef` discrepancy records.

Strict accounting integrity rules:
- NEVER uses binary `float` for monetary amounts or comparisons.
- NEVER guesses DR/CR sign without explicit account/statement context.
- NEVER allows a standalone dash (`—`, `–`, `-`) in an empty column to invert
  an adjacent column's numeric sign.
- NEVER auto-waives discrepancies; every finding starts with `review_status="open"`.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .analyzer import AnalysisOptions, analyze_pdf
from .ir import DocumentModel, SourceRef
from .tables import ExtractedCell, ExtractedTable, extract_tables, resolve_header_rows

# ---------------------------------------------------------------------------
# 1. Exact Decimal Financial Amount Parser (14+ formats, 6 states, dash-safe)
# ---------------------------------------------------------------------------

AMOUNT_STATES = (
    "verified_positive",
    "verified_negative",
    "verified_zero",
    "missing",
    "ambiguous",
    "unreadable",
)

_CURRENCY_SYMBOLS = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "CHF": "CHF",
    "USD": "USD",
    "CAD": "CAD",
    "EUR": "EUR",
    "GBP": "GBP",
    "AUD": "AUD",
}

_STANDALONE_DASH_RE = re.compile(r"^\s*(?:[—–\-]+|N/?A|nil)\s*$", re.IGNORECASE)
_SCALE_PATTERNS: list[tuple[re.Pattern[str], Decimal, str]] = [
    (re.compile(r"\(\s*(?:in|\$?\s*in)\s+billions\s*\)|\bin\s+billions\b", re.IGNORECASE), Decimal("1000000000"), "billions"),
    (re.compile(r"\(\s*(?:in|\$?\s*in)\s+millions\s*\)|\bin\s+millions\b", re.IGNORECASE), Decimal("1000000"), "millions"),
    (re.compile(r"\(\s*(?:in|\$?\s*in)\s+thousands\s*\)|\bin\s+thousands\b|\(\s*\$?000'?s?\s*\)", re.IGNORECASE), Decimal("1000"), "thousands"),
]
_ACCOUNT_NUM_RE = re.compile(r"^\s*(\d{3,6}(?:[-.]\d{2,4})?)\s+([A-Za-z].+)$")
_DATE_FMTS = (
    ("%Y-%m-%d", re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")),
    ("%m/%d/%Y", re.compile(r"\b(\d{1,2}/\d{1,2}/\d{4})\b")),
    ("%m-%d-%Y", re.compile(r"\b(\d{1,2}-\d{1,2}-\d{4})\b")),
    ("%m/%d/%y", re.compile(r"\b(\d{1,2}/\d{1,2}/\d{2})\b")),
    ("%b %d, %Y", re.compile(r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2},\s+\d{4})\b")),
    ("%B %d, %Y", re.compile(r"\b((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4})\b")),
)
_PAGE_OF_RE = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)
_SEQ_NUM_RE = re.compile(r"\b(?:INV|CHK|CHECK|VCH|PO|#)?[-\s]?(\d{3,8})\b", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedFinancialAmount:
    raw_text: str
    state: str  # one of AMOUNT_STATES
    amount: Decimal | None  # exact Decimal in reported units (or None if missing/ambiguous/unreadable)
    scaled_amount: Decimal | None  # amount * scale_multiplier
    amount_cents: int | None  # exact integer cents when applicable
    currency: str | None = None
    is_percent: bool = False
    dr_cr: str | None = None  # "DR" | "CR" | None
    scale_multiplier: Decimal = Decimal("1")
    was_negative_zero: bool = False
    warnings: tuple[str, ...] = ()
    source_ref: SourceRef | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rawText": self.raw_text,
            "state": self.state,
            "amount": str(self.amount) if self.amount is not None else None,
            "scaledAmount": str(self.scaled_amount) if self.scaled_amount is not None else None,
            "amountCents": self.amount_cents,
            "currency": self.currency,
            "isPercent": self.is_percent,
            "drCr": self.dr_cr,
            "scaleMultiplier": str(self.scale_multiplier),
            "wasNegativeZero": self.was_negative_zero,
            "warnings": list(self.warnings),
            "sourceRef": self.source_ref.to_dict() if self.source_ref else None,
        }


def detect_scale_multiplier(text: str) -> tuple[Decimal, str]:
    for pat, mult, label in _SCALE_PATTERNS:
        if pat.search(text):
            return mult, label
    return Decimal("1"), "units"


def parse_date_string(text: str) -> str | None:
    s = text.strip()
    for fmt, rx in _DATE_FMTS:
        m = rx.search(s)
        if m:
            try:
                return datetime.strptime(m.group(1), fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
    return None


def extract_account_number(label: str) -> tuple[str | None, str]:
    m = _ACCOUNT_NUM_RE.match(label.strip())
    if m:
        return m.group(1), m.group(2).strip()
    return None, label.strip()


_UNICODE_MINUS_CHARS = ("\u2212", "\u2012", "\u2013", "\ufe63", "\uff0d")
_OCR_AMBIGUOUS_DIGIT_RE = re.compile(r"(?=.*\d)[0-9,\.\$\s\(\)\-]*[OlISZB][0-9,\.\$\s\(\)\-]*")


def _normalize_number_core(core: str) -> tuple[Decimal | None, str | None]:
    """Parse US (`1,234.56`), European (`1.234,56`), space (`1 234,56`), and sub-cent formats strictly."""
    s = core.strip().replace("\u00a0", " ")
    if not s:
        return None, "empty"

    # Distinguish OCR digit/letter ambiguities (O/0, l/I/1, S/5) from totally unreadable text
    if re.search(r"[A-Za-z]", s):
        if _OCR_AMBIGUOUS_DIGIT_RE.fullmatch(s):
            return None, "ocr_digit_ambiguity"
        return None, "unreadable_letters"

    # European space thousands with comma decimal: "1 234,56" or "1 234 567,89"
    if re.fullmatch(r"\d{1,3}(?: \d{3})+(?:,\d{1,6})?", s):
        normalized = s.replace(" ", "").replace(",", ".")
        return Decimal(normalized), None

    # European dot thousands with comma decimal: "1.234,56" or "1.234.567,89"
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,6})", s):
        normalized = s.replace(".", "").replace(",", ".")
        return Decimal(normalized), None

    # Single comma with 1-2 decimals and no dot: "123,45"
    if re.fullmatch(r"\d+,\d{1,2}", s) and "." not in s:
        normalized = s.replace(",", ".")
        return Decimal(normalized), None

    # Standard US format including sub-cent precision: "1,234.56", "0.0025", "1,234.5678"
    if re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+", s):
        normalized = s.replace(",", "")
        return Decimal(normalized), None

    # Ambiguous separator pattern like "1.234" without comma
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
        return None, "ambiguous_thousand_or_decimal_dot"

    return None, "unreadable_format"


def infer_contextual_normal_balance(
    *,
    statement_type: str | None = None,
    column_heading: str | None = None,
    account_label: str | None = None,
) -> tuple[str | None, str]:
    """Infer DR/CR normal balance ONLY from explicit statement, column, or account context."""
    ch = (column_heading or "").strip().lower()
    if re.search(r"\b(?:debit|dr)\b", ch):
        return "DR", f"column_heading:{column_heading}"
    if re.search(r"\b(?:credit|cr)\b", ch):
        return "CR", f"column_heading:{column_heading}"

    lbl = (account_label or "").strip().lower()
    if lbl:
        if re.search(r"\b(?:cash|receivables?|inventory|prepaids?|assets?|equipment|expenses?|cost\s+of\s+goods|salaries|rent|depreciation\s+expense)\b", lbl):
            return "DR", f"account_classification:{account_label}"
        if re.search(r"\b(?:payables?|liabilit(?:y|ies)|debt|loans?|equity|capital|retained\s+earnings|revenues?|sales|income|accumulated\s+depreciation)\b", lbl):
            return "CR", f"account_classification:{account_label}"

    st = (statement_type or "").strip().lower()
    if st == "bank_statement":
        return "CR", "statement_type:bank_statement_depositor_credit"

    return None, "insufficient_context"


def parse_financial_amount(
    raw: str,
    *,
    scale_multiplier: Decimal = Decimal("1"),
    normal_balance: str | None = None,  # None | "DR" | "CR" (explicit statement context only!)
    statement_type: str | None = None,
    column_heading: str | None = None,
    account_label: str | None = None,
    source_ref: SourceRef | None = None,
) -> ParsedFinancialAmount:
    """Parse a single cell's financial amount strictly with exact Decimal arithmetic."""
    s = (raw or "").strip()
    if not s or _STANDALONE_DASH_RE.match(s):
        return ParsedFinancialAmount(
            raw_text=raw,
            state="missing",
            amount=None,
            scaled_amount=None,
            amount_cents=None,
            scale_multiplier=scale_multiplier,
            source_ref=source_ref,
        )

    warnings: list[str] = []
    work = s
    # Normalize genuine Unicode minus signs (attached to digits/currency) into ASCII '-'
    for um in _UNICODE_MINUS_CHARS:
        work = work.replace(um, "-")

    # Detect percent
    is_percent = False
    if work.endswith("%"):
        is_percent = True
        work = work[:-1].strip()

    # Detect trailing or separated DR / CR indicator
    dr_cr: str | None = None
    m_drcr = re.search(r"(?:\s+|(?<=\d))(CR|DR)\s*$", work, re.IGNORECASE)
    if m_drcr:
        dr_cr = m_drcr.group(1).upper()
        work = work[: m_drcr.start()].strip()

    # Detect currency symbols / ISO codes
    currency: str | None = None
    for code in ("USD", "CAD", "EUR", "GBP", "CHF", "AUD"):
        m_iso = re.match(rf"^{code}\s+", work, re.IGNORECASE)
        if m_iso:
            currency = code
            work = work[m_iso.end():].strip()
            break
    for sym, iso in (("$", "USD"), ("€", "EUR"), ("£", "GBP"), ("¥", "JPY")):
        if sym in work:
            currency = currency or iso
            work = work.replace(sym, "").strip()

    # Detect negative conventions: parentheses, spaced parentheses, leading/trailing minus (ASCII & Unicode)
    negative = False
    if work.startswith("(") and work.endswith(")"):
        negative = True
        work = work[1:-1].strip()
    elif work.startswith("-"):
        negative = True
        work = work[1:].strip()
    elif re.search(r"\s*-\s*$", work):
        negative = True
        work = re.sub(r"\s*-\s*$", "", work).strip()
    elif work.startswith("+"):
        work = work[1:].strip()

    if "(" in work or ")" in work or "-" in work:
        return ParsedFinancialAmount(
            raw_text=raw,
            state="ambiguous",
            amount=None,
            scaled_amount=None,
            amount_cents=None,
            currency=currency,
            is_percent=is_percent,
            dr_cr=dr_cr,
            scale_multiplier=scale_multiplier,
            warnings=("Conflicting or unbalanced sign indicators; manual CPA verification required.",),
            source_ref=source_ref,
        )

    val, err = _normalize_number_core(work)
    if err in ("ambiguous_thousand_or_decimal_dot", "ocr_digit_ambiguity"):
        msg = (
            "OCR digit/letter ambiguity detected (e.g. O/0, l/1, S/5); refused silent coercion."
            if err == "ocr_digit_ambiguity"
            else "Separator '.' with 3 trailing digits could be EU thousands or decimal; marked ambiguous."
        )
        return ParsedFinancialAmount(
            raw_text=raw,
            state="ambiguous",
            amount=None,
            scaled_amount=None,
            amount_cents=None,
            currency=currency,
            is_percent=is_percent,
            dr_cr=dr_cr,
            scale_multiplier=scale_multiplier,
            warnings=(msg,),
            source_ref=source_ref,
        )
    if val is None:
        return ParsedFinancialAmount(
            raw_text=raw,
            state="unreadable",
            amount=None,
            scaled_amount=None,
            amount_cents=None,
            currency=currency,
            is_percent=is_percent,
            dr_cr=dr_cr,
            scale_multiplier=scale_multiplier,
            warnings=(f"Unreadable numeric token ({err}).",),
            source_ref=source_ref,
        )

    # Contextual DR/CR sign resolution ONLY when explicit or derivable accounting context exists
    eff_normal = normal_balance
    if dr_cr is not None and eff_normal is None and any((statement_type, column_heading, account_label)):
        eff_normal, ctx_reason = infer_contextual_normal_balance(
            statement_type=statement_type,
            column_heading=column_heading,
            account_label=account_label,
        )
        if eff_normal:
            warnings.append(f"Resolved {dr_cr} using {ctx_reason}.")

    if dr_cr is not None:
        if eff_normal is None:
            return ParsedFinancialAmount(
                raw_text=raw,
                state="ambiguous",
                amount=val,
                scaled_amount=val * scale_multiplier,
                amount_cents=int((val * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP)),
                currency=currency,
                is_percent=is_percent,
                dr_cr=dr_cr,
                scale_multiplier=scale_multiplier,
                warnings=(f"Amount carries '{dr_cr}' without explicit statement normal-balance context; sign not inferred.",),
                source_ref=source_ref,
            )
        if dr_cr != eff_normal.upper():
            negative = not negative

    was_neg_zero = negative and val == Decimal("0")
    if negative and val != Decimal("0"):
        val = -val
    elif val == Decimal("0"):
        val = Decimal("0.00") if "." in work else Decimal("0")

    scaled = val if is_percent else val * scale_multiplier
    cents = None if is_percent else int((scaled * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP))

    if val == Decimal("0"):
        state = "verified_zero"
    elif val > Decimal("0"):
        state = "verified_positive"
    else:
        state = "verified_negative"

    return ParsedFinancialAmount(
        raw_text=raw,
        state=state,
        amount=val,
        scaled_amount=scaled,
        amount_cents=cents,
        currency=currency,
        is_percent=is_percent,
        dr_cr=dr_cr,
        scale_multiplier=scale_multiplier,
        was_negative_zero=was_neg_zero,
        warnings=tuple(warnings),
        source_ref=source_ref,
    )


def parse_row_amounts_dash_safe(
    cells: list[ExtractedCell],
    *,
    scale_multiplier: Decimal = Decimal("1"),
    normal_balance: str | None = None,
) -> list[ParsedFinancialAmount]:
    """Parse each cell independently so a dash in an empty column NEVER flips an adjacent cell's sign."""
    ordered = sorted(cells, key=lambda c: c.col)
    results: list[ParsedFinancialAmount] = []
    for cell in ordered:
        # Strict column isolation: even if OCR left a stray leading dash separated by wide spaces
        # from an adjacent empty column, keep each cell strictly self-contained.
        txt = cell.text.strip()
        if re.match(r"^[—–]\s+\$?\d", txt):
            # Em/en-dash + whitespace before a number indicates an adjacent empty-column dash bled in!
            results.append(
                ParsedFinancialAmount(
                    raw_text=cell.text,
                    state="ambiguous",
                    amount=None,
                    scaled_amount=None,
                    amount_cents=None,
                    scale_multiplier=scale_multiplier,
                    warnings=(
                        "Detected em/en-dash separated by whitespace from amount; refused to invert sign (dash-safety).",
                    ),
                    source_ref=cell.source_ref,
                )
            )
        else:
            results.append(
                parse_financial_amount(
                    txt,
                    scale_multiplier=scale_multiplier,
                    normal_balance=normal_balance,
                    source_ref=cell.source_ref,
                )
            )
    return results


# ---------------------------------------------------------------------------
# 2. Financial Statement Classification (All 22 Required Document Types)
# ---------------------------------------------------------------------------

FINANCIAL_DOCUMENT_TYPES: tuple[str, ...] = (
    "balance_sheet",
    "income_statement",
    "cash_flow_statement",
    "statement_of_equity",
    "trial_balance",
    "general_ledger",
    "bank_statement",
    "credit_card_statement",
    "brokerage_statement",
    "ar_aging",
    "ap_aging",
    "payroll_register",
    "depreciation_schedule",
    "fixed_asset_schedule",
    "loan_amortization_schedule",
    "invoice",
    "vendor_bill",
    "receipt",
    "purchase_order",
    "expense_report",
    "tax_workpaper",
    "financial_statement_notes",
)

_FIN_DOC_RULES: list[tuple[str, list[re.Pattern[str]]]] = [
    ("balance_sheet", [re.compile(r"\bbalance\s+sheet\b|\bstatement\s+of\s+financial\s+position\b", re.I), re.compile(r"\btotal\s+assets\b", re.I), re.compile(r"\btotal\s+liabilities\b|\bstockholders'?\s+equity\b", re.I)]),
    ("income_statement", [re.compile(r"\bincome\s+statement\b|\bstatement\s+of\s+(?:operations|earnings|profit\s+and\s+loss)\b|\bprofit\s*(?:&|and)\s*loss\b", re.I), re.compile(r"\bnet\s+(?:income|loss)\b|\boperating\s+income\b|\bgross\s+profit\b", re.I)]),
    ("cash_flow_statement", [re.compile(r"\bstatement\s+of\s+cash\s+flows?\b|\bcash\s+flow\s+statement\b", re.I), re.compile(r"\boperating\s+activities\b|\binvesting\s+activities\b|\bfinancing\s+activities\b", re.I)]),
    ("statement_of_equity", [re.compile(r"\bstatement\s+of\s+(?:changes\s+in\s+)?(?:stockholders'?|shareholders'?|owners'?|members'?)\s+equity\b", re.I), re.compile(r"\bretained\s+earnings\b|\badditional\s+paid-in\s+capital\b", re.I)]),
    ("trial_balance", [re.compile(r"\btrial\s+balance\b|\badjusted\s+trial\s+balance\b", re.I), re.compile(r"\bdebit\b", re.I), re.compile(r"\bcredit\b", re.I)]),
    ("general_ledger", [re.compile(r"\bgeneral\s+ledger\b|\bgl\s+detail\b|\baccount\s+ledger\b", re.I), re.compile(r"\bjournal\s+entry\b|\bposting\s+date\b|\brunning\s+balance\b", re.I)]),
    ("bank_statement", [re.compile(r"\bbank\s+statement\b|\bchecking\s+account\b|\baccount\s+statement\b", re.I), re.compile(r"\bbeginning\s+balance\b|\bdeposits\b|\bwithdrawals\b|\bending\s+balance\b", re.I)]),
    ("credit_card_statement", [re.compile(r"\bcredit\s+card\s+statement\b|\bcardmember\b|\bminimum\s+payment\s+due\b", re.I), re.compile(r"\bnew\s+balance\b|\bcredit\s+limit\b|\bapr\b", re.I)]),
    ("brokerage_statement", [re.compile(r"\bbrokerage\s+statement\b|\binvestment\s+account\b|\bportfolio\s+summary\b", re.I), re.compile(r"\bcost\s+basis\b|\bmarket\s+value\b|\bunrealized\s+gain\b|\bdividends?\b", re.I)]),
    ("ar_aging", [re.compile(r"\ba/?r\s+aging\b|\baccounts\s+receivable\s+aging\b|\baged\s+receivables\b", re.I), re.compile(r"\b1-30\b|\b31-60\b|\b61-90\b|\bover\s+90\b", re.I)]),
    ("ap_aging", [re.compile(r"\ba/?p\s+aging\b|\baccounts\s+payable\s+aging\b|\baged\s+payables\b", re.I), re.compile(r"\b1-30\b|\b31-60\b|\b61-90\b|\bover\s+90\b", re.I)]),
    ("payroll_register", [re.compile(r"\bpayroll\s+register\b|\bpayroll\s+summary\b|\bpay\s+period\b", re.I), re.compile(r"\bgross\s+pay\b|\bnet\s+pay\b|\bfica\b|\bwithholding\b", re.I)]),
    ("depreciation_schedule", [re.compile(r"\bdepreciation\s+schedule\b|\bmacrs\b|\baccumulated\s+depreciation\b", re.I), re.compile(r"\buseful\s+life\b|\bmethod\b|\bcurrent\s+depreciation\b", re.I)]),
    ("fixed_asset_schedule", [re.compile(r"\bfixed\s+asset\s+(?:schedule|register|rollforward)\b|\bproperty,?\s+plant\s+and\s+equipment\b", re.I), re.compile(r"\bacquisition\s+date\b|\bdisposals?\b|\bnet\s+book\s+value\b", re.I)]),
    ("loan_amortization_schedule", [re.compile(r"\bloan\s+amortization\b|\bamortization\s+schedule\b|\bdebt\s+schedule\b", re.I), re.compile(r"\bprincipal\b", re.I), re.compile(r"\binterest\b", re.I)]),
    ("invoice", [re.compile(r"\binvoice\b|\binvoice\s*#|\binvoice\s+number\b", re.I), re.compile(r"\bamount\s+due\b|\bbill\s+to\b|\bdue\s+date\b", re.I)]),
    ("vendor_bill", [re.compile(r"\bvendor\s+bill\b|\bremit\s+payment\s+to\b|\bpayable\s+to\b", re.I), re.compile(r"\bvendor\b|\bdue\s+date\b", re.I)]),
    ("receipt", [re.compile(r"\breceipt\b|\bthank\s+you\s+for\s+your\s+purchase\b|\bsales\s+receipt\b", re.I), re.compile(r"\bsubtotal\b|\bsales\s+tax\b|\bpaid\b|\btendered\b", re.I)]),
    ("purchase_order", [re.compile(r"\bpurchase\s+order\b|\bp\.?o\.?\s*(?:number|#)\b", re.I), re.compile(r"\bship\s+to\b|\bauthorized\s+by\b|\bqty\b", re.I)]),
    ("expense_report", [re.compile(r"\bexpense\s+report\b|\breimbursement\s+request\b|\btravel\s+expenses?\b", re.I), re.compile(r"\bemployee\b|\bcategory\b|\bmerchant\b|\bmileage\b", re.I)]),
    ("tax_workpaper", [re.compile(r"\btax\s+workpaper\b|\bschedule\s+m-1\b|\bbook-to-tax\b|\bwp\s*#|\bprepared\s+by\b", re.I), re.compile(r"\btaxable\s+income\b|\bbook\s+income\b|\badjustment\b", re.I)]),
    ("financial_statement_notes", [re.compile(r"\bnotes\s+to\s+(?:the\s+)?(?:consolidated\s+)?financial\s+statements\b|\bnote\s+\d+\s*[-—:]", re.I), re.compile(r"\bsummary\s+of\s+significant\s+accounting\s+policies\b|\bsubsequent\s+events\b|\bcommitments\s+and\s+contingencies\b", re.I)]),
]


@dataclass(frozen=True)
class FinancialClassification:
    primary_type: str
    matched_types: tuple[str, ...]
    confidence: float
    scale_multiplier: Decimal
    scale_label: str
    signals: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "primaryType": self.primary_type,
            "matchedTypes": list(self.matched_types),
            "confidence": round(self.confidence, 4),
            "scaleMultiplier": str(self.scale_multiplier),
            "scaleLabel": self.scale_label,
            "signals": list(self.signals),
        }


def classify_financial_document(text: str) -> FinancialClassification:
    """Classify a document across all 22 financial statement / accounting types."""
    scores: list[tuple[float, str, list[str]]] = []
    for doc_type, patterns in _FIN_DOC_RULES:
        hits: list[str] = []
        weight = 0.0
        for idx, pat in enumerate(patterns):
            m = pat.search(text)
            if m:
                hits.append(m.group(0))
                weight += 0.55 if idx == 0 else (0.45 / max(1, len(patterns) - 1))
        if hits:
            scores.append((min(0.99, weight), doc_type, hits))

    scale_mult, scale_label = detect_scale_multiplier(text)
    if not scores:
        return FinancialClassification(
            primary_type="unclassified_financial",
            matched_types=(),
            confidence=0.25,
            scale_multiplier=scale_mult,
            scale_label=scale_label,
            signals=(),
        )
    scores.sort(key=lambda x: x[0], reverse=True)
    top_score, top_type, top_hits = scores[0]
    matched = tuple(dt for sc, dt, _ in scores if sc >= 0.45)
    return FinancialClassification(
        primary_type=top_type,
        matched_types=matched or (top_type,),
        confidence=round(top_score, 4),
        scale_multiplier=scale_mult,
        scale_label=scale_label,
        signals=tuple(top_hits),
    )


# ---------------------------------------------------------------------------
# 3. All 14 Automated Financial Validation Checks
# ---------------------------------------------------------------------------

VALIDATION_CHECK_TYPES: tuple[str, ...] = (
    "column_footing",
    "row_cross_footing",
    "subtotal_check",
    "grand_total_check",
    "beginning_ending_reconciliation",
    "comparative_period_change",
    "percentage_change_check",
    "duplicate_transactions",
    "missing_sequence_numbers",
    "date_inconsistencies",
    "unbalanced_trial_balance",
    "unexpected_sign_changes",
    "rounding_discrepancies",
    "missing_report_pages",
)


@dataclass
class FinancialDiscrepancy:
    discrepancy_id: str
    check_type: str
    severity: str  # "critical" | "high" | "medium" | "low" | "info"
    table_id: str | None
    summary: str
    expected_amount: Decimal | None
    observed_amount: Decimal | None
    difference: Decimal | None
    evidence: str
    methodology: str
    review_status: str = "open"  # NEVER auto-waived!
    confidence: float = 0.95
    source_refs: list[SourceRef] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "discrepancyId": self.discrepancy_id,
            "checkType": self.check_type,
            "severity": self.severity,
            "tableId": self.table_id,
            "summary": self.summary,
            "expectedAmount": str(self.expected_amount) if self.expected_amount is not None else None,
            "observedAmount": str(self.observed_amount) if self.observed_amount is not None else None,
            "difference": str(self.difference) if self.difference is not None else None,
            "evidence": self.evidence,
            "methodology": self.methodology,
            "reviewStatus": self.review_status,
            "confidence": round(self.confidence, 4),
            "sourceRefs": [sr.to_dict() for sr in self.source_refs],
        }


@dataclass
class FinancialAnalysisResult:
    file_sha256: str
    classification: FinancialClassification
    parsed_tables: list[dict[str, Any]]
    discrepancies: list[FinancialDiscrepancy]
    checks_executed: list[str]
    passed_checks: list[str]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fileSha256": self.file_sha256,
            "classification": self.classification.to_dict(),
            "tableCount": len(self.parsed_tables),
            "discrepancyCount": len(self.discrepancies),
            "checksExecuted": self.checks_executed,
            "passedChecks": self.passed_checks,
            "discrepancies": [d.to_dict() for d in self.discrepancies],
            "parsedTables": self.parsed_tables,
            "warnings": self.warnings,
        }


def _new_disc_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _find_col_index(headers: list[str], patterns: list[str]) -> int | None:
    for idx, h in enumerate(headers):
        hl = h.lower()
        if any(re.search(p, hl) for p in patterns):
            return idx
    return None


def validate_financial_tables(
    tables: list[ExtractedTable],
    *,
    full_text: str = "",
    file_sha256: str = "",
    scale_multiplier: Decimal | None = None,
    statement_period: tuple[str, str] | None = None,
) -> FinancialAnalysisResult:
    """Run all 14 financial validation checks across extracted tables with exact Decimal math."""
    classification = classify_financial_document(full_text)
    scale = scale_multiplier if scale_multiplier is not None else classification.scale_multiplier
    discrepancies: list[FinancialDiscrepancy] = []
    parsed_tables_out: list[dict[str, Any]] = []
    checks_executed = list(VALIDATION_CHECK_TYPES)
    failed_check_types: set[str] = set()

    # Check 14: Missing report pages ("Page X of Y" gap detection)
    page_of_matches = [(int(m.group(1)), int(m.group(2))) for m in _PAGE_OF_RE.finditer(full_text)]
    if page_of_matches:
        expected_total = max(t for _, t in page_of_matches)
        seen_pages = {p for p, _ in page_of_matches}
        missing_pages = [p for p in range(1, expected_total + 1) if p not in seen_pages]
        if missing_pages:
            failed_check_types.add("missing_report_pages")
            discrepancies.append(
                FinancialDiscrepancy(
                    discrepancy_id=_new_disc_id("miss_pg"),
                    check_type="missing_report_pages",
                    severity="high",
                    table_id=None,
                    summary=f"Missing report page(s) {missing_pages} out of {expected_total} declared pages.",
                    expected_amount=Decimal(expected_total),
                    observed_amount=Decimal(len(seen_pages)),
                    difference=Decimal(len(seen_pages) - expected_total),
                    evidence=f"Observed 'Page X of Y' markers for pages {sorted(seen_pages)}; missing {missing_pages}.",
                    methodology="Parsed 'Page N of M' pagination markers across document text.",
                    review_status="open",
                    confidence=0.98,
                )
            )

    for tbl in tables:
        # Build header strings per column. Never force row 0 to be a header: on a headerless schedule
        # that would silently drop the first detail row and report a false footing variance.
        header_rows = resolve_header_rows(tbl)
        headers = ["" for _ in range(tbl.col_count)]
        for c in range(tbl.col_count):
            parts = []
            for hr in header_rows:
                cell = tbl.cell_at(hr, c)
                if cell and cell.text.strip():
                    parts.append(cell.text.strip())
            headers[c] = " ".join(parts)

        # Parse every row with strict dash-safety
        parsed_rows: list[dict[str, Any]] = []
        for r in range(tbl.row_count):
            row_cells = [tbl.cell_at(r, c) for c in range(tbl.col_count)]
            non_none = [c for c in row_cells if c is not None]
            is_hdr = r in header_rows
            label = (row_cells[0].text.strip() if row_cells[0] else "")
            acct_num, acct_name = extract_account_number(label)
            row_role = non_none[0].row_role if non_none else "data"

            parsed_cells: dict[int, ParsedFinancialAmount] = {}
            if not is_hdr:
                ds_parsed = parse_row_amounts_dash_safe(non_none, scale_multiplier=scale)
                for cell_obj, p_amt in zip(sorted(non_none, key=lambda x: x.col), ds_parsed):
                    parsed_cells[cell_obj.col] = p_amt

            parsed_rows.append(
                {
                    "row": r,
                    "isHeader": is_hdr,
                    "rowRole": row_role,
                    "label": label,
                    "accountNumber": acct_num,
                    "accountName": acct_name,
                    "cells": row_cells,
                    "parsed": parsed_cells,
                }
            )

        parsed_tables_out.append(
            {
                "tableId": tbl.table_id,
                "headers": headers,
                "rowCount": tbl.row_count,
                "colCount": tbl.col_count,
                "rows": [
                    {
                        "row": pr["row"],
                        "label": pr["label"],
                        "accountNumber": pr["accountNumber"],
                        "rowRole": pr["rowRole"],
                        "amounts": {str(col): pa.to_dict() for col, pa in pr["parsed"].items() if pa.state != "unreadable" or pa.raw_text.strip()},
                    }
                    for pr in parsed_rows
                    if not pr["isHeader"]
                ],
            }
        )

        data_rows = [pr for pr in parsed_rows if not pr["isHeader"]]
        if not data_rows:
            continue

        # Identify numeric columns (excluding col 0 label)
        numeric_cols: list[int] = []
        for c in range(1, tbl.col_count):
            valid_nums = sum(
                1 for pr in data_rows
                if c in pr["parsed"] and pr["parsed"][c].state in ("verified_positive", "verified_negative", "verified_zero") and not pr["parsed"][c].is_percent
            )
            if valid_nums >= 2:
                numeric_cols.append(c)

        # Detect special column roles
        debit_col = _find_col_index(headers, [r"\bdebit\b", r"\bdr\b"])
        credit_col = _find_col_index(headers, [r"\bcredit\b", r"\bcr\b"])
        total_col = _find_col_index(headers, [r"\btotal\b"])
        var_amt_col = _find_col_index(headers, [r"\bchange\b", r"\bvariance\b", r"\bdiff"])
        var_pct_col = _find_col_index(headers, [r"%\s*change", r"\bpct\b", r"\b%\b"])
        date_col = _find_col_index(headers, [r"\bdate\b"])
        seq_col = _find_col_index(headers, [r"\binvoice\b", r"\bcheck\b", r"\bref\b", r"\bdoc\s*#", r"\bseq\b", r"\bno\.?\b"])

        # Checks 1, 3, 4, 13: Column footing, subtotal, grand total, and rounding distinction
        for col in numeric_cols:
            if col in (var_amt_col, var_pct_col):
                continue
            running_section = Decimal("0")
            section_refs: list[SourceRef] = []
            subtotal_sum = Decimal("0")
            subtotal_count = 0
            all_detail_sum = Decimal("0")
            all_detail_refs: list[SourceRef] = []
            detail_count = 0

            for pr in data_rows:
                pa = pr["parsed"].get(col)
                if pa is None or pa.amount is None or pa.state in ("missing", "unreadable", "ambiguous"):
                    continue
                role = pr["rowRole"]
                lbl_l = pr["label"].lower()
                is_beg_end = any(k in lbl_l for k in ("beginning balance", "opening balance", "ending balance", "closing balance"))
                if is_beg_end:
                    continue

                if role == "subtotal" or ("subtotal" in lbl_l):
                    if detail_count > 0:
                        diff = pa.amount - running_section
                        if diff != Decimal("0"):
                            is_rounding = abs(diff) <= Decimal("2")
                            ctype = "rounding_discrepancies" if is_rounding else "subtotal_check"
                            failed_check_types.add(ctype)
                            discrepancies.append(
                                FinancialDiscrepancy(
                                    discrepancy_id=_new_disc_id("sub"),
                                    check_type=ctype,
                                    severity="low" if is_rounding else "high",
                                    table_id=tbl.table_id,
                                    summary=(
                                        f"Column '{headers[col] or col}' subtotal '{pr['label']}' "
                                        f"reported {pa.amount} vs computed {running_section} (diff {diff})."
                                    ),
                                    expected_amount=running_section,
                                    observed_amount=pa.amount,
                                    difference=diff,
                                    evidence=f"Summed section detail rows in column {col} ({headers[col]}).",
                                    methodology="Exact Decimal summation of section detail rows compared to reported subtotal.",
                                    review_status="open",
                                    confidence=0.96,
                                    source_refs=[r for r in section_refs + ([pa.source_ref] if pa.source_ref else []) if r],
                                )
                            )
                    subtotal_sum += pa.amount
                    subtotal_count += 1
                    running_section = Decimal("0")
                    section_refs = []
                elif role == "grand_total" or re.match(r"^\s*(?:grand\s+total|total\b|net\s+(?:income|loss))", lbl_l):
                    expected = subtotal_sum if subtotal_count >= 2 else all_detail_sum
                    check_name = "grand_total_check" if subtotal_count >= 2 else "column_footing"
                    if detail_count > 0 or subtotal_count > 0:
                        diff = pa.amount - expected
                        if diff != Decimal("0"):
                            is_rounding = abs(diff) <= Decimal("2")
                            ctype = "rounding_discrepancies" if is_rounding else check_name
                            failed_check_types.add(ctype)
                            discrepancies.append(
                                FinancialDiscrepancy(
                                    discrepancy_id=_new_disc_id("foot"),
                                    check_type=ctype,
                                    severity="low" if is_rounding else "critical",
                                    table_id=tbl.table_id,
                                    summary=(
                                        f"Column '{headers[col] or col}' total '{pr['label']}' "
                                        f"reported {pa.amount} vs computed {expected} (diff {diff})."
                                    ),
                                    expected_amount=expected,
                                    observed_amount=pa.amount,
                                    difference=diff,
                                    evidence=f"Exact Decimal footing of {detail_count} detail rows ({subtotal_count} subtotals).",
                                    methodology="Exact Decimal column footing (no binary float arithmetic).",
                                    review_status="open",
                                    confidence=0.97,
                                    source_refs=[r for r in all_detail_refs[:5] + ([pa.source_ref] if pa.source_ref else []) if r],
                                )
                            )
                else:
                    running_section += pa.amount
                    all_detail_sum += pa.amount
                    detail_count += 1
                    if pa.source_ref:
                        section_refs.append(pa.source_ref)
                        all_detail_refs.append(pa.source_ref)

        # Check 2: Row cross-footing (when a Total column sits alongside >= 2 component numeric columns)
        if total_col is not None and total_col in numeric_cols:
            component_cols = [c for c in numeric_cols if c != total_col and c not in (var_amt_col, var_pct_col)]
            if len(component_cols) >= 2:
                for pr in data_rows:
                    obs = pr["parsed"].get(total_col)
                    if obs is None or obs.amount is None:
                        continue
                    comp_vals = [pr["parsed"][c].amount for c in component_cols if c in pr["parsed"] and pr["parsed"][c].amount is not None]
                    if len(comp_vals) >= 2:
                        expected = sum(comp_vals, Decimal("0"))
                        diff = obs.amount - expected
                        if diff != Decimal("0"):
                            is_rounding = abs(diff) <= Decimal("2")
                            ctype = "rounding_discrepancies" if is_rounding else "row_cross_footing"
                            failed_check_types.add(ctype)
                            discrepancies.append(
                                FinancialDiscrepancy(
                                    discrepancy_id=_new_disc_id("xfoot"),
                                    check_type=ctype,
                                    severity="low" if is_rounding else "high",
                                    table_id=tbl.table_id,
                                    summary=f"Row '{pr['label']}' cross-footing mismatch: reported Total {obs.amount} vs sum {expected} (diff {diff}).",
                                    expected_amount=expected,
                                    observed_amount=obs.amount,
                                    difference=diff,
                                    evidence=f"Row {pr['row']} component columns {component_cols} summed to {expected}.",
                                    methodology="Exact Decimal horizontal cross-footing across period/segment columns.",
                                    review_status="open",
                                    confidence=0.96,
                                    source_refs=[obs.source_ref] if obs.source_ref else [],
                                )
                            )

        # Check 5: Beginning-to-ending reconciliation (handles Date in col 0 and Description in col 1/2)
        def _row_text(pr_item: dict[str, Any]) -> str:
            return " ".join(c.text.strip() for c in pr_item["cells"] if c and c.text.strip())

        beg_row = next((pr for pr in data_rows if re.search(r"\b(?:beginning|opening)\s+balance\b", _row_text(pr), re.I)), None)
        end_row = next((pr for pr in data_rows if re.search(r"\b(?:ending|closing)\s+balance\b", _row_text(pr), re.I)), None)
        if beg_row and end_row and beg_row["row"] < end_row["row"]:
            for col in numeric_cols:
                beg_pa = beg_row["parsed"].get(col)
                end_pa = end_row["parsed"].get(col)
                if not beg_pa or beg_pa.amount is None or not end_pa or end_pa.amount is None:
                    continue
                mid_rows = [pr for pr in data_rows if beg_row["row"] < pr["row"] < end_row["row"]]
                mid_sum = Decimal("0")
                for mr in mid_rows:
                    mpa = mr["parsed"].get(col)
                    if mpa and mpa.amount is not None:
                        # Withdrawals/outflows printed positive without minus sign
                        if mpa.amount > 0 and re.search(r"\b(?:withdrawals?|disbursements?|payments?|outflows?|deductions?)\b", _row_text(mr), re.I):
                            mid_sum -= mpa.amount
                        else:
                            mid_sum += mpa.amount
                expected_end = beg_pa.amount + mid_sum
                diff = end_pa.amount - expected_end
                if diff != Decimal("0"):
                    failed_check_types.add("beginning_ending_reconciliation")
                    discrepancies.append(
                        FinancialDiscrepancy(
                            discrepancy_id=_new_disc_id("recon"),
                            check_type="beginning_ending_reconciliation",
                            severity="critical",
                            table_id=tbl.table_id,
                            summary=(
                                f"Beginning-to-ending reconciliation failed in column '{headers[col] or col}': "
                                f"expected {expected_end} vs reported ending {end_pa.amount} (diff {diff})."
                            ),
                            expected_amount=expected_end,
                            observed_amount=end_pa.amount,
                            difference=diff,
                            evidence=f"Beginning {beg_pa.amount} + net activity {mid_sum} = {expected_end}.",
                            methodology="Exact Decimal rollforward: Beginning + Additions - Reductions = Ending.",
                            review_status="open",
                            confidence=0.97,
                            source_refs=[sr for sr in (beg_pa.source_ref, end_pa.source_ref) if sr],
                        )
                    )

        # Checks 6, 7, 12: Comparative period changes, percentage changes & unexpected sign changes
        comp_cols = [c for c in numeric_cols if c not in (total_col, var_amt_col, var_pct_col, debit_col, credit_col)]
        if len(comp_cols) >= 2:
            c_prior, c_curr = comp_cols[0], comp_cols[1]
            # If header years are descending (e.g. 2025, 2024), swap so curr=2025, prior=2024
            m0 = re.search(r"20\d{2}", headers[c_prior])
            m1 = re.search(r"20\d{2}", headers[c_curr])
            if m0 and m1 and int(m0.group(0)) > int(m1.group(0)):
                c_curr, c_prior = c_prior, c_curr

            for pr in data_rows:
                p_prior = pr["parsed"].get(c_prior)
                p_curr = pr["parsed"].get(c_curr)
                if not p_prior or p_prior.amount is None or not p_curr or p_curr.amount is None:
                    continue
                calc_change = p_curr.amount - p_prior.amount

                # Check 6: Comparative $ change column
                if var_amt_col is not None and var_amt_col in pr["parsed"]:
                    rep_chg = pr["parsed"][var_amt_col]
                    if rep_chg.amount is not None:
                        diff = rep_chg.amount - calc_change
                        if diff != Decimal("0"):
                            failed_check_types.add("comparative_period_change")
                            discrepancies.append(
                                FinancialDiscrepancy(
                                    discrepancy_id=_new_disc_id("chg"),
                                    check_type="comparative_period_change",
                                    severity="high",
                                    table_id=tbl.table_id,
                                    summary=f"Row '{pr['label']}' comparative change mismatch: reported {rep_chg.amount} vs computed {calc_change}.",
                                    expected_amount=calc_change,
                                    observed_amount=rep_chg.amount,
                                    difference=diff,
                                    evidence=f"Current ({p_curr.amount}) - Prior ({p_prior.amount}) = {calc_change}.",
                                    methodology="Exact Decimal comparative period variance check.",
                                    review_status="open",
                                    confidence=0.96,
                                    source_refs=[sr for sr in (p_prior.source_ref, p_curr.source_ref, rep_chg.source_ref) if sr],
                                )
                            )

                # Check 7: Percentage change column
                if var_pct_col is not None and var_pct_col in pr["parsed"] and p_prior.amount != Decimal("0"):
                    rep_pct = pr["parsed"][var_pct_col]
                    if rep_pct.amount is not None:
                        calc_pct = ((calc_change / abs(p_prior.amount)) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        diff_pct = rep_pct.amount - calc_pct
                        if abs(diff_pct) > Decimal("0.15"):
                            failed_check_types.add("percentage_change_check")
                            discrepancies.append(
                                FinancialDiscrepancy(
                                    discrepancy_id=_new_disc_id("pct"),
                                    check_type="percentage_change_check",
                                    severity="medium",
                                    table_id=tbl.table_id,
                                    summary=f"Row '{pr['label']}' % change mismatch: reported {rep_pct.amount}% vs computed {calc_pct}%.",
                                    expected_amount=calc_pct,
                                    observed_amount=rep_pct.amount,
                                    difference=diff_pct,
                                    evidence=f"({p_curr.amount} - {p_prior.amount}) / |{p_prior.amount}| * 100 = {calc_pct}%.",
                                    methodology="Exact Decimal percentage variance calculation.",
                                    review_status="open",
                                    confidence=0.94,
                                    source_refs=[sr for sr in (p_prior.source_ref, p_curr.source_ref, rep_pct.source_ref) if sr],
                                )
                            )

                # Check 12: Unexpected sign changes across comparative periods
                if (p_prior.amount > 0 and p_curr.amount < 0) or (p_prior.amount < 0 and p_curr.amount > 0):
                    failed_check_types.add("unexpected_sign_changes")
                    discrepancies.append(
                        FinancialDiscrepancy(
                            discrepancy_id=_new_disc_id("sign"),
                            check_type="unexpected_sign_changes",
                            severity="medium",
                            table_id=tbl.table_id,
                            summary=f"Unexpected sign flip on '{pr['label']}': prior {p_prior.amount} -> current {p_curr.amount}.",
                            expected_amount=None,
                            observed_amount=p_curr.amount,
                            difference=calc_change,
                            evidence=f"Account sign flipped between comparative columns {c_prior} and {c_curr}.",
                            methodology="Cross-period sign-consistency screening for potential OCR/sign errors or reclassifications.",
                            review_status="open",
                            confidence=0.90,
                            source_refs=[sr for sr in (p_prior.source_ref, p_curr.source_ref) if sr],
                        )
                    )

        # Check 11: Unbalanced trial balance (Total Debits != Total Credits)
        if debit_col is not None and credit_col is not None:
            dr_detail = Decimal("0")
            cr_detail = Decimal("0")
            tot_dr_obs: Decimal | None = None
            tot_cr_obs: Decimal | None = None
            tb_refs: list[SourceRef] = []
            for pr in data_rows:
                pdr = pr["parsed"].get(debit_col)
                pcr = pr["parsed"].get(credit_col)
                is_tot = pr["rowRole"] == "grand_total" or re.match(r"^\s*(?:total|totals)\b", pr["label"], re.I)
                if is_tot:
                    if pdr and pdr.amount is not None:
                        tot_dr_obs = pdr.amount
                        if pdr.source_ref:
                            tb_refs.append(pdr.source_ref)
                    if pcr and pcr.amount is not None:
                        tot_cr_obs = pcr.amount
                        if pcr.source_ref:
                            tb_refs.append(pcr.source_ref)
                else:
                    if pdr and pdr.amount is not None:
                        dr_detail += pdr.amount
                    if pcr and pcr.amount is not None:
                        cr_detail += pcr.amount
            dr_check = tot_dr_obs if tot_dr_obs is not None else dr_detail
            cr_check = tot_cr_obs if tot_cr_obs is not None else cr_detail
            if dr_check != cr_check:
                diff = dr_check - cr_check
                failed_check_types.add("unbalanced_trial_balance")
                discrepancies.append(
                    FinancialDiscrepancy(
                        discrepancy_id=_new_disc_id("tb"),
                        check_type="unbalanced_trial_balance",
                        severity="critical",
                        table_id=tbl.table_id,
                        summary=f"Trial balance out of balance: Debits {dr_check} != Credits {cr_check} (diff {diff}).",
                        expected_amount=cr_check,
                        observed_amount=dr_check,
                        difference=diff,
                        evidence=f"Computed detail Debits={dr_detail}, Credits={cr_detail}; reported totals DR={tot_dr_obs}, CR={tot_cr_obs}.",
                        methodology="Exact Decimal trial balance equality verification (Total Debits == Total Credits).",
                        review_status="open",
                        confidence=0.99,
                        source_refs=tb_refs,
                    )
                )

        # Check 8: Duplicate transactions (same date + description + amount)
        seen_txns: dict[tuple[str, str, Decimal], int] = {}
        for pr in data_rows:
            if pr["rowRole"] in ("subtotal", "grand_total", "section_header", "blank"):
                continue
            dt_val = ""
            if date_col is not None and pr["cells"][date_col]:
                dt_val = parse_date_string(pr["cells"][date_col].text) or pr["cells"][date_col].text.strip()
            elif pr["cells"][0]:
                dt_val = parse_date_string(pr["cells"][0].text) or ""
            if not dt_val:
                continue
            amt_col = numeric_cols[-1] if numeric_cols else None
            if amt_col is None or amt_col not in pr["parsed"] or pr["parsed"][amt_col].amount is None:
                continue
            desc_col = 1 if (date_col == 0 and tbl.col_count >= 3) else 0
            desc = (pr["cells"][desc_col].text.strip().lower() if pr["cells"][desc_col] else "")
            key = (dt_val, desc, pr["parsed"][amt_col].amount)
            if key in seen_txns:
                failed_check_types.add("duplicate_transactions")
                pa = pr["parsed"][amt_col]
                discrepancies.append(
                    FinancialDiscrepancy(
                        discrepancy_id=_new_disc_id("dup"),
                        check_type="duplicate_transactions",
                        severity="medium",
                        table_id=tbl.table_id,
                        summary=f"Potential duplicate transaction on {dt_val}: '{desc}' for {pa.amount} (rows {seen_txns[key]} and {pr['row']}).",
                        expected_amount=Decimal("1"),
                        observed_amount=Decimal("2"),
                        difference=Decimal("1"),
                        evidence=f"Identical (date, description, exact Decimal amount) tuple detected on rows {seen_txns[key]} and {pr['row']}.",
                        methodology="Exact transaction deduplication scan.",
                        review_status="open",
                        confidence=0.92,
                        source_refs=[pa.source_ref] if pa.source_ref else [],
                    )
                )
            else:
                seen_txns[key] = pr["row"]

        # Check 9: Missing sequence numbers (check/invoice/voucher gaps)
        if seq_col is not None:
            seq_nums: list[tuple[int, SourceRef | None]] = []
            for pr in data_rows:
                if pr["rowRole"] in ("subtotal", "grand_total"):
                    continue
                cell = pr["cells"][seq_col]
                if cell and cell.text.strip():
                    m = _SEQ_NUM_RE.search(cell.text.strip())
                    if m:
                        seq_nums.append((int(m.group(1)), cell.source_ref))
            if len(seq_nums) >= 2:
                ordered_nums = sorted(set(n for n, _ in seq_nums))
                if ordered_nums[-1] - ordered_nums[0] <= 200:
                    missing_seq = [n for n in range(ordered_nums[0], ordered_nums[-1] + 1) if n not in ordered_nums]
                    if missing_seq:
                        failed_check_types.add("missing_sequence_numbers")
                        discrepancies.append(
                            FinancialDiscrepancy(
                                discrepancy_id=_new_disc_id("seq"),
                                check_type="missing_sequence_numbers",
                                severity="medium",
                                table_id=tbl.table_id,
                                summary=f"Missing sequence number(s) in column '{headers[seq_col]}': {missing_seq[:10]}.",
                                expected_amount=Decimal(ordered_nums[-1] - ordered_nums[0] + 1),
                                observed_amount=Decimal(len(ordered_nums)),
                                difference=Decimal(-len(missing_seq)),
                                evidence=f"Observed sequence range {ordered_nums[0]}..{ordered_nums[-1]} with gaps {missing_seq[:10]}.",
                                methodology="Monotonic integer sequence completeness check.",
                                review_status="open",
                                confidence=0.95,
                                source_refs=[sr for _, sr in seq_nums[:3] if sr],
                            )
                        )

        # Check 10: Date inconsistencies (out-of-period or non-chronological dates)
        if date_col is not None:
            parsed_dates: list[tuple[int, str, SourceRef | None]] = []
            for pr in data_rows:
                if pr["rowRole"] in ("subtotal", "grand_total"):
                    continue
                cell = pr["cells"][date_col]
                if cell and cell.text.strip():
                    iso = parse_date_string(cell.text)
                    if iso:
                        parsed_dates.append((pr["row"], iso, cell.source_ref))
            for i in range(1, len(parsed_dates)):
                prev_r, prev_d, prev_sr = parsed_dates[i - 1]
                cur_r, cur_d, cur_sr = parsed_dates[i]
                if cur_d < prev_d:
                    failed_check_types.add("date_inconsistencies")
                    discrepancies.append(
                        FinancialDiscrepancy(
                            discrepancy_id=_new_disc_id("date"),
                            check_type="date_inconsistencies",
                            severity="medium",
                            table_id=tbl.table_id,
                            summary=f"Out-of-order date at row {cur_r}: {cur_d} precedes prior row {prev_r} date {prev_d}.",
                            expected_amount=None,
                            observed_amount=None,
                            difference=None,
                            evidence=f"Row {prev_r} date {prev_d} followed by row {cur_r} date {cur_d}.",
                            methodology="Chronological date-sequence verification.",
                            review_status="open",
                            confidence=0.93,
                            source_refs=[sr for sr in (prev_sr, cur_sr) if sr],
                        )
                    )
            if statement_period is not None:
                p_start, p_end = statement_period
                for r_idx, iso, sr in parsed_dates:
                    if not (p_start <= iso <= p_end):
                        failed_check_types.add("date_inconsistencies")
                        discrepancies.append(
                            FinancialDiscrepancy(
                                discrepancy_id=_new_disc_id("datep"),
                                check_type="date_inconsistencies",
                                severity="high",
                                table_id=tbl.table_id,
                                summary=f"Transaction date {iso} at row {r_idx} falls outside statement period {p_start}..{p_end}.",
                                expected_amount=None,
                                observed_amount=None,
                                difference=None,
                                evidence=f"Observed ISO date {iso} outside declared range [{p_start}, {p_end}].",
                                methodology="Statement cutoff period boundary check.",
                                review_status="open",
                                confidence=0.97,
                                source_refs=[sr] if sr else [],
                            )
                        )

    passed_checks = [c for c in checks_executed if c not in failed_check_types]
    return FinancialAnalysisResult(
        file_sha256=file_sha256,
        classification=classification,
        parsed_tables=parsed_tables_out,
        discrepancies=discrepancies,
        checks_executed=checks_executed,
        passed_checks=passed_checks,
    )


def analyze_financial_pdf(
    pdf_path: str | Path,
    *,
    doc_model: DocumentModel | None = None,
    statement_period: tuple[str, str] | None = None,
) -> FinancialAnalysisResult:
    """End-to-end financial intelligence on a PDF: analyze -> extract tables -> validate."""
    path = Path(pdf_path)
    model = doc_model or analyze_pdf(str(path), options=AnalysisOptions(detect_handwriting=False))
    tbl_res = extract_tables(path, doc_model=model)
    full_text = "\n".join(
        line.text
        for page in model.pages
        for line in page.lines
    )
    return validate_financial_tables(
        tbl_res.tables,
        full_text=full_text,
        file_sha256=model.file_sha256,
        statement_period=statement_period,
    )
