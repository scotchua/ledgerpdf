"""Author blank, named single-line text and unchecked checkbox AcroForm fields.

The source is a bounded immutable snapshot and is never modified. An ordered
plan of fields is added to a copy of an ordinary static PDF, the saved copy is
re-read with the same conservative form reader the fill tools use, and every
page is compared against the source before anything is returned or published.

Rectangles are normalized [left, top, width, height] on the displayed CropBox,
exactly as ``form_fields`` reports them. CropBox offsets and page rotation are
mapped through ``geometry.visual_to_user``. A text field on a rotated page is
refused, because the fill tools do not support a transformed text appearance.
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

from PIL import Image, ImageChops
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pypdfium2 as pdfium

from . import session_store
from .compare_pages import _geometry
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf
from .form_copy import (MAX_FIELDS, MAX_IMAGE_BYTES, MAX_PAGES, FormCopyRefusal,
                        _appearance_digest, _field_shape, _fields, _flags,
                        _page_content, _render_box, _render_page, _values)
from .geometry import appearance_matrix, visual_to_user
from .pdf_snapshot import read_pdf_snapshot


MAX_AUTHOR_FIELDS = 100
MAX_NAME_CHARS = 120
KINDS = ("text", "checkbox")
_TEXT_MIN = (24, 12)
_CHECKBOX_MIN = (8, 8)
_BACKGROUND = "0.961 0.969 1"
_BORDER = "0.2 0.2 0.2"
_ROW_KEYS = {"kind", "name", "page_number", "rect"}
# Printable ASCII, no period (a period would create a field hierarchy), and no
# leading or trailing space.
_NAME = re.compile(r"[\x21-\x2d\x2f-\x7e](?:[\x20-\x2d\x2f-\x7e]*[\x21-\x2d\x2f-\x7e])?")
_ASCENT = 0.75  # a little above Helvetica's 0.718 so saved text always fits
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


def _plan(command: dict) -> list[dict]:
    rows = command.get("fields")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_AUTHOR_FIELDS:
        _refuse("FORM_INVALID_VALUE", f"Plan between 1 and {MAX_AUTHOR_FIELDS} fields.")
    plan, names = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != _ROW_KEYS:
            _refuse("FORM_INVALID_VALUE", "Each field needs exactly kind, name, page_number and rect.")
        kind, name, page, rect = row["kind"], row["name"], row["page_number"], row["rect"]
        if not isinstance(kind, str) or kind not in KINDS:
            _refuse("FORM_INVALID_VALUE", "A field kind must be text or checkbox.")
        if not isinstance(name, str) or len(name) > MAX_NAME_CHARS or not _NAME.fullmatch(name):
            _refuse("FORM_INVALID_VALUE", "Field names are 1 to 120 printable ASCII characters "
                    "without periods or edge spaces.")
        if name in names:
            _refuse("FORM_NAME_CONFLICT", "Each field name can appear only once in the plan.")
        names.add(name)
        if type(page) is not int or page < 1:
            _refuse("FORM_INVALID_VALUE", "A field page must be a 1-based page number.")
        numbers = [_num(v) for v in rect] if isinstance(rect, (list, tuple)) and len(rect) == 4 else None
        if numbers is None or any(v is None for v in numbers):
            _refuse("FORM_INVALID_VALUE", "A field rectangle needs four finite numbers.")
        left, top, width, height = numbers
        if left < 0 or top < 0 or width <= 0 or height <= 0 or \
                left + width > 1 + 1e-9 or top + height > 1 + 1e-9:
            _refuse("FORM_INVALID_VALUE", "A field rectangle must lie inside the displayed page.")
        plan.append({"kind": kind, "name": name, "page_number": page,
                     "rect": [left, top, width, height]})
    return plan


def _preview_page(command: dict) -> int:
    value = command.get("preview_page_number")
    if type(value) is not int or value < 1:
        _refuse("FORM_INVALID_VALUE", "Choose a 1-based preview page number.")
    return value


def _token(digest: str, plan: list[dict]) -> str:
    payload = ["form_author_v1", digest,
               [[row["kind"], row["name"], row["page_number"], row["rect"]] for row in plan]]
    return sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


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
        (_, _, rotate, unit), geom = _geometry(page)
    except (ValueError, TypeError, OverflowError, KeyError, AttributeError, pikepdf.PdfError):
        _refuse("FORM_UNSUPPORTED_PAGE", "A target page has unsupported geometry.")
    if unit != 1:
        _refuse("FORM_UNSUPPORTED_PAGE", "Pages with a custom user unit are not supported.")
    return geom, rotate


def _rows(pdf, plan: list[dict], existing: list[dict]) -> list[dict]:
    count = len(pdf.pages)
    if len(existing) + len(plan) > MAX_FIELDS:
        _refuse("FORM_INVALID_VALUE", "The form would exceed the supported field limit.")
    tops = {item["name"].split(".")[0] for item in existing}
    occupied: dict[int, list[list[float]]] = {}
    for item in existing:
        rects = [o["rect"] for o in item["options"]] if item["kind"] == "radio" else [item["rect"]]
        occupied.setdefault(item["page_index"], []).extend(rects)
    infos: dict[int, tuple] = {}
    added: dict[int, int] = {}
    quantum = Decimal("0.0001")
    rows = []
    for item in plan:
        if item["page_number"] > count:
            _refuse("FORM_INVALID_VALUE", "A field page is past the end of the PDF.")
        if item["name"] in tops:
            _refuse("FORM_NAME_CONFLICT", "A field name is already used by the PDF's form.")
        index = item["page_number"] - 1
        page = pdf.pages[index]
        if index not in infos:
            infos[index] = _page_info(page)
        geom, rotate = infos[index]
        if item["kind"] == "text" and rotate:
            _refuse("FORM_UNSUPPORTED_PAGE", "Text fields on rotated pages are not supported.")
        added[index] = added.get(index, 0) + 1
        if len(page.obj.get(Name("/Annots"), [])) + added[index] > MAX_FIELDS:
            _refuse("FORM_INVALID_VALUE", "A page would exceed the supported annotation limit.")
        left, top, width, height = item["rect"]
        first = visual_to_user(geom, left, top)
        second = visual_to_user(geom, min(left + width, 1.0), min(top + height, 1.0))
        # Round inward so the saved widget never leaves the displayed page.
        x0, x1 = (Decimal(str(v)) for v in sorted((first[0], second[0])))
        y0, y1 = (Decimal(str(v)) for v in sorted((first[1], second[1])))
        user = (x0.quantize(quantum, ROUND_CEILING), y0.quantize(quantum, ROUND_CEILING),
                x1.quantize(quantum, ROUND_FLOOR), y1.quantize(quantum, ROUND_FLOOR))
        minimum = _TEXT_MIN if item["kind"] == "text" else _CHECKBOX_MIN
        if user[2] - user[0] < minimum[0] or user[3] - user[1] < minimum[1]:
            _refuse("FORM_INVALID_VALUE", "A field rectangle is too small to use.")
        if any(_hit(item["rect"], other) for other in occupied.get(index, [])):
            _refuse("FORM_INVALID_VALUE", "Field rectangles cannot overlap other fields.")
        occupied.setdefault(index, []).append(item["rect"])
        rows.append({**item, "page_index": index, "user": user, "rotate": rotate,
                     "display": geom.display_size})
    return rows


def _fmt(value: Decimal | float) -> str:
    return format(value, "f") if isinstance(value, Decimal) else f"{value:.3f}".rstrip("0").rstrip(".")


def _box(w: Decimal, h: Decimal) -> str:
    return (f"{_BACKGROUND} rg\n0 0 {_fmt(w)} {_fmt(h)} re\nf\n{_BORDER} RG\n1 w\n"
            f"0.5 0.5 {_fmt(w - 1)} {_fmt(h - 1)} re\n")


def _text_content(w: Decimal, h: Decimal) -> bytes:
    # The exact blank-field operator sequence the fill tools recognize.
    return (_box(w, h) + "s\n/Tx BMC\nq\n" + f"1 1 {_fmt(w - 2)} {_fmt(h - 2)} re\nW\nn\n"
            "0 g\n0 G\nQ\nEMC\n").encode("ascii")


def _checkbox_content(w: Decimal, h: Decimal, checked: bool) -> bytes:
    text = _box(w, h) + "S\n"
    if checked:
        vw, vh = float(w), float(h)
        points = ((0.22 * vw, 0.52 * vh), (0.42 * vw, 0.28 * vh), (0.80 * vw, 0.76 * vh))
        width = max(1.0, min(vw, vh) * 0.14)
        text += (f"q\n0 G\n{_fmt(width)} w\n1 J\n1 j\n{_fmt(points[0][0])} {_fmt(points[0][1])} m\n"
                 f"{_fmt(points[1][0])} {_fmt(points[1][1])} l\n"
                 f"{_fmt(points[2][0])} {_fmt(points[2][1])} l\nS\nQ\n")
    return text.encode("ascii")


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


def _build(pdf, acro, rows: list[dict]) -> None:
    font = pdf.make_indirect(Dictionary({
        "/Type": Name("/Font"), "/Subtype": Name("/Type1"),
        "/BaseFont": Name("/Helvetica"), "/Encoding": Name("/WinAnsiEncoding")}))
    has_text = any(row["kind"] == "text" for row in rows)
    if acro is None:
        acro = pdf.make_indirect(Dictionary({"/Fields": Array([])}))
        pdf.Root[Name("/AcroForm")] = acro
        if has_text:
            acro[Name("/DA")] = String("/Helv 0 Tf 0 g")
    if has_text:
        _ensure_font_resources(acro, font)
    def colors() -> dict:
        return {"/BC": Array([0.2, 0.2, 0.2]), "/BG": Array([0.961, 0.969, 1])}

    for row in rows:
        x0, y0, x1, y1 = row["user"]
        rect = Array([x0, y0, x1, y1])
        page = pdf.pages[row["page_index"]]
        common = {"/Type": Name("/Annot"), "/Subtype": Name("/Widget"), "/T": String(row["name"]),
                  "/Rect": rect, "/F": 4, "/BS": Dictionary({"/W": 1, "/S": Name("/S")})}
        if row["kind"] == "text":
            w, h = x1 - x0, y1 - y0
            size = max(4, min(12, int((float(h) / 2 - 2) / _ASCENT)))
            stream = _form(pdf, _text_content(w, h), w, h,
                           Dictionary({"/Font": Dictionary({"/Helv": font})}))
            widget = pdf.make_indirect(Dictionary({
                **common, "/FT": Name("/Tx"), "/DA": String(f"/Helv {size} Tf 0 0 0 rg"), "/Q": 0,
                "/MK": Dictionary(colors()), "/AP": Dictionary({"/N": stream})}))
        else:
            rotate = row["rotate"]
            uw, uh = x1 - x0, y1 - y0
            w, h = (uh, uw) if rotate in (90, 270) else (uw, uh)
            matrix = appearance_matrix(rotate)
            states = {}
            for state, checked in (("/Off", False), ("/Yes", True)):
                states[state] = _form(pdf, _checkbox_content(w, h, checked), w, h,
                                      Dictionary({}), matrix)
            mark = colors()
            if rotate:
                mark["/R"] = rotate
            widget = pdf.make_indirect(Dictionary({
                **common, "/FT": Name("/Btn"), "/V": Name("/Off"), "/AS": Name("/Off"),
                "/MK": Dictionary(mark), "/AP": Dictionary({"/N": Dictionary(states)})}))
        widget[Name("/P")] = page.obj
        if Name("/Annots") not in page.obj:
            page.obj[Name("/Annots")] = Array([])
        page.obj[Name("/Annots")].append(widget)
        acro[Name("/Fields")].append(widget)


def _page_digest(page):
    keys = tuple(sorted(str(key) for key in page.obj.keys() if str(key) != "/Annots"))
    boxes = tuple(str(page.obj.get(Name(key))) for key in
                  ("/MediaBox", "/CropBox", "/Rotate", "/UserUnit"))
    return keys, boxes, tuple(sha256(data).digest() for data in _page_content(page))


def _capture(pdf, acro, existing: list[dict]) -> dict:
    return {
        "page_count": len(pdf.pages),
        "pages": [_page_digest(page) for page in pdf.pages],
        "annots": [len(page.obj.get(Name("/Annots"), [])) for page in pdf.pages],
        "root": {str(key) for key in pdf.Root.keys()},
        "tops": [str(field.get(Name("/T"))) for field in acro.Fields] if acro is not None else [],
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
            if field.get(Name("/FT")) == Name("/Btn"):
                field[Name("/V")] = Name("/Yes")
                field[Name("/AS")] = Name("/Yes")
        output = BytesIO()
        pdf.save(output)
        return output.getvalue()


def _verify(source: bytes, changed: bytes, changed_digest: str, rows: list[dict],
            before: dict, preview_index: int, want_png: bool) -> str | None:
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
            blank = False if row["kind"] == "checkbox" else ""
            tolerance = 2e-4 / min(row["display"]) + 1e-6
            if item["kind"] != row["kind"] or item["page_index"] != row["page_index"] or \
                    item["value"] != blank or type(item["value"]) is not type(blank) or \
                    any(abs(a - b) > tolerance for a, b in zip(item["rect"], row["rect"])):
                _refuse("FORM_RENDER_MISMATCH", "A saved field's type, position or value disagrees.")
        if len(reopened.pages) != before["page_count"] or \
                [_page_digest(page) for page in reopened.pages] != before["pages"] or \
                not before["root"] <= {str(key) for key in reopened.Root.keys()}:
            _refuse("FORM_RENDER_MISMATCH", "The saved page count, geometry or printed content changed.")
        top_names = [str(field.get(Name("/T"))) for field in reopened.Root.AcroForm.Fields]
        if top_names != before["tops"] + planned:
            _refuse("FORM_RENDER_MISMATCH", "The saved field order disagrees with the plan.")
        for index, page in enumerate(reopened.pages):
            annots = page.obj.get(Name("/Annots"), Array())
            mine = [row["name"] for row in rows if row["page_index"] == index]
            if len(annots) != before["annots"][index] + len(mine) or \
                    (mine and [str(a.get(Name("/T"))) for a in list(annots)[-len(mine):]] != mine):
                _refuse("FORM_RENDER_MISMATCH", "The saved page annotations disagree with the plan.")

    checkboxes = [row for row in rows if row["kind"] == "checkbox"]
    on_bytes = _on_variant(changed, len(rows)) if checkboxes else None
    by_page: dict[int, list[dict]] = {}
    for row in rows:
        by_page.setdefault(row["page_index"], []).append(row)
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
        for index in sorted(by_page):
            page_rows = by_page[index]
            display = page_rows[0]["display"]
            old_image = _render_page(old_doc, index)
            new_image = _render_page(new_doc, index)
            _compare(old_image, new_image, [row["rect"] for row in page_rows], display, what="new field")
            marks = [row["rect"] for row in page_rows if row["kind"] == "checkbox"]
            if marks:
                _compare(new_image, _render_page(on_doc, index), marks, display, what="checked appearance")
            if want_png and index == preview_index:
                png = _preview_png(new_image)
        if want_png and png is None:
            png = _preview_png(_render_page(new_doc, preview_index))
    return png


def _author(command: dict, *, apply: bool) -> dict:
    plan = _plan(command)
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
    token = _token(digest, plan)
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
        _build(pdf, acro, rows)
        saved = BytesIO()
        pdf.save(saved, min_version="1.4", deterministic_id=True)
        if saved.tell() > MAX_SOURCE_BYTES:
            _refuse("FORM_UNSUPPORTED_FIELD", "The new PDF exceeds the supported file size.")
        changed = saved.getvalue()
    changed_digest = sha256(changed).hexdigest()
    png = _verify(source, changed, changed_digest, rows, before, preview_page - 1, not apply)
    result = {"source_sha256": digest, "page_count": count, "preview_id": token,
              "preview_page_number": preview_page,
              "fields": [{"kind": row["kind"], "name": row["name"],
                          "page_number": row["page_number"], "rect": list(row["rect"])}
                         for row in plan]}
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


def _guarded(command: dict, *, apply: bool) -> dict:
    if not isinstance(command, dict):
        _refuse("FORM_INVALID_VALUE", "Send one form authoring request.")
    try:
        return _author(command, apply=apply)
    except FormAuthorRefusal:
        raise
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
