"""Tests for page export operation."""
import os
from hashlib import sha256
from pathlib import Path

import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.page_export import export_pages
from workpaper_engine.extract_pages import ExtractRefusal


def make_pdf(path, pages=3, text="Hello World"):
    c = Canvas(str(path), invariant=1, pagesize=(400, 300))
    for i in range(pages):
        c.drawString(50, 150, f"{text} page {i+1}")
        c.showPage()
    c.save()


def test_export_png_creates_two_files(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=3)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    result = export_pages({
        "path": str(source),
        "pages": [1, 3],
        "format": "png",
        "output_dir": str(out_dir),
    })
    assert result["pages"] == 2
    assert result["format"] == "png"
    files = result["files"]
    assert len(files) == 2
    for f in files:
        assert os.path.isfile(f)
        assert os.path.getsize(f) > 0
    assert Path(files[0]).name == "doc-p0001.png"
    assert Path(files[1]).name == "doc-p0003.png"


def test_export_jpeg_creates_files(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=2)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    result = export_pages({
        "path": str(source),
        "pages": [1, 2],
        "format": "jpeg",
        "output_dir": str(out_dir),
    })
    assert result["format"] == "jpeg"
    for f in result["files"]:
        assert os.path.isfile(f)
        assert os.path.getsize(f) > 0
        assert f.endswith(".jpg")


def test_export_text_contains_word(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1, text="UniqueWord")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    result = export_pages({
        "path": str(source),
        "pages": [1],
        "format": "text",
        "output_dir": str(out_dir),
    })
    assert result["format"] == "text"
    file = result["files"][0]
    content = Path(file).read_text(encoding="utf-8")
    assert "UniqueWord" in content


def test_refuse_existing_output(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    # Pre-create the target file
    target = out_dir / "doc-p0001.png"
    target.write_text("existing")
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_OUTPUT_EXISTS"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "output_dir": str(out_dir),
        })
    # Ensure no other files were written
    assert len(list(out_dir.iterdir())) == 1
    assert target.read_text() == "existing"


def test_refuse_out_of_range_page(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=2)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_PAGES"):
        export_pages({
            "path": str(source),
            "pages": [0],
            "format": "png",
            "output_dir": str(out_dir),
        })
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_PAGES"):
        export_pages({
            "path": str(source),
            "pages": [3],
            "format": "png",
            "output_dir": str(out_dir),
        })


def test_refuse_bad_scale(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_SCALE"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "scale": 0.1,
            "output_dir": str(out_dir),
        })
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_SCALE"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "scale": 5.0,
            "output_dir": str(out_dir),
        })


def test_source_hash_unchanged(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    original_hash = sha256(source.read_bytes()).hexdigest()
    export_pages({
        "path": str(source),
        "pages": [1],
        "format": "png",
        "output_dir": str(out_dir),
    })
    new_hash = sha256(source.read_bytes()).hexdigest()
    assert new_hash == original_hash


def test_invalid_format(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_FORMAT"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "bmp",
            "output_dir": str(out_dir),
        })


def test_invalid_output_dir(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_OUTPUT_DIR"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "output_dir": str(tmp_path / "nonexistent"),
        })
