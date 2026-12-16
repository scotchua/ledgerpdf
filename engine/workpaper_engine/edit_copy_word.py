"""Original-font same-length correction of the final lowercase word of an embedded text run.

This is the word-sized sibling of edit_copy_digit and just as narrow. A run qualifies
only when the page's own drawing instructions, decoded through the font's own
single-byte /ToUnicode map, and PDFium's actual text objects agree on its text, place,
size and font program. The run must be one ordinary horizontal Tj/TJ in the verified
regular LiberationSans subset, and its last space-delimited word must be lowercase
ASCII letters.

A replacement keeps the letter count and every other character. Each letter that
changes must, in this font, have exactly one single-byte code both before and after,
a glyph whose outline and hmtx advance equal the same letter of a trusted local
LiberationSans program (edit_copy_glyphs), and the very same /Widths advance as the
letter it replaces. The replacement letters are therefore ones the subset already
embeds (for example from another word on the page). Nothing is reflowed, drawn over or
regenerated: only the bytes of the changed letters in string operands of one drawing
instruction change in a newly owned page Contents stream. Existing TJ adjustments, the
font program, the clip, matrices, colors and every other object are the source's own,
and every glyph origin on the page must stay where it was. The finished copy is
reopened and must prove all of that again, including original and edited renders:
the unchanged prefix and every pixel outside the selected word must be identical.

Each changed letter must also paint ink of its own, proven alone on the original page and on
the edited page: an evidence copy omits just that letter and leaves its /Widths advance behind
as a TJ adjustment, every other glyph origin is checked to be unmoved, and the render
difference must show ink in that letter's own box. A neighbor's ink never proves a letter; a
letter hidden by matching ink behind it, or whose spacing cannot be kept, is refused.

Fit-qualified width change. A line that has a disjoint right neighbor on the same baseline, with
measured clear space to it, may also respell the word with proven letters of a different advance.
Nothing about the request supplies a width: each glyph origin is predicted from the font's own
/Widths and the run's retained TJ numbers, each ink extent from the embedded glyph's own outline
box, and the edit is refused unless the replacement keeps measured clear space up to the neighbor
and the page edge, nothing else lies where the word would sweep (earlier or later in paint
order), and the original and edited renders agree with those predictions. Every glyph before the
first changed letter stays put, every later glyph of the run moves by exactly the predicted
amount, and every other pixel of the page, including the neighbor and any duplicate line, is
identical. Lines without that evidence keep only the equal-advance option above.

Length change. On a fit-qualified line whose final word sits wholly inside the run's last string
(no TJ number inside the word or after it), the word may also be respelled with a different number
of letters: any lowercase word of at least one letter. The leading letters the old and new words
share stay byte for byte, and when none is shared the whole word is replaced. Everything before the
word (every earlier byte and every TJ number) stays exactly as it was, so the prefix and its spacing
are intact. Every inserted letter is a proven, single-code letter of the very same subset with a known
outline box, taken from the subset's own embedded glyphs; every removed letter, and every letter that
is inserted, must have painted ink of its own. The predicted pen end and ink extent, the clear space to
the neighbor and the page edge, the sweep band and the clip are re-proven as for a width change, and
the saved page must show the new word at the predicted origins, the old tail gone, the characters after
the run shifted by exactly the change in count and unmoved, and every pixel outside the new word equal
to the source page drawn without the word. Any run that does not meet every condition keeps the
same-length options and the old refusal.

Initial capital. On a fit-qualified line, and only there, the final word may also have just its
initial letter capitalized (rate to Rate) when the font's own subset provably embeds that one
capital: exactly one code is labeled with it, and its outline, advance and /Widths entry equal the
same capital of the trusted local reference, with a known outline box. The rest of the word is
byte for byte the same and no other case, letter or length changes. The capital's width differs from
the lowercase letter's, so it takes the whole fit proof above (predicted origins, ink extents, clear
space, sweep band, pixel-identical neighbor and duplicates, own ink); a missing or ambiguous capital,
any other case change and any unsafe spacing keep the refusal. The edited run's word is no longer
all lowercase, so it is not offered again; exact restore is the way back.

Inner words. A run that is already offered for its final word may also offer each other lowercase
ASCII word with an ordinary space on both sides, as its own target listed after every final-word
target (so their ids, features and order are unchanged). The run must be printable ASCII, so the
target's wordStart and wordEnd (zero-based, end exclusive) index its whole text the same way in any
language. The replacement is still the whole run's text; the offsets are bound to the target id
when it is listed and are never taken from a request. Only the equal-advance option exists for an
inner word: the same letter count, every character before and after the word exactly as it was,
lowercase letters only, and each changed letter a proven single-code letter with exactly the same
/Widths and hmtx advance. No width, length, capital, deletion or substitution change is offered or
accepted. Every isolation render that hides one or all of the word's letters leaves each hidden
letter's advance behind as a TJ number, and every other glyph origin on the page must be proven
unmoved there. The source and the edited page, each drawn without the word, must be pixel-identical,
so the text on both sides of the word is proven unchanged, as are the run's beginning and its end.

Font substitution stays the separate, explicit choice. Digits stay in edit_copy_digit.
"""
from __future__ import annotations

from hashlib import sha256
from decimal import Decimal
from io import BytesIO
from itertools import islice
import json
import math
import re
import ctypes

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import ImageChops

from . import edit_copy as core
from . import edit_copy_digit as digit
from . import edit_copy_glyphs as glyphs
from .geometry import page_geom

ORIGINAL_FONT_WORD = "original-font-final-word"
ORIGINAL_FONT_WORD_FIT = "original-font-final-word-fit"
ORIGINAL_FONT_WORD_LENGTH = "original-font-final-word-length"
ORIGINAL_FONT_INNER_WORD = "original-font-inner-word"
MAX_INNER_TARGETS = 500
MIN_CLEAR = 6.0
MODEL_TOLERANCE = .05
EXTENT_PAD_PX = 3
CLEAR_SLACK_PX = 2
MAX_CONTROLS = 8
MAX_BAND_OBJECTS = 64
MAX_WORD = 32
MAX_PAGE_OBJECTS = 20_000
MAX_PAGE_CHARS = 20_000
PAIR_BUDGET = 4_000_000
INK_MARGIN = 4.0
ORIGIN_TOLERANCE = .01
LOWER = glyphs.LETTERS
UPPER = glyphs.CAPITALS
_FINAL_WORD = re.compile(r"(?:^|(?<= ))[a-z]+$")
_INNER_WORD = re.compile(r"(?<= )[a-z]+(?= )")
_STALE = "The source drawing instruction changed. List targets again."
_INNER_ONLY = ("Replace only the selected lowercase word of this run, with the same number of letters; "
               "every character before and after it must stay exactly as it is.")


def _letters(info: dict, verified: dict[int, int]) -> dict[str, tuple[int, float, int]]:
    """Each lowercase letter with exactly one code that is proven: (code, /Widths advance, hmtx advance)."""
    found = {}
    first, last = info["first"], info["last"]
    for letter in LOWER:
        codes = info["by_char"].get(letter)
        if not codes or len(codes) != 1:
            continue
        code = codes[0]
        if code not in verified or not first <= code <= last:
            continue
        width = info["widths"][code - first]
        if width <= 0:
            continue
        found[letter] = (code, width, verified[code])
    return found


def _capitals(info: dict, verified: dict[int, int]) -> dict[str, tuple[int, float, int]]:
    """Each capital with exactly one labeled code that is proven: (code, /Widths advance, hmtx advance).

    Kept apart from the lowercase letters, so no same-advance or length option can ever use one.
    """
    found = {}
    first, last = info["first"], info["last"]
    for capital in UPPER:
        codes = info["by_char"].get(capital)
        if not codes or len(codes) != 1:
            continue
        code = codes[0]
        if code not in verified or not first <= code <= last:
            continue
        width = info["widths"][code - first]
        if width <= 0:
            continue
        found[capital] = (code, width, verified[code])
    return found


def _initial_capital(info: dict, slots: list[dict]) -> str | None:
    """The capital the word's first letter may become, or None.

    The first letter must be its own proven lowercase letter, and its capital must be proven, unique and
    have a known outline box. Whether the line can absorb the wider glyph is decided by the fit proof.
    """
    boxes = info.get("boxes") or {}
    if not slots or not boxes:
        return None
    first = slots[0]
    known = info["letters"].get(first["letter"])
    if known is None or known[0] != first["code"] or first["code"] not in boxes:
        return None
    capital = first["letter"].upper()
    entry = (info.get("capitals") or {}).get(capital)
    if entry is None or entry[0] not in boxes or entry[0] == first["code"]:
        return None
    return capital


def _alternatives(letters: dict, letter: str) -> list[str]:
    """Other proven letters with exactly the same /Widths and hmtx advance."""
    here = letters.get(letter)
    if here is None:
        return []
    return sorted(other for other, (_, width, advance) in letters.items()
                  if other != letter and width == here[1] and advance == here[2])


def _wider_or_narrower(info: dict, letter: str) -> list[str]:
    """Other proven letters whose /Widths advance differs, each with a known outline box.

    Only offered where the line also proves it can absorb the change (see _fit_evidence).
    """
    here = info["letters"].get(letter)
    boxes = info.get("boxes") or {}
    if here is None or here[0] not in boxes:
        return []
    return sorted(other for other, (code, width, _) in info["letters"].items()
                  if other != letter and width != here[1] and code in boxes)


def _plan(data: bytes, page_index: int) -> dict | None:
    """Page drawing facts plus the admitted fonts the page's text runs actually use."""
    with pikepdf.open(BytesIO(data)) as pdf:
        page_obj = pdf.pages[page_index].obj
        geom = page_geom(page_obj)
        if geom.rotate != 0:
            return None
        stream = digit._page_stream(page_obj)
        if stream is None:
            return None
        scanned = digit._scan(list(pikepdf.parse_content_stream(stream)), geom)
        if scanned is None or not scanned["entries"]:
            return None
        resources = core._effective_resources(page_obj)
        fonts = resources.get(Name("/Font")) if isinstance(resources, Dictionary) else None
        if not isinstance(fonts, Dictionary) or len(fonts) > 512:
            return None
        infos = {}
        for name in sorted({entry["font"] for entry in scanned["entries"]}):
            font = fonts.get(name)
            info = digit._font_info(font) if isinstance(font, Dictionary) else None
            if info is not None:
                infos[name] = info
        if not infos:
            return None
        admitted = core._substitution_fonts(data, page_index)
        usable = {}
        for name, info in infos.items():
            entry = admitted.get(info["full"].split("+", 1)[1])
            if (entry is None or entry[0] != info["full"] or entry[2] != "regular" or
                    entry[3] != core.SUBSET_GROUP_SOURCE):
                continue
            program = digit._font_program(fonts.get(name), entry[1])
            if program is None:
                continue
            # The label is not proof: each letter code must draw the real letter outline.
            letter_codes = {code: char for code, char in info["codes"].items() if char in LOWER}
            verified = glyphs.verified_letter_codes(program, letter_codes, info["first"], info["widths"])
            letters = _letters(info, verified)
            if letters:
                # A capital is proven the same way, from its own reference table, for the initial letter only.
                capital_codes = {code: char for code, char in info["codes"].items() if char in UPPER}
                capitals = _capitals(info, glyphs.verified_capital_codes(
                    program, capital_codes, info["first"], info["widths"]))
                # Outline boxes come from the same proven glyphs, for the fit-qualified option only.
                boxes = glyphs.glyph_boxes(program, [code for code, _, _ in letters.values()] +
                                           [code for code, _, _ in capitals.values()])
                usable[name] = {**info, "digest": entry[1], "letters": letters, "boxes": boxes,
                                "capitals": capitals}
    return {"entries": scanned["entries"], "clip": scanned["clip"], "fonts": usable, "admitted": admitted}


