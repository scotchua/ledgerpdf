"""Write a smaller copy of a PDF by compressing streams and optionally downsampling images."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
import os

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream

from .edit_copy_io import publish_new_pdf
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot

MAX_IMAGE_DPI = 600
MIN_IMAGE_DPI = 72


class CompressRefusal(ValueError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")


def _unsupported(detail):
    raise CompressRefusal("COMPRESS_UNSUPPORTED_PDF", detail)


def _snapshot(path, expected=None):
    try:
        data, digest = read_pdf_snapshot(path, operation="Compress copy")
    except OSError:
        raise CompressRefusal("COMPRESS_SOURCE_CHANGED", "The saved source is no longer available.") from None
    except ValueError as exc:
        _unsupported(str(exc))
    if expected is not None and digest != expected:
        raise CompressRefusal("COMPRESS_SOURCE_CHANGED", "The source changed. Choose it again.")
    return data, digest


def _open(data):
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False, inherit_page_attributes=True)
    except (pikepdf.PdfError, pikepdf.PasswordError):
        _unsupported("Choose a readable, unencrypted ordinary PDF.")
    if pdf.is_encrypted:
        pdf.close()
        _unsupported("Encrypted PDFs cannot be compressed.")
    return pdf


def _preflight(pdf):
    root = pdf.Root
    if "/Perms" in root:
        _unsupported("The PDF contains digital signatures.")
    acroform = root.get("/AcroForm")
    if isinstance(acroform, Dictionary) and "/SigFlags" in acroform:
        _unsupported("The PDF contains digital signatures.")
    for obj in pdf.objects:
        if isinstance(obj, Dictionary) and obj.get("/Type") == Name.Sig:
            _unsupported("The PDF contains digital signatures.")
        if isinstance(obj, Dictionary) and "/ByteRange" in obj:
            _unsupported("The PDF contains digital signatures.")
    if pdf.is_encrypted:
        _unsupported("Encrypted PDFs cannot be compressed.")
    if not 1 <= len(pdf.pages) <= 500:
        _unsupported("Choose a PDF with 1 to 500 pages.")
    return len(pdf.pages)


def _image_info(xobj):
    subtype = xobj.get("/Subtype")
    if subtype != Name.Image:
        return None
    width = xobj.get("/Width")
    height = xobj.get("/Height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return None
    bpc = xobj.get("/BitsPerComponent", 8)
    if bpc != 8:
        return None
    if xobj.get("/ImageMask", False):
        return None
    cs = xobj.get("/ColorSpace")
    if isinstance(cs, Name):
        if cs not in (Name.DeviceRGB, Name.DeviceGray):
            return None
    elif isinstance(cs, Array) and len(cs) > 0 and cs[0] == Name.ICCBased:
        return None
    else:
        return None
    smask = "/SMask" in xobj
    decode = "/Decode" in xobj
    return (width, height, bpc, cs, smask, decode)


def _effective_dpi(image_width, page_mediabox_width_pt):
    if page_mediabox_width_pt <= 0:
        return None
    inches = page_mediabox_width_pt / 72.0
    if inches <= 0:
        return None
    return image_width / inches


def _downsample_image(xobj, max_dpi, page_mediabox_width_pt):
    from PIL import Image

    info = _image_info(xobj)
    if info is None:
        return False, "not_image"
    width, height, bpc, cs, smask, decode = info
    if smask or decode:
        return False, "smask_or_decode"
    dpi = _effective_dpi(width, page_mediabox_width_pt)
    if dpi is None or dpi <= max_dpi:
        return False, "dpi_ok"
    try:
        img = pikepdf.PdfImage(xobj).as_pil_image()
    except Exception:
        return False, "decode_error"
    if img.mode not in ("RGB", "L"):
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        else:
            return False, "unsupported_mode"
    factor = max_dpi / dpi
    new_width = max(1, int(width * factor))
    new_height = max(1, int(height * factor))
    img = img.resize((new_width, new_height), Image.LANCZOS)
    out = BytesIO()
    img.save(out, format="JPEG", quality=85)
    jpeg_data = out.getvalue()
    xobj.write(jpeg_data)
    for key in ("/Filter", "/DecodeParms", "/DL", "/Decode", "/SMask"):
        if key in xobj:
            del xobj[key]
    xobj["/Filter"] = Name.DCTDecode
    xobj["/Width"] = new_width
    xobj["/Height"] = new_height
    xobj["/BitsPerComponent"] = 8
    if img.mode == "L":
        xobj["/ColorSpace"] = Name.DeviceGray
    else:
        xobj["/ColorSpace"] = Name.DeviceRGB
    return True, None


def compress_copy(command: dict) -> dict:
    path = command.get("path")
    output_path = command.get("output_path")
    if not isinstance(path, str) or not isinstance(output_path, str):
        raise CompressRefusal("COMPRESS_INVALID_ARGS", "Provide path and output_path.")
    if not output_path.lower().endswith(".pdf"):
        raise CompressRefusal("COMPRESS_INVALID_OUTPUT", "Output path must end with .pdf.")
    max_dpi = command.get("max_image_dpi")
    if max_dpi is not None:
        if not isinstance(max_dpi, int) or not MIN_IMAGE_DPI <= max_dpi <= MAX_IMAGE_DPI:
            raise CompressRefusal("COMPRESS_INVALID_DPI", f"max_image_dpi must be an integer between {MIN_IMAGE_DPI} and {MAX_IMAGE_DPI}.")
    source_data, source_digest = _snapshot(path, command.get("expected_sha256"))
    bytes_before = len(source_data)
    with _open(source_data) as pdf:
        page_count = _preflight(pdf)
        images_downsampled = 0
        images_skipped = 0
        if max_dpi is not None:
            for page in pdf.pages:
                mediabox = page.obj.get("/MediaBox")
                if not isinstance(mediabox, Array) or len(mediabox) != 4:
                    continue
                try:
                    width_pt = float(mediabox[2]) - float(mediabox[0])
                except (ValueError, TypeError):
                    continue
                if width_pt <= 0:
                    continue
                resources = page.obj.get("/Resources", Dictionary())
                if not isinstance(resources, Dictionary):
                    continue
                xobject = resources.get("/XObject", Dictionary())
                if not isinstance(xobject, Dictionary):
                    continue
                for name, ref in xobject.items():
                    obj = ref
                    if not isinstance(obj, Stream):
                        continue
                    info = _image_info(obj)
                    if info is None:
                        images_skipped += 1
                        continue
                    success, reason = _downsample_image(obj, max_dpi, width_pt)
                    if success:
                        images_downsampled += 1
                    else:
                        images_skipped += 1
        buffer = BytesIO()
        pdf.save(buffer, compress_streams=True, recompress_flate=True,
                 object_stream_mode=pikepdf.ObjectStreamMode.generate,
                 deterministic_id=True)
        output_data = buffer.getvalue()
        if len(output_data) > MAX_SOURCE_BYTES:
            _unsupported("The compressed copy exceeds 128 MiB.")
    with _open(output_data) as verify_pdf:
        if len(verify_pdf.pages) != page_count:
            raise CompressRefusal("COMPRESS_VERIFY_FAILED", "The compressed copy has a different page count.")
    try:
        result_path = publish_new_pdf(output_path, output_data,
                                      before_publish=lambda: _snapshot(path, source_digest))
    except FileExistsError:
        raise CompressRefusal("COMPRESS_OUTPUT_EXISTS", "Choose a new destination filename.") from None
    bytes_after = len(output_data)
    return {
        "output_path": result_path,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "images_downsampled": images_downsampled,
        "images_skipped": images_skipped,
    }
