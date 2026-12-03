"""Change the visible CropBox of one page, preserving the underlying native PDF."""
from __future__ import annotations

from base64 import b64encode
from ctypes import byref
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import math

import pikepdf
import pypdfium2 as pdfium
from pypdfium2 import raw
from PIL import ImageChops

from .compare_pages import _geometry
from .edit_copy_io import publish_new_pdf
from .extract_pages import ExtractRefusal, _open, _preflight
from .geometry import visual_to_user
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot

EDGES = ("left", "top", "right", "bottom")


class CropRefusal(ValueError):
    def __init__(self, code, message):
        super().__init__(f"CROP_{code}: {message}")


def _snapshot(path, expected):
    try:
        data, digest = read_pdf_snapshot(path, operation="Crop page")
    except OSError:
        raise CropRefusal("SOURCE_CHANGED", "The selected source is no longer available.") from None
    except ValueError:
        raise CropRefusal("UNSUPPORTED_PDF", "Choose a readable ordinary PDF up to 128 MiB.") from None
    if expected is not None and digest != expected:
        raise CropRefusal("SOURCE_CHANGED", "The source changed. Choose the saved PDF again.")
    return data, digest


def _margins(value, size):
    if not isinstance(value, dict) or set(value) != set(EDGES):
        raise CropRefusal("INVALID_MARGINS", "Enter all four margins in PDF points.")
    margins = {}
    for key in EDGES:
        number = value[key]
        if type(number) not in (float, int) or not 0 <= number <= 20_000:
            raise CropRefusal("INVALID_MARGINS", "Margins must be finite nonnegative numbers.")
        decimal = Decimal(str(number))
        if decimal != decimal.quantize(Decimal(".001")):
            raise CropRefusal("INVALID_MARGINS", "Use up to three decimal places for each margin.")
        margins[key] = float(decimal) or 0.0
    if not any(margins.values()):
        raise CropRefusal("INVALID_MARGINS", "Enter a positive margin to change the visible page.")
    if (size[0] - margins["left"] - margins["right"] < 1 or
            size[1] - margins["top"] - margins["bottom"] < 1):
        raise CropRefusal("INVALID_MARGINS", "Leave at least one visible point in each direction.")
    return margins


def _crop_eligible(pdf):
    labels = _preflight(pdf)
    # A full-document crop copy preserves native objects. Static annotations
    # and ordinary web/internal links can be kept, while embedded media and
    # executable or chained actions must not be copied through this workflow.
    unsafe_annotations = {"/Movie", "/Screen", "/Sound", "/RichMedia", "/3D", "/FileAttachment"}
    for page in pdf.pages:
        for annotation in page.obj.get("/Annots", []):
            if not isinstance(annotation, pikepdf.Dictionary) or str(annotation.get("/Subtype")) in unsafe_annotations:
                raise CropRefusal("UNSUPPORTED_PDF", "This PDF contains interactive annotations.")
            action = annotation.get("/A")
            if ("/AA" in annotation or action is not None and (
                    not isinstance(action, pikepdf.Dictionary) or str(action.get("/S")) not in {"/GoTo", "/URI"}
                    or "/Next" in action)):
                raise CropRefusal("UNSUPPORTED_PDF", "This PDF contains an unsupported annotation action.")
    return labels


def _serialized(pdf, *, comparison=False):
    output = BytesIO()
    pdf.save(output, static_id=comparison, deterministic_id=not comparison,
             object_stream_mode=pikepdf.ObjectStreamMode.disable)
    if output.tell() > MAX_SOURCE_BYTES:
        raise CropRefusal("UNSUPPORTED_PDF", "The saved crop would exceed 128 MiB.")
    return output.getvalue()


def _paint(document, index, geom, unit, scale, frame, origin=(0, 0)):
    # Same device matrix for the old page clipped to the requested region and
    # the saved page. Fractional margins need subpixel translation, not a crop
    # of a previously rounded raster.
    page = document[index]
    try:
        if any(abs(a - b) > .5 for a, b in zip(page.get_size(), geom.display_size)):
            raise CropRefusal("VERIFY_FAILED", "The PDF readers disagree about the visible page size.")
        width, height = (max(1, math.ceil(v * scale)) for v in frame)
        bitmap = pdfium.PdfBitmap.new_native(width, height, raw.FPDFBitmap_BGRA)
        try:
            bitmap.fill_rect((255, 255, 255, 255), 0, 0, width, height)
            matrix = raw.FS_MATRIX(unit * scale, 0, 0, unit * scale, -origin[0]*scale, -origin[1]*scale)
            clip = raw.FS_RECTF(0, 0, width, height)
            raw.FPDF_RenderPageBitmapWithMatrix(bitmap.raw, page.raw, byref(matrix), byref(clip), raw.FPDF_ANNOT)
            return bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
    finally:
        page.close()


def _png(image):
    stream = BytesIO()
    image.save(stream, format="PNG")
    if stream.tell() > 5 * 1024 * 1024:
        raise CropRefusal("UNSUPPORTED_PDF", "The page image exceeds the preview limit.")
    return b64encode(stream.getvalue()).decode("ascii")