def _decode(entry: dict, info: dict) -> dict | None:
    """The run's text, its final lowercase word, the byte slot of each word letter, and the
    proven alternatives for each distinct word letter. None unless something is offered."""
    mapping = info["codes"]
    strings = entry["strings"]
    codes = b"".join(data for _, data in strings)
    if not codes or any(code not in mapping or not info["first"] <= code <= info["last"] for code in codes):
        return None
    text = "".join(mapping[code] for code in codes)
    if len(text) > 256 or text != text.strip() or not text.isprintable():
        return None
    found = _FINAL_WORD.search(text)
    if found is None:
        return None
    word = found.group(0)
    if not 1 <= len(word) <= MAX_WORD:
        return None
    start = len(text) - len(word)
    slots = []
    cursor = 0
    for position, data in strings:
        for offset, code in enumerate(data):
            if cursor >= start:
                slots.append({"string_pos": position, "offset": offset, "code": code, "letter": text[cursor]})
            cursor += 1
    if len(slots) != len(word):
        return None
    alternatives = {}
    different = {}
    for letter in sorted(set(word)):
        known = info["letters"].get(letter)
        # The run's own code must be that letter's one proven code.
        if known is None or known[0] != next(s["code"] for s in slots if s["letter"] == letter):
            continue
        options = _alternatives(info["letters"], letter)
        if options:
            alternatives[letter] = options
        other = _wider_or_narrower(info, letter)
        if other:
            different[letter] = other
    appendable = _appendable(entry, info, slots)
    capital = _initial_capital(info, slots)
    if not alternatives and not different and not appendable and capital is None:
        return None
    return {"text": text, "word": word, "start": start, "slots": slots, "alternatives": alternatives,
            "different": different, "appendable": appendable, "capital": capital}


def _appendable(entry: dict, info: dict, slots: list[dict]) -> list[str]:
    """Letters that may be appended to the word, or [] when the run cannot take a length change.

    The whole word must sit in the run's last string, which must be the run's last shown item (no TJ
    number inside the word or after it), and every word letter must be a proven letter with its own
    code and a known outline box. Appended letters are proven single-code letters with a known box.
    """
    shape, strings = entry["shape"], entry["strings"]
    boxes = info.get("boxes") or {}
    if not slots or not strings or not boxes or not shape or not isinstance(shape[-1], bytes) or not shape[-1]:
        return []
    last = strings[-1][0]
    if any(slot["string_pos"] != last for slot in slots):
        return []
    # The word is the trailing bytes of that string, one consecutive byte per letter.
    offsets = [slot["offset"] for slot in slots]
    if offsets != list(range(len(shape[-1]) - len(slots), len(shape[-1]))):
        return []
    for slot in slots:
        known = info["letters"].get(slot["letter"])
        if known is None or known[0] != slot["code"] or slot["code"] not in boxes:
            return []
    return sorted(letter for letter, (code, _, _) in info["letters"].items() if code in boxes)


def _operator_text(entry: dict, info: dict | None) -> str | None:
    return digit._operator_text(entry, info)


def _box_ok(box) -> bool:
    return all(math.isfinite(v) for v in box) and box[0] < box[2] and box[1] < box[3]


def discover(data: bytes, page_index: int, source_hash: str, page, textpage, geom) -> list[tuple[dict, dict]]:
    """Replace-only final-word choices for the open page. Fails closed, never raises."""
    try:
        return _discover(data, page_index, source_hash, page, textpage, geom)
    except Exception:
        return []


def _discover(data, page_index, source_hash, page, textpage, geom) -> list[tuple[dict, dict]]:
    plan = _plan(data, page_index)
    if plan is None or not plan["fonts"] or len(plan["entries"]) > core.MAX_PAGE_TEXT_OBJECTS:
        return []
    entries = plan["entries"]
    everything = list(islice(page.get_objects(max_depth=1), MAX_PAGE_OBJECTS + 1))
    if len(everything) > MAX_PAGE_OBJECTS:
        return []
    kinds = [raw.FPDFPageObj_GetType(obj) for obj in everything]
    text_positions = [i for i, kind in enumerate(kinds) if kind == raw.FPDF_PAGEOBJ_TEXT]
    if len(text_positions) != len(entries):
        return []
    objects = [everything[i] for i in text_positions]
    texts, rects, bounds_of, rows = [], [], [], []
    for entry, obj in zip(entries, objects):
        # The drawing instruction and PDFium's object must agree on place and size.
        matrix = obj.get_matrix()
        if (abs(matrix.e - entry["x"]) > .01 or abs(matrix.f - entry["y"]) > .01 or
                abs(obj.get_font_size() - entry["size"]) > .001):
            return []
        value = core._text_of(obj, textpage)
        bounds = obj.get_bounds()
        texts.append(" ".join(value.split()))
        bounds_of.append(bounds)
        rects.append(core._rect(geom, bounds))
        if value.strip():
            rows.append((value, bounds))
    prelim = []
    operator_text = []
    for ordinal, (entry, obj) in enumerate(zip(entries, objects)):
        info = plan["fonts"].get(entry["font"])
        operator_text.append(_operator_text(entry, info))
        decoded = _decode(entry, info) if info is not None else None
        if decoded is not None:
            prelim.append((ordinal, entry, obj, info, decoded))
    if not prelim or len(prelim) * len(everything) > PAIR_BUDGET:
        return []
    pointers = {ordinal: digit._pointer(obj) for ordinal, _, obj, _, _ in prelim}
    if any(pointer is None for pointer in pointers.values()):
        return []
    ownership = core._text_ownership(textpage, set(pointers.values()))
    if ownership is None:
        return []
    owned, _ = ownership
    all_bounds = []
    for obj in everything:
        try:
            all_bounds.append(tuple(obj.get_bounds()))
        except Exception:
            all_bounds.append(None)
    position_of = {digit._pointer(obj): i for i, obj in enumerate(everything)}
    font_cache: dict[int, str | None] = {}
    found = []
    inner: list[tuple[dict, dict]] = []
    for ordinal, entry, obj, info, decoded in prelim:
        text, word, start = decoded["text"], decoded["word"], decoded["start"]
        eligible, source = core._eligible(obj, geom, plan["admitted"], font_cache)
        if (not eligible or source is None or source[0] != info["full"] or source[1] != "regular" or
                source[2] != core.SUBSET_GROUP_SOURCE or
                core._text_of(obj, textpage).rstrip(" ") != text):
            continue
        indexes = digit._own_chars(textpage, owned, pointers[ordinal], text)
        if indexes is None or textpage.get_text_range(indexes[start], len(word)) != word:
            continue
        word_indexes = indexes[start:]
        boxes = [tuple(textpage.get_charbox(i)) for i in word_indexes]
        if not all(_box_ok(b) for b in boxes):
            continue
        box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
               max(b[2] for b in boxes), max(b[3] for b in boxes))
        bounds = tuple(bounds_of[ordinal])
        if (box[0] < bounds[0] - .5 or box[2] > bounds[2] + .5 or
                box[1] < bounds[1] - .5 or box[3] > bounds[3] + .5):
            continue
        prefix_boxes = []
        for i in indexes[:start]:
            if textpage.get_text_range(i, 1).strip():
                prefix = tuple(textpage.get_charbox(i))
                if _box_ok(prefix):
                    prefix_boxes.append(prefix)
        prefix_box = ((min(b[0] for b in prefix_boxes), min(b[1] for b in prefix_boxes),
                       max(b[2] for b in prefix_boxes), max(b[3] for b in prefix_boxes))
                      if prefix_boxes else None)
        if plan["clip"] is not None and not (digit._inside(bounds, plan["clip"], INK_MARGIN) and
                                             digit._inside(box, plan["clip"], INK_MARGIN)):
            continue
        # Same drawing at the same place twice cannot be told apart: refuse both. PDFium may
        # extract nothing from the second one, so compare the operators, not its string.
        if any(other != ordinal and
               ((texts[other] == texts[ordinal] and
                 all(abs(a - b) <= .0005 for a, b in zip(rects[other], rects[ordinal]))) or
                digit._coincident(entries, rects, operator_text, ordinal, other))
               for other in range(len(texts))):
            continue
        # Ambiguous overlap: no other text object (earlier or later) and no later object of any
        # kind may touch the word. A font's label for a glyph does not prove the glyph is blank.
        # Only an earlier non-text object (a background) is ignored; renders prove it below.
        own = position_of[pointers[ordinal]]
        if any(_touches(kinds, all_bounds, position, own, box) for position in range(len(everything))):
            continue
        # The width-changing option needs its own evidence on this line; without it the run keeps
        # only the equal-advance option, exactly as before.
        fit = (_fit_evidence(entry, info, decoded, ordinal, entries, texts, bounds_of, bounds, box,
                             textpage, indexes, kinds, all_bounds, text_positions, own, geom, plan["clip"])
               if decoded["different"] or decoded["appendable"] or decoded["capital"] else None)
        # The length option rides on the same fit evidence and states its own limits.
        length = _length_option(entry, info, decoded, fit, geom) if fit is not None else None
        # The initial capital is a width change, so it is offered only with the fit evidence.
        capital = decoded["capital"] if fit is not None else None
        if fit is not None and not decoded["different"] and length is None and capital is None:
            fit = None
        if not decoded["alternatives"] and fit is None:
            continue
        matrix = obj.get_matrix().get()
        identity = [ORIGINAL_FONT_WORD, source_hash, page_index, ordinal, entry["index"], text,
                    [round(v, 4) for v in bounds], [round(v, 4) for v in matrix],
                    info["full"], info["digest"], [slot["code"] for slot in decoded["slots"]]]
        identifier = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
        item = {"id": identifier, "text": text, "rect": rects[ordinal],
                "row": core._row_text(rows, bounds, text), "replaceOnly": True,
                "originalFontWord": True, "replacementLetters": dict(decoded["alternatives"]),
                "originalFont": info["full"]}
        if fit is not None:
            item["fitQualified"] = True
            if decoded["different"]:
                item["fitLetters"] = dict(decoded["different"])
            if length is not None:
                item["lengthChange"] = {"letters": list(length["letters"]), "minLength": length["min"],
                                        "maxLength": length["max"]}
            if capital is not None:
                item["initialCapital"] = capital
        detail = {"word": True, "ordinal": ordinal, "op_index": entry["index"], "text": text,
                  "word_text": word, "start": start, "slots": decoded["slots"],
                  "letters": dict(info["letters"]), "word_indexes": word_indexes,
                  "bounds": bounds, "box": box, "boxes": boxes, "prefix_box": prefix_box,
                  "font": entry["font"], "info": {"full": info["full"], "digest": info["digest"]},
                  "fit": fit, "fit_letters": dict(decoded["different"]) if fit is not None else {},
                  "length": length if fit is not None else None,
                  "capital": capital if fit is not None else None,
                  "capitals": dict(info.get("capitals") or {}),
                  "shape": entry["shape"], "widths": list(info["widths"]), "first": info["first"],
                  "size": entry["size"], "x": entry["x"], "y": entry["y"],
                  "glyph_boxes": dict(info.get("boxes") or {}), "clip": plan["clip"]}
        found.append((item, detail))
        # Inner words of this very run, which passed every run-level gate above. They are listed
        # after every final-word target, so existing ids, features and order stay as they were.
        inner.extend(_inner_targets(source_hash, page_index, ordinal, entry, info, text, indexes, textpage,
                                    bounds, rects[ordinal], matrix, kinds, all_bounds, own, plan["clip"],
                                    geom, item["row"], detail))
    found.sort(key=lambda pair: pair[1]["ordinal"])
    inner.sort(key=lambda pair: (pair[1]["ordinal"], pair[1]["start"]))
    return found + inner[:MAX_INNER_TARGETS]


