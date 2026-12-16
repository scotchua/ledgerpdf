"""Conservative uniform resize of one page-image occurrence in a new PDF copy.

A separate, opt-in sibling of image_move. Only the scale and translation of one
explicit, isolated ``q cm Do Q`` placement on an upright, default-unit page
change, about the placement's fixed center and by one whole percentage for both
axes, so the aspect ratio is preserved. The image XObject, its pixel
dimensions, its bytes, every other operator, every other use and every other
page stay identical. No pixels are resampled. The old and new footprints must
be clear of all other ink, annotations and links, and the rendered page may
change only inside those two footprints.
"""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
from decimal import Decimal, Inexact, InvalidOperation, localcontext
from hashlib import sha256
from io import BytesIO
import json
import math

import pikepdf
from pikepdf import Name, Operator
import pypdfium2 as pdfium
from PIL import ImageChops

from .edit_copy import (
    _effective_resources, _intersects, _page_index, _png, _rect, _remove_stale_links, _render_page,
    _session_and_anchors, _source, _validated_pdf, read_edit_provenance, write_edit_provenance,
)
from .edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf, require_current_snapshot
from .image_move import (
    CLEARANCE_PT, _REPLACEMENT_FIELDS, _actor, _assert_no_annotations, _grown, _ink,
    _isolated_placement, _number, _pdf_fingerprint, _pixel_box, _plain, _region, _signature,
    _upright_page,
)


MIN_SCALE_PCT = 10
MAX_SCALE_PCT = 400
MIN_SIDE_PT = Decimal("1")
MAX_FRACTION_DIGITS = 10
_MOVE_FIELDS = ("dxPt", "dyPt")
_VERB = "resize"


def resize_scale(command: dict) -> int:
    """Validate the opt-in resize fields before any file is read."""
    if command.get("operation") != "resize":
        raise ValueError("Unsupported image edit operation.")
    mixed = [key for key in _REPLACEMENT_FIELDS if key in command]
    if mixed:
        raise ValueError("A resize cannot include replacement image fields (" + ", ".join(mixed) + ").")
    moved = [key for key in _MOVE_FIELDS if key in command]
    if moved:
        raise ValueError("A resize cannot include move fields (" + ", ".join(moved) + ").")
    if "scalePct" not in command:
        raise ValueError("A resize needs scalePct, a whole percentage from 10 to 400.")
    value = command["scalePct"]
    if type(value) is not int:
        raise ValueError("scalePct must be a whole percentage from 10 to 400.")
    if not MIN_SCALE_PCT <= value <= MAX_SCALE_PCT:
        raise ValueError("scalePct must be from 10 to 400 percent.")
    if value == 100:
        raise ValueError("Choose a scale other than 100 percent.")
    return value


def _written(value: Decimal) -> Decimal:
    """A fixed-notation PDF real with a bounded, exact fractional part."""
    value = value.normalize()
    if value.is_zero():
        return Decimal("0")
    plain = _plain(value)
    if max(0, -plain.as_tuple().exponent) > MAX_FRACTION_DIGITS:
        raise ValueError("The resized placement cannot be written exactly; resize refused.")
    return plain


def _resized_placement(numbers: list[Decimal], pct: int) -> tuple[Decimal, ...]:
    """Exact new (a, d, e, f, right, top) for a uniform scale about the fixed center."""
    a, d, e, f = numbers[0], numbers[3], numbers[4], numbers[5]
    with localcontext() as ctx:
        ctx.prec = 80
        ctx.traps[Inexact] = True
        try:
            scale = Decimal(pct) / 100
            new_a, new_d = _written(a * scale), _written(d * scale)
            new_e = _written(e + (a - new_a) / 2)
            new_f = _written(f + (d - new_d) / 2)
            right, top = new_e + new_a, new_f + new_d
            # Fixed center and uniform scale, restated as exact identities.
            if (2 * new_e + new_a != 2 * e + a or 2 * new_f + new_d != 2 * f + d or
                    new_a * d != new_d * a or new_a * 100 != a * pct):
                raise ValueError("The resized placement could not be verified; resize refused.")
        except (Inexact, InvalidOperation) as exc:
            raise ValueError("The resized placement cannot be written exactly; resize refused.") from exc
    return new_a, new_d, new_e, new_f, right, top


