"""Conservative one-occurrence page-image replacement in a new PDF copy.

Only simple, opaque, page-level RGB image draws are eligible. The selected Do
operator is rebound to a private image resource; the original XObject and all
of its other uses remain untouched. This is an edit, not a redaction.

The opt-in ``operation: 'move'`` translates one isolated occurrence instead;
see image_move for its narrower admission rules. The separate opt-in
``operation: 'resize'`` scales one such occurrence about its fixed center;
see image_resize, which reuses the same gates.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import stat
import unicodedata

import pikepdf
from pikepdf import Dictionary, Name, Operator
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import Image

from . import session_store
from .edit_copy import (
    MAX_PAGE_TEXT_OBJECTS, MAX_TARGETS,
    _assert_no_annotation_over_target, _effective_resources,
    _final_text_objects, _intersects, _later_paint_bounds,
    _logical_tape_links, _page_index, _png, _rect, _remove_stale_links,
    _session_and_anchors, _source, _validated_pdf, _verify_render_region,
    next_evidence_revisions, read_edit_provenance, write_edit_provenance,
)
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf, require_current_snapshot
from .geometry import page_geom


MAX_PNG_BYTES = 16 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGE_SIDE = 8192
_UNSAFE_OPERATORS = {"W", "W*", "gs", "sh", "BMC", "BDC", "DP", "MP", "BX", "EX"}


def _png_snapshot(path: str, expected: str | None, required: bool) -> tuple[bytes, str, int, int, bytes]:
    if not isinstance(path, str) or not path or Path(path).suffix.lower() != ".png":
        raise ValueError("Choose a static RGB PNG replacement.")
    if required and not _sha_ok(expected):
        raise ValueError("Reopen the replacement PNG before applying this edit.")
    target = Path(path).absolute()
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(target, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PNG_BYTES:
            raise ValueError("Choose a regular PNG no larger than 16 MiB.")
        data = stream.read(info.st_size + 1)
        after = os.fstat(stream.fileno())
        if len(data) != info.st_size or after.st_mtime_ns != info.st_mtime_ns or after.st_size != info.st_size:
            raise ValueError("The PNG changed while it was being read. Preview again.")
    digest = sha256(data).hexdigest()
    if expected is not None and expected != digest:
        raise ValueError("The replacement PNG changed. Preview again.")
    # Pillow may present a 16-bit RGB PNG as mode RGB after down-conversion.
    # Require the actual PNG IHDR to declare 8-bit truecolor (type 2).
    if (len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or
            data[12:16] != b"IHDR" or data[24:26] != b"\x08\x02"):
        raise ValueError("Replacement must be an actual 8-bit RGB PNG.")
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if (image.format != "PNG" or image.mode != "RGB" or
                    int(getattr(image, "n_frames", 1)) != 1 or
                    not 0 < width <= MAX_IMAGE_SIDE or not 0 < height <= MAX_IMAGE_SIDE or
                    width * height > MAX_IMAGE_PIXELS or
                    "transparency" in image.info or "icc_profile" in image.info):
                raise ValueError("Replacement must be one opaque 8-bit RGB PNG within the image limit.")
            image.load()
            rgb = image.tobytes()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The replacement PNG cannot be decoded safely.") from exc
    if len(rgb) != width * height * 3:
        raise ValueError("Replacement PNG pixels could not be verified.")
    return data, digest, width, height, rgb


def _sha_ok(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _require_png_current(path: str, digest: str) -> None:
    if _png_snapshot(path, digest, True)[1] != digest:
        raise ValueError("The replacement PNG changed. Preview again.")


def _source_image(resource) -> tuple[int, int] | None:
    if not isinstance(resource, pikepdf.Stream) or resource.get(Name("/Subtype")) != Name("/Image"):
        return None
    try:
        bits = int(resource.get(Name("/BitsPerComponent"), 0))
    except (TypeError, ValueError, OverflowError):
        return None
    if resource.get(Name("/ColorSpace")) != Name("/DeviceRGB") or bits != 8:
        return None
    if any(key in resource for key in (Name("/SMask"), Name("/Mask"), Name("/SMaskInData"),
                                       Name("/ImageMask"), Name("/Alternates"), Name("/OPI"),
                                       Name("/OC"), Name("/Intent"))):
        return None
    if bool(resource.get(Name("/Interpolate"), False)):
        return None
    if Name("/Decode") in resource and list(resource[Name("/Decode")]) != [0, 1, 0, 1, 0, 1]:
        return None
    try:
        width, height = int(resource[Name("/Width")]), int(resource[Name("/Height")])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (not 0 < width <= MAX_IMAGE_SIDE or not 0 < height <= MAX_IMAGE_SIDE or
            width * height > MAX_IMAGE_PIXELS):
        return None
    return width, height


def _page_draws(pdf: pikepdf.Pdf, index: int):
    page = pdf.pages[index].obj
    if Name("/Group") in page or Name("/Metadata") in page:
        raise ValueError("This page has layered or opaque drawing metadata; image edit refused.")
    resources = _effective_resources(page)
    xobjects = resources.get(Name("/XObject")) if resources is not None else None
    if xobjects is None:
        xobjects = Dictionary()
    elif not isinstance(xobjects, Dictionary):
        raise ValueError("The page's image resources are malformed.")
    try:
        instructions = list(pikepdf.parse_content_stream(pdf.pages[index]))
    except (pikepdf.PdfError, TypeError, ValueError) as exc:
        raise ValueError("The page drawing instructions could not be inspected.") from exc
    if len(instructions) > 20_000:
        raise ValueError("This page has too many drawing instructions to edit safely.")
    if not any(str(getattr(item, "operator", "")) == "Do" for item in instructions):
        return instructions, resources, []
    draws = []
    depth = 0
    transforms = [(0, None)]
    for position, instruction in enumerate(instructions):
        operator = str(getattr(instruction, "operator", ""))
        operands = getattr(instruction, "operands", ())
        if operator in _UNSAFE_OPERATORS or not operator:
            raise ValueError("This page uses clipping, layers, or a drawing state this image editor cannot verify.")
        if operator == "Tr" and operands and int(operands[0]) in (4, 5, 6, 7):
            raise ValueError("Text clipping on this page makes image editing unsafe.")
        if operator == "q":
            depth += 1
            transforms.append(transforms[-1])
        elif operator == "Q":
            if depth == 0:
                raise ValueError("The page drawing state is unbalanced.")
            transforms.pop()
            depth -= 1
        elif operator == "cm":
            if len(operands) != 6 or not all(math.isfinite(float(v)) for v in operands):
                raise ValueError("The page image transform is invalid.")
            matrix = tuple(float(v) for v in operands)
            if matrix != (1.0, 0.0, 0.0, 1.0, 0.0, 0.0):
                transforms[-1] = (transforms[-1][0] + 1, matrix)
        elif operator == "Do":
            if len(operands) != 1 or operands[0] not in xobjects:
                raise ValueError("A page image resource could not be resolved.")
            resource = xobjects[operands[0]]
            if resource.get(Name("/Subtype")) == Name("/Form"):
                raise ValueError("Nested Form images cannot be edited as a single page occurrence.")
            if resource.get(Name("/Subtype")) != Name("/Image"):
                raise ValueError("An unsupported page XObject is present.")
            draws.append((position, operands[0], _source_image(resource), *transforms[-1]))
    if depth:
        raise ValueError("The page drawing state is unbalanced.")
    if len(draws) > MAX_PAGE_TEXT_OBJECTS:
        raise ValueError("This page has too many image occurrences to edit safely.")
    return instructions, resources, draws


def _targets(data: bytes, digest: str, index: int):
    with pikepdf.open(BytesIO(data)) as pdf:
        geom = page_geom(pdf.pages[index].obj)
        _, _, draws = _page_draws(pdf, index)
    doc = pdfium.PdfDocument(data)
    page = doc[index]
    try:
        objects = list(page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=1))
        if len(objects) != len(draws):
            raise ValueError("The renderer and page instructions disagree on image occurrences.")
        result = []
        for ordinal, ((position, name, dimensions, transform_count, drawn_matrix), obj) in enumerate(zip(draws, objects)):
            if dimensions is None or transform_count != 1 or drawn_matrix is None:
                continue
            matrix = obj.get_matrix()
            if not (math.isfinite(matrix.a) and math.isfinite(matrix.d) and
                    matrix.a > 0 and matrix.d > 0 and
                    abs(matrix.b) < .0001 and abs(matrix.c) < .0001):
                continue
            bounds = obj.get_bounds()
            if (any(abs(a - b) > .01 for a, b in zip(matrix.get(), drawn_matrix)) or
                    any(abs(a - b) > .01 for a, b in zip(bounds,
                        (drawn_matrix[4], drawn_matrix[5],
                         drawn_matrix[4] + drawn_matrix[0], drawn_matrix[5] + drawn_matrix[3])))):
                raise ValueError("The renderer and page instructions disagree on image placement.")
            rect = _rect(geom, bounds)
            if not (all(math.isfinite(v) for v in rect) and
                    0 <= rect[0] < rect[2] <= 1 and 0 <= rect[1] < rect[3] <= 1):
                continue
            identity = [digest, index, ordinal, position, str(name), dimensions,
                        [round(v, 4) for v in bounds],
                        [round(v, 4) for v in matrix.get()]]
            identifier = sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:32]
            result.append(({"id": identifier, "rect": rect,
                            "width": dimensions[0], "height": dimensions[1]},
                           position, name, bounds, obj))
        return doc, page, result
    except Exception:
        page.close()
        doc.close()
        raise


def _visible_page_size(data: bytes, index: int, page) -> dict:
    """Visible page width and height in PDF points, only where a move uses the same geometry.

    Mirrors image_move: an upright page with the default user unit whose own crop
    box sits inside its media box, measured identically by the renderer. Anything
    else (rotated, scaled, inherited or disagreeing geometry) omits both sizes.
    """
    from .image_move import _upright_page

    try:
        with pikepdf.open(BytesIO(data)) as pdf:
            geom, _ = _upright_page(pdf, index)
        if page.get_rotation() != 0:
            return {}
        width, height = (float(v) for v in page.get_size())
    except (ValueError, TypeError, OverflowError, pikepdf.PdfError, pdfium.PdfiumError):
        return {}
    crop_w, crop_h = float(geom.crop_w), float(geom.crop_h)
    if not all(math.isfinite(v) and v > 0 for v in (crop_w, crop_h, width, height)):
        return {}
    if abs(width - crop_w) > .01 or abs(height - crop_h) > .01:
        return {}
    return {"pageWidthPt": crop_w, "pageHeightPt": crop_h}


def image_copy_targets(command: dict) -> dict:
    data, digest = _source(command, False)
    count, provenance = _validated_pdf(data)
    index = _page_index(command, count)
    offset, limit = command.get("targetOffset", 0), command.get("targetLimit", 200)
    if (type(offset) is not int or not 0 <= offset <= MAX_PAGE_TEXT_OBJECTS or
            type(limit) is not int or not 1 <= limit <= MAX_TARGETS):
        raise ValueError("Target page window is out of range.")
    doc, page, found = _targets(data, digest, index)
    try:
        # Copies, so the identity and geometry used by preview and apply stay untouched.
        visible = [dict(item) for item, *_ in found[offset:offset + limit]]
        result = {"sha256": digest, "pageCount": count, "pageIndex": index,
                  "targets": visible, "targetCount": len(found),
                  "capped": offset + limit < len(found)}
        # The size describes the page, not any one use: once per window, empty or not.
        result.update(_visible_page_size(data, index, page))
        if result["capped"]:
            result["nextOffset"] = offset + len(visible)
        if command.get("includePageImage") is True:
            result["pageImage"] = _png(data, index)
        if provenance:
            result["provenance"] = provenance
            result["parentSha256"] = provenance["parentSha256"]
        return result
    finally:
        page.close()
        doc.close()


def _edit(command: dict, apply: bool) -> dict:
    source, digest = _source(command, True)
    count, _ = _validated_pdf(source, for_edit=True)
    index = _page_index(command, count)
    target_id = command.get("targetId")
    if not isinstance(target_id, str) or len(target_id) != 32:
        raise ValueError("Choose a current image target.")
    png_path = command.get("replacementPath")
    _, png_hash, png_width, png_height, rgb = _png_snapshot(
        png_path, command.get("expectedReplacementSha256"), apply)
    doc, page, found = _targets(source, digest, index)
    try:
        chosen = next((entry for entry in found if entry[0]["id"] == target_id), None)
        if chosen is None:
            raise ValueError("This image target changed or is not editable. List targets again.")
        item, position, name, bounds, selected = chosen
        src_width, src_height = item["width"], item["height"]
        if abs(png_width * src_height - png_height * src_width) > .001 * png_height * src_width:
            raise ValueError("Replacement PNG must match the source image aspect ratio.")
        if any(_intersects(other, bounds) for other in _later_paint_bounds(page, selected)):
            raise ValueError("A later drawing object covers this image; edit refused.")
    finally:
        page.close()
        doc.close()
    _assert_no_annotation_over_target(source, index, bounds)
    with pikepdf.open(BytesIO(source)) as pdf:
        prior, anchors = _session_and_anchors(pdf)
        instructions, resources, _ = _page_draws(pdf, index)
        if position >= len(instructions) or instructions[position].operands[0] != name:
            raise ValueError("The image occurrence changed during selection.")
        original_resources = Dictionary(resources)
        xobjects = Dictionary(resources[Name("/XObject")])
        replacement_name = Name("/WPTImageEdit" + png_hash[:16])
        if replacement_name in xobjects:
            raise ValueError("The private image resource name is already in use.")
        image = pdf.make_stream(rgb)
        image[Name("/Type")] = Name("/XObject")
        image[Name("/Subtype")] = Name("/Image")
        image[Name("/Width")] = png_width
        image[Name("/Height")] = png_height
        image[Name("/ColorSpace")] = Name("/DeviceRGB")
        image[Name("/BitsPerComponent")] = 8
        xobjects[replacement_name] = image
        original_resources[Name("/XObject")] = xobjects
        page_obj = pdf.pages[index].obj
        page_obj[Name("/Resources")] = pdf.make_indirect(original_resources)
        instructions[position] = pikepdf.ContentStreamInstruction([replacement_name], Operator("Do"))
        page_obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        removed = _remove_stale_links(pdf, index, bounds)
        affected = max(removed, _logical_tape_links(prior.get("session"), index))
        actor = command.get("actor", "user")
        if actor not in ("user", "agent"):
            raise ValueError("Edit actor must be user or agent.")
        who = command.get("who")
        if who is not None and (not isinstance(who, str) or not who.strip() or len(who) > 80 or
                                any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in who)):
            raise ValueError("Edit attribution must be at most 80 printable characters.")
        record = {"parentSha256": digest, "pageIndex": index, "targetId": target_id,
                  "before": "page image", "after": "replacement image", "actor": actor,
                  "editedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "kind": "image"}
        if prior.get("found"):
            if index >= len(prior["session"].get("pages", [])):
                raise ValueError("The editable binder page map is incomplete.")
            record["pageId"] = prior["session"]["pages"][index]["id"]
            record["evidenceRevisions"] = next_evidence_revisions(
                pdf, record["pageId"], digest, target_id, record["editedAt"])
        if who:
            record["who"] = who
        write_edit_provenance(pdf, record)
        output = BytesIO()
        pdf.save(output)
        if output.tell() > MAX_SOURCE_BYTES:
            raise ValueError("The edited copy exceeds the supported 128 MiB file size.")
        final = output.getvalue()
    with pikepdf.open(BytesIO(final)) as reopened:
        if read_edit_provenance(reopened) != record:
            raise ValueError("The image edit record did not survive saving.")
        saved, saved_anchors = _session_and_anchors(reopened)
        if saved_anchors != anchors or saved.get("found") != prior.get("found"):
            raise ValueError("The editable review anchors did not survive saving.")
        if prior.get("found") and (saved.get("payload_intact") is not True or
                                   saved.get("session") != prior.get("session")):
            raise ValueError("The review record changed while saving.")
        if prior.get("found"):
            linked = session_store._evidence_page_ids(prior["session"])
            page_id = prior["session"]["pages"][index]["id"]
            if page_id in linked and page_id not in saved.get("changed_evidence_page_ids", []):
                raise ValueError("The edited evidence page was not invalidated on reopen.")
    before_text = _final_text_objects(source, index)
    after_text = _final_text_objects(final, index)
    if Counter((value, tuple(rect)) for value, rect in before_text) != \
            Counter((value, tuple(rect)) for value, rect in after_text):
        raise ValueError("The image edit changed other printed text.")
    _verify_render_region(source, final, index, item["rect"], item["rect"])
    preview_id = sha256(json.dumps([digest, index, target_id, png_hash, affected],
                                   separators=(",", ":")).encode()).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview the image edit again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index,
              "targetId": target_id, "rect": item["rect"],
              "before": record["before"], "after": record["after"],
              "previewId": preview_id, "affectedLinks": affected,
              "replacementSha256": png_hash, "provenance": record}
    if command.get("includeImages") is True:
        result["beforeImage"] = _png(source, index, item["rect"])
        result["afterImage"] = _png(final, index, item["rect"])
    if apply:
        result["output"] = publish_new_pdf(command["output"], final,
            before_publish=lambda: (require_current_snapshot(command["path"], digest),
                                    _require_png_current(png_path, png_hash)))
        result["outputSha256"] = sha256(final).hexdigest()
    return result


def _dispatch(command: dict, apply: bool) -> dict:
    if "operation" in command:
        if command["operation"] == "move":
            from .image_move import move_image
            return move_image(command, apply)
        if command["operation"] == "resize":
            from .image_resize import resize_image
            return resize_image(command, apply)
        raise ValueError("Unsupported image edit operation. Use operation 'move' or 'resize', "
                         "or omit operation to replace the image.")
    if "dxPt" in command or "dyPt" in command:
        raise ValueError("dxPt and dyPt apply only to operation 'move'.")
    if "scalePct" in command:
        raise ValueError("scalePct applies only to operation 'resize'.")
    return _edit(command, apply)


def image_copy_preview(command: dict) -> dict:
    return _dispatch(command, False)


def image_copy_apply(command: dict) -> dict:
    return _dispatch(command, True)
