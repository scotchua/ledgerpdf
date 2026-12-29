"""Page text with positions — what makes a binder addressable in words.

Without this an agent can place a tick at (0.72, 0.30) but has no idea what is
there, so every mark has to be positioned by a human. With it, "tie the repairs
figure on page 3" resolves to a word, and that word's center is already in the
coordinate space `place_mark` takes.

TWO COORDINATE SPACES, and they are not the same one:
  - pdfium's `get_charbox` reports **raw user space**, MediaBox origin, with
    page /Rotate NOT applied.
  - pdfium's `get_size` reports the **display** size, with /Rotate applied.
Dividing the first by the second looks right on an ordinary page and is wrong
on every rotated or CropBox-offset one. Verified against the hostile fixtures:
fixture_b page 0 draws its title at user-space (36, 840) under CropBox
[44,50,656,842], and pdfium reports x=36.99 — the crop origin is not
subtracted. So boxes go through `geometry.user_to_visual`, the same mapping the
marks use, and geometry comes from pikepdf via `geometry.page_geom` rather than
from pdfium, so text and marks cannot disagree about where a page's edges are.

Scanned pages carry no text layer and yield nothing. That is a true answer, not
a failure — see `has_text` on each page.
"""

from __future__ import annotations

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

import io
import re
from bisect import bisect_left
from collections import Counter
from ctypes import byref, c_uint

from . import ocr as ocr_backend
from .ocr_provenance import PAGE_MARKER, saved_ocr_backend
from . import documents, images, sheets
from .sources import as_imported, materialized_pdf_bytes
from .evidence_ink import _sign_word, numbers_with_ink, object_id
from .geometry import page_geom, user_to_visual
from .pdf_snapshot import read_pdf_snapshot
from .probe import sanitize_text

# A dense page runs a few thousand words. These bound one command's output well
# below the sidecar's 16 MB protocol ceiling; truncation is always reported
# rather than silently dropping the tail.
MAX_WORDS_PER_PAGE = 4000
MAX_WORDS_TOTAL = 20000
MAX_CHARS_PER_PAGE = 40000


def _is_break(ch: str) -> bool:
    return not ch.strip()


def _only_nonprinting_text(page) -> bool:
    """A third-party PDF writer may have discarded the provenance marker."""
    found = False
    for index, obj in enumerate(page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT], max_depth=16)):
        if pdfium_c.FPDFTextObj_GetTextRenderMode(obj) not in (3, 7):
            return False
        found = True
        if index >= 2047:
            break  # Unverified is conservative beyond this inspection limit.
    return found


def _painted_pdf_char(text_page, index: int, obj) -> bool:
    """Fail closed for a native glyph that does not paint on the page.

    This is only used by the private evidence-word extraction. Search and
    ordinary text reads intentionally retain the PDF's full searchable layer.
    """
    if not obj:
        return False
    mode = pdfium_c.FPDFTextObj_GetTextRenderMode(obj)
    if mode in (3, 7):  # invisible, clipping only
        return False
    if mode not in (0, 1, 2, 4, 5, 6):
        return False

    def alpha(get_color) -> int | None:
        red, green, blue, opacity = (c_uint() for _ in range(4))
        if not get_color(text_page.raw, index, byref(red), byref(green), byref(blue), byref(opacity)):
            return None
        return opacity.value

    fill = alpha(pdfium_c.FPDFText_GetFillColor) if mode in (0, 2, 4, 6) else 0
    stroke = alpha(pdfium_c.FPDFText_GetStrokeColor) if mode in (1, 2, 5, 6) else 0
    return bool(fill or stroke)


