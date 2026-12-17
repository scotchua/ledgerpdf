"""Conservative move of one page-image occurrence in a new PDF copy.

Only the translation of one explicit, isolated ``q cm Do Q`` placement on an
upright page with default user units changes. The shared image XObject, its
pixels, every other operator and every resource stay byte-identical. The old
and new footprints must be clear of all other ink and annotations, and the
rendered page may change only inside those two footprints.
"""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
import math
import unicodedata

import pikepdf
from pikepdf import Array, Name, Operator
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import Image, ImageChops

from .edit_copy import (
    _effective_resources, _intersects, _page_index, _png, _rect, _remove_stale_links, _render_page,
    _session_and_anchors, _source, _validated_pdf, read_edit_provenance,
    write_edit_provenance,
)
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf, require_current_snapshot
from .geometry import page_geom


MAX_MOVE_PT = Decimal("1440")
CLEARANCE_PT = 3.0
_REPLACEMENT_FIELDS = ("replacementPath", "replacementId", "expectedReplacementSha256")
_HUNDREDTH = Decimal("0.01")


def _offset(command: dict, key: str) -> Decimal:
    if key not in command:
        raise ValueError("A move needs both dxPt and dyPt in displayed page points.")
    value = command[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number of displayed page points.")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{key} must be a finite number of points.")
    try:
        number = Decimal(value) if isinstance(value, int) else Decimal(repr(value))
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ValueError(f"{key} must be a finite number of points.") from exc
    if not number.is_finite():
        raise ValueError(f"{key} must be a finite number of points.")
    if abs(number) > MAX_MOVE_PT:
        raise ValueError(f"{key} must be at most 1440 points in either direction.")
    if number != number.quantize(_HUNDREDTH):
        raise ValueError(f"{key} allows at most two decimal places.")
    number = number.quantize(_HUNDREDTH)
    return Decimal("0.00") if number.is_zero() else number


def move_offsets(command: dict) -> tuple[Decimal, Decimal]:
    """Validate the opt-in move fields before any file is read."""
    if command.get("operation") != "move":
        raise ValueError("Unsupported image edit operation.")
    mixed = [key for key in _REPLACEMENT_FIELDS if key in command]
    if mixed:
        raise ValueError("A move cannot include replacement image fields (" + ", ".join(mixed) + ").")
    if "scalePct" in command:
        raise ValueError("scalePct applies only to operation 'resize'.")
    dx, dy = _offset(command, "dxPt"), _offset(command, "dyPt")
    if dx.is_zero() and dy.is_zero():
        raise ValueError("Move the image by a nonzero distance.")
    return dx, dy


def _number(value) -> Decimal:
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        number = Decimal(repr(value))
    else:
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            number = Decimal(repr(float(value)))
    if not number.is_finite():
        raise ValueError
    return number


def _plain(number: Decimal) -> Decimal:
    # Fixed notation only; a PDF real may not use an exponent.
    return Decimal(format(number, "f"))


def _actor(command: dict) -> tuple[str, str | None]:
    actor = command.get("actor", "user")
    if actor not in ("user", "agent"):
        raise ValueError("Edit actor must be user or agent.")
    who = command.get("who")
    if who is not None and (not isinstance(who, str) or not who.strip() or len(who) > 80 or
                            any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in who)):
        raise ValueError("Edit attribution must be at most 80 printable characters.")
    return actor, who


def _box(value) -> tuple[float, float, float, float]:
    if not isinstance(value, Array) or len(value) != 4:
        raise ValueError
    box = tuple(float(v) for v in value)
    if not all(math.isfinite(v) for v in box) or not (box[0] < box[2] and box[1] < box[3]):
        raise ValueError
    return box


