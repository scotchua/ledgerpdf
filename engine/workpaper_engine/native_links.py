"""Keep native clickable PDF links working across binder page assembly.

A source PDF resolves a named destination through its own catalog (a modern
``/Names /Dests`` name tree and/or the legacy ``/Dests`` dictionary). Assembly
copies pages, not catalogs, so a copied ``/Dest (name)`` or
``/A << /S /GoTo /D (name) >>`` would point at nothing, and an explicit
destination whose page lives in another source page is not guaranteed to follow
the page to its new position either.

This module repairs those links on the assembled output pages:

* A named local link is resolved inside the PDF it came from, never against any
  other source, so two sources may both define the same name for different
  pages. A String name is looked up by its raw bytes in the ``/Names /Dests``
  tree only; a Name object is looked up in the legacy ``/Dests`` dictionary
  only. Coordinates are copied as written. The resolved source page is mapped to that page's actual output page
  and the validated fit mode and coordinates are kept.
* An explicit local destination is re-pointed from the matching source link
  annotation at its page's output position. A link that cannot be paired with
  its source annotation, or that is not recognisably valid, is left untouched.
* Anything that cannot be resolved with certainty (undefined name, duplicate
  or conflicting definitions, malformed destination, page not in the binder)
  removes the named link instead of guessing. A link is never redirected to a
  page it did not name.
* Non-local actions (URI, GoToR, Launch, JavaScript, ...) are not destinations
  of this document and are never resolved here.

Source files are only read. Only annotations on the output pages change, and
only link annotations that need a new destination are replaced (by a copy, so a
source page used twice cannot leak one occurrence's target into the other).
"""

from __future__ import annotations

import math
from decimal import Decimal

import pikepdf
from pikepdf import Array, Dictionary, Name, String
from .outline_dest import build_dest

MAX_ENTRIES = 200_000
MAX_NODES = 100_000
MAX_DEPTH = 64

# Destination modes and the number of arguments each takes (PDF 32000 12.3.2.2).
_MODES = {"/Fit": 0, "/FitB": 0, "/FitH": 1, "/FitV": 1,
          "/FitBH": 1, "/FitBV": 1, "/XYZ": 3, "/FitR": 4}


class _Unusable(Exception):
    """A destination that cannot be trusted. The message is static text only."""


def _coordinate(value, *, nullable: bool):
    if value is None:
        if nullable:
            return None
        raise _Unusable("a destination rectangle is incomplete")
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise _Unusable("a destination coordinate is not a number")
    if isinstance(value, float):
        finite = math.isfinite(value)
    elif isinstance(value, Decimal):
        finite = value.is_finite()
    else:
        finite = True
    if not finite:
        raise _Unusable("a destination coordinate is not finite")
    return value


