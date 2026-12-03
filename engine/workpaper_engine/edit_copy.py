"""Native, bounded PDFium text-object replacement in a new PDF copy.

This intentionally edits one page-level text object, not arbitrary PDF text.
It refuses structures for which a successful PDFium save would not establish
that the review record and unrelated content remain trustworthy.
"""
from __future__ import annotations

import base64
from collections import Counter
import ctypes
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import unicodedata

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import Image, ImageChops
import reportlab

from . import session_store
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf, read_source_snapshot, require_current_snapshot
from .geometry import page_geom, user_to_visual


EDIT_RECORD = Name("/WPT_EditCopy")
MAX_TARGETS = 500
MAX_PAGE_TEXT_OBJECTS = 5000
MAX_REPLACEMENT = 160
MAX_EVIDENCE_REVISIONS = 5000


def _revision(parent: str, target: str, edited_at: str, page_id: str) -> str:
    return sha256(json.dumps([parent, target, edited_at, page_id],
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def next_evidence_revisions(pdf: pikepdf.Pdf, page_id: str, parent: str,
                            target: str, edited_at: str) -> dict[str, str]:
    """Carry all edited page revisions when the immediate edit record changes."""
    previous = read_edit_provenance(pdf)
    revisions = dict(previous.get("evidenceRevisions", {})) if previous else {}
    if previous and not revisions and previous.get("pageId"):
        # The first image-edit generation predates cumulative history.
        prior_page = previous["pageId"]
        revisions[prior_page] = _revision(previous["parentSha256"], previous["targetId"],
                                          previous["editedAt"], prior_page)
    if not isinstance(page_id, str) or not page_id:
        raise ValueError("The edited binder page has no stable identity.")
    revisions[page_id] = _revision(parent, target, edited_at, page_id)
    if len(revisions) > MAX_EVIDENCE_REVISIONS:
        raise ValueError("This binder has too many recorded page edits.")
    return revisions


def _validated_revisions(value) -> dict[str, str]:
    if (not isinstance(value, dict) or len(value) > MAX_EVIDENCE_REVISIONS or
            any(not isinstance(key, str) or not key or len(key) > 200 or not isinstance(digest, str) or
                len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                for key, digest in value.items())):
        raise ValueError("This PDF has damaged evidence edit history.")
    return value


def read_edit_provenance(pdf: pikepdf.Pdf) -> dict | None:
    """Return the immediate-parent edit record, or None for an ordinary PDF."""
    record = pdf.Root.get(EDIT_RECORD)
    if record is None:
        return None
    try:
        parent = str(record["/ParentSha256"])
        target = str(record["/TargetId"])
        page_index = int(record["/PageIndex"])
        before = str(record["/Before"])
        after = str(record["/After"])
        actor = str(record["/Actor"])
        edited_at = str(record["/EditedAt"])
        if len(parent) != 64 or any(c not in "0123456789abcdef" for c in parent):
            raise ValueError
        if actor not in ("user", "agent") or page_index < 0 or not target:
            raise ValueError
        result = {"parentSha256": parent, "pageIndex": page_index, "targetId": target,
                  "before": before, "after": after, "actor": actor, "editedAt": edited_at}
        if "/Who" in record:
            result["who"] = str(record["/Who"])
        if "/Kind" in record:
            kind = str(record["/Kind"])
            if kind != "image":
                raise ValueError
            result["kind"] = kind
        if "/PageId" in record:
            page_id = str(record["/PageId"])
            if not page_id:
                raise ValueError
            result["pageId"] = page_id
        if "/EvidenceRevisions" in record:
            encoded = str(record["/EvidenceRevisions"])
            if len(encoded) > 500_000:
                raise ValueError
            result["evidenceRevisions"] = _validated_revisions(json.loads(encoded))
        return result
    except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError) as exc:
        raise ValueError("This PDF has a damaged LedgerPDF edit record.") from exc


def write_edit_provenance(pdf: pikepdf.Pdf, record: dict) -> None:
    """Carry one verified immediate-parent record into an editable working save."""
    if (not isinstance(record, dict) or not isinstance(record.get("parentSha256"), str) or
            len(record["parentSha256"]) != 64 or
            any(c not in "0123456789abcdef" for c in record["parentSha256"]) or
            record.get("actor") not in ("user", "agent") or
            type(record.get("pageIndex")) is not int or record["pageIndex"] < 0):
        raise ValueError("Invalid LedgerPDF edit record.")
    fields = {"ParentSha256": String(record["parentSha256"]),
              "PageIndex": record["pageIndex"], "TargetId": String(record["targetId"]),
              "Before": String(record["before"]), "After": String(record["after"]),
              "Actor": String(record["actor"]), "EditedAt": String(record["editedAt"])}
    if record.get("who"):
        fields["Who"] = String(record["who"])
    if record.get("kind") is not None:
        if record["kind"] != "image":
            raise ValueError("Invalid image edit record.")
        fields["Kind"] = String("image")
    if "pageId" in record:
        if not isinstance(record["pageId"], str) or not record["pageId"]:
            raise ValueError("Invalid edited page identity.")
        fields["PageId"] = String(record["pageId"])
    if "evidenceRevisions" in record:
        revisions = _validated_revisions(record["evidenceRevisions"])
        fields["EvidenceRevisions"] = String(json.dumps(revisions, separators=(",", ":"), sort_keys=True))
    edit_record = Dictionary()
    for key, value in fields.items():
        edit_record[Name("/" + key)] = value
    pdf.Root[EDIT_RECORD] = edit_record


def _source(command: dict, require_hash: bool) -> tuple[bytes, str]:
    data, digest = read_source_snapshot(command["path"])
    expected = command.get("expectedSha256")
    if require_hash and (not isinstance(expected, str) or len(expected) != 64):
        raise ValueError("Open this source revision before editing it.")
    if expected is not None and expected != digest:
        raise ValueError("The source changed. Reopen it before editing a copy.")
    return data, digest


def _page_index(command: dict, count: int) -> int:
    index = command.get("pageIndex")
    if type(index) is not int or not 0 <= index < count:
        raise ValueError("Choose an existing source page.")
    return index


def _validated_pdf(data: bytes, *, for_edit: bool = False) -> tuple[int, dict | None]:
    try:
        with pikepdf.open(BytesIO(data)) as pdf:
            if pdf.is_encrypted:
                raise ValueError("Encrypted PDFs cannot be edited as a copy.")
            root = pdf.Root
            if any(key in root for key in (Name("/Perms"), Name("/AcroForm"), Name("/StructTreeRoot"))):
                raise ValueError("Signed, form, or tagged PDFs cannot be edited as a copy.")
            mark_info = root.get(Name("/MarkInfo"))
            if mark_info is not None and bool(mark_info.get(Name("/Marked"), False)):
                raise ValueError("Tagged PDFs cannot be edited as a copy.")
            for page in pdf.pages:
                if Name("/StructParents") in page.obj:
                    raise ValueError("Tagged PDFs cannot be edited as a copy.")
                for annot in page.obj.get(Name("/Annots"), []):
                    if annot.get(Name("/Subtype")) == Name("/Widget"):
                        raise ValueError("Form or signature widgets cannot be edited as a copy.")
            for obj in pdf.objects:
                if isinstance(obj, (Dictionary, pikepdf.Stream)) and (
                        Name("/ByteRange") in obj or obj.get(Name("/Type")) == Name("/Sig")):
                    raise ValueError("Signed PDFs cannot be edited as a copy.")
            saved = session_store.read_session(pdf)
            if saved.get("found") and (saved.get("payload_intact") is not True or
                                       saved.get("geometry_matches") is False or
                                       (for_edit and saved.get("changed_evidence_page_ids"))):
                raise ValueError("This binder has damaged or changed review evidence. Resolve it before editing a copy.")
            return len(pdf.pages), read_edit_provenance(pdf)
    except pikepdf.PasswordError as exc:
        raise ValueError("Encrypted PDFs cannot be edited as a copy.") from exc


def _text_of(obj, textpage) -> str:
    size = raw.FPDFTextObj_GetText(obj, textpage, None, 0)
    if not size or size > 4096:
        return ""
    buffer = ctypes.create_string_buffer(size)
    copied = raw.FPDFTextObj_GetText(obj, textpage, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ushort)), size)
    if copied < 2 or copied > size or copied % 2:
        return ""
    return buffer.raw[:copied].decode("utf-16-le", errors="replace").rstrip("\x00")