def _upright_page(pdf: pikepdf.Pdf, index: int, verb: str = "move"):
    """Return geometry for an upright, default-unit page whose boxes are its own.

    ``verb`` only words refusals ("move" or "resize"); the gate is identical.
    """
    page_obj = pdf.pages[index].obj
    try:
        if Name("/MediaBox") not in page_obj:
            raise ValueError("inherited")
        parent, hops = page_obj.get(Name("/Parent")), 0
        while parent is not None and hops < 32:
            for key in ("/Rotate", "/CropBox"):
                if Name(key) in parent and Name(key) not in page_obj:
                    raise ValueError("inherited")
            parent, hops = parent.get(Name("/Parent")), hops + 1
        rotate = page_obj.get(Name("/Rotate"), 0)
        if isinstance(rotate, bool) or int(rotate) % 360 != 0:
            raise ValueError("rotated")
        unit = page_obj.get(Name("/UserUnit"))
        if unit is not None and float(unit) != 1.0:
            raise ValueError("unit")
        media = _box(page_obj[Name("/MediaBox")])
        crop = _box(page_obj[Name("/CropBox")]) if Name("/CropBox") in page_obj else media
        if not (media[0] <= crop[0] and media[1] <= crop[1] and crop[2] <= media[2] and crop[3] <= media[3]):
            raise ValueError("crop")
        geom = page_geom(page_obj)
    except ValueError as exc:
        reason = str(exc)
        if reason == "rotated":
            raise ValueError(f"Image {verb}s are limited to upright pages; this page is rotated.") from exc
        if reason == "unit":
            raise ValueError(f"Image {verb}s are limited to pages with the default user unit.") from exc
        raise ValueError(f"This page's geometry is inherited, irregular, or outside its media; {verb} refused.") from exc
    except (TypeError, KeyError, OverflowError, AttributeError) as exc:
        raise ValueError(f"This page's geometry could not be verified; {verb} refused.") from exc
    if geom.rotate != 0 or tuple(geom.crop) != crop:
        raise ValueError(f"This page's geometry could not be verified; {verb} refused.")
    return geom, media


def _isolated_placement(instructions, position: int, name, verb: str = "move"):
    """The q/cm/Do/Q operators around ``position`` at depth zero, or refusal."""
    refuse = ValueError(f"Only an explicit, isolated q cm Do Q image placement can be {verb}d.")
    if position < 2 or position + 1 >= len(instructions):
        raise refuse
    window = instructions[position - 2:position + 2]
    if [str(getattr(item, "operator", "")) for item in window] != ["q", "cm", "Do", "Q"]:
        raise refuse
    if list(window[0].operands) or list(window[3].operands) or list(window[2].operands) != [name]:
        raise refuse
    depth, in_text = 0, False
    for item in instructions[:position - 2]:
        operator = str(getattr(item, "operator", ""))
        if operator == "q":
            depth += 1
        elif operator == "Q":
            depth -= 1
        elif operator == "BT":
            in_text = True
        elif operator == "ET":
            in_text = False
        elif operator == "cm" and depth == 0:
            try:
                matrix = tuple(float(_number(v)) for v in item.operands)
            except (ValueError, TypeError, InvalidOperation) as exc:
                raise ValueError("The page drawing transform is invalid.") from exc
            if matrix != (1.0, 0.0, 0.0, 1.0, 0.0, 0.0):
                raise ValueError(f"This image inherits a page transform; {verb} refused.")
    if depth != 0 or in_text:
        raise ValueError(f"This image is nested inside another drawing state; {verb} refused.")
    operands = list(window[1].operands)
    try:
        numbers = [_number(v) for v in operands]
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise ValueError("The image placement transform is invalid.") from exc
    if len(numbers) != 6 or not (numbers[0] > 0 and numbers[3] > 0 and
                                 numbers[1].is_zero() and numbers[2].is_zero()):
        raise ValueError(f"Only an upright, unskewed, unflipped image placement can be {verb}d.")
    return operands, numbers


def _signature(page, verb: str = "move") -> list[tuple]:
    signature = []
    for obj in page.get_objects(max_depth=1):
        kind = raw.FPDFPageObj_GetType(obj)
        try:
            bounds = tuple(float(v) for v in obj.get_bounds())
            matrix = tuple(float(v) for v in obj.get_matrix().get()) if kind == raw.FPDF_PAGEOBJ_IMAGE else None
        except Exception as exc:
            raise ValueError(f"A drawing object has unknown bounds; {verb} refused.") from exc
        if not all(math.isfinite(v) for v in bounds):
            raise ValueError(f"A drawing object has unknown bounds; {verb} refused.")
        signature.append((kind, bounds, matrix, ctypes.addressof(obj.raw.contents)))
    return signature


def _grown(bounds, amount: float):
    return (bounds[0] - amount, bounds[1] - amount, bounds[2] + amount, bounds[3] + amount)


def _assert_no_annotations(pdf: pikepdf.Pdf, index: int, footprints, verb: str = "move") -> None:
    for annot in pdf.pages[index].obj.get(Name("/Annots"), []):
        rect = annot.get(Name("/Rect"))
        try:
            x0, y0, x1, y1 = (float(v) for v in rect)
        except (TypeError, ValueError):
            raise ValueError(f"An annotation has unknown bounds; {verb} refused.") from None
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
            raise ValueError(f"An annotation has unknown bounds; {verb} refused.")
        box = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if any(_intersects(box, footprint) for footprint in footprints):
            raise ValueError(f"An annotation overlaps the image's current or new position; {verb} refused.")


