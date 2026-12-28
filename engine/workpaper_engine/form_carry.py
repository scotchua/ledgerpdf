"""Carry calculation settings for fields on pages copied into a new PDF."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import re

from pikepdf import Array, Dictionary, Name, Page, Pdf, String

from .form_calc import (
    FormCalcError,
    acrobat_action_dependencies,
    is_allowlisted_aa_dict,
    is_allowlisted_action_script,
    normalize_calc_spec,
    parse_ledger_calc_metadata,
    remap_calc_spec,
    serialize_ledger_calc_metadata,
)


def _field_path(node: Dictionary) -> list[Dictionary]:
    path = []
    while isinstance(node, Dictionary) and len(path) < 32:
        path.append(node)
        node = node.get("/Parent")
    if isinstance(node, Dictionary):
        return []
    return [item for item in reversed(path) if isinstance(item.get("/T"), String)]


def _qualified_name(path: list[Dictionary]) -> str:
    return ".".join(str(item.T) for item in path)


def _widgets(page: Page) -> dict[int, Dictionary]:
    annots = page.obj.get("/Annots")
    if not isinstance(annots, Array):
        return {}
    return {i: item for i, item in enumerate(annots)
            if isinstance(item, Dictionary) and item.get("/Subtype") == Name.Widget}


def _calc_script(field: Dictionary) -> str | None:
    aa = field.get("/AA")
    action = aa.get("/C") if isinstance(aa, Dictionary) else None
    if isinstance(action, Dictionary) and is_allowlisted_aa_dict(Dictionary(C=action)):
        return str(action.JS)
    return None


@dataclass(frozen=True)
class _SourceField:
    name: str
    flags: int
    script: str | None
    kids: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class _SourceWidget:
    objgen: tuple[int, int]
    separate: bool
    path: list[_SourceField]


class FormSource:
    """Capture a source's field identities while its catalog and page slots are intact."""

    def __init__(self, pdf: Pdf, label: str):
        self.label = label
        self.metadata = None
        self.order = []
        self.widgets = {}
        acro = pdf.Root.get("/AcroForm")
        if not isinstance(acro, Dictionary):
            return
        self.metadata = parse_ledger_calc_metadata(acro.get("/LedgerCalc"))
        order = acro.get("/CO")
        if isinstance(order, Array):
            self.order = [_qualified_name(_field_path(item)) for item in order
                          if isinstance(item, Dictionary)]
        widgets = {}
        has_scripts = False
        for index, page in enumerate(pdf.pages):
            for slot, widget in _widgets(page).items():
                path = _field_path(widget)
                if path:
                    fields = []
                    flags = 0
                    for node in path:
                        value = node.get("/Ff", flags)
                        flags = value if type(value) is int else flags
                        kids = node.get("/Kids")
                        child_ids = tuple(kid.objgen for kid in kids if isinstance(kid, Dictionary)) \
                            if isinstance(kids, Array) else ()
                        fields.append(_SourceField(str(node.T), flags, _calc_script(node), child_ids))
                    widgets.setdefault(index, {})[slot] = _SourceWidget(widget.objgen, "/T" not in widget, fields)
                    has_scripts |= fields[-1].script is not None
        if self.metadata is not None or self.order or has_scripts:
            self.widgets = widgets


@dataclass
class _Field:
    source: _SourceField
    destination: Dictionary
    parent_name: str
    children: dict[str, Dictionary] = field(default_factory=dict)
    widgets: dict[tuple[int, int], Dictionary] = field(default_factory=dict)


def _rename_script(script: str, names: dict[str, str]) -> str:
    head, separator, operands = script.partition("new Array(")
    operands = re.sub(r'"([^"]*)"', lambda match: '"' + names.get(match[1], match[1]) + '"',
                      operands)
    return head + separator + operands


