"""Write a stamped copy of a PDF with headers, footers, Bates numbers, and a diagonal watermark."""
from __future__ import annotations

import datetime
import math
import re
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Dictionary, Name, Rectangle

from .edit_copy_io import publish_new_pdf
from .geometry import page_geom, PageGeom
from .pdf_snapshot import read_pdf_snapshot


class StampRefusal(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")


def _validate_text(value: object, key: str) -> str:
    if not isinstance(value, str):
        raise StampRefusal("UNSUPPORTED_INPUT", f"{key} must be a string")
    if any(ord(c) < 32 for c in value):
        raise StampRefusal("UNSUPPORTED_INPUT", f"{key} contains control characters")
    return value


def _validate_bates_prefix(prefix: object) -> str:
    if not isinstance(prefix, str):
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_prefix must be a string")
    if len(prefix) > 20:
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_prefix must be at most 20 characters")
    if not re.fullmatch(r"[A-Za-z0-9_-]*", prefix):
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_prefix may only contain letters, digits, dash, underscore")
    return prefix


def _validate_watermark(text: object) -> str:
    if not isinstance(text, str):
        raise StampRefusal("UNSUPPORTED_INPUT", "watermark must be a string")
    if len(text) > 40:
        raise StampRefusal("UNSUPPORTED_INPUT", "watermark must be at most 40 characters")
    if any(ord(c) < 32 for c in text):
        raise StampRefusal("UNSUPPORTED_INPUT", "watermark contains control characters")
    return text


def _validate_date(date_str: object) -> str | None:
    if date_str is None:
        return None
    if not isinstance(date_str, str):
        raise StampRefusal("UNSUPPORTED_INPUT", "date must be a string")
    try:
        datetime.date.fromisoformat(date_str)
    except ValueError:
        raise StampRefusal("UNSUPPORTED_INPUT", "date must be YYYY-MM-DD")
    return date_str


def _validate_font_size(size: object) -> float:
    if not isinstance(size, (int, float)):
        raise StampRefusal("UNSUPPORTED_INPUT", "font_size must be a number")
    if not (6 <= size <= 24):
        raise StampRefusal("UNSUPPORTED_INPUT", "font_size must be between 6 and 24")
    return float(size)


def _validate_bates_start(start: object) -> int:
    if not isinstance(start, int):
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_start must be an integer")
    if start < 1:
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_start must be >= 1")
    return start


def _validate_bates_digits(digits: object) -> int:
    if not isinstance(digits, int):
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_digits must be an integer")
    if not (1 <= digits <= 10):
        raise StampRefusal("UNSUPPORTED_INPUT", "bates_digits must be between 1 and 10")
    return digits


def _build_overlay(
    geom: PageGeom,
    page_index: int,
    page_count: int,
    header: dict | None,
    footer: dict | None,
    bates_number: str | None,
    watermark: str | None,
    font_size: float,
    date_str: str,
) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.lib.colors import Color
    from reportlab.pdfgen import canvas

    from .geometry import visual_to_user

    crop_w = geom.crop_w
    crop_h = geom.crop_h
    display_w, display_h = geom.display_size
    rotate = geom.rotate

    top_margin = 0.4 * inch
    bottom_margin = 0.4 * inch
    left_margin = 0.5 * inch
    right_margin = 0.5 * inch

    packet = BytesIO()
    c = canvas.Canvas(packet, pagesize=(crop_w, crop_h))
    c.setFont("Helvetica", font_size)

    def _substitute(text: str) -> str:
        return (
            text.replace("{page}", str(page_index + 1))
            .replace("{pages}", str(page_count))
            .replace("{date}", date_str)
            .replace("{bates}", bates_number or "")
        )

    # Helper to draw a text element at a visual position
    def _draw_text(
        text: str,
        nx: float,
        ny: float,
        align: str,  # "left", "center", "right"
        extra_rotation: float = 0.0,
        size: float | None = None,
        middle: bool = False,
    ) -> None:
        if not text:
            return
        ux, uy = visual_to_user(geom, nx, ny)
        c.saveState()
        # The overlay page starts at 0,0 and add_overlay places it on the
        # CropBox, so draw relative to the CropBox origin, not absolute user space.
        c.translate(ux - geom.crop[0], uy - geom.crop[1])
        c.rotate(rotate + extra_rotation)
        # Measure at the size actually set on the canvas, or centering is off.
        width = c.stringWidth(text, "Helvetica", size or font_size)
        # middle: put the middle of the capitals (about 0.36 em up) on the point, not the baseline.
        baseline = -0.36 * (size or font_size) if middle else 0
        if align == "center":
            c.drawString(-width / 2, baseline, text)
        elif align == "right":
            c.drawString(-width, baseline, text)
        else:
            c.drawString(0, baseline, text)
        c.restoreState()

    # Header
    if header:
        header_ny = top_margin / display_h  # distance from top edge
        for key, align, nx_default in [
            ("left", "left", left_margin / display_w),
            ("center", "center", 0.5),
            ("right", "right", 1.0 - right_margin / display_w),
        ]:
            raw = header.get(key)
            if raw:
                text = _substitute(raw)
                if text:
                    _draw_text(text, nx_default, header_ny, align)

    # Footer
    if footer:
        footer_ny = 1.0 - bottom_margin / display_h  # distance from top edge (ny down)
        for key, align, nx_default in [
            ("left", "left", left_margin / display_w),
            ("center", "center", 0.5),
            ("right", "right", 1.0 - right_margin / display_w),
        ]:
            raw = footer.get(key)
            if raw:
                text = _substitute(raw)
                if text:
                    _draw_text(text, nx_default, footer_ny, align)

    # Watermark
    if watermark:
        # light grey, 30% opacity, rotated 45 degrees relative to the page
        c.setFillColor(Color(0.75, 0.75, 0.75, alpha=0.3))
        diagonal = math.hypot(display_w, display_h)
        target_width = 0.6 * diagonal
        w_per_pt = c.stringWidth(watermark, "Helvetica", 1)
        wm_font_size = target_width / w_per_pt if w_per_pt > 0 else 12
        c.setFont("Helvetica", wm_font_size)
        _draw_text(watermark, 0.5, 0.5, "center", extra_rotation=45.0, size=wm_font_size, middle=True)
        # reset colour
        c.setFillColorRGB(0, 0, 0)

    c.save()
    packet.seek(0)
    return packet.read()


def stamp_copy(command: dict) -> dict:
    path = command.get("path")
    output_path = command.get("output_path")
    if not isinstance(path, str) or not isinstance(output_path, str):
        raise StampRefusal("UNSUPPORTED_INPUT", "Provide source and output paths.")
    output = Path(output_path)
    if output.suffix.lower() != ".pdf":
        raise StampRefusal("UNSUPPORTED_INPUT", "Output path must end with .pdf.")
    if not output.parent.is_dir():
        raise StampRefusal("UNSUPPORTED_INPUT", "Output directory does not exist.")
    if output.exists():
        raise StampRefusal("SANITIZE_OUTPUT_EXISTS", "Output file already exists.")

    try:
        data, _digest = read_pdf_snapshot(path, operation="Stamp copy",
                                         expected=command.get("expected_sha256"))
    except OSError:
        raise StampRefusal("SANITIZE_SOURCE_CHANGED", "The saved source is no longer available.") from None
    except ValueError as exc:
        raise StampRefusal("UNSUPPORTED_INPUT", str(exc)) from exc

    original_hash = sha256(data).hexdigest()

    # Validate stamp parameters
    header = command.get("header")
    footer = command.get("footer")
    bates_prefix = command.get("bates_prefix")
    watermark = command.get("watermark")

    if not any([header, footer, bates_prefix, watermark]):
        raise StampRefusal("NOTHING_TO_STAMP", "At least one of header, footer, bates_prefix, watermark must be provided.")

    if header is not None:
        if not isinstance(header, dict):
            raise StampRefusal("UNSUPPORTED_INPUT", "header must be a dict")
        for key in ("left", "center", "right"):
            val = header.get(key)
            if val is not None:
                _validate_text(val, f"header.{key}")
    if footer is not None:
        if not isinstance(footer, dict):
            raise StampRefusal("UNSUPPORTED_INPUT", "footer must be a dict")
        for key in ("left", "center", "right"):
            val = footer.get(key)
            if val is not None:
                _validate_text(val, f"footer.{key}")

    bates_start = command.get("bates_start", 1)
    bates_digits = command.get("bates_digits", 6)
    if bates_prefix is not None:
        _validate_bates_prefix(bates_prefix)
        _validate_bates_start(bates_start)
        _validate_bates_digits(bates_digits)

    if watermark is not None:
        _validate_watermark(watermark)

    font_size = _validate_font_size(command.get("font_size", 9))

    date_str = command.get("date")
    if date_str is None:
        date_str = datetime.date.today().isoformat()
    else:
        _validate_date(date_str)

    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False, inherit_page_attributes=True)
    except pikepdf.PasswordError:
        raise StampRefusal("UNSUPPORTED_INPUT", "Encrypted PDFs cannot be stamped.") from None
    except pikepdf.PdfError as exc:
        raise StampRefusal("UNSUPPORTED_INPUT", str(exc)) from exc

    try:
        page_count = len(pdf.pages)
        if page_count == 0:
            raise StampRefusal("UNSUPPORTED_INPUT", "PDF has no pages")

        # Determine if Bates should be placed at footer right automatically
        auto_bates_footer = False
        if bates_prefix is not None:
            uses_bates = False
            for section in (header, footer):
                if section:
                    for key in ("left", "center", "right"):
                        val = section.get(key, "")
                        if isinstance(val, str) and "{bates}" in val:
                            uses_bates = True
                            break
            if not uses_bates:
                auto_bates_footer = True

        first_bates: str | None = None
        last_bates: str | None = None

        for page_idx in range(page_count):
            page = pdf.pages[page_idx]
            geom = page_geom(page)

            bates_number: str | None = None
            if bates_prefix is not None:
                num = bates_start + page_idx
                bates_number = f"{bates_prefix}{num:0{bates_digits}d}"
                if first_bates is None:
                    first_bates = bates_number
                last_bates = bates_number

            effective_footer = None
            if footer is not None:
                effective_footer = dict(footer)
            if auto_bates_footer:
                if effective_footer is None:
                    effective_footer = {}
                effective_footer["right"] = bates_number

            overlay_bytes = _build_overlay(
                geom=geom,
                page_index=page_idx,
                page_count=page_count,
                header=header,
                footer=effective_footer,
                bates_number=bates_number,
                watermark=watermark,
                font_size=font_size,
                date_str=date_str,
            )

            overlay_pdf = pikepdf.open(BytesIO(overlay_bytes))
            overlay_page = overlay_pdf.pages[0]
            crop = geom.crop
            rect = Rectangle(crop[0], crop[1], crop[2], crop[3])
            page.add_overlay(overlay_page, rect)

        buffer = BytesIO()
        pdf.save(buffer, deterministic_id=True)
        out_data = buffer.getvalue()

        def _check_source_unchanged() -> None:
            try:
                current_data = Path(path).read_bytes()
            except OSError:
                raise StampRefusal("SANITIZE_SOURCE_CHANGED", "The saved source is no longer available.") from None
            if sha256(current_data).hexdigest() != original_hash:
                raise StampRefusal("SANITIZE_SOURCE_MODIFIED", "Source was modified during stamping.")

        try:
            published = publish_new_pdf(str(output), out_data, before_publish=_check_source_unchanged)
        except FileExistsError:
            raise StampRefusal("SANITIZE_OUTPUT_EXISTS", "Output file already exists.") from None

        return {
            "source_sha256": original_hash,
            "page_count": page_count,
            "first_bates": first_bates,
            "last_bates": last_bates,
            "output_path": published,
            "output_sha256": sha256(out_data).hexdigest(),
        }
    finally:
        pdf.close()
