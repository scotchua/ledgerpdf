"""Make a new, bounded image-only PDF with reviewed irreversible pixel masks.

The source is an immutable snapshot. No source page, stream, annotation, font,
text layer, label, or metadata object is imported into the new document.
"""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
import math
import zlib

import pikepdf
from pikepdf import Dictionary, Name, Stream
import pypdfium2 as pdfium
from PIL import Image

from .compare_pages import _geometry, _inherited
from .edit_copy_io import publish_new_pdf
from .extract_pages import _open, _preflight
from .pdf_snapshot import read_pdf_snapshot

RASTER_DPI = 144
SCALE = 2
MAX_PAGES = 30
MAX_PAGE_PIXELS = 8_000_000
MAX_TOTAL_PIXELS = 64_000_000
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
MAX_PREVIEW_SIDE = 1200
MAX_PREVIEW_PNG_BYTES = 5 * 1024 * 1024
POLICY = "redaction-rgb-white-144dpi-outward-v1"
BATCH_POLICY = "redaction-rgb-white-144dpi-outward-batch-v1"
MAX_AREAS = 64
STATIC_ANNOTATIONS = {Name.Stamp, Name.Square, Name.Circle, Name.Line,
                      Name.Ink, Name.Highlight, Name.Underline, Name.StrikeOut,
                      Name.Squiggly}


class RedactionRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"REDACTION_{code}: {message}")


def _refuse(code: str, message: str):
    raise RedactionRefusal(code, message)


def _snapshot(path, expected=None):
    try:
        data, digest = read_pdf_snapshot(path, operation="Image redaction copy")
    except (OSError, ValueError):
        _refuse("UNSUPPORTED_PDF", "Choose a readable ordinary PDF up to 128 MiB.")
    if expected is not None and (not isinstance(expected, str) or digest != expected):
        _refuse("SOURCE_CHANGED", "The source changed. Choose and preview it again.")
    return data, digest


def _open_source(data):
    try:
        return _open(data)
    except (ValueError, pikepdf.PdfError):
        _refuse("UNSUPPORTED_PDF", "Choose a readable, unencrypted ordinary PDF.")


def _source_pages(pdf):
    try:
        labels = _preflight(pdf)
    except (ValueError, pikepdf.PdfError, TypeError, AttributeError):
        _refuse("UNSUPPORTED_PDF", "Signed, interactive, layered, edited or private PDFs are unsupported.")
    if not 1 <= len(labels) <= MAX_PAGES or any(len(label) > 1024 for label in labels):
        _refuse("UNSUPPORTED_PDF", "Choose a PDF with 1 to 30 readable physical pages.")
    for obj in pdf.objects:
        if isinstance(obj, (Dictionary, Stream)) and any(str(key).startswith("/WPT_") for key in obj.keys()):
            _refuse("UNSUPPORTED_PDF", "Private or edited PDF provenance cannot enter this workflow.")
    displays = []
    for page in pdf.pages:
        try:
            (media, crop, rotate, unit), geom = _geometry(page)
            raw_rotate = _inherited(page.obj, "/Rotate")
            if (raw_rotate is not None and type(raw_rotate) is not int
                    or rotate not in (0, 90, 180, 270)
                    or abs(unit - 1) > 1e-9
                    or any(not 1 <= v <= 20_000 for v in (crop[2] - crop[0], crop[3] - crop[1]))
                    or crop[0] < media[0] or crop[1] < media[1]
                    or crop[2] > media[2] or crop[3] > media[3]):
                _refuse("UNSUPPORTED_PDF", "A page has unsupported crop, rotation or dimensions.")
            displays.append(geom.display_size)
            annots = page.obj.get("/Annots", [])
            if not isinstance(annots, (list, pikepdf.Array)):
                _refuse("UNSUPPORTED_PDF", "A page has unsupported annotations.")
            for annot in annots:
                if (not isinstance(annot, Dictionary)
                        or annot.get("/Subtype") not in STATIC_ANNOTATIONS
                        or any(key in annot for key in ("/A", "/AA", "/Dest", "/JS", "/JavaScript", "/OC"))):
                    _refuse("UNSUPPORTED_PDF", "Interactive annotations are unsupported.")
        except RedactionRefusal:
            raise
        except (ValueError, TypeError, AttributeError, KeyError, pikepdf.PdfError):
            _refuse("UNSUPPORTED_PDF", "A page has unsupported geometry or annotations.")
    return labels, displays