def _word_slots(strings: list, start: int, end: int, text: str) -> list[dict] | None:
    """The byte slot of each character in text[start:end], across the run's shown strings."""
    slots = []
    cursor = 0
    for position, data in strings:
        for offset, code in enumerate(data):
            if start <= cursor < end:
                slots.append({"string_pos": position, "offset": offset, "code": code, "letter": text[cursor]})
            cursor += 1
    return slots if cursor == len(text) and len(slots) == end - start else None


def _char_union(textpage, indexes) -> tuple[float, float, float, float] | None:
    """Union of the readable boxes of the non-space characters at `indexes`, or None."""
    boxes = []
    for i in indexes:
        if textpage.get_text_range(i, 1).strip():
            box = tuple(textpage.get_charbox(i))
            if _box_ok(box):
                boxes.append(box)
    return _union(boxes) if boxes else None


def _inner_targets(source_hash, page_index, ordinal, entry, info, text, indexes, textpage, bounds, run_rect,
                   matrix, kinds, all_bounds, own, clip, geom, row, base) -> list[tuple[dict, dict]]:
    """Inner-word choices of one run that already qualified for its final word. Never raises."""
    try:
        return _inner_targets_checked(source_hash, page_index, ordinal, entry, info, text, indexes, textpage,
                                      bounds, run_rect, matrix, kinds, all_bounds, own, clip, geom, row, base)
    except Exception:
        return []


def _inner_targets_checked(source_hash, page_index, ordinal, entry, info, text, indexes, textpage, bounds,
                           run_rect, matrix, kinds, all_bounds, own, clip, geom, row, base) -> list[tuple[dict, dict]]:
    # A run longer than the engine's replacement limit could never be saved whole: offer nothing inside it.
    if len(text) > core.MAX_REPLACEMENT:
        return []
    # ASCII only: one character is one code unit everywhere, so the offsets mean the same to every caller.
    if len(indexes) != len(text) or any(not " " <= char <= "~" for char in text):
        return []
    letters = info["letters"]
    found = []
    for match in _INNER_WORD.finditer(text):
        start, end = match.span()
        word = match.group(0)
        if not 1 <= len(word) <= MAX_WORD or start < 1 or end >= len(text):
            continue
        if text[start - 1] != " " or text[end] != " ":
            continue
        slots = _word_slots(entry["strings"], start, end, text)
        # Every letter of the word must be its own proven, single-code letter.
        if slots is None or any(letters.get(slot["letter"], (None,))[0] != slot["code"] for slot in slots):
            continue
        alternatives = {}
        for letter in sorted(set(word)):
            options = _alternatives(letters, letter)
            if options:
                alternatives[letter] = options
        if not alternatives:
            continue
        word_indexes = list(indexes[start:end])
        # PDFium must extract the word and both of its bounding spaces as the run's own characters.
        if (textpage.get_text_range(word_indexes[0], len(word)) != word or
                textpage.get_text_range(indexes[start - 1], 1) != " " or
                textpage.get_text_range(indexes[end], 1) != " "):
            continue
        boxes = [tuple(textpage.get_charbox(i)) for i in word_indexes]
        if not all(_box_ok(b) for b in boxes):
            continue
        box = _union(boxes)
        if (box[0] < bounds[0] - .5 or box[2] > bounds[2] + .5 or
                box[1] < bounds[1] - .5 or box[3] > bounds[3] + .5):
            continue
        if clip is not None and not digit._inside(box, clip, INK_MARGIN):
            continue
        # The same ambiguity rule as the final word: nothing else may touch this word's box.
        if any(_touches(kinds, all_bounds, position, own, box) for position in range(len(kinds))):
            continue
        prefix_box = _char_union(textpage, indexes[:start])
        suffix_box = _char_union(textpage, indexes[end:])
        if prefix_box is None or suffix_box is None:
            continue
        rect = core._rect(geom, box)
        if not (all(math.isfinite(v) for v in rect) and 0 <= rect[0] < rect[2] <= 1 and 0 <= rect[1] < rect[3] <= 1):
            continue
        identity = [ORIGINAL_FONT_INNER_WORD, source_hash, page_index, ordinal, entry["index"], text,
                    [round(v, 4) for v in bounds], [round(v, 4) for v in matrix],
                    info["full"], info["digest"], start, end, [slot["code"] for slot in slots]]
        identifier = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
        item = {"id": identifier, "text": text, "rect": rect, "runRect": list(run_rect), "row": row,
                "replaceOnly": True, "originalFontWord": True, "replacementLetters": alternatives,
                "originalFont": info["full"], "wordStart": start, "wordEnd": end}
        detail = {**base, "inner": True, "start": start, "end": end, "word_text": word, "slots": slots,
                  "word_indexes": word_indexes, "box": box, "boxes": boxes, "prefix_box": prefix_box,
                  "suffix_box": suffix_box, "fit": None, "fit_letters": {}, "length": None, "capital": None,
                  "capitals": {}, "run_rect": list(run_rect)}
        found.append((item, detail))
    return found


def _touches(kinds: list, all_bounds: list, position: int, own: int, box) -> bool:
    if position == own:
        return False
    if kinds[position] != raw.FPDF_PAGEOBJ_TEXT and position < own:
        return False
    return digit._may_cover(all_bounds[position], box)


def _pen(detail: dict, replaced: dict[int, int] | None = None) -> tuple[list[float], float]:
    """Origin x of every shown byte of the run, and the pen position after the last one.

    Predicted from the font's own /Widths advance of each code and the run's retained TJ numbers
    (a TJ number moves the pen back by thousandths of the font size). `replaced` maps a byte's
    position in the run to the code drawn there instead. A horizontal ordinary run only: no
    character, word or scale spacing exists in this vocabulary.
    """
    size, widths, first = detail["size"], detail["widths"], detail["first"]
    x = detail["x"]
    origins: list[float] = []
    cursor = 0
    for part in detail["shape"]:
        if isinstance(part, bytes):
            for code in part:
                if replaced:
                    code = replaced.get(cursor, code)
                origins.append(x)
                x += widths[code - first] * size / 1000.0
                cursor += 1
        else:
            x -= part * size / 1000.0
    return origins, x


def _fit_evidence(entry, info, decoded, ordinal, entries, texts, bounds_of, bounds, box, textpage, indexes,
                  kinds, all_bounds, text_positions, own, geom, clip) -> dict | None:
    """Admission for the width-changing option, or None. Never raises, never weakens the plain option."""
    try:
        return _fit_evidence_checked(entry, info, decoded, ordinal, entries, texts, bounds_of, bounds, box,
                                     textpage, indexes, kinds, all_bounds, text_positions, own, geom, clip)
    except Exception:
        return None


def _fit_evidence_checked(entry, info, decoded, ordinal, entries, texts, bounds_of, bounds, box, textpage,
                          indexes, kinds, all_bounds, text_positions, own, geom, clip) -> dict | None:
    shape = entry["shape"]
    boxes = info.get("boxes") or {}
    if (not (decoded["different"] or decoded["appendable"] or decoded.get("capital")) or not shape or
            not isinstance(shape[0], bytes) or not boxes):
        return None
    # Every letter of the word is a proven letter whose outline box is known.
    for slot in decoded["slots"]:
        known = info["letters"].get(slot["letter"])
        if known is None or known[0] != slot["code"] or slot["code"] not in boxes:
            return None
    model = {"shape": shape, "widths": info["widths"], "first": info["first"],
             "size": entry["size"], "x": entry["x"]}
    origins, end = _pen(model)
    text = decoded["text"]
    if len(origins) != len(text) or len(indexes) != len(text) or not math.isfinite(end):
        return None
    # The prediction model must reproduce where PDFium really puts each glyph of this run.
    for position, index in enumerate(indexes):
        if text[position] == " ":
            continue
        x, y = digit._char_origin(textpage, index)
        if abs(x - origins[position]) > MODEL_TOLERANCE or abs(y - entry["y"]) > MODEL_TOLERANCE:
            return None
    # A disjoint right neighbor on the same baseline, and nothing else sharing the line with the run.
    neighbor = None
    for other, other_entry in enumerate(entries):
        if other == ordinal or abs(other_entry["y"] - entry["y"]) > .01 or not texts[other]:
            continue
        there = tuple(bounds_of[other])
        if len(there) != 4 or not all(math.isfinite(v) for v in there) or there[0] > there[2]:
            return None
        if there[0] >= bounds[2]:
            if neighbor is None or there[0] < neighbor[1][0]:
                neighbor = other, there
        elif there[2] > bounds[0]:
            return None
    if neighbor is None:
        return None
    clear = neighbor[1][0] - max(bounds[2], end)
    if clear <= MIN_CLEAR or geom.crop[2] - max(bounds[2], end) <= MIN_CLEAR:
        return None
    # Everything that could ever lie in the band the word may sweep, in either paint order, is kept
    # for the per-replacement check. The neighbor itself is measured separately.
    band = (box[0] - 1.0, bounds[1] - entry["size"], geom.crop[2] + 1.0, bounds[3] + entry["size"])
    nearby = []
    for position in range(len(kinds)):
        if position in (own, text_positions[neighbor[0]]):
            continue
        if digit._may_cover(all_bounds[position], band):
            nearby.append((kinds[position], all_bounds[position]))
            if len(nearby) > MAX_BAND_OBJECTS:
                return None
    controls = [tuple(bounds_of[other]) for other in range(len(texts))
                if other != ordinal and texts[other] == texts[ordinal]][:MAX_CONTROLS]
    return {"neighbor": {"ordinal": neighbor[0], "op_index": entries[neighbor[0]]["index"],
                         "bounds": neighbor[1]},
            "band": nearby, "controls": controls, "clear": clear, "end": end}


