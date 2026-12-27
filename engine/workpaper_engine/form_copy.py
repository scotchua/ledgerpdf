"""Fill interactive AcroForm fields into a new, interactive PDF copy.

The source is a bounded immutable snapshot. Supports text, checkbox,
noneditable choice dropdowns, radio groups (single-page or multi-page),
validated date fields, blank unsigned signature placeholders (read-only),
linked multi-page widgets, rotated/cropped pages, /UserUnit, allowlisted
formatting/calculation actions, and deterministic Decimal recalculation
via ``form_calc``. It never executes embedded PDF JavaScript and never
asks a viewer to invent a missing appearance from /NeedAppearances.

An Acrobat-saved form with ``/SigFlags`` exactly 1 (signatures exist, not
append-only) is accepted only after the field tree proves that every
signature field is an unsigned, action-free slot with no value. Any other
flag value, a signed dictionary or inconsistent metadata is refused. The
slot is listed read-only and carried through unchanged; it can never be
filled here. A slot appearance is admitted only when it is empty or a bare balanced
``q``/``Q`` no-paint state, or exactly the native ``Signature (unsigned)`` label written
by ``form_author`` (structural match). Any other drawing is refused.
"""
from __future__ import annotations

import base64
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
from unicodedata import category
import zlib

from PIL import ImageChops
import pikepdf
from pikepdf import Array, ContentStreamInstruction, Dictionary, Name, Operator, Stream, String
import pypdfium2 as pdfium
from reportlab.pdfbase import _fontdata, pdfmetrics

from . import session_store
from .compare_pages import _geometry
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf
from .form_calc import (
    FormCalcError,
    acrobat_action_dependencies,
    acrobat_raw_chain_fields,
    evaluate_form,
    format_from_actions,
    format_typed_number,
    is_allowlisted_aa_dict,
    is_allowlisted_action_script,
    matches_acrobat_number_actions,
    normalize_calc_spec,
    normalize_format_spec,
    parse_and_format_date,
    parse_ledger_calc_metadata,
    parse_numeric,
    round_decimal,
    serialize_ledger_calc_metadata,
    shown_number_text,
    signed_zero_text,
    stored_number_text,
)
from .geometry import appearance_matrix, user_to_visual
from .pdf_snapshot import read_pdf_snapshot


MAX_PAGES = 500
MAX_FIELDS = 500
MAX_STRUCTURE_NODES = 200_000
MAX_FIELD_DEPTH = 32
MAX_WIDGETS_PER_FIELD = 20
MAX_AP_BYTES = 65536
MAX_RADIO_AP_TOTAL_BYTES = 8_000_000
MAX_TEXT_CHARS = 256
MAX_CHOICE_OPTIONS = 100
MAX_CHOICE_OPTIONS_TOTAL = 1000
MAX_CHOICE_TEXT_BYTES = 65536
_CHOICE_COMBO_FLAG = 1 << 17
_CHOICE_SAFE_FLAGS = _CHOICE_COMBO_FLAG | (1 << 0) | (1 << 1) | (1 << 2)  # ReadOnly, Required, NoExport
MAX_IMAGE_BYTES = 1_500_000
_TEXT_FLAGS = (1 << 12) | (1 << 13) | (1 << 20) | (1 << 24) | (1 << 25)
_SENSITIVE_TEXT_FLAGS = (1 << 13) | (1 << 20)
_BUTTON_UNSUPPORTED_FLAGS = (1 << 15) | (1 << 16)
_RADIO_FLAG = 1 << 15
_PUSHBUTTON_FLAG = 1 << 16
_RADIO_SAFE_FLAGS = _RADIO_FLAG | (1 << 14) | (1 << 0) | (1 << 1) | (1 << 2)
_SENSITIVE_ANNOT_FLAGS = 1 | 2 | 32 | 256
_SAFE_AP_OPS = frozenset({"q", "Q", "rg", "RG", "g", "G", "re", "f", "f*", "S", "s", "w",
                           "W", "n", "BMC", "EMC", "BT", "ET", "Tf", "Tm", "Tj", "m", "l", "d"})
_SAFE_RADIO_AP_OPS = frozenset({"q", "Q", "cm", "g", "G", "rg", "RG", "w", "m", "l", "c",
                                 "v", "y", "h", "re", "S", "s", "f", "f*", "B", "B*", "b", "b*", "n"})
_SAFE_SIG_AP_OPS = frozenset({"q", "Q", "rg", "RG", "g", "G", "re", "f", "f*", "S", "s", "w",
                                "d", "W", "n", "BT", "ET", "Tf", "Tm", "Tj"})
_LATIN_FONTS = frozenset({"Helvetica", "Helvetica-Bold", "Helvetica-Oblique",
                           "Helvetica-BoldOblique", "Times-Roman", "Times-Bold",
                           "Times-Italic", "Times-BoldItalic", "Courier", "Courier-Bold",
                           "Courier-Oblique", "Courier-BoldOblique"})
_BLANK_AP_OPS = ("rg", "re", "f", "RG", "w", "re", "s", "BMC", "q",
                 "re", "W", "n", "g", "G", "Q", "EMC")
_FILLED_AP_OPS = _BLANK_AP_OPS[:14] + ("BT", "Tf", "rg", "Tm", "Tj", "ET") + _BLANK_AP_OPS[14:]
# Other programs draw other backgrounds and borders, or none, before the /Tx part. Only plain
# painting may come first, and it cannot cover text that is drawn after it.
_AP_PAINT_OPS = frozenset({"q", "Q", "rg", "RG", "g", "G", "re", "f", "f*", "S", "s", "w", "d", "m", "l", "n"})
_BLANK_AP_TAIL = _BLANK_AP_OPS[7:]
_FILLED_AP_TAIL = _FILLED_AP_OPS[7:]
_EMPTY_AP_TAIL = ("BMC", "EMC")
# Acrobat-saved single-run text appearance: background and border group, then one clipped /Tx run.
_ACROBAT_TEXT_AP_OPS = ("q", "rg", "re", "f", "G", "re", "s", "Q", "BMC", "q", "re", "W", "n",
                        "BT", "Tf", "g", "Td", "Tj", "ET", "Q", "EMC")
_SIG_SLOT_FORBIDDEN_KEYS = (Name("/V"), Name("/SV"), Name("/Lock"), Name("/DV"), Name("/A"), Name("/AA"))