def _page_words(text_page, geom, limit: int, *, painted_only: bool = False,
                include_angle: bool = False, loose: bool = False) -> tuple[list[dict], bool]:
    """Group pdfium's characters into words carrying normalized visual boxes.

    `loose` asks pdfium for each font's line box (ascent to descent) instead of the glyph's own
    ink box, so every word of a line shares one height. Text highlights use it; the default is
    unchanged for every other caller.
    """
    words: list[dict] = []
    n = text_page.count_chars()
    if limit <= 0:
        # A batch may exhaust its word budget before this page. Distinguish a
        # real empty scan from unread native text so the caller can retry this
        # page without accidentally sending its text through OCR.
        return [], n > 0
    buf: list[str] = []
    box: list[float] | None = None  # nx0, ny0, nx1, ny1 (display space)
    ubox: list[float] | None = None  # ux0, uy0, ux1, uy1 (user space)
    fully_painted = True
    any_painted = False
    glyphs = []

    first_index = 0

    def flush() -> bool:
        """Close the pending word. Returns False once the limit is reached."""
        nonlocal buf, box, ubox, fully_painted, any_painted, glyphs
        if buf and box is not None:
            raw = sanitize_text("".join(buf)).strip()
            if raw:
                nx0, ny0, nx1, ny1 = box
                word = {
                    "t": raw,
                    # Center — directly usable as a mark's (nx, ny).
                    "nx": round((nx0 + nx1) / 2, 5),
                    "ny": round((ny0 + ny1) / 2, 5),
                    "box": [round(v, 5) for v in (nx0, ny0, nx1, ny1)],
                    # User-space anchor, for line assembly only. Stripped
                    # before the result leaves this module.
                    "_u": ubox,
                }
                if include_angle:
                    word["_angle"] = pdfium_c.FPDFText_GetCharAngle(text_page.raw, first_index)
                if painted_only:
                    word["_painted"] = fully_painted
                    word["_glyphs"] = glyphs
                    word["_mixed"] = any_painted and not fully_painted
                words.append(word)
        buf = []
        glyphs = []
        box = None
        ubox = None
        fully_painted = True
        any_painted = False
        return len(words) < limit

    for i in range(n):
        ch = text_page.get_text_range(i, 1)
        if not ch or _is_break(ch):
            if not flush():
                return words, True
            continue
        left, bottom, right, top = text_page.get_charbox(i, loose=True) if loose else text_page.get_charbox(i)
        # All four corners: at /Rotate 90/270 the axes swap, so transforming
        # only two corners would not bound the word.
        xs, ys = [], []
        for ux, uy in ((left, bottom), (right, bottom), (right, top), (left, top)):
            vx, vy = user_to_visual(geom, ux, uy)
            xs.append(vx)
            ys.append(vy)
        c = [min(xs), min(ys), max(xs), max(ys)]
        box = c if box is None else [
            min(box[0], c[0]), min(box[1], c[1]), max(box[2], c[2]), max(box[3], c[3])
        ]
        u = [min(left, right), min(bottom, top), max(left, right), max(bottom, top)]
        ubox = u if ubox is None else [
            min(ubox[0], u[0]), min(ubox[1], u[1]), max(ubox[2], u[2]), max(ubox[3], u[3])
        ]
        if include_angle and not buf:
            first_index = i
        buf.append(ch)
        if painted_only:
            obj = pdfium_c.FPDFText_GetTextObject(text_page.raw, i)
            paints = _painted_pdf_char(text_page, i, obj)
            glyphs.append((object_id(obj), c))
            fully_painted = fully_painted and paints
            any_painted = any_painted or paints

    truncated = not flush()
    return words, truncated


_AMOUNT = r"[£€$]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?"
_PLAIN_AMOUNT = re.compile(_AMOUNT)
_AMOUNT_THEN_CLOSE = re.compile(_AMOUNT + r"\)")
_OPEN_THEN_AMOUNT = re.compile(r"\(" + _AMOUNT)


def _signed_text(text: str, left: dict | None, right: dict | None) -> str | None:
    """The compact printed layout for a figure plus its separate sign tokens.

    Only the picker grammar's own negative layouts qualify: (amount) and
    amount-. Anything else, including a leading detached minus, a doubled sign,
    credit/debit words or a mismatched parenthesis, returns None.
    """
    opening = left["t"].strip() if left else None
    closing = right["t"].strip() if right else None
    if opening == "(" and closing == ")":
        return f"({text})" if _PLAIN_AMOUNT.fullmatch(text) else None
    if opening == "(" and closing is None:
        return f"({text}" if _AMOUNT_THEN_CLOSE.fullmatch(text) else None
    if opening is None and closing == ")":
        return f"{text})" if _OPEN_THEN_AMOUNT.fullmatch(text) else None
    if opening is None and closing == "-":
        return f"{text}-" if _PLAIN_AMOUNT.fullmatch(text) else None
    return None


