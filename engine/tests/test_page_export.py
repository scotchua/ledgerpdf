"""Tests for page export operation."""
import os
from hashlib import sha256
from pathlib import Path

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.page_export import export_pages
from workpaper_engine.extract_pages import ExtractRefusal
from workpaper_engine.pdf_snapshot import read_pdf_snapshot


def make_pdf(path, pages=3, text="Hello World", pagesize=(400, 300)):
    c = Canvas(str(path), invariant=1, pagesize=pagesize)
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
            "scale": 0.49,
            "output_dir": str(out_dir),
        })
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_SCALE"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "scale": 4.01,
            "output_dir": str(out_dir),
        })


def test_scale_boundaries_accepted(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    # scale 0.5 should be accepted
    result = export_pages({
        "path": str(source),
        "pages": [1],
        "format": "png",
        "scale": 0.5,
        "output_dir": str(out_dir),
    })
    assert result["files"]
    # scale 4.0 should be accepted
    out_dir2 = tmp_path / "out2"
    out_dir2.mkdir()
    result2 = export_pages({
        "path": str(source),
        "pages": [1],
        "format": "png",
        "scale": 4.0,
        "output_dir": str(out_dir2),
    })
    assert result2["files"]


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


def test_duplicate_pages_refused(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=2)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_PAGES"):
        export_pages({
            "path": str(source),
            "pages": [1, 1],
            "format": "png",
            "output_dir": str(out_dir),
        })


def test_too_many_pages_refused(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_PAGES"):
        export_pages({
            "path": str(source),
            "pages": [1] * 501,
            "format": "png",
            "output_dir": str(out_dir),
        })


def test_multi_page_second_target_exists_writes_nothing(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=2)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    # Pre-create the second output file
    second = out_dir / "doc-p0002.png"
    second.write_text("existing")
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_OUTPUT_EXISTS"):
        export_pages({
            "path": str(source),
            "pages": [1, 2],
            "format": "png",
            "output_dir": str(out_dir),
        })
    # Directory should contain only the pre-created file
    contents = list(out_dir.iterdir())
    assert len(contents) == 1
    assert contents[0].name == "doc-p0002.png"
    # The first output file must not exist
    first = out_dir / "doc-p0001.png"
    assert not first.exists()


def test_refusal_leaves_directory_unchanged(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    # Attempt an invalid export
    with pytest.raises(ExtractRefusal):
        export_pages({
            "path": str(source),
            "pages": [0],
            "format": "png",
            "output_dir": str(out_dir),
        })
    # Directory should still be empty
    assert len(list(out_dir.iterdir())) == 0


def test_oversize_page_refused(tmp_path):
    source = tmp_path / "large.pdf"
    # Create a PDF with a very large page
    make_pdf(source, pages=1, pagesize=(10000, 10000))
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_PAGE_TOO_LARGE"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "scale": 4.0,
            "output_dir": str(out_dir),
        })
    # Directory should remain empty
    assert len(list(out_dir.iterdir())) == 0


def test_export_png_pixel_size_doubles(tmp_path):
    source = tmp_path / "doc.pdf"
    # Use a known page size
    make_pdf(source, pages=1, pagesize=(200, 100))
    out1 = tmp_path / "out1"
    out1.mkdir()
    out2 = tmp_path / "out2"
    out2.mkdir()
    res1 = export_pages({
        "path": str(source),
        "pages": [1],
        "format": "png",
        "scale": 1.0,
        "output_dir": str(out1),
    })
    res2 = export_pages({
        "path": str(source),
        "pages": [1],
        "format": "png",
        "scale": 2.0,
        "output_dir": str(out2),
    })
    img1 = Image.open(res1["files"][0])
    img2 = Image.open(res2["files"][0])
    assert img1.size == (200, 100)
    assert img2.size == (400, 200)
    assert img1.format == "PNG"
    assert img2.format == "PNG"


def test_export_jpeg_format_and_size(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1, pagesize=(200, 100))
    out = tmp_path / "out"
    out.mkdir()
    res = export_pages({
        "path": str(source),
        "pages": [1],
        "format": "jpeg",
        "scale": 1.0,
        "output_dir": str(out),
    })
    img = Image.open(res["files"][0])
    assert img.format == "JPEG"
    assert img.size == (200, 100)


def test_partial_write_rollback(tmp_path, monkeypatch):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=2)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    call_count = 0
    original_save = Image.Image.save
    def fake_save(self, fp, format=None, **params):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise RuntimeError("simulated save failure")
        return original_save(self, fp, format=format, **params)
    monkeypatch.setattr(Image.Image, "save", fake_save)
    with pytest.raises(RuntimeError, match="simulated save failure"):
        export_pages({
            "path": str(source),
            "pages": [1, 2],
            "format": "png",
            "output_dir": str(out_dir),
        })
    assert len(list(out_dir.iterdir())) == 0


def test_source_hash_change_rollback(tmp_path, monkeypatch):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    original = read_pdf_snapshot
    call_count = 0
    def fake_read_snapshot(path, operation, **_):
        nonlocal call_count
        call_count += 1
        data, digest = original(path, operation=operation)
        if call_count == 2:
            return data, "differentdigest"
        return data, digest
    monkeypatch.setattr("workpaper_engine.page_export.read_pdf_snapshot", fake_read_snapshot)
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_SOURCE_CHANGED"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "output_dir": str(out_dir),
        })
    assert len(list(out_dir.iterdir())) == 0


def test_bool_page_refused(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_PAGES"):
        export_pages({
            "path": str(source),
            "pages": [True],
            "format": "png",
            "output_dir": str(out_dir),
        })


def test_bool_scale_refused(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_SCALE"):
        export_pages({
            "path": str(source),
            "pages": [1],
            "format": "png",
            "scale": True,
            "output_dir": str(out_dir),
        })


def test_list_page_refused(tmp_path):
    source = tmp_path / "doc.pdf"
    make_pdf(source, pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    with pytest.raises(ExtractRefusal, match="PAGE_EXPORT_INVALID_PAGES"):
        export_pages({
            "path": str(source),
            "pages": [[1]],
            "format": "png",
            "output_dir": str(out_dir),
        })
