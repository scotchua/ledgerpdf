"""Native PDF logical page labels, kept separate from physical binder positions."""

from __future__ import annotations

import pikepdf
from pikepdf import Dictionary, Name, NumberTree, String


def _roman(value: int) -> str:
    parts = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
             (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
             (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
    result = []
    for number, glyph in parts:
        count, value = divmod(value, number)
        result.append(glyph * count)
    return "".join(result)


def _letters(value: int) -> str:
    # PDF page-label /A uses A..Z, AA..ZZ, AAA..ZZZ, not spreadsheet columns.
    return chr(ord("A") + (value - 1) % 26) * ((value - 1) // 26 + 1)


def _render(definition: pikepdf.Object, offset: int) -> str:
    if not isinstance(definition, pikepdf.Dictionary):
        raise ValueError("invalid PDF page label definition")
    prefix = definition.get(Name.P, "")
    if not isinstance(prefix, (str, pikepdf.String)):
        raise ValueError("invalid PDF page label prefix")
    prefix_text = str(prefix)
    if len(prefix_text) > 1024:
        raise ValueError("PDF page label exceeds 1,024 characters")
    start = definition.get(Name.St, 1)
    if not isinstance(start, int) or start < 1:
        raise ValueError("invalid PDF page label start")
    number = start + offset
    style = definition.get(Name.S)
    if style is None:
        numeric = ""
    elif style == Name.D:
        numeric = str(number)
    elif style in (Name.R, Name.r):
        if number // 1000 > 1024 - len(prefix_text):
            raise ValueError("PDF page label exceeds 1,024 characters")
        numeric = _roman(number)
        if style == Name.r:
            numeric = numeric.lower()
    elif style in (Name.A, Name.a):
        if (number - 1) // 26 + 1 > 1024 - len(prefix_text):
            raise ValueError("PDF page label exceeds 1,024 characters")
        numeric = _letters(number)
        if style == Name.a:
            numeric = numeric.lower()
    else:
        raise ValueError(f"unsupported PDF page label style: {style}")
    label = prefix_text + numeric
    if len(label) > 1024:
        raise ValueError("PDF page label exceeds 1,024 characters")
    return label


def explicit_page_labels(pdf: pikepdf.Pdf, warnings: list[str] | None = None) -> dict[int, str]:
    """Resolve valid native ranges; unusable optional metadata never hides pages."""
    if Name.PageLabels not in pdf.Root:
        return {}
    try:
        definitions = sorted(NumberTree(pdf.Root.PageLabels, auto_repair=False).items())
    except Exception:
        if warnings is not None:
            warnings.append("PDF page labels could not be read; physical binder numbers will be used.")
        return {}
    if not definitions:
        if warnings is not None:
            warnings.append("PDF page-label tree is empty; physical binder numbers will be used.")
        return {}
    labels: dict[int, str] = {}
    warned_ranges: set[int] = set()
    active_index = -1
    active = None
    next_definition = 0
    for index in range(len(pdf.pages)):
        while next_definition < len(definitions) and definitions[next_definition][0] <= index:
            active_index, active = definitions[next_definition]
            next_definition += 1
        if active is not None:
            try:
                labels[index] = _render(active, index - active_index)
            except Exception:
                if warnings is not None and active_index not in warned_ranges:
                    if len(warnings) < 8:
                        warnings.append(
                            f"Unusable PDF page-label range at source page {active_index + 1}; "
                            "affected pages will use physical binder numbers."
                        )
                    elif len(warnings) == 8:
                        warnings.append("Additional unusable PDF page-label ranges were omitted from this warning.")
                    warned_ranges.add(active_index)
    return labels


def write_page_labels(pdf: pikepdf.Pdf, labels: list[str]) -> None:
    """Write each final label exactly, including duplicates and Unicode text."""
    if len(labels) != len(pdf.pages):
        raise ValueError("page labels do not match the assembled page count")
    tree = NumberTree.new(pdf)
    pdf.Root.PageLabels = tree.obj
    for index, label in enumerate(labels):
        if not isinstance(label, str) or len(label) > 1024:
            raise ValueError("invalid PDF page label")
        tree[index] = Dictionary(P=String(label))