def _figure_links(words: list[dict]) -> tuple[set[int], dict[int, tuple[str, list[dict]]]]:
    """Decide which numeric tokens are whole figures, and which signs are theirs.

    Search every raw word, including nonpainting neighbors, in original PDF
    coordinates. Horizontal indexing and a per-word cap keep dense pages
    bounded; an overfull neighborhood is ineligible rather than guessed.

    A separate sign is attached only when it is the nearest word on its side of
    exactly one figure, within one and a half text heights, and forms a supported negative
    layout: "(" before and/or ")" after, or a trailing "-". A sign claimed by
    two figures, a leading detached minus, CR/DR or any other sign-like word,
    a trailing minus with a word crowding its far side, and any sign-like word
    near a figure that belongs to no figure are all declined. A sign beside a
    different figure farther along the row is left to that figure.

    Returns the ineligible figures and, for each accepted separated figure, its
    compact signed text with the sign tokens that must also be proven as ink.
    """
    indexed = sorted(words, key=lambda word: word["_u"][0])
    lefts = [word["_u"][0] for word in indexed]
    widest = max((word["_u"][2] - word["_u"][0] for word in indexed), default=0)
    bad: set[int] = set()

    def figure_fragment(token: str) -> bool:
        return any(char.isdigit() for char in token) and all(
            char.isdigit() or char in ",.$£€¥()+-−" for char in token)

    figures = [word for word in words if any(char.isdigit() for char in word["t"])]
    near: dict[int, list[tuple[dict, float, str]]] = {}
    reach_of: dict[int, float] = {}
    nearest: dict[tuple[int, str], tuple[dict, float]] = {}
    for word in figures:
        x0, y0, x1, y1 = word["_u"]
        height = max(y1 - y0, 1)
        radius = max(32, height * 3)
        reach_of[id(word)] = max(6.0, 1.5 * height)
        # Indexing by left edge alone misses a long prior token whose right
        # edge sits immediately beside this figure's first glyph.
        start = bisect_left(lefts, x0 - radius - widest)
        inspected = 0
        neighbors: list[tuple[dict, float, str]] = []
        for index in range(start, len(indexed)):
            other = indexed[index]
            if other["_u"][0] > x1 + radius:
                break
            if other is word:
                continue
            inspected += 1
            if inspected > 256:
                bad.add(id(word))
                break
            ox0, oy0, ox1, oy1 = other["_u"]
            other_height = max(oy1 - oy0, 1)
            if min(y1, oy1) - max(y0, oy0) < 0.4 * min(height, other_height):
                continue
            gap = max(ox0 - x1, x0 - ox1)
            if gap < 0:
                continue
            if figure_fragment(word["t"]) and figure_fragment(other["t"]) and \
                    gap <= max(2, 1.5 * max(height, other_height)):
                bad.add(id(word))
            if gap <= radius:
                neighbors.append((other, gap, "L" if ox1 <= x0 else "R"))
        near[id(word)] = neighbors
        for side in "LR":
            ranked = sorted((gap, index) for index, (_, gap, where) in enumerate(neighbors) if where == side)
            if ranked:
                nearest[id(word), side] = (neighbors[ranked[0][1]][0], ranked[0][0])
                if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < 0.01:
                    bad.add(id(word))  # two words equally beside it

    # A sign token is "owned" by each figure it is the nearest word to, within
    # reach, and in a position that sign could play for that figure.
    owners: dict[int, set[int]] = {}
    for word in figures:
        for side in "LR":
            found = nearest.get((id(word), side))
            if not found or found[1] > reach_of[id(word)] or not _sign_word(found[0]["t"]):
                continue
            token = found[0]["t"].strip()
            if (side == "L" and token == ")") or (side == "R" and token == "("):
                continue  # the far partner of another figure's parentheses
            owners.setdefault(id(found[0]), set()).add(id(word))

    def crowded_beyond(sign: dict, reach: float) -> bool:
        x0, y0, x1, y1 = sign["_u"]
        height = max(y1 - y0, 1)
        for index in range(bisect_left(lefts, x0), len(indexed)):
            other = indexed[index]
            if other["_u"][0] > x1 + reach:
                break
            if other is sign:
                continue
            ox0, oy0, ox1, oy1 = other["_u"]
            if min(y1, oy1) - max(y0, oy0) < 0.4 * min(height, max(oy1 - oy0, 1)):
                continue
            if ox0 - x1 <= reach:
                return True
        return False

    links: dict[int, tuple[str, list[dict]]] = {}
    for word in figures:
        if id(word) in bad:
            continue
        claims: dict[str, dict] = {}
        declined = False
        for other, _gap, side in near[id(word)]:
            if not _sign_word(other["t"]):
                continue
            token = other["t"].strip()
            sign_owners = owners.get(id(other), set())
            if id(word) in sign_owners:
                if len(sign_owners) > 1:
                    declined = True
                elif side == "L" and token == "(":
                    claims["L"] = other
                elif side == "R" and token in (")", "-"):
                    claims["R"] = other
                else:
                    declined = True
            elif not sign_owners:
                declined = True  # a sign-like word that belongs to no figure
            if declined:
                break
        if not declined and claims:
            composed = _signed_text(word["t"], claims.get("L"), claims.get("R"))
            right = claims.get("R")
            if composed is None or (right is not None and right["t"].strip() == "-" and
                                    crowded_beyond(right, reach_of[id(word)])):
                declined = True
            else:
                links[id(word)] = (composed, [claims[side] for side in "LR" if side in claims])
        if declined:
            bad.add(id(word))
    return bad, links


