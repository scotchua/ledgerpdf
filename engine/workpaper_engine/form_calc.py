"""Deterministic local Decimal calculation, date/number formatting, and
allowlisted AcroForm action support (FORM-05).

Design invariants:
- Fixed 28-digit local-context ``decimal.Decimal`` arithmetic for ordinary calculations (bounded 15-digit
  integer magnitude and up to 12 input fractional digits); never uses ``eval``
  or executes embedded PDF JavaScript.
- Strictly distinguishes missing/blank inputs (``None`` / ``""``) from zero
  (``0`` / ``"0.00"``).
- Evaluates calculated fields in topological dependency order, rejecting cycles,
  unknown field references, overflow, division by zero, and malformed numeric
  or calendar date inputs with structured per-field diagnostics.
- Supports transparent per-field overrides and resets while keeping calculated
  provenance intact.
- Emits an anchored allowlist of standard ``AF*`` formatting templates in ``/AA``
  and, far more narrowly, ``AFSimple_Calculate("SUM", ...)`` calculation actions.
  A ``/AA /C`` action is emitted only for fields returned by
  ``external_calc_action_fields`` (one shared predicate decides eligibility and
  emission), and only when the caller explicitly passes
  ``has_ledger_only_dependents=False``; omitting it fails closed (AF-calc-12).
  External readers evaluate ``AF*`` scripts in IEEE-754 binary64, so products,
  over-precise inputs, half-up ties, and scaled magnitudes near ``2^53`` can
  diverge from LedgerPDF's ``Decimal`` values; those cases never receive
  ``/AA /C`` (AF-calc-13). No external reader runtime parity is claimed or
  tested here. Empty or arbitrary ``/AA`` scripts are rejected.
- Acrobat adds the number a box stores, not the number it shows. ``evaluate_form`` keeps a saved input,
  and a total's unrounded result, for downstream math only for fields flagged ``trust_raw``;
  ``acrobat_raw_chain_fields`` decides which fields qualify (exact saved script text, saved calculation
  order, closed chain, no LedgerPDF-only reader). Every other input keeps the round-to-displayed-decimals contract.
- Such a total that is genuinely negative but rounds to zero is shown with its negative style, as Acrobat
  paints it (``signed_zero_text``). ``format_decimal`` and every other value still show a rounded zero unsigned.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import (
    Decimal,
    Inexact,
    InvalidOperation,
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    localcontext,
)
import json
import re
import zlib
from typing import Any


MAX_MAGNITUDE = Decimal("999999999999999.999999")
MAX_DECIMALS = 6
MAX_INPUT_FRACTION_DIGITS = 12
_MAX_SAVED_FRACTION_DIGITS = 40
# Allow for 15 integer places, the full saved scale (including percent notation),
# and carries from up to 64 addends and the external bound's additional count factor.
_EXACT_SUM_PRECISION = 15 + _MAX_SAVED_FRACTION_DIGITS + 2 + 4
# Acrobat-compatible products admit at most 16 operands of that size.
_EXACT_PRODUCT_PRECISION = 16 * (15 + _MAX_SAVED_FRACTION_DIGITS)
MAX_FORMULA_CHARS = 512
MAX_AST_NODES = 128
MAX_AST_DEPTH = 16
MAX_LEDGER_META_BYTES = 65536
# A binder can contain hundreds of fields, each with up to 64 long operand names.
MAX_ASSEMBLED_LEDGER_META_BYTES = 16 * 1024 * 1024
MAX_REPORT_AP_BYTES = 64 * 1024
MAX_REPORT_AP_TOTAL_BYTES = 8 * 1024 * 1024
LEDGER_CALC_VERSION = 1

_ENGLISH_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_MONTH_TO_NUM = {m: i + 1 for i, m in enumerate(_ENGLISH_MONTHS)}

ROUNDING_MODES: dict[str, str] = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "half_down": ROUND_HALF_DOWN,
    "floor": ROUND_FLOOR,
    "ceiling": ROUND_CEILING,
    "truncate": ROUND_DOWN,
}

DATE_FORMATS: dict[str, tuple[str, str]] = {
    "YYYY-MM-DD": ("%Y-%m-%d", "yyyy-mm-dd"),
    "MM/DD/YYYY": ("%m/%d/%Y", "mm/dd/yyyy"),
    "DD/MM/YYYY": ("%d/%m/%Y", "dd/mm/yyyy"),
    "MMM DD, YYYY": ("_EN_MMM_DD_YYYY", "mmm dd, yyyy"),
}

FORMAT_KINDS = frozenset({"none", "number", "currency", "percent", "date"})
CALC_OPS = frozenset({"sum", "difference", "product", "ratio", "percent", "round", "if_blank", "formula"})
BLANK_MODES = frozenset({"skip", "zero", "propagate_blank"})
NEGATIVE_STYLES = frozenset({"minus", "parens", "trailing_minus"})
_CURRENCY_FORBIDDEN_CHARS = set("0123456789+-.,()%\r\n\t\"\\")

# Strict anchored regexes for allowlisted standard /AA actions emitted by LedgerPDF.
_ALLOWLIST_CURRENCY = r"(?:[^0-9+\-.,()%\x00-\x1f\x7f-\uffff\"\\]{0,8})"
_RE_AF_SIMPLE = re.compile(
    r'^AFSimple_Calculate\("(SUM|PRD|AVG|MIN|MAX)",\s*new Array\('
    r'((?:"[A-Za-z0-9_ -]{1,120}"(?:\s*,\s*"[A-Za-z0-9_ -]{1,120}")*)?)\)\);$'
)
_RE_AF_NUMBER_FMT = re.compile(
    rf'^AFNumber_Format\(([0-6]),\s*([0-3]),\s*([0-3]),\s*0,\s*"{_ALLOWLIST_CURRENCY}",\s*(true|false)\);$'
)
_RE_AF_NUMBER_KEY = re.compile(
    rf'^AFNumber_Keystroke\(([0-6]),\s*([0-3]),\s*([0-3]),\s*0,\s*"{_ALLOWLIST_CURRENCY}",\s*(true|false)\);$'
)
_RE_AF_PERCENT_FMT = re.compile(r"^AFPercent_Format\(([0-6]),\s*([0-3])\);$")
_RE_AF_PERCENT_KEY = re.compile(r"^AFPercent_Keystroke\(([0-6]),\s*([0-3])\);$")
_RE_AF_DATE_FMT = re.compile(
    r'^AFDate_FormatEx\("(yyyy-mm-dd|mm/dd/yyyy|dd/mm/yyyy|mmm dd, yyyy)"\);$'
)
_RE_AF_DATE_KEY = re.compile(
    r'^AFDate_KeystrokeEx\("(yyyy-mm-dd|mm/dd/yyyy|dd/mm/yyyy|mmm dd, yyyy)"\);$'
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,119}$")
# Field names that may appear verbatim inside an emitted AFSimple_Calculate array.
_AF_FIELD_NAME_RE = re.compile(r"[A-Za-z0-9_ -]{1,120}")
# AF-calc-13: conservative binary64 bound for external SUM recalculation. For n
# inputs on a 10^-d grid with A = sum of |inputs|, n binary64 conversions and
# n - 1 additions err by at most about n * A * 2^-53, which stays under half a
# display unit while n * A * 10^d < 2^52. LedgerPDF requires <= 2^50 (4x margin)
# on the values it saves; above it, /AA /C is never emitted. This is an analytic
# bound, not an external reader runtime test.
EXTERNAL_SUM_SCALED_LIMIT = Decimal(2) ** 50


class FormCalcError(ValueError):
    """Typed calculation or validation error carrying field-level diagnostics."""

    def __init__(self, code: str, detail: str, diagnostics: list[dict[str, Any]] | None = None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.diagnostics = diagnostics or []


def _refuse(code: str, detail: str, diagnostics: list[dict[str, Any]] | None = None):
    raise FormCalcError(code, detail, diagnostics)


def _check_magnitude(value: Decimal, field: str, source_field: str | None = None) -> Decimal:
    if not value.is_finite() or value.copy_abs() > MAX_MAGNITUDE:
        _refuse(
            "FORM_CALC_OVERFLOW",
            f"Field '{field}' exceeded the supported decimal range.",
            [{"field": field, "code": "FORM_CALC_OVERFLOW", "detail": "Value exceeds 1e15 magnitude limit.",
              **({"source_field": source_field} if source_field else {})}],
        )
    return value


def parse_numeric(raw: object, *, field: str = "<input>", currency_symbol: str = "$", allow_extra_frac: bool = False) -> Decimal | None:
    """Parse an input value into exact Decimal, returning None strictly for missing/blank."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        _refuse(
            "FORM_CALC_INVALID_INPUT",
            f"Field '{field}' cannot use a boolean as a number.",
            [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Boolean value is not numeric."}],
        )
    if isinstance(raw, Decimal):
        return _check_magnitude(raw, field)
    if isinstance(raw, int):
        return _check_magnitude(Decimal(raw), field)
    if isinstance(raw, float):
        try:
            dec = Decimal(str(raw))
        except InvalidOperation:
            dec = Decimal("NaN")
        if not dec.is_finite():
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' contains a non-finite number.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Non-finite float input."}],
            )
        return _check_magnitude(dec, field)
    if not isinstance(raw, str):
        _refuse(
            "FORM_CALC_INVALID_INPUT",
            f"Field '{field}' has an unsupported value type.",
            [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Expected text or number."}],
        )
    text = raw.strip()
    if text == "":
        return None

    negative = False
    if text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if not inner:
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' has empty parentheses.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Malformed numeric text."}],
            )
        negative = True
        text = inner

    is_percent = False
    if text.endswith("%"):
        is_percent = True
        text = text[:-1].strip()

    # Handle leading/trailing signs and currency symbols.
    if text.startswith("-"):
        if negative:
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' has conflicting negative signs.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Conflicting negative notation."}],
            )
        negative = True
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    if text.endswith("-"):
        if negative:
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' has conflicting negative signs.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Conflicting negative notation."}],
            )
        negative = True
        text = text[:-1].strip()

    sym = (currency_symbol or "$").strip()
    for token in (sym, "$"):
        if token and text.startswith(token):
            text = text[len(token):].strip()
            break

    if text.startswith("-"):
        if negative:
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' has conflicting negative signs.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Conflicting negative notation."}],
            )
        negative = True
        text = text[1:].strip()

    if not text or any(c.isspace() for c in text):
        _refuse(
            "FORM_CALC_INVALID_INPUT",
            f"Field '{field}' is not a valid number.",
            [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Malformed numeric text."}],
        )

    if "," in text:
        # Validate standard comma grouping on the integer part (no commas in fraction).
        main_part, dot, frac_part = text.partition(".")
        if "," in frac_part:
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' has malformed grouping commas.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Malformed numeric commas."}],
            )
        groups = main_part.split(",")
        if not groups[0].isdigit() or len(groups[0]) > 3 or any(not g.isdigit() or len(g) != 3 for g in groups[1:]):
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' has malformed grouping commas.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Malformed numeric commas."}],
            )
        text = main_part.replace(",", "") + dot + frac_part

    if not re.fullmatch(r"(?:\d+(?:\.\d*)?|\.\d+)", text):
        _refuse(
            "FORM_CALC_INVALID_INPUT",
            f"Field '{field}' contains non-numeric text.",
            [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Unrecognized numeric characters."}],
        )

    if "." in text:
        frac = text.split(".", 1)[1]
        max_frac = _MAX_SAVED_FRACTION_DIGITS if allow_extra_frac else MAX_INPUT_FRACTION_DIGITS
        if len(frac) > max_frac:
            _refuse(
                "FORM_CALC_INVALID_INPUT",
                f"Field '{field}' exceeds {max_frac} fractional digits.",
                [{"field": field, "code": "FORM_CALC_INVALID_INPUT",
                  "detail": f"Fractional precision exceeds {max_frac} digits."}],
            )
    try:
        val = Decimal(f"-{text}" if negative else text)
    except InvalidOperation:
        _refuse(
            "FORM_CALC_INVALID_INPUT",
            f"Field '{field}' could not be parsed as a decimal.",
            [{"field": field, "code": "FORM_CALC_INVALID_INPUT", "detail": "Invalid decimal literal."}],
        )
    if is_percent:
        sign, digits, exponent = val.as_tuple()
        val = Decimal((sign, digits, exponent - 2))
    return _check_magnitude(val, field)


def _format_parsed_date(d: date, date_format: str) -> str:
    if date_format == "MMM DD, YYYY":
        return f"{_ENGLISH_MONTHS[d.month - 1]} {d.day:02d}, {d.year:04d}"
    return d.strftime(DATE_FORMATS[date_format][0])


def _parse_strict_date_string(text: str, date_format: str) -> date | None:
    candidates = [date_format] + ([] if date_format == "YYYY-MM-DD" else ["YYYY-MM-DD"])
    for fmt_name in candidates:
        if fmt_name == "YYYY-MM-DD":
            m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
            if m:
                y, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if 1900 <= y <= 2199:
                    try:
                        return date(y, mo, dy)
                    except ValueError:
                        return None
        elif fmt_name in ("MM/DD/YYYY", "DD/MM/YYYY"):
            m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", text)
            if m:
                a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                mo, dy = (a, b) if fmt_name == "MM/DD/YYYY" else (b, a)
                if 1900 <= y <= 2199:
                    try:
                        return date(y, mo, dy)
                    except ValueError:
                        return None
        elif fmt_name == "MMM DD, YYYY":
            m = re.fullmatch(r"([A-Z][a-z]{2}) (\d{2}), (\d{4})", text)
            if m:
                mo = _MONTH_TO_NUM.get(m.group(1))
                dy, y = int(m.group(2)), int(m.group(3))
                if mo is not None and 1900 <= y <= 2199:
                    try:
                        return date(y, mo, dy)
                    except ValueError:
                        return None
    return None


def parse_and_format_date(raw: object, date_format: str = "YYYY-MM-DD", *, field: str = "<date>") -> str:
    """Strictly validate a calendar date string and normalize to date_format."""
    if date_format not in DATE_FORMATS:
        _refuse(
            "FORM_CALC_INVALID_SPEC",
            f"Field '{field}' has unsupported date format '{date_format}'.",
            [{"field": field, "code": "FORM_CALC_INVALID_SPEC", "detail": f"Unsupported date format {date_format}."}],
        )
    if raw is None:
        return ""
    if not isinstance(raw, str):
        _refuse(
            "FORM_INVALID_DATE",
            f"Field '{field}' date must be a string.",
            [{"field": field, "code": "FORM_INVALID_DATE", "detail": "Expected date string."}],
        )
    text = raw.strip()
    if text == "":
        return ""
    parsed = _parse_strict_date_string(text, date_format)
    if parsed is None:
        _refuse(
            "FORM_INVALID_DATE",
            f"Field '{field}' contains an invalid calendar date (expected {date_format}).",
            [{"field": field, "code": "FORM_INVALID_DATE",
              "detail": f"Invalid calendar date '{text}'; expected {date_format}."}],
        )
    assert parsed is not None
    return _format_parsed_date(parsed, date_format)


def normalize_format_spec(raw: object, *, kind: str = "text", date_format: str | None = None) -> dict[str, Any]:
    """Normalize and validate a field display format dictionary."""
    if raw is None:
        if kind == "date":
            df = date_format or "YYYY-MM-DD"
            if df not in DATE_FORMATS:
                _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported date_format '{df}'.")
            return {"kind": "date", "date_format": df}
        return {"kind": "none"}
    if not isinstance(raw, dict):
        _refuse("FORM_CALC_INVALID_SPEC", "Field format specification must be an object.")
    fkind = raw.get("kind", "none")
    if fkind not in FORMAT_KINDS:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported format kind '{fkind}'.")
    if fkind == "date" or kind == "date":
        df = raw.get("date_format", date_format or "YYYY-MM-DD")
        if not isinstance(df, str) or df not in DATE_FORMATS:
            _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported date format '{df}'.")
        return {"kind": "date", "date_format": df}
    if fkind == "none":
        return {"kind": "none"}
    decimals = raw.get("decimals", 2)
    if type(decimals) is not int or not 0 <= decimals <= MAX_DECIMALS:
        _refuse("FORM_CALC_INVALID_SPEC", "Format decimals must be an integer between 0 and 6.")
    rounding = raw.get("rounding", "half_up")
    if rounding not in ROUNDING_MODES:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported rounding mode '{rounding}'.")
    thousands = raw.get("thousands_sep", True)
    if type(thousands) is not bool:
        _refuse("FORM_CALC_INVALID_SPEC", "thousands_sep must be a boolean.")
    neg = raw.get("negative_style", "minus")
    if neg not in NEGATIVE_STYLES:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported negative_style '{neg}'.")
    currency = raw.get("currency_symbol", "$")
    if (
        not isinstance(currency, str)
        or len(currency) > 8
        or any(not 32 <= ord(c) <= 126 or c in _CURRENCY_FORBIDDEN_CHARS for c in currency)
    ):
        _refuse(
            "FORM_CALC_INVALID_SPEC",
            "currency_symbol must be up to 8 printable ASCII characters without digits or numeric punctuation.",
        )
    if fkind == "currency" and not currency:
        currency = "$"
    return {
        "kind": fkind,
        "decimals": decimals,
        "rounding": rounding,
        "thousands_sep": thousands,
        "negative_style": neg,
        "currency_symbol": currency,
    }


def round_decimal(value: Decimal, decimals: int = 2, rounding: str = "half_up", *, field: str = "<calc>") -> Decimal:
    """Quantize a Decimal deterministically using explicit rounding mode."""
    if rounding not in ROUNDING_MODES:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported rounding mode '{rounding}'.")
    if type(decimals) is not int or not 0 <= decimals <= MAX_DECIMALS:
        _refuse("FORM_CALC_INVALID_SPEC", "Decimals must be an integer between 0 and 6.")
    q = Decimal("1") if decimals == 0 else Decimal(f"1e-{decimals}")
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUNDING_MODES[rounding]
        res = value.quantize(q)
    return _check_magnitude(res, field)


def format_decimal(value: Decimal | None, fmt: dict[str, Any] | None, *, field: str = "<calc>") -> str:
    """Format a Decimal (or None -> '') cleanly for PDF display and storage."""
    if value is None:
        return ""
    spec = fmt or {"kind": "none"}
    fkind = spec.get("kind", "none")
    if fkind == "none":
        # Render without a context-sensitive normalize() that rounds away stored digits.
        txt = format(value, "f")
        if "." in txt:
            txt = txt.rstrip("0").rstrip(".")
        return "0" if txt == "-0" else txt

    decimals = int(spec.get("decimals", 2))
    rounding = spec.get("rounding", "half_up")
    thousands = bool(spec.get("thousands_sep", True))
    neg_style = spec.get("negative_style", "minus")
    currency = spec.get("currency_symbol", "$") if fkind == "currency" else ""

    display_val = value * Decimal("100") if fkind == "percent" else value
    rounded = round_decimal(display_val, decimals, rounding, field=field)
    if rounded == 0:
        rounded = Decimal("0").quantize(Decimal("1") if decimals == 0 else Decimal(f"1e-{decimals}"))
    is_neg = rounded < 0
    abs_val = -rounded if is_neg else rounded

    if thousands:
        num_str = f"{abs_val:,.{decimals}f}"
    else:
        num_str = f"{abs_val:.{decimals}f}"

    if fkind == "currency":
        core = f"{currency}{num_str}"
    elif fkind == "percent":
        core = f"{num_str}%"
    else:
        core = num_str

    if not is_neg:
        return core
    if neg_style == "parens":
        return f"({core})"
    if neg_style == "trailing_minus":
        return f"{core}-"
    return f"-{core}"


def signed_zero_text(exact: Decimal | None, rounded: Decimal | None, fmt: dict[str, Any] | None) -> str | None:
    """The text Acrobat paints for a genuinely negative number that rounds to zero, else None.

    ``exact`` is the preserved unrounded result and ``rounded`` the same number at the display decimals.
    Acrobat keeps the negative style there ("-$0.00", "($0.00)"). Exact zero is never signed, and only
    the minus and parentheses styles that Acrobat's number format can express are covered.
    ``format_decimal`` itself is unchanged: it still shows any rounded zero unsigned.
    """
    if exact is None or rounded is None or not isinstance(fmt, dict):
        return None
    if fmt.get("kind") not in ("number", "currency") or fmt.get("negative_style", "minus") not in ("minus", "parens"):
        return None
    if not exact < 0 or rounded != 0:
        return None
    zero = format_decimal(Decimal("0"), fmt)
    return f"({zero})" if fmt.get("negative_style") == "parens" else f"-{zero}"


# ---------------------------------------------------------------------------
# Safe bounded recursive-descent formula parser (NO eval / exec)
# ---------------------------------------------------------------------------

def _tokenize_formula(expr: str) -> list[tuple[str, str]]:
    if not isinstance(expr, str) or not expr.strip():
        _refuse("FORM_CALC_INVALID_SPEC", "Formula expression cannot be blank.")
    if len(expr) > MAX_FORMULA_CHARS:
        _refuse("FORM_CALC_INVALID_SPEC", f"Formula expression exceeds {MAX_FORMULA_CHARS} characters.")
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch in "+-*/(),":
            tokens.append((ch, ch))
            i += 1
            continue
        if ch == "[":
            end = expr.find("]", i + 1)
            if end < 0:
                _refuse("FORM_CALC_INVALID_SPEC", "Unterminated bracketed field reference in formula.")
            name = expr[i + 1:end].strip()
            if not name or "." in name or len(name) > 120:
                _refuse("FORM_CALC_INVALID_SPEC", "Invalid bracketed field reference in formula.")
            tokens.append(("FIELD", name))
            i = end + 1
            continue
        if ch == '"':
            end = expr.find('"', i + 1)
            if end < 0:
                _refuse("FORM_CALC_INVALID_SPEC", "Unterminated string literal in formula.")
            literal = expr[i + 1:end]
            if literal != "":
                _refuse("FORM_CALC_INVALID_SPEC", "Formula string literals are restricted to empty string \"\".")
            tokens.append(("BLANK", ""))
            i = end + 1
            continue
        if ch.isdigit() or ch == ".":
            m = re.match(r"(?:\d+(?:\.\d*)?|\.\d+)", expr[i:])
            if not m:
                _refuse("FORM_CALC_INVALID_SPEC", f"Invalid numeric literal near position {i}.")
            num_txt = m.group(0)
            tokens.append(("NUM", num_txt))
            i += len(num_txt)
            continue
        if ch.isalpha() or ch == "_":
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", expr[i:])
            assert m is not None
            word = m.group(0)
            i += len(word)
            # Peek ahead for function call `(`
            j = i
            while j < n and expr[j].isspace():
                j += 1
            if j < n and expr[j] == "(":
                tokens.append(("FUNC", word.upper()))
            elif word.upper() == "BLANK":
                tokens.append(("BLANK", ""))
            else:
                tokens.append(("FIELD", word))
            continue
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported character '{ch}' in formula.")
    if not tokens:
        _refuse("FORM_CALC_INVALID_SPEC", "Formula expression is empty.")
    return tokens


_ALLOWED_FUNCS = frozenset({"SUM", "DIFF", "PROD", "RATIO", "PCT", "ROUND", "MIN", "MAX", "ABS", "IF_BLANK"})


class _FormulaParser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens = tokens
        self.pos = 0
        self.nodes = 0
        self.refs: list[str] = []

    def _bump(self, depth: int):
        self.nodes += 1
        if self.nodes > MAX_AST_NODES or depth > MAX_AST_DEPTH:
            _refuse("FORM_CALC_INVALID_SPEC", "Formula complexity exceeds safe limit.")

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _consume(self, expected_kind: str | None = None) -> tuple[str, str]:
        tok = self._peek()
        if tok is None or (expected_kind is not None and tok[0] != expected_kind):
            _refuse("FORM_CALC_INVALID_SPEC", "Unexpected end or token in formula.")
        self.pos += 1
        return tok

    def parse(self) -> tuple[dict[str, Any], list[str]]:
        ast = self._expr(0)
        if self.pos != len(self.tokens):
            _refuse("FORM_CALC_INVALID_SPEC", "Unexpected trailing tokens in formula.")
        seen: set[str] = set()
        ordered_refs = []
        for r in self.refs:
            if r not in seen:
                seen.add(r)
                ordered_refs.append(r)
        return ast, ordered_refs

    def _expr(self, depth: int) -> dict[str, Any]:
        node = self._term(depth + 1)
        while (tok := self._peek()) is not None and tok[0] in ("+", "-"):
            op = self._consume()[0]
            right = self._term(depth + 1)
            self._bump(depth)
            node = {"t": "bin", "op": op, "l": node, "r": right}
        return node

    def _term(self, depth: int) -> dict[str, Any]:
        node = self._unary(depth + 1)
        while (tok := self._peek()) is not None and tok[0] in ("*", "/"):
            op = self._consume()[0]
            right = self._unary(depth + 1)
            self._bump(depth)
            node = {"t": "bin", "op": op, "l": node, "r": right}
        return node

    def _unary(self, depth: int) -> dict[str, Any]:
        tok = self._peek()
        if tok is not None and tok[0] in ("+", "-"):
            op = self._consume()[0]
            inner = self._unary(depth + 1)
            self._bump(depth)
            return inner if op == "+" else {"t": "neg", "v": inner}
        return self._primary(depth + 1)

    def _primary(self, depth: int) -> dict[str, Any]:
        self._bump(depth)
        tok = self._peek()
        if tok is None:
            _refuse("FORM_CALC_INVALID_SPEC", "Incomplete formula expression.")
        kind, val = tok
        if kind == "NUM":
            self._consume()
            return {"t": "num", "v": val}
        if kind == "BLANK":
            self._consume()
            return {"t": "blank"}
        if kind == "FIELD":
            self._consume()
            self.refs.append(val)
            return {"t": "ref", "name": val}
        if kind == "FUNC":
            fn = self._consume()[1]
            if fn not in _ALLOWED_FUNCS:
                _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported formula function '{fn}'.")
            self._consume("(")
            args: list[dict[str, Any]] = []
            if self._peek() != (")", ")"):
                args.append(self._expr(depth + 1))
                while self._peek() == (",", ","):
                    self._consume(",")
                    args.append(self._expr(depth + 1))
            self._consume(")")
            _validate_func_arity(fn, args)
            return {"t": "call", "fn": fn, "args": args}
        if kind == "(":
            self._consume("(")
            inner = self._expr(depth + 1)
            self._consume(")")
            return inner
        _refuse("FORM_CALC_INVALID_SPEC", f"Unexpected token '{val}' in formula.")
        raise AssertionError("unreachable")


def _validate_func_arity(fn: str, args: list[dict[str, Any]]) -> None:
    n = len(args)
    if fn in ("SUM", "MIN", "MAX", "PROD") and n < 1:
        _refuse("FORM_CALC_INVALID_SPEC", f"{fn} requires at least 1 argument.")
    elif fn == "DIFF" and n < 2:
        _refuse("FORM_CALC_INVALID_SPEC", "DIFF requires at least 2 arguments.")
    elif fn in ("RATIO", "PCT", "ROUND", "IF_BLANK") and n != 2:
        _refuse("FORM_CALC_INVALID_SPEC", f"{fn} requires exactly 2 arguments.")
    elif fn == "ABS" and n != 1:
        _refuse("FORM_CALC_INVALID_SPEC", "ABS requires exactly 1 argument.")


def parse_formula(expression: str) -> tuple[dict[str, Any], list[str]]:
    """Parse a formula expression safely into an AST and unique referenced fields."""
    tokens = _tokenize_formula(expression)
    return _FormulaParser(tokens).parse()


def _field_list(value: object, *, min_len: int = 1, label: str = "fields") -> list[str]:
    if not isinstance(value, list) or len(value) < min_len or len(value) > 64:
        _refuse("FORM_CALC_INVALID_SPEC", f"Calculation {label} must contain {min_len} to 64 field names.")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or "." in item or len(item) > 120:
            _refuse("FORM_CALC_INVALID_SPEC", f"Invalid referenced field name in calculation {label}.")
        out.append(item)
    return out


def _single_ref(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "." in value or len(value) > 120:
        _refuse("FORM_CALC_INVALID_SPEC", f"Invalid field reference '{label}'.")
    return value


def normalize_calc_spec(raw: object) -> dict[str, Any] | None:
    """Validate and canonicalize a calculation spec and extract dependencies."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        _refuse("FORM_CALC_INVALID_SPEC", "Calculation spec must be an object.")
    op = raw.get("op")
    if op not in CALC_OPS:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported calculation op '{op}'.")
    blank_mode = raw.get("blank_mode", "skip" if op in ("sum", "difference", "product") else "propagate_blank")
    if blank_mode not in BLANK_MODES:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported blank_mode '{blank_mode}'.")
    rounding = raw.get("rounding", "half_up")
    if rounding not in ROUNDING_MODES:
        _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported rounding mode '{rounding}'.")
    decimals = raw.get("decimals")
    if decimals is not None and (type(decimals) is not int or not 0 <= decimals <= MAX_DECIMALS):
        _refuse("FORM_CALC_INVALID_SPEC", "Calculation decimals must be an integer between 0 and 6.")

    spec: dict[str, Any] = {"op": op, "blank_mode": blank_mode, "rounding": rounding}
    if decimals is not None:
        spec["decimals"] = decimals

    if op == "sum":
        fields = _field_list(raw.get("fields"), min_len=1)
        spec["fields"] = fields
        deps = fields
    elif op == "difference":
        if "minuend" in raw:
            minuend = _single_ref(raw.get("minuend"), "minuend")
            subs = _field_list(raw.get("subtrahends"), min_len=1, label="subtrahends")
            spec["minuend"] = minuend
            spec["subtrahends"] = subs
            deps = [minuend, *subs]
        else:
            fields = _field_list(raw.get("fields"), min_len=2)
            spec["fields"] = fields
            deps = fields
    elif op == "product":
        fields = _field_list(raw.get("fields"), min_len=1)
        spec["fields"] = fields
        if raw.get("constant") is not None:
            const = parse_numeric(raw["constant"], field="constant")
            if const is None:
                _refuse("FORM_CALC_INVALID_SPEC", "Product constant cannot be blank.")
            spec["constant"] = str(const)
        deps = fields
    elif op in ("ratio", "percent"):
        num = _single_ref(raw.get("numerator"), "numerator")
        den = _single_ref(raw.get("denominator"), "denominator")
        zero_den = raw.get("zero_denominator", "error")
        if zero_den not in ("error", "blank"):
            _refuse("FORM_CALC_INVALID_SPEC", "zero_denominator must be 'error' or 'blank'.")
        spec["numerator"] = num
        spec["denominator"] = den
        spec["zero_denominator"] = zero_den
        if op == "percent":
            scale_raw = raw.get("scale", "1")
            scale = parse_numeric(scale_raw, field="scale")
            if scale not in (Decimal("1"), Decimal("100")):
                _refuse("FORM_CALC_INVALID_SPEC", "Percent calculation scale must be 1 (ratio) or 100.")
            spec["scale"] = str(int(scale))
        deps = [num, den]
    elif op == "round":
        src = _single_ref(raw.get("field"), "field")
        dec = raw.get("decimals", 2)
        if type(dec) is not int or not 0 <= dec <= MAX_DECIMALS:
            _refuse("FORM_CALC_INVALID_SPEC", "round calculation requires decimals 0..6.")
        spec["field"] = src
        spec["decimals"] = dec
        deps = [src]
    elif op == "if_blank":
        src = _single_ref(raw.get("field"), "field")
        spec["field"] = src
        deps = [src]
        for branch in ("then", "else"):
            f_key = f"{branch}_field"
            v_key = f"{branch}_value"
            if raw.get(f_key) is not None:
                ref = _single_ref(raw[f_key], f_key)
                spec[f_key] = ref
                deps.append(ref)
            elif raw.get(v_key) is not None:
                parsed_const = parse_numeric(raw[v_key], field=v_key)
                if parsed_const is None:
                    _refuse("FORM_CALC_INVALID_SPEC", f"{v_key} cannot be blank.")
                spec[v_key] = str(raw[v_key])
    else:  # formula
        expr = raw.get("expression")
        _, deps = parse_formula(expr)
        spec["expression"] = expr.strip()

    seen: set[str] = set()
    spec["dependencies"] = [d for d in deps if not (d in seen or seen.add(d))]
    return spec


def remap_calc_spec(spec: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    """Rename the operands of a normalized calculation after its fields are copied."""
    result = dict(spec)
    for key in ("fields", "subtrahends", "dependencies"):
        if key in spec:
            result[key] = [names[name] for name in spec[key]]
    for key in ("field", "minuend", "numerator", "denominator", "then_field", "else_field"):
        if key in spec:
            result[key] = names[spec[key]]
    if "expression" in spec:
        expression = spec["expression"]

        def rename(match: re.Match) -> str:
            token = match.group()
            if token.startswith("["):
                return "[" + names[token[1:-1].strip()] + "]"
            if match["identifier"] and token.upper() != "BLANK" and not re.match(r"\s*\(", expression[match.end():]):
                return names.get(token, token)
            return token

        result["expression"] = re.sub(
            r'\[[^\]]*\]|(?:\d+(?:\.\d*)?|\.\d+)|(?P<identifier>[A-Za-z_][A-Za-z0-9_]*)',
            rename, expression,
        )
    normalized = normalize_calc_spec(result)
    assert normalized is not None
    return normalized


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    state: dict[str, int] = {}  # 0 unvisited, 1 visiting, 2 done
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for dep in graph.get(node, []):
            if dep not in graph:
                continue
            st = state.get(dep, 0)
            if st == 1:
                idx = stack.index(dep)
                return stack[idx:] + [dep]
            if st == 0:
                found = dfs(dep)
                if found is not None:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for n in sorted(graph):
        if state.get(n, 0) == 0:
            found = dfs(n)
            if found is not None:
                return found
    return None


def topological_calc_order(fields: list[dict[str, Any]]) -> list[str]:
    """Validate calculation graph (no unknown refs, no cycles) and return topo order."""
    known: set[str] = set()
    for f in fields:
        name = f.get("name")
        if not isinstance(name, str) or not name:
            _refuse("FORM_CALC_INVALID_SPEC", "Every field in calculation graph must have a non-empty name.")
        known.add(name)
    calc_map: dict[str, list[str]] = {}
    diags: list[dict[str, Any]] = []
    for f in fields:
        spec = normalize_calc_spec(f.get("calculation"))
        if spec is None:
            continue
        name = f["name"]
        deps = spec["dependencies"]
        for dep in deps:
            if dep not in known:
                diags.append({
                    "field": name,
                    "code": "FORM_CALC_UNKNOWN_REF",
                    "detail": f"References unknown field '{dep}'.",
                    "source_field": dep,
                })
        calc_map[name] = deps
    if diags:
        first = diags[0]
        _refuse("FORM_CALC_UNKNOWN_REF", f"Field '{first['field']}': {first['detail']}", diags)

    cycle = _find_cycle(calc_map)
    if cycle is not None:
        chain = " -> ".join(cycle)
        diag = [{"field": n, "code": "FORM_CALC_CYCLE",
                 "detail": f"Cyclic dependency: {chain}.", "cycle": cycle}
                for n in cycle[:-1]]
        _refuse("FORM_CALC_CYCLE", f"Calculation cycle detected: {chain}.", diag)

    # Kahn topological sort with deterministic lexicographic tie-breaking.
    indeg: dict[str, int] = {name: 0 for name in calc_map}
    dependents: dict[str, list[str]] = {name: [] for name in calc_map}
    for name, deps in calc_map.items():
        for dep in deps:
            if dep in calc_map:
                indeg[name] += 1
                dependents[dep].append(name)

    ready = sorted(name for name, d in indeg.items() if d == 0)
    order: list[str] = []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for nxt in dependents[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
        ready.sort()
    assert len(order) == len(calc_map)
    return order


def _eval_formula_ast(
    node: dict[str, Any],
    vals: dict[str, Decimal | None],
    *,
    field: str,
    blank_mode: str,
    rounding: str,
) -> Decimal | None:
    kind = node["t"]
    if kind == "num":
        return _check_magnitude(Decimal(node["v"]), field)
    if kind == "blank":
        return None
    if kind == "ref":
        return vals[node["name"]]
    if kind == "neg":
        inner = _eval_formula_ast(node["v"], vals, field=field, blank_mode=blank_mode, rounding=rounding)
        return None if inner is None else -inner
    if kind == "bin":
        op = node["op"]
        left = _eval_formula_ast(node["l"], vals, field=field, blank_mode=blank_mode, rounding=rounding)
        right = _eval_formula_ast(node["r"], vals, field=field, blank_mode=blank_mode, rounding=rounding)
        if left is None or right is None:
            if blank_mode == "propagate_blank":
                return None
            if blank_mode == "skip" and left is None and right is None:
                return None
            # Under blank_mode=="skip", binary infix operators (+, -, *, /) treat one blank side
            # symmetrically as 0 so `a * b` yields 0 if one operand is blank; use variadic `PROD(a, b)`
            # when omitting blank factors is desired (AF-calc-10).
            left = Decimal("0") if left is None else left
            right = Decimal("0") if right is None else right
        with localcontext() as ctx:
            ctx.prec = 28
            ctx.rounding = ROUNDING_MODES[rounding]
            if op == "+":
                res = left + right
            elif op == "-":
                res = left - right
            elif op == "*":
                res = left * right
            else:
                if right == 0:
                    _refuse(
                        "FORM_CALC_DIV_ZERO",
                        f"Field '{field}' divided by zero.",
                        [{"field": field, "code": "FORM_CALC_DIV_ZERO", "detail": "Division by zero."}],
                    )
                res = left / right
        return _check_magnitude(res, field)

    # Function call
    fn = node["fn"]
    args = node["args"]
    if fn == "IF_BLANK":
        cond = _eval_formula_ast(args[0], vals, field=field, blank_mode="propagate_blank", rounding=rounding)
        if cond is not None:
            return cond
        return _eval_formula_ast(args[1], vals, field=field, blank_mode=blank_mode, rounding=rounding)

    evaled = [_eval_formula_ast(a, vals, field=field, blank_mode=blank_mode, rounding=rounding) for a in args]
    if fn in ("SUM", "PROD", "MIN", "MAX"):
        if blank_mode == "propagate_blank" and any(v is None for v in evaled):
            return None
        present = [v for v in evaled if v is not None]
        if not present:
            return Decimal("0") if blank_mode == "zero" else None
        if fn == "SUM":
            with localcontext() as ctx:
                ctx.prec = 28
                res = sum(present, Decimal("0"))
            return _check_magnitude(res, field)
        if fn in ("MIN", "MAX"):
            counted = [Decimal("0") if v is None else v for v in evaled] if blank_mode == "zero" else present
            return min(counted) if fn == "MIN" else max(counted)
        prod = Decimal("1")
        with localcontext() as ctx:
            ctx.prec = 28
            for v in (evaled if blank_mode == "zero" else present):
                prod *= Decimal("0") if v is None else v
                _check_magnitude(prod, field)
        return prod
    if fn == "DIFF":
        if any(v is None for v in evaled):
            if blank_mode == "propagate_blank":
                return None
            if blank_mode == "skip" and all(v is None for v in evaled):
                return None
            evaled = [Decimal("0") if v is None else v for v in evaled]
        with localcontext() as ctx:
            ctx.prec = 28
            res = evaled[0] - sum(evaled[1:], Decimal("0"))
        return _check_magnitude(res, field)
    if fn in ("RATIO", "PCT"):
        num, den = evaled[0], evaled[1]
        if num is None or den is None:
            if blank_mode == "propagate_blank" or (blank_mode == "skip" and num is None and den is None):
                return None
            num = Decimal("0") if num is None else num
            den = Decimal("0") if den is None else den
        if den == 0:
            _refuse(
                "FORM_CALC_DIV_ZERO",
                f"Field '{field}' divided by zero.",
                [{"field": field, "code": "FORM_CALC_DIV_ZERO", "detail": "Division by zero."}],
            )
        with localcontext() as ctx:
            ctx.prec = 28
            ctx.rounding = ROUNDING_MODES[rounding]
            res = num / den
            if fn == "PCT":
                res *= Decimal("100")
        return _check_magnitude(res, field)
    if fn == "ABS":
        v = evaled[0]
        return None if v is None else abs(v)
    if fn == "ROUND":
        v, dec = evaled[0], evaled[1]
        if v is None:
            return None
        if dec is None or dec != int(dec) or not 0 <= int(dec) <= MAX_DECIMALS:
            _refuse("FORM_CALC_INVALID_SPEC", f"Field '{field}' ROUND precision must be integer 0..6.")
        return round_decimal(v, int(dec), rounding, field=field)
    _refuse("FORM_CALC_INVALID_SPEC", f"Unsupported function '{fn}'.")
    raise AssertionError("unreachable")


def _evaluate_one_spec(
    name: str,
    spec: dict[str, Any],
    vals: dict[str, Decimal | None],
) -> Decimal | None:
    op = spec["op"]
    blank_mode = spec["blank_mode"]
    rounding = spec["rounding"]

    if op == "sum":
        raw_inputs = [vals[ref] for ref in spec["fields"]]
        with localcontext() as ctx:
            ctx.prec = 28
            if blank_mode == "propagate_blank" and any(v is None for v in raw_inputs):
                res: Decimal | None = None
            elif blank_mode == "skip":
                present = [v for v in raw_inputs if v is not None]
                res = None if not present else sum(present, Decimal("0"))
            else:  # zero
                res = sum((Decimal("0") if v is None else v for v in raw_inputs), Decimal("0"))
    elif op == "difference":
        if "minuend" in spec:
            seq = [vals[spec["minuend"]]] + [vals[ref] for ref in spec["subtrahends"]]
        else:
            seq = [vals[ref] for ref in spec["fields"]]
        if blank_mode == "propagate_blank" and any(v is None for v in seq):
            res = None
        elif blank_mode == "skip" and all(v is None for v in seq):
            res = None
        else:
            norm = [Decimal("0") if v is None else v for v in seq]
            with localcontext() as ctx:
                ctx.prec = 28
                res = norm[0] - sum(norm[1:], Decimal("0"))
    elif op == "product":
        seq = [vals[ref] for ref in spec["fields"]]
        if blank_mode == "propagate_blank" and any(v is None for v in seq):
            res = None
        elif blank_mode == "skip" and not any(v is not None for v in seq):
            res = None
        else:
            used = [v for v in seq if v is not None] if blank_mode == "skip" else [Decimal("0") if v is None else v for v in seq]
            res = Decimal("1")
            with localcontext() as ctx:
                ctx.prec = 28
                for v in used:
                    res *= v
                    _check_magnitude(res, name)
                if "constant" in spec:
                    res *= Decimal(spec["constant"])
    elif op in ("ratio", "percent"):
        num = vals[spec["numerator"]]
        den = vals[spec["denominator"]]
        if (blank_mode == "propagate_blank" and (num is None or den is None)) or (
            blank_mode == "skip" and num is None and den is None
        ):
            res = None
        else:
            num_d = Decimal("0") if num is None else num
            den_d = Decimal("0") if den is None else den
            if den_d == 0:
                if spec.get("zero_denominator") == "blank":
                    res = None
                else:
                    _refuse(
                        "FORM_CALC_DIV_ZERO",
                        f"Field '{name}' divided by zero.",
                        [{"field": name, "code": "FORM_CALC_DIV_ZERO",
                          "detail": f"Denominator field '{spec['denominator']}' is zero."}],
                    )
                    return None
            else:
                with localcontext() as ctx:
                    ctx.prec = 28
                    ctx.rounding = ROUNDING_MODES[rounding]
                    res = num_d / den_d
                    if op == "percent":
                        res *= Decimal(spec.get("scale", "1"))
    elif op == "round":
        src = vals[spec["field"]]
        res = None if src is None else round_decimal(src, spec["decimals"], rounding, field=name)
    elif op == "if_blank":
        src = vals[spec["field"]]
        if src is not None:
            if "then_field" in spec:
                res = vals[spec["then_field"]]
            elif "then_value" in spec:
                res = parse_numeric(spec["then_value"], field=name)
            else:
                res = src
        else:
            if "else_field" in spec:
                res = vals[spec["else_field"]]
            elif "else_value" in spec:
                res = parse_numeric(spec["else_value"], field=name)
            else:
                res = None
    else:  # formula
        ast, _ = parse_formula(spec["expression"])
        res = _eval_formula_ast(ast, vals, field=name, blank_mode=blank_mode, rounding=rounding)

    if res is None:
        return None
    _check_magnitude(res, name)
    if "decimals" in spec and op != "round":
        res = round_decimal(res, spec["decimals"], rounding, field=name)
    return res


def _quantize_stored_decimal(value: Decimal | None, fmt: dict[str, Any], *, field: str) -> Decimal | None:
    """Match stored Decimal precision exactly to what format_decimal writes to /V (AF-calc-4)."""
    if value is None:
        return None
    fkind = fmt.get("kind", "none")
    if fkind == "none":
        return value
    decimals = int(fmt.get("decimals", 2))
    rounding = fmt.get("rounding", "half_up")
    if fkind == "percent":
        rounded = round_decimal(value * Decimal("100"), decimals, rounding, field=field)
        with localcontext() as ctx:
            ctx.prec = 28
            return rounded / Decimal("100")
    if fkind in ("number", "currency"):
        return round_decimal(value, decimals, rounding, field=field)
    return value


def evaluate_form(
    fields: list[dict[str, Any]],
    *,
    overrides: dict[str, object] | None = None,
    reset_overrides: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate all calculated & formatted fields deterministically in DAG order.

    ``fields`` entries contain at least ``name``, ``kind``, ``value``, and optionally
    ``format``, ``calculation``, ``allow_override``, ``overridden``, ``date_format``.
    Returns a mapping ``{"fields": [...], "order": [...], "values": {...}}`` or raises
    ``FormCalcError`` with per-field diagnostics without partial mutation.
    """
    order = topological_calc_order(fields)
    by_name: dict[str, dict[str, Any]] = {}
    for f in fields:
        name = f.get("name")
        if not isinstance(name, str) or not name:
            _refuse("FORM_CALC_INVALID_SPEC", "Every field must have a non-empty name.")
        if name in by_name:
            _refuse("FORM_CALC_INVALID_SPEC", f"Duplicate field name '{name}' in calculation graph.")
        by_name[name] = f

    override_input = dict(overrides or {})
    reset_set = set(reset_overrides or [])
    for target in list(override_input) + list(reset_set):
        if target not in by_name or not by_name[target].get("calculation"):
            _refuse(
                "FORM_CALC_UNKNOWN_REF",
                f"Override target '{target}' is not a calculated field.",
                [{"field": target, "code": "FORM_CALC_UNKNOWN_REF", "detail": "Not a calculated field."}],
            )

    formats: dict[str, dict[str, Any]] = {}
    numeric_vals: dict[str, Decimal | None] = {}
    prior_display: dict[str, str] = {}
    referenced = {dep for f in fields for dep in (normalize_calc_spec(f.get("calculation")) or {}).get("dependencies", [])}

    for f in fields:
        name = f["name"]
        kind = f.get("kind", "text")
        fmt = normalize_format_spec(f.get("format"), kind=kind, date_format=f.get("date_format"))
        formats[name] = fmt
        raw_val = f.get("value", "")
        prior_display[name] = raw_val if isinstance(raw_val, str) else ""
        if kind in ("checkbox", "radio", "choice", "dropdown", "signature"):
            # Selection/signature fields only become numeric if explicitly referenced by a formula.
            if name in referenced and isinstance(raw_val, str):
                numeric_vals[name] = parse_numeric(raw_val, field=name, currency_symbol=fmt.get("currency_symbol", "$"))
            else:
                numeric_vals[name] = None
            continue
        if kind == "date" or fmt["kind"] == "date":
            normalized_date = parse_and_format_date(raw_val, fmt.get("date_format", "YYYY-MM-DD"), field=name)
            prior_display[name] = normalized_date
            numeric_vals[name] = None
            continue
        if f.get("calculation") is None:
            if name in referenced or fmt["kind"] in ("number", "currency", "percent"):
                parsed_num = parse_numeric(
                    raw_val,
                    field=name,
                    currency_symbol=fmt.get("currency_symbol", "$"),
                    allow_extra_frac=bool(f.get("allow_extra_frac")),
                )
                if f.get("trust_raw") is True and fmt["kind"] in ("number", "currency"):
                    # A saved number inside a supported Acrobat chain: Acrobat adds the stored value,
                    # not the one shown, so the stored precision is kept for downstream math.
                    numeric_vals[name] = parsed_num
                else:
                    numeric_vals[name] = _quantize_stored_decimal(parsed_num, fmt, field=name)
            else:
                numeric_vals[name] = None
        else:
            numeric_vals[name] = None

    records: dict[str, dict[str, Any]] = {}
    for name in order:
        f = by_name[name]
        spec = normalize_calc_spec(f["calculation"])
        assert spec is not None
        fmt = formats[name]
        trust_raw = f.get("trust_raw") is True and fmt["kind"] in ("number", "currency")
        raw_dec = (_evaluate_acrobat_exact(name, spec, fmt, numeric_vals) if trust_raw
                   else _evaluate_one_spec(name, spec, numeric_vals))
        calc_dec = _quantize_stored_decimal(raw_dec, fmt, field=name)
        calc_disp = format_decimal(calc_dec, fmt, field=name)

        was_overridden = bool(f.get("overridden"))
        if name in reset_set:
            was_overridden = False
            override_input.pop(name, None)

        effective_dec = calc_dec
        effective_disp = calc_disp
        is_overridden = False

        if name in override_input:
            if f.get("allow_override", True) is False:
                _refuse(
                    "FORM_CALC_INVALID_SPEC",
                    f"Field '{name}' does not allow manual overrides.",
                    [{"field": name, "code": "FORM_CALC_INVALID_SPEC", "detail": "Overrides disabled on field."}],
                )
            ov_raw = override_input[name]
            ov_dec = _quantize_stored_decimal(
                parse_numeric(ov_raw, field=name, currency_symbol=fmt.get("currency_symbol", "$")),
                fmt,
                field=name,
            )
            if ov_dec is not None:
                effective_dec = ov_dec
                effective_disp = format_decimal(ov_dec, fmt, field=name)
                is_overridden = True
        elif was_overridden and name not in reset_set:
            # Preserve an existing saved override when unrelated inputs update unless reset.
            prev_raw = f.get("value", "")
            prev_dec = _quantize_stored_decimal(
                parse_numeric(prev_raw, field=name, currency_symbol=fmt.get("currency_symbol", "$"),
                              allow_extra_frac=True),
                fmt,
                field=name,
            )
            if prev_dec is not None:
                effective_dec = prev_dec
                effective_disp = format_decimal(prev_dec, fmt, field=name)
                is_overridden = True

        numeric_vals[name] = effective_dec
        exact_text: str | None = None
        if not is_overridden and trust_raw and raw_dec is not None:
            # Display rounds, but a total inside a supported Acrobat chain feeds the next total unrounded.
            numeric_vals[name] = raw_dec
            # Preserve that same unrounded number in /V for the reopened form and downstream actions.
            exact_text = format_decimal(raw_dec, {"kind": "none"})
            if len(exact_text.partition(".")[2]) > _MAX_SAVED_FRACTION_DIGITS:
                _refuse("FORM_CALC_OVERFLOW", f"Field '{name}' exceeds the supported saved decimal precision.")
            # Acrobat keeps the negative style when a genuinely negative total rounds to zero.
            signed = signed_zero_text(raw_dec, calc_dec, fmt)
            if signed is not None:
                calc_disp = effective_disp = signed
        records[name] = {
            "name": name,
            "calculated_value": calc_disp,
            "formatted_value": effective_disp,
            "before": f.get("value", ""),
            "after": effective_disp,
            "overridden": is_overridden,
            "dependencies": list(spec["dependencies"]),
            "changed": effective_disp != f.get("value", ""),
        }
        if exact_text is not None:
            records[name]["exact_value"] = exact_text

    # Format non-calculated formatted number/date fields deterministically as well.
    out_fields = []
    out_values: dict[str, object] = {}
    for f in fields:
        name = f["name"]
        fmt = formats[name]
        kind = f.get("kind", "text")
        if name in records:
            rec = records[name]
            val: object = rec["formatted_value"]
            out_fields.append({
                "name": name,
                "kind": kind,
                "value": val,
                "calculated_value": rec["calculated_value"],
                "overridden": rec["overridden"],
                "dependencies": rec["dependencies"],
                "format": fmt,
            })
        elif kind == "date" or fmt["kind"] == "date":
            val = parse_and_format_date(f.get("value", ""), fmt.get("date_format", "YYYY-MM-DD"), field=name)
            out_fields.append({"name": name, "kind": kind, "value": val, "format": fmt})
        elif fmt["kind"] in ("number", "currency", "percent"):
            dec = numeric_vals[name]
            val = format_decimal(dec, fmt, field=name)
            out_fields.append({"name": name, "kind": kind, "value": val, "format": fmt})
        else:
            val = f.get("value", "")
            out_fields.append({"name": name, "kind": kind, "value": val, "format": fmt})
        out_values[name] = val

    return {
        "order": order,
        "fields": out_fields,
        "values": out_values,
        "calculated": [records[name] for name in order],
    }


# ---------------------------------------------------------------------------
# Allowlisted Acrobat /AA and /LedgerCalc metadata helpers
# ---------------------------------------------------------------------------

def _format_actions(kind: str, fmt: dict[str, Any] | None) -> dict[str, str]:
    """Return allowlisted /AA /F and /K display scripts for one normalized format."""
    actions: dict[str, str] = {}
    if fmt and fmt.get("kind") in ("number", "currency"):
        rounding = fmt.get("rounding", "half_up")
        neg_style = fmt.get("negative_style", "minus")
        if rounding == "half_up" and neg_style in ("minus", "parens"):
            dec = int(fmt.get("decimals", 2))
            sep = 0 if fmt.get("thousands_sep", True) else 1
            neg = 2 if neg_style == "parens" else 0
            curr = fmt.get("currency_symbol", "$") if fmt["kind"] == "currency" else ""
            if all(32 <= ord(c) <= 126 and c not in _CURRENCY_FORBIDDEN_CHARS for c in curr):
                actions["F"] = f'AFNumber_Format({dec}, {sep}, {neg}, 0, "{curr}", true);'
                actions["K"] = f'AFNumber_Keystroke({dec}, {sep}, {neg}, 0, "{curr}", true);'
    elif fmt and fmt.get("kind") == "percent":
        if fmt.get("rounding", "half_up") == "half_up" and fmt.get("negative_style", "minus") == "minus":
            dec = int(fmt.get("decimals", 2))
            sep = 0 if fmt.get("thousands_sep", True) else 1
            actions["F"] = f"AFPercent_Format({dec}, {sep});"
            actions["K"] = f"AFPercent_Keystroke({dec}, {sep});"
    elif fmt and (fmt.get("kind") == "date" or kind == "date"):
        df = fmt.get("date_format", "YYYY-MM-DD")
        if df in ("YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"):
            acro_fmt = DATE_FORMATS[df][1]
            actions["F"] = f'AFDate_FormatEx("{acro_fmt}");'
            actions["K"] = f'AFDate_KeystrokeEx("{acro_fmt}");'
    return actions


def stored_number_text(shown: object, fmt: dict[str, Any] | None) -> str:
    """Text to save in /V or /DV for a value LedgerPDF shows as ``shown``.

    Acrobat's own number functions read "$1,250.75" as not a number and stop with an error box, so a
    box that carries Acrobat's number or percent format is saved as a plain number ("1250.75", and
    "0.21" for 21%). Its appearance keeps the formatted text. Every other value is saved as shown.
    """
    text = "" if shown is None else str(shown)
    if text == "" or not isinstance(fmt, dict) or fmt.get("kind") not in ("number", "currency", "percent") \
            or "F" not in _format_actions("text", fmt):
        return text
    value = parse_numeric(text, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True)
    return "" if value is None else format_decimal(value, {"kind": "none"})


def format_typed_number(raw: str, fmt: dict[str, Any], *, field: str) -> tuple[str, str | None]:
    """Return the Acrobat display and canonical /V for an opted-in number input."""
    fmt = normalize_format_spec(fmt)
    value = parse_numeric(raw, field=field, currency_symbol=fmt["currency_symbol"])
    rounded = _quantize_stored_decimal(value, fmt, field=field)
    shown = signed_zero_text(value, rounded, fmt) or format_decimal(rounded, fmt, field=field)
    return shown, None if value is None else format_decimal(value, {"kind": "none"})


def matches_acrobat_number_actions(field: Any, fmt: dict[str, Any]) -> bool:
    """Require the field's saved format and keystroke actions to match its number format."""
    if _external_number_decimals(fmt) is None:
        return False
    actual = _entry(field, "/AA")
    return all(str(_entry(_entry(actual, f"/{key}"), "/JS")) == script
               for key, script in _format_actions("text", fmt).items())


def shown_number_text(stored: str, fmt: dict[str, Any] | None) -> str:
    """Formatted text for a plain number saved in /V. Text that is not a number comes back unchanged."""
    if stored == "" or not isinstance(fmt, dict) or fmt.get("kind") not in ("number", "currency", "percent"):
        return stored
    try:
        value = parse_numeric(stored, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True)
        return format_decimal(value, fmt)
    except FormCalcError:
        return stored


_RE_SAVED_FORMAT = re.compile(
    r'AF(?:Number_Format\(([0-6]),\s*([01]),\s*([02]),\s*0,\s*"([^"]*)",\s*true'
    r'|Percent_Format\(([0-6]),\s*([01]))\);')


def _entry(node: Any, key: str | int) -> Any:
    """One dictionary entry from either PDF library, or None."""
    try:
        return node[key]
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None


def format_from_actions(field: Any) -> dict[str, Any] | None:
    """The number or percent format a box's own Acrobat action states, for files without /LedgerCalc.

    Flattened exports, assembled packages and other programs keep the box and drop that record.
    Recognizes the supported allowlisted number and percent formats with their permitted spacing."""
    code = str(_entry(_entry(_entry(field, "/AA"), "/F"), "/JS"))
    if not is_allowlisted_action_script("F", code):
        return None
    match = _RE_SAVED_FORMAT.fullmatch(code.strip())
    if match is None:
        return None
    decimals, separator, negative, symbol, pct_decimals, pct_separator = match.groups()
    raw = ({"kind": "percent", "decimals": int(pct_decimals), "thousands_sep": pct_separator == "0"}
           if pct_decimals is not None else
           {"kind": "currency" if symbol else "number", "decimals": int(decimals), "thousands_sep": separator == "0",
            "negative_style": "parens" if negative == "2" else "minus", **({"currency_symbol": symbol} if symbol else {})})
    try:
        return normalize_format_spec(raw)
    except FormCalcError:
        return None


_RE_SHOWN_RUN = re.compile(rb"\(((?:\\.|[^\\()])*)\)\s*Tj", re.DOTALL)


class AppearanceReadBudget:
    """Bound the decoded field appearances used for reporting one file."""

    def __init__(self) -> None:
        self.remaining = MAX_REPORT_AP_TOTAL_BYTES

    def read(self, normal: Any) -> bytes | None:
        from pikepdf import Array, Stream
        from pypdf.generic import ArrayObject, StreamObject

        limit = min(MAX_REPORT_AP_BYTES, self.remaining)
        if limit <= 0:
            return None
        filters = _entry(normal, "/Filter")
        if isinstance(filters, (Array, ArrayObject)):
            if len(filters) != 1:
                return None
            filters = filters[0]
        if filters is not None and (str(filters) != "/FlateDecode" or "/DecodeParms" in normal):
            return None
        # Raw bytes are already decoded for an unfiltered stream. Check their size before copying.
        raw_limit = limit if filters is None else MAX_REPORT_AP_BYTES
        if isinstance(normal, Stream):
            length = _entry(normal, "/Length")
            if type(length) is not int or not 0 <= length <= raw_limit:
                return None
            raw = normal.read_raw_bytes()
        elif isinstance(normal, StreamObject):
            # pypdf's public get_data() decodes the whole stream and caches the result.
            raw = normal._data
        else:
            return None
        if len(raw) > raw_limit:
            return None
        if filters is None:
            self.remaining -= len(raw)
            return raw
        decoder = zlib.decompressobj()
        try:
            decoded = decoder.decompress(raw, limit)
        except zlib.error:
            self.remaining -= limit
            return None
        self.remaining -= len(decoded)
        if decoder.eof and not decoder.unused_data:
            return decoded
        return None


def _printed_text(field: Any, budget: AppearanceReadBudget) -> str | None:
    """The plain text a box's own appearance prints, or None when it cannot be read simply."""
    box = field if _entry(field, "/AP") is not None else _entry(_entry(field, "/Kids"), 0)
    normal = _entry(_entry(box, "/AP"), "/N")
    try:
        if hasattr(normal, "get_object"):
            normal = normal.get_object()
        decoded = budget.read(normal)
        if decoded is None:
            return None
        text = b"".join(_RE_SHOWN_RUN.findall(decoded))
    except Exception:  # noqa: BLE001 - a damaged appearance only means the saved value is reported as is
        return None
    text = text.replace(b"\\050", b"(").replace(b"\\051", b")")
    return re.sub(rb"\\([()\\])", rb"\1", text).decode("latin-1")


def shown_field_text(field: Any, value: object, budget: AppearanceReadBudget | None = None) -> str:
    """The saved value as the box prints it (0.21 as 21.00%), or as saved when it prints something else."""
    text = str(value)
    fmt = format_from_actions(field) or format_from_actions(_entry(field, "/Parent"))
    shown = shown_number_text(text, fmt)
    if shown == text:
        return text
    printed = _printed_text(field, budget if budget is not None else AppearanceReadBudget())
    if printed == shown:
        return printed
    if fmt and text.startswith("-") and shown == format_decimal(Decimal(0), fmt):
        signed_zero = f"({shown})" if fmt["negative_style"] == "parens" else f"-{shown}"
        if printed == signed_zero:
            return printed
    return text


def _external_number_decimals(fmt: dict[str, Any] | None) -> int | None:
    """Display decimals for a number/currency format that also emits AFNumber_* actions, else None."""
    if not isinstance(fmt, dict) or fmt.get("kind") not in ("number", "currency"):
        return None
    decimals = fmt.get("decimals", 2)
    if type(decimals) is not int or not 0 <= decimals <= MAX_DECIMALS:
        return None
    if "F" not in _format_actions("text", fmt):
        return None
    return decimals


_RE_SIMPLE_MIN_MAX = re.compile(
    r"^\s*(MIN|MAX)\s*\(\s*([A-Za-z_][A-Za-z0-9_-]{0,119}(?:\s*,\s*[A-Za-z_][A-Za-z0-9_-]{0,119})+)\s*\)\s*$",
    re.IGNORECASE,
)


def _extract_simple_min_max(expression: object) -> tuple[str, list[str]] | None:
    if not isinstance(expression, str):
        return None
    m = _RE_SIMPLE_MIN_MAX.fullmatch(expression)
    if not m:
        return None
    fn = m.group(1).upper()
    args = [a.strip() for a in m.group(2).split(",")]
    if not 2 <= len(args) <= 64:
        return None
    return fn, args


def _external_calc_script(
    calculation: dict[str, Any] | None,
    fmt: dict[str, Any] | None,
    allow_override: object,
    overridden: object,
) -> tuple[str, str, list[str]] | None:
    """Return (af_func, js_script, referenced_fields) for a field-local Acrobat-safe spec, else None.

    Supports:
    - ``sum`` with ``blank_mode="zero"`` -> ``AFSimple_Calculate("SUM", ...)``
    - ``product`` with ``blank_mode="zero"`` (2..16 fields, no constant) -> ``AFSimple_Calculate("PRD", ...)``
    - ``formula`` strictly matching ``MIN(a, b, ...)`` or ``MAX(a, b, ...)`` with ``blank_mode="zero"``
      -> ``AFSimple_Calculate("MIN"|"MAX", ...)``

    Acrobat reads a blank box as zero in all four functions, so only ``blank_mode="zero"`` agrees with it
    after someone clears a box there. ``_external_field_reason`` keeps products whose inputs carry more
    decimals than the total out of this path (AF-calc-13).
    """
    if not isinstance(calculation, dict) or allow_override is not False or overridden is not False:
        return None
    if (
        calculation.get("rounding", "half_up") != "half_up"
        or "decimals" in calculation
        or calculation.get("constant") is not None
    ):
        return None
    if _external_number_decimals(fmt) is None:
        return None

    op = calculation.get("op")
    blank_mode = calculation.get("blank_mode")
    if op == "sum" and blank_mode == "zero":
        af_fn = "SUM"
        fields = calculation.get("fields")
        if not isinstance(fields, list) or not 1 <= len(fields) <= 64:
            return None
    elif op == "product" and blank_mode == "zero":
        af_fn = "PRD"
        fields = calculation.get("fields")
        if not isinstance(fields, list) or not 2 <= len(fields) <= 16:
            return None
    elif op == "formula" and blank_mode == "zero":
        parsed = _extract_simple_min_max(calculation.get("expression"))
        if parsed is None:
            return None
        af_fn, fields = parsed
    else:
        return None

    if any(not isinstance(f, str) or not _AF_FIELD_NAME_RE.fullmatch(f) for f in fields):
        return None
    if len(set(fields)) != len(fields):
        return None
    args = ", ".join(f'"{f}"' for f in fields)
    return af_fn, f'AFSimple_Calculate("{af_fn}", new Array({args}));', list(fields)


def _external_sum_script(
    calculation: dict[str, Any] | None,
    fmt: dict[str, Any] | None,
    allow_override: object,
    overridden: object,
) -> str | None:
    """Return the exact AFSimple_Calculate script for a field-local supported spec, else None.

    This is the single local predicate shared by ``build_allowlisted_actions``
    (emission) and ``external_calc_action_fields`` (eligibility).
    """
    info = _external_calc_script(calculation, fmt, allow_override, overridden)
    return info[1] if info is not None else None


def build_allowlisted_actions(
    *,
    kind: str,
    fmt: dict[str, Any] | None,
    calculation: dict[str, Any] | None,
    allow_override: bool = True,
    overridden: bool = False,
    has_ledger_only_dependents: bool | None = None,
) -> dict[str, str]:
    """Generate strictly allowlisted Acrobat /AA script entries ONLY when safe.

    LedgerPDF NEVER executes any PDF JavaScript. ``/F`` and ``/K`` are emitted for
    ``half_up`` leading-minus/parens number/currency, ``half_up`` minus percent, and
    numeric date masks. ``/C`` is emitted only when the caller passes
    ``has_ledger_only_dependents=False`` (meaning the field is in
    ``external_calc_action_fields`` for the whole form) AND the field-local
    predicate ``_external_calc_script`` accepts it. Omitting the suppression input
    (``None``) or passing anything other than ``False`` fails closed with no ``/C``.
    """
    actions = _format_actions(kind, fmt)
    if has_ledger_only_dependents is False:
        script = _external_sum_script(calculation, fmt, allow_override, overridden)
        if script is not None:
            actions["C"] = script
    return actions


def _external_calc_within_bound(
    af_fn: str,
    refs: list[str],
    decimals: int,
    by_name: dict[str, dict[str, Any]],
    formats: dict[str, dict[str, Any]],
) -> tuple[bool, str | None]:
    """Check binary64 precision bounds against the values LedgerPDF is about to save. A blank is zero."""
    parsed_vals: list[Decimal] = []
    for ref in refs:
        raw = by_name[ref].get("value", "")
        if raw is None or isinstance(raw, bool):
            raw = ""
        if not isinstance(raw, str):
            return False, f"Referenced field '{ref}' does not hold a text value."
        try:
            parsed = parse_numeric(
                raw, field=ref, currency_symbol=formats[ref].get("currency_symbol", "$"), allow_extra_frac=True,
            )
        except FormCalcError:
            return False, f"Referenced field '{ref}' holds a non-numeric value."
        parsed_vals.append(Decimal("0") if parsed is None else parsed)

    return _external_values_within_bound(af_fn, parsed_vals, decimals)


def _external_values_within_bound(af_fn: str, vals: list[Decimal], decimals: int) -> tuple[bool, str | None]:
    # The bounds are applied to the actual numbers that feed the calculation.
    mags = [v.copy_abs() for v in vals]
    with localcontext() as ctx:
        ctx.prec = _EXACT_PRODUCT_PRECISION if af_fn == "PRD" else _EXACT_SUM_PRECISION
        ctx.traps[Inexact] = True
        if af_fn == "PRD":
            bound = Decimal("1")
            for mag in mags:
                bound *= max(Decimal("1"), mag)
            label = "Product"
        elif af_fn in ("MIN", "MAX"):
            bound = max(mags)
            label = af_fn
        else:
            bound = sum(mags, Decimal("0")) * len(vals)
            label = "Sum"
        if bound.scaleb(decimals) > EXTERNAL_SUM_SCALED_LIMIT:
            return False, f"{label} magnitude exceeds Acrobat safe binary64 range."
    return True, None


def _evaluate_acrobat_exact(name: str, spec: dict[str, Any], fmt: dict[str, Any],
                           vals: dict[str, Decimal | None]) -> Decimal:
    info = _external_calc_script(spec, fmt, False, False)
    if info is None:
        _refuse("FORM_CALC_INVALID_SPEC", f"Field '{name}' has no supported Acrobat precision calculation.")
    af_fn, _, refs = info
    operands = [value if value is not None else Decimal("0") for value in (vals[ref] for ref in refs)]
    try:
        ok, reason = _external_values_within_bound(af_fn, operands, fmt["decimals"])
        if not ok:
            _refuse("FORM_CALC_OVERFLOW", f"Field '{name}': {reason}")
        with localcontext() as ctx:
            ctx.prec = _EXACT_PRODUCT_PRECISION if af_fn == "PRD" else _EXACT_SUM_PRECISION
            ctx.traps[Inexact] = True
            if af_fn == "PRD":
                result = Decimal("1")
                for value in operands:
                    result *= value
                    _check_magnitude(result, name)
            elif af_fn == "MIN":
                result = min(operands)
            elif af_fn == "MAX":
                result = max(operands)
            else:
                result = sum(operands, Decimal("0"))
    except Inexact:
        _refuse("FORM_CALC_OVERFLOW", f"Field '{name}' exceeds the supported exact calculation precision.")
    return _check_magnitude(result, name)


def _external_sum_within_bound(
    name: str,
    spec: dict[str, Any],
    decimals: int,
    by_name: dict[str, dict[str, Any]],
    formats: dict[str, dict[str, Any]],
) -> bool:
    """Backward-compatible wrapper for the SUM binary64 bound check."""
    ok, _ = _external_calc_within_bound("SUM", spec["fields"], decimals, by_name, formats)
    return ok


def _external_field_reason(
    name: str,
    f: dict[str, Any],
    spec: dict[str, Any],
    fmt: dict[str, Any],
    by_name: dict[str, dict[str, Any]],
    formats: dict[str, dict[str, Any]],
    *,
    check_bound: bool,
) -> tuple[str | None, str | None]:
    """Return (af_script, None) if locally eligible for Acrobat /AA /C, else (None, reason)."""
    if f.get("kind", "text") != "text":
        return None, "Only text fields can carry Acrobat calculation actions."
    if f.get("allow_override", True) is not False:
        return None, "Manual override is allowed. Turn it off, or Acrobat would replace a typed total."
    if f.get("overridden", False) is not False:
        return None, "Field is currently overridden with a manual value."
    if spec.get("rounding", "half_up") != "half_up":
        return None, f"Rounding mode '{spec.get('rounding')}' is not supported by Acrobat standard calculations."
    if "decimals" in spec:
        return None, "Explicit calculation rounding decimals are handled by LedgerPDF only."
    if spec.get("constant") is not None:
        return None, "Constant multipliers are handled by LedgerPDF only."
    decimals = _external_number_decimals(fmt)
    if decimals is None:
        return None, "This field needs a number or currency format that rounds half up and shows negatives with a minus or parentheses."

    info = _external_calc_script(spec, fmt, f.get("allow_override", True), f.get("overridden", False))
    if info is None:
        op = spec.get("op")
        if op == "sum":
            return None, "A sum needs blank boxes set to count as zero, and 1 to 64 different fields with plain names."
        if op == "product":
            return None, "A product needs blank boxes set to count as zero, and 2 to 16 different fields with plain names."
        if op == "formula" and _extract_simple_min_max(spec.get("expression")) is not None:
            return None, "MIN and MAX need blank boxes set to count as zero, and different fields with plain names."
        return None, f"Acrobat has no standard calculation that matches '{op}', so only LedgerPDF computes it."

    af_fn, script, refs = info
    total_ref_decimals = 0
    for ref in refs:
        other = by_name.get(ref)
        if other is None or other.get("kind", "text") != "text":
            return None, f"Referenced field '{ref}' is missing or not a text field."
        ref_decimals = _external_number_decimals(formats[ref])
        if ref_decimals is None:
            return None, f"Referenced field '{ref}' lacks an Acrobat-compatible number or currency format."
        if af_fn == "PRD":
            total_ref_decimals += ref_decimals
        elif ref_decimals > decimals:
            return None, f"Referenced field '{ref}' has more decimal places ({ref_decimals}) than this total ({decimals})."
    if af_fn == "PRD" and total_ref_decimals > decimals:
        return None, (
            f"Product input decimal places ({total_ref_decimals}) exceed display decimals ({decimals}); "
            "Acrobat could round the result differently."
        )
    if check_bound:
        ok, bound_reason = _external_calc_within_bound(af_fn, refs, decimals, by_name, formats)
        if not ok:
            return None, bound_reason or "Saved values fall outside Acrobat safe calculation bounds."
    return script, None


def _analyze_external_calcs(
    fields: list[dict[str, Any]], *, check_bound: bool = True,
) -> tuple[frozenset[str], dict[str, dict[str, Any]]]:
    try:
        by_name: dict[str, dict[str, Any]] = {}
        for f in fields:
            name = f.get("name") if isinstance(f, dict) else None
            if not isinstance(name, str) or not name or name in by_name:
                return frozenset(), {}
            by_name[name] = f
        formats: dict[str, dict[str, Any]] = {}
        specs: dict[str, dict[str, Any]] = {}
        for name, f in by_name.items():
            kind = f.get("kind", "text")
            formats[name] = normalize_format_spec(f.get("format"), kind=kind, date_format=f.get("date_format"))
            spec = normalize_calc_spec(f.get("calculation"))
            if spec is not None:
                specs[name] = spec
        if _find_cycle({n: list(s["dependencies"]) for n, s in specs.items()}) is not None:
            return frozenset(), {}

        dependents: dict[str, set[str]] = {}
        for name, spec in specs.items():
            for dep in spec["dependencies"]:
                dependents.setdefault(dep, set()).add(name)

        local_scripts: dict[str, str] = {}
        reasons: dict[str, str] = {}
        eligible: set[str] = set()
        for name, spec in specs.items():
            script, reason = _external_field_reason(name, by_name[name], spec, formats[name], by_name, formats,
                                                    check_bound=check_bound)
            if script is not None:
                local_scripts[name] = script
                eligible.add(name)
            else:
                reasons[name] = reason or "Handled by LedgerPDF only."

        changed = True
        while changed:
            changed = False
            for name in sorted(eligible):
                upstream = [d for d in specs[name]["dependencies"] if d in specs]
                downstream = dependents.get(name, set())
                bad_up = next((d for d in upstream if d not in eligible), None)
                bad_down = next((d for d in downstream if d not in eligible), None)
                if bad_up is not None:
                    eligible.discard(name)
                    reasons[name] = f"Depends on LedgerPDF-only calculation '{bad_up}'; suppressed so Acrobat does not show stale totals."
                    changed = True
                elif bad_down is not None:
                    eligible.discard(name)
                    reasons[name] = f"Feeds LedgerPDF-only calculation '{bad_down}'; suppressed so Acrobat does not partially recalculate."
                    changed = True

        details: dict[str, dict[str, Any]] = {}
        for name in specs:
            is_ok = name in eligible
            details[name] = {
                "name": name,
                "acrobat_recalculates": is_ok,
                "action": local_scripts[name] if is_ok else None,
                "label": "Acrobat & LedgerPDF" if is_ok else "LedgerPDF only",
                "reason": (
                    "Acrobat recalculates this field too."
                    if is_ok
                    else reasons.get(name, "Handled by LedgerPDF only.")
                ),
            }
        return frozenset(eligible), details
    except (FormCalcError, TypeError, ValueError, KeyError, AttributeError, ArithmeticError):
        return frozenset(), {}


def external_calc_action_fields(fields: list[dict[str, Any]]) -> frozenset[str]:
    """Return the calculated field names allowed to carry ``/AA /C`` (AF-calc-12, AF-calc-13)."""
    eligible, _ = _analyze_external_calcs(fields)
    return eligible


def describe_acrobat_calc_compatibility(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return per-field Acrobat recalculation compatibility and plain-English reasons (FC-3)."""
    _, details = _analyze_external_calcs(fields)
    if not details:
        return []
    try:
        order = topological_calc_order(fields)
    except FormCalcError:
        order = list(details.keys())
    return [details[name] for name in order if name in details]


def acrobat_action_dependencies(script: str) -> set[str]:
    """Read operand names from the same strictly allowlisted grammar used for `/AA /C`."""
    if not is_allowlisted_action_script("C", script):
        return set()
    match = _RE_AF_SIMPLE.fullmatch(script.strip())
    assert match is not None
    return set(re.findall(r'"([^"]+)"', match[2]))


def acrobat_raw_chain_fields(fields: list[dict[str, Any]], saved_actions: dict[str, str],
                             calculation_order: list[str], *,
                             matching_formats: set[str] | None = None) -> frozenset[str]:
    """Names whose saved precision can flow through a complete Acrobat calculation chain.

    Match the effective saved actions and `/CO` against the declarative graph. Check numeric
    bounds later on the operands as each calculation runs, after any stale totals are replaced.
    An imported overridable field may carry an action when no override is active.
    For typed precision, also require matching saved number format actions throughout the chain.
    """
    active = [{**f, "allow_override": False, "overridden": False} if f["name"] in saved_actions else f
              for f in fields]
    eligible, details = _analyze_external_calcs(active, check_bound=False)
    if not eligible:
        return frozenset()
    specs = {f["name"]: normalize_calc_spec(f["calculation"]) for f in fields if f.get("calculation") is not None}
    positions: dict[str, int] = {}
    duplicate: set[str] = set()
    for index, name in enumerate(calculation_order):
        if name in positions:
            duplicate.add(name)
        positions[name] = index

    dependents: dict[str, set[str]] = {}
    for name, spec in specs.items():
        for dep in spec["dependencies"]:
            dependents.setdefault(dep, set()).add(name)
    for name, script in saved_actions.items():
        for dep in acrobat_action_dependencies(script):
            dependents.setdefault(dep, set()).add(name)
    trusted = {
        name for name in eligible
        if saved_actions.get(name) == details[name]["action"]
        and name in positions and name not in duplicate
        and (matching_formats is None or {name, *specs[name]["dependencies"]} <= matching_formats)
        and all(positions.get(dep, len(calculation_order)) < positions[name]
                for dep in specs[name]["dependencies"] if dep in specs)
    }
    changed = True
    while changed:
        changed = False
        for name in sorted(trusted):
            upstream = [d for d in specs[name]["dependencies"] if d in specs]
            if any(d not in trusted for d in upstream) or not dependents.get(name, set()) <= trusted:
                trusted.discard(name)
                changed = True
    inputs = {dep for name in trusted for dep in specs[name]["dependencies"] if dep not in specs}
    inputs = {dep for dep in inputs if dependents[dep] <= trusted}
    return frozenset(trusted | inputs)


def is_allowlisted_action_script(key: str, script: str) -> bool:
    """Strictly validate one /AA action entry against the anchored allowlist."""
    if not isinstance(script, str) or len(script) > 2048:
        return False
    s = script.strip()
    if key == "C":
        return bool(_RE_AF_SIMPLE.fullmatch(s))
    if key == "F":
        return bool(_RE_AF_NUMBER_FMT.fullmatch(s) or _RE_AF_PERCENT_FMT.fullmatch(s) or _RE_AF_DATE_FMT.fullmatch(s))
    if key == "K":
        return bool(_RE_AF_NUMBER_KEY.fullmatch(s) or _RE_AF_PERCENT_KEY.fullmatch(s) or _RE_AF_DATE_KEY.fullmatch(s))
    return False


def is_allowlisted_aa_dict(aa_obj) -> bool:
    """Return True iff aa_obj is a non-empty pikepdf Dictionary containing ONLY allowlisted JS actions."""
    try:
        items = list(aa_obj.items())
    except (AttributeError, TypeError):
        return False
    if not items:
        return False  # Reject empty /AA {} so arbitrary stripped /AA markers remain refused.
    for raw_k, action in items:
        k = str(raw_k).lstrip("/")
        if k not in ("C", "F", "K"):
            return False
        try:
            if str(action.get("/S", "")) != "/JavaScript":
                return False
            # Reject any extra keys in the action dictionary besides /Type, /S, /JS.
            for ak in action.keys():
                if str(ak) not in ("/Type", "/S", "/JS"):
                    return False
            js_obj = action.get("/JS")
            if js_obj is None:
                return False
            js_text = str(js_obj)
        except Exception:
            return False
        if not is_allowlisted_action_script(k, js_text):
            return False
    return True


def serialize_ledger_calc_metadata(meta: dict[str, Any]) -> str:
    """Encode declarative LedgerPDF calculation/field metadata stably for /AcroForm /LedgerCalc."""
    payload = {"version": LEDGER_CALC_VERSION, **meta}
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def parse_ledger_calc_metadata(raw: object) -> dict[str, Any] | None:
    """Parse /AcroForm /LedgerCalc JSON safely; returns None if absent, oversized, or malformed."""
    if raw is None:
        return None
    text = raw if isinstance(raw, str) else str(raw)
    if len(text) > MAX_ASSEMBLED_LEDGER_META_BYTES:
        return None
    byte_count = len(text.encode("utf-8", errors="replace"))
    if byte_count > MAX_ASSEMBLED_LEDGER_META_BYTES:
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError, MemoryError):
        return None
    if not isinstance(data, dict) or data.get("version") != LEDGER_CALC_VERSION:
        return None
    if byte_count > MAX_LEDGER_META_BYTES:
        # Merged records use the same JSON format. Accept larger records in the
        # canonical form written by LedgerPDF, with a dictionary for each field.
        fields = data.get("fields")
        if not isinstance(fields, dict) or not fields or not all(isinstance(field, dict) for field in fields.values()):
            return None
        try:
            canonical = serialize_ledger_calc_metadata(data)
        except (RecursionError, MemoryError):
            return None
        if canonical != text:
            return None
    return data
