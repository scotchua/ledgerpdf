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


def _refuse(code: str, message: str) -> None:
    raise ExtractRefusal(code, message)


def export_pages(command: dict) -> dict:
    path = command.get("path")
    if not isinstance(path, str):
        _refuse("PAGE_EXPORT_INVALID_PATH", "A source PDF path is required.")
    pages = command.get("pages")
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
        _refuse("PAGE_EXPORT_INVALID_PAGES", "Choose 1 to 500 pages.")
    fmt = command.get("format")
    if fmt not in VALID_FORMATS:
        _refuse("PAGE_EXPORT_INVALID_FORMAT", f"Format must be one of {sorted(VALID_FORMATS)}.")
    scale = command.get("scale", DEFAULT_SCALE)
    if not isinstance(scale, (int, float)) or not (MIN_SCALE <= scale <= MAX_SCALE):
        _refuse("PAGE_EXPORT_INVALID_SCALE", f"Scale must be between {MIN_SCALE} and {MAX_SCALE}.")
    output_dir = command.get("output_dir")
    if not isinstance(output_dir, str) or not os.path.isdir(output_dir):
        _refuse("PAGE_EXPORT_INVALID_OUTPUT_DIR", "Choose an existing output directory.")

    # Snapshot the source
    try:
        data, digest = read_pdf_snapshot(path, operation="Export pages")
    except OSError:
        _refuse("PAGE_EXPORT_SOURCE_CHANGED", "The source file is no longer available.")
    except ValueError as exc:
        _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", str(exc))

    # Open with pikepdf to get page count and validate
    try:
        with pikepdf.open(BytesIO(data)) as pdf:
            if pdf.is_encrypted:
                _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", "Encrypted PDFs cannot be exported.")
            page_count = len(pdf.pages)
    except pikepdf.PdfError:
        _refuse("PAGE_EXPORT_UNSUPPORTED_PDF", "The file is not a readable PDF.")

    # Validate page numbers
    for p in pages:
        if not isinstance(p, int) or not 1 <= p <= page_count:
            _refuse("PAGE_EXPORT_INVALID_PAGES", f"Page {p} is out of range (1–{page_count}).")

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

    # Render and save
    pdf_doc = pdfium.PdfDocument(data)
    try:
        for idx, page_num in enumerate(pages):
            page = pdf_doc[page_num - 1]  # 0-based
            if fmt == "text":
                textpage = page.get_textpage()
                try:
                    count = textpage.count_chars()
                    text = textpage.get_text_range(0, count) if count > 0 else ""
                finally:
                    textpage.close()
                with open(output_paths[idx], "w", encoding="utf-8") as f:
                    f.write(text)
            else:
                bitmap = page.render(scale=scale)
                try:
                    pil_image = bitmap.to_pil()
                finally:
                    bitmap.close()
                if fmt == "jpeg":
                    pil_image.save(output_paths[idx], "JPEG", quality=JPEG_QUALITY)
                else:
                    pil_image.save(output_paths[idx], "PNG")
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

    return {
        "files": output_paths,
        "pages": len(pages),
        "format": fmt,
    }
