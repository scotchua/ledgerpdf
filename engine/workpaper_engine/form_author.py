"""Author interactive AcroForm fields onto a copy of a static PDF (FORM-03 / FORM-04 / FORM-05).

The source is a bounded immutable snapshot and is never modified. An ordered
plan of fields (single-line text, checkbox, single-select dropdown, grouped
radio buttons, validated date, and blank unsigned signature slots) is added to
a copy of an ordinary static PDF with optional metadata (/TU descriptions,
required / read-only flags, defaults, linked multi-page widgets, configurable
tab order, number/date formatting, and deterministic calculation specs).

All coordinates are normalized [left, top, width, height] on the displayed
CropBox, mapped through ``geometry.visual_to_user`` across all rotations
(0, 90, 180, 270) and positive ``/UserUnit`` values. Blank signature fields
never claim a cryptographic signature (no /V, /ByteRange, or /SigFlags).
"""
from __future__ import annotations

from contextlib import ExitStack
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from hashlib import sha256
from io import BytesIO
import base64
import json
import math
from pathlib import Path
import re
from unicodedata import category

from PIL import Image, ImageChops
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pypdfium2 as pdfium
from reportlab.pdfbase import pdfmetrics

from . import session_store
from .compare_pages import _geometry
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf
from .form_calc import (
    DATE_FORMATS,
    FormCalcError,
    build_allowlisted_actions,
    describe_acrobat_calc_compatibility,
    evaluate_form,
    external_calc_action_fields,
    format_decimal,
    normalize_calc_spec,
    normalize_format_spec,
    parse_and_format_date,
    parse_ledger_calc_metadata,
    parse_numeric,
    serialize_ledger_calc_metadata,
    stored_number_text,
)
from .form_copy import (
    MAX_FIELDS,
    MAX_IMAGE_BYTES,
    MAX_PAGES,
    FormCopyRefusal,
    _appearance_digest,
    _field_shape,
    _fields,
    _flags,
    _page_content,
    _render_box,
    _render_page,
    _values,
    _visual_order,
)
from .geometry import appearance_matrix, visual_to_user
from .pdf_snapshot import read_pdf_snapshot


MAX_AUTHOR_FIELDS = 100
MAX_NAME_CHARS = 120
MAX_WIDGETS_PER_FIELD = 20
MAX_RADIO_OPTIONS = 50
MAX_CHOICE_OPTIONS = 100
KINDS = ("text", "checkbox", "dropdown", "choice", "radio", "date", "signature")
TAB_ORDER_MODES = frozenset({"explicit", "row", "column", "structure"})
_MIN_SIZES = {
    "text": (24, 12),
    "date": (24, 12),
    "dropdown": (24, 12),
    "choice": (24, 12),
    "signature": (40, 14),
    "checkbox": (8, 8),
    "radio": (8, 8),
}
_BACKGROUND = "0.961 0.969 1"
_BORDER = "0.2 0.2 0.2"
_ROW_KEYS = {"kind", "name", "page_number", "rect"}
_OPT_ROW_KEYS = {
    "description",
    "required",
    "read_only",
    "default_value",
    "options",
    "date_format",
    "format",
    "calculation",
    "allow_override",
    "tab_index",
    "widgets",
}
_LEGACY_KEYS = _ROW_KEYS
_NAME = re.compile(r"[\x21-\x2d\x2f-\x7e](?:[\x20-\x2d\x2f-\x7e]*[\x21-\x2d\x2f-\x7e])?")
_RADIO_EXPORT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_ASCENT = 0.75
MAX_SCAN_OBJECTS = 200_000


class FormAuthorRefusal(FormCopyRefusal):
    pass


def _refuse(code: str, detail: str):
    raise FormAuthorRefusal(code, detail)


def _sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        _refuse("FORM_SOURCE_CHANGED", "Reopen the source PDF before authoring form fields.")
    return value.lower()