def _run(cmd, mode):
    path = cmd.get("path")
    expected_sha = cmd.get("source_sha256")
    if mode != "info" and (not isinstance(expected_sha, str) or len(expected_sha) != 64):
        raise CropRefusal("SOURCE_CHANGED", "Select a source revision before cropping a page.")
    source, digest = _snapshot(path, expected_sha)
    images = cmd.get("include_images") is True and mode != "apply"
    with _open(source) as original:
        labels = _crop_eligible(original)
        index = cmd.get("page_index")
        if type(index) is not int or not 0 <= index < len(labels):
            raise CropRefusal("INVALID_MARGINS", "Choose a valid physical page.")
        page = original.pages[index]
        (media, crop, rotation, unit), geom = _geometry(page)
        display = tuple(v * unit for v in geom.display_size)
        if not all(1 <= v <= 20_000 for v in display):
            raise CropRefusal("UNSUPPORTED_PDF", "The page dimensions exceed the supported range.")
        result = dict(source_sha256=digest, page_count=len(labels), page_index=index, label=labels[index],
                      media_box=list(media), crop_box=list(crop), display_size=list(display), rotation=rotation)
        # Power-of-two scaling keeps the old and new PDFium device transforms
        # on the same pixel grid across quarter-turns and integer point margins.
        scale = min(2, 2.0 ** math.floor(math.log2(1600 / max(display))))
        if images:
            with pdfium.PdfDocument(source) as before:
                result["before_png"] = _png(_paint(before, index, geom, unit, scale, display))
        if mode == "info":
            return result
        margins = _margins(cmd.get("margins"), display)
        rect = [margins["left"] / display[0], margins["top"] / display[1],
                1 - margins["right"] / display[0], 1 - margins["bottom"] / display[1]]
        start = visual_to_user(geom, rect[0], rect[1])
        end = visual_to_user(geom, rect[2], rect[3])
        box = [round(value, 8) for value in (min(start[0], end[0]), min(start[1], end[1]),
                                              max(start[0], end[0]), max(start[1], end[1]))]
        token = sha256(json.dumps(["crop-page-v1", digest, index, [margins[k] for k in EDGES]],
                                  separators=(",", ":")).encode()).hexdigest()
        if mode == "apply" and cmd.get("preview_id") != token:
            raise CropRefusal("SOURCE_CHANGED", "Preview this exact crop again before saving.")
        # Remove only the selected page's local CropBox from both comparison
        # graphs. This also handles shared indirect arrays and inherited boxes.
        # Identical serialized graphs verify that page text,
        # annotation targets, attachments policy, labels and other pages survive.
        had_file_id = "/ID" in original.trailer
        if "/CropBox" in page.obj:
            del page.obj["/CropBox"]
        baseline = _serialized(original, comparison=True)
        page.obj.CropBox = pikepdf.Array(Decimal(str(v)) for v in box)
        candidate = _serialized(original)
    with _open(candidate) as saved:
        selected = saved.pages[index]
        (after_media, saved_box, after_rotation, after_unit), new_geom = _geometry(selected)
        if (after_media != media or after_rotation != rotation or after_unit != unit
                or any(abs(a - b) > .00001 for a, b in zip(saved_box, box))):
            raise CropRefusal("VERIFY_FAILED", "The saved page has a different crop than requested.")
        new_display = tuple(v * unit for v in new_geom.display_size)
        requested_display = (display[0] - margins["left"] - margins["right"],
                             display[1] - margins["top"] - margins["bottom"])
        if any(abs(a - b) > .0001 for a, b in zip(new_display, requested_display)):
            raise CropRefusal("VERIFY_FAILED", "The saved visible dimensions differ from the requested margins.")
        del selected.obj["/CropBox"]
        # QPDF adds a trailer ID on save even when the source omitted it.
        # Compare that case with both source-side graphs in their original form.
        if not had_file_id and "/ID" in saved.trailer:
            del saved.trailer["/ID"]
        if _serialized(saved, comparison=True) != baseline:
            raise CropRefusal("VERIFY_FAILED", "The saved PDF differs outside the selected page box.")
    with pdfium.PdfDocument(source) as old_view, pdfium.PdfDocument(candidate) as new_view:
        expected = _paint(old_view, index, geom, unit, scale, new_display, (margins["left"], margins["top"]))
        actual = _paint(new_view, index, new_geom, unit, scale, new_display)
        if ImageChops.difference(expected, actual).getbbox():
            raise CropRefusal("VERIFY_FAILED", "The saved visible region does not match the requested crop.")
        if images:
            result["after_png"] = _png(actual)
    result.update(margins=margins, new_crop_box=list(saved_box), new_display_size=list(new_display), preview_id=token)
    if mode == "apply":
        try:
            result["output_path"] = publish_new_pdf(cmd.get("output_path"), candidate,
                                                    before_publish=lambda: _snapshot(path, digest))
        except FileExistsError:
            raise CropRefusal("OUTPUT_EXISTS", "Choose a new PDF filename.") from None
        except CropRefusal:
            raise
        except (OSError, ValueError):
            raise CropRefusal("WRITE_FAILED", "The cropped PDF could not be saved. Choose a writable folder and a new PDF filename.") from None
        result["output_sha256"] = sha256(candidate).hexdigest()
    return result


def crop_page(cmd, mode):
    try:
        return _run(cmd, mode)
    except CropRefusal:
        raise
    except (ExtractRefusal, pikepdf.PdfError, pdfium.PdfiumError, TypeError, ValueError,
            RuntimeError, IndexError, KeyError, OSError, AttributeError, ArithmeticError):
        raise CropRefusal("UNSUPPORTED_PDF", "Choose an ordinary saved PDF. Export a send-out copy first for a working binder.") from None