def _content_bytes(page_obj, verb: str = "move") -> bytes:
    contents = page_obj.get(Name("/Contents"))
    try:
        if contents is None:
            return b""
        if isinstance(contents, pikepdf.Stream):
            return contents.read_bytes()
        if isinstance(contents, Array):
            return b"\n".join(part.read_bytes() for part in contents)
    except pikepdf.PdfError as exc:
        raise ValueError(f"Page contents could not be compared; {verb} refused.") from exc
    raise ValueError(f"Page contents are malformed; {verb} refused.")


_IMAGE_KEYS = ("/Subtype", "/Width", "/Height", "/ColorSpace", "/BitsPerComponent", "/Filter")


def _scalar(value) -> str:
    if isinstance(value, Name) or (isinstance(value, int) and not isinstance(value, bool)):
        return str(value)
    return type(value).__name__


def _resource_fingerprint(resources, verb: str = "move") -> str:
    """Names, image bytes and image essentials; object numbers may be renumbered on save."""
    if resources is None:
        return "none"
    parts = []
    try:
        for category in sorted(str(key) for key in resources.keys()):
            entry = resources[Name(category)]
            if isinstance(entry, pikepdf.Dictionary) and category == "/XObject":
                for key in sorted(str(k) for k in entry.keys()):
                    item = entry[Name(key)]
                    if isinstance(item, pikepdf.Stream):
                        keys = sorted(str(k) for k in item.keys() if str(k) != "/Length")
                        essentials = [_scalar(item.get(Name(k))) for k in _IMAGE_KEYS]
                        parts.append([category, key, sha256(item.read_raw_bytes()).hexdigest(),
                                      keys, essentials])
                    else:
                        parts.append([category, key, "not-stream"])
            elif isinstance(entry, pikepdf.Dictionary):
                parts.append([category, sorted(str(k) for k in entry.keys())])
            else:
                parts.append([category, type(entry).__name__])
    except pikepdf.PdfError as exc:
        raise ValueError(f"Page resources could not be compared; {verb} refused.") from exc
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _pdf_fingerprint(pdf: pikepdf.Pdf, index: int, verb: str = "move") -> list:
    result = []
    for number, page in enumerate(pdf.pages):
        keys = sorted(str(k) for k in page.obj.keys())
        contents = "" if number == index else sha256(_content_bytes(page.obj, verb)).hexdigest()
        result.append([keys, contents, _resource_fingerprint(_effective_resources(page.obj), verb),
                       len(page.obj.get(Name("/Annots"), []))])
    return result


def _pixel_box(rect, size, margin: int):
    width, height = size
    return (max(0, math.floor(rect[0] * width) - margin), max(0, math.floor(rect[1] * height) - margin),
            min(width, math.ceil(rect[2] * width) + margin), min(height, math.ceil(rect[3] * height) + margin))


def _ink(image: Image.Image) -> Image.Image:
    red, green, blue = ImageChops.difference(image, Image.new("RGB", image.size, (255, 255, 255))).split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v else 0)


def _region(size, include, exclude=()) -> Image.Image:
    mask = Image.new("L", size, 0)
    for box in include:
        mask.paste(255, box)
    for box in exclude:
        mask.paste(0, box)
    return mask


def _verify_pixels(source: bytes, final: bytes, index: int, geom, old_rect, new_rect) -> None:
    before = _render_page(source, index)
    after = _render_page(final, index)
    if before.size != after.size:
        raise ValueError("The moved page changed its rendered dimensions.")
    margin = max(2, math.ceil(2 * before.size[0] / geom.crop_w))
    old_box = _pixel_box(old_rect, before.size, margin)
    new_box = _pixel_box(new_rect, before.size, margin)
    before_ink, after_ink = _ink(before), _ink(after)
    if ImageChops.multiply(before_ink, _region(before.size, [old_box])).getbbox() is None:
        raise ValueError("The selected image is not visibly printed; move refused.")
    if ImageChops.multiply(before_ink, _region(before.size, [new_box], [old_box])).getbbox() is not None:
        raise ValueError("The destination is not blank on the rendered page; move refused.")
    if ImageChops.multiply(after_ink, _region(after.size, [old_box], [new_box])).getbbox() is not None:
        raise ValueError("Moving the image would expose other page content; move refused.")
    if ImageChops.multiply(after_ink, _region(after.size, [new_box])).getbbox() is None:
        raise ValueError("The moved image is not visibly printed at its destination.")
    changed = ImageChops.difference(before, after).getbbox()
    if changed is None:
        raise ValueError("The move did not visibly change the page; choose a larger distance.")
    red, green, blue = ImageChops.difference(before, after).split()
    delta = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v else 0)
    if ImageChops.multiply(delta, _region(before.size, [(0, 0, *before.size)], [old_box, new_box])).getbbox():
        raise ValueError("The PDF renderer changed pixels outside the image's old and new footprints.")


