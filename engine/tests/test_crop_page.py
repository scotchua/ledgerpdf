"""Verified visual crop against synthetic painted pages, with unchanged source bytes."""
from hashlib import sha256
import re
import shutil
import subprocess

import pikepdf
from PIL import Image, ImageChops
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.crop_page import CropRefusal, crop_page
from workpaper_engine.page_labels import write_page_labels


def document(path, rotation=0, unit=1):
    pen = Canvas(str(path), pagesize=(420, 640), invariant=1)
    pen.setFillColorRGB(0.2, 0.42, 0.7)
    pen.rect(55, 100, 102, 75, fill=1, stroke=0)
    pen.drawString(15, 520, "Visible before cropping")
    pen.drawString(280, 118, "Retain this native text")
    pen.showPage()
    pen.drawString(20, 400, "Unaffected second page")
    pen.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        page.obj.CropBox = [10, 20, 410, 620]
        page.obj.Rotate = rotation
        page.obj.UserUnit = unit
        write_page_labels(pdf, ["Workpaper", "Schedule"])
        pdf.save(path)


def commands(source, margins=None):
    info = crop_page({"path": str(source), "page_index": 0, "include_images": True}, "info")
    return info, {"path": str(source), "source_sha256": info["source_sha256"], "page_index": 0,
                  "margins": margins or {"left": 50, "top": 20, "right": 12, "bottom": 40}}


@pytest.mark.parametrize(("rotation", "expected"), [(0, [60,60,398,600]), (90, [30,70,370,608]),
                                                  (180, [22,40,360,580]), (270, [50,32,390,570])])
