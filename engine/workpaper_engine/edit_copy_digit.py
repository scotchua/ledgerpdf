"""Original-font replacement of one final decimal digit in an embedded text run.

This is deliberately narrow. A run qualifies only when the page's own drawing
instructions, decoded through the font's own single-byte /ToUnicode map, and
PDFium's actual text objects agree on its text, place, size and font program.
The run must be one ordinary horizontal Tj/TJ in the verified regular
LiberationSans subset. Its final shown byte must decode to an ASCII digit, and
the replacement must be a different digit the font already encodes with exactly
the same /Widths advance. Both the old and the new digit must also draw the real
digit outline, proven against a trusted local LiberationSans reference (see
edit_copy_glyphs), because a /ToUnicode label alone can be wrong. Nothing is reflowed, drawn over or regenerated: one
byte of one string operand changes in a newly owned page Contents stream, and the
original resources, font program, clip, matrices, colors and other objects are
the source's own. The finished copy is reopened and must prove all of that again.
"""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from itertools import islice
import json
import math
import ctypes

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import ImageChops

from . import edit_copy as core
from . import edit_copy_glyphs as glyphs
from .geometry import page_geom

ORIGINAL_FONT_DIGIT = "original-font-final-digit"
MAX_CONTENT_BYTES = 262_144
MAX_CONTENT_OPERATIONS = 20_000
MAX_PAGE_OBJECTS = 20_000
MAX_SHOWN_ARRAY = 4096
PAIR_BUDGET = 4_000_000
NEUTRAL_CLIP_TOLERANCE = .25
INK_MARGIN = 4.0
_DIGITS = "0123456789"
_PATH_OPERANDS = {"m": 2, "l": 2, "c": 6, "v": 4, "y": 4, "h": 0, "S": 0, "s": 0, "f": 0, "F": 0,
                  "f*": 0, "B": 0, "B*": 0, "b": 0, "b*": 0, "n": 0}
_PAINTING = frozenset({"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"})
_COLOR_OPERANDS = {"rg": 3, "g": 1, "RG": 3, "G": 1}
_NOT_NUMBER = (String, Name, Array, Dictionary, pikepdf.Stream, pikepdf.Operator)