def _rect(geom, bounds) -> list[float]:
    left, bottom, right, top = bounds
    corners = [user_to_visual(geom, x, y) for x, y in
               ((left, bottom), (right, bottom), (right, top), (left, top))]
    xs, ys = zip(*corners)
    return [round(min(xs), 5), round(min(ys), 5), round(max(xs), 5), round(max(ys), 5)]


def _font_kind(obj) -> str | None:
    font = obj.get_font()
    raw_name = font.get_base_name()
    name = raw_name.split("+")[-1]
    # An embedded subset deliberately named "ABCDEF+Helvetica" is not the
    # standard Helvetica face and may lack the glyph it claims to have.
    if raw_name in pdfium.PdfFont.STANDARD_FONTS and not font.is_embedded:
        return "standard"
    if name == "BitstreamVeraSans-Roman" and font.is_embedded:
        return "vera"
    return None


def _eligible(obj, geom) -> bool:
    try:
        matrix = obj.get_matrix()
        if not (abs(matrix.b) < .0001 and abs(matrix.c) < .0001 and
                abs(matrix.a - 1) < .0001 and abs(matrix.d - 1) < .0001):
            return False
        size = obj.get_font_size()
        if not (4 <= size <= 72 and math.isfinite(size)):
            return False
        if raw.FPDFTextObj_GetTextRenderMode(obj) != raw.FPDF_TEXTRENDERMODE_FILL:
            return False
        box = _rect(geom, obj.get_bounds())
        return (_font_kind(obj) is not None and all(math.isfinite(v) for v in box) and
                0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
    except (ValueError, RuntimeError):
        return False


def _objects(data: bytes, page_index: int, source_hash: str):
    with pikepdf.open(BytesIO(data)) as pdf:
        geom = page_geom(pdf.pages[page_index].obj)
    doc = pdfium.PdfDocument(data)
    page = doc[page_index]
    textpage = page.get_textpage()
    found = []
    try:
        candidates = []
        for ordinal, obj in enumerate(page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1)):
            if ordinal >= MAX_PAGE_TEXT_OBJECTS:
                raise ValueError("This page has too many individual text objects to edit safely.")
            value = _text_of(obj, textpage)
            if value.strip():
                candidates.append((value, obj.get_bounds()))
            if not value.strip() or len(value) > 256 or not _eligible(obj, geom):
                continue
            bounds = obj.get_bounds()
            rect = _rect(geom, bounds)
            identity = [source_hash, page_index, ordinal, value,
                        [round(v, 4) for v in bounds],
                        [round(v, 4) for v in obj.get_matrix().get()]]
            identifier = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
            found.append(({"id": identifier, "text": value, "rect": rect}, obj, bounds))
        complete = []
        for item, obj, bounds in found:
            center = (bounds[1] + bounds[3]) / 2
            height = bounds[3] - bounds[1]
            nearby = [(value, box) for value, box in candidates
                      if abs((box[1] + box[3]) / 2 - center) <=
                      .6 * max(height, box[3] - box[1])]
            nearby.sort(key=lambda pair: pair[1][0])
            item["row"] = " ".join(" ".join(value.split()) for value, _ in nearby)[:200] or item["text"]
            complete.append((item, obj))
    except Exception:
        textpage.close()
        doc.close()
        raise
    return doc, page, textpage, complete