def move_image(command: dict, apply: bool) -> dict:
    # Local import: image_copy dispatches here and owns target identity.
    from .image_copy import _page_draws, _targets

    dx, dy = move_offsets(command)
    actor, who = _actor(command)
    source, digest = _source(command, True)
    count, _ = _validated_pdf(source, for_edit=True)
    index = _page_index(command, count)
    target_id = command.get("targetId")
    if not isinstance(target_id, str) or len(target_id) != 32:
        raise ValueError("Choose a current image target.")
    with pikepdf.open(BytesIO(source)) as pdf:
        prior, anchors = _session_and_anchors(pdf)
        if prior.get("found") or any(anchor is not None for anchor in anchors):
            raise ValueError("Image moves are not available in editable binders yet. Move it in an ordinary PDF copy.")
        if pdf.Root.get(Name("/OCProperties")) is not None:
            raise ValueError("This PDF has optional content layers; move refused.")
        geom, media = _upright_page(pdf, index)
    doc, page, found = _targets(source, digest, index)
    try:
        if page.get_rotation() != 0:
            raise ValueError("Image moves are limited to upright pages; this page is rotated.")
        width, height = page.get_size()
        if abs(width - geom.crop_w) > .01 or abs(height - geom.crop_h) > .01:
            raise ValueError("The renderer and page geometry disagree; move refused.")
        chosen = next((entry for entry in found if entry[0]["id"] == target_id), None)
        if chosen is None:
            raise ValueError("This image target changed or is not movable. List targets again.")
        item, position, name, bounds, selected = chosen
        bounds = tuple(float(v) for v in bounds)
        signature = _signature(page)
        pointer = ctypes.addressof(selected.raw.contents)
        ordinals = [i for i, entry in enumerate(signature) if entry[3] == pointer]
        if len(ordinals) != 1:
            raise ValueError("The selected image is no longer on this page.")
        ordinal = ordinals[0]
    finally:
        page.close()
        doc.close()
    fdx, fdy = float(dx), float(dy)
    moved = (bounds[0] + fdx, bounds[1] - fdy, bounds[2] + fdx, bounds[3] - fdy)
    crop = geom.crop
    if not (crop[0] <= moved[0] and crop[1] <= moved[1] and moved[2] <= crop[2] and moved[3] <= crop[3] and
            media[0] <= moved[0] and media[1] <= moved[1] and moved[2] <= media[2] and moved[3] <= media[3]):
        raise ValueError("The moved image would leave the visible page; choose a smaller distance.")
    footprints = (_grown(bounds, CLEARANCE_PT), _grown(moved, CLEARANCE_PT))
    for i, (_, other, _, _) in enumerate(signature):
        if i != ordinal and any(_intersects(other, footprint) for footprint in footprints):
            raise ValueError("Other page ink overlaps or sits beside the image's current or new position; move refused.")
    moved_rect = _rect(geom, moved)
    if not (all(math.isfinite(v) for v in moved_rect) and
            0 <= moved_rect[0] < moved_rect[2] <= 1 and 0 <= moved_rect[1] < moved_rect[3] <= 1):
        raise ValueError("The moved image would leave the visible page; choose a smaller distance.")

    with pikepdf.open(BytesIO(source)) as pdf:
        _assert_no_annotations(pdf, index, footprints)
        instructions, _, _ = _page_draws(pdf, index)
        if position >= len(instructions) or list(instructions[position].operands) != [name]:
            raise ValueError("The image occurrence changed during selection.")
        operands, numbers = _isolated_placement(instructions, position, name)
        if any(abs(float(a) - b) > .01 for a, b in zip(numbers[4:], bounds[:2])):
            raise ValueError("The renderer and page instructions disagree on image placement.")
        if _remove_stale_links(pdf, index, footprints[0]) or _remove_stale_links(pdf, index, footprints[1]):
            raise ValueError("LedgerPDF tape evidence links point at this page; move refused.")
        before_parts = [pikepdf.unparse_content_stream([entry]) for entry in instructions]
        before_fingerprint = _pdf_fingerprint(pdf, index)
        new_e, new_f = _plain(numbers[4] + dx), _plain(numbers[5] - dy)
        instructions[position - 1] = pikepdf.ContentStreamInstruction(
            [*operands[:4], new_e, new_f], Operator("cm"))
        page_obj = pdf.pages[index].obj
        page_obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        record = {"parentSha256": digest, "pageIndex": index, "targetId": target_id,
                  "before": "page image", "after": "moved image", "actor": actor,
                  "editedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "kind": "image"}
        if who:
            record["who"] = who
        write_edit_provenance(pdf, record)
        output = BytesIO()
        # Keep every existing stream's raw bytes and /Filter chain as-is. Default
        # save decodes and recompresses (e.g. ReportLab Flate+ASCII85 images),
        # which would break the raw-byte resource fingerprint check below.
        pdf.save(output, stream_decode_level=pikepdf.StreamDecodeLevel.none, compress_streams=False)
        if output.tell() > MAX_SOURCE_BYTES:
            raise ValueError("The edited copy exceeds the supported 128 MiB file size.")
        final = output.getvalue()

    with pikepdf.open(BytesIO(final)) as reopened:
        if read_edit_provenance(reopened) != record:
            raise ValueError("The image move record did not survive saving.")
        saved, saved_anchors = _session_and_anchors(reopened)
        if saved.get("found") or saved_anchors != anchors:
            raise ValueError("The moved copy gained unexpected review data.")
        if len(reopened.pages) != count or _pdf_fingerprint(reopened, index) != before_fingerprint:
            raise ValueError("The move changed another page, resource or annotation.")
        try:
            after_instructions = list(pikepdf.parse_content_stream(reopened.pages[index]))
        except (pikepdf.PdfError, TypeError, ValueError) as exc:
            raise ValueError("The moved page could not be reinspected.") from exc
        if len(after_instructions) != len(before_parts):
            raise ValueError("The move changed other drawing instructions.")
        for number, entry in enumerate(after_instructions):
            if number != position - 1 and pikepdf.unparse_content_stream([entry]) != before_parts[number]:
                raise ValueError("The move changed other drawing instructions.")
        changed = after_instructions[position - 1]
        try:
            saved_numbers = [_number(v) for v in changed.operands]
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise ValueError("The moved placement did not survive saving.") from exc
        if str(changed.operator) != "cm" or saved_numbers != [*numbers[:4], new_e, new_f]:
            raise ValueError("The moved placement did not survive saving.")

    expected_matrix = (float(numbers[0]), 0.0, 0.0, float(numbers[3]), float(new_e), float(new_f))
    with pdfium.PdfDocument(final) as doc_after:
        page_after = doc_after[index]
        after_signature = _signature(page_after)
    if len(after_signature) != len(signature):
        raise ValueError("The move changed the page's drawing objects.")
    for i, (before_entry, after_entry) in enumerate(zip(signature, after_signature)):
        if before_entry[0] != after_entry[0]:
            raise ValueError("The move changed the page's drawing objects.")
        want_bounds = moved if i == ordinal else before_entry[1]
        want_matrix = expected_matrix if i == ordinal else before_entry[2]
        if any(abs(a - b) > .01 for a, b in zip(want_bounds, after_entry[1])) or (
                want_matrix is not None and
                any(abs(a - b) > .01 for a, b in zip(want_matrix, after_entry[2]))):
            raise ValueError("The renderer did not measure the image at its intended position, "
                             "or another object moved." if i == ordinal else
                             "The move changed another drawing object.")
    _verify_pixels(source, final, index, geom, item["rect"], moved_rect)

    dx_text, dy_text = format(dx, "f"), format(dy, "f")
    preview_id = sha256(json.dumps(["image-move", digest, index, target_id, dx_text, dy_text],
                                   separators=(",", ":")).encode()).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview the image move again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index,
              "targetId": target_id, "operation": "move", "dxPt": fdx, "dyPt": fdy,
              "rect": item["rect"], "movedRect": moved_rect,
              "before": record["before"], "after": record["after"],
              "previewId": preview_id, "affectedLinks": 0, "provenance": record}
    if command.get("includeImages") is True:
        result["beforeImage"] = _png(source, index)
        result["afterImage"] = _png(final, index)
    if apply:
        result["output"] = publish_new_pdf(command["output"], final,
            before_publish=lambda: require_current_snapshot(command["path"], digest))
        result["outputSha256"] = sha256(final).hexdigest()
    return result
