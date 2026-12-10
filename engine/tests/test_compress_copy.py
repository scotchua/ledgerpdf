"""Tests for compress_copy."""
from __future__ import annotations

import hashlib
import io
import os
import pathlib
import zlib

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


def _make_flate_image_pdf(path, image_size=(3000, 3000), mediabox=(0, 0, 612, 792)):
    pdf = pikepdf.Pdf.new()
    width, height = image_size
    raw = bytearray(width * height * 3)
    for i in range(0, len(raw), 3):
        raw[i] = 255
        raw[i+1] = 0
        raw[i+2] = 0
    compressed = zlib.compress(bytes(raw))
    img_stream = pdf.make_stream(compressed)
    img_stream["/Type"] = Name.XObject
    img_stream["/Subtype"] = Name.Image
    img_stream["/Width"] = width
    img_stream["/Height"] = height
    img_stream["/BitsPerComponent"] = 8
    img_stream["/ColorSpace"] = Name.DeviceRGB
    img_stream["/Filter"] = Name.FlateDecode
    resources = Dictionary(XObject=Dictionary(Img0=img_stream))
    page = pikepdf.Page(pikepdf.Dictionary(
        Type=Name.Page,
        MediaBox=Array(list(mediabox)),
        Resources=resources,
    ))
    content = f"q {mediabox[2]} 0 0 {mediabox[3]} 0 0 cm /Img0 Do Q".encode()
    page.obj["/Contents"] = pdf.make_stream(content)
    pdf.pages.append(page)
    pdf.save(path, compress_streams=False)
    return path


def _make_indexed_image_pdf(path, mediabox=(0, 0, 612, 792)):
    pdf = pikepdf.Pdf.new()
    lookup_data = bytearray(256 * 3)
    for i in range(256):
        lookup_data[i*3] = i
        lookup_data[i*3+1] = 255 - i
        lookup_data[i*3+2] = 128
    lookup_stream = pdf.make_stream(bytes(lookup_data))
    img_data = bytearray(10 * 10)
    for i in range(100):
        img_data[i] = i % 256
    img_stream = pdf.make_stream(bytes(img_data))
    img_stream["/Type"] = Name.XObject
    img_stream["/Subtype"] = Name.Image
    img_stream["/Width"] = 10
    img_stream["/Height"] = 10
    img_stream["/BitsPerComponent"] = 8
    img_stream["/ColorSpace"] = Array([Name.Indexed, Name.DeviceRGB, 255, lookup_stream])
    resources = Dictionary(XObject=Dictionary(Img0=img_stream))
    page = pikepdf.Page(pikepdf.Dictionary(
        Type=Name.Page,
        MediaBox=Array(list(mediabox)),
        Resources=resources,
    ))
    content = f"q {mediabox[2]} 0 0 {mediabox[3]} 0 0 cm /Img0 Do Q".encode()
    page.obj["/Contents"] = pdf.make_stream(content)
    pdf.pages.append(page)
    pdf.save(path, compress_streams=False)
    return path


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

    def test_downsample_flate_image(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_flate_image_pdf(src, image_size=(3000, 3000), mediabox=(0, 0, 612, 792))
        out = tmp_path / "out.pdf"
        result = compress_copy({"path": str(src), "output_path": str(out), "max_image_dpi": 150})
        assert result["images_downsampled"] == 1
        assert result["images_skipped"] == 0
        with pikepdf.open(out) as f:
            page = f.pages[0]
            resources = page.obj.get("/Resources", {})
            xobject = resources.get("/XObject", {})
            for name, ref in xobject.items():
                obj = ref
                if isinstance(obj, Stream) and obj.get("/Subtype") == Name.Image:
                    assert obj.get("/Width") < 3000
                    assert obj.get("/Filter") == Name.DCTDecode
                    break
            else:
                pytest.fail("No image found")

    def test_indexed_image_skipped(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_indexed_image_pdf(src)
        out = tmp_path / "out.pdf"
        result = compress_copy({"path": str(src), "output_path": str(out), "max_image_dpi": 150})
        assert result["images_downsampled"] == 0
        assert result["images_skipped"] == 1
        with pikepdf.open(out) as f:
            page = f.pages[0]
            xobj = page.obj["/Resources"]["/XObject"]["/Img0"]
            assert xobj.get("/Width") == 10
            assert xobj.get("/Height") == 10
            assert xobj.get("/Filter") != Name.DCTDecode

    def test_openaction_accepted(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src)
        pdf = pikepdf.open(src, allow_overwriting_input=True)
        dest = pikepdf.Array([pdf.pages[0].obj, Name.XYZ, None, None, None])
        action = pikepdf.Dictionary(Type=Name.Action, S=Name.GoTo, D=dest)
        pdf.Root["/OpenAction"] = action
        pdf.save(src)
        pdf.close()
        out = tmp_path / "out.pdf"
        # Should not raise
        result = compress_copy({"path": str(src), "output_path": str(out)})
        assert out.exists()

    def test_max_image_dpi_refused(self, tmp_path):
        src = tmp_path / "source.pdf"
        _make_uncompressed_pdf(src)
        out = tmp_path / "out.pdf"
        with pytest.raises(CompressRefusal, match="COMPRESS_INVALID_DPI"):
            compress_copy({"path": str(src), "output_path": str(out), "max_image_dpi": 71})
        with pytest.raises(CompressRefusal, match="COMPRESS_INVALID_DPI"):
            compress_copy({"path": str(src), "output_path": str(out), "max_image_dpi": 601})
