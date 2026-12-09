"""Bounded, read-only listing of native PDF Text and Highlight comments.

The source PDF is read once as an immutable byte snapshot, fingerprinted, and
parsed from memory. Nothing is written, no action, rich text, attachment or
appearance stream is evaluated, and no annotation payload other than a plain
bounded /Contents string and /T author ever leaves this module.

Coordinates are normalized to the CropBox as a viewer displays the page with
its own /Rotate applied (x right, y DOWN, both 0..1), through the same
`geometry.user_to_visual` the marks and extracted words use. The binder's own
extra page rotation is applied by the caller, because it belongs to a binder
page instance, not to the source page.

Row identity is a digest over the source SHA-256, the physical page, the slot in
that page's /Annots array and the annotation's object number. Two equal notes on
one page, or on different pages, therefore stay two distinct rows.
"""

from __future__ import annotations

import io
import json
import math
import re
from hashlib import sha256

import pikepdf

from .geometry import PageGeom, user_to_visual
from .pdf_snapshot import read_pdf_snapshot

MAX_SOURCE_PAGES = 5_000
MAX_REQUEST_PAGES = 256
MAX_ANNOTATIONS_PER_PAGE = 1_000
MAX_SCANNED_ANNOTATIONS = 50_000
MAX_IDENTITY_ENTRIES = 200_000
MAX_ROWS = 2_000
MAX_TEXT_BYTES = 4_096
MAX_QUAD_NUMBERS = 256
SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")

KINDS = {"/Text": "Text", "/Highlight": "Highlight"}
# Replies, review state, rich text, actions and embedded files are outside a
# plain-text comment browser. Their payloads are never read.
UNSUPPORTED_KEYS = ("/IRT", "/RT", "/State", "/StateModel", "/RC", "/A", "/AA", "/FS")
# LedgerPDF's own exported workpaper marks carry private structured metadata.
PRIVATE_KEYS = ("/WPT_Kind", "/WPT_Data")
HIDDEN_FLAGS = 1 | 2 | 32  # Invisible, Hidden, NoView

CHANGED = "COMMENTS_SOURCE_CHANGED: The PDF changed. Reopen it before reading comments."
REFUSED = "COMMENTS_OPERATION_REFUSED: The PDF comments could not be read safely."


class CommentsSourceChanged(ValueError):
    """Known, path-free refusal for a stale source revision."""


class CommentsRefusal(ValueError):
    """Known, path-free refusal for an unreadable or out-of-bounds request."""


def _sha(value: object) -> str:
    if not isinstance(value, str) or SHA256.fullmatch(value) is None:
        raise CommentsRefusal(REFUSED)
    return value.lower()


def _page_indices(value: object) -> list[int]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_REQUEST_PAGES:
        raise CommentsRefusal(REFUSED)
    found: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or not 0 <= item < 1_000_000:
            raise CommentsRefusal(REFUSED)
        if item not in found:
            found.append(item)
    return found


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, ArithmeticError):
        return None
    return number if math.isfinite(number) and abs(number) < 1_000_000 else None


def _numbers(value: object, minimum: int, maximum: int, multiple: int = 1) -> list[float] | None:
    if not isinstance(value, pikepdf.Array):
        return None
    if not minimum <= len(value) <= maximum or len(value) % multiple:
        return None
    numbers: list[float] = []
    for item in value:
        number = _number(item)
        if number is None:
            return None
        numbers.append(number)
    return numbers


def _inherited(page_obj: pikepdf.Object, key: str) -> object | None:
    node = page_obj
    for _ in range(64):
        if not isinstance(node, pikepdf.Dictionary):
            return None
        value = node.get(key)
        if value is not None:
            return value
        node = node.get("/Parent")
    return None


def _box(value: object) -> list[float] | None:
    numbers = _numbers(value, 4, 4)
    if numbers is None:
        return None
    box = [min(numbers[0], numbers[2]), min(numbers[1], numbers[3]),
           max(numbers[0], numbers[2]), max(numbers[1], numbers[3])]
    return box if box[2] > box[0] and box[3] > box[1] else None