class FormCopyRefusal(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")


def _refuse(code: str, detail: str):
    raise FormCopyRefusal(code, detail)


def _key(obj) -> tuple[int, int]:
    try:
        key = tuple(obj.objgen)
    except (AttributeError, TypeError):
        key = (0, 0)
    if len(key) != 2 or key[0] <= 0:
        _refuse("FORM_UNSUPPORTED_FIELD", "Direct or ambiguous form objects are not supported.")
    return key


def _sha(value: object) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
        _refuse("FORM_SOURCE_CHANGED", "Reopen the source PDF before filling a form.")
    return value.lower()


def _flags(value: object) -> int:
    if type(value) is not int or not 0 <= value < (1 << 32):
        _refuse("FORM_UNSUPPORTED_FIELD", "Malformed form flags are not supported.")
    return value


def _sig_flags(acro) -> int:
    """Accept only /SigFlags 0 (or absent) and exactly 1 (SignaturesExist, not AppendOnly)."""
    value = acro.get(Name("/SigFlags"), 0)
    if type(value) is not int or value not in (0, 1):
        _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or dynamic forms are not supported.")
    return value


def _verify_unsigned_signature_slots(root, acro) -> None:
    """Prove /SigFlags 1 describes only genuine, unsigned, action-free signature slots.

    Walks the field tree itself (before the field listing) and refuses when no signature
    field exists, when any signature field or widget carries a value, lock, seed value,
    default or action, or when a slot appearance shows text or external content.
    """
    refusal = "The signature flags do not match an unsigned, ordinary signature slot."
    if Name("/DSS") in root:
        _refuse("FORM_UNSAFE_DOCUMENT", refusal)
    slots = 0
    seen: set[tuple[int, int]] = set()
    stack = [(node, None, 0) for node in reversed(list(acro.Fields))]
    while stack:
        node, inherited, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth >= MAX_FIELD_DEPTH:
            _refuse("FORM_UNSAFE_DOCUMENT", refusal)
        key = tuple(node.objgen)
        if key[0] <= 0 or key in seen or len(seen) >= MAX_FIELDS * 2:
            _refuse("FORM_UNSAFE_DOCUMENT", refusal)
        seen.add(key)
        field_type = node.get(Name("/FT"), inherited)
        kids = node.get(Name("/Kids"))
        kid_list: list = []
        if kids is not None:
            if not isinstance(kids, Array) or not 0 < len(kids) <= MAX_FIELDS or \
                    any(not isinstance(kid, Dictionary) for kid in kids):
                _refuse("FORM_UNSAFE_DOCUMENT", refusal)
            kid_list = list(kids)
        widget_kids = [kid for kid in kid_list
                       if kid.get(Name("/Subtype")) == Name("/Widget") and Name("/T") not in kid]
        terminal = len(widget_kids) == len(kid_list)
        if field_type == Name("/Sig"):
            holders = [node, *widget_kids]
            for holder in holders:
                if any(forbidden in holder for forbidden in _SIG_SLOT_FORBIDDEN_KEYS):
                    _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")
            if terminal:
                slots += 1
                for holder in holders:
                    if holder.get(Name("/Subtype")) == Name("/Widget"):
                        _verify_unpainted_slot_appearance(holder)
        if not terminal:
            for kid in reversed(kid_list):
                stack.append((kid, field_type, depth + 1))
    if slots == 0:
        _refuse("FORM_UNSAFE_DOCUMENT", refusal)


_SIG_LABEL_TEXT = b"Signature (unsigned)"
_SIG_LABEL_OPS = ("rg", "re", "f", "RG", "w", "d", "re", "s", "q", "re", "W", "n",
                  "BT", "Tf", "rg", "Tm", "Tj", "ET", "Q")
_SIG_LABEL_TOL = 1e-3
_SIG_LABEL_STREAM_KEYS = frozenset({"/Type", "/Subtype", "/BBox", "/Resources", "/FormType",
                                    "/Length", "/Filter"})
_SIG_LABEL_FONT_KEYS = frozenset({"/Type", "/Subtype", "/BaseFont", "/Name", "/Encoding"})


def _native_label_font_size(vw: float, vh: float) -> float:
    """Font size the native writer picks for the unsigned label (user unit 1)."""
    size = max(4.0, min(12.0, (vh / 2.0 - 2.05) / 0.75))
    avail = max(4.0, vw - 6.0)
    text = _SIG_LABEL_TEXT.decode("ascii")
    while size > 4.0 and pdfmetrics.stringWidth(text, "Helvetica", size) > avail:
        size = max(4.0, size - 0.5)
    return math.floor(size * 100.0) / 100.0


def _is_native_unsigned_label(widget, normal, instructions) -> bool:
    """True only for the exact appearance form_author writes for a blank signature slot.

    Matches structure and operands (equivalent decimals tolerated): print-only widget, a plain
    Form stream with a [0 0 w h] box and only a Helv standard Helvetica font, the fixed
    operator sequence, and the literal ``Signature (unsigned)`` label inside the inset clip.
    Anything else (other text, extra marks, other resources, other flags) is not matched.
    """
    try:
        if type(widget.get(Name("/F"))) is not int or int(widget[Name("/F")]) != 4:
            return False
        ap = widget.get(Name("/AP"))
        if not isinstance(ap, Dictionary) or set(ap) != {"/N"}:
            return False
        if not set(normal.keys()) <= _SIG_LABEL_STREAM_KEYS or \
                normal.get(Name("/Type"), Name("/XObject")) != Name("/XObject") or \
                normal.get(Name("/Subtype")) != Name("/Form") or \
                normal.get(Name("/FormType"), 1) != 1:
            return False
        bbox = normal.get(Name("/BBox"))
        if not isinstance(bbox, Array):
            return False
        x0, y0, w, h = _numbers(list(bbox), 4)
        if x0 != 0 or y0 != 0 or not 8 <= w <= 14400 or not 8 <= h <= 14400:
            return False
        resources = normal.get(Name("/Resources"))
        if not isinstance(resources, Dictionary) or set(resources) != {"/Font"}:
            return False
        fonts = resources.get(Name("/Font"))
        if not isinstance(fonts, Dictionary) or set(fonts) != {"/Helv"}:
            return False
        font = fonts.get(Name("/Helv"))
        if not isinstance(font, Dictionary) or not set(font) <= _SIG_LABEL_FONT_KEYS or \
                font.get(Name("/Type"), Name("/Font")) != Name("/Font") or \
                font.get(Name("/Subtype")) != Name("/Type1") or \
                font.get(Name("/BaseFont")) != Name("/Helvetica") or \
                font.get(Name("/Encoding")) != Name("/WinAnsiEncoding") or \
                font.get(Name("/Name"), Name("/Helv")) != Name("/Helv"):
            return False
        if tuple(str(inst.operator) for inst in instructions) != _SIG_LABEL_OPS:
            return False

        def close(actual, expected) -> bool:
            return len(actual) == len(expected) and \
                all(abs(a - e) <= _SIG_LABEL_TOL for a, e in zip(actual, expected))

        ops = [list(inst.operands) for inst in instructions]
        if not close(_numbers(ops[0], 3), [0.98, 0.97, 0.94]) or \
                not close(_numbers(ops[1], 4), [0, 0, w, h]) or \
                not close(_numbers(ops[3], 3), [0.4, 0.4, 0.4]) or \
                not close(_numbers(ops[4], 1), [1.0]):
            return False
        if len(ops[5]) != 2 or not isinstance(ops[5][0], Array) or \
                not close(_numbers(list(ops[5][0]), 2), [3, 2]) or \
                not close(_numbers([ops[5][1]], 1), [0]):
            return False
        if not close(_numbers(ops[6], 4), [0.5, 0.5, max(0.01, w - 1), max(0.01, h - 1)]) or \
                not close(_numbers(ops[9], 4), [1, 1, max(0.01, w - 2), max(0.01, h - 2)]):
            return False
        if len(ops[13]) != 2 or ops[13][0] != Name("/Helv"):
            return False
        size = _numbers([ops[13][1]], 1)[0]
        if abs(size - _native_label_font_size(w, h)) > 0.0101:
            return False
        if not close(_numbers(ops[14], 3), [0.35, 0.35, 0.35]):
            return False
        ty = max(2.0, h / 2.0 - size * 0.3)
        if not close(_numbers(ops[15], 6), [1, 0, 0, 1, 4, ty]):
            return False
        if len(ops[16]) != 1 or not isinstance(ops[16][0], String) or \
                bytes(ops[16][0]) != _SIG_LABEL_TEXT:
            return False
        return not any(ops[index] for index in (2, 7, 8, 10, 11, 12, 17, 18))
    except (ValueError, TypeError, OverflowError, KeyError, pikepdf.PdfError):
        return False


def _is_empty_balanced_state(decoded: bytes, instructions) -> bool:
    """True only for an empty stream or bare, balanced ``q`` / ``Q`` pairs (no paint, no operands).

    Strict positive match on both the raw tokens and the parsed instructions: every token must be
    exactly ``q`` or ``Q``; comments, strings, operands, unknown or painting operators,
    inline images and any unmatched ``Q`` or unclosed ``q`` fail.
    """
    depth = 0
    tokens = [token for token in re.split(rb"[\x00\t\n\x0c\r ]+", decoded) if token]
    for token in tokens:
        if token == b"q":
            depth += 1
        elif token == b"Q":
            depth -= 1
            if depth < 0:
                return False
        else:
            return False
    if depth != 0:
        return False
    try:
        parsed = [(str(inst.operator), len(list(inst.operands))) for inst in instructions]
    except (AttributeError, TypeError, ValueError, pikepdf.PdfError):
        return False
    return parsed == [(token.decode("ascii"), 0) for token in tokens]


def _verify_unpainted_slot_appearance(widget) -> None:
    ap = widget.get(Name("/AP"))
    normal = ap.get(Name("/N")) if isinstance(ap, Dictionary) else None
    if not isinstance(normal, Stream):
        return
    try:
        raw_length = len(normal.read_raw_bytes())
    except (pikepdf.PdfError, ValueError):
        _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot appearance cannot be parsed.")
    if raw_length > MAX_AP_BYTES:
        _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot appearance exceeds the size limit.")
    try:
        if Name("/Filter") in normal:
            decoded = _bounded_radio_stream(normal, allow_empty=True)
        else:
            decoded = normal.read_bytes()
        instructions = list(pikepdf.parse_content_stream(normal))
    except (pikepdf.PdfError, ValueError):
        _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot appearance cannot be parsed.")
    if not isinstance(decoded, bytes) or len(decoded) > MAX_AP_BYTES:
        _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot appearance exceeds the size limit.")
    if _is_empty_balanced_state(decoded, instructions) or \
            _is_native_unsigned_label(widget, normal, instructions):
        return
    _refuse("FORM_UNSAFE_DOCUMENT", "An unsigned signature slot appearance must be empty or the native unsigned label.")


def _snapshot(path: str, expected: str | None = None) -> tuple[bytes, str]:
    try:
        data, digest = read_pdf_snapshot(path, operation="Form fill")
    except (OSError, ValueError):
        _refuse("FORM_UNSAFE_DOCUMENT", "Choose a regular, readable PDF source.")
    if expected is not None and digest != _sha(expected):
        _refuse("FORM_SOURCE_CHANGED", "The PDF changed. List its fields again.")
    return data, digest


def _open(data: bytes):
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except (pikepdf.PasswordError, pikepdf.PdfError):
        _refuse("FORM_UNSAFE_DOCUMENT", "Encrypted or unreadable PDFs cannot be filled as a copy.")
    if pdf.is_encrypted:
        pdf.close()
        _refuse("FORM_UNSAFE_DOCUMENT", "Encrypted PDFs cannot be filled as a copy.")
    return pdf


def _preflight(pdf) -> dict | None:
    if not 0 < len(pdf.pages) <= MAX_PAGES:
        _refuse("FORM_UNSUPPORTED_FIELD", "This form exceeds the supported page limit.")
    root = pdf.Root
    acro = root.get(Name("/AcroForm"))
    if not isinstance(acro, Dictionary) or not isinstance(acro.get(Name("/Fields")), Array):
        _refuse("FORM_UNSUPPORTED_FIELD", "The PDF has no ordinary AcroForm field tree.")
    if Name("/OCProperties") in root:
        _refuse("FORM_UNSAFE_DOCUMENT", "Optional-content forms are not supported.")
    sig_flags = _sig_flags(acro)
    if any(key in root for key in (Name("/Perms"), Name("/OpenAction"), Name("/AA"))) or \
            any(key in acro for key in (Name("/XFA"), Name("/AA"))) or \
            bool(acro.get(Name("/NeedAppearances"), False)):
        _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or dynamic forms are not supported.")
    if sig_flags == 1:
        _verify_unsigned_signature_slots(root, acro)

    calc_meta = parse_ledger_calc_metadata(acro.get(Name("/LedgerCalc")))
    allowed_js_objgens: set[tuple[int, int]] = set()
    field_tree_objgens: set[tuple[int, int]] = set()

    def _action_has_js(action, depth: int = 0, seen_ids: set[tuple[int, int]] | None = None) -> bool:
        if depth > 32 or not isinstance(action, Dictionary):
            return False
        if seen_ids is None:
            seen_ids = set()
        if action.objgen[0] > 0:
            og = tuple(action.objgen)
            if og in seen_ids:
                return False
            seen_ids.add(og)
        if action.get(Name("/S")) == Name("/JavaScript") or Name("/JS") in action or Name("/JavaScript") in action:
            return True
        nxt = action.get(Name("/Next"))
        if isinstance(nxt, Dictionary):
            return _action_has_js(nxt, depth + 1, seen_ids)
        if isinstance(nxt, Array):
            return any(_action_has_js(item, depth + 1, seen_ids) for item in nxt)
        return False

    def _collect_field_tree(node, depth: int = 0) -> None:
        if depth > MAX_FIELD_DEPTH or not isinstance(node, Dictionary):
            return
        field_tree_objgens.add(_key(node))
        if _action_has_js(node.get(Name("/A"))):
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")
        aa = node.get(Name("/AA"))
        if aa is not None:
            if not is_allowlisted_aa_dict(aa):
                _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")
            if aa.objgen[0] > 0:
                allowed_js_objgens.add(tuple(aa.objgen))
            for action in aa.values():
                if isinstance(action, Dictionary):
                    if Name("/Next") in action:
                        _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")
                    if action.objgen[0] > 0:
                        allowed_js_objgens.add(tuple(action.objgen))
        kids = node.get(Name("/Kids"))
        if isinstance(kids, Array):
            for kid in kids:
                _collect_field_tree(kid, depth + 1)

    for top_node in acro.Fields:
        _collect_field_tree(top_node, 0)

    if Name("/CO") in acro:
        co = acro.get(Name("/CO"))
        if not isinstance(co, Array) or not co:
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted calculation order is not supported.")
        for co_item in co:
            if not isinstance(co_item, Dictionary) or _key(co_item) not in field_tree_objgens:
                _refuse("FORM_UNSAFE_DOCUMENT", "Calculation order references an unknown object.")
            if Name("/AA") in co_item and not is_allowlisted_aa_dict(co_item[Name("/AA")]):
                _refuse("FORM_UNSAFE_DOCUMENT", "Calculation order contains unallowlisted scripts.")
    names = root.get(Name("/Names"))
    if isinstance(names, Dictionary) and Name("/JavaScript") in names:
        _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")

    outlines = root.get(Name("/Outlines"))
    if isinstance(outlines, Dictionary):
        stack = [outlines]
        seen_outlines: set[tuple[int, int]] = set()
        while stack and len(seen_outlines) < 500:
            cur = stack.pop()
            if not isinstance(cur, Dictionary):
                continue
            og = tuple(cur.objgen) if cur.objgen[0] > 0 else (id(cur), 0)
            if og in seen_outlines:
                continue
            seen_outlines.add(og)
            if Name("/AA") in cur or _action_has_js(cur.get(Name("/A"))):
                _refuse("FORM_UNSAFE_DOCUMENT", "Scripted outlines are not supported.")
            for nxt_key in (Name("/First"), Name("/Next")):
                nxt = cur.get(nxt_key)
                if isinstance(nxt, Dictionary):
                    stack.append(nxt)

    for page in pdf.pages:
        if Name("/AA") in page.obj:
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")
        p_annots = page.obj.get(Name("/Annots"))
        if isinstance(p_annots, Array):
            for annot in p_annots:
                if not isinstance(annot, Dictionary):
                    continue
                if _action_has_js(annot.get(Name("/A"))):
                    _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
                if Name("/AA") in annot and (annot.objgen[0] <= 0 or tuple(annot.objgen) not in field_tree_objgens):
                    _refuse("FORM_UNSAFE_DOCUMENT", "Scripted non-field annotations are not supported.")

    for obj in pdf.objects:
        if isinstance(obj, (Dictionary, Stream)):
            if Name("/ByteRange") in obj or obj.get(Name("/Type")) == Name("/Sig") or Name("/OC") in obj:
                _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
            if Name("/A") in obj and _action_has_js(obj.get(Name("/A"))):
                _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
            if Name("/AA") in obj and (obj.objgen[0] <= 0 or tuple(obj.objgen) not in field_tree_objgens):
                _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
            if Name("/JavaScript") in obj or Name("/JS") in obj:
                # Accept ONLY indirect /JS actions inside an allowlisted field/widget /AA without /Next chains.
                if tuple(obj.objgen) not in allowed_js_objgens or Name("/Next") in obj:
                    _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
                if not (obj.get(Name("/S")) == Name("/JavaScript") and set(obj.keys()) <= {"/Type", "/S", "/JS"}):
                    _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
    try:
        saved = session_store.read_session(pdf)
    except Exception:
        _refuse("FORM_UNSAFE_DOCUMENT", "Private review binders cannot be filled as a copy.")
    if saved.get("found"):
        _refuse("FORM_UNSAFE_DOCUMENT", "Private review binders cannot be filled as a copy.")
    return calc_meta


def _part(value) -> str:
    if not isinstance(value, String):
        _refuse("FORM_UNSUPPORTED_FIELD", "Form field names must be simple text.")
    text = str(value)
    if not text or len(text) > 120 or any(category(c) in {"Cc", "Cf"} for c in text):
        _refuse("FORM_UNSUPPORTED_FIELD", "Form field names are unsupported.")
    return text


def _rect(widget, page) -> tuple[list[float], tuple[float, float, float, float], int, float]:
    values = widget.get(Name("/Rect"))
    if not isinstance(values, Array) or len(values) != 4:
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has no usable rectangle.")
    try:
        x0, y0, x1, y1 = (float(v) for v in values)
        (_, _, rotate, unit), geom = _geometry(page)
        corners = [user_to_visual(geom, x, y) for x, y in
                   ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
    except (TypeError, ValueError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has unsupported page geometry.")
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or not math.isfinite(unit) or unit <= 0:
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has unsupported page geometry.")
    if (x1 - x0) * unit < 8 - 0.05 or (y1 - y0) * unit < 8 - 0.05:
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget is too small to fill safely.")
    left, top = min(x for x, _ in corners), min(y for _, y in corners)
    right, bottom = max(x for x, _ in corners), max(y for _, y in corners)
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget is not fully visible on its page.")
    return [round(left, 6), round(top, 6), round(right - left, 6), round(bottom - top, 6)], (x0, y0, x1, y1), rotate, unit


def _matrix_matches_rotation(matrix, rotate: int) -> bool:
    if matrix is None:
        return True
    if not isinstance(matrix, Array) or len(matrix) != 6:
        return False
    try:
        vals = [float(v) for v in matrix]
    except (TypeError, ValueError, OverflowError):
        return False
    if vals == [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]:
        return True
    expected = appearance_matrix(rotate)
    return expected is not None and vals == [float(v) for v in expected]


def _fields(pdf, digest: str) -> list[dict]:
    calc_meta = _preflight(pdf)
    meta_fields = (calc_meta or {}).get("fields", {}) if isinstance(calc_meta, dict) else {}
    acro = pdf.Root.AcroForm
    widgets = {}
    for index, page in enumerate(pdf.pages):
        annots = page.obj.get(Name("/Annots"), Array())
        if not isinstance(annots, Array) or len(annots) > MAX_FIELDS:
            _refuse("FORM_UNSUPPORTED_FIELD", "A page has malformed or excessive annotations.")
        for annot in annots:
            if not isinstance(annot, Dictionary):
                _refuse("FORM_UNSUPPORTED_FIELD", "A page has malformed annotations.")
            if annot.get(Name("/Subtype")) != Name("/Widget"):
                continue
            key = _key(annot)
            if key in widgets:
                _refuse("FORM_UNSUPPORTED_FIELD", "A form widget appears on multiple pages.")
            widgets[key] = (index, annot)
    if len(widgets) > MAX_FIELDS:
        _refuse("FORM_UNSUPPORTED_FIELD", "This form exceeds the supported field limit.")
    found = []
    seen_nodes = set()
    seen_widgets = set()
    names = set()
    radio_ap_budget = [0]

    defaults = {key: acro.get(key) for key in ("/Q", "/DA", "/MaxLen", "/DR")}

    def walk(node, parent_name: str, inherited, inherited_type=None, inherited_flags=0,
             ancestor_selected=False, depth=0):
        if depth >= MAX_FIELD_DEPTH or not isinstance(node, Dictionary):
            _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is too deep or malformed.")
        key = _key(node)
        if key in seen_nodes:
            _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is ambiguous.")
        seen_nodes.add(key)
        if len(seen_nodes) > MAX_FIELDS * 2:
            _refuse("FORM_UNSUPPORTED_FIELD", "This form exceeds the supported field limit.")
        if any(k in node for k in (Name("/A"), Name("/RV"), Name("/Lock"))):
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted or dynamic form fields are not supported.")
        if Name("/AA") in node and not is_allowlisted_aa_dict(node[Name("/AA")]):
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted or dynamic form fields are not supported.")

        name = parent_name + ("." if parent_name else "") + _part(node.get(Name("/T")))
        field_type = node.get(Name("/FT"), inherited_type)
        flags = _flags(node.get(Name("/Ff"), inherited_flags))
        attributes = {key: node.get(key, fallback) for key, fallback in inherited.items()}

        if field_type == Name("/Tx") and flags & _SENSITIVE_TEXT_FLAGS:
            _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")
        if field_type == Name("/Sig"):
            if Name("/V") in node or Name("/SV") in node or Name("/Lock") in node:
                _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")

        kids = node.get(Name("/Kids"))
        radio_widgets = None
        linked_widgets = None
        if kids is not None:
            if not isinstance(kids, Array) or not kids or len(kids) > MAX_FIELDS:
                _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is ambiguous.")
            if any(not isinstance(child, Dictionary) for child in kids):
                _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is malformed.")
            widget_children = [child for child in kids if child.get(Name("/Subtype")) == Name("/Widget")]
            if widget_children:
                if len(kids) != len(widget_children) or node.get(Name("/Subtype")) == Name("/Widget"):
                    _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is ambiguous.")
                if any(_key(child.get(Name("/Parent"))) != key or Name("/T") in child for child in widget_children):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has ambiguous ownership.")
                if field_type == Name("/Btn") and flags & _RADIO_FLAG and not flags & _PUSHBUTTON_FLAG and len(widget_children) >= 2:
                    if len(kids) > MAX_CHOICE_OPTIONS:
                        _refuse("FORM_UNSUPPORTED_FIELD", "The radio group has ambiguous widgets.")
                    radio_widgets = widget_children
                    widget = radio_widgets[0]
                elif len(widget_children) == 1:
                    widget = widget_children[0]
                else:
                    # Multiple linked widgets sharing one non-radio field are allowed ONLY for documented LedgerPDF multi-widget fields.
                    if not isinstance(meta_fields, dict) or name not in meta_fields or len(widget_children) > MAX_WIDGETS_PER_FIELD:
                        _refuse("FORM_UNSUPPORTED_FIELD", "Grouped widgets are not supported in this form slice.")
                    linked_widgets = widget_children
                    widget = widget_children[0]
            else:
                for child in kids:
                    if _key(child.get(Name("/Parent"))) != key:
                        _refuse("FORM_UNSUPPORTED_FIELD", "A form field has ambiguous ownership.")
                    walk(child, name, attributes, field_type, flags,
                         ancestor_selected or (Name("/V") in node and str(node[Name("/V")]) != ""), depth + 1)
                return
        else:
            widget = node if node.get(Name("/Subtype")) == Name("/Widget") else None
        if widget is None or name in names:
            _refuse("FORM_UNSUPPORTED_FIELD", "A form field has no unique visible widget.")
        names.add(name)

        fmeta = meta_fields.get(name, {}) if isinstance(meta_fields, dict) else {}
        label = _part(node.get(Name("/TU"))) if node.get(Name("/TU")) is not None else name
        desc = _part(node.get(Name("/TU"))) if node.get(Name("/TU")) is not None else None

        if radio_widgets is not None:
            has_radio_meta = (
                isinstance(meta_fields, dict)
                and name in meta_fields
                and isinstance(meta_fields[name], dict)
                and meta_fields[name].get("kind") == "radio"
            )
            if flags & ~_RADIO_SAFE_FLAGS or ((flags & 1) and not has_radio_meta) or ancestor_selected or \
                    any(key in node for key in (Name("/Opt"), Name("/I"), Name("/AS"))):
                _refuse("FORM_UNSUPPORTED_FIELD", "This radio group has unsupported flags or option mapping.")
            pages_seen = set()
            options = []
            seen_values, seen_labels = set(), set()
            for child in radio_widgets:
                child_key = _key(child)
                if child_key not in widgets or child_key in seen_widgets:
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget is missing or duplicated.")
                seen_widgets.add(child_key)
                page_index, actual = widgets[child_key]
                pages_seen.add(page_index)
                if len(pages_seen) > 1 and not has_radio_meta:
                    _refuse("FORM_UNSUPPORTED_FIELD", "Radio widgets on different pages are unsupported.")
                if child.get(Name("/P")) is not None and _key(child.P) != _key(pdf.pages[page_index].obj):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget points to another page.")
                annot_flags = _flags(child.get(Name("/F"), 0))
                if annot_flags & _SENSITIVE_ANNOT_FLAGS or not annot_flags & 4:
                    _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")
                if any(key in child for key in (Name("/AA"), Name("/A"), Name("/OC"), Name("/V"), Name("/DV"),
                                                 Name("/Opt"), Name("/I"))) or \
                        child.get(Name("/FT"), Name("/Btn")) != Name("/Btn") or Name("/Ff") in child:
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget has ambiguous behavior.")
                _, _, p_rot, _ = _rect(child, pdf.pages[page_index])
                on = _radio_widget_ap(actual, radio_ap_budget, page_rotate=p_rot)
                value = str(on)[1:]
                option_label = _part(child[Name("/TU")]) if Name("/TU") in child else value
                if not option_label.strip() or len(option_label) > 120 or any(
                        not 32 <= ord(char) <= 126 for char in option_label):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio option has an unsupported visible label.")
                if value in seen_values or option_label in seen_labels:
                    _refuse("FORM_UNSUPPORTED_FIELD", "Radio options must have distinct states and labels.")
                seen_values.add(value)
                seen_labels.add(option_label)
                visual, _, _, _ = _rect(child, pdf.pages[page_index])
                options.append({"value": value, "label": option_label, "rect": visual,
                                "page_index": page_index, "widget": actual, "on_state": on})
            if len(pages_seen) > 1 and not has_radio_meta:
                _refuse("FORM_UNSUPPORTED_FIELD", "Radio widgets on different pages are unsupported.")
            if any(option["value"] == other["label"] and option is not other
                   for option in options for other in options):
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio export value is ambiguous with another visible label.")
            for p_idx in pages_seen:
                same_pg = [o for o in options if o["page_index"] == p_idx]
                for i, first in enumerate(same_pg):
                    a = first["rect"]
                    for second in same_pg[i + 1:]:
                        b = second["rect"]
                        if a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]:
                            _refuse("FORM_UNSUPPORTED_FIELD", "Radio widget apertures overlap.")
            primary_page = options[0]["page_index"]
            same_first = [o for o in options if o["page_index"] == primary_page]
            left = min(o["rect"][0] for o in same_first)
            top = min(o["rect"][1] for o in same_first)
            right = max(o["rect"][0] + o["rect"][2] for o in same_first)
            bottom = max(o["rect"][1] + o["rect"][3] for o in same_first)
            field_id = sha256(f"{digest}:{name}:{key}:{tuple(_key(child) for child in radio_widgets)}:{primary_page}".encode()).hexdigest()[:32]
            found.append({
                "id": field_id,
                "label": label,
                "description": desc,
                "kind": "radio",
                "rect": [round(left, 6), round(top, 6), round(right - left, 6), round(bottom - top, 6)],
                "page_index": primary_page,
                "page_indices": sorted(pages_seen),
                "name": name,
                "field": node,
                "widget": widget,
                "radio_options": options,
                "flags": flags,
                "read_only": bool(flags & 1),
                "required": bool(flags & 2),
                "meta": fmeta,
            })
            return

        w_list = linked_widgets if linked_widgets is not None else [widget]
        w_entries = []
        for w_child in w_list:
            w_key = _key(w_child)
            if w_key not in widgets or w_key in seen_widgets:
                _refuse("FORM_UNSUPPORTED_FIELD", "A form widget is missing or duplicated.")
            seen_widgets.add(w_key)
            page_index, actual_widget = widgets[w_key]
            if w_child.get(Name("/P")) is not None and _key(w_child.P) != _key(pdf.pages[page_index].obj):
                _refuse("FORM_UNSUPPORTED_FIELD", "A form widget points to another page.")
            annot_flags = _flags(w_child.get(Name("/F"), 0))
            if annot_flags & _SENSITIVE_ANNOT_FLAGS or not (annot_flags & 4):
                _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")
            if any(k in w_child for k in (Name("/A"),)) or (w_child is not node and Name("/AA") in w_child):
                _refuse("FORM_UNSAFE_DOCUMENT", "Scripted form widgets are not supported.")
            if Name("/AA") in w_child and not is_allowlisted_aa_dict(w_child[Name("/AA")]):
                _refuse("FORM_UNSAFE_DOCUMENT", "Scripted form widgets are not supported.")
            vis, u_rect, p_rot, p_unit = _rect(w_child, pdf.pages[page_index])
            w_entries.append({
                "page_index": page_index,
                "widget": actual_widget,
                "rect": vis,
                "user_rect": u_rect,
                "rotate": p_rot,
                "unit": p_unit,
                "key": w_key,
            })

        if field_type not in (Name("/Tx"), Name("/Btn"), Name("/Ch"), Name("/Sig")):
            _refuse("FORM_UNSUPPORTED_FIELD", "Unsupported form field type.")
        if field_type == Name("/Tx") and flags & _TEXT_FLAGS:
            _refuse("FORM_UNSUPPORTED_FIELD", "Only ordinary single-line text fields are supported.")
        if field_type == Name("/Btn") and flags & _BUTTON_UNSUPPORTED_FLAGS:
            _refuse("FORM_UNSUPPORTED_FIELD", "Only checkboxes with saved states are supported.")
        if field_type == Name("/Ch") and (not flags & _CHOICE_COMBO_FLAG or flags & ~_CHOICE_SAFE_FLAGS):
            _refuse("FORM_UNSUPPORTED_FIELD", "Only noneditable, single-select dropdowns are supported.")

        primary = w_entries[0]
        field_id = sha256(f"{digest}:{name}:{key}:{primary['key']}:{primary['page_index']}".encode()).hexdigest()[:32]
        if field_type == Name("/Sig"):
            kind = "signature"
        elif field_type == Name("/Ch"):
            kind = "choice"
        elif field_type == Name("/Btn"):
            kind = "checkbox"
        elif fmeta.get("kind") == "date":
            kind = "date"
        else:
            kind = "text"

        found.append({
            "id": field_id,
            "label": label,
            "description": desc,
            "kind": kind,
            "rect": primary["rect"],
            "page_index": primary["page_index"],
            "page_indices": sorted({w["page_index"] for w in w_entries}),
            "name": name,
            "field": node,
            "widget": primary["widget"],
            "widgets": w_entries,
            "user_rect": primary["user_rect"],
            "rotate": primary["rotate"],
            "unit": primary["unit"],
            "flags": flags,
            "read_only": bool(flags & 1) or kind == "signature",
            "required": bool(flags & 2),
            "signed": False,
            "ancestor_selected": ancestor_selected,
            "attributes": attributes,
            "meta": fmeta,
        })

    for node in acro.Fields:
        walk(node, "", defaults)
    if seen_widgets != set(widgets):
        _refuse("FORM_UNSUPPORTED_FIELD", "The form has orphaned or ambiguous widgets.")
    return found


def _ascii(value: object) -> str:
    if not isinstance(value, str) or len(value) > MAX_TEXT_CHARS or any(not 32 <= ord(c) <= 126 for c in value):
        _refuse("FORM_INVALID_VALUE", "Use one line of printable ASCII text within the field limit.")
    return value


def _font_vector(font) -> tuple[str, list[str | None]]:
    if not isinstance(font, Dictionary) or font.get(Name("/Subtype")) != Name("/Type1") or \
            Name("/FontDescriptor") in font:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance uses an unsupported font.")
    face = str(font.get(Name("/BaseFont"), ""))[1:]
    if face not in _LATIN_FONTS:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance uses an unsupported font.")
    encoding = font.get(Name("/Encoding"))
    if encoding is None or encoding == Name("/StandardEncoding"):
        vector = list(_fontdata.StandardEncoding)
    elif encoding == Name("/WinAnsiEncoding"):
        vector = list(_fontdata.WinAnsiEncoding)
    elif isinstance(encoding, Dictionary):
        base = encoding.get(Name("/BaseEncoding"), Name("/StandardEncoding"))
        if base not in (Name("/StandardEncoding"), Name("/WinAnsiEncoding")):
            _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has an unsupported encoding.")
        vector = list(_fontdata.WinAnsiEncoding if base == Name("/WinAnsiEncoding") else _fontdata.StandardEncoding)
        number = None
        for item in encoding.get(Name("/Differences"), []):
            if isinstance(item, int):
                number = item
            elif isinstance(item, Name) and number is not None and 0 <= number < 256:
                vector[number] = str(item)[1:]
                number += 1
            else:
                _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has an unsupported encoding.")
    else:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has an unsupported encoding.")
    return face, vector


def _ap_text_part(instructions, *, blank: bool) -> tuple[int, bool]:
    """Where the /Tx part starts, and whether it is empty. Refuses anything but plain painting before it."""
    unsupported = "Only a static, single-run saved text appearance is supported."
    ops = tuple(str(inst.operator) for inst in instructions)
    tails = (_BLANK_AP_TAIL, _EMPTY_AP_TAIL) if blank else (_FILLED_AP_TAIL,)
    tail = next((tail for tail in tails if ops[-len(tail):] == tail), None)
    if tail is None:
        _refuse("FORM_UNSUPPORTED_FIELD", unsupported)
    start = len(ops) - len(tail)
    depth = 0
    for op in ops[:start]:
        depth += (op == "q") - (op == "Q")
        if op not in _AP_PAINT_OPS or depth < 0:
            _refuse("FORM_UNSUPPORTED_FIELD", unsupported)
    if depth or list(instructions[start].operands) != [Name("/Tx")]:
        _refuse("FORM_UNSUPPORTED_FIELD", unsupported)
    return start, tail == _EMPTY_AP_TAIL


def _simple_ap_frame(instructions, bbox, *, blank: bool, unit: float = 1.0) -> tuple[float, float, float, float, float, float]:
    start, empty = _ap_text_part(instructions, blank=blank)
    ops = tuple(str(inst.operator) for inst in instructions)
    try:
        x0, y0, x1, y1 = (float(v) for v in bbox)
        background = ([float(v) for v in instructions[1].operands]
                      if ops[:7] == _BLANK_AP_OPS[:7] else [0, 0, x1, y1])
        clip = ([1 / unit, 1 / unit, x1 - 2 / unit, y1 - 2 / unit] if empty
                else [float(v) for v in instructions[start + 2].operands])
    except (TypeError, ValueError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has invalid geometry.")
    if len(background) != 4 or len(clip) != 4 or \
            not all(math.isfinite(v) for v in (x0, y0, x1, y1, *background, *clip)) or \
            x0 != 0 or y0 != 0 or x1 * unit < 8 - 0.05 or y1 * unit < 8 - 0.05 or \
            not _covers_box(background, x1, y1):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has unsupported bounds.")
    cx, cy, cw, ch = clip
    if not (0 <= cx < cx + cw <= x1 + 1e-4 and 0 <= cy < cy + ch <= y1 + 1e-4 and cw * unit > 4 and ch * unit > 4):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text clip is not a visible rectangle.")
    return cx, cy, cx + cw, cy + ch, x1, y1


def _fits_text(text: str, face: str, size: float, tx: float, ty: float,
               frame: tuple[float, float, float, float, float, float], *, unit: float = 1.0,
               left_pad: float | None = None) -> None:
    left, bottom, right, top, _, height = frame
    try:
        ascent, descent = pdfmetrics.getAscentDescent(face, size)
        advance = pdfmetrics.stringWidth(text, face, size)
    except (TypeError, ValueError):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font metrics are not supported.")
    pad = min(1.0, 1.0 / unit)
    lpad = pad if left_pad is None else left_pad
    max_s = height - 2.0 / unit
    if not all(math.isfinite(v) for v in (size, tx, ty, ascent, descent, advance)) or \
            not 4.0 / unit - 1e-4 <= size <= 72.0 / unit + 1e-4 or size > max_s + 1e-4 or \
            tx < left + lpad - 1e-4 or tx + advance > right - pad + 1e-4 or \
            ty + descent < bottom + pad - 1e-4 or ty + ascent > top - pad + 1e-4:
        _refuse("FORM_INVALID_VALUE", "The complete text cannot be shown inside the saved appearance.")


def _in_view(text: str, face: str, size: float, tx: float, ty: float, frame, *, unit: float = 1.0) -> None:
    """Check saved text without requiring the padding used when writing a new value."""
    left, bottom, right, top, _, _ = frame
    ascent, descent = pdfmetrics.getAscentDescent(face, size)
    advance = pdfmetrics.stringWidth(text, face, size)
    high = min(top, ty + ascent) - max(bottom, ty + descent)
    if not all(math.isfinite(v) for v in (size, tx, ty)) or size <= 0 or \
            tx < left - 1 / unit or tx + advance > right + 1 / unit or high < (ascent - descent) / 2:
        _refuse("FORM_INVALID_VALUE", "The complete text cannot be shown inside the saved appearance.")
    if any(ch.isdigit() for ch in text):
        # A digit needs the space from the baseline to cap height. A short box may
        # still omit the padding or most of the descender space below that baseline.
        if ty < bottom - 1e-4 or ty + max(ascent, 0.7 * size) > top + 1e-4 or \
                tx < left - 1e-4 or tx + advance > right + 1e-4:
            _refuse("FORM_INVALID_VALUE", "The complete text cannot be shown inside the saved appearance.")


def _blank_text_ap(item, normal, instructions, resources, bbox, new_value, *, unit: float = 1.0):
    frame = _simple_ap_frame(instructions, bbox, blank=True, unit=unit)
    _check_length(item, new_value)
    if new_value is None:
        return normal, instructions  # nothing is written, so whether text would fit does not matter
    da = item["attributes"]["/DA"]
    number = r"([0-9]*\.?[0-9]+)"
    font_part = rf"/(?P<font>[A-Za-z0-9]+)\s+(?P<size>[0-9]+(?:\.[0-9]+)?)\s+Tf"
    ink_part = r"(?P<ink>(?:[0-9]*\.?[0-9]+\s+){3}rg|[0-9]*\.?[0-9]+\s+g)"
    match = next((found for pattern in (rf"\s*{font_part}\s+{ink_part}\s*", rf"\s*{ink_part}\s+{font_part}\s*",
                                        rf"\s*{font_part}\s*")
                  if isinstance(da, String) and (found := re.fullmatch(pattern, str(da)))), None)
    if match is None:
        _refuse("FORM_UNSUPPORTED_FIELD", "The blank field has unsupported default text styling.")
    font_name = match["font"]
    color = [float(v) for v in re.findall(number, match.groupdict().get("ink") or "0")]
    color = color * 3 if len(color) == 1 else color
    if any(not 0 <= c <= 1 for c in color):
        _refuse("FORM_UNSUPPORTED_FIELD", "The blank field has unsupported text color.")
    face, vector = _font_vector(_named_font(item, resources, font_name))
    if any(vector[ord(c)] != _fontdata.WinAnsiEncoding[ord(c)] for c in new_value):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font does not map text to standard visible glyphs.")
    left, bottom, right, top, _, _ = frame
    pad = min(1.0, 1.0 / unit)
    tx = max(min(4.0, 4.0 / unit) if unit > 1 else 4.0, left + pad)
    ascent, descent = pdfmetrics.getAscentDescent(face, 1)
    # Size 0 means the reader picks one: up to 12 points, smaller for a long value. A size too tall
    # for its box is brought down to the box, never up.
    room = (top - bottom - 2 * pad) / (ascent - descent)
    size = float(match["size"]) or min([12.0 / unit] + [
        (right - pad - tx) / width for width in [pdfmetrics.stringWidth(new_value, face, 1)] if width > 0])
    size = math.floor(min(size, room) * 100) / 100
    ty = round(bottom + (top - bottom - (ascent - descent) * size) / 2 - descent * size, 4)
    _fits_text(new_value, face, size, tx, ty, frame, unit=unit)
    replacement = [
        ContentStreamInstruction([], Operator("BT")),
        ContentStreamInstruction([Name("/" + font_name), size], Operator("Tf")),
        ContentStreamInstruction(color, Operator("rg")),
        ContentStreamInstruction([1, 0, 0, 1, tx, ty], Operator("Tm")),
        ContentStreamInstruction([String(new_value.encode("ascii"))], Operator("Tj")),
        ContentStreamInstruction([], Operator("ET")),
    ]
    start, empty = _ap_text_part(instructions, blank=True)
    if empty:
        clip = [round(v, 4) for v in (left, bottom, right - left, top - bottom)]
        opened = [([], "q"), (clip, "re"), ([], "W"), ([], "n"), ([0], "g"), ([0], "G")]
        replacement = [ContentStreamInstruction(operands, Operator(op)) for operands, op in opened] + \
            replacement + [ContentStreamInstruction([], Operator("Q"))]
        return normal, instructions[:start + 1] + replacement + instructions[start + 1:]
    return normal, instructions[:start + 7] + replacement + instructions[start + 7:]


def _check_length(item, new_value: str | None) -> None:
    max_len = item["attributes"]["/MaxLen"]
    if max_len is not None and (type(max_len) is not int or max_len < 0 or
                                new_value is not None and len(new_value) > max_len):
        _refuse("FORM_INVALID_VALUE", "The text exceeds this field's length limit.")


def _named_font(item, resources, name: str):
    """The field's own font: beside its appearance, or in the form's shared resources."""
    for source in (resources, item["attributes"].get("/DR")):
        fonts = source.get(Name("/Font")) if isinstance(source, Dictionary) else None
        if isinstance(fonts, Dictionary) and Name("/" + name) in fonts:
            return fonts[Name("/" + name)]
    return None


def _numbers(operands, count: int) -> list[float]:
    values = list(operands)
    if len(values) != count or any(isinstance(v, bool) or not isinstance(v, (int, float, Decimal))
                                   for v in values):
        raise ValueError("unexpected operands")
    numbers = [float(v) for v in values]
    if not all(math.isfinite(v) for v in numbers):
        raise ValueError("non-finite operand")
    return numbers


def _covers_box(background, x1: float, y1: float) -> bool:
    """Acrobat writes the box to two decimals and its background to four, so they can differ slightly."""
    return background[:2] == [0, 0] and abs(background[2] - x1) <= 1e-3 and abs(background[3] - y1) <= 1e-3


def _check_ink(text: str, fill: list[float], ink: list[float]) -> None:
    if any(not 0 <= channel <= 1 for channel in (*fill, *ink)):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has invalid colors.")
    if text.strip() and all(round(255 * bg) == round(255 * fg) for bg, fg in zip(fill, ink)):
        _refuse("FORM_INVALID_VALUE", "The text blends into the field background.")


def _acrobat_resources_ok(resources) -> bool:
    if not set(resources) <= {"/Font", "/ProcSet"}:
        return False
    procset = resources.get(Name("/ProcSet"))
    if procset is not None and (not isinstance(procset, Array) or len(procset) > 2 or
                                any(part not in (Name("/PDF"), Name("/Text")) for part in procset)):
        return False
    fonts = resources.get(Name("/Font"))
    return isinstance(fonts, Dictionary) and 1 <= len(fonts) <= 4


def _joined_acrobat_runs(instructions, resources):
    """Acrobat saves "Filled in Acrobat" as one run per word, each moved right by the width of the
    last. Return the same text as one run, or None when it is not one unbroken line of text."""
    ops = tuple(str(inst.operator) for inst in instructions)
    head, tail = _ACROBAT_TEXT_AP_OPS[:18], _ACROBAT_TEXT_AP_OPS[18:]
    middle = ops[18:-3]
    if ops[:18] != head or ops[-3:] != tail or middle != ("Td", "Tj") * (len(middle) // 2):
        return None
    if not middle:
        return instructions
    try:
        name, size = instructions[14].operands
        size = _numbers([size], 1)[0]
        face, _ = _font_vector(_named_font({"attributes": {}}, resources, str(name)[1:]))
        words, drift = [], 0.0
        for index in range(17, len(instructions) - 3, 2):
            (shown,) = instructions[index].operands
            if not isinstance(shown, String) or not bytes(shown):
                return None
            if words:
                across, down = _numbers(instructions[index - 1].operands, 2)
                step = across - pdfmetrics.stringWidth(words[-1], face, size)
                drift += step
                # Acrobat starts a run only after a space and rounds each step by up to about 0.004 of
                # the size. So nothing inside a figure can move, and a line cannot slide out of its box.
                if down or not words[-1].endswith(" ") or abs(step) > 0.02 * size or abs(drift) > 0.1 * size:
                    return None
            words.append(bytes(shown).decode("ascii"))
    except (ValueError, TypeError, OverflowError):
        return None
    run = ContentStreamInstruction([String("".join(words).encode("ascii"))], Operator("Tj"))
    return [*instructions[:17], run, *instructions[-3:]]


def _acrobat_text_ap(item, normal, instructions, resources, bbox, new_value, *, unit: float = 1.0):
    """Validate one Acrobat-saved text run (q rg re f G re s Q BMC q re W n BT Tf g Td Tj ET Q EMC).

    The exact operator sequence is required, every operand is checked, resources are limited to
    one small font dictionary plus /ProcSet, and the clip must contain the text. Only the Tj
    string is ever replaced.
    """
    unsupported = "The saved text appearance is not a supported static single-run layout."
    if not _acrobat_resources_ok(resources):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has unsupported resources.")
    try:
        x0, y0, x1, y1 = _numbers(bbox, 4)
        fill = _numbers(instructions[1].operands, 3)
        background = _numbers(instructions[2].operands, 4)
        stroke = _numbers(instructions[4].operands, 1)
        bx, by, bw, bh = _numbers(instructions[5].operands, 4)
        cx, cy, cw, ch = _numbers(instructions[10].operands, 4)
        font_op = list(instructions[14].operands)
        ink = _numbers(instructions[15].operands, 1)
        tx, ty = _numbers(instructions[16].operands, 2)
        if len(font_op) != 2 or not isinstance(font_op[0], Name):
            raise ValueError("font operands")
        size = _numbers([font_op[1]], 1)[0]
    except (ValueError, TypeError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", unsupported)
    if list(instructions[8].operands) != [Name("/Tx")]:
        _refuse("FORM_UNSUPPORTED_FIELD", unsupported)
    if x0 != 0 or y0 != 0 or x1 * unit < 8 - 0.05 or y1 * unit < 8 - 0.05 or \
            not _covers_box(background, x1, y1) or \
            any(not 0 <= v <= 1 for v in (*fill, *stroke, *ink)):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has unsupported bounds.")
    if not (0 <= bx and 0 <= by and bw > 0 and bh > 0 and bx + bw <= x1 + 1e-4 and by + bh <= y1 + 1e-4):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has an unsupported border.")
    if not (0 <= cx < cx + cw <= x1 + 1e-4 and 0 <= cy < cy + ch <= y1 + 1e-4 and cw * unit > 4 and ch * unit > 4):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text clip is not a visible rectangle.")
    shown = instructions[17].operands
    if len(shown) != 1 or not isinstance(shown[0], String):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text value is ambiguous.")
    try:
        displayed = bytes(shown[0]).decode("ascii")
    except UnicodeDecodeError:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text value uses unsupported characters.")
    current = _ascii(item.get("display_value", item["value"]))
    if displayed != current:
        _refuse("FORM_UNSUPPORTED_FIELD", "The field value and saved appearance disagree.")
    fonts = resources.get(Name("/Font"))
    face, vector = _font_vector(fonts.get(font_op[0]))
    check = new_value if new_value is not None else current
    _check_ink(current or check, fill, ink * 3)
    if any(vector[ord(c)] != _fontdata.WinAnsiEncoding[ord(c)] for c in check):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font does not map text to standard visible glyphs.")
    # Acrobat starts a left-aligned dropdown run exactly at the left clip edge: no left padding is
    # required there, but only for that exact origin on a choice field. Overhang, right overflow
    # and vertical limits still use the common fit check.
    at_clip_edge = item["kind"] == "choice" and abs(tx - cx) <= 1e-6
    _fits_text(check, face, size, tx, ty, (cx, cy, cx + cw, cy + ch, x1, y1), unit=unit,
               left_pad=0.0 if at_clip_edge else None)
    _check_length(item, check)
    if new_value is None:
        return normal, instructions
    instructions[17] = ContentStreamInstruction([String(new_value.encode("ascii"))], Operator("Tj"))
    return normal, instructions


def _text_ap_widget(item, widget, page_rotate: int, unit: float, new_value: str | None = None):
    ap = widget.get(Name("/AP"))
    if not isinstance(ap, Dictionary) or set(ap) != {"/N"} or Name("/OC") in ap:
        _refuse("FORM_UNSUPPORTED_FIELD", "Only one static normal text appearance is supported.")
    normal = ap.get(Name("/N"))
    if not isinstance(normal, Stream) or len(normal.read_bytes()) > MAX_AP_BYTES or \
            normal.get(Name("/Subtype")) != Name("/Form") or \
            normal.get(Name("/FormType"), 1) != 1 or \
            any(key in normal for key in (Name("/OC"), Name("/Group"), Name("/SMask"))):
        _refuse("FORM_UNSUPPORTED_FIELD", "The text field has no simple saved appearance.")
    bbox = normal.get(Name("/BBox"))
    resources = normal.get(Name("/Resources"))
    if not isinstance(bbox, Array) or len(bbox) != 4 or not isinstance(resources, Dictionary):
        _refuse("FORM_UNSUPPORTED_FIELD", "The text field has an unsafe appearance box.")
    matrix = normal.get(Name("/Matrix"))
    if not _matrix_matches_rotation(matrix, page_rotate):
        _refuse("FORM_UNSUPPORTED_FIELD", "Transformed text appearances are not supported.")
    alignment = item["attributes"]["/Q"]
    if alignment is not None and _flags(alignment) != 0:
        _refuse("FORM_UNSUPPORTED_FIELD", "Only left-aligned text appearances are supported.")
    try:
        instructions = list(pikepdf.parse_content_stream(normal))
    except pikepdf.PdfError:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance cannot be parsed.")
    joined = _joined_acrobat_runs(instructions, resources)
    if joined is not None:
        return _acrobat_text_ap(item, normal, joined, resources, bbox, new_value, unit=unit)
    if any(str(inst.operator) not in _SAFE_AP_OPS for inst in instructions):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has dynamic content.")
    shows = [i for i, inst in enumerate(instructions) if str(inst.operator) == "Tj"]
    fonts = [inst for inst in instructions if str(inst.operator) == "Tf"]
    matrices = [inst for inst in instructions if str(inst.operator) == "Tm"]
    current = _ascii(item.get("display_value", item["value"]))
    if not shows and current == "":
        if tuple(str(inst.operator) for inst in instructions) == _ACROBAT_TEXT_AP_OPS[:8]:
            # A box cleared in Acrobat keeps its background and border and has no /Tx part at all.
            instructions += [ContentStreamInstruction([Name("/Tx")], Operator("BMC")),
                             ContentStreamInstruction([], Operator("EMC"))]
        return _blank_text_ap(item, normal, instructions, resources, bbox, new_value, unit=unit)
    if len(shows) != 1 or len(fonts) != 1 or len(matrices) != 1 or \
            sum(str(inst.operator) == "BT" for inst in instructions) != 1 or \
            sum(str(inst.operator) == "ET" for inst in instructions) != 1:
        _refuse("FORM_UNSUPPORTED_FIELD", "Only one saved text run per field is supported.")
    frame = _simple_ap_frame(instructions, bbox, blank=False, unit=unit)
    shown = instructions[shows[0]].operands
    if len(shown) != 1 or not isinstance(shown[0], String):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text value is ambiguous.")
    try:
        displayed = bytes(shown[0]).decode("ascii")
    except UnicodeDecodeError:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text value uses unsupported characters.")
    if displayed != current:
        _refuse("FORM_UNSUPPORTED_FIELD", "The field value and saved appearance disagree.")
    check = new_value if new_value is not None else current
    if shows[0] == len(_FILLED_AP_OPS) - 4 and \
            tuple(str(inst.operator) for inst in instructions[:7]) == _FILLED_AP_OPS[:7]:
        try:
            fill = _numbers(instructions[0].operands, 3)
            ink = _numbers(instructions[shows[0] - 2].operands, 3)
        except (ValueError, TypeError, OverflowError):
            _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has invalid colors.")
        _check_ink(current or check, fill, ink)
    font_op = fonts[0].operands
    matrix_op = matrices[0].operands
    if len(font_op) != 2 or not isinstance(font_op[0], Name) or len(matrix_op) != 6:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance is ambiguous.")
    font_resources = resources.get(Name("/Font"))
    font = font_resources.get(font_op[0]) if isinstance(font_resources, Dictionary) else None
    face, vector = _font_vector(font)
    if any(vector[ord(c)] != _fontdata.WinAnsiEncoding[ord(c)] for c in check):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font does not map text to standard visible glyphs.")
    try:
        size = float(font_op[1])
        tm = [float(value) for value in matrix_op]
    except (TypeError, ValueError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text placement is invalid.")
    if tm[:4] != [1, 0, 0, 1]:
        _refuse("FORM_UNSUPPORTED_FIELD", "Transformed or scaled text is not supported.")
    _check_length(item, check)
    if new_value is None:
        _in_view(current, face, size, tm[4], tm[5], frame, unit=unit)
        return normal, instructions
    try:
        _fits_text(check, face, size, tm[4], tm[5], frame, unit=unit)
    except FormCopyRefusal:
        # The saved position was made for other text. Place this value as in a blank field.
        begin = next(i for i, inst in enumerate(instructions) if str(inst.operator) == "BT")
        end = next(i for i, inst in enumerate(instructions) if str(inst.operator) == "ET")
        return _blank_text_ap(item, normal, instructions[:begin] + instructions[end + 1:],
                              resources, bbox, new_value, unit=unit)
    instructions[shows[0]] = ContentStreamInstruction([String(new_value.encode("ascii"))], Operator("Tj"))
    return normal, instructions


def _text_ap(item, new_value: str | None = None):
    """Validate every widget appearance of a field (re-applied to all widgets in _apply_to_pdf)."""
    w_entries = item.get("widgets")
    if w_entries and len(w_entries) > 1:
        results = [_text_ap_widget(item, entry["widget"], entry["rotate"], entry["unit"], new_value) for entry in w_entries]
        return results[0]
    return _text_ap_widget(item, item["widget"], item.get("rotate", 0), item.get("unit", 1.0), new_value)


def _signature_ap(item):
    for entry in item["widgets"]:
        widget = entry["widget"]
        ap = widget.get(Name("/AP"))
        if not isinstance(ap, Dictionary) or set(ap) != {"/N"} or Name("/OC") in ap:
            _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot has unsupported appearance.")
        normal = ap.get(Name("/N"))
        if not isinstance(normal, Stream) or len(normal.read_bytes()) > MAX_AP_BYTES or \
                normal.get(Name("/Subtype")) != Name("/Form") or \
                any(key in normal for key in (Name("/OC"), Name("/Group"), Name("/SMask"))):
            _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot has unsupported appearance stream.")
        if not _matrix_matches_rotation(normal.get(Name("/Matrix")), entry["rotate"]):
            _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot has unsupported appearance transform.")
        try:
            instructions = list(pikepdf.parse_content_stream(normal))
        except pikepdf.PdfError:
            _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot appearance cannot be parsed.")
        if any(str(inst.operator) not in _SAFE_SIG_AP_OPS for inst in instructions):
            _refuse("FORM_UNSUPPORTED_FIELD", "A signature slot appearance has unsupported commands.")


def _checkbox_ap(item):
    on_final = None
    expected_val = item["field"].get(Name("/V"))
    for entry in item.get("widgets", [{"widget": item["widget"]}]):
        widget = entry["widget"]
        ap = widget.get(Name("/AP"))
        if not isinstance(ap, Dictionary) or "/N" not in ap or \
                not set(ap).issubset({"/N", "/R", "/D"}) or Name("/OC") in ap:
            _refuse("FORM_UNSUPPORTED_FIELD", "Only saved checkbox appearance states are supported.")
        normal = ap.get(Name("/N"))
        if not isinstance(normal, Dictionary) or len(normal) != 2 or Name("/Off") not in normal:
            _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox has ambiguous saved appearance states.")
        on_name = next((state for state in normal if state != "/Off"), None)
        on = Name(on_name) if isinstance(on_name, str) and on_name.startswith("/") else None
        if on is None:
            _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox has no usable saved appearance states.")
        if on_final is None:
            on_final = on
        elif on != on_final:
            _refuse("FORM_UNSUPPORTED_FIELD", "Linked checkbox widgets disagree on checked state name.")
        for mode in ap:
            states = ap[Name(mode)]
            if not isinstance(states, Dictionary) or set(states) != {"/Off", str(on)}:
                _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox has ambiguous saved appearance states.")
            for state in states:
                stream = states[Name(state)]
                if not isinstance(stream, Stream) or any(key in stream for key in
                        (Name("/OC"), Name("/Group"), Name("/SMask"))):
                    _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox has unsupported appearance streams.")
        appearance = widget.get(Name("/AS"))
        if expected_val not in (Name("/Off"), on) or appearance != expected_val:
            _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox value and appearance disagree.")
    return on_final


def _bounded_radio_stream(stream: Stream, budget: list[int] | None = None, *,
                          allow_empty: bool = False) -> bytes:
    """Read only a small raw or single-Flate static radio appearance.

    ``allow_empty`` is an explicit opt-in used only by the unsigned signature slot check: it
    admits a stream whose stored data is genuinely zero bytes (what the writer emits for an
    empty Flate stream) and decodes to zero bytes. Every other length, filter, truncation and
    budget check still applies, including for any non-empty stored data.
    """
    try:
        compressed = stream.get(Name("/Length"))
        lowest = 0 if allow_empty else 1
        if type(compressed) is not int or not lowest <= compressed <= MAX_AP_BYTES:
            raise ValueError("invalid appearance length")
        filters = stream.get(Name("/Filter"))
        if isinstance(filters, Array):
            if len(filters) != 1:
                raise ValueError("unsupported appearance filter")
            filters = filters[0]
        if filters not in (None, Name("/FlateDecode")) or Name("/DecodeParms") in stream:
            raise ValueError("unsupported appearance filter")
        raw = stream.read_raw_bytes()
        if len(raw) != compressed:
            raise ValueError("appearance length changed")
        if filters is None or (allow_empty and compressed == 0):
            decoded = raw
        else:
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(raw, MAX_AP_BYTES + 1)
            if not decoder.eof or decoder.unconsumed_tail or decoder.unused_data:
                raise ValueError("appearance exceeds bounded decoder")
        if len(decoded) > MAX_AP_BYTES:
            raise ValueError("appearance exceeds bounded decoder")
        if budget is not None:
            budget[0] += len(decoded)
            if budget[0] > MAX_RADIO_AP_TOTAL_BYTES:
                raise ValueError("radio appearances exceed document budget")
        return decoded
    except (pikepdf.PdfError, OSError, ValueError, TypeError, OverflowError, zlib.error):
        _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance cannot be decoded within its limits.")


def _radio_widget_ap(widget, budget: list[int] | None = None, *, page_rotate: int = 0) -> Name:
    ap = widget.get(Name("/AP"))
    if not isinstance(ap, Dictionary) or not set(ap).issubset({"/N", "/R", "/D"}) or \
            Name("/N") not in ap or Name("/OC") in ap:
        _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget has no static saved appearance states.")
    normal = ap[Name("/N")]
    if not isinstance(normal, Dictionary) or len(normal) != 2 or Name("/Off") not in normal:
        _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget has ambiguous saved states.")
    on_key = next((state for state in normal if state != "/Off"), None)
    if not isinstance(on_key, str) or not re.fullmatch(r"/[A-Za-z0-9_.-]{1,120}", on_key):
        _refuse("FORM_UNSUPPORTED_FIELD", "A radio option has an unsupported export state.")
    on = Name(on_key)
    for mode in ap:
        states = ap[Name(mode)]
        if not isinstance(states, Dictionary) or set(states) != {"/Off", str(on)}:
            _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget has inconsistent appearance states.")
        for state in states:
            stream = states[Name(state)]
            if not isinstance(stream, Stream) or any(key in stream for key in
                    (Name("/OC"), Name("/Group"), Name("/SMask"))) or \
                    stream.get(Name("/Subtype")) != Name("/Form") or \
                    stream.get(Name("/FormType"), 1) != 1:
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget has an unsupported appearance stream.")
            resources = stream.get(Name("/Resources"))
            if resources is not None:
                if not isinstance(resources, Dictionary) or not set(resources).issubset({"/ProcSet"}):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance has unsupported resources.")
                procset = resources.get(Name("/ProcSet"))
                if procset is not None and (not isinstance(procset, Array) or list(procset) != [Name("/PDF")]):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance has unsupported resources.")
            matrix = stream.get(Name("/Matrix"))
            if not _matrix_matches_rotation(matrix, page_rotate):
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance has unsupported geometry.")
            bbox = stream.get(Name("/BBox"))
            try:
                box = [float(value) for value in bbox] if isinstance(bbox, Array) else []
            except (TypeError, ValueError, OverflowError):
                box = []
            if len(box) != 4 or not all(math.isfinite(value) for value in box) or \
                    box[0] >= box[2] or box[1] >= box[3]:
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance has unsupported geometry.")
            _bounded_radio_stream(stream, budget)
            try:
                instructions = list(pikepdf.parse_content_stream(stream))
            except (pikepdf.PdfError, ValueError):
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance has malformed drawing commands.")
            if len(instructions) > 2048 or any(str(item.operator) not in _SAFE_RADIO_AP_OPS
                                               for item in instructions):
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio appearance has unsupported drawing commands.")
    return on


def _radio_value(item) -> str:
    options = item["radio_options"]
    field = item["field"]
    raw = field.get(Name("/V"))
    if raw is None or raw == Name("/Off"):
        current = ""
    elif isinstance(raw, Name) and str(raw)[1:] in {option["value"] for option in options}:
        current = str(raw)[1:]
    else:
        _refuse("FORM_UNSUPPORTED_FIELD", "The radio value is not one of its saved states.")
    default = field.get(Name("/DV"))
    if default is not None and (not isinstance(default, Name) or
                                default != Name("/Off") and str(default)[1:] not in
                                {option["value"] for option in options}):
        _refuse("FORM_UNSUPPORTED_FIELD", "The radio default is not one of its saved states.")
    for option in options:
        expected = option["on_state"] if option["value"] == current else Name("/Off")
        if option["widget"].get(Name("/AS")) != expected:
            _refuse("FORM_UNSUPPORTED_FIELD", "The radio value and displayed states disagree.")
    return current


def _choice_options(item) -> tuple[list[dict], int | None, str]:
    field = item["field"]
    raw = field.get(Name("/Opt"))
    if not isinstance(raw, Array) or not 1 <= len(raw) <= MAX_CHOICE_OPTIONS or \
            any(key in field for key in (Name("/TI"), Name("/RV"))):
        _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown has no bounded, static option list.")
    options = []
    values, labels = set(), set()
    for option in raw:
        if isinstance(option, String):
            export = label = _ascii(str(option))
        elif isinstance(option, Array) and len(option) == 2 and all(isinstance(part, String) for part in option):
            export, label = (_ascii(str(part)) for part in option)
        else:
            _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown has an unsupported option.")
        if not export.strip() or not label.strip() or len(export) > 120 or len(label) > 120 or \
                export in values or label in labels:
            _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown options are blank, excessive or ambiguous.")
        values.add(export)
        labels.add(label)
        options.append({"value": export, "label": label})
    if any(option["value"] == other["label"] and option is not other
           for option in options for other in options):
        _refuse("FORM_UNSUPPORTED_FIELD", "An export value is ambiguous with another visible dropdown label.")
    saved = field.get(Name("/V"))
    selected = field.get(Name("/I"))
    blank = saved is None or (isinstance(saved, String) and str(saved) == "")
    if blank:
        if item["ancestor_selected"]:
            _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown has an inherited selected value.")
        if selected is not None and (not isinstance(selected, Array) or len(selected) != 0):
            _refuse("FORM_UNSUPPORTED_FIELD", "The blank dropdown has a selected index.")
        actual_index, display = None, ""
    else:
        if not isinstance(saved, String) or str(saved) not in values:
            _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown value and selected index disagree.")
        actual_index = next(index for index, option in enumerate(options) if option["value"] == str(saved))
        if selected is not None and (not isinstance(selected, Array) or len(selected) != 1 or
                                     type(selected[0]) is not int or selected[0] != actual_index):
            _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown value and selected index disagree.")
        display = options[actual_index]["label"]
    default = field.get(Name("/DV"))
    if default is not None and (not isinstance(default, String) or str(default) not in values):
        _refuse("FORM_UNSUPPORTED_FIELD", "The dropdown default is not a saved option.")
    item["has_selection_index"] = selected is not None
    return options, actual_index, display


def _signed_zero_appearance(item: dict, plain: str, fmt: dict | None) -> str | None:
    """Signed zero text for a formatted box whose saved number is negative but rounds to zero, else None."""
    if not isinstance(fmt, dict):
        return None
    try:
        exact = parse_numeric(plain, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True)
        if exact is None:
            return None
        rounded = round_decimal(exact, fmt.get("decimals", 2), fmt.get("rounding", "half_up"), field=item["name"])
    except FormCalcError:
        return None
    return signed_zero_text(exact, rounded, fmt)


def _values(fields: list[dict]) -> None:
    choice_count = choice_bytes = 0
    for item in fields:
        if item["kind"] in ("text", "date"):
            value = item["field"].get(Name("/V"), String(""))
            if not isinstance(value, String):
                _refuse("FORM_UNSUPPORTED_FIELD", "A text field has an unsupported saved value.")
            item["value"] = _ascii(str(value))
            item["raw_value"] = item["value"]  # the saved /V text, before it is turned into what the box shows
            fmt = (item.get("meta") or {}).get("format")
            if fmt is None and item["kind"] == "text":
                fmt = format_from_actions(item["field"])
                if fmt is not None:
                    item["meta"] = {**(item.get("meta") or {}), "format": fmt}
            shown = shown_number_text(item["value"], fmt)
            if shown == item["value"]:
                _text_ap(item)
                continue
            # A plain number is saved under formatted text. Files from earlier versions, and other
            # programs, save and show the same text, so that is still accepted.
            plain = item["value"]
            item["value"] = shown
            if plain.startswith("-") and not shown.startswith(("-", "(")):
                # Acrobat shows a negative that rounds to nothing as ($0.00), LedgerPDF as $0.00.
                item["display_value"] = f"({shown})" if fmt.get("negative_style") == "parens" else f"-{shown}"
                try:
                    _text_ap(item)
                except FormCopyRefusal:
                    del item["display_value"]
                else:
                    if ((item.get("meta") or {}).get("calculation") is not None
                            and _signed_zero_appearance(item, plain, fmt) == item["display_value"]):
                        # A calculated total reports the signed zero its box prints; inputs keep the
                        # unsigned text they have always reported.
                        item["value"] = item["display_value"]
                    continue
            try:
                _text_ap(item)
            except FormCopyRefusal:
                item["value"] = plain
                _text_ap(item)
        elif item["kind"] == "choice":
            options, index, display = _choice_options(item)
            choice_count += len(options)
            choice_bytes += sum(len(option["value"].encode("utf-8")) +
                                len(option["label"].encode("utf-8")) for option in options)
            if choice_count > MAX_CHOICE_OPTIONS_TOTAL or choice_bytes > MAX_CHOICE_TEXT_BYTES:
                _refuse("FORM_UNSUPPORTED_FIELD", "The form has too many dropdown options to list safely.")
            item["options"] = options
            item["choice_index"] = index
            item["value"] = options[index]["value"] if index is not None else ""
            item["display_value"] = display
            _text_ap(item)
        elif item["kind"] == "radio":
            item["value"] = _radio_value(item)
            item["options"] = [{key: option[key] for key in ("value", "label", "rect", "page_index")}
                               for option in item["radio_options"]]
        elif item["kind"] == "signature":
            item["value"] = ""
            _signature_ap(item)
        else:
            on = _checkbox_ap(item)
            item["on_state"] = on
            item["value"] = item["field"][Name("/V")] == on


def _has_advanced_meta(item: dict) -> bool:
    meta = item.get("meta") or {}
    return bool(
        meta
        or item["kind"] in ("date", "signature")
        or item.get("read_only")
        or item.get("required")
        or (item.get("description") and item["description"] != item["name"])
        or len(item.get("page_indices", [item["page_index"]])) > 1
    )


def _signed_input_display(item: dict) -> str | None:
    """Read the validated signed appearance when it differs from the input's logical value."""
    display = item.get("display_value")
    if item["kind"] != "text" or display is None or display == item["value"]:
        return None
    meta = item.get("meta") or {}
    fmt = meta.get("format")
    if (meta.get("calculation") is None
            and _signed_zero_appearance(item, item["raw_value"], fmt) == display):
        return display
    return None


def _clears_signed_zero(item: dict, requested: str) -> bool:
    """A typed zero is a real edit of a box that prints -0.00; typing the same small negative is not."""
    if _signed_input_display(item) is None:
        return False
    number = parse_numeric(requested, currency_symbol=item["meta"]["format"].get("currency_symbol", "$"))
    return number is not None and not number.is_signed()


def _public(item: dict, page_index: int) -> dict:
    # Keep legacy fields completely minimal when no FORM-04/FORM-05 metadata is present.
    rect = item["rect"]
    options = None
    if item["kind"] == "radio":
        on_page = [o for o in item["options"] if o.get("page_index", page_index) == page_index]
        if on_page and len(on_page) < len(item["options"]):
            left = min(o["rect"][0] for o in on_page)
            top = min(o["rect"][1] for o in on_page)
            right = max(o["rect"][0] + o["rect"][2] for o in on_page)
            bottom = max(o["rect"][1] + o["rect"][3] for o in on_page)
            rect = [round(left, 6), round(top, 6), round(right - left, 6), round(bottom - top, 6)]
            options = [{k: o[k] for k in ("value", "label", "rect")} for o in on_page]
        else:
            options = [{k: o[k] for k in ("value", "label", "rect")} for o in item["options"]]
    elif item["kind"] == "choice":
        options = item["options"]
    elif item.get("widgets") and len(item["widgets"]) > 1:
        matched = next((w for w in item["widgets"] if w["page_index"] == page_index), None)
        if matched:
            rect = matched["rect"]

    out: dict = {
        "id": item["id"],
        "label": item["label"],
        "kind": item["kind"],
        "value": item["value"],
        "rect": rect,
    }
    if options is not None:
        out["options"] = options
    display = _signed_input_display(item)
    if display is not None:
        out["display_value"] = display

    if _has_advanced_meta(item):
        meta = item.get("meta") or {}
        out["name"] = item["name"]
        if item.get("description") and item["description"] != item["label"]:
            out["description"] = item["description"]
        if item.get("required"):
            out["required"] = True
        if item.get("read_only"):
            out["read_only"] = True
        if item["kind"] == "signature":
            out["signed"] = False
        if meta.get("date_format"):
            out["date_format"] = meta["date_format"]
        if meta.get("format"):
            out["format"] = meta["format"]
        if meta.get("calculation"):
            out["calculation"] = meta["calculation"]
            out["dependencies"] = list(meta["calculation"].get("dependencies", []))
            out["allow_override"] = meta.get("allow_override", True)
            out["overridden"] = bool(meta.get("overridden", False))
            if "calculated_value" in meta:
                out["calculated_value"] = meta["calculated_value"]
    return out


def _page(command: dict, count: int) -> int:
    index = command.get("page_index")
    if type(index) is not int or not 0 <= index < count:
        _refuse("FORM_UNSUPPORTED_FIELD", "Choose an existing zero-based PDF page index.")
    return index


def _render_page(doc, index: int):
    page = doc[index]
    try:
        width, height = page.get_size()
        if not all(math.isfinite(v) and v > 0 for v in (width, height)):
            _refuse("FORM_RENDER_MISMATCH", "The form page has invalid rendered geometry.")
        scale = min(2.0, 1200 / max(width, height))
        bitmap = page.render(scale=scale, draw_annots=True)
        try:
            return bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
    finally:
        page.close()


def _render(data: bytes, index: int):
    with pdfium.PdfDocument(data) as doc:
        doc.init_forms()
        return _render_page(doc, index)


def _png(image, rect: list[float] | None = None) -> str:
    if rect is not None:
        x, y, w, h = rect
        border = 5
        box = (max(0, math.floor(x * image.width) - border),
               max(0, math.floor(y * image.height) - border),
               min(image.width, math.ceil((x + w) * image.width) + border),
               min(image.height, math.ceil((y + h) * image.height) + border))
        image = image.crop(box)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    if output.tell() > MAX_IMAGE_BYTES:
        _refuse("FORM_RENDER_MISMATCH", "A form preview exceeds the safe image limit.")
    return base64.b64encode(output.getvalue()).decode("ascii")


def _visual_order(entries: list[tuple], axis: str, right_to_left: bool) -> list:
    """Row or column order of (key, [left, top, width, height]) on the displayed page.

    PDF 32000 12.5 defines both orders on the page as viewed, after /Rotate. A widget
    joins the current row (column) when its centre lies within the first member's
    height (width).
    """
    major = 1 if axis == "row" else 0
    minor = 1 - major

    def start(entry, side: int) -> float:
        rect = entry[1]
        return -(rect[0] + rect[2]) if right_to_left and side == 0 else rect[side]

    def centre(entry) -> float:
        return start(entry, major) + entry[1][major + 2] / 2

    remaining = sorted(entries, key=lambda entry: (centre(entry), start(entry, minor)))
    ordered = []
    while remaining:
        limit = start(remaining[0], major) + remaining[0][1][major + 2]
        line = [entry for entry in remaining if centre(entry) <= limit]
        remaining = [entry for entry in remaining if centre(entry) > limit]
        ordered.extend(sorted(line, key=lambda entry: start(entry, minor)))
    return [key for key, _ in ordered]


def _structure_positions(pdf) -> dict[tuple[int, int], int]:
    """Position of each annotation referenced (by /OBJR) in the structure tree."""
    tree = pdf.Root.get(Name("/StructTreeRoot"))
    positions: dict[tuple[int, int], int] = {}
    stack = [tree] if isinstance(tree, Dictionary) else []
    seen: set[tuple[int, int]] = set()
    visited = 0
    while stack and visited < MAX_STRUCTURE_NODES:
        node = stack.pop()
        visited += 1
        if isinstance(node, Array):
            stack.extend(reversed(list(node)))
            continue
        if not isinstance(node, Dictionary):
            continue
        key = tuple(node.objgen)
        if key[0] > 0:
            if key in seen:
                continue
            seen.add(key)
        if node.get(Name("/Type")) == Name("/OBJR"):
            target = node.get(Name("/Obj"))
            if isinstance(target, Dictionary):
                positions.setdefault(tuple(target.objgen), len(positions))
            continue
        kids = node.get(Name("/K"))
        if kids is not None:
            stack.append(kids)
    return positions


def _tab_ranks(pdf, page_index: int) -> dict[tuple[int, int], int]:
    """Rank of each widget on a page in the order a reader's Tab key visits it.

    /Tabs /R and /C are geometric, /S follows the structure tree (untagged widgets
    keep annotation order, after the tagged ones). Anything else, including no
    /Tabs and the PDF 2.0 values /A and /W, is annotation array order.
    """
    page = pdf.pages[page_index]
    widgets = [annot for annot in page.obj.get(Name("/Annots"), Array())
               if annot.get(Name("/Subtype")) == Name("/Widget")]
    keys = [_key(annot) for annot in widgets]
    tabs = page.obj.get(Name("/Tabs"))
    if tabs in (Name("/R"), Name("/C")):
        preferences = pdf.Root.get(Name("/ViewerPreferences"))
        right_to_left = isinstance(preferences, Dictionary) and \
            preferences.get(Name("/Direction")) == Name("/R2L")
        keys = _visual_order([(key, _rect(annot, page)[0]) for key, annot in zip(keys, widgets)],
                             "row" if tabs == Name("/R") else "column", right_to_left)
    elif tabs == Name("/S"):
        positions = _structure_positions(pdf)
        keys = sorted(keys, key=lambda key: positions.get(key, len(positions)))
    return {key: rank for rank, key in enumerate(keys)}


def _tab_rank(item: dict, page_index: int, ranks: dict[tuple[int, int], int]) -> int:
    """A field's place on one page: its first widget there in tab order."""
    holders = item.get("radio_options") or item["widgets"]
    return min(ranks[_key(holder["widget"])] for holder in holders if holder["page_index"] == page_index)


def form_fields(command: dict) -> dict:
    data, digest = _snapshot(command.get("path"))
    with _open(data) as pdf:
        fields = _fields(pdf, digest)
        _values(fields)
        index = _page(command, len(pdf.pages))
        ranks = {index: _tab_ranks(pdf, index)}
        on_page = sorted((item for item in fields if index in item.get("page_indices", [item["page_index"]])),
                         key=lambda item: _tab_rank(item, index, ranks[index]))
        visible = [_public(item, index) for item in on_page]
        result = {"source_sha256": digest, "page_count": len(pdf.pages), "page_index": index,
                  "fields": visible, "field_count": len(visible)}
        if command.get("include_calculated_manifest") is True:
            # Opt-in, read-only manifest of every calculated field in the document, taken from
            # the same full field list in one pass so a caller can verify an exact calculated-row
            # set without listing every page. Each entry is bound to its primary physical page,
            # which is the page_index the fill and calculation replies report for that field.
            calculated = [item for item in fields if (item.get("meta") or {}).get("calculation") is not None]
            for item in calculated:
                if item["page_index"] not in ranks:
                    ranks[item["page_index"]] = _tab_ranks(pdf, item["page_index"])
            calculated.sort(key=lambda item: (item["page_index"],
                                              _tab_rank(item, item["page_index"], ranks[item["page_index"]])))
            result["calculated_fields"] = [
                {"page_index": item["page_index"], "field": _public(item, item["page_index"])}
                for item in calculated
            ]
    if command.get("include_page_image") is True:
        result["page_png"] = _png(_render(data, index))
    return result


def _choose(command: dict, fields: list[dict], page_index: int, *, preserve_input_precision: bool):
    ident = command.get("field_id")
    if not isinstance(ident, str) or len(ident) != 32:
        _refuse("FORM_UNSUPPORTED_FIELD", "Select a current form field id.")
    matches = [item for item in fields if item["id"] == ident and page_index in item.get("page_indices", [item["page_index"]])]
    if len(matches) != 1:
        _refuse("FORM_UNSUPPORTED_FIELD", "The selected form field changed. List fields again.")
    item = matches[0]
    if item["kind"] == "signature":
        _refuse("FORM_PROTECTED_FIELD", "Blank signature slots cannot be filled without a signature flow.")
    if item.get("read_only"):
        _refuse("FORM_PROTECTED_FIELD", "This read-only field cannot be edited directly.")
    if (item.get("meta") or {}).get("calculation") is not None:
        _refuse("FORM_PROTECTED_FIELD", "Calculated fields cannot be edited directly; submit an override instead.")
    wanted = command.get("value")
    typed_number = None
    currency_symbol = "$"
    if item["kind"] == "text":
        wanted = _ascii(wanted)
        fmt_spec = (item.get("meta") or {}).get("format")
        if fmt_spec and fmt_spec.get("kind") in ("number", "currency", "percent") and wanted != "":
            try:
                if preserve_input_precision and fmt_spec["kind"] in ("number", "currency"):
                    wanted, typed_number = format_typed_number(wanted, fmt_spec, field=item["name"])
                    currency_symbol = fmt_spec.get("currency_symbol", "$")
                else:
                    eval_one = evaluate_form([{"name": item["name"], "kind": "text", "value": wanted, "format": fmt_spec}])
                    wanted = str(eval_one["values"][item["name"]])
            except FormCalcError as exc:
                _refuse(exc.code, exc.detail)
        _text_ap(item, wanted)
    elif item["kind"] == "date":
        wanted = _ascii(wanted)
        df = (item.get("meta") or {}).get("date_format", "YYYY-MM-DD")
        try:
            wanted = parse_and_format_date(wanted, df, field=item["name"])
        except FormCalcError as exc:
            _refuse(exc.code, exc.detail)
        _text_ap(item, wanted)
    elif item["kind"] == "choice":
        if not isinstance(wanted, str) or wanted not in {option["value"] for option in item["options"]}:
            _refuse("FORM_INVALID_VALUE", "Select one exact dropdown export value from the listed options.")
        display = next(option["label"] for option in item["options"] if option["value"] == wanted)
        _text_ap(item, display)
    elif item["kind"] == "radio":
        if not isinstance(wanted, str) or wanted not in {option["value"] for option in item["options"]}:
            _refuse("FORM_INVALID_VALUE", "Select one exact radio export value from the listed options.")
    elif type(wanted) is not bool:
        _refuse("FORM_INVALID_VALUE", "A checkbox requires a true or false value.")
    if typed_number is None:
        unchanged = wanted == item["value"] and not _clears_signed_zero(item, command["value"])
    else:
        unchanged = wanted == item.get("display_value", item["value"]) and _stored_matches(
            item["raw_value"], typed_number, currency_symbol=currency_symbol,
        )
    if unchanged:
        _refuse("FORM_INVALID_VALUE", "The form field already has that value.")
    return item, wanted, typed_number


def _stored_matches(saved: object, expected: str, *, currency_symbol: str = "$") -> bool:
    """The reopened /V holds the number we meant to save: the same text, or the same exact Decimal."""
    if not isinstance(saved, str):
        return False
    if saved == expected:
        return True
    try:
        left = parse_numeric(saved, currency_symbol=currency_symbol, allow_extra_frac=True)
        right = parse_numeric(expected, currency_symbol=currency_symbol, allow_extra_frac=True)
    except FormCalcError:
        return False
    return left is not None and right is not None and left == right and (
        not left.is_zero() or left.is_signed() == right.is_signed())


def _apply_to_pdf(pdf, item: dict, wanted, exact: str | None = None) -> None:
    """Write one value, optionally keeping the unrounded number used by its calculation chain."""
    field = item["field"]
    if item["kind"] == "checkbox":
        state = item["on_state"] if wanted else Name("/Off")
        field[Name("/V")] = state
        for entry in item.get("widgets", [{"widget": item["widget"]}]):
            entry["widget"][Name("/AS")] = state
        return
    if item["kind"] == "radio":
        selected = next(option for option in item["radio_options"] if option["value"] == wanted)
        field[Name("/V")] = selected["on_state"]
        for option in item["radio_options"]:
            option["widget"][Name("/AS")] = (option["on_state"] if option["value"] == wanted
                                                  else Name("/Off"))
        return
    display = (next(option["label"] for option in item["options"] if option["value"] == wanted)
               if item["kind"] == "choice" else wanted)
    for entry in item.get("widgets", [{"widget": item["widget"], "rotate": item.get("rotate", 0), "unit": item.get("unit", 1.0)}]):
        w_obj = entry["widget"]
        normal, instructions = _text_ap_widget(item, w_obj, entry["rotate"], entry["unit"], display)
        revised = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        for key in (Name("/Type"), Name("/Subtype"), Name("/BBox"), Name("/Matrix"),
                    Name("/Resources"), Name("/FormType")):
            if key in normal:
                revised[key] = normal[key]
        for used in (inst.operands[0] for inst in instructions if str(inst.operator) == "Tf"):
            shared = Dictionary(revised[Name("/Resources")])
            fonts = Dictionary(shared.get(Name("/Font"), Dictionary()))
            if used not in fonts:
                fonts[used] = _named_font(item, shared, str(used)[1:])
                shared[Name("/Font")] = fonts
                revised[Name("/Resources")] = shared
        appearances = Dictionary(w_obj[Name("/AP")])
        appearances[Name("/N")] = revised
        w_obj[Name("/AP")] = appearances
    field[Name("/V")] = String(exact if exact is not None and item["kind"] == "text" else
                               stored_number_text(wanted, (item.get("meta") or {}).get("format"))
                               if item["kind"] == "text" else wanted)
    if item["kind"] == "choice" and item["has_selection_index"]:
        selected = next(index for index, option in enumerate(item["options"]) if option["value"] == wanted)
        field[Name("/I")] = Array([selected])
    if item["kind"] == "choice" or "display_value" in item:
        item["display_value"] = display


def _page_content(page) -> tuple[bytes, ...]:
    contents = page.obj.get(Name("/Contents"))
    if contents is None:
        return ()
    if isinstance(contents, Stream):
        return (contents.read_bytes(),)
    if isinstance(contents, Array) and all(isinstance(part, Stream) for part in contents):
        return tuple(part.read_bytes() for part in contents)
    _refuse("FORM_UNSUPPORTED_FIELD", "The form page has unsupported content streams.")


def _appearance_digest(item):
    if item["kind"] == "radio":
        return tuple((option["value"], tuple(sorted(
            (str(mode), str(state), sha256(_bounded_radio_stream(stream)).digest())
            for mode, states in option["widget"][Name("/AP")].items()
            for state, stream in states.items()))) for option in item["radio_options"])
    digests = []
    for entry in item.get("widgets", [{"widget": item["widget"]}]):
        appearances = entry["widget"][Name("/AP")]
        if item["kind"] in ("text", "date", "choice", "signature"):
            digests.append(sha256(appearances[Name("/N")].read_bytes()).digest())
        else:
            digests.append(tuple(sorted((str(mode), str(key), sha256(stream.read_bytes()).digest())
                                        for mode, states in appearances.items() for key, stream in states.items())))
    return digests[0] if len(digests) == 1 else tuple(digests)


def _field_shape(item):
    return (item["page_index"], item["kind"], item["label"], tuple(item["rect"]),
            item["flags"], str(item["field"].get(Name("/DV"), "")),
            item.get("has_selection_index"),
            tuple((option["value"], option["label"],
                   tuple(option["rect"]) if item["kind"] == "radio" else None)
                  for option in item.get("options", [])))


def _page_signature(page):
    return _geometry(page)[0], tuple(sha256(data).digest() for data in _page_content(page))


def _render_box(rect, size, pad=0):
    x, y, w, h = rect
    width, height = size
    return (max(0, math.floor(x * width) - pad), max(0, math.floor(y * height) - pad),
            min(width, math.ceil((x + w) * width) + pad), min(height, math.ceil((y + h) * height) + pad))


def _overlaps(left, right):
    return left[0] < right[2] and right[0] < left[2] and left[1] < right[3] and right[1] < left[3]


def _verify_visual_changes(before, after, display_size, changes, page_fields, selected_crop, *,
                           batch, storage_only_fields: set[str] | None = None):
    if before.size != after.size or abs(before.width / before.height - display_size[0] / display_size[1]) > .01:
        _refuse("FORM_RENDER_MISMATCH", "The rendered page geometry changed.")
    difference = ImageChops.difference(before, after)
    widget_boxes = {}
    for item in page_fields:
        positions = item["options"] if item["kind"] == "radio" else [{"value": item.get("widget_key"), "rect": item["rect"]}]
        for position in positions:
            widget_boxes[item["id"], position["value"]] = _render_box(position["rect"], before.size)
    fields_by_id = {item["id"]: item for item in page_fields}
    allowed = []
    images = {}
    for row in changes:
        field_id = row["field_id"]
        if row["kind"] == "radio":
            options = fields_by_id[field_id]["options"]
            changed_values = [row["after"]] + ([row["before"]] if row["before"] else [])
            targets = [option for option in options if option["value"] in changed_values]
            if not targets:
                _refuse("FORM_RENDER_MISMATCH", "The saved radio state is missing.")
            target_keys = {(field_id, o["value"]) for o in targets}
        else:
            targets = [{"rect": row["rect"], "value": row.get("widget_key")}]
            target_keys = {(field_id, row.get("widget_key"))}
        for target in targets:
            key = (field_id, target["value"])
            border = _render_box(target["rect"], before.size, pad=3)
            if row["kind"] == "radio":
                for other, box in widget_boxes.items():
                    if other in target_keys or not _overlaps(border, box):
                        continue
                    overlap = (max(border[0], box[0]), max(border[1], box[1]),
                               min(border[2], box[2]), min(border[3], box[3]))
                    if difference.crop(overlap).getbbox() is not None:
                        _refuse("FORM_RENDER_MISMATCH", "A radio change reached another widget aperture.")
            elif batch and any(_overlaps(border, box) for other, box in widget_boxes.items() if other != key):
                _refuse("FORM_UNSUPPORTED_FIELD", "Overlapping form fields cannot be filled safely.")
            proof_box = widget_boxes[key]
            proof = difference.crop(proof_box)
            if storage_only_fields and field_id in storage_only_fields:
                if proof.getbbox() is not None:
                    _refuse("FORM_RENDER_MISMATCH", "An edit to stored precision changed its field appearance.")
                continue
            if row["kind"] == "radio":
                for other, box in widget_boxes.items():
                    if other == key or not _overlaps(proof_box, box):
                        continue
                    overlap = (max(proof_box[0], box[0]), max(proof_box[1], box[1]),
                               min(proof_box[2], box[2]), min(proof_box[3], box[3]))
                    proof.paste((0, 0, 0), (overlap[0] - proof_box[0], overlap[1] - proof_box[1],
                                           overlap[2] - proof_box[0], overlap[3] - proof_box[1]))
            if proof.getbbox() is None:
                _refuse("FORM_RENDER_MISMATCH", "A proposed value did not visibly change its field.")
            allowed.append(border)
        if field_id == selected_crop:
            images = {"before_png": _png(before, row["rect"]), "after_png": _png(after, row["rect"])}
    for box in allowed:
        difference.paste((0, 0, 0), box)
    if difference.getbbox() is not None:
        _refuse("FORM_RENDER_MISMATCH", "The form edit changed pixels outside its selected fields.")
    return images


def _validate_override_requests(
    fields: list[dict],
    overrides: object,
    reset_overrides: object,
) -> tuple[dict[str, str], list[str]]:
    """Validate overrides and reset_overrides strictly against listed calculated text fields.

    Note (AF-fill2-2): Overriding read_only calculated outputs when ``allow_override=True``
    is intentional — direct edits to calculated fields fail with ``FORM_PROTECTED_FIELD``,
    while explicit overrides are allowed and validated as formatted Decimals via ``evaluate_form``.
    """
    if overrides is not None and not isinstance(overrides, dict):
        _refuse("FORM_INVALID_VALUE", "overrides must be a field-name mapping.")
    if reset_overrides is not None and not isinstance(reset_overrides, list):
        _refuse("FORM_INVALID_VALUE", "reset_overrides must be a list of field names.")
    ov_map = overrides if overrides is not None else {}
    rst_list = reset_overrides if reset_overrides is not None else []
    if len(ov_map) > 100 or len(rst_list) > 100:
        _refuse("FORM_INVALID_VALUE", "Too many override or reset targets.")
    by_name = {f["name"]: f for f in fields}
    norm_ov: dict[str, str] = {}
    norm_rst: list[str] = []
    for raw_k, raw_v in ov_map.items():
        if not isinstance(raw_k, str) or not raw_k or len(raw_k) > 120:
            _refuse("FORM_INVALID_VALUE", "Override field name must be a valid field identifier.")
        target = by_name.get(raw_k)
        fmeta = (target.get("meta") or {}) if target else {}
        if target is None or fmeta.get("calculation") is None:
            _refuse("FORM_CALC_UNKNOWN_REF", f"Override target '{raw_k}' is not a calculated field.")
        if target["kind"] != "text":
            _refuse("FORM_PROTECTED_FIELD", f"Override target '{raw_k}' cannot be overridden.")
        if fmeta.get("allow_override", True) is False:
            _refuse("FORM_CALC_INVALID_SPEC", f"Field '{raw_k}' does not allow manual overrides.")
        norm_ov[raw_k] = _ascii(raw_v)
    seen_rst: set[str] = set()
    for raw_k in rst_list:
        if not isinstance(raw_k, str) or not raw_k or len(raw_k) > 120:
            _refuse("FORM_INVALID_VALUE", "Reset override field name must be a valid field identifier.")
        if raw_k in norm_ov:
            _refuse("FORM_INVALID_VALUE", f"Field '{raw_k}' cannot appear in both overrides and reset_overrides.")
        target = by_name.get(raw_k)
        fmeta = (target.get("meta") or {}) if target else {}
        if target is None or fmeta.get("calculation") is None:
            _refuse("FORM_CALC_UNKNOWN_REF", f"Reset target '{raw_k}' is not a calculated field.")
        if raw_k not in seen_rst:
            seen_rst.add(raw_k)
            norm_rst.append(raw_k)
    return norm_ov, norm_rst


def _refuse_overprecise_overrides(fields: list[dict], overrides: dict[str, str], resets: list[str]) -> None:
    """Refuse to recalculate while a kept manual override holds digits its format does not show.

    Another program can save such a number. Keeping the override would round it, so the person must
    replace or reset each one by name. The desktop reads the field names from this message.
    """
    held = []
    for item in fields:
        meta = item.get("meta") or {}
        if meta.get("calculation") is not None and meta.get("overridden") and \
                item["name"] not in overrides and item["name"] not in resets and \
                _holds_hidden_precision(meta, item.get("raw_value", "")):
            held.append(f"'{item['name']}'")
    if held:
        _refuse(
            "FORM_UNSUPPORTED_FIELD",
            f"Manual overrides saved with more decimal places than they show: {', '.join(held)}. "
            "Replace or reset each one by name, then preview again. No copy was written.",
        )


def _run_document_calcs(pdf, fields: list[dict], proposed_values: dict[str, object],
                        overrides: object, reset_overrides: object,
                        typed_numbers: dict[str, str]) -> dict | None:
    norm_ov, norm_rst = _validate_override_requests(fields, overrides, reset_overrides)
    _refuse_overprecise_overrides(fields, norm_ov, norm_rst)
    has_calcs = any((f.get("meta") or {}).get("calculation") is not None for f in fields)
    if not has_calcs and not norm_ov and not norm_rst and not typed_numbers:
        return None
    calc_inputs = []
    for f in fields:
        fmeta = f.get("meta") or {}
        val = proposed_values.get(f["name"], f["value"])
        if f["kind"] == "checkbox":
            calc_val: str = "1" if val is True else ("0" if val is False else str(val))
        else:
            calc_val = str(val)
        calc_inputs.append({
            "name": f["name"],
            "kind": f["kind"],
            "value": calc_val,
            "format": fmeta.get("format"),
            "date_format": fmeta.get("date_format"),
            "calculation": fmeta.get("calculation"),
            "allow_override": fmeta.get("allow_override", True),
            "overridden": bool(fmeta.get("overridden", False)),
            # Stored existing field values (/V) from third-party/Acrobat binary-float writes
            # may carry >12 fractional digits (e.g. 0.30000000000000004); allow quantizing on read,
            # while user-proposed edits strictly retain the 12-digit cap (AF-calc-11).
            "allow_extra_frac": f["name"] not in proposed_values,
        })
    effective_actions = _effective_calc_actions(fields, norm_ov, norm_rst)
    calculation_order = _saved_calc_order(pdf, fields)
    order_has_only_listed_fields = len(calculation_order) == len(pdf.Root.AcroForm.get(Name("/CO"), []))
    external_operands, typed_storage = _apply_saved_precision(
        fields, calc_inputs, proposed_values, effective_actions, calculation_order, typed_numbers,
        order_has_only_listed_fields=order_has_only_listed_fields,
    )
    if not has_calcs and not norm_ov and not norm_rst:
        return None
    result = evaluate_form(calc_inputs, overrides=norm_ov, reset_overrides=norm_rst)
    result["effective_actions"] = effective_actions
    result["external_operands"] = external_operands
    result["saved_calc_order"] = calculation_order
    result["typed_storage"] = typed_storage
    return result


def _saved_calc_order(pdf, fields: list[dict]) -> list[str]:
    names_by_key = {_key(f["field"]): f["name"] for f in fields}
    return [names_by_key[key] for entry in pdf.Root.AcroForm.get(Name("/CO"), [])
            if (key := _key(entry)) in names_by_key]


def _saved_calc_action(item: dict) -> str | None:
    """The exact text of a field's saved /AA /C script, already checked by preflight."""
    actions = item["field"].get(Name("/AA"))
    action = actions.get(Name("/C")) if isinstance(actions, Dictionary) else None
    script = action.get(Name("/JS")) if isinstance(action, Dictionary) else None
    return str(script) if isinstance(script, String) else None


def _effective_calc_actions(fields: list[dict], overrides: dict[str, str], resets: list[str]) -> dict[str, str]:
    """The allowlisted calculation actions that will remain active in the written copy."""
    actions = {}
    for item in fields:
        name = item["name"]
        meta = item.get("meta") or {}
        script = _saved_calc_action(item)
        if name in resets:
            restore = meta.get("saved_c_action")
            if isinstance(restore, str) and is_allowlisted_action_script("C", restore):
                script = restore
        elif meta.get("calculation") is not None:
            if name in overrides:
                manual = bool(overrides[name].strip())
            else:
                manual = bool(meta.get("overridden")) and bool(str(item["value"]).strip())
            if manual:
                script = None
        if script is not None:
            actions[name] = script
    return actions


def _apply_saved_precision(fields: list[dict], calc_inputs: list[dict], proposed_values: dict[str, object],
                           effective_actions: dict[str, str], calculation_order: list[str],
                           typed_numbers: dict[str, str], *,
                           order_has_only_listed_fields: bool) -> tuple[set[str], dict[str, str]]:
    """Use saved and opted-in typed precision in the applicable Acrobat calculation chains."""
    if not effective_actions and not typed_numbers:
        return set(), {}
    by_name = {f["name"]: f for f in fields}
    chain = acrobat_raw_chain_fields(calc_inputs, effective_actions, calculation_order)
    typed_chain = frozenset()
    if typed_numbers and chain and order_has_only_listed_fields:
        matching_formats = {
            name for name in chain
            if matches_acrobat_number_actions(by_name[name]["field"], (by_name[name].get("meta") or {})["format"])
        }
        typed_chain = acrobat_raw_chain_fields(calc_inputs, effective_actions, calculation_order,
                                              matching_formats=matching_formats)
    typed_storage: dict[str, str] = {}
    external_operands = {dep for script in effective_actions.values() for dep in acrobat_action_dependencies(script)}
    acrobat_fed = set(external_operands)
    for name in effective_actions:
        spec = normalize_calc_spec((by_name[name].get("meta") or {}).get("calculation"))
        acrobat_fed.update((spec or {}).get("dependencies", []))
    for entry in calc_inputs:
        name = entry["name"]
        if name in typed_numbers:
            exact = typed_numbers[name]
            if name in typed_chain:
                typed_storage[name] = entry["value"] = exact
            else:
                if not _stored_matches(entry["value"], exact, currency_symbol=entry["format"].get("currency_symbol", "$")):
                    _refuse(
                        "FORM_UNSUPPORTED_FIELD",
                        f"Field '{name}' has more decimal places than it shows. Enter a rounded value "
                        "or use a supported Acrobat calculation chain.",
                    )
                # Only an exact zero can match a signed zero's logical value here, and it changes what is printed.
                if proposed_values[name] == by_name[name]["value"] and _signed_input_display(by_name[name]) is None:
                    _refuse("FORM_INVALID_VALUE", "The form field already has that value.")
        if name in chain:
            entry["trust_raw"] = True
            if entry["calculation"] is None and name not in proposed_values:
                entry["value"] = by_name[name]["raw_value"]
        elif entry["calculation"] is None and entry["kind"] == "text" and \
                name in acrobat_fed and name not in proposed_values and \
                _holds_hidden_precision(entry, by_name[name]["raw_value"]):
            _refuse(
                "FORM_UNSUPPORTED_FIELD",
                f"Field '{name}' holds more decimal places than it shows and feeds a calculation Acrobat "
                "also runs, but not in a form LedgerPDF can add up the same way. Round it in Acrobat first.",
            )
    return external_operands, typed_storage


def _holds_hidden_precision(entry: dict, raw: str) -> bool:
    try:
        fmt = normalize_format_spec(entry.get("format"), kind="text")
        if fmt["kind"] not in ("number", "currency", "percent"):
            return False
        symbol = fmt.get("currency_symbol", "$")
        value = parse_numeric(raw, currency_symbol=symbol, allow_extra_frac=True)
        shown = parse_numeric(shown_number_text(raw, fmt), currency_symbol=symbol, allow_extra_frac=True)
        return value != shown
    except FormCalcError:
        return False  # evaluate_form reports a malformed number itself


def _preserve_input_precision(command: dict) -> bool:
    enabled = command.get("preserve_input_precision", False)
    if type(enabled) is not bool:
        _refuse("FORM_INVALID_VALUE", "preserve_input_precision must be true or false.")
    return enabled


def form_calc_preview(command: dict) -> dict:
    """Read-only full-document calculation & dependency inspection preview."""
    if not isinstance(command, dict):
        _refuse("FORM_INVALID_VALUE", "Send one calculation preview request.")
    preserve_input_precision = _preserve_input_precision(command)
    data, digest = _snapshot(command.get("path"), _sha(command.get("source_sha256")))
    changes = command.get("changes") if "changes" in command else []
    if not isinstance(changes, list) or len(changes) > 24:
        _refuse("FORM_INVALID_VALUE", "Send between 0 and 24 valid field changes.")
    overrides = command.get("overrides")
    reset_overrides = command.get("reset_overrides")

    with _open(data) as pdf:
        fields = _fields(pdf, digest)
        _values(fields)
        _validate_override_requests(fields, overrides, reset_overrides)
        proposed: dict[str, object] = {}
        typed_numbers: dict[str, str] = {}
        for ch in changes:
            if not isinstance(ch, dict):
                _refuse("FORM_INVALID_VALUE", "Invalid draft change.")
            p_idx = _page(ch, len(pdf.pages))
            item, wanted, typed_number = _choose(ch, fields, p_idx, preserve_input_precision=preserve_input_precision)
            if item["name"] in proposed:
                _refuse("FORM_INVALID_VALUE", "Each field can appear only once in the proposed changes.")
            proposed[item["name"]] = wanted
            if typed_number is not None:
                typed_numbers[item["name"]] = typed_number
        try:
            evaluated = _run_document_calcs(pdf, fields, proposed, overrides, reset_overrides, typed_numbers)
        except FormCalcError as exc:
            _refuse(exc.code, exc.detail)
            raise AssertionError("unreachable")
        if evaluated is None:
            return {"source_sha256": digest, "page_count": len(pdf.pages), "order": [], "recalculated": []}
        by_name = {f["name"]: f for f in fields}
        recalculated = []
        for rec in evaluated["calculated"]:
            f = by_name[rec["name"]]
            displayed = f.get("display_value", f["value"])
            recalculated.append({
                "name": rec["name"],
                "field_id": f["id"],
                "page_index": f["page_index"],
                "before": displayed,
                "after": rec["formatted_value"],
                "calculated_value": rec["calculated_value"],
                "overridden": rec["overridden"],
                "dependencies": rec["dependencies"],
                "changed": rec["formatted_value"] != displayed,
            })
        return {
            "source_sha256": digest,
            "page_count": len(pdf.pages),
            "order": evaluated["order"],
            "recalculated": recalculated,
        }


def _edited(command: dict, *, apply: bool, batch: bool = False) -> dict:
    preserve_input_precision = batch and _preserve_input_precision(command)
    requests = command.get("changes") if batch else [command]
    overrides = command.get("overrides")
    reset_overrides = command.get("reset_overrides")
    has_override_ops = bool(overrides or reset_overrides)
    if (not isinstance(requests, list) or len(requests) > 24 or
            (len(requests) == 0 and not (batch and has_override_ops)) or
            not all(isinstance(row, dict) for row in requests)):
        _refuse("FORM_INVALID_VALUE", "Choose between one and 24 distinct form fields.")

    source, digest = _snapshot(command.get("path"), _sha(command.get("source_sha256")))
    rows, by_page, proposed = [], {}, {}
    recalculated_rows: list[dict] = []

    with _open(source) as pdf:
        fields = _fields(pdf, digest)
        _values(fields)
        norm_ov, norm_rst = _validate_override_requests(fields, overrides, reset_overrides)
        count = len(pdf.pages)
        pages_before = [_page_signature(page) for page in pdf.pages]
        original = {f["name"]: (_field_shape(f), f["value"], _appearance_digest(f)) for f in fields}

        page_fields: dict[int, list[dict]] = {}
        for field in fields:
            if field["kind"] == "radio":
                opts_by_page: dict[int, list[dict]] = {}
                for opt in field["options"]:
                    opts_by_page.setdefault(opt.get("page_index", field["page_index"]), []).append(opt)
                for p_idx, p_opts in opts_by_page.items():
                    page_fields.setdefault(p_idx, []).append({
                        "id": field["id"],
                        "rect": field["rect"] if len(opts_by_page) == 1 else p_opts[0]["rect"],
                        "kind": "radio",
                        "options": p_opts,
                    })
            elif field.get("widgets"):
                for w_idx, w in enumerate(field["widgets"]):
                    page_fields.setdefault(w["page_index"], []).append({
                        "id": field["id"],
                        "widget_key": f"{w['page_index']}:{w_idx}",
                        "rect": w["rect"],
                        "kind": field["kind"],
                        "options": [],
                    })
            else:
                page_fields.setdefault(field["page_index"], []).append({
                    "id": field["id"],
                    "widget_key": None,
                    "rect": field["rect"],
                    "kind": field["kind"],
                    "options": field.get("options", []),
                })

        display_sizes = {}
        selections = []
        typed_numbers: dict[str, str] = {}
        storage_only_fields: set[str] = set()
        for request in requests:
            index = _page(request, count)
            item, wanted, typed_number = _choose(request, fields, index, preserve_input_precision=preserve_input_precision)
            if item["name"] in proposed:
                _refuse("FORM_INVALID_VALUE", "Each field can appear only once in the proposed changes.")
            target_rect = item["rect"]
            if item.get("widgets") and len(item["widgets"]) > 1:
                matched_w = next((w for w in item["widgets"] if w["page_index"] == index), None)
                if matched_w:
                    target_rect = matched_w["rect"]
            if typed_number is not None:
                typed_numbers[item["name"]] = typed_number
                if wanted == item.get("display_value", item["value"]):
                    storage_only_fields.add(item["id"])
            row: dict = {"page_index": index, "field_id": item["id"], "label": item["label"],
                         "kind": item["kind"], "rect": target_rect, "before": item["value"], "after": wanted}
            fmeta_row = item.get("meta") or {}
            if batch:
                display = _signed_input_display(item)
                if display is not None:
                    row["display_before"] = display
                if fmeta_row.get("format"):
                    row["format"] = fmeta_row["format"]
                if fmeta_row.get("date_format"):
                    row["date_format"] = fmeta_row["date_format"]
            rows.append(row)
            # Register every widget of this field in visual diff verification (handles multi-page & same-page widgets/radios).
            if item["kind"] == "radio":
                changed_vals = {wanted} | ({item["value"]} if item["value"] else set())
                for opt in item["options"]:
                    if opt["value"] in changed_vals:
                        p_idx = opt.get("page_index", index)
                        by_page.setdefault(p_idx, []).append({**row, "page_index": p_idx, "rect": opt["rect"]})
                        display_sizes[p_idx] = _geometry(pdf.pages[p_idx])[1].display_size
            elif item.get("widgets") and len(item["widgets"]) > 1:
                for w_idx, w in enumerate(item["widgets"]):
                    by_page.setdefault(w["page_index"], []).append({
                        **row, "page_index": w["page_index"], "rect": w["rect"],
                        "widget_key": f"{w['page_index']}:{w_idx}",
                    })
                    display_sizes[w["page_index"]] = _geometry(pdf.pages[w["page_index"]])[1].display_size
            else:
                wkey = "0:0" if item.get("widgets") else None
                if item.get("widgets") and len(item["widgets"]) == 1:
                    wkey = f"{item['widgets'][0]['page_index']}:0"
                by_page.setdefault(index, []).append({**row, "widget_key": wkey})
                display_sizes[index] = _geometry(pdf.pages[index])[1].display_size
            proposed[item["name"]] = wanted
            selections.append((item, wanted))

        try:
            calc_res = _run_document_calcs(pdf, fields, proposed, norm_ov, norm_rst, typed_numbers)
        except FormCalcError as exc:
            _refuse(exc.code, exc.detail)
            raise AssertionError("unreachable")

        by_name = {f["name"]: f for f in fields}
        calc_updates = []
        storage_only_updates: list[tuple[dict, str]] = []
        calc_storage: dict[str, str] = {}
        typed_storage = calc_res["typed_storage"] if calc_res is not None else {}
        saved_c_actions: dict[str, str] = {}
        cleared_c_actions: set[str] = set()
        # Replaced overrides, and every total computed from one (records come in dependency order).
        replaced = set(norm_ov)
        if calc_res is not None:
            for rec in calc_res["calculated"]:
                if not replaced.isdisjoint(rec["dependencies"]):
                    replaced.add(rec["name"])
                c_item = by_name[rec["name"]]
                new_val = _ascii(rec["formatted_value"])
                displayed = c_item.get("display_value", c_item["value"])
                fmeta = c_item.get("meta") or {}
                fmeta["overridden"] = rec["overridden"]
                fmeta["calculated_value"] = rec["calculated_value"]
                recalc_entry = {
                    "name": rec["name"],
                    "field_id": c_item["id"],
                    "page_index": c_item["page_index"],
                    "before": displayed,
                    "after": new_val,
                    "calculated_value": rec["calculated_value"],
                    "overridden": rec["overridden"],
                    "dependencies": rec["dependencies"],
                }
                recalculated_rows.append(recalc_entry)
                if rec["overridden"] and Name("/AA") in c_item["field"]:
                    aa_field = Dictionary(c_item["field"][Name("/AA")])
                    if Name("/C") in aa_field:
                        c_act = aa_field[Name("/C")]
                        if isinstance(c_act, Dictionary) and Name("/JS") in c_act:
                            saved_c_actions[rec["name"]] = str(c_act[Name("/JS")])
                        del aa_field[Name("/C")]
                        if len(aa_field) == 0:
                            del c_item["field"][Name("/AA")]
                        else:
                            c_item["field"][Name("/AA")] = aa_field
                elif rec["name"] in norm_rst and not rec["overridden"]:
                    saved_js = calc_res["effective_actions"].get(rec["name"])
                    if saved_js is not None and saved_js != _saved_calc_action(c_item):
                        aa_field = Dictionary(c_item["field"].get(Name("/AA"), Dictionary()))
                        aa_field[Name("/C")] = pdf.make_indirect(Dictionary({
                            "/S": Name("/JavaScript"),
                            "/JS": String(saved_js),
                        }))
                        c_item["field"][Name("/AA")] = aa_field
                        cleared_c_actions.add(rec["name"])
                exact = rec.get("exact_value")
                # A recomputed box can also feed another external action without qualifying for
                # raw precision itself. Save the number used by the evaluator even if its /AP is unchanged.
                name = rec["name"]
                save_value = exact
                if save_value is None and (name in calc_res["external_operands"] or name in replaced):
                    save_value = stored_number_text(new_val, fmeta.get("format"))
                if save_value is not None:
                    calc_storage[name] = save_value
                    if new_val == displayed and not _stored_matches(c_item.get("raw_value"), save_value):
                        storage_only_updates.append((c_item, save_value))
                        proposed[name] = new_val
                if new_val != displayed:
                    _text_ap(c_item, new_val)
                    proposed[c_item["name"]] = new_val
                    calc_updates.append((c_item, new_val))
                    for w_idx, w in enumerate(c_item.get("widgets", [{"page_index": c_item["page_index"], "rect": c_item["rect"]}])):
                        p_idx = w["page_index"]
                        wkey = f"{p_idx}:{w_idx}" if c_item.get("widgets") else None
                        vis_row = {"page_index": p_idx, "field_id": c_item["id"], "label": c_item["label"],
                                   "kind": c_item["kind"], "rect": w["rect"], "before": displayed, "after": new_val,
                                   "widget_key": wkey}
                        by_page.setdefault(p_idx, []).append(vis_row)
                        display_sizes[p_idx] = _geometry(pdf.pages[p_idx])[1].display_size

        values = [[row["page_index"], row["field_id"], row["after"]] for row in rows]
        if batch:
            token_base: list = [digest, "form_batch_v1", values]
            if preserve_input_precision:
                token_base.extend(["preserve_input_precision", typed_storage])
            if norm_ov or norm_rst:
                token_base.extend([norm_ov, norm_rst])
        else:
            token_base = [digest, *values[0]]
            if norm_ov or norm_rst:
                token_base.extend([norm_ov, norm_rst])
        preview_id = sha256(json.dumps(token_base, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        if apply and command.get("preview_id") != preview_id:
            _refuse("FORM_SOURCE_CHANGED", "The preview changed. Preview these fields again.")
        default_crop = rows[0]["field_id"] if rows else (recalculated_rows[0]["field_id"] if recalculated_rows else None)
        crop = command.get("preview_field_id", default_crop) if batch else default_crop
        valid_crops = [row["field_id"] for row in rows] + [r["field_id"] for r in recalculated_rows]
        if crop not in valid_crops:
            _refuse("FORM_INVALID_VALUE", "Choose a preview from the proposed fields.")

        for item, wanted in selections + calc_updates:
            name = item["name"]
            exact = typed_storage.get(name, calc_storage.get(name))
            if item["id"] in storage_only_fields:
                assert exact is not None
                storage_only_updates.append((item, exact))
                continue
            _apply_to_pdf(pdf, item, wanted, exact)
            if item["kind"] in ("text", "date", "choice"):
                shape, old_value, _ = original[item["name"]]
                original[item["name"]] = (shape, old_value, _appearance_digest(item))
        for item, stored in storage_only_updates:
            item["field"][Name("/V")] = String(stored)

        # What the saved copy must hold as each box's stored number: typed text as the box stores it,
        # a total as the number Acrobat would save for it.
        expected_stored: dict[str, str] = {**calc_storage, **typed_storage}
        for item, wanted in selections:
            if item["kind"] == "text":
                expected_stored.setdefault(item["name"], stored_number_text(wanted, (item.get("meta") or {}).get("format")))
        for item, wanted in calc_updates:
            expected_stored.setdefault(item["name"], stored_number_text(wanted, (item.get("meta") or {}).get("format")))

        # Persist updated override flags cleanly in /AcroForm /LedgerCalc only when calculations exist.
        if calc_res is not None and any((f.get("meta") or {}).get("calculation") is not None for f in fields):
            acro = pdf.Root.AcroForm
            parsed_meta = parse_ledger_calc_metadata(acro.get(Name("/LedgerCalc"))) or {"fields": {}}
            mfields = dict(parsed_meta.get("fields") or {})
            for rec in calc_res["calculated"]:
                entry_m = dict(mfields.get(rec["name"]) or {})
                entry_m["overridden"] = rec["overridden"]
                entry_m["calculated_value"] = rec["calculated_value"]
                if rec["name"] in saved_c_actions:
                    entry_m["saved_c_action"] = saved_c_actions[rec["name"]]
                elif rec["name"] in cleared_c_actions or not rec["overridden"]:
                    entry_m.pop("saved_c_action", None)
                mfields[rec["name"]] = entry_m
            parsed_meta["fields"] = mfields
            acro[Name("/LedgerCalc")] = String(serialize_ledger_calc_metadata(parsed_meta))

        output = BytesIO()
        pdf.save(output)
        if output.tell() > MAX_SOURCE_BYTES:
            _refuse("FORM_UNSUPPORTED_FIELD", "The filled PDF exceeds the supported file size.")
        changed = output.getvalue()

    changed_digest = sha256(changed).hexdigest()
    with _open(changed) as reopened:
        after_fields = _fields(reopened, changed_digest)
        _values(after_fields)
        if {field["name"] for field in after_fields} != set(original):
            _refuse("FORM_RENDER_MISMATCH", "The saved form field tree changed.")
        if calc_res is not None:
            actual_actions = {f["name"]: script for f in after_fields if (script := _saved_calc_action(f)) is not None}
            if actual_actions != calc_res["effective_actions"] or \
                    _saved_calc_order(reopened, after_fields) != calc_res["saved_calc_order"]:
                _refuse("FORM_RENDER_MISMATCH", "The saved Acrobat calculation actions or order changed unexpectedly.")
        for other in after_fields:
            name = other["name"]
            shape, old_value, expected_appearance = original[name]
            actual = other.get("display_value", other["value"]) if name in typed_storage else other["value"]
            if _field_shape(other) != shape or actual != proposed.get(name, old_value):
                _refuse("FORM_RENDER_MISMATCH", "The saved field value, position or type disagrees.")
            if name in expected_stored and not _stored_matches(other.get("raw_value"), expected_stored[name]):
                _refuse("FORM_RENDER_MISMATCH", "The saved field number disagrees with its calculated result.")
            if _appearance_digest(other) != expected_appearance:
                _refuse("FORM_RENDER_MISMATCH", "A saved field appearance changed unexpectedly.")
        if [_page_signature(page) for page in reopened.pages] != pages_before:
            _refuse("FORM_RENDER_MISMATCH", "The saved page count, geometry or printed content changed.")

    result: dict = {"source_sha256": digest, "page_count": count, "preview_id": preview_id}
    if batch:
        result["changes"] = rows
    elif rows:
        result.update({key: rows[0][key] for key in ("page_index", "field_id", "rect", "before", "after")})
    if recalculated_rows:
        result["recalculated"] = recalculated_rows

    include_images = command.get("include_images", not apply) is True
    with pdfium.PdfDocument(source) as original_view, pdfium.PdfDocument(changed) as filled_view:
        original_view.init_forms()
        filled_view.init_forms()
        for index in range(count):
            before, after = _render_page(original_view, index), _render_page(filled_view, index)
            if index not in by_page:
                if before.size != after.size or ImageChops.difference(before, after).getbbox() is not None:
                    _refuse("FORM_RENDER_MISMATCH", "An unrelated page changed while filling the form.")
                continue
            images = _verify_visual_changes(before, after, display_sizes[index], by_page[index],
                                            page_fields[index], crop if include_images else None,
                                            batch=batch, storage_only_fields=storage_only_fields)
            if images:
                result.update(images)
                if batch:
                    result["preview_field_id"] = crop
    if apply:
        output_path = command.get("output_path")
        if not isinstance(output_path, str) or Path(output_path).suffix.lower() != ".pdf":
            _refuse("FORM_INVALID_VALUE", "Choose a new PDF output filename.")
        try:
            result["output_path"] = publish_new_pdf(output_path, changed,
                before_publish=lambda: _snapshot(command.get("path"), digest))
        except FileExistsError:
            _refuse("FORM_OUTPUT_EXISTS", "Choose a new filename; the destination already exists.")
        result["output_sha256"] = changed_digest
    return result


def form_fill_preview(command: dict) -> dict:
    return _edited(command, apply=False)


def form_fill_apply(command: dict) -> dict:
    return _edited(command, apply=True)


def form_batch_preview(command: dict) -> dict:
    return _edited(command, apply=False, batch=True)


def form_batch_apply(command: dict) -> dict:
    return _edited(command, apply=True, batch=True)
