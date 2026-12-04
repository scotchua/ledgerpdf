"""Real PDF comparisons with explicit physical page selection."""
from __future__ import annotations

import hashlib

import base64
from io import BytesIO
from pathlib import Path

import pikepdf
import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from workpaper_engine.cli import handle
from workpaper_engine.compare_pages import MAX_SIDE, compare_pdf_info, compare_pdf_pages


def make_pdf(path: Path, pages: list[list[str]], *, decoration=False, size=(612, 792)) -> Path:
    doc = canvas.Canvas(str(path), pagesize=size, pageCompression=0)
    for page_lines in pages:
        for i, line in enumerate(page_lines):
            doc.drawString(72, size[1] - 72 - 17 * i, line)
        if decoration:
            doc.setFillColorRGB(1, 0, 0)
            doc.rect(420, 450, 60, 30, fill=1, stroke=0)
        doc.showPage()
    doc.save()
    return path


def compare(before: Path, after: Path, before_page=0, after_page=0, **kwargs) -> dict:
    bi = compare_pdf_info({"path": str(before)})
    ai = compare_pdf_info({"path": str(after)})
    return compare_pdf_pages({"beforePath": str(before), "afterPath": str(after),
                              "beforeSha256": bi["sha256"], "afterSha256": ai["sha256"],
                              "beforePage": before_page, "afterPage": after_page, **kwargs})


def test_cli_envelope_same_page_and_images(tmp_path):
    pdf = make_pdf(tmp_path / "source.pdf", [["First line", "Second line"]])
    source = pdf.read_bytes()
    info = handle({"cmd": "compare_pdf_info", "path": str(pdf)})
    assert info["ok"] is True and info["result"]["pageCount"] == 1
    result = handle({"cmd": "compare_pdf_pages", "beforePath": str(pdf), "afterPath": str(pdf),
                     "beforeSha256": info["result"]["sha256"], "afterSha256": info["result"]["sha256"],
                     "beforePage": 0, "afterPage": 0, "includeImages": True})
    assert result["ok"] is True
    result = result["result"]
    assert result["textChanged"] is False
    assert result["appearanceChanged"] is False
    assert result["geometryChanged"] is False
    assert result["regions"] == []
    images = [Image.open(BytesIO(base64.b64decode(result[name])))
              for name in ("beforeImage", "afterImage", "diffImage")]
    assert images[0].size == images[1].size == images[2].size
    assert max(images[0].size) <= MAX_SIDE
    assert max(images[0].size) > 1100  # ordinary same-sized pages retain high detail
    assert pdf.read_bytes() == source


def test_duplicate_line_delta_preserves_multiplicity(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [["8,175.00", "8,175.00", "Other"]])
    after = make_pdf(tmp_path / "after.pdf", [["8,175.00", "8,275.00", "Other"]])
    result = compare(before, after)
    assert result["textChanged"] is True
    assert result["removedLines"] == ["8,175.00"]
    assert result["addedLines"] == ["8,275.00"]
    assert result["appearanceChanged"] is True
    assert result["regions"]
    assert all(0 <= v <= 1 for box in result["regions"] for v in box)


def test_text_difference_after_long_common_prefix(tmp_path):
    prefix = [f"identical entry {i:03d}" for i in range(115)]
    before = make_pdf(tmp_path / "before.pdf", [prefix + ["last original"]], size=(612, 2500))
    after = make_pdf(tmp_path / "after.pdf", [prefix + ["last changed"]], size=(612, 2500))
    result = compare(before, after)
    assert result["textChanged"] is True
    assert result["removedLines"] == ["last original"]
    assert result["addedLines"] == ["last changed"]
    assert result["textTruncated"] is False


def test_line_output_cap_does_not_hide_change(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [[f"old {i:03d}" for i in range(115)]], size=(612, 2500))
    after = make_pdf(tmp_path / "after.pdf", [[f"new {i:03d}" for i in range(115)]], size=(612, 2500))
    result = compare(before, after)
    assert result["textChanged"] is True
    assert result["textTruncated"] is True
    assert len(result["removedLines"]) == len(result["addedLines"]) == 100