def _geometry(page_obj: pikepdf.Object) -> PageGeom | None:
    """The CropBox (clipped to the MediaBox) and /Rotate a viewer displays."""
    media = _box(_inherited(page_obj, "/MediaBox"))
    if media is None:
        return None
    crop_value = _inherited(page_obj, "/CropBox")
    crop = media if crop_value is None else _box(crop_value)
    if crop is None:
        return None
    crop = [max(crop[0], media[0]), max(crop[1], media[1]),
            min(crop[2], media[2]), min(crop[3], media[3])]
    if crop[2] <= crop[0] or crop[3] <= crop[1]:
        return None
    rotate = _inherited(page_obj, "/Rotate")
    if rotate is None:
        rotate = 0
    number = _number(rotate)
    if number is None or number != int(number) or int(number) % 90:
        return None
    return PageGeom(crop=(crop[0], crop[1], crop[2], crop[3]), rotate=int(number))


def _raw_length(value: pikepdf.Object) -> int:
    try:
        return len(bytes(value))
    except Exception:  # noqa: BLE001 - older pikepdf builds lack __bytes__ for strings
        try:
            return len(str(value).encode("utf-8"))
        except Exception:  # noqa: BLE001
            return MAX_TEXT_BYTES + 1


def _plain(value: object) -> str | None:
    """A decodable, bounded PDF text string, or None."""
    if not isinstance(value, pikepdf.String):
        return None
    try:
        text = str(value)
        if "�" in text or "\x00" in text or len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            return None
    except Exception:  # noqa: BLE001
        return None
    return text


def _annotation_array(page_obj: pikepdf.Object) -> pikepdf.Array | None:
    value = page_obj.get("/Annots")
    return value if isinstance(value, pikepdf.Array) else None


def _kind(annotation: pikepdf.Object) -> str | None:
    subtype = annotation.get("/Subtype")
    if not isinstance(subtype, pikepdf.Name):
        return None
    return str(subtype)


def _visual(geom: PageGeom, x: float, y: float) -> tuple[float, float]:
    nx, ny = user_to_visual(geom, x, y)
    return (min(1.0, max(0.0, round(nx, 5))) + 0.0, min(1.0, max(0.0, round(ny, 5))) + 0.0)


