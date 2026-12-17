"""Opt-in image move: one isolated occurrence of a shared image, translated only."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageChops
import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from test_image_copy import _render, _source

from workpaper_engine.cli import handle
from workpaper_engine.edit_copy import read_edit_provenance
from workpaper_engine.edit_copy_restore import restore_edit_copy
from workpaper_engine.image_copy import image_copy_apply, image_copy_preview, image_copy_targets

PIXELS = bytes((210, 25, 25)) * (100 * 50)


def _custom(path: Path, content: bytes) -> None:
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(500, 400))
        image = pdf.make_stream(PIXELS)
        image[Name("/Type")] = Name("/XObject")
        image[Name("/Subtype")] = Name("/Image")
        image[Name("/Width")] = 100
        image[Name("/Height")] = 50
        image[Name("/ColorSpace")] = Name("/DeviceRGB")
        image[Name("/BitsPerComponent")] = 8
        page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(ImA=image))
        page.obj[Name("/Contents")] = pdf.make_stream(content)
        pdf.save(path)


def _spec(path: Path, target: int = 1, dx=10, dy=100, **extra) -> dict:
    listing = image_copy_targets({"path": str(path), "pageIndex": 0})
    return {"path": str(path), "pageIndex": 0, "targetId": listing["targets"][target]["id"],
            "expectedSha256": listing["sha256"], "operation": "move",
            "dxPt": dx, "dyPt": dy, **extra}


def _placements(path: Path) -> list[tuple]:
    with pikepdf.open(path) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        assert [str(op.operator) for op in ops] == ["q", "cm", "Do", "Q"] * 3
        assert all(str(op.operands[0]) == "/ImA" for op in ops if str(op.operator) == "Do")
        return [tuple(float(v) for v in op.operands) for op in ops if str(op.operator) == "cm"]


@pytest.mark.parametrize("dx,dy", [(0, 100), (10, 100), (10.5, 99.75)])
def test_move_second_of_three_shared_draws(tmp_path, dx, dy):
    source, edited, restored = (tmp_path / n for n in ("source.pdf", "moved.pdf", "restored.pdf"))
    _source(source)
    original = source.read_bytes()
    listing = image_copy_targets({"path": str(source), "pageIndex": 0})
    assert listing["targetCount"] == 3
    middle = listing["targets"][1]
    spec = {**_spec(source, dx=dx, dy=dy), "includeImages": True}
    preview = image_copy_preview(spec)
    assert preview["operation"] == "move" and preview["dxPt"] == dx and preview["dyPt"] == dy
    assert "replacementSha256" not in preview
    assert preview["before"] == "page image" and preview["after"] == "moved image"
    assert preview["rect"] == middle["rect"]
    expected = [(200 + dx) / 500, (400 - (300 - dy)) / 400, (300 + dx) / 500, (400 - (250 - dy)) / 400]
    assert preview["movedRect"] == pytest.approx(expected, abs=1e-4)
    assert preview["beforeImage"] and preview["afterImage"] and preview["affectedLinks"] == 0

    applied = image_copy_apply({**spec, "previewId": preview["previewId"],
                                "output": str(edited), "actor": "user"})
    assert source.read_bytes() == original
    assert applied["outputSha256"] == sha256(edited.read_bytes()).hexdigest()

    # Only the selected placement's translation changed; the shared stream stays.
    assert _placements(source) == [(100, 0, 0, 50, x, 250) for x in (40, 200, 360)]
    assert _placements(edited) == [(100, 0, 0, 50, 40, 250), (100, 0, 0, 50, 200 + dx, 250 - dy),
                                   (100, 0, 0, 50, 360, 250)]
    with pikepdf.open(edited) as pdf:
        xobjects = pdf.pages[0].obj[Name("/Resources")][Name("/XObject")]
        assert list(xobjects.keys()) == ["/ImA"] and xobjects[Name("/ImA")].read_bytes() == PIXELS
        record = read_edit_provenance(pdf)
        assert record["parentSha256"] == listing["sha256"] and record["kind"] == "image"
        assert record["after"] == "moved image" and record["actor"] == "user"

    before, after = _render(source, 0), _render(edited, 0)
    delta = ImageChops.difference(before, after).getbbox()
    assert delta is not None
    # The PDF uses a bottom-left origin. The top of the original image is
    # 250 + 50 points up on a 400-point page, rendered at two pixels per point.
    top_px = 2 * (400 - (250 + 50))
    assert 396 <= delta[0] <= 404 and abs(delta[1] - top_px) <= 4
    assert abs(delta[2] - (600 + 2 * dx)) <= 4 and abs(delta[3] - (300 + 2 * dy)) <= 4
    assert before.getpixel((500, 250)) != (255, 255, 255)
    assert after.getpixel((500, 250)) == (255, 255, 255)
    red = after.getpixel((int(500 + 2 * dx), int(250 + 2 * dy)))
    assert all(abs(a - b) <= 3 for a, b in zip(red, (210, 25, 25)))
    assert _render(source, 1).tobytes() == _render(edited, 1).tobytes()

    relisted = image_copy_targets({"path": str(edited), "pageIndex": 0})
    assert relisted["targetCount"] == 3
    assert relisted["targets"][1]["rect"] == pytest.approx(preview["movedRect"], abs=1e-4)

    restore_edit_copy({"path": str(edited), "expectedSha256": applied["outputSha256"],
                       "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original


def test_cli_uses_registered_commands(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    listing = handle({"cmd": "image_copy_targets", "path": str(source), "pageIndex": 0})
    target = listing["result"]["targets"][1]
    spec = {"path": str(source), "pageIndex": 0, "targetId": target["id"],
            "expectedSha256": listing["result"]["sha256"], "operation": "move",
            "dxPt": 0, "dyPt": 100}
    preview = handle({"cmd": "image_copy_preview", **spec})
    assert preview["ok"] is True and preview["result"]["operation"] == "move"
    applied = handle({"cmd": "image_copy_apply", **spec, "actor": "agent",
                      "previewId": preview["result"]["previewId"], "output": str(output)})
    assert applied["ok"] is True and output.exists()
    assert applied["result"]["provenance"]["actor"] == "agent"


def test_replacement_unchanged_and_mixed_fields_refused(tmp_path):
    source, png = tmp_path / "source.pdf", tmp_path / "new.png"
    _source(source)
    Image.new("RGB", (200, 100), (20, 60, 215)).save(png)
    listing = image_copy_targets({"path": str(source), "pageIndex": 0})
    spec = {"path": str(source), "pageIndex": 0, "targetId": listing["targets"][1]["id"],
            "expectedSha256": listing["sha256"], "replacementPath": str(png)}
    replaced = image_copy_preview(spec)
    assert replaced["replacementSha256"] == sha256(png.read_bytes()).hexdigest()
    assert "operation" not in replaced and replaced["after"] == "replacement image"
    with pytest.raises(ValueError, match="only to operation 'move'"):
        image_copy_preview({**spec, "dyPt": 100})
    with pytest.raises(ValueError, match="replacement image fields"):
        image_copy_preview({**spec, "operation": "move", "dxPt": 0, "dyPt": 100})


@pytest.mark.parametrize("change,reason", [
    ({"operation": "rotate"}, "Unsupported image edit operation"),
    ({"dxPt": True}, "number of displayed"),
    ({"dxPt": "10"}, "number of displayed"),
    ({"dxPt": None}, "number of displayed"),
    ({"dxPt": float("nan")}, "finite"),
    ({"dyPt": float("inf")}, "finite"),
    ({"dxPt": 1440.01}, "1440"),
    ({"dyPt": -1441}, "1440"),
    ({"dxPt": 0.001}, "two decimal"),
    ({"dyPt": 10.125}, "two decimal"),
    ({"dxPt": 0, "dyPt": 0.0}, "nonzero"),
    ({"replacementPath": "new.png"}, "replacement image fields"),
    ({"replacementId": "abc"}, "replacement image fields"),
    ({"expectedReplacementSha256": "0" * 64}, "replacement image fields"),
])
def test_invalid_move_fields_refused(tmp_path, change, reason):
    source = tmp_path / "source.pdf"
    _source(source)
    with pytest.raises(ValueError, match=reason):
        image_copy_preview({**_spec(source), **change})


def test_missing_offset_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    spec = _spec(source)
    del spec["dyPt"]
    with pytest.raises(ValueError, match="both dxPt and dyPt"):
        image_copy_preview(spec)


def test_stale_source_changed_params_and_output_collision(tmp_path, monkeypatch):
    import workpaper_engine.image_move as module

    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    spec = _spec(source, dx=0, dy=100)
    preview = image_copy_preview(spec)
    with pytest.raises(ValueError, match="Open this source revision"):
        image_copy_preview({k: v for k, v in spec.items() if k != "expectedSha256"})
    with pytest.raises(ValueError, match="source changed"):
        image_copy_preview({**spec, "expectedSha256": "0" * 64})
    with pytest.raises(ValueError, match="preview changed"):
        image_copy_apply({**spec, "dyPt": 90, "previewId": preview["previewId"], "output": str(output)})
    other = _spec(source, target=0, dx=0, dy=100)
    with pytest.raises(ValueError, match="preview changed"):
        image_copy_apply({**other, "previewId": preview["previewId"], "output": str(output)})
    with pytest.raises(ValueError, match="current image target"):
        image_copy_preview({**spec, "targetId": "short"})
    with pytest.raises(ValueError, match="actor"):
        image_copy_preview({**spec, "actor": "robot"})
    assert not output.exists()

    output.write_bytes(b"existing file")
    with pytest.raises(FileExistsError, match="new filename"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert output.read_bytes() == b"existing file"

    fresh = tmp_path / "fresh.pdf"
    actual_publish = module.publish_new_pdf

    def source_changes(destination, data, *, before_publish):
        source.write_bytes(source.read_bytes() + b"\n% changed\n")
        return actual_publish(destination, data, before_publish=before_publish)

    monkeypatch.setattr(module, "publish_new_pdf", source_changes)
    with pytest.raises(ValueError, match="changed"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(fresh)})
    assert not fresh.exists()


@pytest.mark.parametrize("dx,dy,reason", [
    (0, -200, "leave the visible page"),
    (1440, 0, "leave the visible page"),
    (0, 300, "leave the visible page"),
    (150, 0, "Other page ink"),
    (-100, 0, "Other page ink"),
    (98, 0, "Other page ink"),
])
def test_off_page_or_overlapping_destination_refused(tmp_path, dx, dy, reason):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    with pytest.raises(ValueError, match=reason):
        image_copy_preview(_spec(source, dx=dx, dy=dy))
    with pytest.raises(ValueError, match=reason):
        image_copy_apply({**_spec(source, dx=dx, dy=dy), "previewId": "0" * 64, "output": str(output)})
    assert not output.exists()


def test_overlaid_image_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source, overlay=True)
    with pytest.raises(ValueError, match="Other page ink"):
        image_copy_preview(_spec(source, dx=0, dy=100))


def test_ink_beside_destination_refused(tmp_path):
    source = tmp_path / "source.pdf"
    # The mark sits 1.5 pt right of the destination, inside the clearance band.
    _custom(source, b"q 100 0 0 50 200 250 cm /ImA Do Q\n0 0 0 rg 301.5 170 10 10 re f\n")
    with pytest.raises(ValueError, match="Other page ink"):
        image_copy_preview(_spec(source, target=0, dx=0, dy=100))


@pytest.mark.parametrize("rect", [[220, 160, 240, 180], [220, 260, 240, 280]])
def test_annotation_over_old_or_new_footprint_refused(tmp_path, rect):
    source, blocked = tmp_path / "source.pdf", tmp_path / "blocked.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Square"), Rect=Array(rect)))])
        pdf.save(blocked)
    with pytest.raises(ValueError, match="annotation overlaps"):
        image_copy_preview(_spec(blocked, dx=0, dy=100))


@pytest.mark.parametrize("content,reason", [
    (b"q 1 0 0 1 0 0 cm q 100 0 0 50 200 250 cm /ImA Do Q Q\n", "nested"),
    (b"100 0 0 50 200 250 cm /ImA Do\n", "isolated"),
    (b"q 100 0 0 50 200 250 cm 0 0 1 rg /ImA Do Q\n", "isolated"),
])
def test_non_isolated_placement_refused(tmp_path, content, reason):
    source = tmp_path / "source.pdf"
    _custom(source, content)
    listing = image_copy_targets({"path": str(source), "pageIndex": 0})
    assert listing["targetCount"] == 1
    with pytest.raises(ValueError, match=reason):
        image_copy_preview(_spec(source, target=0, dx=0, dy=100))


def test_isolated_custom_placement_moves(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _custom(source, b"q 100 0 0 50 200 250 cm /ImA Do Q\n")
    spec = _spec(source, target=0, dx=-20.25, dy=50)
    preview = image_copy_preview(spec)
    image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    with pikepdf.open(output) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        assert [float(v) for v in ops[1].operands] == [100, 0, 0, 50, 179.75, 200]


@pytest.mark.parametrize("kind,reason", [
    ("rotate", "upright"),
    ("unit", "user unit"),
    ("binder", "editable binders"),
    ("perms", "Signed"),
    ("encrypted", "Encrypted"),
    ("layers", "optional content"),
])
def test_unsupported_files_refused(tmp_path, kind, reason):
    source, blocked = tmp_path / "source.pdf", tmp_path / "blocked.pdf"
    _source(source, rotate=kind == "rotate", working=kind == "binder")
    with pikepdf.open(source) as pdf:
        if kind == "unit":
            pdf.pages[0].obj[Name("/UserUnit")] = 2
        elif kind == "perms":
            pdf.Root[Name("/Perms")] = pdf.make_indirect(Dictionary())
        elif kind == "layers":
            pdf.Root[Name("/OCProperties")] = Dictionary(OCGs=Array(), D=Dictionary())
        if kind == "encrypted":
            pdf.save(blocked, encryption=pikepdf.Encryption(owner="owner", user="viewer"))
        else:
            pdf.save(blocked)
    digest = sha256(blocked.read_bytes()).hexdigest()
    spec = {"path": str(blocked), "pageIndex": 0, "targetId": "0" * 32, "expectedSha256": digest,
            "operation": "move", "dxPt": 0, "dyPt": 100}
    if kind in ("rotate", "unit", "binder", "layers"):
        spec["targetId"] = image_copy_targets({"path": str(blocked), "pageIndex": 0})["targets"][1]["id"]
    with pytest.raises(ValueError, match=reason):
        image_copy_preview(spec)