def _signed_figure(word: dict, link: tuple[str, list[dict]], counts: Counter) -> dict:
    """One word spanning only the printed sign tokens and the amount.

    `t` is the compact layout of exactly those verified tokens. `amount` keeps
    the bare amount's own text and box, which is what a plain search hit names.
    """
    text, signs = link
    parts = [*signs, word]
    box = [min(p["box"][0] for p in parts), min(p["box"][1] for p in parts),
           max(p["box"][2] for p in parts), max(p["box"][3] for p in parts)]
    user = [min(p["_u"][0] for p in parts), min(p["_u"][1] for p in parts),
            max(p["_u"][2] for p in parts), max(p["_u"][3] for p in parts)]
    figure = dict(word)
    figure.update({
        "t": text,
        "nx": round((box[0] + box[2]) / 2, 5),
        "ny": round((box[1] + box[3]) / 2, 5),
        "box": box,
        "_u": user,
        "amount": {"t": word["t"], "box": list(word["box"])},
        "rawOccurrenceCount": max(counts[p["t"], tuple(p["box"])] for p in parts),
    })
    return figure


def _validated_words(page, words: list[dict]) -> list[dict]:
    """Drop nonpainting words and numeric fragments touching a mixed word.

    PDFium may insert synthetic line breaks inside one text-showing sequence
    on a rotated sheet. A painted "12" can then sit immediately beside a
    mixed "345" (hidden 3, painted 45). Neither is a whole printed figure.
    Overlapping physical text objects are declined even if PDFium collapsed
    multiple native glyphs into one raw extraction occurrence.

    A figure with separate, unambiguous parenthesis or trailing-minus tokens is
    returned as one signed word, but only when those tokens are painted ink too.
    """
    mixed = [w for w in words if w["_mixed"] and any(c.isdigit() for c in w["t"])]
    declined, links = _figure_links(words)
    counts = Counter((w["t"], tuple(w["box"])) for w in words)
    painted = {id(w) for w in words if w["_painted"]}
    claimed = {id(sign) for _, signs in links.values() for sign in signs}
    verified = numbers_with_ink(page, [w for w in words if w["_painted"] and id(w) not in declined],
                                signs_vetted=True, sign_ids=claimed)
    kept = []
    consumed: set[int] = set()
    for word in words:
        if not word["_painted"]:
            continue
        ux0, uy0, ux1, uy1 = word["_u"]
        height = max(uy1 - uy0, 1)
        touches_mixed = False
        link = None
        if any(c.isdigit() for c in word["t"]):
            if id(word) in declined:
                continue
            if id(word) not in verified:
                continue
            link = links.get(id(word))
            if link and not all(id(sign) in painted and id(sign) in verified for sign in link[1]):
                continue
            for other in mixed:
                ox0, oy0, ox1, oy1 = other["_u"]
                overlap = min(uy1, oy1) - max(uy0, oy0)
                gap = max(ox0 - ux1, ux0 - ox1)
                if overlap > 0.5 * min(height, max(oy1 - oy0, 1)) and 0 <= gap <= max(2, height * 0.25):
                    touches_mixed = True
                    break
        if not touches_mixed:
            word.pop("_painted", None)
            word.pop("_mixed", None)
            word.pop("_glyphs", None)
            word["rawOccurrenceCount"] = counts[word["t"], tuple(word["box"])]
            if link:
                consumed.update(id(sign) for sign in link[1])
                word = _signed_figure(word, link, counts)
            kept.append(word)
    return [word for word in kept if id(word) not in consumed]


