"""Show a stored number the way its Excel cell format shows it.

Covers what a workpaper uses: General, fixed and optional decimals, grouping,
percent, currency, thousands scaling, and separate sections for negatives and
zeros, including the accounting formats. Fractions, scientific notation, digit
masks and conditions are not covered. Those show the whole stored value, because
a long figure can still be checked and a wrongly rounded one cannot. The one
difference from Excel is an amount in cents with no format, which is grouped.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Context, Decimal
from unicodedata import category

_CURRENCY = re.compile(r"\[\$([^\]-]*)(?:-[^\]]*)?\]")
_COLOR = re.compile(r"\[(?:black|blue|cyan|green|magenta|red|white|yellow|color ?\d+)\]", re.I)
_CONDITION = re.compile(r"\[\s*[<>=]")
_DIGITS = "0#?.,"
# Characters Excel shows as typed, without quotes.
_LITERAL = "$-+/():!^&'~{}<>= €£¥"


def _stored(value: int | float) -> Decimal:
    """The number at Excel's own 15 digits, which drops binary float noise."""
    if isinstance(value, int):
        return Decimal(value)
    return Context(prec=15).create_decimal(repr(value))


def plain_number(value: int | float) -> str:
    """The whole stored value, with no grouping, scaling or rounding."""
    number = _stored(value)
    if not number.is_finite():
        return str(value)
    text = format(number, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


def _sections(fmt: str) -> list[str]:
    out, start, i, quoted = [], 0, 0, False
    while i < len(fmt):
        ch = fmt[i]
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in "\\_*":
            i += 1
        elif not quoted and ch == ";":
            out.append(fmt[start:i])
            start = i + 1
        i += 1
    return [*out, fmt[start:]]


def _tokens(section: str) -> list[tuple[str, str]] | None:
    """Display pieces and digit patterns, or None if the format is unsupported."""
    section = _COLOR.sub("", section)
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(section):
        ch = section[i]
        if ch == '"':
            end = section.find('"', i + 1)
            if end < 0:
                return None
            out.append(("text", section[i + 1:end]))
            i = end + 1
        elif ch == "\\":
            out.append(("text", section[i + 1:i + 2]))
            i += 2
        elif ch == "[":
            currency = _CURRENCY.match(section, i)
            if currency is None:
                return None
            out.append(("currency", currency[1]))
            i = currency.end()
        elif ch in "_*":  # a space as wide as the next character, or a fill
            i += 2
        elif section[i:i + 7].lower() == "general":
            out.append(("general", ""))
            i += 7
        elif ch in _DIGITS:
            end = i
            while end < len(section) and section[end] in _DIGITS:
                end += 1
            out.append(("digits", section[i:end]))
            i = end
        elif ch == "%":
            out.append(("percent", "%"))
            i += 1
        elif ch in _LITERAL:
            out.append(("text", ch))
            i += 1
        else:
            return None
    return out


def _digits(number: Decimal, pattern: str) -> str | None:
    whole, _, decimals = pattern.partition(".")
    if "." in decimals or "," in decimals:
        return None
    scaled = len(whole) - len(whole.rstrip(","))
    whole = whole.rstrip(",")
    number = number.scaleb(-3 * scaled)
    rounded = number.quantize(Decimal(1).scaleb(-len(decimals)), rounding=ROUND_HALF_UP,
                              context=Context(prec=400))
    left, _, right = format(rounded, "f").partition(".")
    left = left.lstrip("0").rjust(whole.count("0"), "0")
    if "," in whole:
        left = re.sub(r"(?<=\d)(?=(?:\d{3})+$)", ",", left)
    keep = decimals.rfind("0") + 1
    right = right[:keep] + right[keep:].rstrip("0")
    return f"{left}.{right}" if right else left


def words(tokens: list[tuple[str, str]] | None) -> str:
    return "".join(ch for kind, piece in tokens or [] if kind == "text" for ch in piece if ch.isalpha())


def format_number(value: int | float, number_format: str | None) -> str:
    """`value` as its cell shows it, or the whole stored value."""
    whole = plain_number(value)
    number = _stored(value)
    fmt = (number_format or "General").strip()
    if not number.is_finite():
        return whole
    if fmt in ("General", "@"):
        # An amount in cents reads as money (5310.4 as 5,310.40). No digit is lost.
        # Anything finer is shown whole, and a whole number may be an account number.
        if number.as_tuple().exponent < 0 and "." in whole and len(whole.partition(".")[2]) <= 2:
            return f"{number:,.2f}"
        return whole
    sections = _sections(fmt)
    # With a condition anywhere, the sign no longer decides which section is used.
    if len(sections) > 4 or any(_CONDITION.search(section) for section in sections):
        return whole
    # The first section draws a sign itself; the others are given the size only.
    index = 0
    if number < 0 and len(sections) > 1:
        index = 1
    elif number == 0 and len(sections) > 2:
        index = 2
    section = sections[index]
    if not section.strip():
        return "" if number == 0 else whole
    tokens = _tokens(section)
    if tokens is None or sum(kind in ("digits", "general") for kind, _ in tokens) > 1:
        return whole
    if number != 0 and not any(kind in ("digits", "general") for kind, _ in tokens):
        return whole  # the format hides the number behind words

    size = abs(number).scaleb(2 * sum(kind == "percent" for kind, _ in tokens), Context(prec=400))
    shown = ""
    start = end = number_at = 0
    signs = []
    for at, (kind, piece) in enumerate(tokens):
        if kind == "digits":
            text = _digits(size, piece)
            if text is None:
                return whole
        elif kind == "general":
            text = plain_number(abs(value))
        else:
            text = piece
        if kind in ("digits", "general"):
            start, end = len(shown), len(shown) + len(text)
            number_at = at
        elif kind == "text" and piece in ("-", "−"):
            signs.append(len(shown))
        shown += text
    if number < 0:
        # Some formats mark a negative only by color, which this page does not draw.
        # A different word on each side, such as DR and CR, marks it as well.
        opened = []
        wrapped = False
        for pos, ch in enumerate(shown):
            if ch == "(":
                opened.append(pos)
            elif ch == ")" and opened:
                wrapped |= opened.pop() < start and pos >= end
        # A standalone sign can be next to a currency or a literal label.
        minus = any(not (shown[pos - 1:pos].isalpha() and shown[pos + 1:pos + 2].isalpha()) for pos in signs)
        if not minus:
            # A quoted sign can share a piece with its currency or label.
            prefix, suffix = (
                "".join(ch for kind, piece in affix if kind != "currency" for ch in piece if category(ch) != "Sc")
                for affix in (tokens[:number_at], tokens[number_at + 1:])
            )
            minus = re.search(r"^\s*[-−]|[-−]\s*$", prefix) or re.match(r"[\s%]*[-−](?!\w)", suffix)
            # A sign alone in parentheses, "(-)", is explicit too.
            minus = minus or any(re.search(r"\(\s*[-−]\s*\)", side) for side in (prefix, suffix))
        own, other = words(tokens), words(_tokens(sections[0]))
        marked = index == 1 and (minus or wrapped or bool(own and other and own != other))
        if not marked:
            return f"-{shown.strip()}"
    return shown.strip()
