"""Fill one conservative AcroForm field into a new, interactive PDF copy.

The source is a bounded immutable snapshot. This accepts one visible widget
per terminal text/checkbox/choice field, or one ordinary same-page radio group
whose widgets have distinct saved states. It never asks a viewer to invent a
missing appearance from /NeedAppearances.
"""
from __future__ import annotations

import base64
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
from .geometry import user_to_visual
from .pdf_snapshot import read_pdf_snapshot


MAX_PAGES = 500
MAX_FIELDS = 500
MAX_FIELD_DEPTH = 32
MAX_AP_BYTES = 65536
MAX_RADIO_AP_TOTAL_BYTES = 8_000_000
MAX_TEXT_CHARS = 256
MAX_CHOICE_OPTIONS = 100
MAX_CHOICE_OPTIONS_TOTAL = 1000
MAX_CHOICE_TEXT_BYTES = 65536
_CHOICE_COMBO_FLAG = 1 << 17
_CHOICE_SAFE_FLAGS = _CHOICE_COMBO_FLAG | (1 << 1) | (1 << 2)  # Required, NoExport
MAX_IMAGE_BYTES = 1_500_000
_TEXT_FLAGS = (1 << 12) | (1 << 13) | (1 << 20) | (1 << 24) | (1 << 25)
_SENSITIVE_TEXT_FLAGS = (1 << 13) | (1 << 20)
_BUTTON_UNSUPPORTED_FLAGS = (1 << 15) | (1 << 16)
_RADIO_FLAG = 1 << 15
_PUSHBUTTON_FLAG = 1 << 16
_RADIO_SAFE_FLAGS = _RADIO_FLAG | (1 << 14) | (1 << 1) | (1 << 2)
_SENSITIVE_ANNOT_FLAGS = 1 | 2 | 32 | 256
_SAFE_AP_OPS = frozenset({"q", "Q", "rg", "RG", "g", "G", "re", "f", "f*", "S", "s", "w",
                           "W", "n", "BMC", "EMC", "BT", "ET", "Tf", "Tm", "Tj"})
_SAFE_RADIO_AP_OPS = frozenset({"q", "Q", "cm", "g", "G", "rg", "RG", "w", "m", "l", "c",
                                 "v", "y", "h", "re", "S", "s", "f", "f*", "B", "B*", "b", "b*", "n"})
_LATIN_FONTS = frozenset({"Helvetica", "Helvetica-Bold", "Helvetica-Oblique",
                           "Helvetica-BoldOblique", "Times-Roman", "Times-Bold",
                           "Times-Italic", "Times-BoldItalic", "Courier", "Courier-Bold",
                           "Courier-Oblique", "Courier-BoldOblique"})
_BLANK_AP_OPS = ("rg", "re", "f", "RG", "w", "re", "s", "BMC", "q",
                 "re", "W", "n", "g", "G", "Q", "EMC")
_FILLED_AP_OPS = _BLANK_AP_OPS[:14] + ("BT", "Tf", "rg", "Tm", "Tj", "ET") + _BLANK_AP_OPS[14:]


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


def _snapshot(path: str, expected: str | None = None) -> tuple[bytes, str]:
    try:
        data, digest = read_pdf_snapshot(path, operation="Form fill")
    except (OSError, ValueError) as exc:
        _refuse("FORM_UNSAFE_DOCUMENT", "Choose a regular, readable PDF source.")
    if expected is not None and digest != _sha(expected):
        _refuse("FORM_SOURCE_CHANGED", "The PDF changed. List its fields again.")
    return data, digest


def _open(data: bytes):
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except (pikepdf.PasswordError, pikepdf.PdfError) as exc:
        _refuse("FORM_UNSAFE_DOCUMENT", "Encrypted or unreadable PDFs cannot be filled as a copy.")
    if pdf.is_encrypted:
        pdf.close()
        _refuse("FORM_UNSAFE_DOCUMENT", "Encrypted PDFs cannot be filled as a copy.")
    return pdf