class _Source:
    """Destination lookup for one source PDF, built only when first needed."""

    def __init__(self, pdf: pikepdf.Pdf) -> None:
        self.pdf = pdf
        self._pages: dict[tuple[int, int], int] = {}
        for index, page in enumerate(pdf.pages):
            objgen = page.obj.objgen
            if objgen == (0, 0):
                continue
            # One page object listed twice cannot identify a single page.
            self._pages[objgen] = -1 if objgen in self._pages else index
        # Name-tree keys are PDF strings and are compared as raw bytes, never
        # as decoded text (ASCII "North" and UTF-16BE BOM + "North" differ).
        self._tree: dict[bytes, list] | None = None
        self._tree_unusable = False

    def annots(self, index) -> Array | None:
        try:
            value = self.pdf.pages[index].obj.get(Name.Annots)
        except (IndexError, TypeError):
            return None
        return value if isinstance(value, Array) else None

    # ------------------------------------------------------------ name tables

    def _load_tree(self, wanted: set | None = None) -> None:
        # ``wanted`` keeps only those raw keys (every entry is still counted
        # against the bound and every node still visited).
        if self._tree is not None:
            return
        entries: dict[bytes, list] = {}
        count = 0

        def add(key: bytes, value) -> None:
            nonlocal count
            count += 1
            if count > MAX_ENTRIES:
                raise _Unusable("the destination table is too large")
            if wanted is None or key in wanted:
                entries.setdefault(key, []).append(value)

        try:
            names = self.pdf.Root.get(Name("/Names"))
            tree = names.get(Name("/Dests")) if isinstance(names, Dictionary) else None
            if tree is not None:
                self._walk_tree(tree, add)
        except _Unusable:
            self._tree_unusable = True
        self._tree = entries

    @staticmethod
    def _walk_tree(tree, add) -> None:
        # Iterative, cycle-safe and bounded. Every node is visited and /Limits
        # is never trusted, so an unsorted or badly limited tree still yields
        # all of its entries and a duplicate key cannot hide behind a binary
        # search. Exceeding a bound makes the whole tree unusable: a partial
        # walk could miss a conflicting duplicate.
        stack = [(tree, 0)]
        seen: set[tuple[int, int]] = set()
        nodes = 0
        while stack:
            node, depth = stack.pop()
            if not isinstance(node, Dictionary):
                continue
            if depth > MAX_DEPTH:
                raise _Unusable("the destination table is too deep")
            objgen = node.objgen
            if objgen != (0, 0):
                if objgen in seen:
                    continue
                seen.add(objgen)
            nodes += 1
            if nodes > MAX_NODES:
                raise _Unusable("the destination table is too large")
            leaf = node.get(Name("/Names"))
            if isinstance(leaf, Array):
                for position in range(0, len(leaf) - 1, 2):
                    key = leaf[position]
                    if isinstance(key, String):
                        add(bytes(key), leaf[position + 1])
            kids = node.get(Name("/Kids"))
            if isinstance(kids, Array):
                if len(stack) + len(kids) > MAX_NODES:
                    raise _Unusable("the destination table is too large")
                for kid in kids:
                    stack.append((kid, depth + 1))

    # -------------------------------------------------------------- parsing

    def parse(self, value, *, wrapped: bool = False) -> tuple:
        """Validated ``(source page index, mode, args)`` or ``_Unusable``."""
        if wrapped and isinstance(value, Dictionary):
            value = value.get(Name("/D"))
        if not isinstance(value, Array) or len(value) < 2:
            raise _Unusable("the destination is malformed")
        page = value[0]
        if not isinstance(page, Dictionary):
            raise _Unusable("the destination does not name a page")
        index = self._pages.get(page.objgen)
        if index is None or index < 0:
            raise _Unusable("the destination is not a page of its document")
        mode = value[1]
        if not isinstance(mode, Name) or str(mode) not in _MODES or \
                len(value) != _MODES[str(mode)] + 2:
            raise _Unusable("the destination mode is unsupported")
        mode = str(mode)
        args = tuple(_coordinate(item, nullable=mode != "/FitR") for item in list(value)[2:])
        if mode == "/FitR" and not (args[0] < args[2] and args[1] < args[3]):
            raise _Unusable("the destination rectangle is invalid")
        return index, mode, args

    def resolve(self, value) -> tuple:
        """Resolve a name within this source only.

        A Name looks only in the legacy catalog ``/Dests`` dictionary. A String
        looks only in the ``/Names /Dests`` tree, by raw key bytes.
        """
        if isinstance(value, Name):
            legacy = self.pdf.Root.get(Name("/Dests"))
            raw = [legacy.get(str(value))] if isinstance(legacy, Dictionary) \
                and str(value) in legacy else []
        else:
            self._load_tree()
            if self._tree_unusable:
                raise _Unusable("the destination table is too large")
            raw = (self._tree or {}).get(bytes(value), [])
        if not raw:
            raise _Unusable("the named destination is not defined")
        # Every definition must be valid; the first one's literal coordinates
        # are kept only when all of them agree. Otherwise nothing is chosen.
        targets = [self.parse(item, wrapped=True) for item in raw]
        if any(target != targets[0] for target in targets[1:]):
            raise _Unusable("the named destination is ambiguous")
        return targets[0]