def _length_option(entry: dict, info: dict, decoded: dict, fit: dict, geom) -> dict | None:
    """The advertised limits of the length change on a fit-qualified line, or None.

    The new word may be any word of `letters` (its leading letters shared with the old word need
    no offer). `max` is a ceiling, not a promise: the word starts where the old one does, so no word
    longer than it can keep the required clear space even with the narrowest offered letter, but the
    preview still re-proves the exact geometry.
    """
    letters = decoded["appendable"]
    if not letters:
        return None
    count = len(decoded["word"])
    narrowest = min(info["letters"][letter][1] for letter in letters)
    step = narrowest * entry["size"] / 1000.0
    # The whole word is the end of the run's last string, with no TJ number inside it or after it, so
    # the pen end less the word's own advances is exactly where the word starts.
    word_width = sum(info["letters"][letter][1] for letter in decoded["word"]) * entry["size"] / 1000.0
    limit = min(fit["neighbor"]["bounds"][0], geom.crop[2]) - MIN_CLEAR - (fit["end"] - word_width)
    if not (math.isfinite(step) and math.isfinite(limit)) or step <= 0:
        return None
    longest = min(MAX_WORD, core.MAX_REPLACEMENT - decoded["start"], max(count, math.floor(limit / step)))
    # Something must be offered: a longer word, or a shorter one of at least one letter.
    if longest <= count and count < 2:
        return None
    return {"letters": list(letters), "min": 1, "max": max(longest, 1)}


def _changes(detail: dict, new_codes: dict[int, int]) -> dict[tuple, tuple[int, int | None]]:
    """(string position, offset) -> (expected current byte, new byte)."""
    found = {}
    for number, code in new_codes.items():
        slot = detail["slots"][number]
        found[(slot["string_pos"], slot["offset"])] = (slot["code"], code)
    return found


def _adjustment(width: float):
    """The TJ number that advances the pen by exactly `width` glyph units (a TJ number moves it back)."""
    value = float(width)
    return -int(value) if value == int(value) else -Decimal(repr(value))


def _dropping(detail: dict, current: dict[int, int], dropped, advances: dict[int, float] | None
              ) -> dict[tuple, tuple[int, object]]:
    """(string position, offset) -> (expected current byte, pen adjustment or None) for each dropped slot.

    Evidence copy only. With `advances`, a dropped letter is replaced by a TJ adjustment of its own
    /Widths advance, so every glyph after it stays exactly where it was.
    """
    found = {}
    for number in dropped:
        slot = detail["slots"][number]
        advance = _adjustment(advances[number]) if advances is not None else None
        found[(slot["string_pos"], slot["offset"])] = (current.get(number, slot["code"]), advance)
    return found


def _pieces(data: bytes, position, removals: dict) -> list:
    """`data` as TJ items: the kept bytes as strings, each removed byte as its pen adjustment."""
    out, run = [], bytearray()
    for offset, byte in enumerate(data):
        removal = removals.get((position, offset))
        if removal is None:
            run.append(byte)
            continue
        if removal[0] != byte:
            raise ValueError(_STALE)
        if run:
            out.append(String(bytes(run)))
            run = bytearray()
        if removal[1] is not None:
            out.append(removal[1])
    if run:
        out.append(String(bytes(run)))
    return out


def _omit(instruction, removals: dict):
    """A copy of one text-showing instruction, as TJ, with the listed bytes taken out."""
    operator = str(instruction.operator)
    operands = list(instruction.operands)
    if operator not in ("Tj", "TJ") or len(operands) != 1:
        raise ValueError(_STALE)
    wanted = {position for position, _ in removals}
    if operator == "Tj":
        if wanted != {None} or not isinstance(operands[0], String):
            raise ValueError(_STALE)
        items = _pieces(bytes(operands[0]), None, removals)
    else:
        if not isinstance(operands[0], Array):
            raise ValueError(_STALE)
        source = list(operands[0])
        strings = {position for position, item in enumerate(source) if isinstance(item, String)}
        if None in wanted or not wanted <= strings:
            raise ValueError(_STALE)
        items = []
        for position, item in enumerate(source):
            if isinstance(item, String):
                items.extend(_pieces(bytes(item), position, removals))
            else:
                items.append(item)
    return pikepdf.ContentStreamInstruction([Array(items)], pikepdf.Operator("TJ"))


def _patched(data: bytes, position, changes: dict) -> bytes:
    """`data` with each change that belongs to string `position`, after checking its old byte."""
    out = bytearray()
    for offset, byte in enumerate(data):
        change = changes.get((position, offset))
        if change is None:
            out.append(byte)
            continue
        if change[0] != byte:
            raise ValueError(_STALE)
        if change[1] is not None:
            out.append(change[1])
    return bytes(out)


def _swap(instruction, changes: dict):
    """A copy of one text-showing instruction with the changes applied and nothing else touched."""
    operator = str(instruction.operator)
    operands = list(instruction.operands)
    if operator not in ("Tj", "TJ") or len(operands) != 1:
        raise ValueError(_STALE)
    wanted = {position for position, _ in changes}
    if operator == "Tj":
        if wanted != {None} or not isinstance(operands[0], String):
            raise ValueError(_STALE)
        new_operands = [String(_patched(bytes(operands[0]), None, changes))]
    else:
        if not isinstance(operands[0], Array):
            raise ValueError(_STALE)
        items = list(operands[0])
        strings = {position for position, item in enumerate(items) if isinstance(item, String)}
        if None in wanted or not wanted <= strings:
            raise ValueError(_STALE)
        rebuilt = [String(_patched(bytes(item), position, changes)) if isinstance(item, String) else item
                   for position, item in enumerate(items)]
        new_operands = [Array(rebuilt)]
    return pikepdf.ContentStreamInstruction(new_operands, pikepdf.Operator(operator))