def test_visual_only_and_image_only_pages(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [["Same text"]])
    after = make_pdf(tmp_path / "after.pdf", [["Same text"]], decoration=True)
    result = compare(before, after)
    assert result["textChanged"] is False
    assert result["appearanceChanged"] is True
    assert result["geometryChanged"] is False
    assert result["regions"]

    image_a = Image.new("RGB", (100, 100), "red")
    image_b = Image.new("RGB", (100, 100), "blue")
    for path, image in ((tmp_path / "scan-a.pdf", image_a), (tmp_path / "scan-b.pdf", image_b)):
        doc = canvas.Canvas(str(path))
        doc.drawImage(ImageReader(image), 72, 600, 100, 100)
        doc.save()
    scan = compare(tmp_path / "scan-a.pdf", tmp_path / "scan-b.pdf")
    assert scan["textChanged"] is False
    assert scan["beforeHasNativeText"] is scan["afterHasNativeText"] is False
    assert scan["removedLines"] == scan["addedLines"] == []
    assert scan["appearanceChanged"] is True
    mixed = compare(tmp_path / "scan-a.pdf", before)
    assert mixed["textChanged"] is True
    assert mixed["beforeHasNativeText"] is False
    assert mixed["afterHasNativeText"] is True
    assert mixed["addedLines"] == ["Same text"]


def test_static_annotation_and_alpha_are_rendered(tmp_path):
    base = make_pdf(tmp_path / "base.pdf", [["Unchanged text"]])
    marked = tmp_path / "marked.pdf"
    with pikepdf.open(base) as pdf:
        annotation = pikepdf.Dictionary(
            Type=pikepdf.Name("/Annot"), Subtype=pikepdf.Name("/Square"),
            Rect=pikepdf.Array([100, 500, 200, 600]),
            C=pikepdf.Array([1, 0, 0]), Border=pikepdf.Array([0, 0, 4]), F=4,
        )
        pdf.pages[0].obj.Annots = pikepdf.Array([pdf.make_indirect(annotation)])
        pdf.save(marked)
    annotated = compare(base, marked)
    assert annotated["textChanged"] is False
    assert annotated["appearanceChanged"] is True
    assert annotated["regions"]

    opaque, translucent = tmp_path / "opaque.pdf", tmp_path / "translucent.pdf"
    for path, alpha in ((opaque, 1), (translucent, 0.5)):
        doc = canvas.Canvas(str(path))
        doc.setFillColorRGB(1, 0, 0)
        doc.setFillAlpha(alpha)
        doc.rect(100, 500, 100, 100, stroke=0, fill=1)
        doc.save()
    faded = compare(opaque, translucent)
    assert faded["textChanged"] is False
    assert faded["appearanceChanged"] is True
    assert faded["transparencyChanged"] is True


def test_geometry_crop_and_rotation_independent_of_appearance(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [[]])
    rotated = tmp_path / "rotated.pdf"
    cropped = tmp_path / "cropped.pdf"
    with pikepdf.open(before) as pdf:
        pdf.pages[0].obj.Rotate = 90
        pdf.save(rotated)
    with pikepdf.open(before) as pdf:
        pdf.pages[0].obj.CropBox = pikepdf.Array([10, 20, 590, 760])
        pdf.save(cropped)
    assert compare(before, rotated)["geometryChanged"] is True
    assert compare(before, cropped)["geometryChanged"] is True
    assert compare(before, cropped)["textChanged"] is False


def test_page_insertion_requires_explicit_selection(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [["A"], ["B"]])
    after = make_pdf(tmp_path / "after.pdf", [["Inserted"], ["A"], ["B"]])
    selected = compare(before, after, 1, 2)
    assert selected["textChanged"] is False
    assert selected["appearanceChanged"] is False
    unaligned = compare(before, after, 1, 1)
    assert unaligned["textChanged"] is True