def _lines_from_words(words: list[dict]) -> str:
    """Rebuild readable lines from positioned words.

    pdfium concatenates text-showing operations with no separator, so a tax
    form comes back as "...84,200.002b Taxable interest..." — two different
    amounts welded together, which is exactly the kind of thing a model would
    misread as one figure. The words know where they are, so let position do
    the work.

    Grouping happens in **user** space, not display space. Text baselines are
    horizontal in user space whichever way /Rotate turns the sheet, so a
    rotated page's lines stay intact; grouping by the displayed ny instead
    reads a /Rotate 90 page in vertical stripes and welds unrelated lines
    together ("Agrees 1099-MISC / to / Form box 3").
    """
    if not words:
        return ""
    heights = sorted(abs(w["_u"][3] - w["_u"][1]) for w in words)
    median_h = heights[len(heights) // 2]
    tol = max(median_h * 0.6, 1.0)  # user-space points

    # Grouped by the box TOP, not its bottom. A descender drops the bottom of
    # "operating" ~2.6pt below its neighbours — past the tolerance — so a single
    # spreadsheet row split into two lines and read as two records. Ascenders
    # move the top by only ~1.2pt, comfortably inside it.
    #
    # y increases upward in user space, so descending top is reading order.
    ordered = sorted(words, key=lambda w: (-w["_u"][3], w["_u"][0]))
    lines: list[list[dict]] = []
    anchor = None
    for w in ordered:
        y = w["_u"][3]
        if anchor is None or abs(y - anchor) > tol:
            lines.append([w])
            anchor = y
        else:
            lines[-1].append(w)
    body = []
    for row_index, line in enumerate(lines):
        reading_order = sorted(line, key=lambda word: word["_u"][0])
        row = " ".join(word["t"] for word in reading_order)
        body.append(row)
        for word_index, word in enumerate(reading_order):
            word["r"] = row_index
            word["ro"] = word_index
            if any(ch.isdigit() for ch in word["t"]):
                word["row"] = row[:320]
    return "\n".join(body)


def extract_text(spec: dict) -> dict:
    """Page text, held to the imported bytes when `imported_sha256` names them."""
    with as_imported(spec["path"], spec.get("imported_sha256")) as path:
        return _extract_text({**spec, "path": path})


def _extract_text(spec: dict) -> dict:
    """`{"cmd":"text","path":...,"pages":[0,2],"words":true}` -> page text.

    `pages` is optional and indexes the source document; omitting it reads the
    whole file. `words` defaults to true — set it false for reading only, which
    is much smaller on the wire.
    """
    path = spec["path"]
    want_words = spec.get("words", True)
    wanted = spec.get("pages")
    # OCR is opt-in: it is slow, and it is a guess. Never implicit.
    want_ocr = spec.get("ocr", False)
    painted_only = spec.get("validated_pdf_words") is True

    out_pages: list[dict] = []
    budget = MAX_WORDS_TOTAL

    # Read the same rendered pages the desktop displays, including the margins
    # and EXIF orientation of an imported receipt photo.
    source: object = path
    if sheets.is_sheet(path) or documents.is_doc(path) or images.is_image(path):
        if spec.get("expected_sha256") is not None:
            raise ValueError("Native PDF evidence verification requires a PDF source.")
        source = materialized_pdf_bytes(path)
    elif painted_only or spec.get("expected_sha256") is not None:
        # Both PDF readers and the visual ink check operate on the bytes whose
        # digest the binder recorded, including if a path changes mid-read.
        source, digest = read_pdf_snapshot(path, operation="Figure verification")
        expected = spec.get("expected_sha256")
        if expected is not None and (not isinstance(expected, str) or
                                     digest != expected.lower()):
            raise ValueError("The selected PDF changed. Select the figure again.")

    with pikepdf.open(io.BytesIO(source) if isinstance(source, bytes) else source) as pdf:
        n_pages = len(pdf.pages)
        indices = (
            [i for i in wanted if 0 <= i < n_pages]
            if isinstance(wanted, list)
            else list(range(n_pages))
        )
        geoms = {i: page_geom(pdf.pages[i].obj) for i in indices}
        # A saved OCR layer can be read without running recognition again.
        # The marker only lowers trust. Even a malformed marker must never
        # turn machine-estimated digits into a verified printed figure.
        saved_ocr = {i: saved_ocr_backend(pdf.pages[i].obj) for i in indices
                     if PAGE_MARKER in pdf.pages[i].obj}

    doc = pdfium.PdfDocument(source)
    try:
        if painted_only:
            doc.init_forms()
        for i in indices:
            page = doc[i]
            text_page = page.get_textpage()
            try:
                # Words are always computed — the readable text is rebuilt from
                # their positions — and only returned when asked for.
                limit = min(MAX_WORDS_PER_PAGE, max(budget, 0))
                if painted_only and i in saved_ocr:
                    words, truncated = [], False
                elif painted_only and text_page.count_chars() > 50000:
                    words, truncated = [], True
                else:
                    words, truncated = _page_words(text_page, geoms[i], limit, painted_only=painted_only)
                budget -= len(words)
                if painted_only:
                    words = _validated_words(page, words)
                body = _lines_from_words(words)
                for w in words:
                    w.pop("_u", None)
                clipped = len(body) > MAX_CHARS_PER_PAGE
                entry: dict = {
                    "index": i,
                    # The source page's own /Rotate (0/90/180/270), read from the
                    # same bytes as the words. Word coordinates already include it;
                    # a caller needs it to recover the printed row/column frame.
                    "source_rotate": geoms[i].rotate,
                    "text": body[:MAX_CHARS_PER_PAGE],
                    "has_text": bool(body.strip()) or (not words and truncated),
                    # Where the reading came from. "pdf" is the document's own
                    # text; its character map may still misdescribe visible
                    # glyphs. "ocr" is a machine reading of a picture and can
                    # also be wrong. A caller must never have to guess which.
                    "source": "pdf" if body.strip() or (not words and truncated) else "none",
                }
                if clipped:
                    entry["text_truncated"] = True
                if i in saved_ocr and entry["has_text"]:
                    entry["source"] = "ocr"
                    entry["ocr_layer_saved"] = True
                    if saved_ocr[i]:
                        entry["ocr_engine"] = saved_ocr[i]
                elif not painted_only and entry["has_text"] and _only_nonprinting_text(page):
                    # Classification of an unknown producer carries no claim
                    # that the invisible words came from OCR or match the ink.
                    entry["source"] = "unverified"

                # Only a page with NO text layer is an OCR candidate. OCR would
                # not independently authenticate embedded character mappings.
                if want_ocr and not painted_only and not entry["has_text"] and not truncated:
                    read, problem, engine = ocr_backend.ocr_page(page)
                    if engine:
                        entry["ocr_engine"] = engine
                    if problem:
                        entry["ocr_error"] = problem
                    elif read:
                        words = read
                        body = ocr_backend.ocr_lines(read)
                        entry["text"] = body[:MAX_CHARS_PER_PAGE]
                        entry["has_text"] = True
                        entry["source"] = "ocr"
                        confs = [w["conf"] for w in read if "conf" in w]
                        if confs:
                            entry["ocr_confidence"] = round(sum(confs) / len(confs), 1)
                            entry["ocr_min_confidence"] = round(min(confs), 1)

                if want_words:
                    entry["words"] = words
                if truncated:
                    entry["words_truncated"] = True
                out_pages.append(entry)
            finally:
                text_page.close()
    finally:
        doc.close()

    scanned = [p["index"] for p in out_pages if not p["has_text"]]
    return {
        "pages": out_pages,
        "ocr_available": ocr_backend.available(),
        "ocr_engine": ocr_backend.engine_name(),
        # Named so a caller cannot mistake "this page is a scan" for "extraction
        # failed" — the distinction decides whether OCR is the missing piece.
        "pages_without_text": scanned,
    }
