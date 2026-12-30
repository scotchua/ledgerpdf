#!/usr/bin/env python3
"""Generate LedgerPDF's deterministic 200-page synthetic open benchmark."""

import argparse
import io
from hashlib import shake_256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

PAGE_COUNT = 200
TARGET_BYTES = 50 * 1024 * 1024
IMAGE_WIDTH = 512
IMAGE_HEIGHT = 506
LIGHT_GRAY = bytes(215 + index % 35 for index in range(256))


def page_templates() -> io.BytesIO:
    content = io.BytesIO()
    canvas = Canvas(content, pagesize=letter, pageCompression=0, invariant=1)
    canvas.setTitle("Synthetic Review Binder")
    canvas.setAuthor("LedgerPDF synthetic fixture")
    canvas.setSubject("Reproducible local open benchmark")
    for page in range(1, PAGE_COUNT + 1):
        canvas.setFont("Helvetica-Bold", 23)
        canvas.drawString(54, 728, "SYNTHETIC REVIEW BINDER")
        canvas.setFont("Helvetica", 13)
        canvas.drawString(54, 699, f"Physical page {page:03d} of {PAGE_COUNT}")
        canvas.setFont("Helvetica-Oblique", 10)
        canvas.drawString(54, 668, "Generated comparison chart")
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(54, 343, "Sample figures")
        canvas.drawRightString(558, 343, "Amount")
        canvas.setFont("Helvetica", 10)
        for index in range(6):
            y = 323 - 17 * index
            cents = page * 1549 + index * 14713
            canvas.drawString(54, y, f"Synthetic line {index + 1}")
            canvas.drawRightString(558, y, f"{cents // 100:,}.{cents % 100:02d}")
        if page == PAGE_COUNT:
            canvas.drawString(54, 196, "Raster calibration chart and tonal scale")
        canvas.setFont("Helvetica", 9)
        canvas.drawString(54, 44, "LedgerPDF verification fixture  |  Synthetic data")
        canvas.showPage()
    canvas.save()
    content.seek(0)
    return content


def chart_pixels(width: int, height: int, seed: str) -> bytes:
    texture = shake_256(seed.encode("ascii")).digest(width * height)
    pixels = bytearray(texture.translate(LIGHT_GRAY))
    for y in range(0, height, max(1, height // 12)):
        start = y * width
        pixels[start : start + width] = b"\x91" * width
    for x in range(0, width, max(1, width // 8)):
        pixels[x::width] = b"\xa9" * height
    for index in range(8):
        left = (2 * index + 1) * width // 16 + 3
        right = (2 * index + 2) * width // 16 - 3
        baseline = 5 * height // 6
        peak = baseline - (2 + texture[index] % 7) * height // 13
        for y in range(peak, baseline):
            start = y * width
            pixels[start + left : start + right] = bytes([60 + 12 * index]) * (right - left)
    return bytes(pixels)


def image_stream(pdf: pikepdf.Pdf, width: int, height: int, pixels: bytes) -> pikepdf.Stream:
    return pdf.make_stream(
        pixels,
        Type=Name.XObject,
        Subtype=Name.Image,
        ColorSpace=Name.DeviceGray,
        BitsPerComponent=8,
        Width=width,
        Height=height,
    )


def attach_image(
    pdf: pikepdf.Pdf,
    page: pikepdf.Page,
    name: str,
    stream: pikepdf.Stream,
    *,
    x: int,
    y: int,
    width: int,
    height: int,
) -> None:
    if "/XObject" not in page.Resources:
        page.Resources.XObject = Dictionary()
    page.Resources.XObject[Name(name)] = stream
    commands = f"q {width} 0 0 {height} {x} {y} cm {name} Do Q\n"
    page.contents_add(pdf.make_stream(commands.encode("ascii")))


def save_pdf(pdf: pikepdf.Pdf) -> bytes:
    result = io.BytesIO()
    pdf.save(
        result,
        compress_streams=False,
        object_stream_mode=pikepdf.ObjectStreamMode.disable,
        deterministic_id=True,
    )
    return result.getvalue()


def set_calibration(chart: pikepdf.Stream, scale: pikepdf.Stream, payload_bytes: int) -> None:
    # Keep the scale width in the same decimal range as the size is adjusted.
    # Every byte belongs to a visible grayscale sample.
    height, remainder = divmod(payload_bytes - 1024, IMAGE_WIDTH)
    width = 1024 + remainder
    if height < 32 or height > 4096:
        raise ValueError(f"Unexpected calibration raster height {height}")
    chart.Height = height
    chart.write(chart_pixels(IMAGE_WIDTH, height, "calibration-chart"))
    scale.Width = width
    scale.write(bytes(26 + 203 * x // (width - 1) for x in range(width)))


def make_binder() -> bytes:
    with pikepdf.open(page_templates()) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            chart = image_stream(
                pdf,
                IMAGE_WIDTH,
                IMAGE_HEIGHT,
                chart_pixels(IMAGE_WIDTH, IMAGE_HEIGHT, f"ledger-chart-{number}"),
            )
            attach_image(pdf, page, "/Chart", chart, x=54, y=362, width=504, height=284)

        last_page = pdf.pages[-1]
        calibration = image_stream(pdf, IMAGE_WIDTH, 32, bytes(IMAGE_WIDTH * 32))
        scale = image_stream(pdf, 1024, 1, bytes(1024))
        attach_image(
            pdf, last_page, "/Calibration", calibration, x=54, y=77, width=504, height=108
        )
        attach_image(pdf, last_page, "/ToneScale", scale, x=54, y=65, width=504, height=6)

        payload_bytes = IMAGE_WIDTH * 32 + 1024
        for _ in range(4):
            set_calibration(calibration, scale, payload_bytes)
            generated = save_pdf(pdf)
            difference = TARGET_BYTES - len(generated)
            if difference == 0:
                return generated
            payload_bytes += difference
        raise RuntimeError("Could not reach the exact byte size using visible raster data")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    if output.exists():
        parser.error(f"output already exists: {output}")
    binder = make_binder()
    with output.open("xb") as stream:
        stream.write(binder)
    print(f"{output}: {len(binder)} bytes")


if __name__ == "__main__":
    main()
