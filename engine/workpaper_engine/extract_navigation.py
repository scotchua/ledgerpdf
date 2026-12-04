"""Read and rebuild only simple PDF navigation for a selected page copy.

The plan contains plain immutable values and output-page ordinals, never source
PDF page objects. Its manifest can be checked after save and reopen.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

import pikepdf
from pikepdf import Array, Dictionary, Name, OutlineItem, String


MAX_PAGES = 500
MAX_LINKS = 2000
MAX_BOOKMARKS = 2000
MAX_DEPTH = 32
MAX_TEXT = 1024
_STYLE_KEYS = frozenset({"/Rect", "/Border", "/BS", "/C", "/H", "/F",
                         "/QuadPoints", "/Contents", "/NM"})
_DEST_ARGS = {"/Fit": 0, "/FitB": 0, "/FitH": 1, "/FitV": 1,
              "/FitBH": 1, "/FitBV": 1, "/XYZ": 3, "/FitR": 4}


@dataclass(frozen=True)
class Destination:
    page: int  # ordinal in extracted output
    mode: str
    args: tuple[Decimal | None, ...]


@dataclass(frozen=True)
class Link:
    page: int
    kind: str  # dest, goto, uri
    destination: Destination | None
    uri: str | None
    style: tuple[tuple[str, tuple], ...]


@dataclass(frozen=True)
class Bookmark:
    title: str
    destination: Destination
    children: tuple["Bookmark", ...]
    color: tuple[Decimal, Decimal, Decimal] | None = None
    flags: int = 0
    closed: bool = False


@dataclass(frozen=True)
class NavigationPlan:
    page_indices: tuple[int, ...]
    links: tuple[Link, ...]
    bookmarks: tuple[Bookmark, ...]
    omitted_bookmarks: int
    omitted_links: int

    @property
    def manifest(self) -> tuple:
        return (self.links, self.bookmarks)


def _number(value, *, nullable: bool = False) -> Decimal | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError("Unsupported navigation coordinate.")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Nonfinite navigation coordinate.")
    return result


def _array_numbers(value, *, lengths: tuple[int, ...] | None = None) -> tuple[Decimal, ...]:
    if not isinstance(value, Array) or (lengths is not None and len(value) not in lengths):
        raise ValueError("Unsupported link geometry.")
    return tuple(_number(item) for item in value)


def _freeze_style(key: str, value) -> tuple:
    if key == "/Rect":
        numbers = _array_numbers(value, lengths=(4,))
        if numbers[0] >= numbers[2] or numbers[1] >= numbers[3]:
            raise ValueError("Invalid link rectangle.")
        return ("array", tuple(("number", item) for item in numbers))
    if key == "/QuadPoints":
        numbers = _array_numbers(value)
        if not numbers or len(numbers) % 8 or len(numbers) > 8 * 64:
            raise ValueError("Unsupported link quadrilaterals.")
        return ("array", tuple(("number", item) for item in numbers))
    if key == "/C":
        numbers = _array_numbers(value, lengths=(1, 3, 4))
        if any(not 0 <= number <= 1 for number in numbers):
            raise ValueError("Unsupported link color.")
        return ("array", tuple(("number", item) for item in numbers))
    if key == "/Border":
        if not isinstance(value, Array) or len(value) not in (3, 4):
            raise ValueError("Unsupported link border.")
        parts = [("number", _number(item)) for item in value[:3]]
        if len(value) == 4:
            dash = _array_numbers(value[3])
            if len(dash) > 32:
                raise ValueError("Unsupported link border dash.")
            parts.append(("array", tuple(("number", item) for item in dash)))
        return ("array", tuple(parts))
    if key == "/BS":
        if not isinstance(value, Dictionary) or not set(value).issubset({"/Type", "/W", "/S", "/D"}):
            raise ValueError("Unsupported link border style.")
        parts = []
        for name in sorted(value):
            item = value[Name(name)]
            if name in ("/Type", "/S"):
                if not isinstance(item, Name):
                    raise ValueError("Unsupported link border style.")
                frozen = ("name", str(item))
            elif name == "/W":
                frozen = ("number", _number(item))
            else:
                dash = _array_numbers(item)
                if len(dash) > 32:
                    raise ValueError("Unsupported link border dash.")
                frozen = ("array", tuple(("number", number) for number in dash))
            parts.append((name, frozen))
        return ("dict", tuple(parts))
    if key == "/H":
        if not isinstance(value, Name) or str(value) not in ("/N", "/I", "/O", "/P"):
            raise ValueError("Unsupported link highlight mode.")
        return ("name", str(value))
    if key == "/F":
        if type(value) is not int or not 0 <= value < (1 << 32):
            raise ValueError("Unsupported link flags.")
        return ("number", Decimal(value))
    if key in ("/Contents", "/NM"):
        if not isinstance(value, String) or len(str(value)) > MAX_TEXT:
            raise ValueError("Unsupported link text metadata.")
        return ("string", str(value))
    raise ValueError("Unsupported link property.")


def _thaw(value: tuple):
    tag, payload = value
    if tag == "number":
        return payload
    if tag == "name":
        return Name(payload)
    if tag == "string":
        return String(payload)
    if tag == "array":
        return Array([_thaw(item) for item in payload])
    if tag == "dict":
        result = Dictionary()
        for key, item in payload:
            result[Name(key)] = _thaw(item)
        return result
    raise ValueError("Invalid navigation plan.")


def _destination(value, source_pages: dict[tuple[int, int], int],
                 selected: dict[int, int], *, require_page_reference: bool = False) -> Destination | None:
    if not isinstance(value, Array) or len(value) < 2:
        raise ValueError("Named or malformed destinations are not supported.")
    first = value[0]
    if type(first) is int:
        if require_page_reference:
            raise ValueError("Section boundaries require local PDF page references.")
        source_index = first
    else:
        source_index = source_pages.get(getattr(first, "objgen", None))
    if source_index is None or not 0 <= source_index < len(source_pages):
        raise ValueError("Unresolvable navigation destination.")
    mode = value[1]
    if not isinstance(mode, Name) or str(mode) not in _DEST_ARGS or len(value) != _DEST_ARGS[str(mode)] + 2:
        raise ValueError("Unsupported navigation destination mode.")
    args = tuple(_number(item, nullable=str(mode) != "/FitR") for item in value[2:])
    if str(mode) == "/FitR" and (args[0] >= args[2] or args[1] >= args[3]):
        raise ValueError("Invalid destination rectangle.")
    if source_index not in selected:
        return None
    return Destination(selected[source_index], str(mode), args)


def _read_link(annot, page: int, source_pages: dict, selected: dict) -> Link | None:
    if not isinstance(annot, Dictionary) or annot.get(Name("/Subtype")) != Name("/Link"):
        raise ValueError("An extracted page has an unsupported annotation type.")
    keys = set(annot)
    if not keys.issubset(_STYLE_KEYS | {"/Type", "/Subtype", "/P", "/Dest", "/A"}) or \
            ("/Dest" in keys) == ("/A" in keys):
        raise ValueError("Unsupported link action or annotation property.")
    if Name("/Type") in annot and annot[Name("/Type")] != Name("/Annot"):
        raise ValueError("Unsupported annotation type.")
    style = tuple((key, _freeze_style(key, annot[Name(key)]))
                  for key in sorted(keys & _STYLE_KEYS))
    if "/Rect" not in keys:
        raise ValueError("A link has no visible rectangle.")
    if "/Dest" in keys:
        target = _destination(annot[Name("/Dest")], source_pages, selected)
        return Link(page, "dest", target, None, style) if target else None
    action = annot[Name("/A")]
    if not isinstance(action, Dictionary) or not set(action).issubset({"/Type", "/S", "/D", "/URI", "/IsMap"}) or \
            (Name("/Type") in action and action[Name("/Type")] != Name("/Action")):
        raise ValueError("Unsupported link action.")
    kind = action.get(Name("/S"))
    if kind == Name("/GoTo") and set(action).issubset({"/Type", "/S", "/D"}):
        target = _destination(action.get(Name("/D")), source_pages, selected)
        return Link(page, "goto", target, None, style) if target else None
    if kind == Name("/URI") and set(action).issubset({"/Type", "/S", "/URI", "/IsMap"}):
        if action.get(Name("/IsMap"), False) not in (False, 0):
            raise ValueError("Image-map URI links are not supported.")
        uri = action.get(Name("/URI"))
        if not isinstance(uri, String) or len(str(uri)) > 2048 or \
                any(ord(character) <= 32 or ord(character) == 127 for character in str(uri)):
            raise ValueError("Unsupported link URI.")
        parsed = urlsplit(str(uri))
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("Only ordinary http/https links are supported.")
        return Link(page, "uri", None, str(uri), style)
    raise ValueError("Unsupported link action.")


def _outline_dest(item, source_pages: dict, selected: dict, *, require_page_reference: bool = False) -> Destination | None:
    raw = item.obj
    if not isinstance(raw, Dictionary):
        raise ValueError("Malformed outline item.")
    keys = set(raw)
    if not keys.issubset({"/Title", "/Dest", "/A", "/Parent", "/Prev", "/Next",
                          "/First", "/Last", "/Count", "/C", "/F"}):
        raise ValueError("Unsupported bookmark property.")
    if ("/Dest" in keys) == ("/A" in keys):
        raise ValueError("Unsupported bookmark destination.")
    if "/Dest" in keys:
        return _destination(raw[Name("/Dest")], source_pages, selected, require_page_reference=require_page_reference)
    action = raw[Name("/A")]
    if not isinstance(action, Dictionary) or not set(action).issubset({"/Type", "/S", "/D"}) or \
            action.get(Name("/S")) != Name("/GoTo") or \
            (Name("/Type") in action and action[Name("/Type")] != Name("/Action")):
        raise ValueError("Unsupported bookmark action.")
    return _destination(action.get(Name("/D")), source_pages, selected, require_page_reference=require_page_reference)


def read_navigation(pdf: pikepdf.Pdf, page_indices: list[int] | tuple[int, ...]) -> NavigationPlan:
    """Snapshot selected navigation before page annotations are stripped."""
    try:
        indices = tuple(page_indices)
    except TypeError as exc:
        raise ValueError("Invalid extracted page selection.") from exc
    if not indices or len(indices) > MAX_PAGES or len(set(indices)) != len(indices) or \
            any(type(index) is not int or not 0 <= index < len(pdf.pages) for index in indices):
        raise ValueError("Invalid extracted page selection.")
    selected = {source: output for output, source in enumerate(indices)}
    source_pages = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
    links: list[Link] = []
    omitted_links = 0
    selected_annotation_count = 0
    for output_index, source_index in enumerate(indices):
        annots = pdf.pages[source_index].obj.get(Name("/Annots"), Array())
        if not isinstance(annots, Array):
            raise ValueError("Too many or malformed selected annotations.")
        selected_annotation_count += len(annots)
        if selected_annotation_count > MAX_LINKS:
            raise ValueError("Too many or malformed selected annotations.")
        for annot in annots:
            link = _read_link(annot, output_index, source_pages, selected)
            if link is None:
                omitted_links += 1
            else:
                links.append(link)
    omitted_bookmarks = 0
    count = 0
    seen: set[tuple[int, int]] = set()

    def walk(items, depth: int) -> tuple[Bookmark, ...]:
        nonlocal omitted_bookmarks, count
        if depth >= MAX_DEPTH:
            raise ValueError("Bookmark tree is too deep.")
        retained = []
        for item in items:
            count += 1
            if count > MAX_BOOKMARKS:
                raise ValueError("Too many bookmarks.")
            obj = item.obj
            key = getattr(obj, "objgen", None)
            if key in seen:
                raise ValueError("Bookmark cycle or duplicate.")
            seen.add(key)
            title = str(item.title)
            if not title or len(title) > MAX_TEXT:
                raise ValueError("Unsupported bookmark title.")
            dest = _outline_dest(item, source_pages, selected)
            raw = item.obj
            color = None
            if Name("/C") in raw:
                color = _array_numbers(raw[Name("/C")], lengths=(3,))
                if any(not 0 <= part <= 1 for part in color):
                    raise ValueError("Unsupported bookmark color.")
            flags = raw.get(Name("/F"), 0)
            if type(flags) is not int or not 0 <= flags <= 3:
                raise ValueError("Unsupported bookmark style flags.")
            children = walk(item.children, depth + 1)
            if dest is None:
                omitted_bookmarks += 1
                retained.extend(children)
            else:
                retained.append(Bookmark(title, dest, children, color, flags, bool(children) and item.is_closed))
        return tuple(retained)

    try:
        with pdf.open_outline(max_depth=MAX_DEPTH + 1, strict=True) as outline:
            bookmarks = walk(outline.root, 0)
    except (pikepdf.PdfError, RecursionError) as exc:
        raise ValueError("Malformed or unsupported bookmark tree.") from exc
    return NavigationPlan(indices, tuple(links), bookmarks, omitted_bookmarks, omitted_links)


def _write_dest(pdf: pikepdf.Pdf, dest: Destination) -> Array:
    if not 0 <= dest.page < len(pdf.pages) or dest.mode not in _DEST_ARGS or \
            len(dest.args) != _DEST_ARGS[dest.mode]:
        raise ValueError("Invalid navigation plan destination.")
    return Array([pdf.pages[dest.page].obj, Name(dest.mode), *dest.args])


def write_navigation(output_pdf: pikepdf.Pdf, plan: NavigationPlan) -> None:
    """Rebuild navigation using *only* output pages as destination pointers."""
    if len(output_pdf.pages) != len(plan.page_indices):
        raise ValueError("Navigation plan does not match output page count.")
    for page in output_pdf.pages:
        if page.obj.get(Name("/Annots")):
            raise ValueError("Output page annotations must be stripped before navigation reconstruction.")
    for link in plan.links:
        page = output_pdf.pages[link.page]
        annot = Dictionary(Type=Name("/Annot"), Subtype=Name("/Link"),
                           P=page.obj)
        for key, value in link.style:
            annot[Name(key)] = _thaw(value)
        if link.kind == "dest" and link.destination:
            annot[Name("/Dest")] = _write_dest(output_pdf, link.destination)
        elif link.kind == "goto" and link.destination:
            annot[Name("/A")] = Dictionary(S=Name("/GoTo"), D=_write_dest(output_pdf, link.destination))
        elif link.kind == "uri" and link.uri:
            annot[Name("/A")] = Dictionary(S=Name("/URI"), URI=String(link.uri))
        else:
            raise ValueError("Invalid navigation plan link.")
        current = page.obj.get(Name("/Annots"))
        if current is None:
            current = Array()
            page.obj[Name("/Annots")] = current
        current.append(output_pdf.make_indirect(annot))

    def items(nodes: tuple[Bookmark, ...]) -> list[OutlineItem]:
        result = []
        for node in nodes:
            item = OutlineItem(node.title, _write_dest(output_pdf, node.destination),
                               color=tuple(float(part) for part in node.color) if node.color else None,
                               flags=pikepdf.OutlineItemFlag(node.flags))
            item.is_closed = node.closed
            item.children.extend(items(node.children))
            result.append(item)
        return result

    with output_pdf.open_outline(max_depth=MAX_DEPTH + 1, strict=True) as outline:
        outline.root.clear()
        outline.root.extend(items(plan.bookmarks))


def navigation_matches(reopened_pdf: pikepdf.Pdf, plan: NavigationPlan) -> bool:
    """Independent post-save check of retained destinations, links and outline."""
    try:
        observed = read_navigation(reopened_pdf, list(range(len(reopened_pdf.pages))))
    except ValueError:
        return False
    return observed.manifest == plan.manifest and observed.omitted_links == 0 and observed.omitted_bookmarks == 0
