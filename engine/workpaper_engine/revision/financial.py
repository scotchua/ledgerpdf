"""Exact Decimal / integer-cents financial schedule comparison (Stage 5)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Any

_DASH_VALUES = frozenset({"-", "–", "—", "--", "n/a", "N/A"})
_OCR_AMBIGUOUS_RE = re.compile(r"(?<=\d)[OlI](?=\d)|\b[OlI]\d+[.,]\d{2}\b")
_PERIOD_RE = re.compile(r"\b(FY\s*20\d{2}|20\d{2}|Q[1-4](?:\s*20\d{2})?)\b", re.I)
# Matches currency amounts with optional separate minus, spaced parens, and CR/DR marker.
# Comma-grouped numbers require at least one comma group (\d{1,3}(?:,\d{3})+),
# while ungrouped numbers match all contiguous digits (\d+) so 1234.56 is never split.
_AMOUNT_TOKEN_RE = re.compile(
    r"""
    (?<![A-Za-z\d])(?<!\d\.)
    (?:
      (?P<lparen>\(\s*)?
      (?P<sign>[-−+]\s*)?
      (?P<curr>[$€£]\s*)?
      (?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)
      (?P<rparen>\s*\))?
      # Ledger exports write a negative as 1,234.50-. Only a minus touching the figure counts
      # (a spaced dash is an empty column), and never one after a bare year. $2,024- and $2024-
      # carry a currency sign, so they are not years.
      (?P<trail>(?(curr)|(?<!\b19\d\d)(?<!\b20\d\d))[-−](?=\s|$))?
      (?:\s+(?P<dc>CR|DR))?
    )
    (?!\d)(?!\.\d)
    | (?P<dash>[—–])
    """,
    re.VERBOSE | re.I,
)
_BARE_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
# Step 1: Recognize full calendar dates (with optional trailing linked years such as
# "December 31, 2025 and 2024") and drop the entire date including the day.
_MONTH_NAMES = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?"
)
# Non-whitespace control marker (Python's \s matches \x1c-\x1f, so use \x01).
_DATE_MARKER = "\x01"
# Rule 1 & 2: Only `and`, `&`, `to`, `through`, or `/` may link another year after a
# written date (never `,` or `-`), and the linked year must be a bare 4-digit year
# (not decimals, comma-grouped, currency-prefixed, parenthesized, signed, or CR/DR).
_LINKED_YEAR = (
    r"(?:\s+(?:and|to|through)\s+|\s*(?:&|/)\s*)"
    r"(?:FY\s*)?(?:19|20)\d{2}"
    r"(?!\.\d)(?!\d)(?!,\d)(?!\s*\))(?!\s+(?:CR|DR)\b)"
)
_WRITTEN_FULL_DATE = (
    rf"(?:\b{_MONTH_NAMES}\s+(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}(?!\.\d)(?!\d)"
    rf"|\b(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\s+{_MONTH_NAMES},?\s+(?:19|20)\d{{2}}(?!\.\d)(?!\d))"
)
_NUMERIC_FULL_DATE = (
    r"(?:(?<![\d/])(?<!\d\.)(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:(?:19|20)\d{2}|\d{2})(?![\d/])(?!\.\d)"
    r"|(?<![\d/-])(?<!\d\.)(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])-(?:(?:19|20)\d{2}|\d{2})(?![\d/-])(?!\.\d)"
    r"|(?<![\d/-])(?<!\d\.)(?:19|20)\d{2}-(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])(?![\d/-])(?!\.\d))"
)
_SINGLE_FULL_DATE = rf"(?:{_WRITTEN_FULL_DATE}|{_NUMERIC_FULL_DATE})"
_YEARLESS_DATE = (
    rf"(?:\b{_MONTH_NAMES}\s+(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\b"
    rf"|\b(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\s+{_MONTH_NAMES}\b"
    rf"|(?<![\d/])(?<!\d\.)(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])(?![\d/])(?!\.\d))"
)
_RANGE_CONN = r"(?:\s*[-–]\s*|\s+(?:to|through)\s+)"
_FULL_DATE_RE = re.compile(
    rf"""
    (?:{_SINGLE_FULL_DATE}|{_YEARLESS_DATE}){_RANGE_CONN}(?:{_SINGLE_FULL_DATE})
    | (?:{_WRITTEN_FULL_DATE})(?:{_LINKED_YEAR})*
    | (?:{_NUMERIC_FULL_DATE})
    """,
    re.VERBOSE | re.I,
)
# Step 2: Detect rows composed solely of years/periods (no non-period label or amount).
_PERIOD_ONLY_TOKEN_RE = re.compile(
    r"""
    \b(?:FY\s*)?(?:19|20)\d{2}\b
    | \bQ[1-4](?:\s*(?:19|20)\d{2})?\b
    | \b(?:tax|fiscal|calendar)\s+years?\b
    | \byears?\b
    | \bperiods?\b
    | \b(?:and|to|through|for|the|of|as|ended|ending)\b
    | [,&/:\-.\s]+
    """,
    re.VERBOSE | re.I,
)


def _is_period_only_row(cleaned_line: str) -> bool:
    """Return True if the line (after stripping full dates) contains only years/periods."""
    stripped = re.sub(r"\(\s*\)", " ", cleaned_line.replace(_DATE_MARKER, " "))
    if not stripped.strip():
        return True
    residual = _PERIOD_ONLY_TOKEN_RE.sub("", stripped)
    return residual == ""


@dataclass
class ParsedAmount:
    rawText: str
    kind: str  # "numeric" | "zero" | "dash_unreported" | "blank" | "uncertain_ocr"
    decimalStr: str | None
    cents: int | None
    currency: str | None
    sign: int  # -1, 0, +1
    dcMarker: str | None  # "CR" | "DR" | None
    precision: int
    needsReview: bool
    possibleYear: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_exact_amount(raw: str) -> ParsedAmount:
    """Parse a financial amount string with exact Decimal / integer-cents precision.

    Never silently converts blank or em-dash to zero. Flags OCR-ambiguous tokens
    and retains separate minus signs, spaced parentheses, CR/DR, and currency.
    """
    text = raw.strip()
    if not text:
        return ParsedAmount(raw, "blank", None, None, None, 0, None, 0, False)
    if text in _DASH_VALUES:
        return ParsedAmount(raw, "dash_unreported", None, None, None, 0, None, 0, False)
    if _OCR_AMBIGUOUS_RE.search(text):
        return ParsedAmount(raw, "uncertain_ocr", None, None, None, 0, None, 0, True)

    m = _AMOUNT_TOKEN_RE.fullmatch(text)
    if not m:
        return ParsedAmount(raw, "uncertain_ocr", None, None, None, 0, None, 0, True)

    if m.group("dash"):
        return ParsedAmount(raw, "dash_unreported", None, None, None, 0, None, 0, False)

    has_lp = bool(m.group("lparen"))
    has_rp = bool(m.group("rparen"))
    if has_lp != has_rp:
        # Unmatched parenthesis — refuse to guess sign!
        return ParsedAmount(raw, "uncertain_ocr", None, None, None, 0, None, 0, True)

    curr = (m.group("curr") or "").strip() or None
    sign_tok = (m.group("sign") or "").strip()
    if m.group("trail") and (has_lp or sign_tok):
        # Two signs on one figure: refuse to guess.
        return ParsedAmount(raw, "uncertain_ocr", None, None, curr, 0, None, 0, True)
    dc = (m.group("dc") or "").upper() or None
    num_str = m.group("num").replace(",", "")

    try:
        dec = Decimal(num_str)
    except InvalidOperation:
        return ParsedAmount(raw, "uncertain_ocr", None, None, curr, 0, dc, 0, True)

    prec = -dec.as_tuple().exponent if dec.as_tuple().exponent < 0 else 0
    is_neg = has_lp or sign_tok in ("-", "−") or bool(m.group("trail"))
    if is_neg and dec != 0:
        dec = dec.copy_negate()  # unary minus would round a very long figure
    sign_val = 0 if dec == 0 else (-1 if dec < 0 else 1)

    cents: int | None = None
    if prec <= 2:
        # Digits, not Decimal arithmetic: its 28-digit limit would round away a cent.
        whole, _, frac = num_str.partition(".")
        cents = sign_val * int(whole + frac.ljust(2, "0"))
    # Step 3 & 4: A bare 4-digit integer from 1900 to 2099 with NO currency sign,
    # comma, decimal point, parentheses, explicit sign, or CR/DR marker may be a year.
    possible_year = bool(_BARE_YEAR_RE.fullmatch(text))
    kind = "zero" if dec == 0 else "numeric"
    return ParsedAmount(
        rawText=raw,
        kind=kind,
        decimalStr=format(dec, "f"),
        cents=cents,
        currency=curr,
        sign=sign_val,
        dcMarker=dc,
        precision=prec,
        needsReview=possible_year,
        possibleYear=possible_year,
    )


def _extract_schedule_row(line: str, row_index: int) -> dict[str, Any] | None:
    stripped = line.strip()
    if not stripped:
        return None
    # Step 1: Drop full calendar dates and ranges, leaving a neutral marker so a dash
    # before a removed date never becomes the sign of a following amount (RF-21).
    cleaned = re.sub(r"\s+", " ", _FULL_DATE_RE.sub(f" {_DATE_MARKER} ", stripped)).strip()
    # Step 2: Skip rows made solely of years or periods (e.g. "2025 2024", "Tax year 2025").
    if _is_period_only_row(cleaned):
        return None
    matches = list(_AMOUNT_TOKEN_RE.finditer(cleaned))
    tokens: list[tuple[int, int, str]] = []
    for m in matches:
        tok = m.group(0).strip()
        if not tok:
            continue
        tokens.append((m.start(), m.end(), tok))

    if not tokens:
        return None

    # Drop leading/inline bare years that are immediately followed by label words
    # before a real amount (e.g., "FY 2024 Cash 1,234.56").
    filtered_tokens: list[tuple[int, int, str]] = []
    for i, (s, e, tok) in enumerate(tokens):
        if _BARE_YEAR_RE.fullmatch(tok) and i + 1 < len(tokens):
            between = cleaned[e:tokens[i + 1][0]]
            if re.search(r"[A-Za-z]", between):
                continue
        filtered_tokens.append((s, e, tok))
    tokens = filtered_tokens
    if not tokens:
        return None

    raw_label = cleaned[:tokens[0][0]].replace(_DATE_MARKER, " ")
    raw_label = re.sub(r"\(\s*\)", " ", raw_label)
    label = re.sub(r"\s+", " ", raw_label).strip(" ,.:-")
    if not label:
        return None
    parsed = [parse_exact_amount(tok) for _, _, tok in tokens]
    return {
        "rowIndex": row_index,
        "label": label,
        "labelKey": label.lower(),
        "values": [p.to_dict() for p in parsed],
        "isTotal": bool(re.search(r"\b(total|subtotal|net|balance)\b", label, re.I)),
    }


def _extract_period_headers(lines: list[str]) -> list[str]:
    for ln in lines[:8]:
        found = [m.group(0).upper().replace(" ", "") for m in _PERIOD_RE.finditer(ln)]
        if len(found) >= 2:
            return found
    return []


def _values_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] in ("blank", "dash_unreported"):
        return True
    if a["kind"] == "uncertain_ocr":
        return False
    return a["decimalStr"] == b["decimalStr"] and a["dcMarker"] == b["dcMarker"] and a["currency"] == b["currency"]


def compare_financial_schedules(
    before_lines: list[str],
    after_lines: list[str],
    *,
    prior_waivers: list[dict[str, Any]] | None = None,
    page_context: dict[str, Any] | None = None,
    text_truncated: bool = False,
) -> dict[str, Any]:
    """Compare financial schedule rows with exact Decimal/cents arithmetic."""
    b_periods = _extract_period_headers(before_lines)
    a_periods = _extract_period_headers(after_lines)
    swapped_years = bool(len(b_periods) >= 2 and b_periods != a_periods and sorted(b_periods) == sorted(a_periods))

    b_rows = [r for i, ln in enumerate(before_lines) if (r := _extract_schedule_row(ln, i)) is not None]
    a_rows = [r for i, ln in enumerate(after_lines) if (r := _extract_schedule_row(ln, i)) is not None]

    # Index rows by normalized label preserving order for repeated labels
    b_by_label: dict[str, list[dict[str, Any]]] = {}
    a_by_label: dict[str, list[dict[str, Any]]] = {}
    for r in b_rows:
        b_by_label.setdefault(r["labelKey"], []).append(r)
    for r in a_rows:
        a_by_label.setdefault(r["labelKey"], []).append(r)

    waiver_by_label = {str(w.get("label", "")).lower(): w for w in (prior_waivers or [])}

    findings: list[dict[str, Any]] = []
    flagged_checks: list[dict[str, Any]] = []
    if swapped_years:
        findings.append({
            "kind": "swapped_period_columns",
            "severity": "attention",
            "beforePeriods": b_periods,
            "afterPeriods": a_periods,
            "message": f"Column period headers changed order: {b_periods} -> {a_periods}",
        })

    all_labels = list(dict.fromkeys([r["labelKey"] for r in b_rows] + [r["labelKey"] for r in a_rows]))
    changed_count = 0
    one_cent_count = 0
    invalidated_waivers = 0

    for lkey in all_labels:
        blist = b_by_label.get(lkey, [])
        alist = a_by_label.get(lkey, [])
        max_len = max(len(blist), len(alist))
        for occ in range(max_len):
            br = blist[occ] if occ < len(blist) else None
            ar = alist[occ] if occ < len(alist) else None
            if br is None and ar is not None:
                if ar["values"] and all(v.get("possibleYear") for v in ar["values"]):
                    flagged_checks.append({
                        "kind": "possible_year_check",
                        "severity": "check",
                        "message": "may be a year, check",
                        "label": ar["label"],
                        "occurrence": occ,
                        "columnIndex": 0,
                        "beforeValue": None,
                        "afterValue": ar["values"][0],
                        "pageContext": page_context,
                    })
                    continue
                findings.append({
                    "kind": "row_added",
                    "severity": "info",
                    "label": ar["label"],
                    "afterRow": ar["rowIndex"],
                    "afterValues": ar["values"],
                    "calculatedDiscrepancy": True,
                    "humanDisposition": None,
                })
                changed_count += 1
                continue
            if ar is None and br is not None:
                if br["values"] and all(v.get("possibleYear") for v in br["values"]):
                    flagged_checks.append({
                        "kind": "possible_year_check",
                        "severity": "check",
                        "message": "may be a year, check",
                        "label": br["label"],
                        "occurrence": occ,
                        "columnIndex": 0,
                        "beforeValue": br["values"][0],
                        "afterValue": None,
                        "pageContext": page_context,
                    })
                    continue
                findings.append({
                    "kind": "row_removed",
                    "severity": "attention",
                    "label": br["label"],
                    "beforeRow": br["rowIndex"],
                    "beforeValues": br["values"],
                    "calculatedDiscrepancy": True,
                    "humanDisposition": None,
                })
                changed_count += 1
                continue
            assert br is not None and ar is not None
            n_cols = max(len(br["values"]), len(ar["values"]))
            for col in range(n_cols):
                bv = br["values"][col] if col < len(br["values"]) else parse_exact_amount("").to_dict()
                av = ar["values"][col] if col < len(ar["values"]) else parse_exact_amount("").to_dict()
                if _values_equal(bv, av):
                    continue
                # Step 4: Bare 1900..2099 number changes are flagged to check, never confirmed or dropped.
                if bv.get("possibleYear") or av.get("possibleYear"):
                    flagged_checks.append({
                        "kind": "possible_year_check",
                        "severity": "check",
                        "message": "may be a year, check",
                        "label": br["label"],
                        "occurrence": occ,
                        "columnIndex": col,
                        "beforeValue": bv,
                        "afterValue": av,
                        "pageContext": page_context,
                    })
                    continue
                delta_cents: int | None = None
                if bv["cents"] is not None and av["cents"] is not None:
                    delta_cents = av["cents"] - bv["cents"]
                kind = "amount_changed"
                if delta_cents is not None and abs(delta_cents) == 1:
                    kind = "one_cent_change"
                    one_cent_count += 1
                elif bv["dcMarker"] != av["dcMarker"] and bv["decimalStr"] == av["decimalStr"]:
                    kind = "cr_dr_flip"
                elif bv["cents"] is not None and av["cents"] is not None and bv["cents"] == -av["cents"] and bv["cents"] != 0:
                    kind = "sign_flip"
                elif bv["kind"] in ("dash_unreported", "blank") and av["kind"] == "zero":
                    kind = "missing_vs_zero"
                elif av["kind"] in ("dash_unreported", "blank") and bv["kind"] == "zero":
                    kind = "zero_vs_missing"
                elif br["isTotal"] or ar["isTotal"]:
                    kind = "subtotal_changed"
                elif bv["kind"] == "uncertain_ocr" or av["kind"] == "uncertain_ocr":
                    kind = "uncertain_ocr"

                # NEVER allow an old waiver to automatically cover a new or changed difference
                prior_w = waiver_by_label.get(lkey)
                waiver_status = None
                if prior_w is not None:
                    waiver_status = "invalidated_by_new_diff"
                    invalidated_waivers += 1

                findings.append({
                    "kind": kind,
                    "severity": "attention",
                    "label": br["label"],
                    "occurrence": occ,
                    "columnIndex": col,
                    "beforePeriod": b_periods[col] if col < len(b_periods) else None,
                    "afterPeriod": a_periods[col] if col < len(a_periods) else None,
                    "beforeValue": bv,
                    "afterValue": av,
                    # A JavaScript number holds 2**53 - 1 exactly. The text is always exact.
                    "deltaCents": delta_cents if delta_cents is None or abs(delta_cents) < 2 ** 53 else None,
                    "deltaCentsExact": None if delta_cents is None else str(delta_cents),
                    "calculatedDiscrepancy": True,
                    "humanDisposition": None,
                    "priorWaiver": prior_w,
                    "waiverStatus": waiver_status,
                    "pageContext": page_context,
                })
                changed_count += 1

    return {
        "beforePeriods": b_periods,
        "afterPeriods": a_periods,
        "swappedPeriodColumns": swapped_years,
        "beforeRowCount": len(b_rows),
        "afterRowCount": len(a_rows),
        "linesComparedBefore": len(before_lines),
        "linesComparedAfter": len(after_lines),
        "incomplete": bool(text_truncated),
        "changedCount": changed_count,
        "oneCentChangeCount": one_cent_count,
        "invalidatedWaiverCount": invalidated_waivers,
        "flaggedYearCount": len(flagged_checks),
        "flaggedYearChecks": flagged_checks,
        "findings": findings,
    }