def _num(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _safe_ascii_text(value: object, *, label: str, max_len: int = 240, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        _refuse("FORM_INVALID_VALUE", f"{label} must be text.")
    if not allow_empty and not value.strip():
        _refuse("FORM_INVALID_VALUE", f"{label} cannot be blank.")
    if len(value) > max_len or any(not 32 <= ord(c) <= 126 or category(c) in {"Cc", "Cf"} for c in value):
        _refuse("FORM_INVALID_VALUE", f"{label} must be printable ASCII within {max_len} characters.")
    return value


def _validate_rect(rect: object) -> list[float]:
    numbers = [_num(v) for v in rect] if isinstance(rect, (list, tuple)) and len(rect) == 4 else None
    if numbers is None or any(v is None for v in numbers):
        _refuse("FORM_INVALID_VALUE", "A field rectangle needs four finite numbers.")
    left, top, width, height = numbers  # type: ignore[misc]
    if left < 0 or top < 0 or width <= 0 or height <= 0 or \
            left + width > 1 + 1e-9 or top + height > 1 + 1e-9:
        _refuse("FORM_INVALID_VALUE", "A field rectangle must lie inside the displayed page.")
    return [left, top, width, height]


def _normalize_options(kind: str, row: dict) -> list[dict]:
    raw_opts = row.get("options")
    if kind in ("dropdown", "choice"):
        if not isinstance(raw_opts, list) or not 1 <= len(raw_opts) <= MAX_CHOICE_OPTIONS:
            _refuse("FORM_INVALID_VALUE", "A dropdown requires 1 to 100 options.")
        out, values, labels = [], set(), set()
        for opt in raw_opts:
            if isinstance(opt, str):
                val = lbl = _safe_ascii_text(opt, label="Dropdown option", max_len=120)
            elif isinstance(opt, dict) and set(opt).issubset({"value", "label"}):
                val = _safe_ascii_text(opt.get("value"), label="Option export value", max_len=120)
                lbl = _safe_ascii_text(opt.get("label", val), label="Option display label", max_len=120)
            else:
                _refuse("FORM_INVALID_VALUE", "Each dropdown option needs value and label.")
                raise AssertionError("unreachable")
            val_clean, lbl_clean = val.strip(), lbl.strip()
            if not val_clean or not lbl_clean or val_clean in values or lbl_clean in labels:
                _refuse("FORM_INVALID_VALUE", "Dropdown options must have distinct non-blank values and labels.")
            values.add(val_clean)
            labels.add(lbl_clean)
            out.append({"value": val_clean, "label": lbl_clean})
        if any(o["value"] == other["label"] and o is not other for o in out for other in out):
            _refuse("FORM_INVALID_VALUE", "A dropdown export value cannot match another option's display label.")
        return out

    if kind == "radio":
        if not isinstance(raw_opts, list) or not 2 <= len(raw_opts) <= MAX_RADIO_OPTIONS:
            _refuse("FORM_INVALID_VALUE", "A radio group requires 2 to 50 options with rectangles.")
        out, values, labels = [], set(), set()
        for opt in raw_opts:
            if not isinstance(opt, dict) or not set(opt).issubset({"value", "label", "rect", "page_number", "tab_index"}):
                _refuse("FORM_INVALID_VALUE", "Each radio option needs value, label and rect.")
            val = _safe_ascii_text(opt.get("value"), label="Radio option value", max_len=120)
            if not _RADIO_EXPORT_RE.fullmatch(val):
                _refuse("FORM_INVALID_VALUE", "Radio export values must use letters, digits, '_', '.' or '-'.")
            lbl = _safe_ascii_text(opt.get("label", val), label="Radio option label", max_len=120).strip()
            if val in values or lbl in labels:
                _refuse("FORM_INVALID_VALUE", "Radio options must have distinct export values and labels.")
            pg = opt.get("page_number", row["page_number"])
            if type(pg) is not int or pg < 1:
                _refuse("FORM_INVALID_VALUE", "Radio option page_number must be a 1-based integer.")
            t_idx = opt.get("tab_index")
            if t_idx is not None and (type(t_idx) is not int or t_idx < 0):
                _refuse("FORM_INVALID_VALUE", "Radio option tab_index must be a non-negative integer.")
            values.add(val)
            labels.add(lbl)
            rect = _validate_rect(opt.get("rect"))
            out.append({
                "value": val,
                "label": lbl,
                "page_number": pg,
                "rect": rect,
                **({"tab_index": t_idx} if t_idx is not None else {}),
            })
        if any(o["value"] == other["label"] and o is not other for o in out for other in out):
            _refuse("FORM_INVALID_VALUE", "A radio export value cannot match another option's display label.")
        return out
    return []


def _plan(command: dict) -> tuple[list[dict], str]:
    rows = command.get("fields")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_AUTHOR_FIELDS:
        _refuse("FORM_INVALID_VALUE", f"Plan between 1 and {MAX_AUTHOR_FIELDS} fields.")
    tab_mode = command.get("tab_order_mode", "explicit")
    if not isinstance(tab_mode, str) or tab_mode not in TAB_ORDER_MODES:
        _refuse("FORM_INVALID_VALUE", "Unsupported tab_order_mode.")

    plan, names = [], set()
    allowed_keys = _ROW_KEYS | _OPT_ROW_KEYS
    for row in rows:
        if not isinstance(row, dict) or not _ROW_KEYS <= set(row) or not set(row) <= allowed_keys:
            _refuse("FORM_INVALID_VALUE", "Each field needs kind, name, page_number and rect without unknown keys.")
        kind, name, page, rect = row["kind"], row["name"], row["page_number"], row["rect"]
        if not isinstance(kind, str) or kind not in KINDS:
            _refuse("FORM_INVALID_VALUE", f"Unsupported field kind '{kind}'.")
        if not isinstance(name, str) or len(name) > MAX_NAME_CHARS or not _NAME.fullmatch(name):
            _refuse("FORM_INVALID_VALUE", "Field names are 1 to 120 printable ASCII characters "
                    "without periods or edge spaces.")
        if name in names:
            _refuse("FORM_NAME_CONFLICT", "Each field name can appear only once in the plan.")
        names.add(name)
        if type(page) is not int or page < 1:
            _refuse("FORM_INVALID_VALUE", "A field page must be a 1-based page number.")
        norm_rect = _validate_rect(rect)

        is_legacy = set(row) == _LEGACY_KEYS and kind in ("text", "checkbox")
        description = row.get("description")
        if description is not None:
            description = _safe_ascii_text(description, label="Field description", max_len=240, allow_empty=True)
        required = row.get("required", False)
        if type(required) is not bool:
            _refuse("FORM_INVALID_VALUE", "required must be a boolean.")
        read_only = row.get("read_only", False)
        if type(read_only) is not bool:
            _refuse("FORM_INVALID_VALUE", "read_only must be a boolean.")
        allow_override = row.get("allow_override", True)
        if type(allow_override) is not bool:
            _refuse("FORM_INVALID_VALUE", "allow_override must be a boolean.")
        tab_index = row.get("tab_index")
        if tab_index is not None and (type(tab_index) is not int or tab_index < 0):
            _refuse("FORM_INVALID_VALUE", "tab_index must be a non-negative integer.")

        date_format = row.get("date_format")
        if date_format is not None and (not isinstance(date_format, str) or date_format not in DATE_FORMATS):
            _refuse("FORM_INVALID_VALUE", f"Unsupported date_format '{date_format}'.")
        if kind == "date" and date_format is None:
            date_format = "YYYY-MM-DD"

        try:
            fmt = normalize_format_spec(row.get("format"), kind=kind, date_format=date_format)
            calc = normalize_calc_spec(row.get("calculation"))
        except FormCalcError as exc:
            _refuse(exc.code, exc.detail)
            raise AssertionError("unreachable")

        if calc is not None and kind not in ("text",):
            _refuse("FORM_INVALID_VALUE", "Only text fields may carry calculation formulas.")
        if kind == "signature" and (row.get("default_value") is not None or calc is not None or fmt["kind"] != "none"):
            _refuse("FORM_INVALID_VALUE", "Blank signature fields cannot hold default values, formats or formulas.")

        options = _normalize_options(kind, row)

        default_val = row.get("default_value")
        if default_val is not None:
            if kind == "checkbox":
                if type(default_val) is not bool:
                    _refuse("FORM_INVALID_VALUE", "Checkbox default_value must be boolean.")
            elif kind in ("dropdown", "choice", "radio"):
                if not isinstance(default_val, str) or (default_val != "" and default_val not in {o["value"] for o in options}):
                    _refuse("FORM_INVALID_VALUE", "Selection default_value must match one option export value.")
            elif kind == "date" or fmt["kind"] == "date":
                try:
                    default_val = parse_and_format_date(default_val, fmt.get("date_format", "YYYY-MM-DD"), field=name)
                except FormCalcError as exc:
                    _refuse(exc.code, exc.detail)
            else:
                default_val = _safe_ascii_text(default_val, label="Default value", max_len=256, allow_empty=True)
                if fmt["kind"] in ("number", "currency", "percent") and default_val != "":
                    try:
                        dec = parse_numeric(default_val, field=name, currency_symbol=fmt.get("currency_symbol", "$"))
                        default_val = format_decimal(dec, fmt, field=name)
                    except FormCalcError as exc:
                        _refuse(exc.code, exc.detail)

        widgets_raw = row.get("widgets")
        widgets: list[dict] = []
        if widgets_raw is not None:
            if kind == "radio":
                _refuse("FORM_INVALID_VALUE", "Radio options define their own per-option widget rects/pages.")
            if not isinstance(widgets_raw, list) or not 1 <= len(widgets_raw) <= MAX_WIDGETS_PER_FIELD:
                _refuse("FORM_INVALID_VALUE", f"A field can span between 1 and {MAX_WIDGETS_PER_FIELD} widgets.")
            for w in widgets_raw:
                if not isinstance(w, dict) or not {"page_number", "rect"} <= set(w) or not set(w) <= {"page_number", "rect", "tab_index"}:
                    _refuse("FORM_INVALID_VALUE", "Each linked widget requires page_number and rect.")
                w_page = w["page_number"]
                if type(w_page) is not int or w_page < 1:
                    _refuse("FORM_INVALID_VALUE", "Linked widget page_number must be a 1-based integer.")
                w_tab = w.get("tab_index", tab_index)
                if w_tab is not None and (type(w_tab) is not int or w_tab < 0):
                    _refuse("FORM_INVALID_VALUE", "Linked widget tab_index must be a non-negative integer.")
                widgets.append({
                    "page_number": w_page,
                    "rect": _validate_rect(w["rect"]),
                    **({"tab_index": w_tab} if w_tab is not None else {}),
                })
        elif kind != "radio":
            widgets.append({
                "page_number": page,
                "rect": norm_rect,
                **({"tab_index": tab_index} if tab_index is not None else {}),
            })

        entry = {
            "kind": kind,
            "name": name,
            "page_number": page,
            "rect": norm_rect,
            "legacy": is_legacy,
            "description": description,
            "required": required,
            "read_only": read_only or (kind == "signature"),
            "explicit_read_only": read_only,
            "default_value": default_val,
            "options": options,
            "date_format": date_format,
            "format": fmt,
            "calculation": calc,
            "allow_override": allow_override,
            "tab_index": tab_index,
            "widgets": widgets,
            "multi_widget": widgets_raw is not None,
        }
        plan.append(entry)
    return plan, tab_mode


def _preview_page(command: dict) -> int:
    value = command.get("preview_page_number")
    if type(value) is not int or value < 1:
        _refuse("FORM_INVALID_VALUE", "Choose a 1-based preview page number.")
    return value


def _canonical_plan_token_rows(plan: list[dict]) -> list:
    out = []
    for row in plan:
        if row["legacy"]:
            out.append([row["kind"], row["name"], row["page_number"], row["rect"]])
        else:
            out.append({
                "kind": row["kind"],
                "name": row["name"],
                "page_number": row["page_number"],
                "rect": row["rect"],
                "description": row["description"],
                "required": row["required"],
                "read_only": row["explicit_read_only"],
                "default_value": row["default_value"],
                "options": row["options"],
                "date_format": row["date_format"],
                "format": row["format"],
                "calculation": row["calculation"],
                "allow_override": row["allow_override"],
                "tab_index": row["tab_index"],
                "widgets": row["widgets"] if row["multi_widget"] else None,
            })
    return out


def _token(digest: str, plan: list[dict], tab_mode: str = "explicit") -> str:
    if all(row["legacy"] for row in plan) and tab_mode == "explicit":
        payload: object = ["form_author_v1", digest, _canonical_plan_token_rows(plan)]
    else:
        payload = ["form_author_v2", digest, tab_mode, _canonical_plan_token_rows(plan)]
    return sha256(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _snapshot(path: object, expected: str | None = None) -> tuple[bytes, str]:
    try:
        data, digest = read_pdf_snapshot(path, operation="Form authoring")
    except (OSError, ValueError, TypeError):
        _refuse("FORM_UNSAFE_DOCUMENT", "Choose a regular, readable PDF source.")
    if expected is not None and digest != expected:
        _refuse("FORM_SOURCE_CHANGED", "The PDF changed. Preview the fields again.")
    return data, digest


def _open(data: bytes):
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except (pikepdf.PasswordError, pikepdf.PdfError):
        _refuse("FORM_UNSAFE_DOCUMENT", "Encrypted or unreadable PDFs cannot receive form fields.")
    if pdf.is_encrypted:
        pdf.close()
        _refuse("FORM_UNSAFE_DOCUMENT", "Encrypted PDFs cannot receive form fields.")
    return pdf


def _scan(pdf):
    """Refuse anything but an ordinary static document; return its AcroForm, if any."""
    if not 0 < len(pdf.pages) <= MAX_PAGES:
        _refuse("FORM_UNSAFE_DOCUMENT", "This PDF exceeds the supported page limit.")
    root = pdf.Root
    if Name("/OCProperties") in root:
        _refuse("FORM_UNSAFE_DOCUMENT", "Optional-content PDFs are not supported.")
    if any(key in root for key in (Name("/Perms"), Name("/OpenAction"), Name("/AA"))):
        _refuse("FORM_UNSAFE_DOCUMENT", "Signed or scripted PDFs are not supported.")
    names = root.get(Name("/Names"))
    if isinstance(names, Dictionary) and Name("/JavaScript") in names:
        _refuse("FORM_UNSAFE_DOCUMENT", "Scripted PDFs are not supported.")
    acro = root.get(Name("/AcroForm"))
    if acro is not None:
        if not isinstance(acro, Dictionary) or not isinstance(acro.get(Name("/Fields")), Array):
            _refuse("FORM_UNSUPPORTED_FIELD", "The existing AcroForm is not an ordinary field tree.")
        if any(key in acro for key in (Name("/XFA"), Name("/CO"), Name("/AA"))) or \
                bool(acro.get(Name("/NeedAppearances"), False)) or _flags(acro.get(Name("/SigFlags"), 0)):
            _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or dynamic forms are not supported.")
    for page in pdf.pages:
        if Name("/AA") in page.obj:
            _refuse("FORM_UNSAFE_DOCUMENT", "Scripted PDFs are not supported.")
    scanned = 0
    for obj in pdf.objects:
        scanned += 1
        if scanned > MAX_SCAN_OBJECTS:
            _refuse("FORM_UNSAFE_DOCUMENT", "This PDF is too large to check safely.")
        if isinstance(obj, (Dictionary, Stream)) and (
                Name("/ByteRange") in obj or obj.get(Name("/Type")) == Name("/Sig") or
                Name("/JS") in obj or Name("/JavaScript") in obj or Name("/OC") in obj):
            _refuse("FORM_UNSAFE_DOCUMENT", "Signed, scripted or optional-content PDFs are not supported.")
    try:
        saved = session_store.read_session(pdf)
    except Exception:
        _refuse("FORM_UNSAFE_DOCUMENT", "Private review binders cannot receive form fields.")
    if saved.get("found"):
        _refuse("FORM_UNSAFE_DOCUMENT", "Private review binders cannot receive form fields.")
    return acro


def _existing(pdf, digest: str, acro) -> list[dict]:
    seen = set()
    for page in pdf.pages:
        annots = page.obj.get(Name("/Annots"))
        if annots is None:
            continue
        if not isinstance(annots, Array) or len(annots) > MAX_FIELDS:
            _refuse("FORM_UNSUPPORTED_PAGE", "A page has malformed or excessive annotations.")
        key = tuple(annots.objgen)
        if key[0] > 0:
            if key in seen:
                _refuse("FORM_UNSUPPORTED_PAGE", "Pages share one annotation array.")
            seen.add(key)
    if acro is None:
        for page in pdf.pages:
            for annot in page.obj.get(Name("/Annots"), Array()):
                if isinstance(annot, Dictionary) and annot.get(Name("/Subtype")) == Name("/Widget"):
                    _refuse("FORM_UNSUPPORTED_FIELD", "The PDF has widgets that belong to no form.")
        return []
    fields = _fields(pdf, digest)
    _values(fields)
    return fields


def _hit(a: list[float], b: list[float]) -> bool:
    eps = 1e-6
    return (a[0] < b[0] + b[2] - eps and b[0] < a[0] + a[2] - eps and
            a[1] < b[1] + b[3] - eps and b[1] < a[1] + a[3] - eps)


def _page_info(page):
    try:
        raw_rot = page.obj.get(Name("/Rotate"), 0)
        if isinstance(raw_rot, pikepdf.Object):
            raw_rot = int(raw_rot)
        if raw_rot % 360 not in (0, 90, 180, 270):
            _refuse("FORM_UNSUPPORTED_PAGE", "A target page has an unsupported rotation angle.")
        (_, _, rotate, unit), geom = _geometry(page)
    except FormAuthorRefusal:
        raise
    except (ValueError, TypeError, OverflowError, KeyError, AttributeError, pikepdf.PdfError):
        _refuse("FORM_UNSUPPORTED_PAGE", "A target page has unsupported geometry.")
    if not math.isfinite(unit) or unit <= 0 or unit > 10.0:
        _refuse("FORM_UNSUPPORTED_PAGE", "Pages with unsupported /UserUnit (must be > 0 and <= 10) are not supported.")
    return geom, rotate, unit


def _widget_box_user(geom, rotate: int, unit: float, rect: list[float], min_vis: tuple[int, int], *, legacy: bool = False):
    quantum = Decimal("0.0001")
    left, top, width, height = rect
    first = visual_to_user(geom, left, top)
    second = visual_to_user(geom, min(left + width, 1.0), min(top + height, 1.0))
    x0, x1 = (Decimal(str(v)) for v in sorted((first[0], second[0])))
    y0, y1 = (Decimal(str(v)) for v in sorted((first[1], second[1])))
    user = (
        x0.quantize(quantum, ROUND_CEILING),
        y0.quantize(quantum, ROUND_CEILING),
        x1.quantize(quantum, ROUND_FLOOR),
        y1.quantize(quantum, ROUND_FLOOR),
    )
    uw, uh = float(user[2] - user[0]), float(user[3] - user[1])
    vw_user, vh_user = (uh, uw) if rotate in (90, 270) else (uw, uh)
    slack = max(1e-4, 2.5e-4 * unit) if legacy else 0.05
    if vw_user * unit < min_vis[0] - slack or vh_user * unit < min_vis[1] - slack:
        _refuse("FORM_INVALID_VALUE", "A field rectangle is too small to use.")
    return user


def _rows(pdf, plan: list[dict], existing: list[dict]) -> list[dict]:
    count = len(pdf.pages)
    if len(existing) + len(plan) > MAX_FIELDS:
        _refuse("FORM_INVALID_VALUE", "The form would exceed the supported field limit.")
    tops = {item["name"].split(".")[0] for item in existing}
    occupied: dict[int, list[list[float]]] = {}
    for item in existing:
        if item["kind"] == "radio":
            for opt in item["options"]:
                p_idx = opt.get("page_index", item["page_index"])
                occupied.setdefault(p_idx, []).append(opt["rect"])
        elif item.get("widgets"):
            for w in item["widgets"]:
                occupied.setdefault(w["page_index"], []).append(w["rect"])
        else:
            occupied.setdefault(item["page_index"], []).append(item["rect"])
    infos: dict[int, tuple] = {}
    added: dict[int, int] = {}
    rows = []

    def get_info(pg_num: int) -> tuple[int, object, int, float]:
        if pg_num > count:
            _refuse("FORM_INVALID_VALUE", "A field page is past the end of the PDF.")
        idx = pg_num - 1
        if idx not in infos:
            infos[idx] = _page_info(pdf.pages[idx])
        geom, rot, unit = infos[idx]
        return idx, geom, rot, unit

    for item in plan:
        if item["name"] in tops:
            _refuse("FORM_NAME_CONFLICT", "A field name is already used by the PDF's form.")
        index, geom, rotate, unit = get_info(item["page_number"])
        minimum = _MIN_SIZES[item["kind"]]

        if item["kind"] == "radio":
            option_specs = []
            for opt in item["options"]:
                o_idx, o_geom, o_rot, o_unit = get_info(opt["page_number"])
                added[o_idx] = added.get(o_idx, 0) + 1
                if len(pdf.pages[o_idx].obj.get(Name("/Annots"), [])) + added[o_idx] > MAX_FIELDS:
                    _refuse("FORM_INVALID_VALUE", "A page would exceed the supported annotation limit.")
                u_rect = _widget_box_user(o_geom, o_rot, o_unit, opt["rect"], minimum)
                if any(_hit(opt["rect"], other) for other in occupied.get(o_idx, [])):
                    _refuse("FORM_INVALID_VALUE", "Radio option rectangles cannot overlap other fields.")
                occupied.setdefault(o_idx, []).append(opt["rect"])
                option_specs.append({
                    **opt,
                    "page_index": o_idx,
                    "user": u_rect,
                    "rotate": o_rot,
                    "unit": o_unit,
                    "display": o_geom.display_size,
                })
            rows.append({
                **item,
                "page_index": option_specs[0]["page_index"],
                "user": option_specs[0]["user"],
                "rotate": option_specs[0]["rotate"],
                "unit": option_specs[0]["unit"],
                "display": option_specs[0]["display"],
                "option_specs": option_specs,
                "widget_specs": [],
            })
        else:
            widget_specs = []
            for w in item["widgets"]:
                w_idx, w_geom, w_rot, w_unit = get_info(w["page_number"])
                added[w_idx] = added.get(w_idx, 0) + 1
                if len(pdf.pages[w_idx].obj.get(Name("/Annots"), [])) + added[w_idx] > MAX_FIELDS:
                    _refuse("FORM_INVALID_VALUE", "A page would exceed the supported annotation limit.")
                u_rect = _widget_box_user(w_geom, w_rot, w_unit, w["rect"], minimum, legacy=item["legacy"])
                if any(_hit(w["rect"], other) for other in occupied.get(w_idx, [])):
                    _refuse("FORM_INVALID_VALUE", "Field rectangles cannot overlap other fields.")
                occupied.setdefault(w_idx, []).append(w["rect"])
                widget_specs.append({
                    **w,
                    "page_index": w_idx,
                    "user": u_rect,
                    "rotate": w_rot,
                    "unit": w_unit,
                    "display": w_geom.display_size,
                })
            rows.append({
                **item,
                "page_index": widget_specs[0]["page_index"],
                "user": widget_specs[0]["user"],
                "rotate": widget_specs[0]["rotate"],
                "unit": widget_specs[0]["unit"],
                "display": widget_specs[0]["display"],
                "widget_specs": widget_specs,
                "option_specs": [],
            })

    calc_inputs = [{"name": f["name"], "kind": f["kind"], "value": f.get("value", "")} for f in existing]
    for row in rows:
        init_val = row.get("default_value")
        calc_inputs.append({
            "name": row["name"],
            "kind": row["kind"],
            "value": "" if init_val is None else init_val,
            "format": row["format"],
            "date_format": row["date_format"],
            "calculation": row["calculation"],
            "allow_override": row["allow_override"],
        })
    try:
        calc_eval = evaluate_form(calc_inputs)
    except FormCalcError as exc:
        _refuse(exc.code, exc.detail)
        raise AssertionError("unreachable")
    calc_by_name = {f["name"]: f for f in calc_eval["fields"]}
    for row in rows:
        if row["kind"] in ("text", "date") and (row["calculation"] is not None or row["format"]["kind"] != "none"):
            row["initial_value"] = str(calc_by_name[row["name"]]["value"])
        elif row["kind"] in ("dropdown", "choice"):
            dv = row.get("default_value") or ""
            row["initial_value"] = dv
            row["initial_display"] = next((o["label"] for o in row["options"] if o["value"] == dv), "")
        elif row["kind"] == "checkbox":
            row["initial_value"] = bool(row.get("default_value", False))
        elif row["kind"] == "radio":
            row["initial_value"] = row.get("default_value") or ""
        else:
            row["initial_value"] = "" if row.get("default_value") is None else str(row["default_value"])
    return rows


def _fmt(value: Decimal | float) -> str:
    return format(value, "f") if isinstance(value, Decimal) else f"{value:.3f}".rstrip("0").rstrip(".")


def _box(w: Decimal, h: Decimal, unit: float = 1.0) -> str:
    if unit == 1.0:
        return (f"{_BACKGROUND} rg\n0 0 {_fmt(w)} {_fmt(h)} re\nf\n{_BORDER} RG\n1 w\n"
                f"0.5 0.5 {_fmt(w - 1)} {_fmt(h - 1)} re\n")
    sw = max(0.05, round(1.0 / unit, 4))
    inset = Decimal(str(round(0.5 / unit, 4)))
    bw = max(Decimal("0.01"), w - inset * 2)
    bh = max(Decimal("0.01"), h - inset * 2)
    return (f"{_BACKGROUND} rg\n0 0 {_fmt(w)} {_fmt(h)} re\nf\n{_BORDER} RG\n{_fmt(sw)} w\n"
            f"{_fmt(inset)} {_fmt(inset)} {_fmt(bw)} {_fmt(bh)} re\n")


def _fit_font_size(text: str, vw: float, vh: float, unit: float) -> float:
    base = max(4.0 / unit, min(12.0 / unit, (vh / 2.0 - 2.05 / unit) / _ASCENT))
    if not text:
        return math.floor(base * 100.0) / 100.0
    avail_w = max(4.0 / unit, vw - 6.0 / unit)
    size = base
    while size > 4.0 / unit and pdfmetrics.stringWidth(text, "Helvetica", size) > avail_w:
        size = max(4.0 / unit, size - 0.5 / unit)
    return math.floor(size * 100.0) / 100.0


def _escape_pdf_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text_content(w: Decimal, h: Decimal, text: str = "", unit: float = 1.0) -> tuple[bytes, float]:
    vw, vh = float(w), float(h)
    size = _fit_font_size(text, vw, vh, unit)
    if unit == 1.0 and not text:
        body = (_box(w, h, 1.0) + "s\n/Tx BMC\nq\n" + f"1 1 {_fmt(w - 2)} {_fmt(h - 2)} re\nW\nn\n"
                "0 g\n0 G\nQ\nEMC\n")
        return body.encode("ascii"), size
    pad_d = Decimal("1") if unit == 1.0 else Decimal(str(round(1.0 / unit, 4)))
    tx = 4.0 if unit == 1.0 else min(4.0, round(4.0 / unit, 4))
    ty = vh / 2.0 - size * 0.32 if text else vh / 2.0
    clip_w = w - 2 if unit == 1.0 else max(Decimal("0.01"), w - pad_d * 2)
    clip_h = h - 2 if unit == 1.0 else max(Decimal("0.01"), h - pad_d * 2)
    pad_str = "1" if unit == 1.0 else _fmt(pad_d)
    if text:
        body = (
            _box(w, h, unit) + "s\n/Tx BMC\nq\n"
            + f"{pad_str} {pad_str} {_fmt(clip_w)} {_fmt(clip_h)} re\nW\nn\n0 g\n0 G\n"
            + f"BT\n/Helv {_fmt(size)} Tf\n0 0 0 rg\n1 0 0 1 {_fmt(tx)} {_fmt(ty)} Tm\n"
            + f"({_escape_pdf_str(text)}) Tj\nET\nQ\nEMC\n"
        )
    else:
        body = (
            _box(w, h, unit) + "s\n/Tx BMC\nq\n"
            + f"{pad_str} {pad_str} {_fmt(clip_w)} {_fmt(clip_h)} re\nW\nn\n"
            + "0 g\n0 G\nQ\nEMC\n"
        )
    return body.encode("ascii"), size


def _checkbox_content(w: Decimal, h: Decimal, checked: bool, unit: float = 1.0) -> bytes:
    text = _box(w, h, unit) + "S\n"
    if checked:
        vw, vh = float(w), float(h)
        points = ((0.22 * vw, 0.52 * vh), (0.42 * vw, 0.28 * vh), (0.80 * vw, 0.76 * vh))
        width = max(1.0 / unit if unit > 1.0 else 0.5, min(vw, vh) * 0.14)
        text += (f"q\n0 G\n{_fmt(width)} w\n1 J\n1 j\n{_fmt(points[0][0])} {_fmt(points[0][1])} m\n"
                 f"{_fmt(points[1][0])} {_fmt(points[1][1])} l\n"
                 f"{_fmt(points[2][0])} {_fmt(points[2][1])} l\nS\nQ\n")
    return text.encode("ascii")


def _circle_points(cx: float, cy: float, r: float) -> str:
    k = 0.5522847498 * r
    return (
        f"{_fmt(cx + r)} {_fmt(cy)} m\n"
        f"{_fmt(cx + r)} {_fmt(cy + k)} {_fmt(cx + k)} {_fmt(cy + r)} {_fmt(cx)} {_fmt(cy + r)} c\n"
        f"{_fmt(cx - k)} {_fmt(cy + r)} {_fmt(cx - r)} {_fmt(cy + k)} {_fmt(cx - r)} {_fmt(cy)} c\n"
        f"{_fmt(cx - r)} {_fmt(cy - k)} {_fmt(cx - k)} {_fmt(cy - r)} {_fmt(cx)} {_fmt(cy - r)} c\n"
        f"{_fmt(cx + k)} {_fmt(cy - r)} {_fmt(cx + r)} {_fmt(cy - k)} {_fmt(cx + r)} {_fmt(cy)} c\n"
    )


def _radio_content(w: Decimal, h: Decimal, selected: bool, unit: float = 1.0) -> bytes:
    vw, vh = float(w), float(h)
    cx, cy = vw / 2.0, vh / 2.0
    r = max(2.0 / unit, min(vw, vh) * 0.42)
    stroke_w = max(0.5 / unit, min(vw, vh) * 0.09)
    cmd = f"q\n{_BACKGROUND} rg\n0 0 {_fmt(w)} {_fmt(h)} re\nf\n"
    cmd += f"1 g\n0.2 0.2 0.2 RG\n{_fmt(stroke_w)} w\n" + _circle_points(cx, cy, r) + "B\n"
    if selected:
        cmd += "0.1 0.1 0.1 rg\n" + _circle_points(cx, cy, r * 0.48) + "f\n"
    cmd += "Q\n"
    return cmd.encode("ascii")


def _signature_content(w: Decimal, h: Decimal, unit: float = 1.0) -> bytes:
    vw, vh = float(w), float(h)
    size = _fit_font_size("Signature (unsigned)", vw, vh, unit)
    sw = max(0.05, round(1.0 / unit, 4))
    inset = Decimal("0.5") if unit == 1.0 else Decimal(str(round(0.5 / unit, 4)))
    pad = Decimal("1") if unit == 1.0 else Decimal(str(round(1.0 / unit, 4)))
    bw = max(Decimal("0.01"), w - inset * 2)
    bh = max(Decimal("0.01"), h - inset * 2)
    cw = max(Decimal("0.01"), w - pad * 2)
    ch = max(Decimal("0.01"), h - pad * 2)
    tx = min(4.0, round(4.0 / unit, 4)) if unit > 1.0 else 4.0
    ty = max(2.0 / unit, vh / 2.0 - size * 0.3)
    cmd = (
        f"0.98 0.97 0.94 rg\n0 0 {_fmt(w)} {_fmt(h)} re\nf\n"
        f"0.4 0.4 0.4 RG\n{_fmt(sw)} w\n[3 2] 0 d\n{_fmt(inset)} {_fmt(inset)} {_fmt(bw)} {_fmt(bh)} re\ns\n"
        f"q\n{_fmt(pad)} {_fmt(pad)} {_fmt(cw)} {_fmt(ch)} re\nW\nn\n"
        f"BT\n/Helv {_fmt(size)} Tf\n0.35 0.35 0.35 rg\n1 0 0 1 {_fmt(tx)} {_fmt(ty)} Tm\n"
        "(Signature \\(unsigned\\)) Tj\nET\nQ\n"
    )
    return cmd.encode("ascii")


def _form(pdf, content: bytes, w: Decimal, h: Decimal, resources, matrix=None):
    stream = pdf.make_stream(content)
    stream[Name("/Type")] = Name("/XObject")
    stream[Name("/Subtype")] = Name("/Form")
    stream[Name("/BBox")] = Array([0, 0, w, h])
    stream[Name("/Resources")] = resources
    if matrix is not None:
        stream[Name("/Matrix")] = Array(matrix)
    return stream


def _ensure_font_resources(acro, font) -> None:
    resources = acro.get(Name("/DR"))
    if resources is None:
        acro[Name("/DR")] = Dictionary({"/Font": Dictionary({"/Helv": font})})
        return
    if not isinstance(resources, Dictionary):
        _refuse("FORM_UNSUPPORTED_FIELD", "The existing form has unsupported default resources.")
    fonts = resources.get(Name("/Font"))
    if fonts is None:
        resources[Name("/Font")] = Dictionary({"/Helv": font})
    elif not isinstance(fonts, Dictionary):
        _refuse("FORM_UNSUPPORTED_FIELD", "The existing form has unsupported default fonts.")
    elif Name("/Helv") not in fonts:
        fonts[Name("/Helv")] = font


def _order_page_annots(pdf, page_index: int, new_entries: list[dict], tab_mode: str, *, author_set_order: bool = False) -> list[str]:
    page_obj = pdf.pages[page_index].obj
    existing_annots = list(page_obj.get(Name("/Annots"), Array()))
    if tab_mode in ("row", "column"):
        preferences = pdf.Root.get(Name("/ViewerPreferences"))
        right_to_left = isinstance(preferences, Dictionary) and \
            preferences.get(Name("/Direction")) == Name("/R2L")
        order = _visual_order([(i, e["rect"]) for i, e in enumerate(new_entries)], tab_mode, right_to_left)
        ordered_entries = [new_entries[i] for i in order]
    else:
        ordered_entries = sorted(
            new_entries,
            key=lambda e: (e["tab_index"] if e["tab_index"] is not None else 10**9, e["seq"]))
    page_obj[Name("/Annots")] = Array([*existing_annots, *(e["widget"] for e in ordered_entries)])
    _set_page_tabs(pdf, page_obj, tab_mode, author_set_order)
    return [e["name"] for e in ordered_entries]


def _set_page_tabs(pdf, page_obj, tab_mode: str, author_set_order: bool) -> None:
    """Say in /Tabs how a reader should step through the page.

    PDF 1.7 offers only /R, /C and /S, none of which means "annotation order". The
    author's order is the /Annots order, so in those files /Tabs is left out, and
    readers step through the annotations as listed. PDF 2.0 adds /W (widgets in
    annotation order, then other annotations), which says so outright. It is
    written only into PDF 2.0 files, because it is not valid in earlier ones.
    A page's /S is never replaced, so tagged pages stay tagged.
    """
    current = page_obj.get(Name("/Tabs"))
    if current == Name("/S"):
        return
    if tab_mode == "row":
        page_obj[Name("/Tabs")] = Name("/R")
    elif tab_mode == "column":
        page_obj[Name("/Tabs")] = Name("/C")
    elif tab_mode == "structure" and Name("/StructTreeRoot") in pdf.Root:
        page_obj[Name("/Tabs")] = Name("/S")
    elif _is_pdf_2(pdf):
        if current is None or (author_set_order and current in (Name("/R"), Name("/C"))):
            page_obj[Name("/Tabs")] = Name("/W")
    elif author_set_order and current in (Name("/R"), Name("/C")):
        del page_obj[Name("/Tabs")]


def _is_pdf_2(pdf) -> bool:
    """The catalog can state a later version than the first line of the file."""
    return any(str(version).lstrip("/").startswith("2.")
               for version in (pdf.pdf_version, pdf.Root.get(Name("/Version"), "")))


def _build(pdf, acro, rows: list[dict], tab_mode: str = "explicit", *, explicit_tab_mode_requested: bool = False) -> dict[int, list[str]]:
    font = pdf.make_indirect(Dictionary({
        "/Type": Name("/Font"), "/Subtype": Name("/Type1"),
        "/BaseFont": Name("/Helvetica"), "/Encoding": Name("/WinAnsiEncoding")}))
    need_font = any(row["kind"] in ("text", "date", "dropdown", "choice", "signature") for row in rows)
    if acro is None:
        acro = pdf.make_indirect(Dictionary({"/Fields": Array([])}))
        pdf.Root[Name("/AcroForm")] = acro
        if need_font:
            acro[Name("/DA")] = String("/Helv 0 Tf 0 g")
    if need_font:
        _ensure_font_resources(acro, font)

    def colors() -> dict:
        return {"/BC": Array([0.2, 0.2, 0.2]), "/BG": Array([0.961, 0.969, 1])}

    has_advanced = any(
        not row["legacy"] or row["rotate"] != 0 or row["unit"] != 1
        for row in rows
    ) or tab_mode != "explicit"

    # AF-calc-12 / AF-calc-13: one shared predicate decides which calculated fields may carry
    # /AA /C. It takes the full transitive closure over normalized dependencies, so every calc
    # upstream of (or fed by) a LedgerPDF-only calculation is suppressed at any depth, and it
    # refuses binary-unsafe arithmetic (products, finer input grids, oversized saved values).
    # References to fields outside this plan are treated as unsupported (fail closed).
    external_calc_ok = external_calc_action_fields([
        {
            "name": r["name"],
            "kind": r["kind"],
            "format": r["format"],
            "date_format": r["date_format"],
            "calculation": r["calculation"],
            "allow_override": r["allow_override"],
            "overridden": False,
            "value": r.get("initial_value", "") if isinstance(r.get("initial_value", ""), str) else "",
        }
        for r in rows
    ])

    page_widgets: dict[int, list[dict]] = {}
    seq_counter = 0
    created_field_objs: dict[str, object] = {}

    for row in rows:
        ff_extra = (1 if row["explicit_read_only"] else 0) | (2 if row["required"] else 0)
        calc_actions = build_allowlisted_actions(
            kind=row["kind"],
            fmt=row["format"],
            calculation=row["calculation"],
            allow_override=row["allow_override"],
            overridden=False,
            has_ledger_only_dependents=row["name"] not in external_calc_ok,
        ) if not row["legacy"] else {}
        aa_dict = None
        if calc_actions:
            aa_dict = Dictionary()
            for ak, js_src in calc_actions.items():
                aa_dict[Name(f"/{ak}")] = Dictionary({"/S": Name("/JavaScript"), "/JS": String(js_src)})

        if row["kind"] == "radio":
            dv = row.get("default_value")
            parent_dict = Dictionary({
                "/FT": Name("/Btn"),
                "/Ff": (1 << 15) | (1 << 14) | ff_extra,
                "/T": String(row["name"]),
                "/V": Name("/" + dv) if dv else Name("/Off"),
                "/Kids": Array([]),
            })
            if dv:
                parent_dict[Name("/DV")] = Name("/" + dv)
            if row["description"]:
                parent_dict[Name("/TU")] = String(row["description"])
            parent = pdf.make_indirect(parent_dict)
            kids = []
            for opt in row["option_specs"]:
                x0, y0, x1, y1 = opt["user"]
                rot = opt["rotate"]
                uw, uh = x1 - x0, y1 - y0
                vw, vh = (uh, uw) if rot in (90, 270) else (uw, uh)
                mat = appearance_matrix(rot)
                on_name = Name("/" + opt["value"])
                states = {
                    "/Off": _form(pdf, _radio_content(vw, vh, False, opt["unit"]), vw, vh, Dictionary({}), mat),
                    str(on_name): _form(pdf, _radio_content(vw, vh, True, opt["unit"]), vw, vh, Dictionary({}), mat),
                }
                mark = colors()
                if rot:
                    mark["/R"] = rot
                is_sel = dv == opt["value"]
                kid = pdf.make_indirect(Dictionary({
                    "/Type": Name("/Annot"),
                    "/Subtype": Name("/Widget"),
                    "/Parent": parent,
                    "/TU": String(opt["label"]),
                    "/Rect": Array([x0, y0, x1, y1]),
                    "/F": 4,
                    "/BS": Dictionary({"/W": 1, "/S": Name("/S")}),
                    "/AS": on_name if is_sel else Name("/Off"),
                    "/MK": Dictionary(mark),
                    "/AP": Dictionary({"/N": Dictionary(states)}),
                    "/P": pdf.pages[opt["page_index"]].obj,
                }))
                kids.append(kid)
                page_widgets.setdefault(opt["page_index"], []).append({
                    "widget": kid,
                    "rect": opt["rect"],
                    "tab_index": opt.get("tab_index", row.get("tab_index")),
                    "seq": seq_counter,
                    "name": row["name"],
                })
                seq_counter += 1
            parent[Name("/Kids")] = Array(kids)
            acro[Name("/Fields")].append(parent)
            created_field_objs[row["name"]] = parent
            continue

        kind = row["kind"]
        multi = row["multi_widget"] or len(row["widget_specs"]) > 1
        ft = Name("/Sig") if kind == "signature" else Name("/Ch") if kind in ("dropdown", "choice") else Name("/Btn") if kind == "checkbox" else Name("/Tx")

        def make_widget_ap(wspec: dict) -> tuple[object, str | None]:
            x0, y0, x1, y1 = wspec["user"]
            rot = wspec["rotate"]
            unit = wspec["unit"]
            uw, uh = x1 - x0, y1 - y0
            vw, vh = (uh, uw) if rot in (90, 270) else (uw, uh)
            mat = appearance_matrix(rot)
            if kind == "checkbox":
                states = {
                    "/Off": _form(pdf, _checkbox_content(vw, vh, False, unit), vw, vh, Dictionary({}), mat),
                    "/Yes": _form(pdf, _checkbox_content(vw, vh, True, unit), vw, vh, Dictionary({}), mat),
                }
                return Dictionary({"/N": Dictionary(states)}), None
            if kind == "signature":
                stream = _form(pdf, _signature_content(vw, vh, unit), vw, vh,
                               Dictionary({"/Font": Dictionary({"/Helv": font})}), mat)
                return Dictionary({"/N": stream}), None
            disp_text = row.get("initial_display", row.get("initial_value", "")) if kind in ("dropdown", "choice") else row.get("initial_value", "")
            content, font_sz = _text_content(vw, vh, disp_text or "", unit)
            stream = _form(pdf, content, vw, vh, Dictionary({"/Font": Dictionary({"/Helv": font})}), mat)
            return Dictionary({"/N": stream}), f"/Helv {_fmt(font_sz)} Tf 0 0 0 rg"

        def apply_field_attrs(target_dict: dict, da_str: str | None) -> None:
            target_dict["/FT"] = ft
            target_dict["/T"] = String(row["name"])
            if row["description"]:
                target_dict["/TU"] = String(row["description"])
            base_flags = 0
            if kind in ("dropdown", "choice"):
                base_flags |= (1 << 17)
                opts_arr = Array([Array([String(o["value"]), String(o["label"])]) for o in row["options"]])
                target_dict["/Opt"] = opts_arr
                init_v = row.get("initial_value", "")
                if init_v:
                    target_dict["/V"] = String(init_v)
                    idx = next(i for i, o in enumerate(row["options"]) if o["value"] == init_v)
                    target_dict["/I"] = Array([idx])
                else:
                    target_dict["/V"] = String("")
                    target_dict["/I"] = Array([])
                if row.get("default_value") is not None:
                    target_dict["/DV"] = String(row["default_value"])
            elif kind == "checkbox":
                checked = bool(row.get("initial_value", False))
                st = Name("/Yes") if checked else Name("/Off")
                target_dict["/V"] = st
                if row.get("default_value") is not None:
                    target_dict["/DV"] = Name("/Yes") if row["default_value"] else Name("/Off")
            elif kind == "signature":
                pass
            else:
                init_v = row.get("initial_value", "")
                if init_v != "" or row["calculation"] is not None or row["default_value"] is not None:
                    target_dict["/V"] = String(stored_number_text(init_v, row["format"]))
                if row.get("default_value") is not None:
                    target_dict["/DV"] = String(stored_number_text(row["default_value"], row["format"]))
            total_flags = base_flags | ff_extra
            if total_flags:
                target_dict["/Ff"] = total_flags
            if da_str is not None:
                target_dict["/DA"] = String(da_str)
                target_dict["/Q"] = 0
            if aa_dict is not None:
                target_dict["/AA"] = aa_dict

        if not multi:
            wspec = row["widget_specs"][0]
            x0, y0, x1, y1 = wspec["user"]
            ap_dict, da_str = make_widget_ap(wspec)
            mark = colors()
            if wspec["rotate"]:
                mark["/R"] = wspec["rotate"]
            w_dict: dict = {
                "/Type": Name("/Annot"),
                "/Subtype": Name("/Widget"),
                "/Rect": Array([x0, y0, x1, y1]),
                "/F": 4,
                "/BS": Dictionary({"/W": 1, "/S": Name("/S")}),
                "/MK": Dictionary(mark),
                "/AP": ap_dict,
                "/P": pdf.pages[wspec["page_index"]].obj,
            }
            if kind == "checkbox":
                checked = bool(row.get("initial_value", False))
                w_dict["/AS"] = Name("/Yes") if checked else Name("/Off")
            apply_field_attrs(w_dict, da_str)
            widget = pdf.make_indirect(Dictionary(w_dict))
            acro[Name("/Fields")].append(widget)
            created_field_objs[row["name"]] = widget
            page_widgets.setdefault(wspec["page_index"], []).append({
                "widget": widget,
                "rect": wspec["rect"],
                "tab_index": wspec.get("tab_index", row.get("tab_index")),
                "seq": seq_counter,
                "name": row["name"],
            })
            seq_counter += 1
        else:
            p_dict: dict = {"/Kids": Array([])}
            widget_aps = [make_widget_ap(wspec) for wspec in row["widget_specs"]]
            apply_field_attrs(p_dict, widget_aps[0][1])
            parent = pdf.make_indirect(Dictionary(p_dict))
            kids = []
            for wspec, (ap_dict, _) in zip(row["widget_specs"], widget_aps):
                x0, y0, x1, y1 = wspec["user"]
                mark = colors()
                if wspec["rotate"]:
                    mark["/R"] = wspec["rotate"]
                k_dict: dict = {
                    "/Type": Name("/Annot"),
                    "/Subtype": Name("/Widget"),
                    "/Parent": parent,
                    "/Rect": Array([x0, y0, x1, y1]),
                    "/F": 4,
                    "/BS": Dictionary({"/W": 1, "/S": Name("/S")}),
                    "/MK": Dictionary(mark),
                    "/AP": ap_dict,
                    "/P": pdf.pages[wspec["page_index"]].obj,
                }
                if kind == "checkbox":
                    checked = bool(row.get("initial_value", False))
                    k_dict["/AS"] = Name("/Yes") if checked else Name("/Off")
                kid = pdf.make_indirect(Dictionary(k_dict))
                kids.append(kid)
                page_widgets.setdefault(wspec["page_index"], []).append({
                    "widget": kid,
                    "rect": wspec["rect"],
                    "tab_index": wspec.get("tab_index", row.get("tab_index")),
                    "seq": seq_counter,
                    "name": row["name"],
                })
                seq_counter += 1
            parent[Name("/Kids")] = Array(kids)
            acro[Name("/Fields")].append(parent)
            created_field_objs[row["name"]] = parent

    expected_page_tab_names: dict[int, list[str]] = {}
    author_set_order = tab_mode == "explicit" and any(
        row.get("tab_index") is not None
        or any(w.get("tab_index") is not None for w in row["widget_specs"])
        or any(o.get("tab_index") is not None for o in row["option_specs"])
        for row in rows
    )
    for p_idx, entries in page_widgets.items():
        expected_page_tab_names[p_idx] = _order_page_annots(
            pdf, p_idx, entries, tab_mode, author_set_order=author_set_order
        )
    if not _is_pdf_2(pdf):
        # An earlier version wrote /W into these files too, so pages with no new field are cleaned as well.
        for page in pdf.pages:
            if page.obj.get(Name("/Tabs")) == Name("/W"):
                del page.obj[Name("/Tabs")]

    calc_rows = [r for r in rows if r["calculation"] is not None]
    if calc_rows:
        calc_inputs = [{"name": r["name"], "kind": r["kind"], "value": r.get("default_value") or "",
                        "format": r["format"], "date_format": r["date_format"],
                        "calculation": r["calculation"], "allow_override": r["allow_override"]}
                       for r in rows]
        topo = evaluate_form(calc_inputs)["order"]
        co_arr = list(acro.get(Name("/CO"), Array()))
        for cname in topo:
            if cname in created_field_objs:
                c_obj = created_field_objs[cname]
                if Name("/AA") in c_obj and Name("/C") in c_obj[Name("/AA")]:
                    co_arr.append(c_obj)
        if co_arr:
            acro[Name("/CO")] = Array(co_arr)

    meta_fields = {}
    for row in rows:
        need_meta = (
            row["kind"] == "date"
            or row["format"]["kind"] != "none"
            or row["calculation"] is not None
            or row["multi_widget"]
            or row["explicit_read_only"]
            or (row["kind"] == "radio" and len({o["page_number"] for o in row["options"]}) > 1)
        )
        if need_meta:
            meta_fields[row["name"]] = {
                "kind": row["kind"],
                **({"date_format": row["date_format"]} if row["date_format"] else {}),
                **({"format": row["format"]} if row["format"]["kind"] != "none" else {}),
                **({"calculation": row["calculation"], "allow_override": row["allow_override"],
                    "overridden": False} if row["calculation"] is not None else {}),
            }
    if meta_fields or has_advanced:
        existing_meta = acro.get(Name("/LedgerCalc"))
        merged_fields = {}
        preserved_tab_mode = tab_mode
        if existing_meta is not None:
            parsed = parse_ledger_calc_metadata(existing_meta)
            if parsed is None or not isinstance(parsed.get("fields", {}), dict):
                _refuse("FORM_UNSAFE_DOCUMENT", "The existing form carries malformed calculation metadata.")
            merged_fields.update(parsed.get("fields") or {})
            if not explicit_tab_mode_requested and isinstance(parsed.get("tab_order_mode"), str) and parsed["tab_order_mode"] in TAB_ORDER_MODES:
                preserved_tab_mode = parsed["tab_order_mode"]
        merged_fields.update(meta_fields)
        if merged_fields or preserved_tab_mode != "explicit":
            acro[Name("/LedgerCalc")] = String(serialize_ledger_calc_metadata({
                "tab_order_mode": preserved_tab_mode,
                "fields": merged_fields,
            }))
    return expected_page_tab_names


def _page_digest(page):
    keys = tuple(sorted(str(key) for key in page.obj.keys() if str(key) not in ("/Annots", "/Tabs")))
    boxes = tuple(str(page.obj.get(Name(key))) for key in
                  ("/MediaBox", "/CropBox", "/Rotate", "/UserUnit"))
    return keys, boxes, tuple(sha256(data).digest() for data in _page_content(page))


def _sig_flags_safe(acro) -> int | None:
    if acro is None or Name("/SigFlags") not in acro:
        return None
    raw = acro.get(Name("/SigFlags"))
    if type(raw) is not int or not 0 <= raw < (1 << 32):
        _refuse("FORM_UNSAFE_DOCUMENT", "Signed or malformed signature flags are not supported.")
    return raw


def _capture(pdf, acro, existing: list[dict]) -> dict:
    return {
        "page_count": len(pdf.pages),
        "pages": [_page_digest(page) for page in pdf.pages],
        "annots": [len(page.obj.get(Name("/Annots"), [])) for page in pdf.pages],
        "root": {str(key) for key in pdf.Root.keys()},
        "has_struct_tree": Name("/StructTreeRoot") in pdf.Root,
        "has_outlines": Name("/Outlines") in pdf.Root,
        "tops": [str(field.get(Name("/T"))) for field in acro.Fields] if acro is not None else [],
        "sig_flags": _sig_flags_safe(acro),
        "state": {item["name"]: (_field_shape(item), item["value"], _appearance_digest(item))
                  for item in existing},
    }


def _compare(before: Image.Image, after: Image.Image, rects: list[list[float]],
             display: tuple[float, float], *, what: str) -> None:
    if before.size != after.size or \
            abs(before.width / before.height - display[0] / display[1]) > .01:
        _refuse("FORM_RENDER_MISMATCH", "The rendered page geometry changed.")
    difference = ImageChops.difference(before, after)
    for rect in rects:
        if difference.crop(_render_box(rect, before.size)).getbbox() is None:
            _refuse("FORM_RENDER_MISMATCH", f"A {what} did not visibly change its field.")
    for rect in rects:
        difference.paste((0, 0, 0), _render_box(rect, before.size, pad=3))
    if difference.getbbox() is not None:
        _refuse("FORM_RENDER_MISMATCH", f"The {what} changed pixels outside the new fields.")


def _preview_png(image: Image.Image) -> str:
    for edge in (1200, 900, 700, 500, 350):
        shown = image
        if max(image.size) > edge:
            scale = edge / max(image.size)
            shown = image.resize((max(1, round(image.width * scale)),
                                  max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
        output = BytesIO()
        shown.save(output, format="PNG", optimize=True)
        if output.tell() <= MAX_IMAGE_BYTES:
            return base64.b64encode(output.getvalue()).decode("ascii")
    _refuse("FORM_RENDER_MISMATCH", "The placement preview exceeds the safe image limit.")


def _on_variant(changed: bytes, count: int) -> bytes:
    with _open(changed) as pdf:
        for field in list(pdf.Root.AcroForm.Fields)[-count:]:
            if field.get(Name("/FT")) == Name("/Btn") and not (_flags(field.get(Name("/Ff"), 0)) & (1 << 15)):
                target = Name("/Yes") if field.get(Name("/V")) != Name("/Yes") else Name("/Off")
                field[Name("/V")] = target
                if Name("/Kids") in field:
                    for k in field[Name("/Kids")]:
                        k[Name("/AS")] = target
                else:
                    field[Name("/AS")] = target
        output = BytesIO()
        pdf.save(output)
        return output.getvalue()


def _verify(source: bytes, changed: bytes, changed_digest: str, rows: list[dict],
            before: dict, preview_index: int, want_png: bool, tab_mode: str,
            expected_page_tab_names: dict[int, list[str]]) -> str | None:
    with _open(changed) as reopened:
        fields = _fields(reopened, changed_digest)
        _values(fields)
        by_name = {item["name"]: item for item in fields}
        planned = [row["name"] for row in rows]
        if len(by_name) != len(fields) or set(by_name) != set(before["state"]) | set(planned):
            _refuse("FORM_RENDER_MISMATCH", "The saved form field tree changed unexpectedly.")
        for name, (shape, value, appearance) in before["state"].items():
            other = by_name[name]
            if _field_shape(other) != shape or other["value"] != value or \
                    _appearance_digest(other) != appearance:
                _refuse("FORM_RENDER_MISMATCH", "An existing form field changed.")

        for row in rows:
            item = by_name[row["name"]]
            expected_kind = "choice" if row["kind"] == "dropdown" else row["kind"]
            tolerance = 2e-4 / min(row["display"]) + 1e-6
            if item["kind"] != expected_kind:
                _refuse("FORM_RENDER_MISMATCH", "A saved field's type disagrees.")
            if row["kind"] == "radio":
                opt_specs = row["option_specs"]
                actual_opts = item.get("radio_options") or []
                if len(actual_opts) != len(opt_specs):
                    _refuse("FORM_RENDER_MISMATCH", "A saved radio option count disagrees.")
                for ospec, aopt in zip(opt_specs, actual_opts):
                    opt_tol = 2e-4 / min(ospec["display"]) + 1e-6
                    if aopt["page_index"] != ospec["page_index"] or \
                            any(abs(a - b) > opt_tol for a, b in zip(aopt["rect"], ospec["rect"])):
                        _refuse("FORM_RENDER_MISMATCH", "A saved radio option page or position disagrees.")
                exp_val = row.get("initial_value", "")
                if item["value"] != exp_val:
                    _refuse("FORM_RENDER_MISMATCH", "A saved radio value disagrees.")
                if row.get("default_value") is not None:
                    dv_actual = item["field"].get(Name("/DV"))
                    exp_dv = Name("/" + str(row["default_value"])) if row["default_value"] else Name("/Off")
                    if dv_actual != exp_dv:
                        _refuse("FORM_RENDER_MISMATCH", "A saved radio default value (/DV) disagrees.")
            else:
                wspecs = row["widget_specs"]
                actual_ws = item.get("widgets") or [{"page_index": item["page_index"], "rect": item["rect"]}]
                if len(actual_ws) != len(wspecs):
                    _refuse("FORM_RENDER_MISMATCH", "A saved linked widget count disagrees.")
                for wspec, aw in zip(wspecs, actual_ws):
                    w_tol = 2e-4 / min(wspec["display"]) + 1e-6
                    if aw["page_index"] != wspec["page_index"] or \
                            any(abs(a - b) > w_tol for a, b in zip(aw["rect"], wspec["rect"])):
                        _refuse("FORM_RENDER_MISMATCH", "A saved widget page or position disagrees.")
                if row["kind"] == "checkbox":
                    if type(item["value"]) is not bool or item["value"] is not bool(row.get("initial_value", False)):
                        _refuse("FORM_RENDER_MISMATCH", "A saved checkbox state disagrees.")
                    if row.get("default_value") is not None:
                        exp_dv = Name("/Yes") if row["default_value"] else Name("/Off")
                        if item["field"].get(Name("/DV")) != exp_dv:
                            _refuse("FORM_RENDER_MISMATCH", "A saved checkbox default value (/DV) disagrees.")
                elif row["kind"] in ("dropdown", "choice"):
                    exp_v = row.get("initial_value", "")
                    if item["value"] != exp_v:
                        _refuse("FORM_RENDER_MISMATCH", "A saved dropdown export value disagrees.")
                    if exp_v:
                        exp_idx = next(i for i, o in enumerate(row["options"]) if o["value"] == exp_v)
                        if list(item["field"].get(Name("/I"), [])) != [exp_idx]:
                            _refuse("FORM_RENDER_MISMATCH", "A saved dropdown selection index disagrees.")
                    else:
                        if list(item["field"].get(Name("/I"), [])) != []:
                            _refuse("FORM_RENDER_MISMATCH", "A blank dropdown unexpectedly carries a selection index.")
                    if row.get("default_value") is not None and str(item["field"].get(Name("/DV"), "")) != str(row["default_value"]):
                        _refuse("FORM_RENDER_MISMATCH", "A saved dropdown default value (/DV) disagrees.")
                elif row["kind"] == "signature":
                    sig_flags_after = _sig_flags_safe(reopened.Root.AcroForm)
                    if Name("/V") in item["field"] or sig_flags_after != before["sig_flags"]:
                        _refuse("FORM_RENDER_MISMATCH", "A blank signature field unexpectedly claims a signature.")
                else:
                    exp_v = row.get("initial_value", "")
                    if item["value"] != exp_v:
                        _refuse("FORM_RENDER_MISMATCH", "A saved text/date field value disagrees.")
                    if row.get("default_value") is not None and \
                            str(item["field"].get(Name("/DV"), "")) != stored_number_text(row["default_value"], row["format"]):
                        _refuse("FORM_RENDER_MISMATCH", "A saved text/date default value (/DV) disagrees.")

        if len(reopened.pages) != before["page_count"] or \
                [_page_digest(page) for page in reopened.pages] != before["pages"] or \
                not before["root"] <= {str(key) for key in reopened.Root.keys()}:
            _refuse("FORM_RENDER_MISMATCH", "The saved page count, geometry or printed content changed.")
        if before["has_struct_tree"] and Name("/StructTreeRoot") not in reopened.Root:
            _refuse("FORM_RENDER_MISMATCH", "Document accessibility structure was lost.")
        if before["has_outlines"] and Name("/Outlines") not in reopened.Root:
            _refuse("FORM_RENDER_MISMATCH", "Document bookmarks were lost.")
        top_names = [str(field.get(Name("/T"))) for field in reopened.Root.AcroForm.Fields]
        if top_names != before["tops"] + planned:
            _refuse("FORM_RENDER_MISMATCH", "The saved field order disagrees with the plan.")

        for index, page in enumerate(reopened.pages):
            annots = page.obj.get(Name("/Annots"), Array())
            expected_new = sum(
                (1 for r in rows if r["kind"] != "radio" for w in r["widget_specs"] if w["page_index"] == index),
            ) + sum(
                (1 for r in rows if r["kind"] == "radio" for o in r["option_specs"] if o["page_index"] == index),
            )
            if len(annots) != before["annots"][index] + expected_new:
                _refuse("FORM_RENDER_MISMATCH", "The saved page annotations disagree with the plan.")
            new_slice = annots[before["annots"][index]:]
            actual_names = []
            for a in new_slice:
                if Name("/T") in a:
                    actual_names.append(str(a.get(Name("/T"))))
                else:
                    parent = a.get(Name("/Parent"))
                    if not isinstance(parent, Dictionary) or Name("/T") not in parent:
                        _refuse("FORM_RENDER_MISMATCH", "A saved widget annotation is missing its field name.")
                    actual_names.append(str(parent.get(Name("/T"))))
            if actual_names != expected_page_tab_names.get(index, []):
                _refuse("FORM_RENDER_MISMATCH", "The saved page widget tab order disagrees with the plan.")

    page_widgets_rects: dict[int, tuple[tuple[float, float], list[list[float]], list[list[float]]]] = {}
    for row in rows:
        targets = row["option_specs"] if row["kind"] == "radio" else row["widget_specs"]
        for t in targets:
            p_idx = t["page_index"]
            disp, rects, checks = page_widgets_rects.get(p_idx, (t["display"], [], []))
            rects.append(t["rect"])
            if row["kind"] == "checkbox":
                checks.append(t["rect"])
            page_widgets_rects[p_idx] = (disp, rects, checks)

    has_checkbox = any(row["kind"] == "checkbox" for row in rows)
    on_bytes = _on_variant(changed, len(rows)) if has_checkbox else None
    png = None
    with ExitStack() as stack:
        old_doc = stack.enter_context(pdfium.PdfDocument(source))
        new_doc = stack.enter_context(pdfium.PdfDocument(changed))
        on_doc = stack.enter_context(pdfium.PdfDocument(on_bytes)) if on_bytes else None
        for doc in (old_doc, new_doc, on_doc):
            if doc is not None:
                doc.init_forms()
        if len(old_doc) != len(new_doc):
            _refuse("FORM_RENDER_MISMATCH", "The saved page count changed.")
        for index in sorted(page_widgets_rects):
            display, rects, checks = page_widgets_rects[index]
            old_image = _render_page(old_doc, index)
            new_image = _render_page(new_doc, index)
            _compare(old_image, new_image, rects, display, what="new field")
            if checks and on_doc is not None:
                _compare(new_image, _render_page(on_doc, index), checks, display, what="checked appearance")
            if want_png and index == preview_index:
                png = _preview_png(new_image)
        if want_png and png is None:
            png = _preview_png(_render_page(new_doc, preview_index))
    return png


def _public_plan_field(row: dict) -> dict:
    if row["legacy"]:
        return {
            "kind": row["kind"],
            "name": row["name"],
            "page_number": row["page_number"],
            "rect": list(row["rect"]),
        }
    out: dict = {
        "kind": row["kind"],
        "name": row["name"],
        "page_number": row["page_number"],
        "rect": list(row["rect"]),
    }
    for key in ("description", "default_value", "date_format", "calculation", "tab_index"):
        if row.get(key) is not None:
            out[key] = row[key]
    if row.get("required"):
        out["required"] = True
    if row.get("explicit_read_only"):
        out["read_only"] = True
    if row.get("calculation") is not None and row.get("allow_override") is False:
        out["allow_override"] = False
    if row["format"]["kind"] != "none" and row["kind"] != "date":
        out["format"] = row["format"]
    if row["kind"] in ("dropdown", "choice", "radio"):
        out["options"] = row["options"]
    if row["multi_widget"]:
        out["widgets"] = row["widgets"]
    return out


def _author(command: dict, *, apply: bool) -> dict:
    plan, tab_mode = _plan(command)
    expected = _sha(command.get("expected_sha256"))
    preview_page = _preview_page(command)
    output = None
    if apply:
        output = command.get("output_path", command.get("output"))
        if "output_path" in command and "output" in command and command["output_path"] != command["output"]:
            _refuse("FORM_INVALID_VALUE", "Choose one new PDF output filename.")
        if not isinstance(output, str) or Path(output).suffix.lower() != ".pdf":
            _refuse("FORM_INVALID_VALUE", "Choose a new PDF output filename.")
    source, digest = _snapshot(command.get("path"), expected)
    token = _token(digest, plan, tab_mode)
    if apply and command.get("preview_id") != token:
        _refuse("FORM_SOURCE_CHANGED", "The preview changed. Preview these fields again.")
    with _open(source) as pdf:
        count = len(pdf.pages)
        if preview_page > count:
            _refuse("FORM_INVALID_VALUE", "The preview page is past the end of the PDF.")
        acro = _scan(pdf)
        existing = _existing(pdf, digest, acro)
        before = _capture(pdf, acro, existing)
        rows = _rows(pdf, plan, existing)
        expected_page_tab_names = _build(
            pdf, acro, rows, tab_mode=tab_mode, explicit_tab_mode_requested=("tab_order_mode" in command)
        )
        saved = BytesIO()
        pdf.save(saved, min_version="1.4", deterministic_id=True)
        if saved.tell() > MAX_SOURCE_BYTES:
            _refuse("FORM_UNSUPPORTED_FIELD", "The new PDF exceeds the supported file size.")
        changed = saved.getvalue()
    changed_digest = sha256(changed).hexdigest()
    png = _verify(
        source, changed, changed_digest, rows, before, preview_page - 1,
        not apply, tab_mode, expected_page_tab_names,
    )
    result = {
        "source_sha256": digest,
        "page_count": count,
        "preview_id": token,
        "preview_page_number": preview_page,
        "fields": [_public_plan_field(row) for row in plan],
        **({"tab_order_mode": tab_mode} if ("tab_order_mode" in command or tab_mode != "explicit") else {}),
    }
    if any(r["calculation"] is not None for r in rows):
        compat_inputs = [
            {
                "name": r["name"],
                "kind": r["kind"],
                "format": r["format"],
                "date_format": r["date_format"],
                "calculation": r["calculation"],
                "allow_override": r["allow_override"],
                "overridden": False,
                "value": r.get("initial_value", "") if isinstance(r.get("initial_value", ""), str) else "",
            }
            for r in rows
        ]
        result["acrobat_calculations"] = describe_acrobat_calc_compatibility(compat_inputs)
    if not apply:
        result["page_png"] = png
        return result
    try:
        result["output_path"] = publish_new_pdf(
            output, changed, before_publish=lambda: _snapshot(command.get("path"), digest))
    except FileExistsError:
        _refuse("FORM_OUTPUT_EXISTS", "Choose a new filename; the destination already exists.")
    except (OSError, ValueError) as exc:
        if isinstance(exc, FormCopyRefusal):
            raise
        _refuse("FORM_WRITE_FAILED", "The new PDF could not be saved. Choose a writable folder and a new PDF filename.")
    result["output_sha256"] = changed_digest
    return result


def form_author_draft_fill(command: dict) -> dict:
    """In-memory test-fill of an authored draft plan before saving (read-only)."""
    if not isinstance(command, dict):
        _refuse("FORM_INVALID_VALUE", "Send one draft fill request.")
    try:
        plan, tab_mode = _plan(command)
        expected = _sha(command.get("expected_sha256"))
        preview_page = _preview_page(command)
        draft_values = command.get("draft_values") or {}
        if not isinstance(draft_values, dict):
            _refuse("FORM_INVALID_VALUE", "draft_values must be a name-to-value mapping.")
        overrides = command.get("overrides") or {}
        if not isinstance(overrides, dict):
            _refuse("FORM_INVALID_VALUE", "overrides must be a name-to-value mapping.")
        reset_overrides = command.get("reset_overrides") or []
        if not isinstance(reset_overrides, list):
            _refuse("FORM_INVALID_VALUE", "reset_overrides must be a list of field names.")

        source, digest = _snapshot(command.get("path"), expected)
        with _open(source) as pdf:
            count = len(pdf.pages)
            if preview_page > count:
                _refuse("FORM_INVALID_VALUE", "The preview page is past the end of the PDF.")
            acro = _scan(pdf)
            existing = _existing(pdf, digest, acro)
            rows = _rows(pdf, plan, existing)
            eval_inputs = []
            for r in rows:
                val = draft_values.get(r["name"], r.get("default_value"))
                if val is None:
                    val = False if r["kind"] == "checkbox" else ""
                eval_inputs.append({
                    "name": r["name"],
                    "kind": r["kind"],
                    "value": "" if isinstance(val, bool) else str(val),
                    "format": r["format"],
                    "date_format": r["date_format"],
                    "calculation": r["calculation"],
                    "allow_override": r["allow_override"],
                })
            calc_res = evaluate_form(eval_inputs, overrides=overrides, reset_overrides=reset_overrides)
            for r, evaluated in zip(rows, calc_res["fields"]):
                if r["kind"] == "signature" and r["name"] in draft_values and draft_values[r["name"]]:
                    _refuse("FORM_PROTECTED_FIELD", "Blank signature slots cannot be filled in draft fill.")
                if r["kind"] == "checkbox":
                    raw_b = draft_values.get(r["name"])
                    if raw_b is None:
                        raw_b = r.get("default_value")
                    if raw_b is None:
                        raw_b = False
                    if type(raw_b) is not bool:
                        _refuse("FORM_INVALID_VALUE", f"Checkbox '{r['name']}' expects a boolean.")
                    r["initial_value"] = raw_b
                elif r["kind"] in ("dropdown", "choice", "radio"):
                    v_str = str(draft_values.get(r["name"], r.get("default_value") or ""))
                    if v_str != "" and v_str not in {o["value"] for o in r["options"]}:
                        _refuse("FORM_INVALID_VALUE", f"Selection '{r['name']}' value '{v_str}' is not an option.")
                    r["initial_value"] = v_str
                    r["default_value"] = v_str if v_str != "" else None
                    if r["kind"] in ("dropdown", "choice"):
                        r["initial_display"] = next((o["label"] for o in r["options"] if o["value"] == v_str), "")
                else:
                    r["initial_value"] = str(evaluated["value"])
                    r["default_value"] = str(evaluated["value"]) if evaluated["value"] != "" else None
            _build(pdf, acro, rows, tab_mode=tab_mode)
            buf = BytesIO()
            pdf.save(buf, min_version="1.4", deterministic_id=True)
            draft_bytes = buf.getvalue()
        with pdfium.PdfDocument(draft_bytes) as doc:
            doc.init_forms()
            png = _preview_png(_render_page(doc, preview_page - 1))
        return {
            "source_sha256": digest,
            "page_count": count,
            "preview_page_number": preview_page,
            "page_png": png,
            "evaluated": [
                {
                    "name": f["name"],
                    "kind": f["kind"],
                    "value": (next(r["initial_value"] for r in rows if r["name"] == f["name"])
                              if f["kind"] == "checkbox" else f["value"]),
                    **({"calculated_value": f["calculated_value"], "overridden": f["overridden"],
                        "dependencies": f["dependencies"]} if "calculated_value" in f else {}),
                }
                for f in calc_res["fields"]
            ],
            "calculation_order": calc_res["order"],
            **({"acrobat_calculations": describe_acrobat_calc_compatibility([
                {
                    "name": r["name"],
                    "kind": r["kind"],
                    "format": r["format"],
                    "date_format": r["date_format"],
                    "calculation": r["calculation"],
                    "allow_override": r["allow_override"],
                    "overridden": False,
                    "value": r.get("initial_value", "") if isinstance(r.get("initial_value", ""), str) else "",
                }
                for r in rows
            ])} if any(r["calculation"] is not None for r in rows) else {}),
        }
    except FormAuthorRefusal:
        raise
    except FormCalcError as exc:
        raise FormAuthorRefusal(exc.code, exc.detail) from None
    except FormCopyRefusal as exc:
        code, _, detail = str(exc).partition(": ")
        raise FormAuthorRefusal(code, detail) from None
    except (pikepdf.PdfError, pdfium.PdfiumError, ValueError, TypeError, RuntimeError, IndexError,
            KeyError, OSError, AttributeError, ArithmeticError, MemoryError):
        _refuse("FORM_UNSAFE_DOCUMENT", "Choose an ordinary, readable, unprotected PDF.")


def _guarded(command: dict, *, apply: bool) -> dict:
    if not isinstance(command, dict):
        _refuse("FORM_INVALID_VALUE", "Send one form authoring request.")
    try:
        return _author(command, apply=apply)
    except FormAuthorRefusal:
        raise
    except FormCalcError as exc:
        raise FormAuthorRefusal(exc.code, exc.detail) from None
    except FormCopyRefusal as exc:
        code, _, detail = str(exc).partition(": ")
        raise FormAuthorRefusal(code, detail) from None
    except (pikepdf.PdfError, pdfium.PdfiumError, ValueError, TypeError, RuntimeError, IndexError,
            KeyError, OSError, AttributeError, ArithmeticError, MemoryError):
        _refuse("FORM_UNSAFE_DOCUMENT", "Choose an ordinary, readable, unprotected PDF.")


def form_author_preview(command: dict) -> dict:
    return _guarded(command, apply=False)


def form_author_apply(command: dict) -> dict:
    return _guarded(command, apply=True)