def _reference(annot):
    """``(where, value, named)`` for a local destination, else ``None``.

    ``where`` is ``"dest"`` or ``"action"``. Nonlocal actions and values that
    are not recognisably local destinations are ignored (left as they are).
    A name competing with a second destination source is ambiguous.
    """
    if not isinstance(annot, Dictionary) or annot.get(Name.Subtype) != Name.Link:
        return None
    dest = annot.get(Name("/Dest"))
    action = annot.get(Name("/A"))
    local = isinstance(action, Dictionary) and action.get(Name("/S")) == Name.GoTo
    target = action.get(Name("/D")) if local else None
    named_dest = isinstance(dest, (Name, String))
    named_action = isinstance(target, (Name, String))
    if dest is not None and action is not None and (named_dest or named_action):
        raise _Unusable("both a destination and an action are present")
    if named_dest:
        return "dest", dest, True
    if named_action:
        return "action", target, True
    if isinstance(dest, Array):
        return "dest", dest, False
    if local and isinstance(target, Array):
        return "action", target, False
    return None


def _rect(annot):
    try:
        return tuple(float(value) for value in annot.get(Name("/Rect")))
    except (TypeError, ValueError):
        return None


def _subtype(annot):
    value = annot.get(Name.Subtype)
    return str(value) if isinstance(value, Name) else None


def _name_key(value) -> tuple:
    """Namespace-qualified lookup key: a Name and a String never share one."""
    if isinstance(value, Name):
        return "name", str(value)
    return "string", bytes(value)


class _Frozen:
    """Plain-Python link facts for one source, taken before any page copy.

    ``pikepdf.Pdf.add_pages_from`` rewrites the in-memory source catalog (name
    trees are collapsed), so nothing here may be looked up from the live source
    afterwards. Holds no pikepdf objects.
    """

    def __init__(self) -> None:
        # source page index -> per annotation (subtype, rect, explicit target)
        self.annots: dict[int, list | None] = {}
        # (namespace, key) -> ("ok", target) or ("err", message)
        self.names: dict[tuple, tuple] = {}

    def resolve(self, value) -> tuple:
        state = self.names.get(_name_key(value))
        if state is None:
            raise _Unusable("the named destination is not defined")
        if state[0] == "err":
            raise _Unusable(state[1])
        return state[1]

    def original(self, index, annots, position):
        """Explicit target of the source annotation that produced ``position``."""
        records = self.annots.get(index)
        if records is None or len(records) != len(annots):
            return None
        record = records[position]
        current = annots[position]
        if record is None or not isinstance(current, Dictionary):
            return None
        if record[0] != _subtype(current) or record[1] != _rect(current):
            return None
        return record[2]


def preserve_native_links(sources: dict, entries: list[dict]) -> dict[str, _Frozen]:
    """Record link lookup facts for the included pages of each source.

    Call before the first ``add_pages_from``. Only links on included pages are
    read, and a name table is walked only when such a page has a named link.
    """
    wanted_pages: dict[str, set[int]] = {}
    for entry in entries:
        wanted_pages.setdefault(entry["source"], set()).add(entry["index"])

    frozen: dict[str, _Frozen] = {}
    for key, indices in wanted_pages.items():
        source = _Source(sources[key])
        result = frozen[key] = _Frozen()
        named: dict[tuple, object] = {}
        for index in sorted(indices):
            annots = source.annots(index)
            if annots is None:
                result.annots[index] = None
                continue
            records: list = []
            for annot in annots:
                if not isinstance(annot, Dictionary):
                    records.append(None)
                    continue
                explicit = None
                try:
                    reference = _reference(annot)
                except _Unusable:
                    reference = None
                if reference is not None:
                    if reference[2]:
                        named.setdefault(_name_key(reference[1]), reference[1])
                    else:
                        try:
                            explicit = source.parse(reference[1])
                        except _Unusable:
                            explicit = None
                records.append((_subtype(annot), _rect(annot), explicit))
            result.annots[index] = records

        strings = {k[1] for k in named if k[0] == "string"}
        if strings:
            source._load_tree(strings)
        for name_key, value in named.items():
            try:
                result.names[name_key] = ("ok", source.resolve(value))
            except _Unusable as exc:
                result.names[name_key] = ("err", str(exc))
    return frozen