def _preflight(pdf) -> None:
    if not 0 < len(pdf.pages) <= MAX_PAGES:
        _refuse("FORM_UNSUPPORTED_FIELD", "This form exceeds the supported page limit.")
    root = pdf.Root
    acro = root.get(Name("/AcroForm"))
    if not isinstance(acro, Dictionary) or not isinstance(acro.get(Name("/Fields")), Array):
        _refuse("FORM_UNSUPPORTED_FIELD", "The PDF has no ordinary AcroForm field tree.")
    if Name("/OCProperties") in root:
        _refuse("FORM_UNSAFE_DOCUMENT", "Optional-content forms are not supported.")
    if any(key in root for key in (Name("/Perms"), Name("/OpenAction"), Name("/AA"))) or \
            any(key in acro for key in (Name("/XFA"), Name("/CO"), Name("/AA"))) or \
            bool(acro.get(Name("/NeedAppearances"), False)) or _flags(acro.get(Name("/SigFlags"), 0)):
        _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or dynamic forms are not supported.")
    names = root.get(Name("/Names"))
    if isinstance(names, Dictionary) and Name("/JavaScript") in names:
        _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")
    for page in pdf.pages:
        if Name("/AA") in page.obj:
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted forms are not supported.")
    for obj in pdf.objects:
        if isinstance(obj, (Dictionary, Stream)) and (
                Name("/ByteRange") in obj or obj.get(Name("/Type")) == Name("/Sig") or
                Name("/JS") in obj or Name("/JavaScript") in obj or Name("/OC") in obj):
            _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content forms are not supported.")
    # Even a damaged private review payload is out of scope. Do not expose its
    # contents or render it into an agent's preview.
    try:
        saved = session_store.read_session(pdf)
    except Exception:
        _refuse("FORM_UNSAFE_DOCUMENT", "Private review binders cannot be filled as a copy.")
    if saved.get("found"):
        _refuse("FORM_UNSAFE_DOCUMENT", "Private review binders cannot be filled as a copy.")


def _part(value) -> str:
    if not isinstance(value, String):
        _refuse("FORM_UNSUPPORTED_FIELD", "Form field names must be simple text.")
    text = str(value)
    if not text or len(text) > 120 or any(category(c) in {"Cc", "Cf"} for c in text):
        _refuse("FORM_UNSUPPORTED_FIELD", "Form field names are unsupported.")
    return text