def _number(value) -> float:
    if isinstance(value, bool) or isinstance(value, _NOT_NUMBER):
        raise ValueError("Unsupported page content operand.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError, ArithmeticError) as exc:
        raise ValueError("Unsupported page content operand.") from exc
    if not math.isfinite(number):
        raise ValueError("Unsupported page content operand.")
    return number


def _page_stream(page_obj):
    """The page's one Contents stream when its decoded size is bounded, else None."""
    contents = page_obj.get(Name("/Contents"))
    if not isinstance(contents, pikepdf.Stream):
        return None
    if core._bounded_stream_bytes(contents, MAX_CONTENT_BYTES) is None:
        return None
    return contents


def _neutral_clip(rect, geom) -> tuple[float, float, float, float] | None:
    x, y, width, height = rect
    if width <= 0 or height <= 0:
        return None
    left, bottom, right, top = x, y, x + width, y + height
    cx0, cy0, cx1, cy1 = geom.crop
    slack = NEUTRAL_CLIP_TOLERANCE
    if left <= cx0 + slack and bottom <= cy0 + slack and right >= cx1 - slack and top >= cy1 - slack:
        return left, bottom, right, top
    return None


def _shown_strings(operator: str, operands: list) -> list[tuple[int | None, bytes]] | None:
    if len(operands) != 1:
        return None
    value = operands[0]
    if operator == "Tj":
        return [(None, bytes(value))] if isinstance(value, String) else None
    if not isinstance(value, Array) or len(value) > MAX_SHOWN_ARRAY:
        return None
    found = []
    for position, item in enumerate(value):
        if isinstance(item, String):
            found.append((position, bytes(item)))
        else:
            _number(item)
    return found


def _shape(operator: str, operands: list) -> tuple:
    """The shown strings and TJ adjustments of one operation, exactly as drawn."""
    value = operands[0]
    if operator == "Tj":
        return (bytes(value),)
    return tuple(bytes(item) if isinstance(item, String) else round(_number(item), 6) for item in value)


def _scan(instructions: list, geom) -> dict | None:
    """Every text-showing operation of an ordinary page, or None for anything else.

    Only a small closed vocabulary is admitted: no transforms (cm, Tm), graphics
    state dictionaries, text spacing, XObjects, marked content or inline images.
    A clip may appear only as the one neutral full-page rectangle before any text,
    and that rectangle must be the whole pending path (no older subpath that could
    add a hole). Saves and restores must balance by the end of the page.
    """
    try:
        return _scan_instructions(instructions, geom)
    except (ValueError, TypeError, IndexError, AttributeError, OverflowError, KeyError):
        return None


def _scan_instructions(instructions: list, geom) -> dict | None:
    if not 1 <= len(instructions) <= MAX_CONTENT_OPERATIONS:
        return None
    stack: list = []
    font = None
    in_text = False
    seen_text = painted = fresh = False
    clip = None
    last_rect = None
    pending: list[str] = []
    x = y = 0.0
    entries = []
    for position, instruction in enumerate(instructions):
        operator = str(instruction.operator)
        operands = list(instruction.operands)
        if operator == "q":
            if in_text or operands or pending or len(stack) >= 32:
                return None
            stack.append(font)
        elif operator == "Q":
            if in_text or operands or pending or not stack:
                return None
            font = stack.pop()
        elif operator == "w":
            if in_text or len(operands) != 1 or _number(operands[0]) < 0:
                return None
        elif operator in _COLOR_OPERANDS:
            if len(operands) != _COLOR_OPERANDS[operator] or any(not 0 <= _number(v) <= 1 for v in operands):
                return None
        elif operator == "re":
            if in_text or len(operands) != 4:
                return None
            last_rect = position, tuple(_number(v) for v in operands)
            pending.append("re")
        elif operator in ("W", "W*"):
            following = instructions[position + 1] if position + 1 < len(instructions) else None
            # The one rectangle just drawn must be the entire pending path.
            if (in_text or operands or clip is not None or seen_text or painted or len(stack) != 1 or
                    pending != ["re"] or last_rect is None or last_rect[0] != position - 1 or
                    following is None or str(following.operator) != "n" or list(following.operands)):
                return None
            clip = _neutral_clip(last_rect[1], geom)
            if clip is None:
                return None
        elif operator in _PATH_OPERANDS:
            if in_text or len(operands) != _PATH_OPERANDS[operator]:
                return None
            for value in operands:
                _number(value)
            painted = painted or operator in _PAINTING
            if operator == "n" or operator in _PAINTING:
                pending = []
            else:
                pending.append(operator)
        elif operator == "BT":
            if in_text or operands or pending:
                return None
            in_text = seen_text = fresh = True
            x = y = 0.0
        elif operator == "ET":
            if not in_text or operands:
                return None
            in_text = fresh = False
        elif operator == "Td":
            if not in_text or len(operands) != 2:
                return None
            x += _number(operands[0])
            y += _number(operands[1])
            fresh = True
        elif operator == "Tf":
            if len(operands) != 2 or not isinstance(operands[0], Name):
                return None
            size = _number(operands[1])
            if size <= 0:
                return None
            font = (str(operands[0]), size)
        elif operator in ("Tj", "TJ"):
            # Right after BT or Td the text matrix is the line matrix, so the place is exact.
            if not in_text or not fresh or font is None:
                return None
            strings = _shown_strings(operator, operands)
            if not strings or not any(data for _, data in strings):
                return None
            entries.append({"index": position, "font": font[0], "size": font[1], "x": x, "y": y,
                            "operator": operator, "strings": strings,
                            "shape": _shape(operator, operands)})
            fresh = False
        else:
            return None
    if in_text or stack or pending:
        return None
    return {"entries": entries, "clip": clip}


def _font_info(font) -> dict | None:
    """Code-level facts of one simple TrueType subset from its own /Widths and /ToUnicode."""
    full = str(font.get(Name("/BaseFont"), "")).lstrip("/")
    if not core._SUBSET_NAME.fullmatch(full) or full.split("+", 1)[1] != core.SUBSET_GROUP_SOURCE:
        return None
    to_unicode = font.get(Name("/ToUnicode"))
    if (font.get(Name("/Subtype")) != Name("/TrueType") or Name("/Encoding") in font or
            not isinstance(to_unicode, pikepdf.Stream) or Name("/UseCMap") in to_unicode):
        return None
    try:
        first, last = int(font.get(Name("/FirstChar"))), int(font.get(Name("/LastChar")))
        table = font.get(Name("/Widths"))
        if not 0 <= first <= last <= 255 or not isinstance(table, Array) or len(table) != last - first + 1:
            return None
        widths = [_number(value) for value in table]
        if any(not 0 <= value <= 2000 for value in widths):
            return None
        encoded = core._bounded_stream_bytes(to_unicode, core.MAX_TO_UNICODE_BYTES)
        mapping = core._simple_to_unicode(encoded.decode("latin-1")) if encoded is not None else None
    except (TypeError, ValueError, OverflowError, pikepdf.PdfError):
        return None
    if not mapping:
        return None
    by_char: dict[str, list[int]] = {}
    for code, char in sorted(mapping.items()):
        by_char.setdefault(char, []).append(code)
    return {"full": full, "first": first, "last": last, "widths": widths,
            "codes": mapping, "by_char": by_char}


def _font_program(font, digest: str) -> bytes | None:
    """The symbolic simple font's embedded program, only when it is the admitted one."""
    descriptor = font.get(Name("/FontDescriptor"))
    stream = descriptor.get(Name("/FontFile2")) if isinstance(descriptor, Dictionary) else None
    if not isinstance(stream, pikepdf.Stream):
        return None
    try:
        flags = int(descriptor.get(Name("/Flags")))
    except (TypeError, ValueError, OverflowError):
        return None
    if not flags & 4 or flags & 32:
        return None
    program = core._bounded_stream_bytes(stream, core.MAX_SOURCE_FONT_BYTES)
    return program if program is not None and sha256(program).hexdigest() == digest else None


def _plan(data: bytes, page_index: int) -> dict | None:
    """Page drawing facts plus the admitted fonts the page's text runs actually use."""
    with pikepdf.open(BytesIO(data)) as pdf:
        page_obj = pdf.pages[page_index].obj
        geom = page_geom(page_obj)
        if geom.rotate != 0:
            return None
        stream = _page_stream(page_obj)
        if stream is None:
            return None
        scanned = _scan(list(pikepdf.parse_content_stream(stream)), geom)
        if scanned is None or not scanned["entries"]:
            return None
        resources = core._effective_resources(page_obj)
        fonts = resources.get(Name("/Font")) if isinstance(resources, Dictionary) else None
        if not isinstance(fonts, Dictionary) or len(fonts) > 512:
            return None
        infos = {}
        for name in sorted({entry["font"] for entry in scanned["entries"]}):
            font = fonts.get(name)
            info = _font_info(font) if isinstance(font, Dictionary) else None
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
            program = _font_program(fonts.get(name), entry[1])
            if program is None:
                continue
            # The label is not proof: each digit code must draw the real digit outline.
            digit_codes = {code: char for code, char in info["codes"].items() if char in _DIGITS}
            verified = glyphs.verified_digit_codes(program, digit_codes, info["first"], info["widths"])
            usable[name] = {**info, "digest": entry[1], "verified": verified}
    return {"entries": scanned["entries"], "clip": scanned["clip"], "fonts": usable, "admitted": admitted}


def _digit_choices(info: dict, old_code: int) -> tuple[str, dict[str, int]] | None:
    """The final digit and each different digit with one code and the very same advance."""
    old = info["codes"].get(old_code)
    if old is None or old not in _DIGITS or info["by_char"].get(old) != [old_code]:
        return None
    # `verified` (set by _plan) holds the codes proven to draw their labeled digit.
    verified = info.get("verified")
    if verified is not None and old_code not in verified:
        return None
    first, last = info["first"], info["last"]
    if not first <= old_code <= last:
        return None
    old_width = info["widths"][old_code - first]
    if old_width <= 0:
        return None
    choices = {}
    for digit in _DIGITS:
        codes = info["by_char"].get(digit)
        if digit == old or not codes or len(codes) != 1:
            continue
        code = codes[0]
        if verified is not None and code not in verified:
            continue
        if first <= code <= last and info["widths"][code - first] == old_width:
            choices[digit] = code
    return old, choices


def _operator_text(entry: dict, info: dict | None) -> str | None:
    """The text one operation shows, decoded only through its own admitted font map."""
    if info is None:
        return None
    mapping = info["codes"]
    codes = b"".join(data for _, data in entry["strings"])
    if not codes or any(code not in mapping for code in codes):
        return None
    return "".join(mapping[code] for code in codes)


def _coincident(entries: list, rects: list, decoded: list, one: int, other: int) -> bool:
    """The same drawing at the same place: decoded text, position, size and bounds all agree.

    PDFium may extract nothing from the second of two exactly superimposed runs, so this
    never depends on its text. Without a decoded text for both, the font resource and the
    exact operands must agree instead.
    """
    a, b = entries[one], entries[other]
    if (abs(a["x"] - b["x"]) > .001 or abs(a["y"] - b["y"]) > .001 or abs(a["size"] - b["size"]) > .001 or
            any(abs(p - q) > .0005 for p, q in zip(rects[one], rects[other]))):
        return False
    if decoded[one] is not None and decoded[other] is not None:
        return decoded[one] == decoded[other]
    return a["font"] == b["font"] and a["shape"] == b["shape"]


def _decode(entry: dict, info: dict) -> dict | None:
    if info.get("verified") is None:
        return None
    mapping = info["codes"]
    shown = [(position, data) for position, data in entry["strings"] if data]
    codes = b"".join(data for _, data in entry["strings"])
    if not shown or any(code not in mapping or not info["first"] <= code <= info["last"] for code in codes):
        return None
    text = "".join(mapping[code] for code in codes)
    position, last = shown[-1]
    choice = _digit_choices(info, last[-1])
    if (choice is None or not choice[1] or not text or text[-1] != choice[0] or text != text.strip() or
            len(text) > 256 or not text.isprintable()):
        return None
    return {"text": text, "string_pos": position, "string_bytes": last, "old_code": last[-1],
            "old_digit": choice[0], "choices": choice[1]}


def _overlaps(a, b, slack: float = .05) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > slack and min(a[3], b[3]) - max(a[1], b[1]) > slack


def _may_cover(bounds, box) -> bool:
    """Whether a later object's reported bounds could paint over the digit's box.

    Conservative: unreadable, non-finite or inverted bounds count as covering. A box with
    no area (a zero-width or zero-height report) counts when it lies on or inside the digit's
    box, because an empty report does not prove nothing is drawn there. Only a box that is
    clear of the digit, or that merely grazes it within the overlap slack, is ignored.
    """
    if bounds is None or len(bounds) != 4 or not all(math.isfinite(v) for v in bounds):
        return True
    if bounds[0] > bounds[2] or bounds[1] > bounds[3]:
        return True
    if _overlaps(bounds, box):
        return True
    empty = bounds[2] - bounds[0] <= .05 or bounds[3] - bounds[1] <= .05
    return empty and bounds[0] <= box[2] and bounds[2] >= box[0] and bounds[1] <= box[3] and bounds[3] >= box[1]


def _inside(box, clip, margin: float) -> bool:
    return (box[0] >= clip[0] + margin and box[1] >= clip[1] + margin and
            box[2] <= clip[2] - margin and box[3] <= clip[3] - margin)


def _own_chars(textpage, owned: dict[int, list[int]], pointer: int, text: str) -> list[int] | None:
    """Text-page indexes that are exactly this object's own, contiguous characters."""
    indexes = owned.get(pointer)
    if (not indexes or len(indexes) != len(text) or
            indexes != list(range(indexes[0], indexes[0] + len(text))) or
            textpage.get_text_range(indexes[0], len(text)) != text):
        return None
    return indexes


def _pointer(obj) -> int | None:
    return ctypes.cast(obj.raw, ctypes.c_void_p).value


def discover(data: bytes, page_index: int, source_hash: str, page, textpage, geom) -> list[tuple[dict, dict]]:
    """Replace-only final-digit choices for the open page. Fails closed, never raises."""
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
    pointers = {ordinal: _pointer(obj) for ordinal, _, obj, _, _ in prelim}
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
    position_of = {_pointer(obj): i for i, obj in enumerate(everything)}
    font_cache: dict[int, str | None] = {}
    found = []
    for ordinal, entry, obj, info, decoded in prelim:
        text = decoded["text"]
        eligible, source = core._eligible(obj, geom, plan["admitted"], font_cache)
        if (not eligible or source is None or source[0] != info["full"] or source[1] != "regular" or
                source[2] != core.SUBSET_GROUP_SOURCE or
                core._text_of(obj, textpage).rstrip(" ") != text):
            continue
        indexes = _own_chars(textpage, owned, pointers[ordinal], text)
        if indexes is None or textpage.get_text_range(indexes[-1], 1) != decoded["old_digit"]:
            continue
        box = tuple(textpage.get_charbox(indexes[-1]))
        origin = _char_origin(textpage, indexes[-1])
        bounds = tuple(bounds_of[ordinal])
        if (not all(math.isfinite(v) for v in box) or box[0] >= box[2] or box[1] >= box[3] or
                box[0] < bounds[0] - .5 or box[2] > bounds[2] + .5 or
                box[1] < bounds[1] - .5 or box[3] > bounds[3] + .5):
            continue
        if plan["clip"] is not None and not (_inside(bounds, plan["clip"], INK_MARGIN) and
                                              _inside(box, plan["clip"], INK_MARGIN)):
            continue
        # Same drawing at the same place twice cannot be told apart: refuse both. PDFium may
        # extract nothing from the second one, so compare the operators, not its string.
        if any(other != ordinal and
               ((texts[other] == texts[ordinal] and
                 all(abs(a - b) <= .0005 for a, b in zip(rects[other], rects[ordinal]))) or
                _coincident(entries, rects, operator_text, ordinal, other))
               for other in range(len(texts))):
            continue
        # No later object of any kind may touch the digit. A font's label for a glyph (even a
        # space) does not prove the glyph is blank, so decoded whitespace is no exception;
        # only a later object clear of the digit is ignored.
        if any(_may_cover(all_bounds[later], box)
               for later in range(position_of[pointers[ordinal]] + 1, len(everything))):
            continue
        matrix = obj.get_matrix().get()
        identity = [ORIGINAL_FONT_DIGIT, source_hash, page_index, ordinal, entry["index"], text,
                    [round(v, 4) for v in bounds], [round(v, 4) for v in matrix],
                    info["full"], info["digest"], decoded["old_code"]]
        identifier = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
        item = {"id": identifier, "text": text, "rect": rects[ordinal],
                "row": core._row_text(rows, bounds, text), "replaceOnly": True,
                "originalFontDigit": True, "replacementDigits": sorted(decoded["choices"]),
                "originalFont": info["full"]}
        detail = {"digit": True, "ordinal": ordinal, "op_index": entry["index"],
                  "string_pos": decoded["string_pos"], "string_bytes": decoded["string_bytes"],
                  "old_code": decoded["old_code"], "old_digit": decoded["old_digit"],
                  "choices": dict(decoded["choices"]), "bounds": bounds, "box": box, "origin": origin,
                  "font": entry["font"], "info": {"full": info["full"], "digest": info["digest"]}}
        found.append((item, detail))
    found.sort(key=lambda pair: pair[1]["ordinal"])
    return found


def _swap_string(instruction, detail: dict, expected_last: int, tail: bytes):
    """A copy of the one text-showing instruction whose target string ends with `tail`."""
    operator = str(instruction.operator)
    operands = list(instruction.operands)
    if operator not in ("Tj", "TJ") or len(operands) != 1:
        raise ValueError("The source drawing instruction changed. List targets again.")
    if operator == "Tj":
        if detail["string_pos"] is not None or not isinstance(operands[0], String):
            raise ValueError("The source drawing instruction changed. List targets again.")
        data = bytes(operands[0])
        items = None
    else:
        if not isinstance(operands[0], Array):
            raise ValueError("The source drawing instruction changed. List targets again.")
        items = list(operands[0])
        position = detail["string_pos"]
        if not isinstance(position, int) or not 0 <= position < len(items) or not isinstance(items[position], String):
            raise ValueError("The source drawing instruction changed. List targets again.")
        data = bytes(items[position])
    if not data or data[-1] != expected_last:
        raise ValueError("The source drawing instruction changed. List targets again.")
    changed = String(data[:-1] + tail)
    if items is None:
        new_operands = [changed]
    else:
        items[detail["string_pos"]] = changed
        new_operands = [Array(items)]
    return pikepdf.ContentStreamInstruction(new_operands, pikepdf.Operator(operator)), data


def _parsed(stream) -> list:
    instructions = list(pikepdf.parse_content_stream(stream))
    if not 1 <= len(instructions) <= MAX_CONTENT_OPERATIONS:
        raise ValueError("The page drawing instructions could not be inspected safely.")
    return instructions


def _rewritten_contents(source: bytes, index: int, detail: dict, new_code: int) -> bytes:
    with pikepdf.open(BytesIO(source)) as pdf:
        stream = _page_stream(pdf.pages[index].obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = _parsed(stream)
        position = detail["op_index"]
        if not 0 <= position < len(instructions):
            raise ValueError("The source drawing instruction changed. List targets again.")
        instructions[position], old = _swap_string(instructions[position], detail,
                                                   detail["old_code"], bytes([new_code]))
        if old != detail["string_bytes"]:
            raise ValueError("The source drawing instruction changed. List targets again.")
        return pikepdf.unparse_content_stream(instructions)


def _without_final_digit(page: bytes, index: int, detail: dict, current_code: int) -> bytes:
    """Evidence copy: the page with only its final digit (whose code is `current_code`) not drawn."""
    with pikepdf.open(BytesIO(page)) as pdf:
        page_obj = pdf.pages[index].obj
        stream = _page_stream(page_obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = _parsed(stream)
        position = detail["op_index"]
        instructions[position], _ = _swap_string(instructions[position], detail, current_code, b"")
        page_obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        output = BytesIO()
        pdf.save(output)
        return output.getvalue()


def _parts(instruction) -> list:
    parts = []
    for operand in instruction.operands:
        if isinstance(operand, String):
            parts.append(("s", bytes(operand)))
        elif isinstance(operand, Array):
            parts.append(("a", tuple(("s", bytes(item)) if isinstance(item, String) else ("n", _number(item))
                                     for item in operand)))
        else:
            parts.append(("o", str(operand)))
    return parts


def _content_proof(data: bytes, index: int, position: int) -> tuple[int, bytes, str, list]:
    with pikepdf.open(BytesIO(data)) as pdf:
        stream = _page_stream(pdf.pages[index].obj)
        if stream is None:
            raise ValueError("The page drawing instructions could not be inspected safely.")
        instructions = _parsed(stream)
        if not 0 <= position < len(instructions):
            raise ValueError("The page drawing instructions changed.")
        rest = pikepdf.unparse_content_stream(instructions[:position] + instructions[position + 1:])
        target = instructions[position]
        return len(instructions), rest, str(target.operator), _parts(target)


def _verify_content(source: bytes, final: bytes, index: int, detail: dict, new_code: int) -> None:
    """Only one byte of one string operand differs; every other instruction is identical."""
    position = detail["op_index"]
    before = _content_proof(source, index, position)
    after = _content_proof(final, index, position)
    if before[0] != after[0] or before[1] != after[1] or before[2] != after[2]:
        raise ValueError("The saved page drawing changed outside the one final digit.")
    expected = []
    for part in before[3]:
        if part[0] == "s":
            expected.append(("s", part[1][:-1] + bytes([new_code])))
        elif part[0] == "a" and detail["string_pos"] is not None:
            items = list(part[1])
            kind, data = items[detail["string_pos"]]
            if kind != "s" or not data or data[-1] != detail["old_code"]:
                raise ValueError("The saved page drawing changed outside the one final digit.")
            items[detail["string_pos"]] = ("s", data[:-1] + bytes([new_code]))
            expected.append(("a", tuple(items)))
        else:
            expected.append(part)
    if expected != after[3]:
        raise ValueError("The saved page drawing changed outside the one final digit.")


def _font_proof(data: bytes, index: int, name: str) -> tuple:
    with pikepdf.open(BytesIO(data)) as pdf:
        page_obj = pdf.pages[index].obj
        resources = core._effective_resources(page_obj)
        fonts = resources.get(Name("/Font")) if isinstance(resources, Dictionary) else None
        font = fonts.get(name) if isinstance(fonts, Dictionary) else None
        if not isinstance(font, Dictionary):
            raise ValueError("The saved page lost the selected font resource.")
        descriptor = font.get(Name("/FontDescriptor"))
        return (sha256(descriptor[Name("/FontFile2")].read_bytes()).hexdigest(),
                sha256(font[Name("/ToUnicode")].read_bytes()).hexdigest(),
                [_number(value) for value in font[Name("/Widths")]],
                str(font[Name("/BaseFont")]), sorted(str(key) for key in fonts.keys()),
                sorted(str(key) for key in page_obj.keys() if str(key) not in ("/Contents", "/Thumb")),
                list(page_geom(page_obj).crop))


def _snapshot(data: bytes, index: int) -> list[dict]:
    with pikepdf.open(BytesIO(data)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    found = []
    cache: dict[int, str | None] = {}
    with pdfium.PdfDocument(data) as document:
        page = document[index]
        textpage = page.get_textpage()
        try:
            for obj in islice(page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1),
                              core.MAX_PAGE_TEXT_OBJECTS + 1):
                if len(found) >= core.MAX_PAGE_TEXT_OBJECTS:
                    raise ValueError("This page has too many individual text objects to edit safely.")
                color = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
                if not raw.FPDFPageObj_GetFillColor(obj, *[ctypes.byref(c) for c in color]):
                    raise ValueError("A saved text object has no readable color.")
                found.append({"text": " ".join(core._text_of(obj, textpage).split()),
                              "rect": core._rect(geom, obj.get_bounds()), "size": obj.get_font_size(),
                              "matrix": tuple(obj.get_matrix().get()),
                              "digest": core._pdfium_font_digest(obj.get_font(), cache),
                              "color": tuple(c.value for c in color)})
        finally:
            textpage.close()
    return found


def _same_object(a: dict, b: dict, rect_tolerance: float = .0001) -> bool:
    return (a["text"] == b["text"] and a["digest"] == b["digest"] and a["color"] == b["color"] and
            abs(a["size"] - b["size"]) <= .0001 and
            all(abs(x - y) <= rect_tolerance for x, y in zip(a["rect"], b["rect"])) and
            all(abs(x - y) <= .0001 for x, y in zip(a["matrix"], b["matrix"])))


def _char_origin(textpage, index: int) -> tuple[float, float]:
    x, y = ctypes.c_double(), ctypes.c_double()
    if not raw.FPDFText_GetCharOrigin(textpage.raw, index, ctypes.byref(x), ctypes.byref(y)):
        raise ValueError("A text character has no readable origin.")
    if not (math.isfinite(x.value) and math.isfinite(y.value)):
        raise ValueError("A text character has no readable origin.")
    return x.value, y.value


def _final_char(final: bytes, index: int, ordinal: int, text: str) -> tuple[tuple[float, ...], tuple[float, float]]:
    """The saved object's own final character box and origin, after proving its whole text."""
    with pdfium.PdfDocument(final) as document:
        page = document[index]
        textpage = page.get_textpage()
        try:
            objects = list(islice(page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1),
                                  core.MAX_PAGE_TEXT_OBJECTS + 1))
            if not 0 <= ordinal < len(objects):
                raise ValueError("The saved selected text run is missing.")
            pointer = _pointer(objects[ordinal])
            ownership = core._text_ownership(textpage, {pointer})
            indexes = _own_chars(textpage, ownership[0], pointer, text) if ownership and pointer else None
            if indexes is None:
                raise ValueError("The saved page does not show the full selected text at its own location.")
            box = tuple(textpage.get_charbox(indexes[-1]))
            origin = _char_origin(textpage, indexes[-1])
        finally:
            textpage.close()
    if not all(math.isfinite(v) for v in box) or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("The saved final digit has no readable box.")
    return box, origin


def _region(boxes, geom, image, pad: int) -> tuple[int, int, int, int]:
    cx0, _, _, cy1 = geom.crop
    scale_x, scale_y = image.width / geom.crop_w, image.height / geom.crop_h
    left = min(b[0] for b in boxes)
    bottom = min(b[1] for b in boxes)
    right = max(b[2] for b in boxes)
    top = max(b[3] for b in boxes)
    return (max(0, math.floor((left - cx0) * scale_x) - pad), max(0, math.floor((cy1 - top) * scale_y) - pad),
            min(image.width, math.ceil((right - cx0) * scale_x) + pad),
            min(image.height, math.ceil((cy1 - bottom) * scale_y) + pad))


def _within(box, region) -> bool:
    return region[0] <= box[0] and region[1] <= box[1] and box[2] <= region[2] and box[3] <= region[3]


def _verify_original_ink(source: bytes, index: int, geom, detail: dict) -> None:
    """The selected original final digit must itself paint ink: render the source without it."""
    before = core._render_page(source, index)
    with pdfium.PdfDocument(_without_final_digit(source, index, detail, detail["old_code"])) as document:
        without = core._render_open_page(document[index])
    if without.size != before.size:
        raise ValueError("The original page changed its rendered dimensions.")
    ink = ImageChops.difference(before, without).convert("L").point(lambda v: 255 if v >= 12 else 0).getbbox()
    if ink is None:
        raise ValueError("The original final digit has no visible ink on the source page, "
                         "so a replacement would not visibly change the page.")
    if not _within(ink, _region([detail["box"]], geom, before, 4)):
        raise ValueError("The original final digit changed ink outside its own place.")


def _verify_render(source: bytes, final: bytes, index: int, geom, detail: dict, new_code: int,
                   boxes: list) -> None:
    before = core._render_page(source, index)
    after = core._render_page(final, index)
    if before.size != after.size:
        raise ValueError("The edited page changed its rendered dimensions.")
    region = _region(boxes, geom, before, 4)
    changed = ImageChops.difference(before, after).convert("L").point(lambda v: 255 if v >= 12 else 0).getbbox()
    if changed is None:
        raise ValueError("The digit replacement did not visibly change the page.")
    if not _within(changed, region):
        raise ValueError("The PDF renderer changed ink outside the final digit.")
    outside_before, outside_after = before.copy(), after.copy()
    outside_before.paste((255, 255, 255), region)
    outside_after.paste((255, 255, 255), region)
    if ImageChops.difference(outside_before, outside_after).getbbox() is not None:
        raise ValueError("The PDF renderer changed ink outside the final digit.")
    # The new digit itself must paint ink: render the saved page without drawing it.
    with pdfium.PdfDocument(_without_final_digit(final, index, detail, new_code)) as document:
        without = core._render_open_page(document[index])
    painted = ImageChops.difference(after, without).convert("L").point(lambda v: 255 if v >= 12 else 0).getbbox()
    if painted is None:
        raise ValueError("The replacement digit has no visible ink in this font.")
    if not _within(painted, region):
        raise ValueError("The replacement digit changed ink outside its own place.")


def _verify_output(source: bytes, final: bytes, index: int, geom, item: dict, detail: dict,
                   new_code: int, replacement: str) -> None:
    _verify_content(source, final, index, detail, new_code)
    proof = _font_proof(source, index, detail["font"])
    if proof != _font_proof(final, index, detail["font"]) or proof[0] != detail["info"]["digest"]:
        raise ValueError("The saved page does not keep the source font and page resources.")
    ordinal = detail["ordinal"]
    old_objects, new_objects = _snapshot(source, index), _snapshot(final, index)
    if len(old_objects) != len(new_objects) or not 0 <= ordinal < len(old_objects):
        raise ValueError("The saved page lost or gained printed text.")
    old_text, new_text = " ".join(item["text"].split()), " ".join(replacement.split())
    for position, (a, b) in enumerate(zip(old_objects, new_objects)):
        if position != ordinal:
            if not _same_object(a, b):
                raise ValueError("The digit edit moved or changed another printed text occurrence.")
            continue
        # PDFium sizes a run's bounds from each glyph's own box, so the right edge may
        # differ by a fraction of a point between two digits. The origin, matrix, size,
        # font program and color are compared exactly; the final origin is checked below.
        if (a["text"] != old_text or b["text"] != new_text or a["digest"] is None or
                a["digest"] != detail["info"]["digest"] or
                not _same_object({**a, "text": new_text}, b, .002) or
                max(abs(x - y) for x, y in zip(a["rect"], item["rect"])) > .0001):
            raise ValueError("The saved selected run does not keep its font, size and exact location.")
    box, origin = _final_char(final, index, ordinal, replacement)
    if abs(origin[0] - detail["origin"][0]) > .01 or abs(origin[1] - detail["origin"][1]) > .01:
        raise ValueError("The saved final digit is not at the original character position.")
    _verify_render(source, final, index, geom, detail, new_code, [detail["box"], box])


def edit(command: dict, apply: bool, source: bytes, digest: str, index: int, target_id: str,
         item: dict, detail: dict, replacement: str) -> dict:
    """Preview or apply the one-digit original-font edit of a listed target."""
    if command.get("operation", "replace") != "replace" or not replacement:
        raise ValueError("The original-font option replaces one final digit only. Remove is unavailable.")
    if command.get("fontStrategy") is not None:
        raise ValueError("This target uses its original font. Preview without font substitution.")
    before = item["text"]
    if replacement == before:
        raise ValueError("Choose a replacement that changes the selected text.")
    if (len(replacement) != len(before) or replacement[:-1] != before[:-1] or
            replacement[-1] not in _DIGITS):
        raise ValueError("Replace only the final digit of this run; no other character can change.")
    new_code = detail["choices"].get(replacement[-1])
    if new_code is None:
        raise ValueError("The final digit must become a different digit this font already encodes "
                         "with exactly the same width.")
    with pikepdf.open(BytesIO(source)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    core._assert_no_annotation_over_target(source, index, detail["bounds"])
    contents = _rewritten_contents(source, index, detail, new_code)
    _verify_original_ink(source, index, geom, detail)
    record = core._edit_record(command, source, digest, index, target_id, before, replacement)

    def mutate(output, page_obj) -> None:
        if not isinstance(page_obj.get(Name("/Contents")), pikepdf.Stream):
            raise ValueError("The page drawing instructions could not be inspected safely.")
        page_obj[Name("/Contents")] = output.make_stream(contents)

    final, affected = core._finish_pdf(source, source, index, detail["bounds"], item["rect"], item["rect"],
                                       record, empty_after_removal=False, expected_render=None,
                                       page_mutator=mutate)
    _verify_output(source, final, index, geom, item, detail, new_code, replacement)
    rendered = sha256(core._render_page(final, index).tobytes()).hexdigest()
    token = [digest, index, target_id, before, replacement, affected, ORIGINAL_FONT_DIGIT,
             detail["ordinal"], detail["op_index"], detail["old_code"], new_code,
             detail["info"]["digest"], rendered]
    preview_id = sha256(json.dumps(token, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview this edit again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index, "targetId": target_id,
              "before": before, "after": replacement, "rect": item["rect"], "previewId": preview_id,
              "affectedLinks": affected, "provenance": record, "originalFontDigit": True,
              "originalFont": item["originalFont"]}
    if not apply:
        crop = core._rect(geom, detail["bounds"])
        result["beforeImage"] = core._png(source, index, crop)
        result["afterImage"] = core._png(final, index, crop)
        return result
    result["output"] = core.publish_new_pdf(
        command["output"], final,
        before_publish=lambda: core.require_current_snapshot(command["path"], digest))
    result["outputSha256"] = sha256(final).hexdigest()
    return result