def _already(existing, new: Array) -> bool:
    if not isinstance(existing, Array) or len(existing) != len(new):
        return False
    page = existing[0]
    if not isinstance(page, Dictionary) or page.objgen != new[0].objgen:
        return False
    old_items, new_items = list(existing), list(new)
    return str(old_items[1]) == str(new_items[1]) and all(
        a == b for a, b in zip(old_items[2:], new_items[2:]))


def _retarget(out: pikepdf.Pdf, annot, where: str, dest: Array, page_obj) -> pikepdf.Object:
    new = Dictionary()
    for key in annot.keys():
        new[key] = annot[key]
    if where == "dest":
        new[Name("/Dest")] = dest
    else:
        action = Dictionary()
        old = annot[Name("/A")]
        for key in old.keys():
            action[key] = old[key]
        action[Name("/D")] = dest
        new[Name("/A")] = action
    new[Name("/P")] = page_obj
    return out.make_indirect(new)


def remap_native_links(out: pikepdf.Pdf, frozen: dict[str, _Frozen],
                       entries: list[dict]) -> list[str]:
    """Repair local link destinations on assembled output pages.

    ``frozen`` comes from :func:`preserve_native_links`, called before pages
    were copied. ``entries`` is the binder's final page list (``source`` and
    ``index`` per output page, in order). Returns human-readable warnings for
    links removed because their named target could not be trusted.
    """
    warnings: list[str] = []
    occurrences: dict[tuple, list[int]] = {}
    ordinals: list[int] = []
    for position, entry in enumerate(entries):
        seen = occurrences.setdefault((entry["source"], entry["index"]), [])
        ordinals.append(len(seen))
        seen.append(position)

    for position, entry in enumerate(entries):
        page_obj = out.pages[position].obj
        annots = page_obj.get(Name.Annots)
        if not isinstance(annots, Array) or not len(annots):
            continue
        key = entry["source"]
        source = frozen[key]

        rebuilt = []
        changed = False
        for slot, annot in enumerate(annots):
            try:
                reference = _reference(annot)
            except _Unusable as exc:
                warnings.append(f"Page {position + 1}: a link was removed ({exc}).")
                changed = True
                continue
            if reference is None:
                rebuilt.append(annot)
                continue
            where, value, named = reference
            try:
                if named:
                    target = source.resolve(value)
                else:
                    target = source.original(entry["index"], annots, slot)
                    if target is None:
                        raise _Unusable("the source link cannot be matched")
                candidates = occurrences.get((key, target[0]))
                if not candidates:
                    raise _Unusable("the target page is not in the binder")
                destination = candidates[min(ordinals[position], len(candidates) - 1)]
                try:
                    dest = build_dest(out.pages[destination].obj, target[1][1:], list(target[2]))
                except ValueError:
                    raise _Unusable("the target view is unsupported")
            except _Unusable as exc:
                if named:
                    warnings.append(f"Page {position + 1}: a named link was removed ({exc}).")
                    changed = True
                else:
                    rebuilt.append(annot)
                continue
            if not named and _already(value, dest):
                rebuilt.append(annot)
                continue
            rebuilt.append(_retarget(out, annot, where, dest, page_obj))
            changed = True

        if changed:
            if rebuilt:
                page_obj[Name.Annots] = out.make_indirect(Array(rebuilt))
            else:
                del page_obj[Name.Annots]
    return warnings
