"""Highlight selected printed words with a standard PDF Highlight on a separate copy of one page.

The result is an ordinary /Highlight annotation (QuadPoints, /Rect, /C, an appearance, /T author;
no /WPT_Kind, no /WPT_Data, no private binder payload) that any PDF reader shows and that
`source_comments` lists with its quads. It is NOT the binder's drawn highlighter (`binder_draw`
kind "highlight"), which stays a Square drawn on a binder page; that tool is unchanged.

The words come from the source PDF's own text layer, read from one immutable byte snapshot that
is pinned by SHA-256, and from pdfium's per-character geometry (`text._page_words`), mapped through
the same CropBox and /Rotate geometry the marks and comments use. A caller never supplies
geometry. It names a physical page, a CONTIGUOUS word range of that page (`start_word` and
`end_word`, indexes into the page's word sequence, so the 2nd and the 3rd occurrence of a repeated
word are different endpoints) and the text it expects the range to read. The engine rebuilds
everything else, refuses a range that is stale, hidden, off page, overlaid, not horizontal or not
visibly inked, and draws exactly one quadrilateral per selected line (never one rectangle across
several). `info`, `find`, `preview` and `apply` all rebuild and verify the same candidate from the same
pinned bytes; `apply` then publishes it to a new file. The source is never written.

Word sequence: pdfium's character order, which is the order the producer wrote the text. A wrapped
phrase is therefore consecutive words whichever line they sit on. A line is a run of consecutive
words that share a vertical band and move forward.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import math
import re

import pikepdf
from pikepdf import Array, Name
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import ImageChops

from . import appearance
from .evidence_ink import object_id
from .appearance import TEXT_HIGHLIGHT_COLORS, _display_author
from .edit_copy_io import publish_new_pdf
from .geometry import user_to_visual
from .native_note_copy import (MAX_AUTHOR_CHARS, MAX_CONTENTS_CHARS, SHA256, NoteRefusal,
                               _binder_rotation, _content_digests, _eligible, _name, _open, _png,
                               _render, _row_key, _serialized, _snapshot, _text, _turn)
from .ocr_provenance import PAGE_MARKER
from .source_comments import (MAX_ANNOTATIONS_PER_PAGE, MAX_TEXT_BYTES, _geometry, _raw_length,
                              _read)
from .text import MAX_CHARS_PER_PAGE, MAX_WORDS_PER_PAGE, _page_words

MAX_QUERY_CHARS = 200
MAX_QUERY_WORDS = 32
MAX_MATCHES = 25
MAX_RANGE_WORDS = 400
MAX_RANGE_CHARS = 4_000
# The comment reader lists at most 32 quadrilaterals (256 numbers) per highlight; a longer one
# could be saved but never read back, so it is refused instead.
MAX_LINES = 32
MAX_WORD_CHARS = 200
CONTEXT_WORDS = 5
CONTEXT_CHARS = 80
# A word's box must show at least this much ink contrast (0..255) to count as printed.
MIN_INK_CONTRAST = 40
# Direction of the text in page user space: within this many degrees of left to right.
MAX_SKEW_DEGREES = 2.0

_NOTE_CODE = re.compile(r"NOTE_([A-Z_]+): (.*)\Z", re.S)
_CODES = {"INVALID_PLACEMENT": "INVALID_SELECTION"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_BREAKS = re.compile(r"[\r\n\t  ]")
_EDGE = re.compile(r"^[\W_]+|[\W_]+$")


class HighlightRefusal(ValueError):
    """Known, path-free refusal; the code is the only thing a caller needs."""

    def __init__(self, code, message):
        super().__init__(f"HIGHLIGHT_{code}: {message}")


def _unsupported(message="Choose an ordinary, unencrypted, unsigned saved PDF."):
    raise HighlightRefusal("UNSUPPORTED_PDF", message)


def _translated(refusal: NoteRefusal) -> HighlightRefusal:
    """The shared PDF helpers speak NOTE_*; this module's callers only ever see HIGHLIGHT_*."""
    found = _NOTE_CODE.match(str(refusal))
    if found is None:
        return HighlightRefusal("OPERATION_REFUSED", "The highlight copy could not be prepared.")
    return HighlightRefusal(_CODES.get(found.group(1), found.group(1)), found.group(2))