def test_common_point_scale_preserves_ink_and_aspect_ratio(tmp_path):
    portrait = tmp_path / "portrait.pdf"
    landscape = tmp_path / "landscape.pdf"
    enlarged = tmp_path / "enlarged-ink.pdf"
    for path, size, x, font_size in (
        (portrait, (612, 792), 72, 12),
        (landscape, (792, 612), 72, 12),
        (enlarged, (792, 612), 90, 18),
    ):
        doc = canvas.Canvas(str(path), pagesize=size)
        doc.setFont("Helvetica", font_size)
        doc.drawString(x, size[1] - 92, "SAME INK")
        doc.save()
    same_ink = compare(portrait, landscape, includeImages=True)
    assert same_ink["geometryChanged"] is True
    assert same_ink["textChanged"] is False
    assert same_ink["appearanceChanged"] is False
    assert same_ink["regions"] == []
    images = [Image.open(BytesIO(base64.b64decode(same_ink[name])))
              for name in ("beforeImage", "afterImage")]
    assert images[0].size == images[1].size
    changed_ink = compare(portrait, enlarged)
    assert changed_ink["appearanceChanged"] is True
    assert changed_ink["regions"]

    fractional = []
    for name, size in (("fractional-portrait", (612.25, 792.5)),
                       ("fractional-landscape", (792.5, 612.25))):
        path = tmp_path / f"{name}.pdf"
        doc = canvas.Canvas(str(path), pagesize=size)
        doc.setFont("Helvetica", 12)
        doc.drawString(72, size[1] - 92, "SAME INK")
        doc.save()
        fractional.append(path)
    fractional_result = compare(*fractional)
    assert fractional_result["geometryChanged"] is True
    assert fractional_result["appearanceChanged"] is False


def test_white_page_appearance_separate_from_transparency(tmp_path):
    transparent = tmp_path / "transparent.pdf"
    opaque = tmp_path / "opaque.pdf"
    for path, alpha in ((transparent, 0), (opaque, 1)):
        doc = canvas.Canvas(str(path))
        doc.setFillColorRGB(1, 1, 1)
        doc.setFillAlpha(alpha)
        doc.rect(100, 500, 100, 100, fill=1, stroke=0)
        doc.save()
    result = compare(transparent, opaque)
    assert result["appearanceChanged"] is False
    assert result["transparencyChanged"] is True


def test_user_unit_scales_into_physical_points(tmp_path):
    base = tmp_path / "base.pdf"
    with_unit = tmp_path / "unit-two.pdf"
    physical = tmp_path / "physical.pdf"
    doc = canvas.Canvas(str(base), pagesize=(200, 200))
    doc.setFillColorRGB(1, 0, 0)
    doc.rect(20, 140, 40, 20, fill=1, stroke=0)
    doc.save()
    with pikepdf.open(base) as pdf:
        pdf.pages[0].obj.UserUnit = 2
        pdf.save(with_unit)
    doc = canvas.Canvas(str(physical), pagesize=(400, 400))
    doc.setFillColorRGB(1, 0, 0)
    doc.rect(40, 280, 80, 40, fill=1, stroke=0)
    doc.save()
    result = compare(with_unit, physical)
    assert result["geometryChanged"] is True
    assert result["appearanceChanged"] is False


def test_swapped_rows_change_order_without_losing_multiplicity(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [["First", "Second", "First"]])
    after = make_pdf(tmp_path / "after.pdf", [["Second", "First", "First"]])
    result = compare(before, after)
    assert result["textChanged"] is True
    assert result["textReordered"] is True
    assert result["removedLines"] == result["addedLines"] == []


def test_rotation_alone_preserves_the_reading_direction_of_the_native_text(tmp_path):
    base = tmp_path / "base.pdf"
    doc = canvas.Canvas(str(base))
    doc.drawString(72, 700, "HIGH")
    doc.drawString(225, 700, "500.00")
    doc.drawString(72, 100, "LOW")
    doc.drawString(225, 100, "750.00")
    doc.save()
    from workpaper_engine.compare_pages import _geometry, _native_lines
    for angle in (0, 90, 180, 270):
        path = tmp_path / f"rotated-{angle}.pdf"
        with pikepdf.open(base) as pdf:
            pdf.pages[0].obj.Rotate = angle
            pdf.save(path)
        with pikepdf.open(path) as pdf:
            _, geom = _geometry(pdf.pages[0])
        assert _native_lines(path.read_bytes(), 0, geom)[0] == ["HIGH 500.00", "LOW 750.00"]
        assert compare(base, path)["textChanged"] is False


