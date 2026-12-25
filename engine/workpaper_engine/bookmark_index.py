"""Path-free printable bookmark-index planning and recipient-PDF appendix.

Only public bookmark titles, final physical page positions, and their visible
labels are printed. The preview token binds the ordered public tree to stable
page/source identities and source digests; source paths and review state never
enter this module's preview or appendix.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata

import pikepdf
from pikepdf import Array, Dictionary, Name
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .geometry import is_page_crop
from .page_labels import write_page_labels


MAX_BINDER_PAGES = 5_000
MAX_ROWS = 500
MAX_DEPTH = 12
MAX_TITLE_SCALARS = 512
MAX_LABEL_SCALARS = 1_024
MAX_INDEX_PAGES = 64
FONT_NAME = "LedgerWorkpaperIndexVera"
FONT_SIZE = 10.0
LINE_HEIGHT = 13.5
LEFT = 48.0
RIGHT = 564.0
TITLE_RIGHT = 444.0
PAGE_COLUMN = 456.0
TOP = 710.0
BOTTOM = 56.0
POLICY = "ledgerpdf-workpaper-index-v2-letter-vera-10"


@dataclass(frozen=True)
class IndexRow:
    depth: int
    title: str
    page_number: int
    page_label: str
    index_page: int
    page_id: str
    title_lines: tuple[str, ...]
    label_lines: tuple[str, ...]
    top: float
    height: float


@dataclass(frozen=True)
class IndexPlan:
    preview_id: str
    binder_page_count: int
    index_labels: tuple[str, ...]
    outline_title: str
    rows: tuple[IndexRow, ...]
    original_labels: tuple[str, ...]

    @property
    def index_page_count(self) -> int:
        return len(self.index_labels)

    def public(self) -> dict:
        return {
            "preview_id": self.preview_id,
            "binder_page_count": self.binder_page_count,
            "index_page_count": self.index_page_count,
            "index_labels": list(self.index_labels),
            "outline_title": self.outline_title,
            "rows": [{
                "depth": row.depth, "title": row.title,
                "page_number": row.page_number, "page_label": row.page_label,
                "index_page": row.index_page,
            } for row in self.rows],
        }


@lru_cache(maxsize=1)
def _font_path() -> Path:
    return Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"


@lru_cache(maxsize=1)
def _font_sha256() -> str:
    return sha256(_font_path().read_bytes()).hexdigest()


def _font() -> TTFont:
    if FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT_NAME, str(_font_path())))
    return pdfmetrics.getFont(FONT_NAME)


def _printable(value: object, context: str, max_scalars: int,
               *, allow_empty: bool = False) -> str:
    if (not isinstance(value, str) or len(value) > max_scalars or
            (not allow_empty and not value.strip())):
        raise ValueError(f"{context} is empty or exceeds the printable length limit.")
    glyphs = _font().face.charToGlyph
    for char in value:
        category = unicodedata.category(char)
        if (category[0] == "C" or category[0] == "M" or
                category in ("Zl", "Zp") or ord(char) not in glyphs):
            raise ValueError(f"{context} has an unprintable character U+{ord(char):04X}.")
    return value


def _wrap(text: str, width: float) -> tuple[str, ...]:
    """Keep every scalar; measure each proposed line in the actual PDF font."""
    if not text:
        return ("",)
    lines: list[str] = []
    line = ""
    measured = 0.0
    for char in text:
        glyph_width = pdfmetrics.stringWidth(char, FONT_NAME, FONT_SIZE)
        if measured + glyph_width <= width:
            line += char
            measured += glyph_width
        else:
            if not line:
                raise ValueError("An index character is wider than its print column.")
            lines.append(line)
            line = char
            measured = glyph_width
            if measured > width:
                raise ValueError("An index character is wider than its print column.")
    lines.append(line)
    return tuple(lines)


def _index_labels(original: tuple[str, ...], count: int) -> tuple[str, ...]:
    used = set(original)
    for candidate in range(1, MAX_BINDER_PAGES + 2):
        labels = tuple(f"INDEX-{candidate}-{page}" for page in range(1, count + 1))
        if not used.intersection(labels):
            return labels
    raise ValueError("Unique workpaper index page labels are unavailable.")


def _outline_title(roots: list[dict]) -> str:
    # The ordinary outline writer strips surrounding whitespace before save.
    existing = {node["title"].strip() for node in roots}
    if "Workpaper index" not in existing:
        return "Workpaper index"
    if "Workpaper index (appendix)" not in existing:
        return "Workpaper index (appendix)"
    for number in range(2, MAX_ROWS + 2):
        title = f"Workpaper index (appendix {number})"
        if title not in existing:
            return title
    raise ValueError("A distinct workpaper index outline title is unavailable.")


def plan_index(binder: dict) -> IndexPlan:
    """Compute the exact public rows without reading any path or source file."""
    if not isinstance(binder, dict) or set(binder) != {
            "pages", "bookmarks", "source_fingerprints"}:
        raise ValueError("Index preview needs only pages, bookmarks and source fingerprints.")
    pages = binder["pages"]
    bookmarks = binder["bookmarks"]
    fingerprints = binder["source_fingerprints"]
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_BINDER_PAGES:
        raise ValueError("Index preview needs 1–5,000 physical binder pages.")
    if not isinstance(bookmarks, list) or not bookmarks:
        raise ValueError("A printable workpaper index needs at least one bookmark.")
    if not isinstance(fingerprints, dict):
        raise ValueError("Source fingerprints are required for the index preview.")

    page_by_id: dict[str, tuple[int, str]] = {}
    canonical_pages: list[dict] = []
    original_labels: list[str] = []
    for number, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            raise ValueError(f"Physical page {number} has an invalid index identity.")
        if set(page) - {"id", "source", "index", "rotate", "crop", "label"}:
            raise ValueError(f"Physical page {number} includes data outside the public index plan.")
        page_id, source, index = page.get("id"), page.get("source"), page.get("index")
        rotate = page.get("rotate", 0)
        crop = page.get("crop")
        if (not isinstance(page_id, str) or not 1 <= len(page_id) <= 256 or
                not isinstance(source, str) or not 1 <= len(source) <= 256 or
                type(index) is not int or not 0 <= index <= 1_000_000 or
                type(rotate) is not int or rotate not in (0, 90, 180, 270) or
                (crop is not None and not is_page_crop(crop)) or
                page_id in page_by_id):
            raise ValueError(f"Physical page {number} has an invalid or duplicate index identity.")
        fingerprint = fingerprints.get(source)
        if isinstance(fingerprint, dict) and set(fingerprint) != {"sha256"}:
            raise ValueError(f"Physical page {number} needs a path-free source digest for the index.")
        digest = fingerprint.get("sha256") if isinstance(fingerprint, dict) else None
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise ValueError(f"Physical page {number} needs a current source SHA-256 for the index.")
        label = _printable(page.get("label", str(number)),
                           f"Physical page {number} label", MAX_LABEL_SCALARS,
                           allow_empty=True)
        original_labels.append(label)
        page_by_id[page_id] = (number, label)
        canonical_pages.append({"id": page_id, "source": source, "index": index,
                                "rotate": rotate, "label": label,
                                **({"crop": crop} if crop is not None else {}),
                                "source_sha256": digest.lower()})
    if set(fingerprints) != {page["source"] for page in canonical_pages}:
        raise ValueError("Index preview source digests do not match its used pages.")

    public_tree: list[dict] = []
    row_data: list[tuple[int, str, str, int, str]] = []
    ancestors: set[int] = set()

    def walk(nodes: list, depth: int, target: list[dict]) -> None:
        if depth > MAX_DEPTH:
            raise ValueError("The printable index exceeds 12 bookmark levels.")
        for node in nodes:
            if not isinstance(node, dict) or id(node) in ancestors:
                raise ValueError("The workpaper bookmark tree is invalid or cyclic.")
            row_number = len(row_data) + 1
            if set(node) - {"title", "page", "children"}:
                raise ValueError(f"Index row {row_number} includes data outside the public tree.")
            if row_number > MAX_ROWS:
                raise ValueError("The printable index exceeds 500 bookmark rows.")
            title = _printable(node.get("title"), f"Index row {row_number} title",
                               MAX_TITLE_SCALARS).strip()
            page_id = node.get("page")
            if not isinstance(page_id, str) or page_id not in page_by_id:
                raise ValueError(f"Index row {row_number} has no current binder destination.")
            children = node.get("children", [])
            if not isinstance(children, list):
                raise ValueError(f"Index row {row_number} has invalid children.")
            number, label = page_by_id[page_id]
            row_data.append((depth, title, page_id, number, label))
            copy = {"title": title, "page": page_id, "children": []}
            target.append(copy)
            ancestors.add(id(node))
            walk(children, depth + 1, copy["children"])
            ancestors.remove(id(node))

    walk(bookmarks, 0, public_tree)
    outline_title = _outline_title(public_tree)
    index_page = 1
    top = TOP
    placed: list[IndexRow] = []
    for depth, title, page_id, number, label in row_data:
        title_x = LEFT + depth * 14
        title_lines = _wrap(title, TITLE_RIGHT - title_x)
        display_page = str(number) if not label or label == str(number) else f"{number}  {label}"
        label_lines = _wrap(display_page, RIGHT - PAGE_COLUMN)
        height = max(len(title_lines), len(label_lines)) * LINE_HEIGHT + 6
        if height > TOP - BOTTOM:
            raise ValueError("An index row is too tall to print on one appendix page.")
        if top - height < BOTTOM:
            index_page += 1
            top = TOP
        if index_page > MAX_INDEX_PAGES:
            raise ValueError("The printable index exceeds 64 appendix pages.")
        placed.append(IndexRow(depth, title, number, label, index_page, page_id,
                               title_lines, label_lines, top, height))
        top -= height
    labels = _index_labels(tuple(original_labels), index_page)
    # Bind what will actually print, not just the request. A different bundled
    # font or even one changed wrap/page-break constant invalidates an older
    # preview before any export artifact is created.
    canonical = {
        "policy": POLICY, "font_sha256": _font_sha256(),
        "pages": canonical_pages, "bookmarks": public_tree,
        "index_labels": labels,
        "outline_title": outline_title,
        "layout": [{
            "depth": row.depth, "page_number": row.page_number,
            "page_label": row.page_label, "index_page": row.index_page,
            "top": f"{row.top:.3f}", "height": f"{row.height:.3f}",
            "title_lines": row.title_lines, "label_lines": row.label_lines,
        } for row in placed],
    }
    token = sha256(json.dumps(canonical, ensure_ascii=True, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()
    return IndexPlan(token, len(pages), labels, outline_title,
                     tuple(placed), tuple(original_labels))


def bookmark_index_preview(command: dict) -> dict:
    return plan_index(command["binder"]).public()


def _draw_index(plan: IndexPlan) -> bytes:
    packet = BytesIO()
    canvas = Canvas(packet, pagesize=letter, invariant=1, pageCompression=1)
    canvas.setTitle("Workpaper index")
    for page_number in range(1, plan.index_page_count + 1):
        canvas.setFont(FONT_NAME, 15)
        canvas.drawString(LEFT, 751, "Workpaper index")
        canvas.setFont(FONT_NAME, 9)
        canvas.drawRightString(RIGHT, 753, f"Index {page_number} of {plan.index_page_count}")
        canvas.line(LEFT, 737, RIGHT, 737)
        for row in plan.rows:
            if row.index_page != page_number:
                continue
            x = LEFT + row.depth * 14
            for line_number, line in enumerate(row.title_lines):
                canvas.setFont(FONT_NAME, FONT_SIZE)
                canvas.drawString(x, row.top - line_number * LINE_HEIGHT, line)
            for line_number, line in enumerate(row.label_lines):
                canvas.setFont(FONT_NAME, FONT_SIZE)
                canvas.drawString(PAGE_COLUMN, row.top - line_number * LINE_HEIGHT, line)
        canvas.setFont(FONT_NAME, 8)
        canvas.drawString(LEFT, 31, "Physical page numbers refer to the original binder pages.")
        canvas.showPage()
    canvas.save()
    return packet.getvalue()


def append_bookmark_index(out: pikepdf.Pdf, plan: IndexPlan) -> None:
    """Append printed pages and standard clickable row links to an assembled PDF."""
    if len(out.pages) != plan.binder_page_count:
        raise ValueError("The assembled binder page count changed after index preview.")
    with pikepdf.open(BytesIO(_draw_index(plan))) as index_pdf:
        if len(index_pdf.pages) != plan.index_page_count:
            raise ValueError("Rendered index page count differs from its preview.")
        out.add_pages_from(index_pdf, list(range(plan.index_page_count)))
    write_page_labels(out, list(plan.original_labels) + list(plan.index_labels))
    for row_number, row in enumerate(plan.rows, 1):
        page = out.pages[plan.binder_page_count + row.index_page - 1]
        dest = Array([out.pages[row.page_number - 1].obj, Name.Fit])
        if Name.Annots not in page.obj:
            page.obj.Annots = out.make_indirect(Array([]))
        for x, lines in ((LEFT + row.depth * 14, row.title_lines),
                         (PAGE_COLUMN, row.label_lines)):
            for line_number, line in enumerate(lines):
                if not line.strip():
                    continue
                baseline = row.top - line_number * LINE_HEIGHT
                width = pdfmetrics.stringWidth(line, FONT_NAME, FONT_SIZE)
                rect = Array([x - 1, baseline - 3, x + width + 1, baseline + FONT_SIZE + 2])
                link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                  Rect=rect, Dest=dest, Border=Array([0, 0, 0]), F=4)
                link[Name.P] = page.obj
                page.obj.Annots.append(out.make_indirect(link))
