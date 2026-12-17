"""Opt-in image resize: one isolated occurrence scaled about its fixed center."""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from PIL import Image
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest

from test_image_copy import _render, _source

from workpaper_engine.cli import handle
from workpaper_engine.edit_copy import read_edit_provenance
from workpaper_engine.edit_copy_restore import restore_edit_copy
from workpaper_engine.image_copy import image_copy_apply, image_copy_preview, image_copy_targets
from workpaper_engine.image_move import _number

RED = (210, 25, 25)
PIXELS = bytes(RED) * (100 * 50)


def _custom(path: Path, content: bytes, pixels: bytes = PIXELS) -> None:
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(500, 400))
        image = pdf.make_stream(pixels)
        image[Name("/Type")] = Name("/XObject")
        image[Name("/Subtype")] = Name("/Image")
        image[Name("/Width")] = 100
        image[Name("/Height")] = 50
        image[Name("/ColorSpace")] = Name("/DeviceRGB")
        image[Name("/BitsPerComponent")] = 8
        page.obj[Name("/Resources")] = Dictionary(XObject=Dictionary(ImA=image))
        page.obj[Name("/Contents")] = pdf.make_stream(content)
        pdf.save(path)


def _spec(path: Path, target: int = 1, pct=150, **extra) -> dict:
    listing = image_copy_targets({"path": str(path), "pageIndex": 0})
    return {"path": str(path), "pageIndex": 0, "targetId": listing["targets"][target]["id"],
            "expectedSha256": listing["sha256"], "operation": "resize", "scalePct": pct, **extra}


def _placements(path: Path) -> list[tuple]:
    with pikepdf.open(path) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        assert [str(op.operator) for op in ops] == ["q", "cm", "Do", "Q"] * 3
        assert all(str(op.operands[0]) == "/ImA" for op in ops if str(op.operator) == "Do")
        return [tuple(float(v) for v in op.operands) for op in ops if str(op.operator) == "cm"]


def _image(path: Path) -> tuple:
    with pikepdf.open(path) as pdf:
        xobjects = pdf.pages[0].obj[Name("/Resources")][Name("/XObject")]
        image = xobjects[Name("/ImA")]
        return (list(xobjects.keys()), sha256(image.read_raw_bytes()).hexdigest(),
                image.read_bytes() == PIXELS, int(image[Name("/Width")]), int(image[Name("/Height")]))


def _near(pixel, color) -> bool:
    return all(abs(a - b) <= 3 for a, b in zip(pixel, color))


# (scalePct, a, d, e, f) for the middle 100 x 50 pt draw at (200, 250), center (250, 275).
@pytest.mark.parametrize("pct,a,d,e,f", [
    (150, 150, 75, 175, 237.5),
    (200, 200, 100, 150, 225),
    (50, 50, 25, 225, 262.5),
    (33, 33, 16.5, 233.5, 266.75),
    (10, 10, 5, 245, 272.5),
])
def test_resize_middle_of_three_shared_draws(tmp_path, pct, a, d, e, f):
    source, edited, restored = (tmp_path / n for n in ("source.pdf", "resized.pdf", "restored.pdf"))
    _source(source)
    original = source.read_bytes()
    listing = image_copy_targets({"path": str(source), "pageIndex": 0})
    middle = listing["targets"][1]
    spec = {**_spec(source, pct=pct), "includeImages": True, "who": "Reviewer"}
    preview = image_copy_preview(spec)
    assert preview["operation"] == "resize" and preview["scalePct"] == pct
    for absent in ("movedRect", "dxPt", "dyPt", "replacementSha256"):
        assert absent not in preview
    assert preview["before"] == "page image" and preview["after"] == "resized image"
    assert preview["rect"] == middle["rect"] and preview["affectedLinks"] == 0
    expected = [e / 500, (400 - (f + d)) / 400, (e + a) / 500, (400 - f) / 400]
    assert preview["resizedRect"] == pytest.approx(expected, abs=1e-4)
    assert preview["beforeImage"] and preview["afterImage"]

    applied = image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(edited)})
    assert source.read_bytes() == original
    assert applied["previewId"] == preview["previewId"]
    assert applied["outputSha256"] == sha256(edited.read_bytes()).hexdigest()

    # Only the selected placement changed, about a fixed center with the same aspect.
    assert _placements(source) == [(100, 0, 0, 50, x, 250) for x in (40, 200, 360)]
    assert _placements(edited) == [(100, 0, 0, 50, 40, 250), (a, 0, 0, d, e, f),
                                   (100, 0, 0, 50, 360, 250)]
    assert (e + a / 2, f + d / 2) == (250, 275) and a / d == 2
    # Identical image resource: name, raw bytes, pixels and pixel dimensions.
    assert _image(edited) == _image(source) == (["/ImA"], _image(source)[1], True, 100, 50)
    with pikepdf.open(edited) as pdf:
        record = read_edit_provenance(pdf)
    assert record == applied["provenance"]
    assert record["parentSha256"] == listing["sha256"] and record["kind"] == "image"
    assert record["after"] == "resized image" and record["actor"] == "user"
    assert record["who"] == "Reviewer"

    before, after = _render(source, 0), _render(edited, 0)
    # Two pixels per point with a top-left origin; y = 275 pt is row 250.
    assert _near(before.getpixel((500, 250)), RED) and _near(after.getpixel((500, 250)), RED)
    if pct > 100:
        probe = (int(2 * (e + 2)), 250)
        assert before.getpixel(probe) == (255, 255, 255) and _near(after.getpixel(probe), RED)
    else:
        probe = (404, 250)
        assert _near(before.getpixel(probe), RED) and after.getpixel(probe) == (255, 255, 255)
    # The other two uses and the second page render identically.
    assert before.crop((0, 0, 290, 800)).tobytes() == after.crop((0, 0, 290, 800)).tobytes()
    assert before.crop((710, 0, 1000, 800)).tobytes() == after.crop((710, 0, 1000, 800)).tobytes()
    assert _render(source, 1).tobytes() == _render(edited, 1).tobytes()

    relisted = image_copy_targets({"path": str(edited), "pageIndex": 0})
    assert relisted["targetCount"] == 3
    assert relisted["targets"][1]["rect"] == pytest.approx(preview["resizedRect"], abs=1e-4)
    assert (relisted["targets"][1]["width"], relisted["targets"][1]["height"]) == (100, 50)

    restore_edit_copy({"path": str(edited), "expectedSha256": applied["outputSha256"],
                       "originalPath": str(source), "output": str(restored)})
    assert restored.read_bytes() == original