def test_display_margins_map_to_native_boxes_and_keep_surrounding_file(tmp_path, rotation, expected):
    source, target = tmp_path / "source.pdf", tmp_path / "cropped.pdf"
    document(source, rotation)
    original = source.read_bytes()
    info, cmd = commands(source)
    assert info["before_png"] and info["crop_box"] == [10,20,410,620]
    preview = crop_page({**cmd, "include_images": True}, "preview")
    assert preview["after_png"] != preview["before_png"] and not target.exists()
    res = crop_page({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert res["output_sha256"] == sha256(target.read_bytes()).hexdigest()
    assert "before_png" not in res and "after_png" not in res
    assert res["new_crop_box"] == expected and res["label"] == "Workpaper"
    assert source.read_bytes() == original
    with pikepdf.open(source) as before, pikepdf.open(target) as after:
        assert list(after.pages[0].CropBox) == expected
        for i in (0,1):
            assert after.pages[i].Contents.read_bytes() == before.pages[i].Contents.read_bytes()
            assert after.pages[i].MediaBox == before.pages[i].MediaBox
        assert "/CropBox" not in after.pages[1].obj


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="Poppler unavailable")
def test_independent_reader_matches_exactly_clipped_source_pixels(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "cropped.pdf"
    document(source, rotation=90)
    _, cmd = commands(source)
    preview = crop_page(cmd, "preview")
    crop_page({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    for file in (source, target):
        subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-cropbox", "-singlefile", "-r", "144", "-png",
                        str(file), str(file.with_suffix(""))], check=True, capture_output=True)
    with Image.open(source.with_suffix(".png")) as full, Image.open(target.with_suffix(".png")) as cropped:
        expected = full.crop((100,40,full.width-24,full.height-80))
        assert expected.size == cropped.size
        assert ImageChops.difference(expected, cropped).getbbox() is None


def test_preview_binds_physical_points_to_same_page_and_bytes(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "cropped.pdf"
    document(source, unit=2)
    info, cmd = commands(source, {"left": 4.125, "right": 0, "top": 0, "bottom": 0})
    assert info["display_size"] == [800, 1200]
    preview = crop_page(cmd, "preview")
    assert preview["new_crop_box"] == [12.0625,20,410,620]
    token = {"preview_id": preview["preview_id"], "output_path": str(target)}
    for change in ({"page_index": 1}, {"margins": {**cmd["margins"], "left": 4.25}}):
        with pytest.raises(CropRefusal, match="CROP_SOURCE_CHANGED"):
            crop_page({**cmd, **token, **change}, "apply")
    assert not target.exists()
    target.write_bytes(b"existing")
    with pytest.raises(CropRefusal, match="CROP_OUTPUT_EXISTS"):
        crop_page({**cmd, **token}, "apply")
    assert target.read_bytes() == b"existing"
    source.write_bytes(source.read_bytes()+b"\n% updated")
    with pytest.raises(CropRefusal, match="CROP_SOURCE_CHANGED"):
        crop_page({**cmd, **token}, "apply")


@pytest.mark.parametrize("margins", [None, [1,2,3,4], {"left": 1},
    {"left": 0, "top": 0, "right": 0, "bottom": 0}, {"left": -2, "top": 1, "right": 0, "bottom": 0},
    {"left": 401, "top": 0, "right": 0, "bottom": 0}, {"left": True, "top": 0, "right": 0, "bottom": 0},
    {"left": .0001, "top": 1, "right": 0, "bottom": 0}])
def test_invalid_margins_never_publish(tmp_path, margins):
    source = tmp_path / "source.pdf"
    document(source)
    _, cmd = commands(source)
    with pytest.raises(CropRefusal, match="CROP_INVALID_MARGINS"):
        crop_page({**cmd, "margins": margins}, "preview")

@pytest.mark.parametrize("kind", ["private", "form", "signed"])
def test_private_or_signed_sources_cannot_return_images_or_write(tmp_path, kind):
    source, target = tmp_path / "source.pdf", tmp_path / "out.pdf"
    document(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        if kind == "private":
            pdf.attachments["workpaper.session.json"] = b"synthetic damaged review data"
        elif kind == "signed":
            pdf.Root.Perms = pikepdf.Dictionary()
        else:
            pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array())
        pdf.save(source)
    original = source.read_bytes()
    req = {"path": str(source), "page_index": 0, "include_images": True,
           "source_sha256": sha256(original).hexdigest(), "output_path": str(target)}
    for mode in ("info", "preview", "apply"):
        with pytest.raises(CropRefusal, match="CROP_UNSUPPORTED_PDF"):
            crop_page(req, mode)
    assert source.read_bytes() == original and not target.exists()


def test_source_swap_during_publication_leaves_no_final_or_stage(tmp_path, monkeypatch):
    from workpaper_engine import crop_page as implementation
    source, target = tmp_path / "source.pdf", tmp_path / "out.pdf"
    document(source)
    _, cmd = commands(source)
    preview = crop_page(cmd, "preview")
    native_publish = implementation.publish_new_pdf

    def race(output, data, *, before_publish):
        def changed():
            source.write_bytes(source.read_bytes() + b"\n% updated\n")
            before_publish()
        return native_publish(output, data, before_publish=changed)
    monkeypatch.setattr(implementation, "publish_new_pdf", race)
    with pytest.raises(CropRefusal, match="CROP_SOURCE_CHANGED"):
        crop_page({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert not target.exists() and not list(tmp_path.glob(".ledgerpdf-edit-*"))


def test_shared_indirect_crop_box_and_output_identifier(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        shared = pdf.make_indirect(pdf.pages[0].obj.CropBox)
        for page in pdf.pages:
            page.obj.CropBox = shared
        pdf.save(source)
    _, cmd = commands(source)
    ids = []
    for n in (1, 2):
        target = tmp_path / f"crop-{n}.pdf"
        request = {**cmd, "margins": {**cmd["margins"], "right": n}}
        preview = crop_page(request, "preview")
        crop_page({**request, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
        with pikepdf.open(target) as pdf:
            assert list(pdf.pages[1].CropBox) == [10, 20, 410, 620]
            ids.append(bytes(pdf.trailer.ID[1]))
    assert ids[0] != ids[1]


def test_extreme_margin_and_unwritable_destination_report_distinct_causes(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    _, cmd = commands(source)
    with pytest.raises(CropRefusal, match="CROP_INVALID_MARGINS"):
        crop_page({**cmd, "margins": {**cmd["margins"], "right": 10 ** 500}}, "preview")
    preview = crop_page(cmd, "preview")
    with pytest.raises(CropRefusal, match="CROP_WRITE_FAILED"):
        crop_page({**cmd, "preview_id": preview["preview_id"],
                   "output_path": str(tmp_path / "absent" / "new.pdf")}, "apply")


def test_ordinary_input_without_optional_trailer_id(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "cropped.pdf"
    document(source)
    # Remove only the optional trailer ID without moving any object or xref.
    data, count = re.subn(rb"/ID\s*\[\s*<[0-9a-fA-F]+>\s*<[0-9a-fA-F]+>\s*\]",
                          lambda match: b" " * len(match[0]), source.read_bytes())
    assert count == 1
    source.write_bytes(data)
    with pikepdf.open(source) as pdf:
        assert "/ID" not in pdf.trailer
    _, cmd = commands(source)
    preview = crop_page(cmd, "preview")
    crop_page({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    with pikepdf.open(target) as pdf:
        assert "/ID" in pdf.trailer and list(pdf.pages[0].CropBox) == [60, 60, 398, 600]
    assert source.read_bytes() == data
