"""Milestone 80: Financial Character Recognition & Reconstruction Engine.

Generalized parser and candidate reconstructor for difficult printed financial
amounts across US and international accounting formats.

Handles:
- Broken digits & touching characters
- Decimal points mistaken for commas & commas mistaken for decimal points
- Multiple decimal points (e.g. `$8.175.00` -> flags syntax defect + candidate `$8,175.00`)
- Fragmented amounts split across adjacent OCR tokens (e.g. `$304,` + `102.75`,
  `$627,130.` + `/5`, `(` + `$4,250.00` + `)`, `$` in separate currency column + `12,340.50`,
  `1,250.00` + `CR`/`DR`/`-`)
- Missing thousands separators, misplaced currency symbols, parentheses mistaken
  for digits, trailing/thin negative signs, table-border fragments (`|$1,250.00|`),
  superscript footnote markers (`$12,500.00*`, `$12,500.00¹`, `$12,500.00 (1)`),
  and international formats (`1.234,56 €`, `1'234.56 CHF`, `1 234,56 EUR`).

NONNEGOTIABLE INVARIANTS:
- Uses exact `Decimal` arithmetic only.
- NEVER silently rounds sub-cent values.
- NEVER silently converts an unreadable value to zero (`0`).
- NEVER hardcodes fixture-specific numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .ir import BBox

_CURRENCY_SYMBOLS = ("$", "€", "£", "¥")
_CURRENCY_CODES = ("USD", "CAD", "EUR", "GBP", "JPY", "CHF", "AUD")

_LETTER_TO_DIGIT: dict[str, str] = {
    "O": "0", "o": "0", "D": "0",
    "I": "1", "l": "1", "|": "1", "!": "1",
    "Z": "2", "z": "2",
    "S": "5", "s": "5",
    "G": "6", "b": "6",
    "/": "7",
    "B": "8",
    "g": "9", "q": "9",
}

_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_FOOTNOTE_SUFFIX_RE = re.compile(r"(?:\*+|†|‡|§|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\s*\(\d{1,2}\)|\s*\[\d{1,2}\])$")
_BORDER_NOISE_RE = re.compile(r"^[\|\[\]¦_~]+|[\|\[\]¦_~]+$")


@dataclass(frozen=True)
class ReconstructedCandidate:
    text: str
    value: Decimal | None
    sign: str  # positive | negative | zero | unknown
    currency: str
    locale_format: str  # us | european | swiss | space_grouped | plain
    score: float  # 0.0..1.0 plausibility score
    transforms: tuple[str, ...]
    rationale: str


@dataclass(frozen=True)
class FinancialSyntaxDiagnosis:
    raw_text: str
    is_valid_strict: bool
    parsed_decimal: Decimal | None
    sign: str
    currency: str
    locale_format: str
    anomalies: tuple[str, ...]
    candidates: tuple[ReconstructedCandidate, ...]
    requires_second_pass: bool
    unreadable: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "rawText": self.raw_text,
            "isValidStrict": self.is_valid_strict,
            "parsedDecimal": str(self.parsed_decimal) if self.parsed_decimal is not None else None,
            "sign": self.sign,
            "currency": self.currency,
            "localeFormat": self.locale_format,
            "anomalies": list(self.anomalies),
            "requiresSecondPass": self.requires_second_pass,
            "unreadable": self.unreadable,
            "candidates": [
                {
                    "text": c.text,
                    "value": str(c.value) if c.value is not None else None,
                    "sign": c.sign,
                    "currency": c.currency,
                    "localeFormat": c.locale_format,
                    "score": round(c.score, 4),
                    "transforms": list(c.transforms),
                    "rationale": c.rationale,
                }
                for c in self.candidates
            ],
        }


def _sign_label(val: Decimal | None) -> str:
    if val is None:
        return "unknown"
    if val < 0:
        return "negative"
    if val > 0:
        return "positive"
    return "zero"


def _detect_currency(s: str) -> str:
    for sym in _CURRENCY_SYMBOLS:
        if sym in s:
            return sym
    up = s.upper()
    for code in _CURRENCY_CODES:
        if re.search(rf"\b{code}\b", up):
            return code
    return ""


def parse_international_decimal(raw: str, *, locale_hint: str = "auto") -> tuple[Decimal | None, str, tuple[str, ...]]:
    """Parse US, European (`1.234,56`), Swiss (`1'234.56`), and space-grouped amounts with exact Decimal.

    Returns `(value_or_None, detected_locale_format, anomalies)`.
    NEVER silently rounds sub-cent values and NEVER coerces invalid strings to 0!
    """
    anomalies: list[str] = []
    s = (raw or "").strip().replace("\u2212", "-").replace("\u2013", "-").replace("\u00a0", " ")
    if not s or re.fullmatch(r"[\-–—]+", s):
        return None, "plain", ("accounting_dash_or_empty",)

    # Detect border noise (e.g. "|$1,250.00|")
    if _BORDER_NOISE_RE.search(s):
        anomalies.append("table_border_fragment")
        s = _BORDER_NOISE_RE.sub("", s).strip()

    # Detect trailing footnote markers (e.g. "$12,500.00*" or "$12,500.00¹" or "$12,500.00 (1)")
    if _FOOTNOTE_SUFFIX_RE.search(s) and not re.fullmatch(r"\([^()]+\)", s):
        anomalies.append("footnote_marker_attached")
        s = _FOOTNOTE_SUFFIX_RE.sub("", s).strip()

    # Detect internal spaces inside digits/separators (e.g. "$304, 102.75" or "$627,130. /5")
    if re.search(r"[,.\d]\s+[,.\d/]", s):
        # Allow pure space thousands grouping only if no comma/dot precedes space (e.g. "1 234,56")
        if re.search(r"[,.]\s+\d|\d\s+[,.]", s):
            anomalies.append("internal_space_fragmentation")

    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    elif s.startswith("(") ^ s.endswith(")"):
        anomalies.append("unbalanced_parenthesis")
        s = s.strip("() ")

    # Separated CR/DR markers
    m_crdr = re.search(r"\s*(CR|DR)$", s, flags=re.IGNORECASE)
    if m_crdr:
        if m_crdr.group(1).upper() == "CR":
            neg = True
        s = s[: m_crdr.start()].strip()

    # Strip currency codes & symbols (flag misplaced internal currency symbol!)
    for code in _CURRENCY_CODES:
        s = re.sub(rf"(?:^\s*{code}\s+|\s+{code}\s*$)", "", s, flags=re.IGNORECASE).strip()
    if any(sym in s[1:-1] for sym in _CURRENCY_SYMBOLS if len(s) > 2):
        anomalies.append("misplaced_currency_symbol")
    for sym in _CURRENCY_SYMBOLS:
        s = s.replace(sym, "").strip()

    if s.startswith("-"):
        neg = True
        s = s[1:].strip()
    elif s.endswith("-"):
        neg = True
        s = s[:-1].strip()

    if s.endswith("%"):
        s = s[:-1].strip()

    # Reject non-numeric noise characters immediately (e.g. "/5", letters in digits)
    if re.search(r"[^0-9.,'\s]", s):
        anomalies.append("unexpected_non_numeric_character")
        return None, "unknown", tuple(anomalies)

    # Multiple decimal points (e.g. "8.175.00" — Codex Mac failure!)
    dot_count = s.count(".")
    comma_count = s.count(",")
    if dot_count >= 2 and comma_count == 0:
        anomalies.append("multiple_decimal_points")
        return None, "malformed", tuple(anomalies)
    if comma_count >= 2 and dot_count == 0:
        # Valid only if strictly US thousands grouping like 1,234,567 (no trailing 2-digit cents comma)
        if not re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):
            anomalies.append("malformed_comma_grouping")
            return None, "malformed", tuple(anomalies)

    # Swiss apostrophe grouping: 1'234.56
    if "'" in s:
        if re.fullmatch(r"\d{1,3}(?:'\d{3})+(?:\.\d+)?", s):
            clean = s.replace("'", "")
            val = Decimal(clean)
            return (-val if (neg and val != 0) else val), "swiss", tuple(anomalies)
        anomalies.append("malformed_apostrophe_grouping")
        return None, "malformed", tuple(anomalies)

    # Space-grouped international (e.g. "1 234,56" or "1 234.56")
    if " " in s:
        if re.fullmatch(r"\d{1,3}(?: \d{3})+(?:,\d{1,6})?", s) and dot_count == 0:
            clean = s.replace(" ", "").replace(",", ".")
            val = Decimal(clean)
            return (-val if (neg and val != 0) else val), "space_grouped", tuple(anomalies)
        if re.fullmatch(r"\d{1,3}(?: \d{3})+(?:\.\d{1,6})?", s) and comma_count == 0:
            clean = s.replace(" ", "")
            val = Decimal(clean)
            return (-val if (neg and val != 0) else val), "space_grouped", tuple(anomalies)
        anomalies.append("unexpected_whitespace_in_amount")
        return None, "malformed", tuple(anomalies)

    # European format: 1.234,56 (dot thousands, comma decimal)
    if dot_count >= 1 and comma_count == 1 and s.rfind(",") > s.rfind("."):
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{1,8}", s):
            clean = s.replace(".", "").replace(",", ".")
            val = Decimal(clean)
            return (-val if (neg and val != 0) else val), "european", tuple(anomalies)
        anomalies.append("malformed_european_separator")
        return None, "malformed", tuple(anomalies)

    # Single comma with 1-2 trailing digits and no dot -> European decimal OR US comma-for-decimal confusion
    if comma_count == 1 and dot_count == 0 and re.fullmatch(r"\d+,\d{1,2}", s):
        if locale_hint == "european":
            val = Decimal(s.replace(",", "."))
            return (-val if (neg and val != 0) else val), "european", tuple(anomalies)
        anomalies.append("ambiguous_comma_decimal_separator")
        return None, "ambiguous", tuple(anomalies)

    # US format: optional thousands commas + optional decimal (preserving exact sub-cent precision!)
    if comma_count >= 1:
        if not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,8})?", s):
            anomalies.append("malformed_thousands_grouping")
            return None, "malformed", tuple(anomalies)
        clean = s.replace(",", "")
        try:
            val = Decimal(clean)
            return (-val if (neg and val != 0) else val), "us", tuple(anomalies)
        except InvalidOperation:
            return None, "malformed", tuple(anomalies)

    # Plain decimal or integer (exact Decimal, zero silent rounding!)
    if re.fullmatch(r"\d+(?:\.\d{1,8})?", s):
        if len(s.split(".")[0]) >= 5 and "." in s:
            anomalies.append("missing_thousands_separator")
        try:
            val = Decimal(s)
            return (-val if (neg and val != 0) else val), "plain", tuple(anomalies)
        except InvalidOperation:
            return None, "malformed", tuple(anomalies)

    anomalies.append("unparseable_numeric_syntax")
    return None, "malformed", tuple(anomalies)


def diagnose_and_reconstruct_financial_token(
    raw_text: str,
    *,
    locale_hint: str = "us",
) -> FinancialSyntaxDiagnosis:
    """Strictly diagnose financial syntax and generate scored reconstruction candidates (ZERO silent mutation)."""
    raw = (raw_text or "").strip()
    currency = _detect_currency(raw)
    val, loc_fmt, anomalies = parse_international_decimal(raw, locale_hint=locale_hint)
    anom_list = list(anomalies)
    candidates: list[ReconstructedCandidate] = []

    if val is not None and not anom_list:
        return FinancialSyntaxDiagnosis(
            raw_text=raw,
            is_valid_strict=True,
            parsed_decimal=val,
            sign=_sign_label(val),
            currency=currency,
            locale_format=loc_fmt,
            anomalies=(),
            candidates=(
                ReconstructedCandidate(
                    text=raw,
                    value=val,
                    sign=_sign_label(val),
                    currency=currency,
                    locale_format=loc_fmt,
                    score=1.0,
                    transforms=(),
                    rationale="Strict valid accounting syntax",
                ),
            ),
            requires_second_pass=False,
            unreadable=False,
        )

    # --- Candidate generation for malformed/corrupted OCR financial tokens ---
    # 1. Multiple decimal points (e.g. "$8.175.00" -> "$8,175.00")
    if "multiple_decimal_points" in anom_list:
        m_multi = re.fullmatch(r"([($€£\-−]*)\s*(\d{1,3}(?:\.\d{3})+)\.(\d{2})([)\-]*)", raw)
        if m_multi:
            repaired = f"{m_multi.group(1)}{m_multi.group(2).replace('.', ',')}.{m_multi.group(3)}{m_multi.group(4)}"
            r_val, r_loc, r_an = parse_international_decimal(repaired, locale_hint="us")
            if r_val is not None and not r_an:
                candidates.append(
                    ReconstructedCandidate(
                        text=repaired,
                        value=r_val,
                        sign=_sign_label(r_val),
                        currency=currency,
                        locale_format=r_loc,
                        score=0.86,
                        transforms=("thousands_dot_to_comma",),
                        rationale="Multiple decimal points matching US thousands pattern (d.ddd.dd -> d,ddd.dd); verify via ROI pass",
                    )
                )

    # 2. Internal space fragmentation & slash/letter OCR corruption (e.g. "$304, 102.75", "$627,130. /5")
    compact = re.sub(r"\s+", "", raw)
    if compact != raw:
        c_val, c_loc, c_an = parse_international_decimal(compact, locale_hint=locale_hint)
        if c_val is not None:
            candidates.append(
                ReconstructedCandidate(
                    text=compact,
                    value=c_val,
                    sign=_sign_label(c_val),
                    currency=currency,
                    locale_format=c_loc,
                    score=0.72 if not c_an else 0.58,
                    transforms=("collapse_internal_whitespace",),
                    rationale="Collapsed OCR whitespace fragmentation inside amount; requires ROI re-recognition",
                )
            )

    # 3. Confusable letter/slash -> digit repair (e.g. "/5" -> "75", "O" -> "0", "S" -> "5")
    mapped = "".join(_LETTER_TO_DIGIT.get(ch, ch) for ch in compact)
    if mapped != compact:
        m_val, m_loc, m_an = parse_international_decimal(mapped, locale_hint=locale_hint)
        if m_val is not None:
            candidates.append(
                ReconstructedCandidate(
                    text=mapped,
                    value=m_val,
                    sign=_sign_label(m_val),
                    currency=currency,
                    locale_format=m_loc,
                    score=0.68 if not m_an else 0.52,
                    transforms=("collapse_whitespace", "confusable_glyph_to_digit"),
                    rationale="Mapped visually confusable OCR glyphs (/, O, I, l, S, B, Z, G, g) to digits; requires visual verification",
                )
            )

    # 4. Comma-instead-of-decimal repair (e.g. "$4,420,75" or "1250,50")
    if "ambiguous_comma_decimal_separator" in anom_list or "malformed_comma_grouping" in anom_list:
        if re.search(r",\d{2}[)\-]*$", compact):
            repaired_dec = re.sub(r",(\d{2})([)\-]*)$", r".\1\2", compact)
            d_val, d_loc, d_an = parse_international_decimal(repaired_dec, locale_hint="us")
            if d_val is not None and not d_an:
                candidates.append(
                    ReconstructedCandidate(
                        text=repaired_dec,
                        value=d_val,
                        sign=_sign_label(d_val),
                        currency=currency,
                        locale_format=d_loc,
                        score=0.78,
                        transforms=("trailing_comma_to_decimal",),
                        rationale="Trailing comma with 2 fractional digits suggests decimal-point confusion or European decimal",
                    )
                )

    # 5. Missing thousands separator or footnote/border cleanup (already parsed val != None with anomaly)
    if val is not None and not any(c.value == val for c in candidates):
        candidates.append(
            ReconstructedCandidate(
                text=raw,
                value=val,
                sign=_sign_label(val),
                currency=currency,
                locale_format=loc_fmt,
                score=0.82 if set(anom_list) <= {"missing_thousands_separator", "footnote_marker_attached", "table_border_fragment"} else 0.65,
                transforms=tuple(anom_list),
                rationale=f"Parsed with non-fatal formatting anomaly: {', '.join(anom_list)}",
            )
        )

    candidates.sort(key=lambda c: c.score, reverse=True)
    # Trigger second-pass ROI / engine arbitration for ANY material syntax/fragmentation defect!
    fatal_anomalies = {
        "multiple_decimal_points",
        "internal_space_fragmentation",
        "unexpected_non_numeric_character",
        "malformed_thousands_grouping",
        "malformed_comma_grouping",
        "unexpected_whitespace_in_amount",
        "unbalanced_parenthesis",
        "ambiguous_comma_decimal_separator",
        "unparseable_numeric_syntax",
    }
    needs_retry = bool(set(anom_list) & fatal_anomalies) or val is None
    unreadable = (val is None) and (len(candidates) == 0)

    return FinancialSyntaxDiagnosis(
        raw_text=raw,
        is_valid_strict=False,
        parsed_decimal=val,
        sign=_sign_label(val),
        currency=currency,
        locale_format=loc_fmt,
        anomalies=tuple(anom_list),
        candidates=tuple(candidates),
        requires_second_pass=needs_retry,
        unreadable=unreadable,
    )


def reading_order_line_groups(
    boxes: list[Any] | tuple[Any, ...],
    *,
    tol_factor: float = 0.65,
    min_tol: float = 0.010,
) -> list[list[int]]:
    """Group normalized word boxes `(x0, y0, x1, y1)` into visual lines in reading order.

    Returns index lists: lines top-to-bottom, words left-to-right inside each line. A word joins
    the current line when its vertical center lies within `max(tol_factor * tallest_word_in_line,
    min_tol)` of the line's mean center. This is the same grouping used to build OCR lines, so word
    order and line text always agree. Ascenders, descenders, punctuation and slash glyphs shift a
    word's top edge but not its line membership (unlike bucketing on a rounded top coordinate,
    which splits a line whenever word tops straddle a bucket edge).
    """
    n = len(boxes)
    if n == 0:
        return []
    cys = [(float(boxes[i][1]) + float(boxes[i][3])) * 0.5 for i in range(n)]
    hts = [max(0.0, float(boxes[i][3]) - float(boxes[i][1])) for i in range(n)]
    x0s = [float(boxes[i][0]) for i in range(n)]
    order = sorted(range(n), key=lambda i: (cys[i], x0s[i]))
    groups: list[list[int]] = []
    cy_sums: list[float] = []
    max_hts: list[float] = []
    for i in order:
        if groups:
            avg_cy = cy_sums[-1] / len(groups[-1])
            tol = max(max_hts[-1] * tol_factor, min_tol)
            if abs(cys[i] - avg_cy) <= tol:
                groups[-1].append(i)
                cy_sums[-1] += cys[i]
                max_hts[-1] = max(max_hts[-1], hts[i])
                continue
        groups.append([i])
        cy_sums.append(cys[i])
        max_hts.append(hts[i])
    for grp in groups:
        grp.sort(key=lambda i: x0s[i])
    return groups


def order_raw_words_for_reading(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return raw OCR word dicts in visual reading order (lines top-to-bottom, words left-to-right)."""
    groups = reading_order_line_groups([w["box"] for w in raw_words])
    return [raw_words[i] for grp in groups for i in grp]