def _image_identity(pdf: pikepdf.Pdf, index: int, name) -> tuple:
    resources = _effective_resources(pdf.pages[index].obj)
    try:
        image = resources[Name("/XObject")][name]
        return (sha256(image.read_raw_bytes()).hexdigest(), int(image[Name("/Width")]),
                int(image[Name("/Height")]), sorted(str(k) for k in image.keys() if str(k) != "/Length"))
    except (KeyError, TypeError, ValueError, pikepdf.PdfError) as exc:
        raise ValueError("The image resource could not be compared; resize refused.") from exc


def _verify_resize_pixels(source: bytes, final: bytes, index: int, geom, old_rect, new_rect) -> None:
    before = _render_page(source, index)
    after = _render_page(final, index)
    if before.size != after.size:
        raise ValueError("The resized page changed its rendered dimensions.")
    margin = max(2, math.ceil(2 * before.size[0] / geom.crop_w))
    old_box = _pixel_box(old_rect, before.size, margin)
    new_box = _pixel_box(new_rect, before.size, margin)
    before_ink, after_ink = _ink(before), _ink(after)
    if ImageChops.multiply(before_ink, _region(before.size, [old_box])).getbbox() is None:
        raise ValueError("The selected image is not visibly printed; resize refused.")
    if ImageChops.multiply(before_ink, _region(before.size, [new_box], [old_box])).getbbox() is not None:
        raise ValueError("The enlarged footprint is not blank on the rendered page; resize refused.")
    if ImageChops.multiply(after_ink, _region(after.size, [old_box], [new_box])).getbbox() is not None:
        raise ValueError("Shrinking the image would expose other page content; resize refused.")
    if ImageChops.multiply(after_ink, _region(after.size, [new_box])).getbbox() is None:
        raise ValueError("The resized image is not visibly printed in its intended bounds.")
    if ImageChops.difference(before, after).getbbox() is None:
        raise ValueError("The resize did not visibly change the page; choose a different percentage.")
    red, green, blue = ImageChops.difference(before, after).split()
    delta = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v else 0)
    if ImageChops.multiply(delta, _region(before.size, [(0, 0, *before.size)], [old_box, new_box])).getbbox():
        raise ValueError("The PDF renderer changed pixels outside the image's old and new footprints.")


def _relisted(final: bytes, index: int, position: int, item: dict, resized_rect) -> None:
    from .image_copy import _targets

    doc, page, found = _targets(final, sha256(final).hexdigest(), index)
    try:
        entry = next((e for e in found if e[1] == position), None)
    finally:
        page.close()
        doc.close()
    if entry is None:
        raise ValueError("The resized image is no longer a verifiable page image.")
    listed = entry[0]
    if (listed["width"], listed["height"]) != (item["width"], item["height"]):
        raise ValueError("The resize changed the image's pixel dimensions.")
    if any(abs(a - b) > 1e-4 for a, b in zip(listed["rect"], resized_rect)):
        raise ValueError("The resized image is not listed at its intended bounds.")


