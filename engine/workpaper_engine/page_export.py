"""Export PDF pages as images or text, with immutable source snapshot."""
from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium

from .extract_pages import ExtractRefusal
from .pdf_snapshot import read_pdf_snapshot

MAX_PAGES = 500
VALID_FORMATS = {"png", "jpeg", "text"}
MIN_SCALE = 0.5
MAX_SCALE = 4.0
DEFAULT_SCALE = 2.0
JPEG_QUALITY = 90
MAX_PIXELS = 100_000_000


def _refuse(code: str, message: str) -> None:
    raise ExtractRefusal(code, message)


def export_pages(command: dict) -> dict:
    path = command.get("path")
    if not isinstance(path, str):
        _refuse("PAGE_EXPORT_INVALID_PATH", "A source PDF path is required.")
    pages = command.get("pages")
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
        _refuse("PAGE_EXPORT_INVALID_PAGES", "Choose 1 to 500 pages.")
    # Validate each entry is an integer (not bool, not list, etc.)
    for p in pages:
        if type(p) is not int:
            _refuse("PAGE_EXPORT_INVALID_PAGES", f"Invalid page number: {p}")
    # Reject duplicate page numbers early
    if len(set(pages)) != len(pages):
        _refuse("PAGE_EXPORT_INVALID_PAGES", "Duplicate page numbers are not allowed.")
    fmt = command.get("format")
    if fmt not in VALID_FORMATS:
        _refuse("PAGE_EXPORT_INVALID_FORMAT", f"Format must be one of {sorted(VALID_FORMATS)}.")
    scale = command.get("scale", DEFAULT_SCALE)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not (MIN_SCALE <= scale <= MAX_SCALE):
        _refuse("PAGE_EXPORT_INVALID_SCALE", f"Scale must be between {MIN_SCALE} and {MAX_SCALE}.")
    output_dir = command.get("output_dir")
    if not isinstance(output_dir, str) or not os.path.isdir(output_dir):
        _refuse("PAGE_EXPORT_INVALID_OUTPUT_DIR", "Choose an existing output directory.")

    # Snapshot the source
    try:
        data, digest = read_pdf_snapshot(path, operation="Export pages",
                                         expected=command.get("expected_sha256"))
    except OSError:
        _refuse("PAGE_EXPORT_SOURCE_CHANGED", "The source file is no longer available.")
    except ValueError as exc:
        _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", str(exc))

    # Open with pikepdf to get page count, dimensions, and validate
    try:
        with pikepdf.open(BytesIO(data)) as pdf:
            if pdf.is_encrypted:
                _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", "Encrypted PDFs cannot be exported.")
            page_count = len(pdf.pages)
            # Collect page dimensions (width, height in points)
            page_dims = {}
            for i, page in enumerate(pdf.pages, start=1):
                try:
                    mb = page.MediaBox
                    w = float(mb[2] - mb[0])
                    h = float(mb[3] - mb[1])
                    page_dims[i] = (w, h)
                except Exception:
                    _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", "The PDF contains a page with a missing or malformed MediaBox.")
    except pikepdf.PdfError:
        _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", "The file is not a readable PDF.")

    # Validate individual page numbers (reject bools, out-of-range)
    for p in pages:
        if type(p) is not int or not 1 <= p <= page_count:
            _refuse("PAGE_EXPORT_INVALID_PAGES", f"Page {p} is out of range (1–{page_count}).")

    # Check rendered pixel size before writing anything
    for p in pages:
        w, h = page_dims[p]
        if w * h * scale * scale > MAX_PIXELS:
            _refuse("PAGE_EXPORT_PAGE_TOO_LARGE",
                    f"Page {p} would produce an image larger than {MAX_PIXELS} pixels.")

    # Determine output filenames
    stem = Path(path).stem
    ext = {"png": "png", "jpeg": "jpg", "text": "txt"}[fmt]
    output_paths = []
    for p in pages:
        filename = f"{stem}-p{p:04d}.{ext}"
        output_path = os.path.join(output_dir, filename)
        output_paths.append(output_path)

    # Refuse if any target already exists
    existing = [p for p in output_paths if os.path.exists(p)]
    if existing:
        _refuse("PAGE_EXPORT_OUTPUT_EXISTS", f"Output file already exists: {existing[0]}")

    created = []
    try:
        # Render and save with exclusive creation
        try:
            pdf_doc = pdfium.PdfDocument(data)
        except Exception as e:
            _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", f"Failed to open PDF for rendering: {e}")
        try:
            for idx, page_num in enumerate(pages):
                page = pdf_doc[page_num - 1]  # 0-based
                try:
                    if fmt == "text":
                        textpage = page.get_textpage()
                        try:
                            count = textpage.count_chars()
                            text = textpage.get_text_range(0, count) if count > 0 else ""
                        finally:
                            textpage.close()
                        with open(output_paths[idx], "x", encoding="utf-8") as f:
                            created.append(output_paths[idx])
                            f.write(text)
                    else:
                        try:
                            bitmap = page.render(scale=scale)
                        except Exception as e:
                            _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", f"Failed to render page {page_num}: {e}")
                        try:
                            pil_image = bitmap.to_pil()
                        finally:
                            bitmap.close()
                        with open(output_paths[idx], "xb") as f:
                            created.append(output_paths[idx])
                            if fmt == "jpeg":
                                pil_image.save(f, "JPEG", quality=JPEG_QUALITY)
                            else:
                                pil_image.save(f, "PNG")
                finally:
                    page.close()
        finally:
            pdf_doc.close()

        # Verify source unchanged
        try:
            _, new_digest = read_pdf_snapshot(path, operation="Export pages")
        except Exception:
            _refuse("PAGE_EXPORT_SOURCE_CHANGED", "The source file could not be re-read.")
        if new_digest != digest:
            _refuse("PAGE_EXPORT_SOURCE_CHANGED", "The source file was modified during export.")
    except Exception:
        # Delete every file this call created
        for p in created:
            try:
                os.unlink(p)
            except OSError:
                pass
        raise

    return {
        "files": output_paths,
        "pages": len(pages),
        "format": fmt,
    }