def _dimensions(source, count, displays):
    sizes = []
    total = 0
    try:
        with pdfium.PdfDocument(source) as document:
            if len(document) != count:
                _refuse("UNSUPPORTED_PDF", "The PDF readers disagree about its page count.")
            for index in range(count):
                page = document[index]
                try:
                    width_pt, height_pt = page.get_size()
                    if (not all(math.isfinite(v) and 1 <= v <= 20_000 for v in (width_pt, height_pt))):
                        _refuse("UNSUPPORTED_PDF", "A page has unsupported visible dimensions.")
                    if (abs(width_pt - displays[index][0]) > .25
                            or abs(height_pt - displays[index][1]) > .25):
                        _refuse("UNSUPPORTED_PDF", "The PDF readers disagree about a visible CropBox or rotation.")
                    width, height = math.ceil(width_pt * SCALE), math.ceil(height_pt * SCALE)
                    pixels = width * height
                    total += pixels
                    if pixels > MAX_PAGE_PIXELS or total > MAX_TOTAL_PIXELS:
                        _refuse("UNSUPPORTED_PDF", "This PDF exceeds 8 million pixels per page or 64 million pixels overall at 144 dpi.")
                    sizes.append((width_pt, height_pt, width, height))
                finally:
                    page.close()
    except RedactionRefusal:
        raise
    except (pdfium.PdfiumError, ValueError, OverflowError, RuntimeError):
        _refuse("UNSUPPORTED_PDF", "A page could not be measured safely at 144 dpi.")
    return sizes


def _index(command, count):
    index = command.get("page_index")
    if type(index) is not int or not 0 <= index < count:
        _refuse("INVALID_RECT", "Choose an existing physical page.")
    return index


def _rect(command):
    raw = command.get("rect")
    if (not isinstance(raw, list) or len(raw) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in raw)):
        _refuse("INVALID_RECT", "Choose one finite rectangle inside the visible page.")
    left, top, right, bottom = (float(v) for v in raw)
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        _refuse("INVALID_RECT", "Choose one rectangle inside the visible page.")
    return (left, top, right, bottom)


def _mask(rect, width, height):
    left = math.floor(rect[0] * width)
    top = math.floor(rect[1] * height)
    right = math.ceil(rect[2] * width)
    bottom = math.ceil(rect[3] * height)
    box = (max(0, left), max(0, top), min(width, right), min(height, bottom))
    if box[0] >= box[2] or box[1] >= box[3]:
        _refuse("INVALID_RECT", "The rectangle covers no rendered pixels.")
    return box


def _render(document, index, size):
    page = document[index]
    try:
        bitmap = page.render(scale=SCALE, draw_annots=True, may_draw_forms=False,
                             fill_color=(255, 255, 255, 255), optimize_mode=None,
                             no_smoothtext=False, no_smoothimage=False, no_smoothpath=False)
        try:
            image = bitmap.to_pil().convert("RGB")
            if image.size != (size[2], size[3]):
                _refuse("VERIFY_FAILED", "The rendered page size changed.")
            return image
        finally:
            bitmap.close()
    finally:
        page.close()


def _preview_png(image):
    view = image.copy()
    view.thumbnail((MAX_PREVIEW_SIDE, MAX_PREVIEW_SIDE), Image.Resampling.LANCZOS)
    stream = BytesIO()
    view.save(stream, format="PNG")
    if stream.tell() > MAX_PREVIEW_PNG_BYTES:
        _refuse("UNSUPPORTED_PDF", "The selected page preview is too large to display safely.")
    return b64encode(stream.getvalue()).decode("ascii")


def _paint_black(image, mask):
    return _paint_black_many(image, [mask])


def _paint_black_many(image, masks):
    width, height = image.size
    pixels = bytearray(image.tobytes())
    for mask in masks:
        run = b"\x00" * ((mask[2] - mask[0]) * 3)
        for y in range(mask[1], mask[3]):
            offset = (y * width + mask[0]) * 3
            pixels[offset:offset + len(run)] = run
    return bytes(pixels)