def _rewritten_contents(source: bytes, index: int, detail: dict, changes: dict) -> bytes:
    with pikepdf.open(BytesIO(source)) as pdf:
        stream = digit._page_stream(pdf.pages[index].obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = digit._parsed(stream)
        position = detail["op_index"]
        if not 0 <= position < len(instructions):
            raise ValueError(_STALE)
        instructions[position] = _swap(instructions[position], changes)
        return pikepdf.unparse_content_stream(instructions)


def _resized_bytes(data: bytes, detail: dict, resize: dict) -> bytes:
    """The run's last string with its trailing word bytes resized, after checking the old word."""
    old = bytes(slot["code"] for slot in detail["slots"])
    if not old or len(data) < len(old) or data[len(data) - len(old):] != old:
        raise ValueError(_STALE)
    return data[:len(data) - len(old) + resize["keep"]] + bytes(resize["tail"])


def _resize_instruction(instruction, detail: dict, resize: dict):
    """A copy of one text-showing instruction whose last string has its trailing word resized.

    The word must be the end of the run's last shown item, so no TJ number is inside it or after it.
    Every other item, number and operand is carried over untouched.
    """
    operator = str(instruction.operator)
    operands = list(instruction.operands)
    if operator not in ("Tj", "TJ") or len(operands) != 1:
        raise ValueError(_STALE)
    place = detail["slots"][0]["string_pos"]
    if operator == "Tj":
        if place is not None or not isinstance(operands[0], String):
            raise ValueError(_STALE)
        new_operands = [String(_resized_bytes(bytes(operands[0]), detail, resize))]
    else:
        if not isinstance(operands[0], Array) or not isinstance(place, int):
            raise ValueError(_STALE)
        items = list(operands[0])
        if place != len(items) - 1 or not isinstance(items[place], String):
            raise ValueError(_STALE)
        items[place] = String(_resized_bytes(bytes(items[place]), detail, resize))
        new_operands = [Array(items)]
    return pikepdf.ContentStreamInstruction(new_operands, pikepdf.Operator(operator))


def _resized_contents(source: bytes, index: int, detail: dict, resize: dict) -> bytes:
    with pikepdf.open(BytesIO(source)) as pdf:
        stream = digit._page_stream(pdf.pages[index].obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = digit._parsed(stream)
        position = detail["op_index"]
        if not 0 <= position < len(instructions):
            raise ValueError(_STALE)
        instructions[position] = _resize_instruction(instructions[position], detail, resize)
        return pikepdf.unparse_content_stream(instructions)


def _verify_resized_content(source: bytes, final: bytes, index: int, detail: dict, resize: dict) -> None:
    """Only the trailing word bytes of the run's last string differ; every TJ number, every earlier
    byte and every other instruction is identical."""
    position = detail["op_index"]
    before = digit._content_proof(source, index, position)
    after = digit._content_proof(final, index, position)
    if before[0] != after[0] or before[1] != after[1] or before[2] != after[2]:
        raise ValueError("The saved page drawing changed outside the final word.")
    place = detail["slots"][0]["string_pos"]
    expected = []
    for part in before[3]:
        if part[0] == "s" and place is None:
            expected.append(("s", _resized_bytes(part[1], detail, resize)))
        elif part[0] == "a" and isinstance(place, int):
            items = list(part[1])
            if place != len(items) - 1 or items[place][0] != "s":
                raise ValueError("The saved page drawing changed outside the final word.")
            items[place] = ("s", _resized_bytes(items[place][1], detail, resize))
            expected.append(("a", tuple(items)))
        else:
            expected.append(part)
    if expected == before[3] or expected != after[3]:
        raise ValueError("The saved page drawing changed outside the final word.")


def _without_letters(page: bytes, index: int, detail: dict, current: dict[int, int], dropped,
                     advances: dict[int, float] | None) -> bytes:
    """Evidence copy: the page with only the `dropped` word slots (at their current codes) not drawn.

    Without `advances` the dropped slots must be the whole word, the run's final text, so nothing
    after it can move. With them, each dropped letter leaves its own advance behind as a TJ
    adjustment, so no other glyph moves.

    For an interior word (`detail["inner"]`), PDFium advances each drawn glyph by its integral
    /Widths value even where the font writes a fractional one, so each positive advance left behind
    is the integral advance PDFium actually uses (the fraction truncated toward zero, never rounded).
    The caller's origin checks still decide whether the evidence is usable.
    """
    if detail.get("inner") and advances is not None:
        advances = dict(advances)
        for number in dropped:
            value = float(advances[number])
            if not math.isfinite(value):
                raise ValueError("A dropped letter has no readable advance, so its evidence cannot be drawn.")
            if value > 0:
                advances[number] = int(value)
    changes = _dropping(detail, current, dropped, advances)
    with pikepdf.open(BytesIO(page)) as pdf:
        page_obj = pdf.pages[index].obj
        stream = digit._page_stream(page_obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = digit._parsed(stream)
        position = detail["op_index"]
        if not 0 <= position < len(instructions):
            raise ValueError(_STALE)
        instructions[position] = _omit(instructions[position], changes)
        page_obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        output = BytesIO()
        pdf.save(output)
        return output.getvalue()


def _verify_content(source: bytes, final: bytes, index: int, detail: dict, changes: dict) -> None:
    """Only changed letter bytes of one instruction's strings differ; every TJ adjustment and
    every other instruction is identical."""
    position = detail["op_index"]
    before = digit._content_proof(source, index, position)
    after = digit._content_proof(final, index, position)
    if before[0] != after[0] or before[1] != after[1] or before[2] != after[2]:
        raise ValueError("The saved page drawing changed outside the final word.")
    expected = []
    for part in before[3]:
        if part[0] == "s":
            expected.append(("s", _patched(part[1], None, changes)))
        elif part[0] == "a":
            expected.append(("a", tuple(("s", _patched(item[1], place, changes)) if item[0] == "s" else item
                                        for place, item in enumerate(part[1]))))
        else:
            expected.append(part)
    if expected == before[3] or expected != after[3]:
        raise ValueError("The saved page drawing changed outside the final word.")


def _page_chars(data: bytes, index: int) -> list[tuple[int, tuple[float, float] | None]]:
    """Every extracted character of the page with its glyph origin, in PDFium's own order.

    A character PDFium generated (a line break or a space between runs) is not drawn by
    any glyph and takes its place from its neighbors, so it has no origin of its own.
    """
    with pdfium.PdfDocument(data) as document:
        page = document[index]
        textpage = page.get_textpage()
        try:
            count = textpage.count_chars()
            if count > MAX_PAGE_CHARS:
                raise ValueError("This page has too many characters to verify the edit safely.")
            found = []
            for position in range(count):
                x, y = ctypes.c_double(), ctypes.c_double()
                ok = raw.FPDFText_GetCharOrigin(textpage.raw, position, ctypes.byref(x), ctypes.byref(y))
                if raw.FPDFText_IsGenerated(textpage.raw, position) == 1:
                    origin = None
                elif ok and math.isfinite(x.value) and math.isfinite(y.value):
                    origin = (x.value, y.value)
                else:
                    raise ValueError("A text character has no readable origin.")
                found.append((raw.FPDFText_GetUnicode(textpage.raw, position), origin))
            return found
        finally:
            textpage.close()


def _verify_extraction_and_origins(source: bytes, final: bytes, index: int, detail: dict,
                                   replacement: str, motion: dict | None = None) -> None:
    """Page text differs only at the changed letters, and every glyph origin on the page is unmoved.

    With a fit-qualified `motion`, the only glyphs that may move are the word letters after the first
    changed one, each by exactly its predicted shift; every other origin, and every baseline, is unmoved.
    """
    old, new = _page_chars(source, index), _page_chars(final, index)
    if len(old) != len(new):
        raise ValueError("The saved page lost or gained extracted characters.")
    changed = {}
    shift = {}
    for number, position in enumerate(detail["word_indexes"]):
        letter = replacement[detail["start"] + number]
        if letter != detail["word_text"][number]:
            changed[position] = ord(letter)
        if motion is not None:
            shift[position] = motion["shifts"][number]
    for position, ((code_a, origin_a), (code_b, origin_b)) in enumerate(zip(old, new)):
        if code_b != changed.get(position, code_a):
            raise ValueError("The saved page text changed outside the changed letters.")
        if (origin_a is None) != (origin_b is None) or (
                origin_a is not None and
                (abs(origin_a[0] + shift.get(position, 0.0) - origin_b[0]) > ORIGIN_TOLERANCE or
                 abs(origin_a[1] - origin_b[1]) > ORIGIN_TOLERANCE)):
            raise ValueError("A glyph origin moved. The edit must keep every character where it was."
                             if motion is None else
                             "A glyph origin is not where the font's own advances and the retained "
                             "TJ spacing predict.")


def _final_boxes(final: bytes, index: int, ordinal: int, text: str, count: int,
                 start: int | None = None) -> list[tuple[float, ...]]:
    """The saved selected run's own final character boxes (or, with `start`, those of text[start:start + count]),
    after proving its whole text."""
    return _final_word(final, index, ordinal, text, count, start)[0]


def _verify_resized_extraction(source: bytes, final: bytes, index: int, detail: dict, resize: dict,
                               motion: dict, indexes: list[int]) -> None:
    """After a length change, the page text differs only by the word's tail (all of it, when no leading
    letter is kept).

    PDFium numbers every extracted character of the page, so the characters after the run move by
    exactly the change in the word's letter count. The characters before the tail and all those after
    the run must be the same characters at unmoved origins; the old tail's letters are gone, and the
    new tail's letters sit at the origins the font's own advances predict, on the unmoved baseline.
    """
    old, new = _page_chars(source, index), _page_chars(final, index)
    before_count, after_count = len(detail["slots"]), len(resize["word_codes"])
    first, keep = detail["word_indexes"][0], resize["keep"]
    if len(new) - len(old) != after_count - before_count:
        raise ValueError("The saved page lost or gained extracted characters beyond the changed letters.")
    if (list(detail["word_indexes"]) != list(range(first, first + before_count)) or
            list(indexes) != list(range(first, first + after_count)) or
            first + before_count > len(old) or first + after_count > len(new)):
        raise ValueError("The saved run's characters are not where the source's were.")
    # Same character, same place: everything before the tail, and everything after the run.
    same = list(zip(old[:first + keep], new[:first + keep]))
    same += list(zip(old[first + before_count:], new[first + after_count:]))
    for (code_a, origin_a), (code_b, origin_b) in same:
        if code_a != code_b or (origin_a is None) != (origin_b is None) or (
                origin_a is not None and
                (abs(origin_a[0] - origin_b[0]) > ORIGIN_TOLERANCE or
                 abs(origin_a[1] - origin_b[1]) > ORIGIN_TOLERANCE)):
            raise ValueError("A glyph origin moved. The edit must keep every other character where it was.")
    # The characters the source drew in the old tail are the old word's own letters.
    for number in range(keep, before_count):
        if old[first + number][0] != ord(detail["word_text"][number]):
            raise ValueError("The source's character indexes do not match the selected word.")
    # The new tail is exactly the requested letters at the predicted origins.
    for number in range(keep, after_count):
        code, origin = new[first + number]
        if (code != ord(resize["word"][number]) or origin is None or
                abs(origin[0] - motion["new_origins"][detail["start"] + number]) > ORIGIN_TOLERANCE or
                abs(origin[1] - detail["y"]) > ORIGIN_TOLERANCE):
            raise ValueError("A glyph origin is not where the font's own advances and the retained "
                             "TJ spacing predict.")


def _final_word(final: bytes, index: int, ordinal: int, text: str, count: int,
                start: int | None = None) -> tuple[list[tuple[float, ...]], list[int]]:
    """The saved selected run's own final character boxes and text-page indexes, after proving its whole text."""
    with pdfium.PdfDocument(final) as document:
        page = document[index]
        textpage = page.get_textpage()
        try:
            objects = list(islice(page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1),
                                  core.MAX_PAGE_TEXT_OBJECTS + 1))
            if not 0 <= ordinal < len(objects):
                raise ValueError("The saved selected text run is missing.")
            pointer = digit._pointer(objects[ordinal])
            ownership = core._text_ownership(textpage, {pointer}) if pointer else None
            indexes = digit._own_chars(textpage, ownership[0], pointer, text) if ownership else None
            if indexes is None:
                raise ValueError("The saved page does not show the full selected text at its own location.")
            if start is None:
                word_indexes = list(indexes[-count:])
            elif 0 <= start and start + count <= len(indexes):
                word_indexes = list(indexes[start:start + count])
            else:
                raise ValueError("The saved page does not show the selected word at its own location.")
            boxes = [tuple(textpage.get_charbox(i)) for i in word_indexes]
        finally:
            textpage.close()
    if len(boxes) != count or not all(_box_ok(b) for b in boxes):
        raise ValueError("A saved word letter has no readable box.")
    return boxes, word_indexes


def _mask(with_word, without_word):
    return ImageChops.difference(with_word, without_word).convert("L").point(lambda v: 255 if v >= 12 else 0)


def _letter_region(box, geom, image):
    left, top, right, bottom = digit._region([box], geom, image, 2)
    return (left, top, right, bottom) if right > left and bottom > top else None


def _advance_of(detail: dict, code: int, label: str) -> float:
    """The /Widths advance of the proven letter that `code` draws in this font."""
    for known in (*detail["letters"].values(), *(detail.get("capitals") or {}).values()):
        if known[0] == code:
            return known[1]
    raise ValueError(f"A {label} changed letter has no proven advance, so its ink cannot be proven.")


def _verify_ink(page: bytes, index: int, geom, detail: dict, current: dict[int, int],
                boxes: list, rendered, region, label: str, letters, extents: dict | None = None):
    """The word, and each letter in `letters`, must paint ink of its own in its own place.

    `current` maps slot number to the byte the page now draws there (the source's own
    byte where a slot is absent). The whole word is removed once, to prove the word paints ink
    in its own place. Then each letter in `letters` is removed alone, leaving its advance behind
    (the advance of the letter the page now draws there) so every other glyph stays where it was,
    and the difference must show that letter's own ink. A neighbor's ink never counts as proof
    for a letter.

    With `extents` (fit-qualified edits only), the measured ink must also lie within the box that
    the embedded glyph outlines predict at the predicted origins (plus a few pixels of anti-aliasing):
    `extents["word"]` for the word and `extents[number]` for each letter, in page user space.
    An inner word (detail["inner"]) has text after it, so its whole-word evidence copy also leaves each
    letter's advance behind and every other glyph origin must be proven unmoved there too.
    Returns the word's measured ink box in pixels.
    """
    whole = list(range(len(detail["slots"])))
    advances = None
    if detail.get("inner"):
        advances = {number: _advance_of(detail, current.get(number, detail["slots"][number]["code"]), label)
                    for number in whole}
    evidence = _without_letters(page, index, detail, current, whole, advances)
    if advances is not None:
        _verify_unmoved(page, evidence, index, detail, whole, label)
    with pdfium.PdfDocument(evidence) as document:
        without = core._render_open_page(document[index])
    if without.size != rendered.size:
        raise ValueError(f"The {label} page changed its rendered dimensions.")
    ink = _mask(rendered, without).getbbox()
    if ink is None:
        raise ValueError(f"The {label} final word has no visible ink on the page, "
                         "so a replacement would not visibly change it.")
    if not digit._within(ink, region):
        raise ValueError(f"The {label} final word changed ink outside its own place.")
    if extents is not None and not digit._within(
            ink, digit._region([extents["word"]], geom, rendered, EXTENT_PAD_PX)):
        raise ValueError(f"The {label} final word painted ink outside the extent its glyph outlines predict.")
    for number in letters:
        slot = detail["slots"][number]
        advance = _advance_of(detail, current.get(number, slot["code"]), label)
        evidence = _without_letters(page, index, detail, current, [number], {number: advance})
        _verify_unmoved(page, evidence, index, detail, [number], label)
        with pdfium.PdfDocument(evidence) as document:
            alone = core._render_open_page(document[index])
        if alone.size != rendered.size:
            raise ValueError(f"The {label} page changed its rendered dimensions.")
        mask = _mask(rendered, alone)
        own = mask.getbbox()
        place = _letter_region(boxes[number], geom, rendered)
        if own is None or place is None or mask.crop(place).getbbox() is None:
            raise ValueError(f"A {label} changed letter has no visible ink of its own.")
        if not digit._within(own, region):
            raise ValueError(f"A {label} changed letter changed ink outside its own place.")
        if extents is not None and not digit._within(
                own, digit._region([extents[number]], geom, rendered, EXTENT_PAD_PX)):
            raise ValueError(f"A {label} changed letter painted ink outside the extent its glyph outline predicts.")
    return ink


def _verify_unmoved(page: bytes, evidence: bytes, index: int, detail: dict, dropped, label: str) -> None:
    """Every glyph of the evidence copy that was not dropped is at its original origin.

    When a whole interior word (`detail["inner"]`) is dropped, PDFium collapses the two spaces
    around the gap it leaves in the evidence extraction, so spaces are left out of the comparison
    on both sides; every other drawn character must still have the same code at the same origin.
    """
    gone = {detail["word_indexes"][number] for number in dropped}
    whole = bool(detail.get("inner")) and set(dropped) == set(range(len(detail["slots"])))
    old = [char for position, char in enumerate(_page_chars(page, index))
           if position not in gone and char[1] is not None and not (whole and char[0] == 32)]
    new = [char for char in _page_chars(evidence, index)
           if char[1] is not None and not (whole and char[0] == 32)]
    if len(old) != len(new):
        raise ValueError(f"The {label} evidence render could not keep every other character in place.")
    for (code_a, origin_a), (code_b, origin_b) in zip(old, new):
        if code_a != code_b or (abs(origin_a[0] - origin_b[0]) > ORIGIN_TOLERANCE or
                                abs(origin_a[1] - origin_b[1]) > ORIGIN_TOLERANCE):
            raise ValueError(f"The {label} evidence render could not keep every other character in place.")


def _without_text(page: bytes, index: int, position: int) -> bytes:
    """Evidence copy: the page with one other text-showing instruction (a neighbor) drawing nothing."""
    with pikepdf.open(BytesIO(page)) as pdf:
        page_obj = pdf.pages[index].obj
        stream = digit._page_stream(page_obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = digit._parsed(stream)
        if (not 0 <= position < len(instructions) or
                str(instructions[position].operator) not in ("Tj", "TJ")):
            raise ValueError(_STALE)
        instructions[position] = pikepdf.ContentStreamInstruction([Array([])], pikepdf.Operator("TJ"))
        page_obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        output = BytesIO()
        pdf.save(output)
        return output.getvalue()


def _verify_fit_render(source: bytes, index: int, geom, detail: dict, motion: dict, before, after,
                       edited_ink) -> None:
    """Fit-qualified proofs on the renders: controls unchanged, and measured clear space on both pages.

    The right neighbor and every duplicate line must be pixel-identical. The neighbor's own ink is
    measured by rendering the page without it. The original and the edited word must each end, in
    measured ink, clear of that ink and of the page edge by the required space (less a couple of
    pixels of anti-aliasing, since the geometric proof already demanded the full space).
    """
    fit = detail["fit"]
    scale = before.width / geom.crop_w
    needed = math.floor(MIN_CLEAR * scale) - CLEAR_SLACK_PX
    controls = [("right neighbor", fit["neighbor"]["bounds"])]
    controls += [("duplicate line", bounds) for bounds in fit["controls"]]
    for label, bounds in controls:
        crop = digit._region([bounds], geom, before, 2)
        if crop[2] > crop[0] and crop[3] > crop[1] and (
                ImageChops.difference(before.crop(crop), after.crop(crop)).getbbox() is not None):
            raise ValueError(f"The {label} changed on the page.")
    with pdfium.PdfDocument(_without_text(source, index, fit["neighbor"]["op_index"])) as document:
        bare = core._render_open_page(document[index])
    if bare.size != before.size:
        raise ValueError("The original page changed its rendered dimensions.")
    neighbor_ink = _mask(before, bare).getbbox()
    if neighbor_ink is None:
        raise ValueError("The right neighbor paints no visible ink, so the space to it cannot be measured.")
    for label, ink in (("original", motion["original_ink"]), ("edited", edited_ink)):
        if neighbor_ink[0] - ink[2] < needed:
            raise ValueError(f"The measured space between the {label} word and its right neighbor is too "
                             f"small ({(neighbor_ink[0] - ink[2]) / scale:.1f} pt; at least "
                             f"{MIN_CLEAR:g} pt of clear space is required).")
        if after.width - ink[2] < needed:
            raise ValueError(f"The measured space between the {label} word and the page edge is too "
                             f"small ({(after.width - ink[2]) / scale:.1f} pt; at least "
                             f"{MIN_CLEAR:g} pt of clear space is required).")


def _verify_resized_render(source: bytes, index: int, geom, detail: dict, motion: dict, before, after) -> None:
    """After a length change, everything but the new word is the source page drawn without its word.

    This is what proves a deleted tail is really gone (and nothing else took its place): outside the
    new word's predicted extent (plus the same few pixels of anti-aliasing the ink proof allows), the
    saved page equals the source rendered with the whole selected word not drawn.
    """
    with pdfium.PdfDocument(_without_letters(source, index, detail, {}, range(len(detail["slots"])),
                                             None)) as document:
        bare = core._render_open_page(document[index])
    if bare.size != after.size or before.size != after.size:
        raise ValueError("The edited page changed its rendered dimensions.")
    place = digit._region([motion["new_extents"]["word"]], geom, after, EXTENT_PAD_PX)
    outside_bare, outside_after = bare.copy(), after.copy()
    outside_bare.paste((255, 255, 255), place)
    outside_after.paste((255, 255, 255), place)
    if ImageChops.difference(outside_bare, outside_after).getbbox() is not None:
        raise ValueError("The saved page shows something besides the new word where the source had its word.")


def _verify_surroundings(source: bytes, final: bytes, index: int, detail: dict, new_codes: dict[int, int]) -> None:
    """Inner word only: the source and the edited page, each drawn without the word, are the same picture.

    Each hidden letter leaves its own /Widths advance behind as a TJ number (the old and the new letter
    must have the very same advance), and every other glyph origin of both evidence copies is proven
    unmoved. Equal renders then prove that the prefix, the suffix and every neighbor on both sides of
    the word, including any pixel inside the word's padded region, are exactly the source's.
    """
    whole = list(range(len(detail["slots"])))
    old = {number: _advance_of(detail, slot["code"], "original") for number, slot in enumerate(detail["slots"])}
    new = {number: _advance_of(detail, new_codes.get(number, slot["code"]), "edited")
           for number, slot in enumerate(detail["slots"])}
    if old != new:
        raise ValueError("A changed letter does not keep exactly the same advance, so the text after it would move.")
    bare_before = _without_letters(source, index, detail, {}, whole, old)
    bare_after = _without_letters(final, index, detail, new_codes, whole, new)
    _verify_unmoved(source, bare_before, index, detail, whole, "original")
    _verify_unmoved(final, bare_after, index, detail, whole, "edited")
    with pdfium.PdfDocument(bare_before) as document:
        before = core._render_open_page(document[index])
    with pdfium.PdfDocument(bare_after) as document:
        after = core._render_open_page(document[index])
    if before.size != after.size or ImageChops.difference(before, after).getbbox() is not None:
        raise ValueError("The text on either side of the selected word changed on the page.")


def _verify_render(source: bytes, final: bytes, index: int, geom, detail: dict, new_codes: dict[int, int],
                   new_boxes: list, motion: dict | None = None, resize: dict | None = None,
                   edited: dict | None = None) -> None:
    """`edited` (a length change only) is `detail` rewritten for the saved word: its slots, byte
    offsets and text-page indexes are the saved page's own, so the ink proofs run on the saved page."""
    before = core._render_page(source, index)
    after = core._render_page(final, index)
    if before.size != after.size:
        raise ValueError("The edited page changed its rendered dimensions.")
    region = digit._region([detail["box"], *new_boxes], geom, before, 4)
    changed = _mask(before, after).getbbox()
    if changed is None:
        raise ValueError("The word replacement did not visibly change the page.")
    if not digit._within(changed, region):
        raise ValueError("The PDF renderer changed ink outside the final word.")
    # Every pixel outside the selected word is exactly the original's.
    outside_before, outside_after = before.copy(), after.copy()
    outside_before.paste((255, 255, 255), region)
    outside_after.paste((255, 255, 255), region)
    if ImageChops.difference(outside_before, outside_after).getbbox() is not None:
        raise ValueError("The PDF renderer changed ink outside the final word.")
    # The unchanged prefix of the run, up to the word, is identical on its own.
    if detail["prefix_box"] is not None:
        left, top, right, bottom = digit._region([detail["prefix_box"]], geom, before, 1)
        right = min(right, region[0])
        if right > left and bottom > top:
            crop = (left, top, right, bottom)
            if ImageChops.difference(before.crop(crop), after.crop(crop)).getbbox() is not None:
                raise ValueError("The unchanged beginning of the run changed on the page.")
    if detail.get("inner"):
        if resize is not None or motion is not None:
            raise ValueError(_INNER_ONLY)
        # The unchanged end of the run, from the word on, is identical on its own.
        if detail.get("suffix_box") is not None:
            left, top, right, bottom = digit._region([detail["suffix_box"]], geom, before, 1)
            left = max(left, region[2])
            if right > left and bottom > top:
                crop = (left, top, right, bottom)
                if ImageChops.difference(before.crop(crop), after.crop(crop)).getbbox() is not None:
                    raise ValueError("The unchanged end of the run changed on the page.")
        _verify_surroundings(source, final, index, detail, new_codes)
    if resize is not None:
        if motion is None or edited is None:
            raise ValueError("A length change needs its predicted geometry.")
        _verify_resized_render(source, index, geom, detail, motion, before, after)
        # Only appended letters are new ink: each must show in its own place, alone.
        edited_ink = _verify_ink(final, index, geom, edited, {}, new_boxes, after, region, "edited",
                                 list(range(resize["keep"], len(edited["slots"]))), motion["new_extents"])
    else:
        edited_ink = _verify_ink(final, index, geom, detail, new_codes, new_boxes, after, region, "edited",
                                 sorted(new_codes), motion["new_extents"] if motion is not None else None)
    if motion is not None:
        _verify_fit_render(source, index, geom, detail, motion, before, after, edited_ink)


def _edited_detail(detail: dict, resize: dict, indexes: list[int]) -> dict:
    """`detail` rewritten for the saved, resized word: its slots (same string and consecutive byte
    offsets, the new codes), text and text-page indexes, as the saved page has them."""
    base = detail["slots"][0]
    slots = [{"string_pos": base["string_pos"], "offset": base["offset"] + number, "code": code,
              "letter": letter}
             for number, (letter, code) in enumerate(zip(resize["word"], resize["word_codes"]))]
    return {**detail, "slots": slots, "word_indexes": list(indexes), "word_text": resize["word"],
            "text": resize["text"]}


def _verify_output(source: bytes, final: bytes, index: int, geom, item: dict, detail: dict,
                   new_codes: dict[int, int], replacement: str, motion: dict | None = None,
                   resize: dict | None = None) -> None:
    if resize is not None:
        _verify_resized_content(source, final, index, detail, resize)
    else:
        _verify_content(source, final, index, detail, _changes(detail, new_codes))
    proof = digit._font_proof(source, index, detail["font"])
    if proof != digit._font_proof(final, index, detail["font"]) or proof[0] != detail["info"]["digest"]:
        raise ValueError("The saved page does not keep the source font and page resources.")
    ordinal = detail["ordinal"]
    old_objects, new_objects = digit._snapshot(source, index), digit._snapshot(final, index)
    if len(old_objects) != len(new_objects) or not 0 <= ordinal < len(old_objects):
        raise ValueError("The saved page lost or gained printed text.")
    old_text, new_text = " ".join(item["text"].split()), " ".join(replacement.split())
    # An inner word's own rect is the word's; the run is compared with the run's rect.
    run_rect = detail["run_rect"] if detail.get("inner") else item["rect"]
    for position, (a, b) in enumerate(zip(old_objects, new_objects)):
        if position != ordinal:
            if not digit._same_object(a, b):
                raise ValueError("The word edit moved or changed another printed text occurrence.")
            continue
        # PDFium sizes a run's bounds from each glyph's own box, so its edges may differ by a
        # fraction of a point between two letters. Origin, matrix, size, program and color are
        # compared exactly; every glyph origin is checked below.
        expected = {**a, "text": new_text}
        if motion is not None:
            # Only the right edge may differ, by the predicted change of the run's extent.
            expected["rect"] = [a["rect"][0], a["rect"][1],
                                a["rect"][2] + motion["rect_shift"] / geom.crop_w, a["rect"][3]]
        if (a["text"] != old_text or b["text"] != new_text or a["digest"] is None or
                a["digest"] != detail["info"]["digest"] or
                not digit._same_object(expected, b, .005) or
                max(abs(x - y) for x, y in zip(a["rect"], run_rect)) > .0001):
            raise ValueError("The saved selected run does not keep its font, size and exact location.")
    if resize is not None:
        new_boxes, new_indexes = _final_word(final, index, ordinal, replacement, len(resize["word_codes"]))
        _verify_resized_extraction(source, final, index, detail, resize, motion, new_indexes)
        _verify_render(source, final, index, geom, detail, new_codes, new_boxes, motion, resize,
                       _edited_detail(detail, resize, new_indexes))
        return
    _verify_extraction_and_origins(source, final, index, detail, replacement, motion)
    new_boxes = _final_boxes(final, index, ordinal, replacement, len(detail["slots"]),
                             detail["start"] if detail.get("inner") else None)
    _verify_render(source, final, index, geom, detail, new_codes, new_boxes, motion)


def _verify_original_ink(source: bytes, index: int, geom, detail: dict, new_codes: dict[int, int],
                         motion: dict | None = None, letters=None):
    """The selected original word and each letter about to change must paint ink of their own.

    `letters` (a length change) names the slots about to be deleted; otherwise the changed slots.
    Returns the original word's measured ink box in pixels.
    """
    before = core._render_page(source, index)
    region = digit._region([detail["box"]], geom, before, 4)
    return _verify_ink(source, index, geom, detail, {}, detail["boxes"], before, region, "original",
                       sorted(new_codes) if letters is None else list(letters),
                       motion["old_extents"] if motion is not None else None)


_SAME_COUNT = ("Replace only the final lowercase word of this run, with the same number of "
               "letters; no other character can change.")
_CASE_ONLY = ("Replace only the final lowercase word of this run. Besides lowercase letters, only its "
              "initial letter may be capitalized, with nothing else changed.")


def _requested_capital(detail: dict, old_word: str, word: str) -> str:
    """The capital a request asks for, only when it is exactly the old word with its initial letter
    capitalized and this line offered that capital (a fit-qualified line with a proven, unique one)."""
    if (not old_word or len(word) != len(old_word) or word[1:] != old_word[1:] or
            old_word[0] not in LOWER or word[0] != old_word[0].upper()):
        raise ValueError(_CASE_ONLY)
    capital = word[0]
    slots = detail["slots"]
    entry = (detail.get("capitals") or {}).get(capital)
    known = detail["letters"].get(old_word[0]) if slots else None
    if (detail.get("capital") != capital or detail.get("fit") is None or entry is None or known is None or
            known[0] != slots[0]["code"] or entry[0] not in detail["glyph_boxes"] or
            entry[0] == slots[0]["code"]):
        raise ValueError(f"This line has no verified, unambiguous capital '{capital}' already embedded "
                         "(a missing capital cannot be added) with measured clear space to its neighbor, "
                         "so the initial letter cannot be capitalized.")
    return capital


def _new_codes(detail: dict, before: str, replacement: str) -> tuple[dict[int, int], bool]:
    """Slot number -> new byte, only when every changed letter is proven in every respect.

    The flag is True when any changed letter has a different advance, which is allowed only on a
    line with fit evidence and then changes the word's width (see _motion).
    """
    start, count = detail["start"], len(detail["slots"])
    if len(replacement) != len(before) or replacement[:start] != before[:start]:
        raise ValueError(_SAME_COUNT)
    capital = None
    if re.fullmatch(r"[a-z]+", replacement[start:]) is None:
        # The one other spelling: the same word with only its initial letter capitalized.
        capital = _requested_capital(detail, before[start:], replacement[start:])
    letters = detail["letters"]
    found: dict[int, int] = {}
    wider = False
    for number, (slot, new) in enumerate(zip(detail["slots"], replacement[start:])):
        old = slot["letter"]
        if old == new:
            continue
        if capital is not None:
            # _requested_capital proved this is the first letter, its own proven code and the one
            # proven capital. Check its fit even when both glyphs have the same advance.
            found[number] = detail["capitals"][capital][0]
            wider = True
            continue
        if old not in letters or letters[old][0] != slot["code"]:
            raise ValueError(f"The letter '{old}' has no unique, verified single-byte code in this font, "
                             "so it cannot be replaced.")
        if new not in letters:
            raise ValueError(f"This font has no verified, unambiguous '{new}' glyph already embedded "
                             "(a missing letter cannot be added), so the word cannot be respelled.")
        if letters[new][1] != letters[old][1] or letters[new][2] != letters[old][2]:
            # Only a line that proved it can absorb a change of width offers this, and only for
            # proven letters with a known outline box. Anything else keeps the old refusal.
            if new not in detail.get("fit_letters", {}).get(old, ()):
                raise ValueError(f"The letters '{old}' and '{new}' do not have exactly the same advance in "
                                 "this font, so the spacing would change.")
            wider = True
        found[number] = letters[new][0]
    if not found or count != len(replacement) - start:
        raise ValueError("Choose a replacement that changes the selected text.")
    return found, wider


def _inner_codes(detail: dict, before: str, replacement: str) -> dict[int, int]:
    """Slot number -> new byte for an inner word, only when every changed letter is proven in every respect.

    The word's place comes from the listed target, never from the request. Everything before and after
    it must be exactly the source's, the letter count is the same, the word stays lowercase ASCII and
    each changed letter has exactly the same /Widths and hmtx advance as the letter it replaces.
    """
    start, end = detail["start"], detail["end"]
    if (before != detail["text"] or not 0 < start < end < len(before) or
            before[start:end] != detail["word_text"] or end - start != len(detail["slots"])):
        raise ValueError(_STALE)
    if len(replacement) != len(before) or replacement[:start] != before[:start] or replacement[end:] != before[end:]:
        raise ValueError(_INNER_ONLY)
    word = replacement[start:end]
    if re.fullmatch(r"[a-z]+", word) is None:
        raise ValueError("Replace the selected word with lowercase letters only; capitals, digits, spaces and "
                         "punctuation cannot be added to it.")
    letters = detail["letters"]
    found: dict[int, int] = {}
    for number, (slot, new) in enumerate(zip(detail["slots"], word)):
        old = slot["letter"]
        if old == new:
            continue
        if old not in letters or letters[old][0] != slot["code"]:
            raise ValueError(f"The letter '{old}' has no unique, verified single-byte code in this font, "
                             "so it cannot be replaced.")
        if new not in letters:
            raise ValueError(f"This font has no verified, unambiguous '{new}' glyph already embedded "
                             "(a missing letter cannot be added), so the word cannot be respelled.")
        if letters[new][1] != letters[old][1] or letters[new][2] != letters[old][2]:
            raise ValueError(f"The letters '{old}' and '{new}' do not have exactly the same advance in "
                             "this font, so the spacing would change.")
        found[number] = letters[new][0]
    if not found:
        raise ValueError("Choose a replacement that changes the selected text.")
    return found


def _edit_inner(command: dict, apply: bool, source: bytes, digest: str, index: int, target_id: str,
                item: dict, detail: dict, replacement: str) -> dict:
    """Preview or apply the equal-advance respelling of a listed inner word."""
    if command.get("operation", "replace") != "replace" or not replacement:
        raise ValueError("The original-font option replaces the selected lowercase word only. Remove is unavailable.")
    if command.get("fontStrategy") is not None:
        raise ValueError("This target uses its original font. Preview without font substitution.")
    start, end = detail["start"], detail["end"]
    if item.get("wordStart") != start or item.get("wordEnd") != end or item["text"] != detail["text"]:
        raise ValueError(_STALE)
    # Offsets are the target's own. A request that names other offsets selected another word.
    for key, own in (("wordStart", start), ("wordEnd", end)):
        if key in command and (type(command[key]) is not int or command[key] != own):
            raise ValueError("The selected word does not match this target. List targets again.")
    before = item["text"]
    if replacement == before:
        raise ValueError("Choose a replacement that changes the selected text.")
    new_codes = _inner_codes(detail, before, replacement)
    with pikepdf.open(BytesIO(source)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    touched = detail["bounds"]
    run_rect = detail["run_rect"]
    core._assert_no_annotation_over_target(source, index, touched)
    contents = _rewritten_contents(source, index, detail, _changes(detail, new_codes))
    _verify_original_ink(source, index, geom, detail, new_codes)
    record = core._edit_record(command, source, digest, index, target_id, before, replacement)

    def mutate(output, page_obj) -> None:
        if not isinstance(page_obj.get(Name("/Contents")), pikepdf.Stream):
            raise ValueError("The page drawing instructions could not be inspected safely.")
        page_obj[Name("/Contents")] = output.make_stream(contents)

    final, affected = core._finish_pdf(source, source, index, touched, run_rect, run_rect,
                                       record, empty_after_removal=False, expected_render=None,
                                       page_mutator=mutate)
    _verify_output(source, final, index, geom, item, detail, new_codes, replacement)
    rendered = sha256(core._render_page(final, index).tobytes()).hexdigest()
    token = [digest, index, target_id, before, replacement, affected, ORIGINAL_FONT_INNER_WORD,
             detail["ordinal"], detail["op_index"], start, end, [slot["code"] for slot in detail["slots"]],
             sorted(new_codes.items()), detail["info"]["digest"], rendered]
    preview_id = sha256(json.dumps(token, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview this edit again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index, "targetId": target_id,
              "before": before, "after": replacement, "rect": item["rect"], "runRect": list(run_rect),
              "previewId": preview_id, "affectedLinks": affected, "provenance": record,
              "originalFontWord": True, "originalFont": item["originalFont"],
              "wordStart": start, "wordEnd": end}
    if not apply:
        crop = core._rect(geom, touched)
        result["beforeImage"] = core._png(source, index, crop)
        result["afterImage"] = core._png(final, index, crop)
        return result
    result["output"] = core.publish_new_pdf(
        command["output"], final,
        before_publish=lambda: core.require_current_snapshot(command["path"], digest))
    result["outputSha256"] = sha256(final).hexdigest()
    return result


def _resize(detail: dict, before: str, replacement: str) -> dict:
    """Plan of a length change of the final word, only when every part is proven.

    The new word is any lowercase word of at least one letter. Its leading letters shared with the old
    word are kept byte for byte; the old tail after them is taken out and the new tail put in, so the
    whole word is replaced when no leading letter is shared. Every new tail letter must be one the line
    offered (a proven single-code letter of this font with a known outline box). A line that offered no
    length change keeps the old, same-count refusal. The geometry (room, edge, clip, obstruction) is
    proven afterwards by _motion.
    """
    length = detail.get("length")
    if length is None or detail.get("fit") is None:
        raise ValueError(_SAME_COUNT)
    start = detail["start"]
    old_word = detail["word_text"]
    if before[start:] != old_word or before[:start] != detail["text"][:start]:
        raise ValueError(_STALE)
    word = replacement[start:]
    if replacement[:start] != before[:start] or re.fullmatch(r"[a-z]+", word) is None:
        raise ValueError("Replace only the final lowercase word of this run, with at least one lowercase "
                         "letter; no other character can change.")
    if len(word) > MAX_WORD or len(replacement) > core.MAX_REPLACEMENT:
        raise ValueError(f"The final lowercase word may have at most {MAX_WORD} letters.")
    # The letters both spellings share from the start stay exactly as they are (their bytes, origins
    # and spacing are untouched). Everything after them is the old tail taken out and the new tail put
    # in, which may be the whole word when no leading letter survives. The word begins where it began.
    keep = 0
    while keep < min(len(word), len(old_word)) and word[keep] == old_word[keep]:
        keep += 1
    letters = detail["letters"]
    boxes = detail["glyph_boxes"]
    for letter in word[keep:]:
        known = letters.get(letter)
        if known is None or letter not in length["letters"] or known[0] not in boxes:
            raise ValueError(f"This font has no verified, unambiguous '{letter}' glyph already embedded "
                             "(a missing letter cannot be added), so the word cannot be respelled.")
    old_codes = [slot["code"] for slot in detail["slots"]]
    word_codes = old_codes[:keep] + [letters[letter][0] for letter in word[keep:]]
    shape = detail["shape"]
    last = shape[-1] if shape else None
    if (not isinstance(last, bytes) or len(last) < len(old_codes) or
            last[len(last) - len(old_codes):] != bytes(old_codes)):
        raise ValueError(_STALE)
    tail = word_codes[keep:]
    resized = last[:len(last) - len(old_codes) + keep] + bytes(tail)
    if not resized or not word_codes:
        raise ValueError("Choose a replacement that keeps at least one letter of the word.")
    return {"keep": keep, "word": word, "word_codes": word_codes, "tail": tail, "text": replacement,
            "shape": tuple(shape[:-1]) + (resized,)}


def _union(boxes) -> tuple[float, float, float, float]:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _ink_boxes(detail: dict, origins: list[float], codes: list[int]) -> list[tuple[float, float, float, float]]:
    """Each word glyph's predicted ink box in page user space: its origin, baseline and outline box."""
    size, base, start = detail["size"], detail["y"], detail["start"]
    found = []
    for number, code in enumerate(codes):
        left, bottom, right, top = detail["glyph_boxes"][code]
        x = origins[start + number]
        found.append((x + left * size / 1000.0, base + bottom * size / 1000.0,
                      x + right * size / 1000.0, base + top * size / 1000.0))
    return found


def _motion(detail: dict, new_codes: dict[int, int], geom, resize: dict | None = None) -> dict:
    """Predicted geometry of a width-changing edit, and its fit proofs from real metrics.

    Each glyph origin comes from the font's /Widths advances and the retained TJ numbers, each
    ink extent from the embedded glyph's own outline box. Refuses unless the new word keeps the
    required clear space up to the right neighbor and the page edge, stays inside the clip, and
    nothing else on the page (earlier or later in paint order) lies where the word would sweep.

    With `resize` (a length change) the new run is the old one with its last string's trailing word
    bytes replaced, so every retained letter keeps its origin and only the tail differs (the whole
    word, when no leading letter is shared).
    """
    fit = detail.get("fit")
    if fit is None:
        raise ValueError("This line has no measured room for a word of a different width.")
    start = detail["start"]
    old_origins, old_end = _pen(detail)
    old_codes = [slot["code"] for slot in detail["slots"]]
    if resize is None:
        replaced = {start + number: code for number, code in new_codes.items()}
        new_origins, new_end = _pen(detail, replaced)
        new_word = [new_codes.get(number, code) for number, code in enumerate(old_codes)]
        old_changed = new_changed = sorted(new_codes)
        expected_count = len(detail["text"])
    else:
        replaced = {}
        new_origins, new_end = _pen({**detail, "shape": resize["shape"]})
        new_word = list(resize["word_codes"])
        old_changed = list(range(resize["keep"], len(old_codes)))
        new_changed = list(range(resize["keep"], len(new_word)))
        expected_count = start + len(new_word)
    if (len(old_origins) != len(detail["text"]) or len(new_origins) != expected_count or
            not (math.isfinite(old_end) and math.isfinite(new_end))):
        raise ValueError("The line's glyph positions could not be predicted.")
    if any(code not in detail["glyph_boxes"] for code in old_codes + new_word):
        raise ValueError("A word letter has no verified outline box, so its extent cannot be predicted.")
    old_ink = _ink_boxes(detail, old_origins, old_codes)
    new_ink = _ink_boxes(detail, new_origins, new_word)
    old_box, new_box = _union(old_ink), _union(new_ink)
    # A length change keeps every retained letter where it was; the tail is checked letter by letter.
    shifts = [new_origins[start + number] - old_origins[start + number]
              for number in range(len(old_codes) if resize is None else resize["keep"])]
    bounds = detail["bounds"]
    right = max(old_end, new_end, old_box[2], new_box[2])
    sweep = (min(old_box[0], new_box[0]) - 1.0, min(bounds[1], new_box[1]) - 1.0,
             right + MIN_CLEAR, max(bounds[3], new_box[3]) + 1.0)
    # Space up to the neighbor, and to the page edge.
    room = fit["neighbor"]["bounds"][0] - right
    if room < MIN_CLEAR:
        raise ValueError(f"The space between the edited word and its right neighbor would be too small "
                         f"({room:.1f} pt; at least {MIN_CLEAR:g} pt of clear space is required).")
    edge = geom.crop[2] - right
    if edge < MIN_CLEAR or not digit._inside((sweep[0], sweep[1], right, sweep[3]), geom.crop, 0.0):
        raise ValueError(f"The edited word would come too close to the page edge "
                         f"({edge:.1f} pt; at least {MIN_CLEAR:g} pt of clear space is required).")
    if detail.get("clip") is not None and not digit._inside(
            (new_box[0], new_box[1], right, new_box[3]), detail["clip"], digit.INK_MARGIN):
        raise ValueError("The edited word would reach the page's clip; edit refused.")
    # Obstructions on either side and in either paint order, within the swept band.
    for _, other in fit["band"]:
        if digit._may_cover(other, sweep):
            raise ValueError("Another drawing object lies where the edited word would be; edit refused.")
    ink_shift = new_box[2] - old_box[2]
    return {"replaced": replaced, "shifts": shifts, "old_origins": old_origins, "new_origins": new_origins,
            "old_end": old_end, "new_end": new_end, "old_box": old_box, "new_box": new_box,
            "old_extents": {"word": old_box, **{n: old_ink[n] for n in old_changed}},
            "new_extents": {"word": new_box, **{n: new_ink[n] for n in new_changed}},
            "right": right, "sweep": sweep,
            "rect_shift": ((new_end - old_end) + ink_shift) / 2.0,
            "bounds": (min(bounds[0], new_box[0]), min(bounds[1], new_box[1]),
                       max(bounds[2], right), max(bounds[3], new_box[3])),
            "original_ink": None}


def edit(command: dict, apply: bool, source: bytes, digest: str, index: int, target_id: str,
         item: dict, detail: dict, replacement: str) -> dict:
    """Preview or apply the same-font final-word edit of a listed target."""
    if detail.get("inner"):
        # An inner word has its own, narrower path: equal advances only.
        return _edit_inner(command, apply, source, digest, index, target_id, item, detail, replacement)
    if command.get("operation", "replace") != "replace" or not replacement:
        raise ValueError("The original-font option replaces the final lowercase word only. Remove is unavailable.")
    if command.get("fontStrategy") is not None:
        raise ValueError("This target uses its original font. Preview without font substitution.")
    before = item["text"]
    if replacement == before:
        raise ValueError("Choose a replacement that changes the selected text.")
    resize = None
    if len(replacement) != len(before):
        # A different letter count is only the length change of a line that proved it.
        resize = _resize(detail, before, replacement)
        new_codes, wider = {}, True
    else:
        new_codes, wider = _new_codes(detail, before, replacement)
    with pikepdf.open(BytesIO(source)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    # The plain, equal-advance path has no motion and is exactly as it always was. A change of
    # width needs the whole fit proof first: predicted geometry, clear space, no obstruction.
    motion = _motion(detail, new_codes, geom, resize) if wider else None
    touched = detail["bounds"] if motion is None else motion["bounds"]
    after_rect = item["rect"] if motion is None else [
        item["rect"][0], item["rect"][1], item["rect"][2] + motion["rect_shift"] / geom.crop_w,
        item["rect"][3]]
    core._assert_no_annotation_over_target(source, index, touched)
    if resize is not None:
        contents = _resized_contents(source, index, detail, resize)
        original_ink = _verify_original_ink(source, index, geom, detail, new_codes, motion,
                                            range(resize["keep"], len(detail["slots"])))
    else:
        contents = _rewritten_contents(source, index, detail, _changes(detail, new_codes))
        original_ink = _verify_original_ink(source, index, geom, detail, new_codes, motion)
    if motion is not None:
        motion["original_ink"] = original_ink
    record = core._edit_record(command, source, digest, index, target_id, before, replacement)

    def mutate(output, page_obj) -> None:
        if not isinstance(page_obj.get(Name("/Contents")), pikepdf.Stream):
            raise ValueError("The page drawing instructions could not be inspected safely.")
        page_obj[Name("/Contents")] = output.make_stream(contents)

    final, affected = core._finish_pdf(source, source, index, touched, item["rect"], after_rect,
                                       record, empty_after_removal=False, expected_render=None,
                                       page_mutator=mutate)
    _verify_output(source, final, index, geom, item, detail, new_codes, replacement, motion, resize)
    rendered = sha256(core._render_page(final, index).tobytes()).hexdigest()
    kind = (ORIGINAL_FONT_WORD if motion is None else
            ORIGINAL_FONT_WORD_FIT if resize is None else ORIGINAL_FONT_WORD_LENGTH)
    token = [digest, index, target_id, before, replacement, affected, kind,
             detail["ordinal"], detail["op_index"], [slot["code"] for slot in detail["slots"]],
             sorted(new_codes.items()) if resize is None else list(resize["word_codes"]),
             detail["info"]["digest"], rendered]
    if motion is not None:
        token.append(detail["fit"]["neighbor"]["op_index"])
    preview_id = sha256(json.dumps(token, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview this edit again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index, "targetId": target_id,
              "before": before, "after": replacement, "rect": item["rect"], "previewId": preview_id,
              "affectedLinks": affected, "provenance": record, "originalFontWord": True,
              "originalFont": item["originalFont"]}
    if motion is not None:
        result["fitQualified"] = True
    if resize is not None:
        result["lengthChanged"] = True
    if not apply:
        crop = core._rect(geom, touched)
        result["beforeImage"] = core._png(source, index, crop)
        result["afterImage"] = core._png(final, index, crop)
        return result
    result["output"] = core.publish_new_pdf(
        command["output"], final,
        before_publish=lambda: core.require_current_snapshot(command["path"], digest))
    result["outputSha256"] = sha256(final).hexdigest()
    return result