def _png(data: bytes, page_index: int, rect: list[float] | None = None) -> str:
    with pdfium.PdfDocument(data) as doc:
        page = doc[page_index]
        width, height = page.get_size()
        scale = min(2.0, (1600 if rect else 1000) / max(width, height))
        image = page.render(scale=scale).to_pil().convert("RGB")
    if rect is not None:
        w, h = image.size
        left = max(0, int(rect[0] * w - max(30, .04 * w)))
        top = max(0, int(rect[1] * h - max(30, .05 * h)))
        right = min(w, int(rect[2] * w + max(30, .04 * w)))
        bottom = min(h, int(rect[3] * h + max(30, .05 * h)))
        image = image.crop((left, top, right, bottom))
    if max(image.size) > 1000:
        image.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
    for _ in range(4):
        output = BytesIO()
        image.save(output, format="PNG", optimize=True)
        if output.tell() <= 2_000_000:
            return base64.b64encode(output.getvalue()).decode("ascii")
        image.thumbnail((max(1, image.width // 2), max(1, image.height // 2)), Image.Resampling.LANCZOS)
    raise ValueError("The preview image is too large to return safely.")


def edit_copy_targets(command: dict) -> dict:
    data, digest = _source(command, False)
    count, provenance = _validated_pdf(data)
    index = _page_index(command, count)
    offset = command.get("targetOffset", 0)
    limit = command.get("targetLimit", 200)
    if type(offset) is not int or not 0 <= offset <= MAX_PAGE_TEXT_OBJECTS or type(limit) is not int or not 1 <= limit <= MAX_TARGETS:
        raise ValueError("Target page window is out of range.")
    doc, page, textpage, found = _objects(data, index, digest)
    try:
        targets = [item for item, _ in found[offset:offset + limit]]
        result = {"sha256": digest, "pageCount": count, "pageIndex": index,
                  "targets": targets, "targetCount": len(found),
                  "capped": offset + limit < len(found)}
        if result["capped"]:
            result["nextOffset"] = offset + len(targets)
        if command.get("includePageImage") is True:
            result["pageImage"] = _png(data, index)
        if provenance:
            result["provenance"] = provenance
            result["parentSha256"] = provenance["parentSha256"]
        return result
    finally:
        textpage.close()
        page.close()
        doc.close()


def _replacement(command: dict) -> str:
    operation = command.get("operation", "replace")
    if operation == "remove":
        if "replacement" in command:
            raise ValueError("Remove takes only a selected text target, without replacement text.")
        return ""
    if operation != "replace":
        raise ValueError("Choose Replace or Remove for this text edit.")
    value = command.get("replacement")
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_REPLACEMENT or
            value != value.strip() or any(ord(c) > 0xFFFF or
              unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value) or
            "\n" in value or "\r" in value):
        raise ValueError("Replacement must be 1–160 printable BMP characters on one line.")
    return value


def _new_text_object(doc, selected, replacement: str):
    kind = _font_kind(selected)
    font = selected.get_font()
    loaded_font = None
    if kind == "vera":
        font_file = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
        font_bytes = font_file.read_bytes()
        buffer = (ctypes.c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)
        loaded_font = raw.FPDFText_LoadFont(doc, buffer, len(font_bytes), raw.FPDF_FONT_TRUETYPE, 1)
        if not loaded_font:
            raise ValueError("The supported replacement font could not be loaded.")
        font = loaded_font
    elif kind != "standard":
        raise ValueError("This text object uses an unsupported font.")
    try:
        if kind == "standard":
            try:
                replacement.encode("cp1252")
            except UnicodeEncodeError as exc:
                raise ValueError("The standard font cannot draw this Unicode character.") from exc
        else:
            from reportlab.pdfbase.ttfonts import TTFont
            coverage = TTFont("LedgerEditCoverage", str(font_file)).face.charToGlyph
        for char in replacement:
            if char.isspace():
                continue
            if kind == "vera" and not coverage.get(ord(char)):
                raise ValueError(f"The replacement font has no glyph for U+{ord(char):04X}.")
            if not raw.FPDFFont_GetGlyphPath(font, ord(char), selected.get_font_size()):
                raise ValueError(f"The replacement font cannot draw U+{ord(char):04X}.")
        raw_obj = raw.FPDFPageObj_CreateTextObj(doc, font, selected.get_font_size())
        if not raw_obj:
            raise ValueError("PDFium could not create replacement text.")
        encoded = (replacement + "\0").encode("utf-16-le")
        wide = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
        if not raw.FPDFText_SetText(raw_obj, wide):
            raise ValueError("PDFium could not encode replacement text.")
        new_obj = pdfium.PdfObject(raw_obj, pdf=doc)
        new_obj.set_matrix(selected.get_matrix())
        color = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
        if not raw.FPDFPageObj_GetFillColor(selected, *[ctypes.byref(c) for c in color]):
            raise ValueError("Cannot preserve the text color.")
        if not raw.FPDFPageObj_SetFillColor(new_obj, *[c.value for c in color]):
            raise ValueError("Cannot set the replacement text color.")
        return new_obj
    finally:
        if loaded_font:
            raw.FPDFFont_Close(loaded_font)


def _annotation_counts(pdf) -> list[int]:
    return [len(page.obj.get(Name("/Annots"), [])) for page in pdf.pages]


def _dest_index(annot, page_map: dict) -> int | None:
    dest = annot.get(Name("/Dest"))
    action = annot.get(Name("/A"))
    if dest is None and action is not None and action.get(Name("/S")) == Name("/GoTo"):
        dest = action.get(Name("/D"))
    if not isinstance(dest, Array) or not dest:
        return None
    first = dest[0]
    if isinstance(first, int):
        return first
    return page_map.get(getattr(first, "objgen", None))


def _intersects(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _remove_stale_links(pdf, index: int, bounds) -> int:
    page_map = {page.obj.objgen: i for i, page in enumerate(pdf.pages)}
    removed = 0
    for page_index, page in enumerate(pdf.pages):
        annots = page.obj.get(Name("/Annots"))
        if annots is None:
            continue
        kept = Array()
        page_removed = 0
        for annot in annots:
            if annot.get(Name("/Subtype")) != Name("/Link"):
                kept.append(annot)
                continue
            name = str(annot.get(Name("/NM"), ""))
            if not name.startswith("wpt-tape-link-"):
                kept.append(annot)
                continue
            dest_index = _dest_index(annot, page_map)
            rect = annot.get(Name("/Rect"))
            touching = (page_index == index and isinstance(rect, Array) and len(rect) == 4 and
                        _intersects([float(v) for v in rect], bounds))
            if dest_index is None and not touching:
                raise ValueError("A tape evidence link has an unverifiable destination.")
            # Only LedgerPDF's generated tape-row evidence jumps are stale.
            # Ordinary URI and intra-document links retain their exact meaning.
            if dest_index == index or touching:
                removed += 1
                page_removed += 1
            else:
                kept.append(annot)
        if page_removed:
            page.obj[Name("/Annots")] = kept
    return removed


def _logical_tape_links(session: dict | None, index: int) -> int:
    if not isinstance(session, dict) or index >= len(session.get("pages", [])):
        return 0
    page_id = session["pages"][index].get("id")
    return sum(1 for tape in session.get("tapes", []) if isinstance(tape, dict)
               for entry in tape.get("entries", []) if isinstance(entry, dict)
               and isinstance(entry.get("source"), dict)
               and entry["source"].get("page") == page_id)


def _assert_no_annotation_over_target(source: bytes, index: int, bounds) -> None:
    with pikepdf.open(BytesIO(source)) as pdf:
        for annot in pdf.pages[index].obj.get(Name("/Annots"), []):
            rect = annot.get(Name("/Rect"))
            if not isinstance(rect, Array) or len(rect) != 4:
                raise ValueError("An annotation has unknown bounds; edit refused.")
            x0, y0, x1, y1 = map(float, rect)
            if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
                raise ValueError("An annotation has unknown bounds; edit refused.")
            if _intersects((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), bounds):
                raise ValueError("An annotation overlaps the selected or replacement text; edit refused.")


def _assert_no_page_clipping(source: bytes, index: int) -> None:
    with pikepdf.open(BytesIO(source)) as pdf:
        try:
            operators = pikepdf.parse_content_stream(pdf.pages[index])
            for operands, operator in operators:
                name = str(operator)
                if name in ("W", "W*") or (name == "Tr" and int(operands[0]) in (4, 5, 6, 7)):
                    raise ValueError("Page clipping could change this text's appearance; edit refused.")
                if name in ("BMC", "BDC", "DP", "MP"):
                    raise ValueError("This page uses marked or layered content; edit refused.")
                if name in ("gs", "k", "scn") or (
                        name == "cs" and str(operands[0]) not in ("/DeviceRGB", "/DeviceGray")):
                    raise ValueError("This page uses a color space or graphics state the editor cannot preserve.")
                if name in ("Tc", "Tw", "Ts", "Tz") and float(operands[0]) != (100 if name == "Tz" else 0):
                    raise ValueError("This page uses custom text spacing or positioning; edit refused.")
                if name == '"' and (float(operands[0]) != 0 or float(operands[1]) != 0):
                    raise ValueError("This page uses custom text spacing; edit refused.")
        except (pikepdf.PdfError, IndexError, TypeError, OverflowError) as exc:
            raise ValueError("The page content stream could not be safely inspected.") from exc


def _later_paint_bounds(page, selected) -> list[tuple[float, float, float, float]]:
    chosen_pointer = ctypes.addressof(selected.raw.contents)
    seen = False
    later = []
    for obj in page.get_objects(max_depth=1):
        pointer = ctypes.addressof(obj.raw.contents)
        if pointer == chosen_pointer:
            seen = True
            continue
        if seen:
            try:
                later.append(obj.get_bounds())
            except Exception as exc:
                raise ValueError("A later drawing object has unknown bounds; edit refused.") from exc
    if not seen:
        raise ValueError("The selected text object is no longer on this page.")
    return later


def _session_and_anchors(pdf):
    result = session_store.read_session(pdf)
    return result, (session_store._read_catalog_attachment(pdf), session_store._read_page_attachment(pdf))


def _merged_resources(original, generated) -> Dictionary:
    """Keep opaque original resources while admitting PDFium's new text font."""
    merged = Dictionary()
    if original is not None:
        for key, value in original.items():
            merged[key] = value
    if generated is not None:
        for key, value in generated.items():
            old = merged.get(key)
            if isinstance(old, Dictionary) and isinstance(value, Dictionary):
                nested = Dictionary()
                for name, item in old.items():
                    nested[name] = item
                for name, item in value.items():
                    nested[name] = item
                merged[key] = nested
            else:
                merged[key] = value
    return merged


def _effective_resources(page_obj):
    current = page_obj
    for _ in range(32):
        resources = current.get(Name("/Resources"))
        if resources is not None:
            return resources
        current = current.get(Name("/Parent"))
        if current is None:
            break
    return None


def _render_open_page(page) -> Image.Image:
    width, height = page.get_size()
    if not 0 < width <= 4000 or not 0 < height <= 4000:
        raise ValueError("This page geometry is outside the supported edit range.")
    return page.render(scale=min(2.0, 1400 / max(width, height))).to_pil().convert("RGB")


def _render_page(data: bytes, index: int) -> Image.Image:
    with pdfium.PdfDocument(data) as doc:
        return _render_open_page(doc[index])


def _verify_render_region(source: bytes, final: bytes, index: int,
                          before_rect: list[float], after_rect: list[float],
                          expected_render: Image.Image | None = None) -> None:
    before = _render_page(source, index)
    after = _render_page(final, index)
    if before.size != after.size:
        raise ValueError("The edited page changed its rendered dimensions.")
    if expected_render is not None and (expected_render.size != after.size or
            ImageChops.difference(expected_render, after).getbbox() is not None):
        raise ValueError("The saved page does not match the drawing with only the selected text removed.")
    delta = ImageChops.difference(before, after).getbbox()
    if delta is None:
        raise ValueError("The replacement did not visibly change the page.")
    width, height = before.size
    allowance = (max(0, int(min(before_rect[0], after_rect[0]) * width) - 8),
                 max(0, int(min(before_rect[1], after_rect[1]) * height) - 8),
                 min(width, int(max(before_rect[2], after_rect[2]) * width) + 8),
                 min(height, int(max(before_rect[3], after_rect[3]) * height) + 8))
    if not (allowance[0] <= delta[0] and allowance[1] <= delta[1] and
            delta[2] <= allowance[2] and delta[3] <= allowance[3]):
        raise ValueError("The PDF renderer changed content outside the selected text object.")


def _final_text_objects(data: bytes, index: int) -> list[tuple[str, list[float]]]:
    with pikepdf.open(BytesIO(data)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
    with pdfium.PdfDocument(data) as doc:
        page = doc[index]
        textpage = page.get_textpage()
        try:
            return [(" ".join(_text_of(obj, textpage).split()), _rect(geom, obj.get_bounds()))
                    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1)]
        finally:
            textpage.close()


def _verify_final_text(source: bytes, final: bytes, index: int,
                       before: str, after: str, after_rect: list[float]) -> None:
    original = _final_text_objects(source, index)
    saved = _final_text_objects(final, index)
    if not after:
        # PDFium enumerates top-level text objects in paint order. A removal
        # must leave the other runs, including duplicate text, in place.
        def close_rect(left, right):
            return all(abs(a - b) <= .0001 for a, b in zip(left, right))
        selected = [i for i, (value, rect) in enumerate(original)
                    if value == " ".join(before.split()) and close_rect(rect, after_rect)]
        if len(selected) != 1:
            raise ValueError("Cannot identify one printed text run at the selected bounds.")
        del original[selected[0]]
        if len(original) != len(saved) or any(a != b or not close_rect(ar, br)
                                               for (a, ar), (b, br) in zip(original, saved)):
            raise ValueError("Text removal changed another printed run or its position.")
        return
    counts = Counter(value for value, _ in original)
    old = " ".join(before.split())
    new = " ".join(after.split())
    counts[old] -= 1
    if counts[old] == 0:
        del counts[old]
    counts[new] += 1
    if Counter(value for value, _ in saved) != counts:
        raise ValueError("The final PDF lost or changed non-target text.")
    if not any(value == new and max(abs(a - b) for a, b in zip(rect, after_rect)) <= .005
               for value, rect in saved):
        raise ValueError("The final PDF did not place the replacement at the selected bounds.")


def _finish_pdf(source: bytes, changed: bytes, index: int, bounds,
                before_rect: list[float], after_rect: list[float], record: dict,
                *, empty_after_removal: bool, expected_render: Image.Image | None) -> tuple[bytes, int]:
    with pikepdf.open(BytesIO(source)) as output, pikepdf.open(BytesIO(changed)) as generated:
        if len(output.pages) != len(generated.pages) or _annotation_counts(output) != _annotation_counts(generated):
            raise ValueError("PDFium changed page or annotation structure; edit refused.")
        if session_store.page_geometry_fingerprint(output) != session_store.page_geometry_fingerprint(generated):
            raise ValueError("PDFium changed page geometry; edit refused.")
        prior, anchors = _session_and_anchors(output)
        # Copy only the regenerated page's native drawing streams and resources.
        # All original catalog entries, other pages, annotations, attachments,
        # bookmarks, and opaque resources stay on the original pikepdf document.
        generated_page = output.copy_foreign(generated.pages[index].obj)
        original_page = output.pages[index].obj
        if "/Contents" in generated_page:
            original_page[Name("/Contents")] = generated_page[Name("/Contents")]
        elif empty_after_removal:
            # PDFium omits Contents when the last drawing object is removed.
            del original_page[Name("/Contents")]
        else:
            raise ValueError("PDFium did not provide the edited page content.")
        if Name("/Thumb") in original_page:
            del original_page[Name("/Thumb")]
        generated_resources = _effective_resources(generated_page)
        if generated_resources is None and record["after"]:
            raise ValueError("PDFium did not provide the replacement page resources.")
        original_page[Name("/Resources")] = output.make_indirect(_merged_resources(
            _effective_resources(original_page), generated_resources))
        removed = _remove_stale_links(output, index, bounds)
        affected = max(removed, _logical_tape_links(prior.get("session"), index))
        write_edit_provenance(output, record)
        final = BytesIO()
        output.save(final)
        if final.tell() > MAX_SOURCE_BYTES:
            raise ValueError("The edited copy exceeds the supported 128 MiB file size.")
        data = final.getvalue()
    with pikepdf.open(BytesIO(data)) as reopened:
        if read_edit_provenance(reopened) != record:
            raise ValueError("The edit record did not survive saving.")
        saved, saved_anchors = _session_and_anchors(reopened)
        if saved_anchors != anchors or saved.get("found") != prior.get("found"):
            raise ValueError("The editable session did not survive saving.")
        if prior.get("found") and (saved.get("payload_intact") is not True or
                                   saved.get("session") != prior.get("session")):
            raise ValueError("The review record changed while saving.")
        if prior.get("found"):
            session = prior.get("session", {})
            linked = session_store._linked_page_ids(session)
            if index < len(session.get("pages", [])):
                page_id = session["pages"][index].get("id")
                if page_id in linked and page_id not in saved.get("changed_evidence_page_ids", []):
                    raise ValueError("The edited evidence page was not invalidated on reopen.")
    _verify_render_region(source, data, index, before_rect, after_rect, expected_render)
    _verify_final_text(source, data, index, record["before"], record["after"], after_rect)
    return data, affected


def _edit(command: dict, apply: bool) -> dict:
    source, digest = _source(command, True)
    count, _ = _validated_pdf(source, for_edit=True)
    index = _page_index(command, count)
    target_id = command.get("targetId")
    if not isinstance(target_id, str) or len(target_id) != 32:
        raise ValueError("Choose a current text target.")
    replacement = _replacement(command)
    doc, page, textpage, found = _objects(source, index, digest)
    try:
        chosen = next(((item, obj) for item, obj in found if item["id"] == target_id), None)
        if chosen is None:
            raise ValueError("This text target changed or is not editable. List targets again.")
        item, selected = chosen
        before = item["text"]
        if replacement == before:
            raise ValueError("Choose a replacement that changes the selected text.")
        old_bounds = selected.get_bounds()
        _assert_no_page_clipping(source, index)
        later_bounds = _later_paint_bounds(page, selected)
        new_obj = _new_text_object(doc, selected, replacement) if replacement else None
        textpage.close()
        textpage = None
        page.remove_obj(selected)
        selected.close()
        new_bounds = old_bounds
        if new_obj is not None:
            page.insert_obj(new_obj)
            new_bounds = new_obj.get_bounds()
        union = (min(old_bounds[0], new_bounds[0]), min(old_bounds[1], new_bounds[1]),
                 max(old_bounds[2], new_bounds[2]), max(old_bounds[3], new_bounds[3]))
        _assert_no_annotation_over_target(source, index, union)
        if (new_bounds[0] < old_bounds[0] - max(8, (old_bounds[2] - old_bounds[0]) * .2) or
                new_bounds[2] > old_bounds[2] + max(24, (old_bounds[2] - old_bounds[0]) * .4) or
                new_bounds[1] < old_bounds[1] - 6 or new_bounds[3] > old_bounds[3] + 6):
            raise ValueError("Replacement is too wide for this text target.")
        if any(_intersects(bounds, old_bounds) or _intersects(bounds, new_bounds)
               for bounds in later_bounds):
            raise ValueError("A later drawing object covers the selected text; edit refused.")
        with pikepdf.open(BytesIO(source)) as pdf:
            geom = page_geom(pdf.pages[index].obj)
        new_rect = _rect(geom, new_bounds)
        if any(not 0 <= v <= 1 for v in new_rect) or new_rect[0] >= new_rect[2] or new_rect[1] >= new_rect[3]:
            raise ValueError("Replacement would extend outside the visible page.")
        new_pointer = ctypes.addressof(new_obj.raw.contents) if new_obj is not None else None
        for other in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1):
            if ctypes.addressof(other.raw.contents) != new_pointer and _intersects(other.get_bounds(), new_bounds):
                raise ValueError("The text edit would overlap another printed text object.")
        # A crop around the edit cannot prove that a drawing underneath the
        # letters survived. Render the actual remaining objects before saving
        # and require the completed PDF to reproduce all of them.
        empty_after_removal = not replacement and raw.FPDFPage_CountObjects(page) == 0
        expected_render = _render_open_page(page) if not replacement else None
        page.gen_content()
        stream = BytesIO()
        doc.save(stream)
        changed = stream.getvalue()
    finally:
        if textpage is not None:
            textpage.close()
        page.close()
        doc.close()
    with pdfium.PdfDocument(source) as original_doc, pdfium.PdfDocument(changed) as edited_doc:
        def normalized(value: str) -> str:
            # PDFium's regeneration can remove an invisible trailing separator
            # from a neighboring text-showing object. Pixel bounds below still
            # require all visible non-target content to remain identical.
            return " ".join(value.split())

        def texts(document):
            pg = document[index]
            tp = pg.get_textpage()
            try:
                return Counter(normalized(_text_of(obj, tp)) for obj in
                               pg.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=1))
            finally:
                tp.close()
        expected = texts(original_doc)
        expected[normalized(before)] -= 1
        if expected[normalized(before)] == 0:
            del expected[normalized(before)]
        if replacement:
            expected[normalized(replacement)] += 1
        if texts(edited_doc) != expected:
            raise ValueError("The saved PDF text did not match the requested single-object edit.")
    actor = command.get("actor", "user")
    if actor not in ("user", "agent"):
        raise ValueError("Edit actor must be user or agent.")
    who = command.get("who")
    if who is not None and (not isinstance(who, str) or not who.strip() or len(who) > 80 or
                            any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in who)):
        raise ValueError("Edit attribution must be at most 80 printable characters.")
    record = {"parentSha256": digest, "pageIndex": index, "targetId": target_id,
              "before": before, "after": replacement, "actor": actor,
              "editedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if who:
        record["who"] = who
    with pikepdf.open(BytesIO(source)) as source_pdf:
        recovered = session_store.read_session(source_pdf)
        if recovered.get("found"):
            if index >= len(recovered["session"].get("pages", [])):
                raise ValueError("The editable binder page map is incomplete.")
            page_id = recovered["session"]["pages"][index]["id"]
            record["pageId"] = page_id
            record["evidenceRevisions"] = next_evidence_revisions(
                source_pdf, page_id, digest, target_id, record["editedAt"])
    final, affected = _finish_pdf(source, changed, index, old_bounds, item["rect"], new_rect, record,
                                  empty_after_removal=empty_after_removal, expected_render=expected_render)
    preview_id = sha256(json.dumps([digest, index, target_id, before, replacement, affected],
                                   separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview this edit again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index,
              "targetId": target_id, "before": before, "after": replacement,
              "rect": item["rect"], "previewId": preview_id,
              "affectedLinks": affected, "provenance": record}
    if not apply:
        crop = _rect(geom, union)
        result["beforeImage"] = _png(source, index, crop)
        result["afterImage"] = _png(final, index, crop)
        return result
    # The publisher runs this check after preparing the complete private file,
    # immediately before its exclusive, no-clobber publication.
    result["output"] = publish_new_pdf(command["output"], final,
                                       before_publish=lambda: require_current_snapshot(command["path"], digest))
    result["outputSha256"] = sha256(final).hexdigest()
    return result


def edit_copy_preview(command: dict) -> dict:
    return _edit(command, False)


def edit_copy_apply(command: dict) -> dict:
    return _edit(command, True)