def _identity(digest: str, page: int, slot: int, objgen: tuple[int, int]) -> str:
    raw = json.dumps(["wpt-source-comment-v1", digest, page, slot, list(objgen)],
                     separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _quads_match(quads: list[float], rect: list[float], crop: tuple[float, ...]) -> bool:
    xs: list[float] = []
    ys: list[float] = []
    for index, coordinate in enumerate(quads):
        if index % 2 == 0:
            lower, upper = max(rect[0] - 2, crop[0] - 2), min(rect[2] + 2, crop[2] + 2)
            xs.append(coordinate)
        else:
            lower, upper = max(rect[1] - 2, crop[1] - 2), min(rect[3] + 2, crop[3] + 2)
            ys.append(coordinate)
        if coordinate < lower or coordinate > upper:
            return False
    if max(xs) <= min(xs) or max(ys) <= min(ys):
        return False
    # /Rect may carry ordinary markup padding, but a giant or mismatched click
    # rectangle does not identify the highlighted text reliably.
    return (abs(rect[0] - min(xs)) <= 12 and abs(rect[2] - max(xs)) <= 12 and
            abs(rect[1] - min(ys)) <= 12 and abs(rect[3] - max(ys)) <= 12)


def _empty_omitted() -> dict[str, int]:
    return {"hidden": 0, "unsupported": 0, "invalid": 0, "empty": 0,
            "overLimit": 0, "private": 0, "ambiguous": 0}


def _comment(annotation: object, page_obj: pikepdf.Object, geom: PageGeom, digest: str,
             page: int, slot: int, occurrences: dict, omitted: dict[str, int]) -> dict | None:
    if not isinstance(annotation, pikepdf.Dictionary):
        omitted["invalid"] += 1
        return None
    subtype = _kind(annotation)
    if subtype is None:
        omitted["invalid"] += 1
        return None
    if subtype == "/Popup":
        return None  # A parent comment's window, never another row.
    kind = KINDS.get(subtype)
    if kind is None:
        omitted["unsupported"] += 1
        return None
    flags = annotation.get("/F")
    if "/F" in annotation:
        number = _number(flags)
        if number is None or number != int(number) or not 0 <= number <= 0x7FFFFFFF:
            omitted["invalid"] += 1
            return None
        flags = int(number)
    else:
        flags = 0
    if flags & HIDDEN_FLAGS or "/OC" in annotation:
        omitted["hidden"] += 1
        return None
    if any(key in annotation for key in PRIVATE_KEYS):
        omitted["private"] += 1
        return None
    if any(key in annotation for key in UNSUPPORTED_KEYS):
        omitted["unsupported"] += 1
        return None

    contents: str | None = None
    if "/Contents" in annotation:
        raw = annotation.get("/Contents")
        if isinstance(raw, pikepdf.String) and _raw_length(raw) > MAX_TEXT_BYTES:
            omitted["overLimit"] += 1
            return None
        contents = _plain(raw)
        if contents is None:
            omitted["empty"] += 1
            return None
        if not contents.strip():
            contents = None
    if contents is None and kind == "Text":
        omitted["empty"] += 1
        return None

    rect = _box(annotation.get("/Rect"))
    crop = geom.crop
    if (rect is None or rect[0] < crop[0] - 0.5 or rect[1] < crop[1] - 0.5 or
            rect[2] > crop[2] + 0.5 or rect[3] > crop[3] + 0.5):
        omitted["invalid"] += 1
        return None
    if "/P" in annotation:
        claimed = annotation.get("/P")
        if (not isinstance(claimed, pikepdf.Dictionary) or claimed.objgen == (0, 0) or
                claimed.objgen != page_obj.objgen):
            omitted["invalid"] += 1
            return None
    quads: list[float] | None = None
    if kind == "Highlight":
        quads = _numbers(annotation.get("/QuadPoints"), 8, MAX_QUAD_NUMBERS, 8)
        if quads is None or not _quads_match(quads, rect, crop):
            omitted["invalid"] += 1
            return None

    author: str | None = None
    if "/T" in annotation:
        author = _plain(annotation.get("/T"))
        if author is None:
            omitted["invalid"] += 1
            return None
        author = author if author.strip() else None

    objgen = annotation.objgen
    if objgen != (0, 0):
        seen = occurrences.get(objgen, [])
        if len(seen) > 1 and (len({entry[0] for entry in seen}) > 1 or seen[0] != (page, slot)):
            omitted["ambiguous"] += 1
            return None

    corners = [_visual(geom, x, y) for x in (rect[0], rect[2]) for y in (rect[1], rect[3])]
    shown = [min(c[0] for c in corners), min(c[1] for c in corners),
             max(c[0] for c in corners), max(c[1] for c in corners)]
    if shown[2] <= shown[0] or shown[3] <= shown[1]:
        omitted["invalid"] += 1
        return None
    row: dict = {"id": _identity(digest, page, slot, objgen), "slot": slot, "kind": kind,
                 "rect": shown}
    if author is not None:
        row["author"] = author
    if contents is not None:
        row["contents"] = contents
    if quads is not None:
        row["quads"] = [[value for point in range(start, start + 8, 2)
                         for value in _visual(geom, quads[point], quads[point + 1])]
                        for start in range(0, len(quads), 8)]
    return row


def _snapshot(path: object) -> tuple[bytes, str]:
    if not isinstance(path, str):
        raise CommentsRefusal(REFUSED)
    try:
        return read_pdf_snapshot(path, operation="Comment listing")
    except ValueError as exc:
        if str(exc) == "The PDF changed while it was being read. Select it again.":
            raise CommentsSourceChanged(CHANGED) from None
        raise CommentsRefusal(REFUSED) from None
    except OSError:
        raise CommentsRefusal(REFUSED) from None


def source_comments(spec: dict) -> dict:
    """`{"cmd":"source_comments","path":...,"expected_sha256":...,"pages":[0,2]}`.

    Returns the visible plain-text Text and Highlight comments of the requested
    physical source pages, in the order the pages were requested. A digest other
    than `expected_sha256` is refused before any parsing.
    """
    if not isinstance(spec, dict):
        raise CommentsRefusal(REFUSED)
    expected = _sha(spec.get("expected_sha256"))
    wanted = _page_indices(spec.get("pages"))
    data, digest = _snapshot(spec.get("path"))
    if digest != expected:
        raise CommentsSourceChanged(CHANGED)
    try:
        return _read(data, digest, wanted)
    except (CommentsRefusal, CommentsSourceChanged):
        raise
    except Exception:  # noqa: BLE001 - parser detail can contain document text
        raise CommentsRefusal(REFUSED) from None


def _read(data: bytes, digest: str, wanted: list[int]) -> dict:
    with pikepdf.open(io.BytesIO(data)) as pdf:
        if pdf.is_encrypted:
            raise CommentsRefusal(REFUSED)
        count = len(pdf.pages)
        if not 0 < count <= MAX_SOURCE_PAGES:
            raise CommentsRefusal(REFUSED)

        # One cheap pass over every page records where each candidate object is
        # referenced. A shared annotation object has no single owner page.
        occurrences: dict[tuple[int, int], list[tuple[int, int]]] = {}
        entries = 0
        complete = count
        for page_index, page in enumerate(pdf.pages):
            annotations = _annotation_array(page.obj)
            if annotations is None:
                continue
            for slot, annotation in enumerate(annotations):
                if slot >= MAX_ANNOTATIONS_PER_PAGE:
                    break
                if entries >= MAX_IDENTITY_ENTRIES:
                    complete = page_index
                    break
                entries += 1
                if (isinstance(annotation, pikepdf.Dictionary) and annotation.objgen != (0, 0) and
                        _kind(annotation) in KINDS):
                    occurrences.setdefault(annotation.objgen, []).append((page_index, slot))
            if complete != count:
                break

        pages: list[dict] = []
        pending: list[int] = []
        scanned = 0
        rows_total = 0
        for position, index in enumerate(wanted):
            if position and (rows_total > MAX_ROWS - MAX_ANNOTATIONS_PER_PAGE or
                             scanned > MAX_SCANNED_ANNOTATIONS - MAX_ANNOTATIONS_PER_PAGE):
                pending.append(index)
                continue
            omitted = _empty_omitted()
            entry: dict = {"index": index, "rows": [], "omitted": omitted}
            if index >= count:
                entry["status"] = "missing"
            elif index >= complete:
                entry["status"] = "unread"
            else:
                entry["status"] = "ok"
                page_obj = pdf.pages[index].obj
                annotations = _annotation_array(page_obj)
                if "/Annots" in page_obj and annotations is None:
                    omitted["invalid"] += 1
                elif annotations is not None and len(annotations):
                    geom = _geometry(page_obj)
                    visit = min(len(annotations), MAX_ANNOTATIONS_PER_PAGE)
                    omitted["overLimit"] += len(annotations) - visit
                    scanned += visit
                    if geom is None:
                        omitted["invalid"] += visit
                    else:
                        for slot in range(visit):
                            row = _comment(annotations[slot], page_obj, geom, digest, index,
                                           slot, occurrences, omitted)
                            if row is not None:
                                entry["rows"].append(row)
                    rows_total += len(entry["rows"])
            pages.append(entry)
        return {"sha256": digest, "page_count": count, "pages": pages, "pending": pending}