def _image_placement(width_pt, height_pt):
    return f"q {width_pt:.8f} 0 0 {height_pt:.8f} 0 0 cm /Im0 Do Q\n".encode("ascii")


def _append_image_page(out, size, pixels):
    width_pt, height_pt, width, height = size
    page = out.add_blank_page(page_size=(width_pt, height_pt))
    image = out.make_stream(zlib.compress(pixels, level=6))
    image.Type = Name.XObject
    image.Subtype = Name.Image
    image.Width = width
    image.Height = height
    image.ColorSpace = Name.DeviceRGB
    image.BitsPerComponent = 8
    image.Filter = Name.FlateDecode
    page.Resources = Dictionary(XObject=Dictionary(Im0=image))
    page.Contents = out.make_stream(_image_placement(width_pt, height_pt))


def _verified_flate(stream, expected_size):
    """A single lossless stream containing exactly the expected bytes."""
    if stream.get("/Filter") != Name.FlateDecode:
        _refuse("VERIFY_FAILED", "A saved page stream has unsupported encoding.")
    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(stream.read_raw_bytes(), expected_size + 1)
    except zlib.error:
        _refuse("VERIFY_FAILED", "A saved page stream could not be verified.")
    if (not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
            or len(decoded) != expected_size):
        _refuse("VERIFY_FAILED", "A saved page stream contains unexpected bytes.")
    return decoded