def test_cli_resize_as_agent(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    listing = handle({"cmd": "image_copy_targets", "path": str(source), "pageIndex": 0})
    spec = {"path": str(source), "pageIndex": 0, "targetId": listing["result"]["targets"][1]["id"],
            "expectedSha256": listing["result"]["sha256"], "operation": "resize", "scalePct": 120}
    preview = handle({"cmd": "image_copy_preview", **spec})
    assert preview["ok"] is True and preview["result"]["operation"] == "resize"
    applied = handle({"cmd": "image_copy_apply", **spec, "actor": "agent",
                      "previewId": preview["result"]["previewId"], "output": str(output)})
    assert applied["ok"] is True and output.exists()
    assert applied["result"]["provenance"]["actor"] == "agent"


def test_preview_id_binds_operation_percentage_target_page_and_digest(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    preview = image_copy_preview(_spec(source, pct=150))
    assert image_copy_preview(_spec(source, pct=150))["previewId"] == preview["previewId"]
    assert image_copy_preview(_spec(source, pct=149))["previewId"] != preview["previewId"]
    move_spec = {**{k: v for k, v in _spec(source).items() if k != "scalePct"},
                 "operation": "move", "dxPt": 0, "dyPt": 100}
    assert image_copy_preview(move_spec)["previewId"] != preview["previewId"]
    for changed in (_spec(source, pct=149), _spec(source, target=0, pct=150), move_spec):
        with pytest.raises(ValueError, match="preview changed"):
            image_copy_apply({**changed, "previewId": preview["previewId"], "output": str(output)})
    assert not output.exists()


def test_move_and_replace_unchanged_and_refuse_scale(tmp_path):
    source, png = tmp_path / "source.pdf", tmp_path / "new.png"
    _source(source)
    Image.new("RGB", (200, 100), (20, 60, 215)).save(png)
    base = {k: v for k, v in _spec(source).items() if k not in ("operation", "scalePct")}
    replaced = image_copy_preview({**base, "replacementPath": str(png)})
    assert "operation" not in replaced and replaced["after"] == "replacement image"
    moved = image_copy_preview({**base, "operation": "move", "dxPt": 0, "dyPt": 100})
    assert moved["operation"] == "move" and "resizedRect" not in moved and "scalePct" not in moved
    with pytest.raises(ValueError, match="only to operation 'resize'"):
        image_copy_preview({**base, "replacementPath": str(png), "scalePct": 150})
    with pytest.raises(ValueError, match="only to operation 'resize'"):
        image_copy_preview({**base, "operation": "move", "dxPt": 0, "dyPt": 100, "scalePct": 150})
    with pytest.raises(ValueError, match="Unsupported image edit operation"):
        image_copy_preview({**base, "operation": "scale", "scalePct": 150})


@pytest.mark.parametrize("change,reason", [
    ({"scalePct": 100}, "other than 100"),
    ({"scalePct": 9}, "10 to 400"),
    ({"scalePct": 401}, "10 to 400"),
    ({"scalePct": 0}, "10 to 400"),
    ({"scalePct": -150}, "10 to 400"),
    ({"scalePct": 150.0}, "whole percentage"),
    ({"scalePct": 1.5}, "whole percentage"),
    ({"scalePct": "150"}, "whole percentage"),
    ({"scalePct": True}, "whole percentage"),
    ({"scalePct": None}, "whole percentage"),
    ({"dxPt": 10}, "move fields"),
    ({"dyPt": 0}, "move fields"),
    ({"replacementPath": "new.png"}, "replacement image fields"),
    ({"replacementId": "abc"}, "replacement image fields"),
    ({"expectedReplacementSha256": "0" * 64}, "replacement image fields"),
])
def test_invalid_or_mixed_resize_fields_refused(tmp_path, change, reason):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    with pytest.raises(ValueError, match=reason):
        image_copy_preview({**_spec(source), **change})
    with pytest.raises(ValueError, match=reason):
        image_copy_apply({**_spec(source), **change, "previewId": "0" * 64, "output": str(output)})
    assert not output.exists()


def test_missing_scale_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    spec = _spec(source)
    del spec["scalePct"]
    with pytest.raises(ValueError, match="needs scalePct"):
        image_copy_preview(spec)


def test_stale_source_and_output_collision(tmp_path, monkeypatch):
    import workpaper_engine.image_resize as module

    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    spec = _spec(source)
    preview = image_copy_preview(spec)
    with pytest.raises(ValueError, match="Open this source revision"):
        image_copy_preview({k: v for k, v in spec.items() if k != "expectedSha256"})
    with pytest.raises(ValueError, match="source changed"):
        image_copy_preview({**spec, "expectedSha256": "0" * 64})
    with pytest.raises(ValueError, match="current image target"):
        image_copy_preview({**spec, "targetId": "short"})
    with pytest.raises(ValueError, match="target changed"):
        image_copy_preview({**spec, "targetId": "0" * 32})
    with pytest.raises(ValueError, match="actor"):
        image_copy_preview({**spec, "actor": "robot"})
    with pytest.raises(ValueError, match="attribution"):
        image_copy_preview({**spec, "who": "a\nb"})
    with pytest.raises(ValueError, match="preview changed"):
        image_copy_apply({**spec, "output": str(output)})

    output.write_bytes(b"existing file")
    with pytest.raises(FileExistsError, match="new filename"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    assert output.read_bytes() == b"existing file"

    # A source edited after preview invalidates the old target and digest.
    stale = tmp_path / "stale.pdf"
    original = source.read_bytes()
    source.write_bytes(original + b"\n% changed\n")
    with pytest.raises(ValueError, match="source changed"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(stale)})
    assert not stale.exists()
    source.write_bytes(original)

    fresh = tmp_path / "fresh.pdf"
    actual_publish = module.publish_new_pdf

    def source_changes(destination, data, *, before_publish):
        source.write_bytes(source.read_bytes() + b"\n% changed\n")
        return actual_publish(destination, data, before_publish=before_publish)

    monkeypatch.setattr(module, "publish_new_pdf", source_changes)
    with pytest.raises(ValueError, match="changed"):
        image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(fresh)})
    assert not fresh.exists()