def _norm(text: str) -> str:
    return " ".join(_CONTROL.sub("", _BREAKS.sub(" ", text)).split())


def _key(text: str) -> str:
    """How a word is compared with a query: case folded, edge punctuation ignored."""
    folded = text.casefold()
    return _EDGE.sub("", folded) or folded


def _clamp(value: float) -> float:
    return min(1.0, max(0.0, value))


# ---------------------------------------------------------------- page model


def _same_line(a, b) -> bool:
    """Consecutive words share a line when they share a vertical band and move forward."""
    ha, hb = a[3] - a[1], b[3] - b[1]
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return overlap >= 0.6 * min(ha, hb) and b[0] >= a[0] - 0.5


def _source_order(page, words):
    """Words in the order the producer wrote their text objects, never pdfium's own line order.

    Characters of one text object keep pdfium's order. Objects follow the page's object list, so a
    wrapped phrase stays consecutive whatever /Rotate the page carries. Anything not provably a
    top-level text object (a form, a missing glyph) leaves pdfium's order untouched.
    """
    count = pdfium_c.FPDFPage_CountObjects(page.raw)
    if count < 0 or count > 5000:
        return words
    rank = {}
    for at in range(count):
        key = object_id(pdfium_c.FPDFPage_GetObject(page.raw, at))
        if key:
            rank[key] = at
    keyed = []
    for position, word in enumerate(words):
        glyphs = word.get("_glyphs") or ()
        if not glyphs or glyphs[0][0] not in rank:
            return words
        keyed.append((rank[glyphs[0][0]], position))
    return [words[position] for _, position in sorted(keyed)]


def _read_words(data, index, geom):
    with pdfium.PdfDocument(data) as document:
        page = document[index]
        try:
            text_page = page.get_textpage()
            try:
                if text_page.count_chars() > MAX_CHARS_PER_PAGE:
                    _unsupported("The page has too much text to select from safely.")
                found, clipped = _page_words(text_page, geom, MAX_WORDS_PER_PAGE, painted_only=True,
                                             include_angle=True, loose=True)
                return _source_order(page, found), clipped
            finally:
                text_page.close()
        finally:
            page.close()


def _model(data, index, geom, scale):
    """Every word of the page in source order, each with its geometry and why it can't be chosen."""
    raw, truncated = _read_words(data, index, geom)
    if truncated:
        _unsupported("The page has too many words to select from safely.")
    gray = _render(data, index, scale, 0).convert("L")
    pixels_w, pixels_h = gray.size
    words = []
    for position, item in enumerate(raw):
        user = [float(value) for value in item["_u"]]
        box = [float(value) for value in item["box"]]
        angle = math.degrees(item.get("_angle", math.nan)) % 360 if math.isfinite(item.get("_angle", math.nan)) else math.nan
        why = None
        if not item.get("_painted") or item.get("_mixed"):
            why = "hidden or invisible text"
        elif not math.isfinite(angle) or min(angle, 360 - angle) > MAX_SKEW_DEGREES:
            why = "rotated or vertical text"
        elif len(item["t"]) > MAX_WORD_CHARS:
            why = "unusually long word"
        else:
            area = (box[2] - box[0]) * (box[3] - box[1])
            seen = (max(0.0, min(box[2], 1.0) - max(box[0], 0.0)) *
                    max(0.0, min(box[3], 1.0) - max(box[1], 0.0)))
            if not area > 0 or seen < 0.9 * area:
                why = "outside the visible page"
            else:
                left, top = max(0, math.floor(box[0] * pixels_w)), max(0, math.floor(box[1] * pixels_h))
                right, bottom = min(pixels_w, math.ceil(box[2] * pixels_w)), min(pixels_h, math.ceil(box[3] * pixels_h))
                if right <= left or bottom <= top:
                    why = "outside the visible page"
                else:
                    low, high = gray.crop((left, top, right, bottom)).getextrema()
                    if high - low < MIN_INK_CONTRAST:
                        why = "no visible ink (covered or blank)"
        words.append({"i": position, "t": item["t"], "user": user, "box": box, "why": why})

    # Overlaid text objects (a fake bold, a hidden duplicate) cannot be told apart reliably.
    order = sorted(range(len(words)), key=lambda at: words[at]["user"][0])
    for rank, first in enumerate(order):
        a = words[first]["user"]
        for second in order[rank + 1:]:
            b = words[second]["user"]
            if b[0] >= a[2] - 0.01:
                break
            width = min(a[2], b[2]) - b[0]
            height = min(a[3], b[3]) - max(a[1], b[1])
            if width <= 0 or height <= 0:
                continue
            smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            if smaller > 0 and width * height >= 0.5 * smaller:
                for at in (first, second):
                    words[at]["why"] = words[at]["why"] or "overlapping text"

    line = 0
    for position, word in enumerate(words):
        if position and not _same_line(words[position - 1]["user"], word["user"]):
            line += 1
        word["line"] = line
        word["ok"] = word["why"] is None
    return words


