"""Tests for stamp_copy."""
from __future__ import annotations

import io
from hashlib import sha256
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.stamp_copy import stamp_copy, StampRefusal


def _make_pdf(pages: int = 3, rotate: int = 0) -> bytes:
    """Create a simple PDF with given number of pages."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for i in range(pages):
        c.drawString(72, 72, f"Page {i+1}")
        c.showPage()
    c.save()
    buf.seek(0)
    data = buf.read()
    if rotate != 0:
        pdf = pikepdf.open(io.BytesIO(data))
        for page in pdf.pages:
            page.Rotate = rotate
        out = io.BytesIO()
        pdf.save(out)
        pdf.close()
        data = out.getvalue()
    return data


def _extract_text(pdf_data: bytes) -> list[str]:
    """Extract text from each page using pypdfium2."""
    pdf = pdfium.PdfDocument(pdf_data)
    texts: list[str] = []
    for i in range(len(pdf)):
        page = pdf[i]
        textpage = page.get_textpage()
        text = textpage.get_text_range()
        texts.append(text)
    return texts


class TestStampCopy:
    def test_footer_page_numbers(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(3))
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "footer": {"center": "Page {page} of {pages}"},
        }
        result = stamp_copy(cmd)
        assert result["page_count"] == 3
        assert result["first_bates"] is None
        assert result["last_bates"] is None
        assert Path(result["output_path"]).exists()
        texts = _extract_text(Path(result["output_path"]).read_bytes())
        assert "Page 1 of 3" in texts[0]
        assert "Page 2 of 3" in texts[1]
        assert "Page 3 of 3" in texts[2]

    def test_bates_footer_right(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(3))
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "bates_prefix": "ABC",
            "bates_start": 7,
            "bates_digits": 4,
        }
        result = stamp_copy(cmd)
        assert result["first_bates"] == "ABC0007"
        assert result["last_bates"] == "ABC0009"
        texts = _extract_text(Path(result["output_path"]).read_bytes())
        for i, text in enumerate(texts):
            expected = f"ABC{7+i:04d}"
            assert expected in text

    def test_watermark_appears(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(3))
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "watermark": "DRAFT",
        }
        result = stamp_copy(cmd)
        texts = _extract_text(Path(result["output_path"]).read_bytes())
        for text in texts:
            assert "DRAFT" in text

    @pytest.mark.parametrize("rotate", [0, 90])
    def test_watermark_is_centered(self, tmp_path: Path, rotate: int) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(1, rotate=rotate))
        result = stamp_copy({"path": str(source), "output_path": str(tmp_path / "out.pdf"), "watermark": "DRAFT"})
        def render(path: str):
            pdf = pdfium.PdfDocument(path)
            try:
                return pdf[0].render(scale=0.5).to_pil().convert("L")
            finally:
                pdf.close()

        before, after = render(str(source)), render(result["output_path"])
        width, height = after.size
        old, new = before.load(), after.load()
        # Only the pixels the watermark changed; the page's own text is left out.
        xs, ys = [], []
        for y in range(height):
            for x in range(width):
                if abs(old[x, y] - new[x, y]) > 3:
                    xs.append(x)
                    ys.append(y)
        assert xs, "no watermark pixels"
        cx = (min(xs) + max(xs)) / 2 / width
        cy = (min(ys) + max(ys)) / 2 / height
        assert abs(cx - 0.5) < 0.05 and abs(cy - 0.5) < 0.05, (cx, cy)

    def test_rotated_page_footer(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(1, rotate=90))
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "footer": {"center": "Page {page} of {pages}"},
        }
        result = stamp_copy(cmd)
        texts = _extract_text(Path(result["output_path"]).read_bytes())
        assert "Page 1 of 1" in texts[0]

    def test_nothing_to_stamp_refuses(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(1))
        output = tmp_path / "out.pdf"
        cmd = {"path": str(source), "output_path": str(output)}
        with pytest.raises(StampRefusal) as exc:
            stamp_copy(cmd)
        assert "NOTHING_TO_STAMP" in str(exc.value)

    def test_bad_bates_prefix_refuses(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(1))
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "bates_prefix": "AB C",
        }
        with pytest.raises(StampRefusal) as exc:
            stamp_copy(cmd)
        assert "UNSUPPORTED_INPUT" in str(exc.value)

    def test_control_character_refuses(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(1))
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "header": {"left": "Hello\x00World"},
        }
        with pytest.raises(StampRefusal) as exc:
            stamp_copy(cmd)
        assert "UNSUPPORTED_INPUT" in str(exc.value)

    def test_existing_output_refuses(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        source.write_bytes(_make_pdf(1))
        output = tmp_path / "out.pdf"
        output.write_text("existing")
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "footer": {"center": "test"},
        }
        with pytest.raises(StampRefusal) as exc:
            stamp_copy(cmd)
        assert "SANITIZE_OUTPUT_EXISTS" in str(exc.value)

    def test_source_unchanged(self, tmp_path: Path) -> None:
        source = tmp_path / "source.pdf"
        data = _make_pdf(2)
        source.write_bytes(data)
        original_hash = sha256(data).hexdigest()
        output = tmp_path / "out.pdf"
        cmd = {
            "path": str(source),
            "output_path": str(output),
            "footer": {"center": "test"},
        }
        stamp_copy(cmd)
        assert sha256(source.read_bytes()).hexdigest() == original_hash


def test_footer_stays_inside_an_offset_cropbox(tmp_path):
    src = tmp_path / "crop.pdf"
    data = _make_pdf(pages=1)
    with pikepdf.open(io.BytesIO(data)) as pdf:
        pdf.pages[0].obj.CropBox = pikepdf.Array([100, 150, 500, 650])
        out = io.BytesIO()
        pdf.save(out)
    src.write_bytes(out.getvalue())
    dest = tmp_path / "crop-out.pdf"
    stamp_copy({"path": str(src), "output_path": str(dest), "footer": {"center": "FOOTMARK"}})
    doc = pdfium.PdfDocument(dest.read_bytes())
    try:
        tp = doc[0].get_textpage()
        found = tp.search("FOOTMARK").get_next()
        assert found is not None
        rects = [tp.get_charbox(found[0] + i) for i in range(found[1])]
        tp.close()
    finally:
        doc.close()
    for left, bottom, right, top in rects:
        assert 100 <= left and right <= 500
        assert 150 <= bottom <= 150 + 0.6 * 72