def test_inherited_page_boxes_and_rotation_are_effective(tmp_path):
    # Construct a PDF directly because pikepdf intentionally materializes
    # inherited page attributes when it saves a document.
    path = tmp_path / "inherited.pdf"
    content = b"BT /F1 12 Tf 100 600 Td (INHERITED) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [0 0 500 700] "
        b"/CropBox [20 30 490 680] /Rotate 90 >>",
        b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    start = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    path.write_bytes(data)
    with pikepdf.open(path) as pdf:
        from workpaper_engine.compare_pages import _geometry
        geometry, geom = _geometry(pdf.pages[0])
        assert geometry == ((0, 0, 500, 700), (20, 30, 490, 680), 90, 1)
        assert geom.display_size == (650, 470)
    assert compare(path, path)["appearanceChanged"] is False


def test_native_character_limit_precedes_word_scan(tmp_path, monkeypatch):
    path = make_pdf(tmp_path / "long.pdf", [["A" * 40_100]])
    from workpaper_engine import compare_pages
    with pikepdf.open(path) as pdf:
        _, geom = compare_pages._geometry(pdf.pages[0])

    def forbidden(*args, **kwargs):
        raise AssertionError("long text page reached the word scanner")

    monkeypatch.setattr(compare_pages, "_page_words", forbidden)
    lines, has_text, truncated = compare_pages._native_lines(path.read_bytes(), 0, geom)
    assert lines == [] and has_text is True and truncated is True


def test_preextraction_cap_has_no_fabricated_line_delta(tmp_path):
    long_page = make_pdf(tmp_path / "long.pdf", [["A" * 40_100]])
    short_page = make_pdf(tmp_path / "short.pdf", [["Visible line"]])
    result = compare(long_page, short_page)
    assert result["textChanged"] is None
    assert result["textTruncated"] is True
    assert result["removedLines"] == result["addedLines"] == []


def test_cropbox_extending_beyond_mediabox_uses_visible_intersection(tmp_path):
    base = make_pdf(tmp_path / "base.pdf", [["Visible"]])
    extended = tmp_path / "extended.pdf"
    with pikepdf.open(base) as pdf:
        pdf.pages[0].obj.CropBox = pikepdf.Array([-10, -20, 600, 800])
        pdf.save(extended)
    with pikepdf.open(extended) as pdf:
        from workpaper_engine.compare_pages import _geometry
        geometry, geom = _geometry(pdf.pages[0])
        media = geometry[0]
        assert geom.crop == (media[0], media[1], min(600, media[2]), min(800, media[3]))
    assert compare(extended, extended)["appearanceChanged"] is False


def test_tiny_rendered_mark_keeps_precise_region(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [[]])
    after = tmp_path / "after.pdf"
    doc = canvas.Canvas(str(after))
    doc.rect(100, 500, 0.2, 0.2, fill=1, stroke=0)
    doc.save()
    result = compare(before, after)
    assert result["appearanceChanged"] is True
    assert result["regions"]
    box = result["regions"][0]
    assert box[2] - box[0] < 0.01
    assert box[3] - box[1] < 0.01


def test_region_cap_reports_omitted_changes(tmp_path):
    before = make_pdf(tmp_path / "before.pdf", [[]])
    after = tmp_path / "after.pdf"
    doc = canvas.Canvas(str(after))
    for row in range(9):
        for col in range(9):
            doc.rect(60 + col * 55, 100 + row * 65, 3, 3, stroke=0, fill=1)
    doc.save()
    result = compare(before, after)
    assert result["appearanceChanged"] is True
    assert len(result["regions"]) == 64
    assert result["regionsTruncated"] is True


def test_source_rechecked_after_render(tmp_path, monkeypatch):
    before = make_pdf(tmp_path / "before.pdf", [["Original"]])
    after = make_pdf(tmp_path / "after.pdf", [["Original"]])
    from workpaper_engine import compare_pages

    original_render = compare_pages._render
    calls = 0

    def changed_after_read(*args, **kwargs):
        nonlocal calls
        result = original_render(*args, **kwargs)
        calls += 1
        if calls == 1:
            make_pdf(before, [["Changed while rendering"]])
        return result

    monkeypatch.setattr(compare_pages, "_render", changed_after_read)
    with pytest.raises(ValueError, match="changed during comparison"):
        compare(before, after)