def _rect(widget, page) -> tuple[list[float], tuple[float, float, float, float]]:
    values = widget.get(Name("/Rect"))
    if not isinstance(values, Array) or len(values) != 4:
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has no usable rectangle.")
    try:
        x0, y0, x1, y1 = (float(v) for v in values)
        _, geom = _geometry(page)
        corners = [user_to_visual(geom, x, y) for x, y in
                   ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
    except (TypeError, ValueError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has unsupported page geometry.")
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or x1 - x0 < 8 or y1 - y0 < 8:
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget is too small to fill safely.")
    left, top = min(x for x, _ in corners), min(y for _, y in corners)
    right, bottom = max(x for x, _ in corners), max(y for _, y in corners)
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        _refuse("FORM_UNSUPPORTED_FIELD", "A form widget is not fully visible on its page.")
    return [round(left, 6), round(top, 6), round(right-left, 6), round(bottom-top, 6)], (x0, y0, x1, y1)


def _fields(pdf, digest: str) -> list[dict]:
    _preflight(pdf)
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

    defaults = {key: acro.get(key) for key in ("/Q", "/DA", "/MaxLen")}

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
        if any(k in node for k in (Name("/AA"), Name("/A"), Name("/RV"), Name("/Lock"))):
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted or dynamic form fields are not supported.")
        name = parent_name + ("." if parent_name else "") + _part(node.get(Name("/T")))
        field_type = node.get(Name("/FT"), inherited_type)
        flags = _flags(node.get(Name("/Ff"), inherited_flags))
        attributes = {key: node.get(key, fallback) for key, fallback in inherited.items()}
        if field_type == Name("/Sig") or (field_type == Name("/Tx") and flags & _SENSITIVE_TEXT_FLAGS):
            _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")
        kids = node.get(Name("/Kids"))
        radio_widgets = None
        if kids is not None:
            if not isinstance(kids, Array) or not kids or len(kids) > MAX_FIELDS:
                _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is ambiguous.")
            if any(not isinstance(child, Dictionary) for child in kids):
                _refuse("FORM_UNSUPPORTED_FIELD", "The form field tree is malformed.")
            widget_children = [child for child in kids if child.get(Name("/Subtype")) == Name("/Widget")]
            if widget_children:
                if (field_type == Name("/Btn") and flags & _RADIO_FLAG and
                        not flags & _PUSHBUTTON_FLAG and len(widget_children) >= 2):
                    if len(kids) != len(widget_children) or len(kids) > MAX_CHOICE_OPTIONS or \
                            node.get(Name("/Subtype")) == Name("/Widget"):
                        _refuse("FORM_UNSUPPORTED_FIELD", "The radio group has ambiguous widgets.")
                    radio_widgets = widget_children
                    widget = radio_widgets[0]
                else:
                    if len(kids) != 1 or len(widget_children) != 1 or node.get(Name("/Subtype")) == Name("/Widget"):
                        _refuse("FORM_UNSUPPORTED_FIELD", "Grouped widgets are not supported in this form slice.")
                    widget = widget_children[0]
                if any(_key(child.get(Name("/Parent"))) != key or Name("/T") in child for child in widget_children):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A form widget has ambiguous ownership.")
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
        if radio_widgets is not None:
            if flags & ~_RADIO_SAFE_FLAGS or flags & 1 or ancestor_selected or \
                    any(key in node for key in (Name("/Opt"), Name("/I"), Name("/AS"))):
                _refuse("FORM_UNSUPPORTED_FIELD", "This radio group has unsupported flags or option mapping.")
            radio_page = None
            options = []
            seen_values, seen_labels = set(), set()
            for child in radio_widgets:
                child_key = _key(child)
                if child_key not in widgets or child_key in seen_widgets:
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio widget is missing or duplicated.")
                seen_widgets.add(child_key)
                page_index, actual = widgets[child_key]
                if radio_page is None:
                    radio_page = page_index
                elif page_index != radio_page:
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
                on = _radio_widget_ap(actual, radio_ap_budget)
                value = str(on)[1:]
                option_label = _part(child[Name("/TU")]) if Name("/TU") in child else value
                if not option_label.strip() or len(option_label) > 120 or any(
                        not 32 <= ord(char) <= 126 for char in option_label):
                    _refuse("FORM_UNSUPPORTED_FIELD", "A radio option has an unsupported visible label.")
                if value in seen_values or option_label in seen_labels:
                    _refuse("FORM_UNSUPPORTED_FIELD", "Radio options must have distinct states and labels.")
                seen_values.add(value)
                seen_labels.add(option_label)
                visual, _ = _rect(child, pdf.pages[page_index])
                options.append({"value": value, "label": option_label, "rect": visual,
                                "widget": actual, "on_state": on})
            if any(option["value"] == other["label"] and option is not other
                   for option in options for other in options):
                _refuse("FORM_UNSUPPORTED_FIELD", "A radio export value is ambiguous with another visible label.")
            for i, first in enumerate(options):
                a = first["rect"]
                for second in options[i+1:]:
                    b = second["rect"]
                    if a[0] < b[0]+b[2] and b[0] < a[0]+a[2] and a[1] < b[1]+b[3] and b[1] < a[1]+a[3]:
                        _refuse("FORM_UNSUPPORTED_FIELD", "Radio widget apertures overlap.")
            left = min(option["rect"][0] for option in options)
            top = min(option["rect"][1] for option in options)
            right = max(option["rect"][0] + option["rect"][2] for option in options)
            bottom = max(option["rect"][1] + option["rect"][3] for option in options)
            label = _part(node.get(Name("/TU"))) if node.get(Name("/TU")) is not None else name
            field_id = sha256(f"{digest}:{name}:{key}:{tuple(_key(child) for child in radio_widgets)}:{radio_page}".encode()).hexdigest()[:32]
            found.append({"id": field_id, "label": label, "kind": "radio",
                          "rect": [round(left, 6), round(top, 6), round(right-left, 6), round(bottom-top, 6)],
                          "page_index": radio_page, "name": name, "field": node,
                          "widget": widget, "radio_options": options, "flags": flags})
            return
        widget_key = _key(widget)
        if widget_key not in widgets or widget_key in seen_widgets:
            _refuse("FORM_UNSUPPORTED_FIELD", "A form widget is missing or duplicated.")
        seen_widgets.add(widget_key)
        page_index, actual_widget = widgets[widget_key]
        if widget.get(Name("/P")) is not None and _key(widget.P) != _key(pdf.pages[page_index].obj):
            _refuse("FORM_UNSUPPORTED_FIELD", "A form widget points to another page.")
        annot_flags = _flags(widget.get(Name("/F"), 0))
        if annot_flags & _SENSITIVE_ANNOT_FLAGS or not (annot_flags & 4):
            _refuse("FORM_PROTECTED_FIELD", "A protected form field prevents listing or filling this PDF.")
        if flags & 1 or field_type not in (Name("/Tx"), Name("/Btn"), Name("/Ch")):
            _refuse("FORM_UNSUPPORTED_FIELD", "Only printable single-line text, checkboxes and dropdowns are supported.")
        if field_type == Name("/Tx") and flags & _TEXT_FLAGS:
            _refuse("FORM_UNSUPPORTED_FIELD", "Only ordinary single-line text fields are supported.")
        if field_type == Name("/Btn") and flags & _BUTTON_UNSUPPORTED_FLAGS:
            _refuse("FORM_UNSUPPORTED_FIELD", "Only checkboxes with saved states are supported.")
        if field_type == Name("/Ch") and (not flags & _CHOICE_COMBO_FLAG or flags & ~_CHOICE_SAFE_FLAGS):
            _refuse("FORM_UNSUPPORTED_FIELD", "Only noneditable, single-select dropdowns are supported.")
        if any(k in widget for k in (Name("/AA"), Name("/A"))):
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted form widgets are not supported.")
        visual, user_rect = _rect(widget, pdf.pages[page_index])
        label = _part(node.get(Name("/TU"))) if node.get(Name("/TU")) is not None else name
        field_id = sha256(f"{digest}:{name}:{key}:{widget_key}:{page_index}".encode()).hexdigest()[:32]
        kind = "text" if field_type == Name("/Tx") else "choice" if field_type == Name("/Ch") else "checkbox"
        found.append({"id": field_id, "label": label, "kind": kind,
                      "rect": visual, "page_index": page_index, "name": name, "field": node,
                      "widget": actual_widget, "user_rect": user_rect, "flags": flags,
                      "ancestor_selected": ancestor_selected, "attributes": attributes})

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


def _simple_ap_frame(instructions, bbox, *, blank: bool) -> tuple[float, float, float, float, float, float]:
    expected = _BLANK_AP_OPS if blank else _FILLED_AP_OPS
    if tuple(str(inst.operator) for inst in instructions) != expected or \
            list(instructions[7].operands) != [Name("/Tx")]:
        _refuse("FORM_UNSUPPORTED_FIELD", "Only a static, single-run saved text appearance is supported.")
    try:
        x0, y0, x1, y1 = (float(v) for v in bbox)
        background = [float(v) for v in instructions[1].operands]
        clip = [float(v) for v in instructions[9].operands]
    except (TypeError, ValueError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has invalid geometry.")
    if len(background) != 4 or len(clip) != 4 or \
            not all(math.isfinite(v) for v in (x0, y0, x1, y1, *background, *clip)) or \
            x0 != 0 or y0 != 0 or x1 < 8 or y1 < 8 or \
            background != [0, 0, x1, y1]:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has unsupported bounds.")
    cx, cy, cw, ch = clip
    if not (0 <= cx < cx + cw <= x1 and 0 <= cy < cy + ch <= y1 and cw > 4 and ch > 4):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text clip is not a visible rectangle.")
    return cx, cy, cx + cw, cy + ch, x1, y1


def _fits_text(text: str, face: str, size: float, tx: float, ty: float,
               frame: tuple[float, float, float, float, float, float]) -> None:
    left, bottom, right, top, _, height = frame
    try:
        ascent, descent = pdfmetrics.getAscentDescent(face, size)
        advance = pdfmetrics.stringWidth(text, face, size)
    except (TypeError, ValueError):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font metrics are not supported.")
    if not all(math.isfinite(v) for v in (size, tx, ty, ascent, descent, advance)) or \
            not 4 <= size <= 72 or size > height - 2 or \
            tx < left + 1 or tx + advance > right - 1 or \
            ty + descent < bottom + 1 or ty + ascent > top - 1:
        _refuse("FORM_INVALID_VALUE", "The complete text cannot be shown inside the saved appearance.")


def _blank_text_ap(item, normal, instructions, resources, bbox, new_value):
    # ReportLab's saved empty-field AP has its border and clipping path but no
    # BT/Tj at all. Admit only that exact simple shape; derive the font and ink
    # from the field's own DA, then independently check the rendered change.
    frame = _simple_ap_frame(instructions, bbox, blank=True)
    da = item["attributes"]["/DA"]
    pattern = r"\s*/([A-Za-z0-9]+)\s+([0-9]+(?:\.[0-9]+)?)\s+Tf\s+" \
              r"([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+rg\s*"
    match = re.fullmatch(pattern, str(da)) if isinstance(da, String) else None
    if match is None:
        _refuse("FORM_UNSUPPORTED_FIELD", "The blank field has unsupported default text styling.")
    font_name, size_text, red, green, blue = match.groups()
    font_resources = resources.get(Name("/Font"))
    font = font_resources.get(Name("/" + font_name)) if isinstance(font_resources, Dictionary) else None
    face, vector = _font_vector(font)
    check = new_value if new_value is not None else ""
    if any(vector[ord(c)] != _fontdata.WinAnsiEncoding[ord(c)] for c in check):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font does not map text to standard visible glyphs.")
    size = float(size_text)
    _fits_text(check, face, size, 4, frame[5] / 2, frame)
    max_len = item["attributes"]["/MaxLen"]
    if max_len is not None and (type(max_len) is not int or len(check) > max_len or max_len < 0):
        _refuse("FORM_INVALID_VALUE", "The text exceeds this field's length limit.")
    if new_value is None:
        return normal, instructions
    color = [float(red), float(green), float(blue)]
    if any(not 0 <= c <= 1 for c in color):
        _refuse("FORM_UNSUPPORTED_FIELD", "The blank field has unsupported text color.")
    replacement = [
        ContentStreamInstruction([], Operator("BT")),
        ContentStreamInstruction([Name("/" + font_name), size], Operator("Tf")),
        ContentStreamInstruction(color, Operator("rg")),
        ContentStreamInstruction([1, 0, 0, 1, 4, frame[5] / 2], Operator("Tm")),
        ContentStreamInstruction([String(new_value.encode("ascii"))], Operator("Tj")),
        ContentStreamInstruction([], Operator("ET")),
    ]
    return normal, instructions[:14] + replacement + instructions[14:]


def _text_ap(item, new_value: str | None = None):
    widget = item["widget"]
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
    if matrix is not None and (not isinstance(matrix, Array) or list(matrix) != [1, 0, 0, 1, 0, 0]):
        _refuse("FORM_UNSUPPORTED_FIELD", "Transformed text appearances are not supported.")
    alignment = item["attributes"]["/Q"]
    if alignment is not None and _flags(alignment) != 0:
        _refuse("FORM_UNSUPPORTED_FIELD", "Only left-aligned text appearances are supported.")
    try:
        instructions = list(pikepdf.parse_content_stream(normal))
    except pikepdf.PdfError:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance cannot be parsed.")
    if any(str(inst.operator) not in _SAFE_AP_OPS for inst in instructions):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance has dynamic content.")
    shows = [i for i, inst in enumerate(instructions) if str(inst.operator) == "Tj"]
    fonts = [inst for inst in instructions if str(inst.operator) == "Tf"]
    matrices = [inst for inst in instructions if str(inst.operator) == "Tm"]
    current = _ascii(item.get("display_value", item["value"]))
    if not shows and current == "":
        return _blank_text_ap(item, normal, instructions, resources, bbox, new_value)
    if len(shows) != 1 or len(fonts) != 1 or len(matrices) != 1 or \
            sum(str(inst.operator) == "BT" for inst in instructions) != 1 or \
            sum(str(inst.operator) == "ET" for inst in instructions) != 1:
        _refuse("FORM_UNSUPPORTED_FIELD", "Only one saved text run per field is supported.")
    frame = _simple_ap_frame(instructions, bbox, blank=False)
    shown = instructions[shows[0]].operands
    if len(shown) != 1 or not isinstance(shown[0], String):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text value is ambiguous.")
    try:
        displayed = bytes(shown[0]).decode("ascii")
    except UnicodeDecodeError:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text value uses unsupported characters.")
    if displayed != current:
        _refuse("FORM_UNSUPPORTED_FIELD", "The field value and saved appearance disagree.")
    font_op = fonts[0].operands
    matrix_op = matrices[0].operands
    if len(font_op) != 2 or not isinstance(font_op[0], Name) or len(matrix_op) != 6:
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text appearance is ambiguous.")
    font_resources = resources.get(Name("/Font"))
    font = font_resources.get(font_op[0]) if isinstance(font_resources, Dictionary) else None
    face, vector = _font_vector(font)
    check = new_value if new_value is not None else current
    if any(vector[ord(c)] != _fontdata.WinAnsiEncoding[ord(c)] for c in check):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved font does not map text to standard visible glyphs.")
    try:
        size = float(font_op[1])
        tm = [float(value) for value in matrix_op]
    except (TypeError, ValueError, OverflowError):
        _refuse("FORM_UNSUPPORTED_FIELD", "The saved text placement is invalid.")
    if tm[:4] != [1, 0, 0, 1]:
        _refuse("FORM_UNSUPPORTED_FIELD", "Transformed or scaled text is not supported.")
    _fits_text(check, face, size, tm[4], tm[5], frame)
    max_len = item["attributes"]["/MaxLen"]
    if max_len is not None and (type(max_len) is not int or len(check) > max_len or max_len < 0):
        _refuse("FORM_INVALID_VALUE", "The text exceeds this field's length limit.")
    if new_value is None:
        return normal, instructions
    instructions[shows[0]] = ContentStreamInstruction([String(new_value.encode("ascii"))], Operator("Tj"))
    return normal, instructions


def _checkbox_ap(item):
    widget = item["widget"]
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
    for mode in ap:
        states = ap[Name(mode)]
        if not isinstance(states, Dictionary) or set(states) != {"/Off", str(on)}:
            _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox has ambiguous saved appearance states.")
        for state in states:
            stream = states[Name(state)]
            if not isinstance(stream, Stream) or any(key in stream for key in
                    (Name("/OC"), Name("/Group"), Name("/SMask"))):
                _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox has unsupported appearance streams.")
    value, appearance = item["field"].get(Name("/V")), widget.get(Name("/AS"))
    if value not in (Name("/Off"), on) or appearance != value:
        _refuse("FORM_UNSUPPORTED_FIELD", "The checkbox value and appearance disagree.")
    return on


def _bounded_radio_stream(stream: Stream, budget: list[int] | None = None) -> bytes:
    """Read only a small raw or single-Flate static radio appearance."""
    try:
        compressed = stream.get(Name("/Length"))
        if type(compressed) is not int or not 0 < compressed <= MAX_AP_BYTES:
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
        if filters is None:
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


def _radio_widget_ap(widget, budget: list[int] | None = None) -> Name:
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
            if matrix is not None and (not isinstance(matrix, Array) or list(matrix) != [1, 0, 0, 1, 0, 0]):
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


def _values(fields: list[dict]) -> None:
    # Called only after the entire document's protected-field preflight. No
    # value from a hidden/password/file/signature widget crosses this boundary.
    choice_count = choice_bytes = 0
    for item in fields:
        if item["kind"] == "text":
            value = item["field"].get(Name("/V"), String(""))
            if not isinstance(value, String):
                _refuse("FORM_UNSUPPORTED_FIELD", "A text field has an unsupported saved value.")
            item["value"] = _ascii(str(value))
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
            item["options"] = [{key: option[key] for key in ("value", "label", "rect")}
                               for option in item["radio_options"]]
        else:
            on = _checkbox_ap(item)
            item["on_state"] = on
            item["value"] = item["field"][Name("/V")] == on


def _public(item: dict) -> dict:
    return {**{key: item[key] for key in ("id", "label", "kind", "value", "rect")},
            **({"options": item["options"]} if item["kind"] in ("choice", "radio") else {})}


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
               min(image.width, math.ceil((x+w) * image.width) + border),
               min(image.height, math.ceil((y+h) * image.height) + border))
        image = image.crop(box)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    if output.tell() > MAX_IMAGE_BYTES:
        _refuse("FORM_RENDER_MISMATCH", "A form preview exceeds the safe image limit.")
    return base64.b64encode(output.getvalue()).decode("ascii")


def form_fields(command: dict) -> dict:
    data, digest = _snapshot(command.get("path"))
    with _open(data) as pdf:
        fields = _fields(pdf, digest)
        _values(fields)
        index = _page(command, len(pdf.pages))
        visible = [_public(item) for item in fields if item["page_index"] == index]
        result = {"source_sha256": digest, "page_count": len(pdf.pages), "page_index": index,
                  "fields": visible, "field_count": len(visible)}
    if command.get("include_page_image") is True:
        result["page_png"] = _png(_render(data, index))
    return result


def _choose(command: dict, fields: list[dict], page_index: int):
    ident = command.get("field_id")
    if not isinstance(ident, str) or len(ident) != 32:
        _refuse("FORM_UNSUPPORTED_FIELD", "Select a current form field id.")
    matches = [item for item in fields if item["id"] == ident and item["page_index"] == page_index]
    if len(matches) != 1:
        _refuse("FORM_UNSUPPORTED_FIELD", "The selected form field changed. List fields again.")
    item = matches[0]
    wanted = command.get("value")
    if item["kind"] == "text":
        wanted = _ascii(wanted)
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
    if wanted == item["value"]:
        _refuse("FORM_INVALID_VALUE", "The form field already has that value.")
    return item, wanted


def _apply_to_pdf(pdf, item: dict, wanted) -> None:
    field, widget = item["field"], item["widget"]
    if item["kind"] == "checkbox":
        state = item["on_state"] if wanted else Name("/Off")
        field[Name("/V")] = state
        widget[Name("/AS")] = state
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
    normal, instructions = _text_ap(item, display)
    revised = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
    for key in (Name("/Type"), Name("/Subtype"), Name("/BBox"), Name("/Matrix"),
                Name("/Resources"), Name("/FormType")):
        if key in normal:
            revised[key] = normal[key]
    appearances = Dictionary(widget[Name("/AP")])
    appearances[Name("/N")] = revised
    widget[Name("/AP")] = appearances
    field[Name("/V")] = String(wanted)
    if item["kind"] == "choice" and item["has_selection_index"]:
        selected = next(index for index, option in enumerate(item["options"]) if option["value"] == wanted)
        field[Name("/I")] = Array([selected])
    if item["kind"] == "choice":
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
    appearances = item["widget"][Name("/AP")]
    if item["kind"] in ("text", "choice"):
        return sha256(appearances[Name("/N")].read_bytes()).digest()
    return tuple(sorted((str(mode), str(key), sha256(stream.read_bytes()).digest())
                        for mode, states in appearances.items() for key, stream in states.items()))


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
    return (max(0, math.floor(x*width) - pad), max(0, math.floor(y*height) - pad),
            min(width, math.ceil((x+w)*width) + pad), min(height, math.ceil((y+h)*height) + pad))


def _overlaps(left, right):
    return left[0] < right[2] and right[0] < left[2] and left[1] < right[3] and right[1] < left[3]


def _verify_visual_changes(before, after, display_size, changes, page_fields, selected_crop, *, batch):
    if before.size != after.size or abs(before.width/before.height - display_size[0]/display_size[1]) > .01:
        _refuse("FORM_RENDER_MISMATCH", "The rendered page geometry changed.")
    difference = ImageChops.difference(before, after)
    # A radio group's bounding box can enclose unrelated fields in the space
    # between buttons. Only the individual widget apertures may change.
    widget_boxes = {}
    for item in page_fields:
        positions = item["options"] if item["kind"] == "radio" else [{"value": None, "rect": item["rect"]}]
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
            if len(targets) != len(changed_values):
                _refuse("FORM_RENDER_MISMATCH", "A saved radio state is missing from its group.")
            target_keys = {(field_id, value) for value in changed_values}
        else:
            targets = [{"rect": row["rect"], "value": None}]
            target_keys = {(field_id, None)}
        for target in targets:
            key = (field_id, target["value"])
            border = _render_box(target["rect"], before.size, pad=3)
            if row["kind"] == "radio":
                # A neighboring widget may sit inside the three-pixel raster
                # allowance while its physical rectangle remains disjoint.
                # Admit that layout only when not one changed pixel falls in
                # the neighbor's aperture, including the shared edge pixel.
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
            if row["kind"] == "radio":
                # Two disjoint PDF rectangles can share a pixel after
                # floor/ceil raster rounding. That pixel alone cannot prove
                # that both the old and new saved states visibly changed.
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


def _edited(command: dict, *, apply: bool, batch: bool = False) -> dict:
    requests = command.get("changes") if batch else [command]
    if (not isinstance(requests, list) or not 1 <= len(requests) <= 24 or
            not all(isinstance(row, dict) for row in requests)):
        _refuse("FORM_INVALID_VALUE", "Choose between one and 24 distinct form fields.")
    source, digest = _snapshot(command.get("path"), _sha(command.get("source_sha256")))
    rows, by_page, proposed = [], {}, {}
    with _open(source) as pdf:
        fields = _fields(pdf, digest)
        _values(fields)
        count = len(pdf.pages)
        pages_before = [_page_signature(page) for page in pdf.pages]
        original = {f["name"]: (_field_shape(f), f["value"], _appearance_digest(f)) for f in fields}
        page_fields = {}
        for field in fields:
            page_fields.setdefault(field["page_index"], []).append({"id": field["id"], "rect": field["rect"],
                "kind": field["kind"], "options": field.get("options", [])})
        display_sizes = {}
        selections = []
        for request in requests:
            index = _page(request, count)
            item, wanted = _choose(request, fields, index)
            if item["name"] in proposed:
                _refuse("FORM_INVALID_VALUE", "Each field can appear only once in the proposed changes.")
            row = {"page_index": index, "field_id": item["id"], "label": item["label"],
                   "kind": item["kind"], "rect": item["rect"], "before": item["value"], "after": wanted}
            rows.append(row)
            by_page.setdefault(index, []).append(row)
            display_sizes[index] = _geometry(pdf.pages[index])[1].display_size
            proposed[item["name"]] = wanted
            selections.append((item, wanted))

        # Preserve the existing one-field token for older callers. The batch token
        # binds the order and every requested field/value, independently of which
        # crop the reviewer has chosen to inspect.
        values = [[row["page_index"], row["field_id"], row["after"]] for row in rows]
        token_input = [digest, "form_batch_v1", values] if batch else [digest, *values[0]]
        preview_id = sha256(json.dumps(token_input, separators=(",", ":")).encode()).hexdigest()
        if apply and command.get("preview_id") != preview_id:
            _refuse("FORM_SOURCE_CHANGED", "The preview changed. Preview these fields again.")
        crop = command.get("preview_field_id", rows[0]["field_id"]) if batch else rows[0]["field_id"]
        if crop not in [row["field_id"] for row in rows]:
            _refuse("FORM_INVALID_VALUE", "Choose a preview from the proposed fields.")
        for item, wanted in selections:
            _apply_to_pdf(pdf, item, wanted)
            if item["kind"] in ("text", "choice"):
                shape, old_value, _ = original[item["name"]]
                original[item["name"]] = (shape, old_value, _appearance_digest(item))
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
        for other in after_fields:
            name = other["name"]
            shape, old_value, expected_appearance = original[name]
            if _field_shape(other) != shape or other["value"] != proposed.get(name, old_value):
                _refuse("FORM_RENDER_MISMATCH", "The saved field value, position or type disagrees.")
            if _appearance_digest(other) != expected_appearance:
                _refuse("FORM_RENDER_MISMATCH", "A saved field appearance changed unexpectedly.")
        if [_page_signature(page) for page in reopened.pages] != pages_before:
            _refuse("FORM_RENDER_MISMATCH", "The saved page count, geometry or printed content changed.")

    result = {"source_sha256": digest, "page_count": count, "preview_id": preview_id}
    if batch:
        result["changes"] = rows
    else:
        result.update({key: rows[0][key] for key in ("page_index", "field_id", "rect", "before", "after")})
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
                                            page_fields[index], crop if include_images else None, batch=batch)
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