@pytest.mark.parametrize("pct,reason", [
    (400, "Other page ink"),
    (260, "Other page ink"),
])
def test_enlarged_footprint_over_other_uses_refused(tmp_path, pct, reason):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _source(source)
    with pytest.raises(ValueError, match=reason):
        image_copy_preview(_spec(source, pct=pct))
    with pytest.raises(ValueError, match=reason):
        image_copy_apply({**_spec(source, pct=pct), "previewId": "0" * 64, "output": str(output)})
    assert not output.exists()


def test_resize_leaving_page_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _custom(source, b"q 100 0 0 50 200 330 cm /ImA Do Q\n")
    with pytest.raises(ValueError, match="leave the visible page"):
        image_copy_preview(_spec(source, target=0, pct=200))


def test_overlaid_image_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source, overlay=True)
    for pct in (50, 150):
        with pytest.raises(ValueError, match="Other page ink"):
            image_copy_preview(_spec(source, pct=pct))


def test_ink_beside_enlarged_footprint_refused_but_shrink_allowed(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    # The mark sits 2 pt right of the 150 percent footprint, inside the clearance band.
    _custom(source, b"q 100 0 0 50 200 250 cm /ImA Do Q\n0 0 0 rg 327 270 10 10 re f\n")
    with pytest.raises(ValueError, match="Other page ink"):
        image_copy_preview(_spec(source, target=0, pct=150))
    spec = _spec(source, target=0, pct=50)
    preview = image_copy_preview(spec)
    image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    with pikepdf.open(source) as pdf:
        mark = pikepdf.unparse_content_stream(list(pikepdf.parse_content_stream(pdf.pages[0]))[4:])
    with pikepdf.open(output) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        assert [float(v) for v in ops[1].operands] == [50, 0, 0, 25, 225, 262.5]
        assert pikepdf.unparse_content_stream(ops[4:]) == mark


@pytest.mark.parametrize("subtype", ["/Square", "/Link"])
def test_annotation_or_link_over_enlarged_footprint_refused(tmp_path, subtype):
    source, blocked = tmp_path / "source.pdf", tmp_path / "blocked.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        annot = Dictionary(Type=Name("/Annot"), Subtype=Name(subtype), Rect=Array([160, 230, 170, 240]))
        if subtype == "/Link":
            annot[Name("/A")] = Dictionary(S=Name("/URI"), URI=String("https://example.invalid/"))
        pdf.pages[0].obj[Name("/Annots")] = Array([pdf.make_indirect(annot)])
        pdf.save(blocked)
    with pytest.raises(ValueError, match="annotation overlaps"):
        image_copy_preview(_spec(blocked, pct=200))
    # The same annotation is outside both footprints of a smaller change.
    assert image_copy_preview(_spec(blocked, pct=50))["operation"] == "resize"


@pytest.mark.parametrize("content,reason", [
    (b"q 1 0 0 1 0 0 cm q 100 0 0 50 200 250 cm /ImA Do Q Q\n", "nested"),
    (b"100 0 0 50 200 250 cm /ImA Do\n", "isolated"),
    (b"q 100 0 0 50 200 250 cm 0 0 1 rg /ImA Do Q\n", "isolated"),
])
def test_non_isolated_placement_refused(tmp_path, content, reason):
    source = tmp_path / "source.pdf"
    _custom(source, content)
    assert image_copy_targets({"path": str(source), "pageIndex": 0})["targetCount"] == 1
    with pytest.raises(ValueError, match=reason) as caught:
        image_copy_preview(_spec(source, target=0, pct=150))
    assert "move" not in str(caught.value)


def test_too_small_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _custom(source, b"q 8 0 0 4 200 250 cm /ImA Do Q\n")
    with pytest.raises(ValueError, match="too small"):
        image_copy_preview(_spec(source, target=0, pct=10))


def test_unrepresentable_operands_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _custom(source, b"q 100.123456789 0 0 50 200 250 cm /ImA Do Q\n")
    with pytest.raises(ValueError, match="written exactly"):
        image_copy_preview(_spec(source, target=0, pct=33))


def test_decimal_operands_exact(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "out.pdf"
    _custom(source, b"q 100.25 0 0 50.5 200.1 250.3 cm /ImA Do Q\n")
    spec = _spec(source, target=0, pct=37)
    preview = image_copy_preview(spec)
    image_copy_apply({**spec, "previewId": preview["previewId"], "output": str(output)})
    with pikepdf.open(output) as pdf:
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        values = [_number(v) for v in ops[1].operands]
    # 100.25 * 0.37 = 37.0925; 200.1 + (100.25 - 37.0925) / 2 = 231.67875
    assert values == [Decimal("37.0925"), 0, 0, Decimal("18.685"),
                      Decimal("231.67875"), Decimal("266.2075")]


def test_invisible_image_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _custom(source, b"q 100 0 0 50 200 250 cm /ImA Do Q\n", pixels=b"\xff" * (100 * 50 * 3))
    with pytest.raises(ValueError, match="not visibly printed"):
        image_copy_preview(_spec(source, target=0, pct=150))


@pytest.mark.parametrize("kind,reason", [
    ("rotate", "upright"),
    ("unit", "user unit"),
    ("binder", "editable binders"),
    ("layers", "optional content"),
])
def test_unsupported_files_refused(tmp_path, kind, reason):
    source, blocked = tmp_path / "source.pdf", tmp_path / "blocked.pdf"
    _source(source, rotate=kind == "rotate", working=kind == "binder")
    with pikepdf.open(source) as pdf:
        if kind == "unit":
            pdf.pages[0].obj[Name("/UserUnit")] = 2
        elif kind == "layers":
            pdf.Root[Name("/OCProperties")] = Dictionary(OCGs=Array(), D=Dictionary())
        pdf.save(blocked)
    with pytest.raises(ValueError, match=reason) as caught:
        image_copy_preview(_spec(blocked, pct=150))
    assert "move" not in str(caught.value)