def resize_image(command: dict, apply: bool) -> dict:
    # Local import: image_copy dispatches here and owns target identity.
    from .image_copy import _page_draws, _targets

    pct = resize_scale(command)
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
            raise ValueError("Image resizes are not available in editable binders yet. "
                             "Resize it in an ordinary PDF copy.")
        if pdf.Root.get(Name("/OCProperties")) is not None:
            raise ValueError("This PDF has optional content layers; resize refused.")
        geom, media = _upright_page(pdf, index, _VERB)
    doc, page, found = _targets(source, digest, index)
    try:
        if page.get_rotation() != 0:
            raise ValueError("Image resizes are limited to upright pages; this page is rotated.")
        width, height = page.get_size()
        if abs(width - geom.crop_w) > .01 or abs(height - geom.crop_h) > .01:
            raise ValueError("The renderer and page geometry disagree; resize refused.")
        chosen = next((entry for entry in found if entry[0]["id"] == target_id), None)
        if chosen is None:
            raise ValueError("This image target changed or is not resizable. List targets again.")
        item, position, name, bounds, selected = chosen
        bounds = tuple(float(v) for v in bounds)
        signature = _signature(page, _VERB)
        pointer = ctypes.addressof(selected.raw.contents)
        ordinals = [i for i, entry in enumerate(signature) if entry[3] == pointer]
        if len(ordinals) != 1:
            raise ValueError("The selected image is no longer on this page.")
        ordinal = ordinals[0]
    finally:
        page.close()
        doc.close()

    with pikepdf.open(BytesIO(source)) as pdf:
        instructions, _, _ = _page_draws(pdf, index)
        if position >= len(instructions) or list(instructions[position].operands) != [name]:
            raise ValueError("The image occurrence changed during selection.")
        operands, numbers = _isolated_placement(instructions, position, name, _VERB)
        a, d, e, f = numbers[0], numbers[3], numbers[4], numbers[5]
        # The transformed placement must agree with the renderer on size and position.
        drawn = (float(e), float(f), float(e + a), float(f + d))
        measured = signature[ordinal][2]
        if (any(abs(x - y) > .01 for x, y in zip(drawn, bounds)) or measured is None or
                any(abs(x - y) > .01 for x, y in zip(measured, (float(a), 0.0, 0.0, float(d),
                                                                  float(e), float(f))))):
            raise ValueError("The renderer and page instructions disagree on image placement.")
        new_a, new_d, new_e, new_f, right, top = _resized_placement(numbers, pct)
        if new_a < MIN_SIDE_PT or new_d < MIN_SIDE_PT:
            raise ValueError("The resized image would be too small to print visibly; "
                             "choose a larger percentage.")
        resized = (float(new_e), float(new_f), float(right), float(top))
        crop = geom.crop
        if not (crop[0] <= resized[0] and crop[1] <= resized[1] and
                resized[2] <= crop[2] and resized[3] <= crop[3] and
                media[0] <= resized[0] and media[1] <= resized[1] and
                resized[2] <= media[2] and resized[3] <= media[3]):
            raise ValueError("The resized image would leave the visible page; choose a smaller percentage.")
        footprints = (_grown(bounds, CLEARANCE_PT), _grown(resized, CLEARANCE_PT))
        for i, (_, other, _, _) in enumerate(signature):
            if i != ordinal and any(_intersects(other, footprint) for footprint in footprints):
                raise ValueError("Other page ink overlaps or sits beside the image's current or "
                                 "resized footprint; resize refused.")
        resized_rect = _rect(geom, resized)
        if not (all(math.isfinite(v) for v in resized_rect) and
                0 <= resized_rect[0] < resized_rect[2] <= 1 and 0 <= resized_rect[1] < resized_rect[3] <= 1):
            raise ValueError("The resized image would leave the visible page; choose a smaller percentage.")
        _assert_no_annotations(pdf, index, footprints, _VERB)
        if _remove_stale_links(pdf, index, footprints[0]) or _remove_stale_links(pdf, index, footprints[1]):
            raise ValueError("LedgerPDF tape evidence links point at this page; resize refused.")
        before_parts = [pikepdf.unparse_content_stream([entry]) for entry in instructions]
        before_fingerprint = _pdf_fingerprint(pdf, index, _VERB)
        before_image = _image_identity(pdf, index, name)
        expected_operands = [new_a, numbers[1], numbers[2], new_d, new_e, new_f]
        instructions[position - 1] = pikepdf.ContentStreamInstruction(
            [new_a, operands[1], operands[2], new_d, new_e, new_f], Operator("cm"))
        page_obj = pdf.pages[index].obj
        page_obj[Name("/Contents")] = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
        record = {"parentSha256": digest, "pageIndex": index, "targetId": target_id,
                  "before": "page image", "after": "resized image", "actor": actor,
                  "editedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "kind": "image"}
        if who:
            record["who"] = who
        write_edit_provenance(pdf, record)
        output = BytesIO()
        # As for moves: keep every existing stream's raw bytes and filter chain.
        pdf.save(output, stream_decode_level=pikepdf.StreamDecodeLevel.none, compress_streams=False)
        if output.tell() > MAX_SOURCE_BYTES:
            raise ValueError("The edited copy exceeds the supported 128 MiB file size.")
        final = output.getvalue()

    with pikepdf.open(BytesIO(final)) as reopened:
        if read_edit_provenance(reopened) != record:
            raise ValueError("The image resize record did not survive saving.")
        saved, saved_anchors = _session_and_anchors(reopened)
        if saved.get("found") or saved_anchors != anchors:
            raise ValueError("The resized copy gained unexpected review data.")
        if len(reopened.pages) != count or _pdf_fingerprint(reopened, index, _VERB) != before_fingerprint:
            raise ValueError("The resize changed another page, resource or annotation.")
        if _image_identity(reopened, index, name) != before_image:
            raise ValueError("The resize changed the image resource.")
        try:
            after_instructions = list(pikepdf.parse_content_stream(reopened.pages[index]))
        except (pikepdf.PdfError, TypeError, ValueError) as exc:
            raise ValueError("The resized page could not be reinspected.") from exc
        if len(after_instructions) != len(before_parts):
            raise ValueError("The resize changed other drawing instructions.")
        for number, entry in enumerate(after_instructions):
            if number != position - 1 and pikepdf.unparse_content_stream([entry]) != before_parts[number]:
                raise ValueError("The resize changed other drawing instructions.")
        changed = after_instructions[position - 1]
        try:
            saved_numbers = [_number(v) for v in changed.operands]
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise ValueError("The resized placement did not survive saving.") from exc
        if str(changed.operator) != "cm" or saved_numbers != expected_operands:
            raise ValueError("The resized placement did not survive saving.")

    expected_matrix = (float(new_a), 0.0, 0.0, float(new_d), float(new_e), float(new_f))
    with pdfium.PdfDocument(final) as doc_after:
        page_after = doc_after[index]
        after_signature = _signature(page_after, _VERB)
    if len(after_signature) != len(signature):
        raise ValueError("The resize changed the page's drawing objects.")
    for i, (before_entry, after_entry) in enumerate(zip(signature, after_signature)):
        if before_entry[0] != after_entry[0]:
            raise ValueError("The resize changed the page's drawing objects.")
        want_bounds = resized if i == ordinal else before_entry[1]
        want_matrix = expected_matrix if i == ordinal else before_entry[2]
        if any(abs(x - y) > .01 for x, y in zip(want_bounds, after_entry[1])) or (
                want_matrix is not None and
                any(abs(x - y) > .01 for x, y in zip(want_matrix, after_entry[2]))):
            raise ValueError("The renderer did not measure the image at its intended bounds, "
                             "or another object changed." if i == ordinal else
                             "The resize changed another drawing object.")
    got = after_signature[ordinal][1]
    if (abs((got[0] + got[2]) - (bounds[0] + bounds[2])) > .02 or
            abs((got[1] + got[3]) - (bounds[1] + bounds[3])) > .02):
        raise ValueError("The resized image is not centered where the original was.")
    _relisted(final, index, position, item, resized_rect)
    _verify_resize_pixels(source, final, index, geom, item["rect"], resized_rect)

    preview_id = sha256(json.dumps(["image-resize", digest, index, target_id, pct],
                                   separators=(",", ":")).encode()).hexdigest()
    if apply and command.get("previewId") != preview_id:
        raise ValueError("The preview changed. Preview the image resize again before applying it.")
    result = {"sha256": digest, "parentSha256": digest, "pageIndex": index,
              "targetId": target_id, "operation": "resize", "scalePct": pct,
              "rect": item["rect"], "resizedRect": resized_rect,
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