def _verify_masks(candidate, signatures, sizes, masks_by_page):
    try:
        with pikepdf.open(BytesIO(candidate), attempt_recovery=False) as pdf:
            if (len(pdf.pages) != len(signatures)
                    or set(pdf.Root.keys()) != {"/Type", "/Pages"}
                    or set(pdf.trailer.keys()) != {"/Root", "/ID", "/Size"}
                    or "/Info" in pdf.trailer
                    or set(pdf.Root.Pages.keys()) != {"/Type", "/Kids", "/Count"}):
                _refuse("VERIFY_FAILED", "The saved PDF contains extra document objects.")
            image_objects = []
            for index, page in enumerate(pdf.pages):
                obj = page.obj
                if set(obj.keys()) != {"/Type", "/Parent", "/MediaBox", "/Resources", "/Contents"}:
                    _refuse("VERIFY_FAILED", "The saved PDF contains non-image page data.")
                resources = obj.Resources
                if set(resources.keys()) != {"/XObject"} or set(resources.XObject.keys()) != {"/Im0"}:
                    _refuse("VERIFY_FAILED", "A saved page contains extra resources.")
                image = resources.XObject.Im0
                image_objects.append(image.objgen)
                if (set(image.keys()) != {"/Length", "/Type", "/Subtype", "/Width", "/Height",
                                          "/ColorSpace", "/BitsPerComponent", "/Filter"}
                        or set(obj.Contents.keys()) != {"/Length", "/Filter"}):
                    _refuse("VERIFY_FAILED", "A saved page has extra image or stream metadata.")
                if (image.get("/Subtype") != Name.Image or image.get("/ColorSpace") != Name.DeviceRGB
                        or int(image.get("/BitsPerComponent", 0)) != 8
                        or int(image.get("/Width", 0)) != sizes[index][2]
                        or int(image.get("/Height", 0)) != sizes[index][3]
                        or image.get("/Filter") != Name.FlateDecode):
                    _refuse("VERIFY_FAILED", "A saved image has unsupported encoding.")
                placement = _image_placement(*sizes[index][:2])
                if _verified_flate(obj.Contents, len(placement)) != placement:
                    _refuse("VERIFY_FAILED", "A saved page contains extra drawing commands.")
                pixels = _verified_flate(image, sizes[index][2] * sizes[index][3] * 3)
                if sha256(pixels).hexdigest() != signatures[index][1]:
                    _refuse("VERIFY_FAILED", "A saved image differs from the verified masked raster.")
                stride = sizes[index][2] * 3
                for mask in masks_by_page.get(index, []):
                    for y in range(mask[1], mask[3]):
                        if any(pixels[y * stride + mask[0] * 3:y * stride + mask[2] * 3]):
                            _refuse("VERIFY_FAILED", "The selected mask is not opaque black.")
            allowed = {pdf.Root.objgen, pdf.Root.Pages.objgen}
            allowed.update(page.obj.objgen for page in pdf.pages)
            allowed.update(image_objects)
            allowed.update(page.obj.Contents.objgen for page in pdf.pages)
            if {obj.objgen for obj in pdf.objects} != allowed or len(image_objects) != len(set(image_objects)):
                _refuse("VERIFY_FAILED", "The saved PDF contains a hidden object or shared image.")
    except RedactionRefusal:
        raise
    except (pikepdf.PdfError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
        _refuse("VERIFY_FAILED", "The saved PDF could not be decoded independently.")
    output_digests = []
    try:
        with pdfium.PdfDocument(candidate) as document:
            for index in range(len(signatures)):
                page = document[index]
                try:
                    text = page.get_textpage()
                    try:
                        if text.count_chars() != 0:
                            _refuse("VERIFY_FAILED", "The saved PDF still has a text layer.")
                    finally:
                        text.close()
                finally:
                    page.close()
                rendered = _render(document, index, sizes[index])
                try:
                    saved_digest = sha256(rendered.tobytes()).hexdigest()
                    if saved_digest != signatures[index][1]:
                        _refuse("VERIFY_FAILED", "A saved page does not display the verified masked pixels.")
                    output_digests.append(saved_digest)
                finally:
                    rendered.close()
    except RedactionRefusal:
        raise
    except (pdfium.PdfiumError, RuntimeError, ValueError):
        _refuse("VERIFY_FAILED", "The saved PDF could not be checked for native text.")
    return output_digests


def _verify(candidate, signatures, sizes, selected, mask):
    """Preserve the original single-mask verifier contract."""
    return _verify_masks(candidate, signatures, sizes, {selected: [mask]})


def _run(command, mode):
    expected = command.get("source_sha256")
    if mode != "info" and (not isinstance(expected, str) or len(expected) != 64):
        _refuse("SOURCE_CHANGED", "Select a saved source revision before previewing.")
    source, digest = _snapshot(command.get("path"), expected)
    with _open_source(source) as pdf:
        labels, displays = _source_pages(pdf)
    # Only display dimensions and parsed labels leave the preflight reader.
    # The new PDF receives fresh RGB buffers and numeric page dimensions.
    sizes = _dimensions(source, len(labels), displays)
    result = {"source_sha256": digest, "page_count": len(labels), "labels": labels,
              "raster_dpi": RASTER_DPI}
    if mode == "info" and "page_index" not in command:
        if command.get("include_images") is True:
            _refuse("INVALID_RECT", "Choose a physical page before requesting its image.")
        return result
    if mode == "info" and (not isinstance(expected, str) or len(expected) != 64):
        _refuse("SOURCE_CHANGED", "Pin the source revision before requesting a page image.")
    index = _index(command, len(labels))
    result.update(page_index=index, label=labels[index],
                  width_pixels=sizes[index][2], height_pixels=sizes[index][3])
    if mode == "info":
        if command.get("include_images") is True:
            with pdfium.PdfDocument(source) as document:
                result["before_png"] = _preview_png(_render(document, index, sizes[index]))
        return result
    rect = _rect(command)
    mask = _mask(rect, sizes[index][2], sizes[index][3])
    result.pop("labels")
    result.update(rect=list(rect), mask_pixels=list(mask))
    signatures = []
    with pdfium.PdfDocument(source) as document, pikepdf.Pdf.new() as out:
        for page_index, size in enumerate(sizes):
            original = _render(document, page_index, size)
            original_digest = sha256(original.tobytes()).hexdigest()
            if page_index == index and command.get("include_images") is True and mode == "preview":
                result["before_png"] = _preview_png(original)
            masked = _paint_black(original, mask) if page_index == index else original.tobytes()
            masked_digest = sha256(masked).hexdigest()
            if page_index == index and command.get("include_images") is True and mode == "preview":
                result["after_png"] = _preview_png(Image.frombytes("RGB", original.size, masked))
            signatures.append((original_digest, masked_digest, size[2], size[3]))
            _append_image_page(out, size, masked)
            original.close()
        token = sha256(json.dumps([POLICY, digest, index, rect, mask, signatures],
                                  separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        if mode == "apply" and command.get("preview_id") != token:
            _refuse("SOURCE_CHANGED", "Preview this exact redaction again before saving.")
        stream = BytesIO()
        out.save(stream, min_version="1.4", object_stream_mode=pikepdf.ObjectStreamMode.disable,
                 deterministic_id=True)
        if stream.tell() > MAX_OUTPUT_BYTES:
            _refuse("UNSUPPORTED_PDF", "The image-only output would exceed 256 MiB.")
        candidate = stream.getvalue()
    _verify(candidate, signatures, sizes, index, mask)
    result["preview_id"] = token
    if mode == "apply":
        try:
            result["output_path"] = publish_new_pdf(command.get("output_path"), candidate,
                                                    before_publish=lambda: _snapshot(command.get("path"), digest))
        except FileExistsError:
            _refuse("OUTPUT_EXISTS", "Choose a new destination PDF filename.")
        except RedactionRefusal:
            raise
        except (OSError, ValueError):
            _refuse("WRITE_FAILED", "The redacted copy could not be saved. Choose a writable folder and a new PDF filename.")
        result["output_sha256"] = sha256(candidate).hexdigest()
    return result


def _batch_areas(command, sizes):
    raw = command.get("areas")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_AREAS:
        _refuse("INVALID_RECT", "Choose 1 to 64 redaction rectangles.")
    areas = []
    by_page = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"page_index", "rect"}:
            _refuse("INVALID_RECT", "Each area needs one physical page and rectangle.")
        index = _index(item, len(sizes))
        rect = _rect(item)
        mask = _mask(rect, sizes[index][2], sizes[index][3])
        areas.append({"page_index": index, "rect": list(rect), "mask_pixels": list(mask)})
        by_page.setdefault(index, []).append(mask)
    return areas, by_page


def _batch_digest(parts):
    return sha256(json.dumps(parts, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")).hexdigest()


def _batch_receipt(batch_id, index, size, original_digest, masked_digest):
    return _batch_digest([BATCH_POLICY, batch_id, index, size,
                          original_digest, masked_digest])


def _reviewed_pages(command, affected):
    raw = command.get("reviewed_pages")
    if not isinstance(raw, list) or len(raw) != len(affected):
        _refuse("SOURCE_CHANGED", "Review every affected physical page before saving.")
    supplied = {}
    for entry in raw:
        if (not isinstance(entry, dict)
                or set(entry) != {"page_index", "page_preview_id"}
                or type(entry["page_index"]) is not int
                or entry["page_index"] not in affected
                or entry["page_index"] in supplied
                or not isinstance(entry["page_preview_id"], str)
                or len(entry["page_preview_id"]) != 64
                or any(ch not in "0123456789abcdef" for ch in entry["page_preview_id"])):
            _refuse("SOURCE_CHANGED", "The reviewed page list is missing, duplicated or unrelated.")
        supplied[entry["page_index"]] = entry["page_preview_id"]
    return supplied


def _run_batch(command, mode):
    expected = command.get("source_sha256")
    if not isinstance(expected, str) or len(expected) != 64:
        _refuse("SOURCE_CHANGED", "Pin the source revision before reviewing redactions.")
    source, digest = _snapshot(command.get("path"), expected)
    with _open_source(source) as pdf:
        labels, displays = _source_pages(pdf)
    sizes = _dimensions(source, len(labels), displays)
    areas, by_page = _batch_areas(command, sizes)
    affected = sorted(by_page)
    # Ordered areas, including overlaps and duplicates, are part of identity.
    # The dimensions of every page also bind a review to this exact layout.
    batch_id = _batch_digest([BATCH_POLICY, digest, areas, sizes])
    base = {"source_sha256": digest, "page_count": len(labels),
            "raster_dpi": RASTER_DPI, "batch_id": batch_id, "areas": areas}

    if mode == "preview":
        index = _index(command, len(labels))
        if index not in by_page:
            _refuse("INVALID_RECT", "Preview an affected physical page.")
        result = {**base, "page_index": index, "label": labels[index],
                  "width_pixels": sizes[index][2], "height_pixels": sizes[index][3]}
        with pdfium.PdfDocument(source) as document:
            original = _render(document, index, sizes[index])
            try:
                masked = _paint_black_many(original, by_page[index])
                original_digest = sha256(original.tobytes()).hexdigest()
                masked_digest = sha256(masked).hexdigest()
                result["page_preview_id"] = _batch_receipt(
                    batch_id, index, sizes[index], original_digest, masked_digest)
                if command.get("include_images") is True:
                    result["before_png"] = _preview_png(original)
                    result["after_png"] = _preview_png(
                        Image.frombytes("RGB", original.size, masked))
            finally:
                original.close()
        return result

    if mode != "apply":
        _refuse("INVALID_RECT", "Choose preview or apply for a batch.")
    if command.get("batch_id") != batch_id:
        _refuse("SOURCE_CHANGED", "The ordered redaction plan changed. Review it again.")
    reviewed = _reviewed_pages(command, affected)
    signatures = []
    with pdfium.PdfDocument(source) as document, pikepdf.Pdf.new() as out:
        for index, size in enumerate(sizes):
            original = _render(document, index, size)
            try:
                original_digest = sha256(original.tobytes()).hexdigest()
                masked = (_paint_black_many(original, by_page[index])
                          if index in by_page else original.tobytes())
                masked_digest = sha256(masked).hexdigest()
                signatures.append((original_digest, masked_digest, size[2], size[3]))
                if index in by_page:
                    receipt = _batch_receipt(batch_id, index, size,
                                             original_digest, masked_digest)
                    if reviewed[index] != receipt:
                        _refuse("SOURCE_CHANGED", "A reviewed page image changed. Preview every affected page again.")
                _append_image_page(out, size, masked)
            finally:
                original.close()
        stream = BytesIO()
        out.save(stream, min_version="1.4", object_stream_mode=pikepdf.ObjectStreamMode.disable,
                 deterministic_id=True)
        if stream.tell() > MAX_OUTPUT_BYTES:
            _refuse("UNSUPPORTED_PDF", "The image-only output would exceed 256 MiB.")
        candidate = stream.getvalue()
    output_digests = _verify_masks(candidate, signatures, sizes, by_page)
    verified_pages = []
    for index in affected:
        receipt = _batch_receipt(batch_id, index, sizes[index], signatures[index][0], output_digests[index])
        if receipt != reviewed[index]:
            _refuse("VERIFY_FAILED", "The saved masked pixels differ from the page preview.")
        verified_pages.append({"page_index": index, "page_preview_id": receipt})
    result = {**base, "verified_pages": verified_pages,
              "verified_page_count": len(output_digests)}
    try:
        result["output_path"] = publish_new_pdf(
            command.get("output_path"), candidate,
            before_publish=lambda: _snapshot(command.get("path"), digest))
    except FileExistsError:
        _refuse("OUTPUT_EXISTS", "Choose a new destination PDF filename.")
    except RedactionRefusal:
        raise
    except (OSError, ValueError):
        _refuse("WRITE_FAILED", "The redacted copy could not be saved. Choose a writable folder and a new PDF filename.")
    result["output_sha256"] = sha256(candidate).hexdigest()
    return result


def redaction_batch(command, mode):
    try:
        return _run_batch(command, mode)
    except RedactionRefusal:
        raise
    except (pikepdf.PdfError, pdfium.PdfiumError, OSError, ValueError, TypeError,
            KeyError, IndexError, OverflowError, RuntimeError, AttributeError, MemoryError):
        _refuse("UNSUPPORTED_PDF", "Choose a readable ordinary PDF within the 144 dpi raster limits.")


def redaction_batch_preview(command):
    return redaction_batch(command, "preview")


def redaction_batch_apply(command):
    return redaction_batch(command, "apply")


def redaction_copy(command, mode):
    try:
        return _run(command, mode)
    except RedactionRefusal:
        raise
    except (pikepdf.PdfError, pdfium.PdfiumError, OSError, ValueError, TypeError,
            KeyError, IndexError, OverflowError, RuntimeError, AttributeError, MemoryError):
        _refuse("UNSUPPORTED_PDF", "Choose a readable ordinary PDF within the 144 dpi raster limits.")


def redaction_copy_info(command):
    return redaction_copy(command, "info")


def redaction_copy_preview(command):
    return redaction_copy(command, "preview")


def redaction_copy_apply(command):
    return redaction_copy(command, "apply")
