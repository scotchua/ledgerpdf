"""Native bookmark destinations: read them safely at import, rebuild at export.

An outline entry is imported as a page plus an optional *view* (how the viewer
frames that page). Only internal go-to destinations are represented. Anything
else (web links, launch/script/remote actions, chained actions) is never read
into the model, so it cannot be written to a binder.

A view is `{"mode": "XYZ", "args": [left, top, zoom]}` where a null operand
means "leave that axis unchanged". The page reference is deliberately not part
of the view: it is remapped to the output page at export.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal

import pikepdf
from pikepdf import Array, Dictionary, Name, String

# Operand count after the page reference, per PDF 32000-1 table 151.
VIEW_ARGS = {"Fit": 0, "FitB": 0, "FitH": 1, "FitV": 1, "FitBH": 1, "FitBV": 1,
             "XYZ": 3, "FitR": 4}
_MAX_ABS = 1e9
_NAME_TREE_LIMIT = 20000
_NAME_TREE_DEPTH = 32


def _finite(value) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number) or abs(number) > _MAX_ABS:
        return None
    if isinstance(value, int):
        return int(value)
    if isinstance(value, Decimal):
        # The model and wire carry binary floats. A decimal operand is
        # supported only when its shortest float spelling is the same value;
        # otherwise it is unrepresentable and the view is reported, not rounded.
        try:
            if Decimal(repr(number)) != value:
                return None
        except ArithmeticError:
            return None
    return number


def checked_view(mode, args) -> tuple[str, list[int | float | None]] | None:
    """Return a normalized (mode, operands) pair, or None when it is unsafe."""
    if not isinstance(mode, str) or mode not in VIEW_ARGS:
        return None
    if not isinstance(args, (list, tuple)) or len(args) != VIEW_ARGS[mode]:
        return None
    numbers: list[int | float | None] = []
    for arg in args:
        if arg is None:
            numbers.append(None)
            continue
        number = _finite(arg)
        if number is None:
            return None
        numbers.append(number)
    if mode == "FitR" and (any(n is None for n in numbers) or
                           numbers[0] >= numbers[2] or numbers[1] >= numbers[3]):
        return None
    if mode == "XYZ" and numbers[2] is not None and numbers[2] < 0:
        return None
    return mode, numbers


def view_from_wire(view) -> tuple[str, list[int | float | None]] | None:
    if not isinstance(view, dict):
        return None
    return checked_view(view.get("mode"), view.get("args"))


_NUMBER_TOKEN = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def _operand_token(number: int | float | None) -> str:
    """A validated fixed-point PDF numeric token, or the literal null."""
    if number is None:
        return "null"
    if isinstance(number, int) or float(number).is_integer():
        text = str(int(number))
    else:
        # Exact shortest decimal of the value; no quantizing, no exponent form.
        text = format(Decimal(repr(float(number))), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
    if not _NUMBER_TOKEN.fullmatch(text):
        raise ValueError("unsupported destination operand")
    return text


def build_dest(page_obj: pikepdf.Object, mode: str, args: list) -> Array:
    """Explicit destination array for a page object in the output document.

    pikepdf turns a tiny nonzero Decimal into zero when it is placed in a
    Python-built Array, so the array is parsed from one bounded PDF array
    made only of the verified mode, nulls and fixed-point numeric tokens.
    The page slot holds a placeholder until the real page object is assigned.
    """
    checked = checked_view(mode, args)
    if checked is None:
        raise ValueError("unsafe destination view")
    mode, numbers = checked
    tokens = " ".join(["0", "/" + mode, *(_operand_token(n) for n in numbers)])
    dest = pikepdf.Object.parse(f"[{tokens}]".encode("ascii"))
    dest[0] = page_obj
    return dest


@dataclass(frozen=True)
class Resolved:
    page: int | None
    view: dict | None
    # None when page and view were both preserved. Otherwise: missing,
    # unresolved, action or view (page kept, exact view dropped).
    problem: str | None = None


def _name_tree_get(node, key: bytes):
    """Value for the raw PDF string key, or None when absent or ambiguous."""
    stack = [(node, 0)]
    seen: set = set()
    visited = 0
    found = []
    while stack:
        current, depth = stack.pop()
        if not isinstance(current, Dictionary):
            continue
        if depth > _NAME_TREE_DEPTH:
            return None
        if current.is_indirect:
            if current.objgen in seen:
                continue
            seen.add(current.objgen)
        visited += 1
        if visited > _NAME_TREE_LIMIT:
            return None
        names = current.get("/Names")
        if isinstance(names, Array):
            for i in range(0, len(names) - 1, 2):
                label = names[i]
                if isinstance(label, String):
                    try:
                        matched = bytes(label) == key
                    except (TypeError, ValueError, pikepdf.PdfError):
                        continue
                    if matched:
                        found.append(names[i + 1])
                        if len(found) > 1:
                            return None
        kids = current.get("/Kids")
        if isinstance(kids, Array):
            stack.extend((kid, depth + 1) for kid in kids)
    return found[0] if found else None


def lookup_named(pdf: pikepdf.Pdf, name):
    """Find a named destination's explicit array in this document, or None."""
    try:
        root = pdf.Root
        # A Name belongs to the legacy /Dests dictionary (by its actual PDF
        # name) and a String to the name tree (by its raw bytes). No
        # cross-catalog guessing.
        if isinstance(name, Name):
            legacy = root.get("/Dests")
            found = legacy.get(str(name)) if isinstance(legacy, Dictionary) else None
        elif isinstance(name, String):
            names = root.get("/Names")
            tree = names.get("/Dests") if isinstance(names, Dictionary) else None
            found = _name_tree_get(tree, bytes(name)) if isinstance(tree, Dictionary) else None
        else:
            return None
        if isinstance(found, Dictionary):
            found = found.get("/D")
        return found if isinstance(found, Array) else None
    except (pikepdf.PdfError, UnicodeDecodeError, ValueError, TypeError):
        return None


def resolve_destination(pdf: pikepdf.Pdf, value, page_map: dict) -> Resolved:
    """Resolve an outline /Dest value (explicit array or named) to page + view."""
    if value is None:
        return Resolved(None, None, "missing")
    if isinstance(value, (Name, String)):
        value = lookup_named(pdf, value)
        if value is None:
            return Resolved(None, None, "unresolved")
    if not isinstance(value, Array) or len(value) < 1:
        return Resolved(None, None, "unresolved")
    first = value[0]
    if isinstance(first, int) and not isinstance(first, bool):
        # Historical behaviour: a bare index is a page number, never a view.
        if first < 0 or first >= len(page_map):
            return Resolved(None, None, "unresolved")
        return Resolved(first, None, "view")
    page = page_map.get(getattr(first, "objgen", None))
    if page is None:
        return Resolved(None, None, "unresolved")
    mode = value[1] if len(value) > 1 else None
    checked = checked_view(str(mode)[1:], list(value)[2:]) if isinstance(mode, Name) else None
    if checked is None:
        return Resolved(page, None, "view")
    return Resolved(page, {"mode": checked[0], "args": checked[1]})