# Money-like token that a trailing glyph fragment can belong to (e.g. "$12,345.7", "$627,130.", "12,345")
_MONEY_HEAD_RE = re.compile(r"^[(\-−]*[$€£¥]?\d[\d,.]*$")
# Short fragment carrying a slash/bar glyph (e.g. "/5", "./5", "7/5", "/") that OCR split off an amount
_SLASH_FRAGMENT_RE = re.compile(r"^(?:[.,]?[/|\\][0-9IlOoSB/|\\]{0,3}|[0-9IlOoSB]{1,3}[/|\\][0-9IlOoSB/|\\]{0,3})\)?$")
# Currency-marked or thousands-grouped amount showing exactly one fractional digit (cents digit split off)
_ONE_FRACTION_DIGIT_MONEY_RE = re.compile(r"^[(\-−]*(?:[$€£¥]\d+|[$€£¥]?\d{1,3}(?:,\d{3})+)\.\d$")


def merge_fragmented_financial_tokens(raw_words: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Detect and re-join OCR-fragmented financial tokens on the same visual line.

    Examples:
      - `"$304,"` + `"102.75"` -> merged candidate `"$304, 102.75"` (flagged as fragmented for ROI re-OCR!)
      - `"$627,130."` + `"/5"` -> merged candidate `"$627,130. /5"` (flagged as fragmented for ROI re-OCR!)
      - `"$12,345.7"` + `"/5"` -> merged candidate `"$12,345.7 /5"` (slash fragment; never accepted as 12,345.7)
      - `"$12,345.7"` + `"5"` -> merged candidate `"$12,345.7 5"` (split cents digits; flagged, never re-guessed)
      - `"("` + `"$4,250.00"` + `")"` -> `"($4,250.00)"`
      - `"$"` + `"12,340.50"` -> `"$12,340.50"`
      - `"1,250.00"` + `"CR"` / `"DR"` / `"-"` -> `"1,250.00 CR"`
    Merged candidates keep the joined raw glyphs (with a visible separator where a gap existed), so
    downstream syntax diagnosis flags them; nothing here invents digits.
    Returns `(merged_words, fragmentation_events)` in visual reading order.
    """
    if len(raw_words) < 2:
        return list(raw_words), []

    # Visual reading order: proper line grouping on vertical centers, then x0 within each line
    indexed = order_raw_words_for_reading(raw_words)
    out: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    i = 0
    while i < len(indexed):
        cur = dict(indexed[i])
        cur_txt = str(cur["text"]).strip()
        bx0, by0, bx1, by1 = [float(v) for v in cur["box"]]
        cur_h = max(0.005, by1 - by0)
        cur_cy = (by0 + by1) * 0.5

        merged_any = False
        while i + 1 < len(indexed):
            nxt = indexed[i + 1]
            nxt_txt = str(nxt["text"]).strip()
            nx0, ny0, nx1, ny1 = [float(v) for v in nxt["box"]]
            nxt_cy = (ny0 + ny1) * 0.5
            same_line = abs(nxt_cy - cur_cy) <= max(cur_h * 0.85, 0.015)
            h_gap = nx0 - bx1
            if not same_line or h_gap < -0.005 or h_gap > 0.065:
                break

            should_join = False
            join_sep = ""
            reason = ""
            # Case A: Standalone currency symbol or "(" before numeric token
            if cur_txt in ("$", "€", "£", "(", "($", "(-", "-") and re.match(r"^[$€£]?\d", nxt_txt):
                should_join, join_sep, reason = True, "", "split_currency_or_open_paren"
            # Case B: Trailing comma or decimal split from digits/noise (e.g. "$304," + "102.75" or "$627,130." + "/5")
            elif re.search(r"[$€£\d][,.]$", cur_txt) and re.match(r"^[\d/IlOoSB]{1,4}(?:\.\d{1,2})?\)?$", nxt_txt):
                should_join, join_sep, reason = True, " ", "fragmented_amount_across_separator"
            # Case C: Standalone closing ")" or trailing "-" / "CR" / "DR" after numeric token
            elif any(ch.isdigit() for ch in cur_txt) and nxt_txt.upper() in (")", "-", "CR", "DR"):
                should_join = True
                join_sep = "" if nxt_txt in (")", "-") else " "
                reason = "split_closing_sign_or_drcr"
            # Case D: Slash/bar glyph fragment touching a money-like token (e.g. "$12,345.7" + "/5")
            elif (
                _MONEY_HEAD_RE.match(cur_txt)
                and any(ch in cur_txt for ch in ("$", "€", "£", "¥", ",", "."))
                and _SLASH_FRAGMENT_RE.match(nxt_txt)
                and h_gap <= max(cur_h * 1.2, 0.012)
            ):
                should_join, join_sep, reason = True, " ", "slash_fragment_adjacent_to_amount"
            # Case E: Cents digit split off a one-fraction-digit amount (e.g. "$12,345.7" + "5")
            elif (
                _ONE_FRACTION_DIGIT_MONEY_RE.match(cur_txt)
                and re.match(r"^\d\)?$", nxt_txt)
                and h_gap <= max(cur_h * 1.2, 0.012)
            ):
                should_join, join_sep, reason = True, " ", "split_cents_digit"

            if not should_join:
                break

            joined_text = f"{cur_txt}{join_sep}{nxt_txt}"
            events.append({
                "left": cur_txt,
                "right": nxt_txt,
                "mergedText": joined_text,
                "reason": reason,
            })
            cur_txt = joined_text
            bx0 = min(bx0, nx0)
            by0 = min(by0, ny0)
            bx1 = max(bx1, nx1)
            by1 = max(by1, ny1)
            cur["text"] = cur_txt
            cur["box"] = [bx0, by0, bx1, by1]
            cur["conf"] = round(min(float(cur["conf"]), float(nxt["conf"])), 2)
            cur["fragmented"] = True
            i += 1
            merged_any = True

        out.append(cur)
        i += 1
    return out, events
