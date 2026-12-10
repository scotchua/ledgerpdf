"""Tests for compress_copy."""
from __future__ import annotations

import hashlib
import io
import os
import pathlib

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pytest
from PIL import Image

from workpaper_engine.compress_copy import compress_copy, CompressRefusal


def _make_uncompressed_pdf(path, extra_content_size=500_000):
    """Create a PDF with a large uncompressed content stream."""
    pdf = pikepdf.Pdf.new()
    page = pikepdf.Page(pikepdf.Dictionary(
        Type=Name.Page,
        MediaBox=Array([0, 0, 612, 792]),
        Resources=Dictionary(),
    ))
    # Create a large content stream
    content = b"0 0 m\n" * (extra_content_size // 6)  # approximate
    stream = pdf.make_stream(content)
    page.obj["/Contents"] = stream
    pdf.pages.append(page)
    pdf.save(path, compress_streams=False)
    return path


def _make_image_pdf(path, image_size=(3000, 3000), mediabox=(0, 0, 612, 792)):
    """Create a PDF with a single RGB image drawn on the page."""
    pdf = pikepdf.Pdf.new()
    # Create image
    img = Image.new("RGB", image_size, color=(255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    jpeg_data = buf.getvalue()
    # Create image XObject
    img_stream = pdf.make_stream(jpeg_data)
    img_stream["/Type"] = Name.XObject
    img_stream["/Subtype"] = Name.Image
    img_stream["/Width"] = image_size[0]
    img_stream["/Height"] = image_size[1]
    img_stream["/BitsPerComponent"] = 8
    img_stream["/ColorSpace"] = Name.DeviceRGB
    img_stream["/Filter"] = Name.DCTDecode
    # Create page
    resources = Dictionary(XObject=Dictionary(Img0=img_stream))
    page = pikepdf.Page(pikepdf.Dictionary(
        Type=Name.Page,
        MediaBox=Array(list(mediabox)),
        Resources=resources,
    ))
    # Content stream: draw image full page
    content = f"q {mediabox[2]} 0 0 {mediabox[3]} 0 0 cm /Img0 Do Q".encode()
    page.obj["/Contents"] = pdf.make_stream(content)
    pdf.pages.append(page)
    pdf.save(path, compress_streams=False)
    return path


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class TestCompressCopy:
    def test_compress_reduces_size(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src, extra_content_size=200_000)
        out = tmp_path / "out.pdf"
        result = compress_copy({"path": str(src), "output_path": str(out)})
        assert result["bytes_after"] < result["bytes_before"]
        assert result["images_downsampled"] == 0
        assert result["images_skipped"] == 0
        assert out.exists()
        # Verify page count
        with pikepdf.open(out) as f:
            assert len(f.pages) == 1

    def test_downsample_image(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_image_pdf(src, image_size=(3000, 3000), mediabox=(0, 0, 612, 792))
        out = tmp_path / "out.pdf"
        result = compress_copy({"path": str(src), "output_path": str(out), "max_image_dpi": 150})
        assert result["images_downsampled"] == 1
        assert result["images_skipped"] == 0
        assert result["bytes_after"] < result["bytes_before"]
        with pikepdf.open(out) as f:
            assert len(f.pages) == 1

    def test_existing_output_refused(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src)
        out = tmp_path / "out.pdf"
        out.write_text("existing")
        with pytest.raises(CompressRefusal, match="COMPRESS_OUTPUT_EXISTS"):
            compress_copy({"path": str(src), "output_path": str(out)})

    def test_source_bytes_unchanged(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src)
        digest_before = _sha256_file(src)
        out = tmp_path / "out.pdf"
        compress_copy({"path": str(src), "output_path": str(out)})
        digest_after = _sha256_file(src)
        assert digest_before == digest_after

    def test_encrypted_pdf_refused(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src)
        # Encrypt the PDF
        pdf = pikepdf.open(src, allow_overwriting_input=True)
        pdf.save(src, encryption=pikepdf.Encryption(owner="pass", user="pass"))
        pdf.close()
        out = tmp_path / "out.pdf"
        with pytest.raises(CompressRefusal, match="COMPRESS_UNSUPPORTED_PDF"):
            compress_copy({"path": str(src), "output_path": str(out)})

    def test_signed_pdf_refused(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src)
        # Add a /Perms entry to the catalog to simulate a signed PDF
        pdf = pikepdf.open(src, allow_overwriting_input=True)
        pdf.Root["/Perms"] = pikepdf.Dictionary()
        pdf.save(src)
        pdf.close()
        out = tmp_path / "out.pdf"
        with pytest.raises(CompressRefusal, match="COMPRESS_UNSUPPORTED_PDF"):
            compress_copy({"path": str(src), "output_path": str(out)})