def _carry_group(
    source: FormSource,
    fields: dict[str, _Field],
    warnings: list[str],
) -> tuple[dict, list[Dictionary]]:
    names = {}
    for original, item in fields.items():
        prefix = names.get(item.parent_name)
        names[original] = f"{prefix}.{item.destination.T}" if prefix else str(item.destination.T)

    settings = (source.metadata or {}).get("fields", {})
    settings = settings if isinstance(settings, dict) else {}
    scripts = {}
    saved_scripts = {}
    calculations = {}
    dependencies: dict[str, set[str]] = defaultdict(set)
    pending = []
    for original, item in fields.items():
        meta = settings.get(original)
        saved_script = meta.get("saved_c_action") if isinstance(meta, dict) else None
        for script, store in ((item.source.script, scripts), (saved_script, saved_scripts)):
            if not is_allowlisted_action_script("C", script):
                continue
            dependencies[original].update(acrobat_action_dependencies(script))
            rewritten = _rename_script(script, names)
            if is_allowlisted_action_script("C", rewritten):
                store[original] = rewritten
            else:
                pending.append(original)
                warnings.append(
                    f"{source.label}: calculation for {original} was locked at its saved value. "
                    "The renamed inputs could not be used in its Acrobat calculation."
                )
        if isinstance(meta, dict) and meta.get("calculation") is not None:
            try:
                spec = normalize_calc_spec(meta["calculation"])
            except (FormCalcError, TypeError, ValueError):
                warnings.append(f"{source.label}: calculation for {original} could not be copied.")
            else:
                calculations[original] = spec
                dependencies[original].update(spec["dependencies"])

    # Lock the saved result and its surviving inputs when the full dependency
    # graph cannot be copied. Other fields, including independent totals, stay live.
    remapped = {}
    for original, inputs in dependencies.items():
        missing = inputs - names.keys()
        if missing:
            pending.append(original)
            warnings.append(
                f"{source.label}: calculation for {original} was locked at its saved value. "
                f"Missing fields: {', '.join(sorted(missing))}."
            )
        elif original in calculations:
            try:
                remapped[original] = remap_calc_spec(calculations[original], names)
            except FormCalcError:
                pending.append(original)
                warnings.append(
                    f"{source.label}: calculation for {original} was locked at its saved value. "
                    "Its operands could not be represented after renaming."
                )
    locked = set()
    while pending:
        original = pending.pop()
        if original in locked:
            continue
        locked.add(original)
        pending.extend(dependencies[original] & names.keys())

    carried = {}
    for original, item in fields.items():
        target = item.destination
        meta = settings.get(original)
        if isinstance(meta, dict):
            meta = dict(meta)
            if original in remapped and original not in locked:
                meta["calculation"] = remapped[original]
                if original in saved_scripts:
                    meta["saved_c_action"] = saved_scripts[original]
            else:
                for key in ("calculation", "allow_override", "overridden", "saved_c_action"):
                    meta.pop(key, None)
            carried[names[original]] = meta
        if original in locked:
            target[Name.Ff] = item.source.flags | 1
        aa = target.get("/AA")
        if isinstance(aa, Dictionary) and "/C" in aa:
            if original in locked:
                replacement = Dictionary(aa)
                del replacement["/C"]
                if replacement:
                    target[Name.AA] = replacement
                else:
                    del target["/AA"]
            elif original in scripts:
                action = Dictionary(aa.C)
                action[Name.JS] = String(scripts[original])
                replacement = Dictionary(aa)
                replacement[Name.C] = action
                target[Name.AA] = replacement

    order = []
    for name in source.order:
        if name not in fields or name in locked:
            continue
        target = fields[name].destination
        aa = target.get("/AA")
        if name in scripts or not isinstance(aa, Dictionary) or "/C" not in aa:
            order.append(target)
    return carried, order


def carry_form_settings(
    pdf: Pdf, pages: list[tuple[FormSource, int, Page]], warnings: list[str],
) -> None:
    """Merge AcroForm settings by source and occurrence of each copied page."""
    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary) or not isinstance(acro.get("/Fields"), Array):
        return
    groups: dict[tuple[FormSource, int], dict[str, _Field]] = {}
    occurrences: dict[tuple[FormSource, int], int] = defaultdict(int)
    replaced_roots = set()
    reserved_names = {str(root.T).casefold() for root in acro.Fields
                      if isinstance(root, Dictionary) and "/T" in root}

    for source, index, page in pages:
        original_widgets = source.widgets.get(index)
        if not original_widgets:
            continue
        occurrence = occurrences[source, index]
        occurrences[source, index] += 1
        fields = groups.setdefault((source, occurrence), {})
        for slot, widget in _widgets(page).items():
            if slot not in original_widgets:
                continue
            old_widget = original_widgets[slot]
            old_path = old_widget.path
            new_path = _field_path(widget)
            if len(old_path) != len(new_path):
                continue
            parent_name = ""
            for old, new in zip(old_path, new_path, strict=True):
                original = f"{parent_name}.{old.name}" if parent_name else old.name
                if original not in fields:
                    fields[original] = _Field(old, new, parent_name)
                    # qpdf's collision suffix uses '+', outside the Acrobat action allowlist.
                    suffix = str(new.T).removeprefix(old.name)
                    if not parent_name and re.fullmatch(r"\+\d+", suffix):
                        number = int(suffix[1:])
                        while True:
                            tail = f"__copy{number}"
                            renamed = old.name[:120 - len(tail)] + tail
                            if renamed.casefold() not in reserved_names:
                                break
                            number += 1
                        reserved_names.add(renamed.casefold())
                        new[Name.T] = String(renamed)
                canonical = fields[original].destination
                if parent_name:
                    fields[parent_name].children[original] = canonical
                    canonical[Name.Parent] = fields[parent_name].destination
                elif canonical.objgen != new.objgen:
                    replaced_roots.add(new.objgen)
                parent_name = original
            if old_widget.separate:
                fields[parent_name].widgets[old_widget.objgen] = widget
                widget[Name.Parent] = fields[parent_name].destination
            widget[Name.P] = page.obj

    if replaced_roots:
        acro[Name.Fields] = Array(root for root in acro.Fields
                                  if not isinstance(root, Dictionary) or root.objgen not in replaced_roots)

    metadata = {}
    order = []
    tab_mode = None
    seen_sources = set()
    for (source, _), fields in groups.items():
        for item in fields.values():
            if item.children:
                item.destination[Name.Kids] = Array(item.children.values())
            elif item.widgets:
                item.destination[Name.Kids] = Array(
                    item.widgets[objgen] for objgen in item.source.kids if objgen in item.widgets
                )
        group_meta, group_order = _carry_group(source, fields, warnings)
        metadata.update(group_meta)
        order.extend(group_order)
        if source.metadata is not None and source not in seen_sources:
            seen_sources.add(source)
            mode = source.metadata.get("tab_order_mode")
            if tab_mode is None:
                tab_mode = mode
            elif mode is not None and mode != tab_mode:
                warnings.append(
                    f"{source.label}: saved page tab order was carried. "
                    f"The combined form uses {tab_mode!r} as its document tab order mode."
                )

    if order:
        acro[Name.CO] = Array(order)
    if seen_sources:
        payload = {"fields": metadata}
        if tab_mode is not None:
            payload["tab_order_mode"] = tab_mode
        acro[Name.LedgerCalc] = String(serialize_ledger_calc_metadata(payload))