# ---------------------------------------------------------------- geometry out


def _shown(geom, turn, x0, y0, x1, y1):
    """A user-space box as a normalized rectangle on the page as the binder displays it."""
    points = [_turn(*user_to_visual(geom, x, y), turn) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return [round(_clamp(min(xs)), 6), round(_clamp(min(ys)), 6),
            round(_clamp(max(xs)), 6), round(_clamp(max(ys)), 6)]


STYLE_SUBTYPES = {"highlight": "/Highlight", "underline": "/Underline", "strikeout": "/StrikeOut"}


def _turned_box(box, turn):
    corners = [_turn(x, y, turn) for x, y in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return [round(_clamp(min(xs)), 5), round(_clamp(min(ys)), 5), round(_clamp(max(xs)), 5), round(_clamp(max(ys)), 5)]


def _context(words, start, end):
    before = " ".join(word["t"] for word in words[max(0, start - CONTEXT_WORDS):start])
    after = " ".join(word["t"] for word in words[end + 1:end + 1 + CONTEXT_WORDS])
    return before[-CONTEXT_CHARS:], after[:CONTEXT_CHARS]


def _tokens(value):
    if not isinstance(value, str):
        raise HighlightRefusal("INVALID_SELECTION", "Enter the words to find.")
    words = value.split()
    if (not words or len(" ".join(words)) > MAX_QUERY_CHARS or len(words) > MAX_QUERY_WORDS or
            _CONTROL.search(value.replace("\n", " ").replace("\t", " ").replace("\r", " "))):
        raise HighlightRefusal("INVALID_SELECTION",
                               f"Enter 1 to {MAX_QUERY_WORDS} words of at most {MAX_QUERY_CHARS} characters.")
    return [_key(word) for word in words]


def _occurrences(words, tokens):
    """Every start index where the words read exactly as `tokens` (whole words, any case)."""
    keys = [_key(word["t"]) for word in words]
    count = len(tokens)
    return [at for at in range(len(words) - count + 1)
            if all(keys[at + step] == tokens[step] for step in range(count))]


def _match_row(words, geom_turn, ordinal, total, start, end):
    selected = words[start:end + 1]
    before, after = _context(words, start, end)
    bad = next((word["why"] for word in selected if not word["ok"]), None)
    box = [min(w["box"][0] for w in selected), min(w["box"][1] for w in selected),
           max(w["box"][2] for w in selected), max(w["box"][3] for w in selected)]
    row = {"match": ordinal, "occurrence": ordinal + 1, "occurrences": total, "start_word": start,
           "end_word": end, "text": " ".join(w["t"] for w in selected), "line": words[start]["line"] + 1,
           "lines": len({w["line"] for w in selected}), "rect": _turned_box(box, geom_turn),
           "context_before": before, "context_after": after, "selectable": bad is None}
    if bad is not None:
        row["reason"] = bad
    return row


# ---------------------------------------------------------------- plan


def _selection(cmd, words):
    start, end = cmd.get("start_word"), cmd.get("end_word")
    if (type(start) is not int or type(end) is not int or not 0 <= start <= end < len(words) or
            end - start + 1 > MAX_RANGE_WORDS):
        raise HighlightRefusal("INVALID_SELECTION",
                               f"Choose a range of 1 to {MAX_RANGE_WORDS} consecutive words on the page.")
    selected = words[start:end + 1]
    bad = next((word for word in selected if not word["ok"]), None)
    if bad is not None:
        raise HighlightRefusal("UNSUPPORTED_PLACEMENT",
                               f"The selection includes text that cannot be highlighted: {bad['why']}.")
    text = " ".join(word["t"] for word in selected)
    expected = cmd.get("expected_text")
    if not isinstance(expected, str) or _norm(expected) != text:
        raise HighlightRefusal("STALE_SELECTION", "The selected words are not the ones you chose. Select them again.")
    if len(text) > MAX_RANGE_CHARS:
        raise HighlightRefusal("INVALID_SELECTION", f"Choose at most {MAX_RANGE_CHARS} characters.")
    return start, end, selected, text


def _line_boxes(selected, geom):
    """One user-space box per selected line: consecutive words that share a line, never across lines."""
    runs = [[selected[0]]]
    for word in selected[1:]:
        if _same_line(runs[-1][-1]["user"], word["user"]):
            runs[-1].append(word)
        else:
            runs.append([word])
    if len(runs) > MAX_LINES:
        raise HighlightRefusal("INVALID_SELECTION", f"Choose at most {MAX_LINES} lines.")
    cx0, cy0, cx1, cy1 = geom.crop
    boxes = []
    for run in runs:
        x0 = max(min(w["user"][0] for w in run), cx0)
        y0 = max(min(w["user"][1] for w in run), cy0)
        x1 = min(max(w["user"][2] for w in run), cx1)
        y1 = min(max(w["user"][3] for w in run), cy1)
        if x1 - x0 < 0.5 or y1 - y0 < 0.5:
            raise HighlightRefusal("UNSUPPORTED_PLACEMENT", "A selected line is too small to highlight.")
        boxes.append([round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)])
    return runs, boxes


def _bounded_text(data, index, boxes):
    """What pdfium itself reads inside the middle of each line box, with no help from the word model."""
    with pdfium.PdfDocument(data) as document:
        page = document[index]
        try:
            text_page = page.get_textpage()
            try:
                parts = []
                for x0, y0, x1, y1 in boxes:
                    inset = 0.25 * (y1 - y0)
                    parts.append(text_page.get_text_bounded(left=x0 + 0.5, bottom=y0 + inset,
                                                            right=x1 - 0.5, top=y1 - inset))
                return _norm(" ".join(parts))
            finally:
                text_page.close()
        finally:
            page.close()


def _plan(cmd, words, geom, turn, digest, index, source):
    start, end, selected, text = _selection(cmd, words)
    runs, boxes = _line_boxes(selected, geom)
    if _bounded_text(source, index, boxes) != text:
        raise HighlightRefusal("UNSUPPORTED_PLACEMENT",
                               "The selected lines also cover other text, so they cannot be highlighted exactly.")
    by = cmd.get("by", "user")
    if by not in ("user", "agent"):
        raise HighlightRefusal("INVALID_TEXT", "The highlight's author kind is not recognized.")
    color = cmd.get("color", "yellow")
    if color not in TEXT_HIGHLIGHT_COLORS:
        raise HighlightRefusal("INVALID_SELECTION", "Choose yellow, green, blue or pink.")
    style = cmd.get("style", "highlight")
    if style not in STYLE_SUBTYPES:
        raise HighlightRefusal("INVALID_SELECTION", "Choose highlight, underline or strikeout.")
    # Selectable words run left to right along user-space x (rotated text is refused),
    # so the baseline side of every line box is its user-space bottom, whatever the page /Rotate.
    bottom = "y0"
    author = _text(cmd.get("author"), "author", MAX_AUTHOR_CHARS, multiline=False)
    raw_contents = cmd.get("contents")
    contents = None if raw_contents in (None, "") else _text(raw_contents, "comment", MAX_CONTENTS_CHARS, multiline=True)
    visible = _display_author({"author": author, "by": by})
    try:
        for value in (visible, contents or ""):
            if _raw_length(pikepdf.String(value)) > MAX_TEXT_BYTES:
                raise ValueError
    except (ValueError, TypeError, RuntimeError):
        raise HighlightRefusal("INVALID_TEXT", "The author or comment is too long to save as a PDF comment.") from None
    before, after = _context(words, start, end)
    matches = _occurrences(words, [_key(word["t"]) for word in selected])
    # A plain highlight keeps its original token, so previews made before styles existed still apply.
    parts = ["text-highlight-v1", digest, index, turn, start, end, text, boxes, color, author, contents, by]
    if style != "highlight":
        parts.append(style)
    token = sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()
    return dict(start=start, end=end, text=text, runs=runs, boxes=boxes, color=color, style=style, bottom=bottom,
                author=author,
                contents=contents, by=by, visible=visible, token=token, line=words[start]["line"] + 1,
                context_before=before, context_after=after,
                occurrence=matches.index(start) + 1 if start in matches else 1, occurrences=max(1, len(matches)))


def _vis(geom, x, y):
    nx, ny = user_to_visual(geom, x, y)
    return _clamp(round(nx, 5)), _clamp(round(ny, 5))


# ---------------------------------------------------------------- verification


def _verify(source, digest, candidate, baseline, index, geom, plan, before, scale, turn, had_file_id,
            before_content):
    verify = lambda: HighlightRefusal("VERIFY_FAILED",
                                      "The saved highlight could not be verified. The source PDF was not modified.")
    flat = [value for x0, y0, x1, y1 in plan["boxes"] for value in (x0, y1, x1, y1, x0, y0, x1, y0)]
    rect = [min(b[0] for b in plan["boxes"]), min(b[1] for b in plan["boxes"]),
            max(b[2] for b in plan["boxes"]), max(b[3] for b in plan["boxes"])]
    try:
        with _open(candidate) as saved:
            if len(saved.pages) != len(before_content):
                raise verify()
            for position, page in enumerate(saved.pages):
                if _content_digests(page.obj) != before_content[position]:
                    raise verify()
            selected = saved.pages[index].obj
            annots = selected.get("/Annots")
            if not isinstance(annots, pikepdf.Array) or len(annots) != before["annotations"] + 1:
                raise verify()
            slot = len(annots) - 1
            added = annots[slot]
            if (not isinstance(added, pikepdf.Dictionary) or
                    _name(added.get("/Subtype")) != STYLE_SUBTYPES[plan["style"]] or
                    any(str(key).startswith("/WPT") for key in added.keys()) or "/AP" not in added or
                    str(added.get("/T")) != plan["visible"] or int(added.get("/F", 0)) & (1 | 2 | 32) or
                    "/OC" in added or "/A" in added or "/IRT" in added or "/P" not in added or
                    added["/P"].objgen != selected.objgen):
                raise verify()
            if plan["contents"] is None:
                if "/Contents" in added:
                    raise verify()
            elif added.get("/Contents") is None or str(added.get("/Contents")) != plan["contents"]:
                raise verify()
            quads = [float(value) for value in added["/QuadPoints"]]
            box = [float(value) for value in added["/Rect"]]
            if (len(quads) != len(flat) or any(abs(a - b) > 1e-3 for a, b in zip(quads, flat)) or
                    any(abs(a - b) > 1e-3 for a, b in zip(box, rect))):
                raise verify()
            # Remove only the highlight; everything else must serialize exactly as the source did.
            if before["had_annots"]:
                del annots[slot]
            else:
                del selected["/Annots"]
            if not had_file_id and "/ID" in saved.trailer:
                del saved.trailer["/ID"]
            if _serialized(saved, comparison=True) != baseline:
                raise verify()
    except NoteRefusal as refusal:
        raise _translated(refusal) from None

    # The comment reader that backs binder_comments must list the highlight, and only it.
    after_read = _read(candidate, sha256(candidate).hexdigest(), [index])["pages"][0]
    if after_read["status"] != "ok" or after_read["omitted"] != before["read"]["omitted"]:
        raise verify()
    after_keys = Counter(_row_key(row) for row in after_read["rows"])
    before_keys = Counter(_row_key(row) for row in before["read"]["rows"])
    gained, lost = after_keys - before_keys, before_keys - after_keys
    if lost or sum(gained.values()) != 1:
        raise verify()
    row = next(row for row in after_read["rows"] if _row_key(row) in gained)
    expected = [[value for x, y in ((x0, y1), (x1, y1), (x0, y0), (x1, y0)) for value in _vis(geom, x, y)]
                for x0, y0, x1, y1 in plan["boxes"]]
    got = row.get("quads")
    if (row["kind"] != STYLE_SUBTYPES[plan["style"]][1:] or row.get("author") != plan["visible"] or
            row.get("contents") != plan["contents"] or not isinstance(got, list) or len(got) != len(expected) or
            any(len(a) != len(b) or any(abs(x - y) > 3e-4 for x, y in zip(a, b)) for a, b in zip(got, expected))):
        raise verify()

    # Read independently of the word model, the lines hold exactly the chosen words.
    if _bounded_text(candidate, index, plan["boxes"]) != plan["text"]:
        raise verify()

    # An independent renderer must draw the highlight, and only over the chosen lines.
    old_image = _render(source, index, scale, turn)
    new_image = _render(candidate, index, scale, turn)
    changed = ImageChops.difference(old_image, new_image).getbbox() if old_image.size == new_image.size else None
    if changed is None:
        raise verify()
    shown = [_shown(geom, turn, *box) for box in plan["boxes"]]
    left, top = min(s[0] for s in shown) * new_image.width, min(s[1] for s in shown) * new_image.height
    right, bottom = max(s[2] for s in shown) * new_image.width, max(s[3] for s in shown) * new_image.height
    if changed[0] < left - 3 or changed[1] < top - 3 or changed[2] > right + 3 or changed[3] > bottom + 3:
        raise verify()
    return old_image, new_image


# ---------------------------------------------------------------- command


def _run(cmd, mode):
    if not isinstance(cmd, dict):
        raise HighlightRefusal("OPERATION_REFUSED", "The highlight request is not valid.")
    path = cmd.get("path")
    expected = cmd.get("source_sha256")
    if mode not in ("info", "find") or expected is not None:
        if not isinstance(expected, str) or SHA256.fullmatch(expected) is None:
            raise HighlightRefusal("SOURCE_CHANGED", "Open a source revision before highlighting.")
    data, digest = _snapshot(path, expected)
    index = cmd.get("page_index")
    turn = _binder_rotation(cmd)
    images = cmd.get("include_images") is True and mode != "apply"
    with _open(data) as pdf:
        _eligible(pdf)
        count = len(pdf.pages)
        if type(index) is not int or not 0 <= index < count:
            raise HighlightRefusal("INVALID_SELECTION", "Choose a valid physical page.")
        page = pdf.pages[index]
        if PAGE_MARKER in page.obj or "/UserUnit" in page.obj:
            _unsupported("The page is a machine-read scan or uses unsupported units.")
        geom = _geometry(page.obj)
        if geom is None:
            _unsupported("The page has unsupported dimensions.")
        annots = page.obj.get("/Annots")
        if annots is not None:
            if not isinstance(annots, pikepdf.Array) or len(annots) >= MAX_ANNOTATIONS_PER_PAGE:
                _unsupported("The page's annotations cannot be extended safely.")
            if annots.is_indirect and sum(1 for other in pdf.pages
                                           if "/Annots" in other.obj and
                                           other.obj["/Annots"].objgen == annots.objgen) != 1:
                _unsupported("The page shares its annotation list with another page.")
        width, height = geom.display_size
        shown = (height, width) if turn in (90, 270) else (width, height)
        if not all(1 <= value <= 20_000 for value in shown):
            _unsupported("The page dimensions exceed the supported range.")
        result = dict(source_sha256=digest, page_count=count, page_index=index, rotation=geom.rotate,
                      binder_rotation=turn, crop_box=list(geom.crop), display_size=list(shown),
                      existing_annotations=0 if annots is None else len(annots))
        scale = min(2.0, 1400 / max(shown))
        words = _model(data, index, geom, scale)
        if images:
            result["before_png"] = _png(_render(data, index, scale, turn))
        if mode == "info":
            result.update(word_count=len(words), selectable_words=sum(1 for w in words if w["ok"]),
                          words=[{"i": w["i"], "t": w["t"][:MAX_WORD_CHARS], "box": _turned_box(w["box"], turn),
                                  "line": w["line"] + 1, "ok": w["ok"]} for w in words])
            return result
        if mode == "find":
            tokens = _tokens(cmd.get("query"))
            offset, limit = cmd.get("offset", 0), cmd.get("limit", MAX_MATCHES)
            if (type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= MAX_MATCHES):
                raise HighlightRefusal("INVALID_SELECTION", f"Ask for 1 to {MAX_MATCHES} matches at a time.")
            found = _occurrences(words, tokens)
            result.update(query=" ".join(cmd["query"].split()), total=len(found), offset=offset,
                          matches=[_match_row(words, turn, ordinal, len(found), found[ordinal],
                                              found[ordinal] + len(tokens) - 1)
                                   for ordinal in range(offset, min(len(found), offset + limit))],
                          truncated=offset + limit < len(found), word_count=len(words))
            return result
        plan = _plan(cmd, words, geom, turn, digest, index, data)
        if mode == "apply" and cmd.get("preview_id") != plan["token"]:
            raise HighlightRefusal("SOURCE_CHANGED", "Preview this exact highlight again before saving.")
        before_content = [_content_digests(item.obj) for item in pdf.pages]
        before = {"annotations": 0 if annots is None else len(annots), "had_annots": annots is not None,
                  "read": _read(data, digest, [index])["pages"][0]}
        if before["read"]["status"] != "ok":
            _unsupported("The page's existing comments cannot be read reliably.")
        had_file_id = "/ID" in pdf.trailer
        baseline = _serialized(pdf, comparison=True)
        note = appearance.make_text_highlight(
            pdf, {"quads": plan["boxes"], "color": plan["color"], "style": plan["style"], "bottom": plan["bottom"],
                  "author": plan["author"], "by": plan["by"],
                  "contents": plan["contents"]}, "highlight-" + plan["token"][:32])
        note[Name("/P")] = page.obj
        if annots is None:
            page.obj[Name("/Annots")] = Array([note])
        else:
            annots.append(note)
        candidate = _serialized(pdf)
    _, after = _verify(data, digest, candidate, baseline, index, geom, plan, before, scale, turn,
                       had_file_id, before_content)
    if images:
        result["after_png"] = _png(after)
    result.update(start_word=plan["start"], end_word=plan["end"], text=plan["text"], line=plan["line"],
                  line_count=len(plan["runs"]), rects=[_shown(geom, turn, *box) for box in plan["boxes"]],
                  context_before=plan["context_before"], context_after=plan["context_after"],
                  occurrence=plan["occurrence"], occurrences=plan["occurrences"], color=plan["color"],
                  style=plan["style"], author=plan["visible"], attribution=plan["by"], preview_id=plan["token"])
    if plan["contents"] is not None:
        result["contents"] = plan["contents"]
    if mode == "apply":
        try:
            result["output_path"] = publish_new_pdf(cmd.get("output_path"), candidate,
                                                    before_publish=lambda: _snapshot(path, digest))
        except FileExistsError:
            raise HighlightRefusal("OUTPUT_EXISTS", "Choose a new PDF filename.") from None
        except (HighlightRefusal, NoteRefusal):
            raise
        except (OSError, ValueError):
            raise HighlightRefusal("WRITE_FAILED", "The PDF copy could not be saved. Choose a writable folder "
                                                   "and a new PDF filename.") from None
        result["output_sha256"] = sha256(candidate).hexdigest()
    return result


def text_highlight(cmd, mode):
    """`mode` is "info", "find", "preview" or "apply"."""
    try:
        return _run(cmd, mode)
    except HighlightRefusal:
        raise
    except NoteRefusal as refusal:
        raise _translated(refusal) from None
    except (pikepdf.PdfError, pdfium.PdfiumError, TypeError, ValueError, RuntimeError, IndexError,
            KeyError, OSError, AttributeError, ArithmeticError, RecursionError, OverflowError):
        raise HighlightRefusal("UNSUPPORTED_PDF", "Choose an ordinary saved PDF.") from None