def test_rejects_bad_stale_encrypted_and_wrong_pages(tmp_path):
    valid = make_pdf(tmp_path / "valid.pdf", [["Text"]])
    digest = compare_pdf_info({"path": str(valid)})["sha256"]
    with pytest.raises(ValueError, match="changed"):
        compare_pdf_pages({"beforePath": str(valid), "afterPath": str(valid),
                           "beforeSha256": "0" * 64, "afterSha256": digest,
                           "beforePage": 0, "afterPage": 0})
    with pytest.raises(ValueError, match="0-based"):
        compare(valid, valid, before_page=1)
    bogus = tmp_path / "bogus.pdf"
    bogus.write_bytes(b"not a PDF")
    with pytest.raises(ValueError, match="header"):
        compare_pdf_info({"path": str(bogus)})
    with pytest.raises(ValueError, match="extension"):
        compare_pdf_info({"path": str(tmp_path / "bogus.txt")})
    encrypted = tmp_path / "encrypted.pdf"
    with pikepdf.open(valid) as pdf:
        pdf.save(encrypted, encryption=pikepdf.Encryption(owner="owner", user="user"))
    with pytest.raises(ValueError, match="Encrypted"):
        compare_pdf_info({"path": str(encrypted)})


def test_letter_to_fractional_a4_keeps_matching_print_in_the_same_pixels(tmp_path):
    files = []
    for name, size in (("letter", (612, 792)), ("a4", (595.28, 841.89))):
        path = tmp_path / f"{name}.pdf"
        doc = canvas.Canvas(str(path), pagesize=size)
        doc.drawString(300, size[1]-610, "100.00 Label")
        doc.drawString(100, size[1]-99, "Second row")
        doc.save()
        files.append(path)
    result = compare(*files)
    assert result["geometryChanged"] is True
    assert result["appearanceChanged"] is result["textChanged"] is False
    assert not result["regions"]


def test_counter_rotated_table_has_the_same_displayed_native_rows(tmp_path):
    files = []
    for rotated in (False, True):
        path = tmp_path / f"{rotated}.pdf"
        doc = canvas.Canvas(str(path), pagesize=(400, 600) if rotated else (600, 400))
        if rotated:
            doc.translate(400, 0)
            doc.rotate(90)
        for x, y, value in ((64,350,"January"), (320,350,"8,175.00"),
                            (64,265,"February"), (320,265,"9,250.00")):
            doc.drawString(x, y, value)
        doc.save()
        if rotated:
            with pikepdf.open(path, allow_overwriting_input=True) as pdf:
                pdf.pages[0].Rotate = 90
                pdf.save(path)
        with pikepdf.open(path) as pdf:
            from workpaper_engine.compare_pages import _geometry, _native_lines
            _, geom = _geometry(pdf.pages[0])
            assert _native_lines(path.read_bytes(), 0, geom)[0] == ["January 8,175.00", "February 9,250.00"]
        files.append(path)
    result = compare(*files)
    assert result["textChanged"] is result["appearanceChanged"] is False
    assert result["addedLines"] == result["removedLines"] == []


def test_fractional_page_size_preserves_matching_form_widget_appearance(tmp_path):
    files = []
    for i, (w, h, value) in enumerate(((612,792,"100.00"), (595.28,841.89,"100.00"),
                                      (612,792,"110.00"))):
        path = tmp_path / f"form-{i}.pdf"
        doc = canvas.Canvas(str(path), pagesize=(w,h))
        doc.acroForm.textfield(name="Amount", value=value, x=300, y=h-549,
                               width=130, height=23, borderWidth=0, fontSize=12)
        doc.showPage()
        doc.save()
        files.append(path)
    hashes = [hashlib.sha256(path.read_bytes()).digest() for path in files]
    assert compare(files[0], files[1])["appearanceChanged"] is False
    assert compare(files[0], files[2])["appearanceChanged"] is True
    assert [hashlib.sha256(path.read_bytes()).digest() for path in files] == hashes
