"""Synthetic recipient-page previews from the real flattened export."""
from __future__ import annotations

import base64
from copy import deepcopy
from io import BytesIO
import json
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile

import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageChops, ImageStat
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import binder as binder_module
from workpaper_engine import recipient_page_preview as rpp
from workpaper_engine.binder import export_binder
from workpaper_engine.bookmark_index import bookmark_index_preview
from workpaper_engine.cli import handle
from workpaper_engine.probe import fingerprint_file
from workpaper_engine.recipient_page_preview import (
    MESSAGES, RecipientPreviewRefusal, recipient_page_preview,
)


ENGINE_ROOT = Path(__file__).resolve().parents[1]
RESULT_KEYS = {"page", "page_count", "binder_page_count", "index_page_count",
               "page_kind", "width_px", "height_px", "png_base64"}
PRIVATE_TEXT = "PRIVATE_PAGE_TEXT_5521"
PRIVATE_NOTE = "PRIVATE_NOTE_5521"
PRIVATE_LABEL = "PRIVATE_LABEL_5521"


def make_source(path: Path, fill: tuple[float, float, float] = (1, 0, 0)) -> Path:
    """Letter, landscape and a small cropped page, each with its own colour."""
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1, pageCompression=0)
    canvas.setFillColorRGB(*fill)
    canvas.rect(72, 600, 200, 60, fill=1, stroke=0)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.setFont("Helvetica", 18)
    canvas.drawString(72, 700, f"Letter schedule {PRIVATE_TEXT}")
    canvas.showPage()
    canvas.setPageSize((792, 612))
    canvas.setFillColorRGB(0, 0, 1)
    canvas.rect(60, 100, 300, 120, fill=1, stroke=0)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.drawString(72, 560, "Wide schedule")
    canvas.showPage()
    canvas.setPageSize((200, 100))
    canvas.setFillColorRGB(0, 0.6, 0)
    canvas.rect(60, 20, 80, 60, fill=1, stroke=0)
    canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.pages[2].obj.CropBox = pikepdf.Array([50, 0, 150, 100])
        pdf.save(path.with_suffix(".prepared.pdf"))
    path.with_suffix(".prepared.pdf").replace(path)
    return path


def make_noisy(path: Path) -> Path:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1, pageCompression=0)
    rng = random.Random(7)
    for _ in range(4000):
        canvas.setStrokeColorRGB(rng.random(), rng.random(), rng.random())
        canvas.line(rng.uniform(0, 612), rng.uniform(0, 792),
                    rng.uniform(0, 612), rng.uniform(0, 792))
    canvas.showPage()
    canvas.save()
    return path


def make_form(path: Path, value: str) -> Path:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.acroForm.textfield(name="Amount", value=value, x=300, y=243,
                              width=130, height=23, borderWidth=0, fontSize=12)
    canvas.showPage()
    canvas.save()
    return path


def bound(sources: dict[str, Path], pages: list[dict]) -> dict:
    """A minimal plan whose every source carries its real probe fingerprint."""
    return {"sources": {key: str(path) for key, path in sources.items()},
            "source_fingerprints": {key: fingerprint_file(str(path))
                                    for key, path in sources.items()},
            "pages": pages, "bookmarks": [], "annotations": []}


def tape(lines: list[str]) -> dict:
    return {"kind": "tape", "page": "a", "nx": 0.6, "ny": 0.3, "lines": lines,
            "tape": {"entries": [{"value": 100, "op": "+"}, {"value": 100, "op": "+"}],
                     "total": 200},
            "source_links": []}


BASE_LINES = ["Footing", "1 - 0 |          |          |",
              "1 - 1 | Sales    |   100.00 | +", "1 - 2 | Cash     |   100.00 | +",
              "1 - T | Total    |   200.00 | *"]


def plan(source: Path, *, lines: list[str] | None = None, extra: dict | None = None) -> dict:
    spec = {
        "sources": {"s": str(source)},
        "source_fingerprints": {"s": fingerprint_file(str(source))},
        "pages": [{"id": "a", "source": "s", "index": 0, "rotate": 0},
                  {"id": "b", "source": "s", "index": 1, "rotate": 90},
                  {"id": "c", "source": "s", "index": 2, "rotate": 0}],
        "bookmarks": [{"title": "Letter schedule", "page": "a", "children": []},
                      {"title": "Wide schedule", "page": "b", "children": [
                          {"title": "Tiny schedule", "page": "c", "children": []}]}],
        "annotations": [
            {"kind": "tick", "page": "a", "nx": 0.8, "ny": 0.2, "size": 36,
             "author": "CB", "note": PRIVATE_NOTE},
            tape(lines or BASE_LINES),
        ],
        "links": [],
    }
    spec.update(extra or {})
    return spec


def preview(spec: dict, page: int = 1, **options) -> dict:
    return recipient_page_preview({"cmd": "recipient_page_preview", "binder": spec,
                                   "page": page, **options})


def refusal(spec: dict, **command) -> RecipientPreviewRefusal:
    request = {"cmd": "recipient_page_preview", "binder": spec, "page": 1, **command}
    with pytest.raises(RecipientPreviewRefusal) as caught:
        recipient_page_preview(request)
    return caught.value


def decoded(result: dict) -> tuple[bytes, Image.Image]:
    png = base64.b64decode(result["png_base64"], validate=True)
    image = Image.open(BytesIO(png))
    image.load()
    return png, image


def export_reference(spec: dict, output: Path, token: str | None = None) -> Path:
    reference = deepcopy(spec)
    reference.update(flatten=True, output=str(output))
    if token is not None:
        reference["bookmark_index_preview_id"] = token
    export_binder(reference)
    return output


def long_edge_scale(width: float, height: float, edge: int) -> float:
    """The documented scale: the displayed long edge at `edge` pixels.

    PDFium sizes a bitmap as the ceiling of each side times the scale. Only
    when floating-point rounding would allocate a pixel past `edge` is the
    scale lowered by one representable step.
    """
    scale = edge / max(width, height)
    while max(math.ceil(width * scale), math.ceil(height * scale)) > edge:
        scale = math.nextafter(scale, 0.0)
    return scale


def render_reference(path: Path, page: int, edge: int) -> Image.Image:
    """Ordinary PDFium page render of the exported file, never resized."""
    with pdfium.PdfDocument(str(path)) as document:
        document.init_forms()
        view = document[page - 1]
        width, height = view.get_size()
        bitmap = view.render(scale=long_edge_scale(width, height, edge),
                             may_draw_forms=True, draw_annots=True)
        try:
            return bitmap.to_pil().convert("RGB").copy()
        finally:
            bitmap.close()


def assert_matches_reference(result: dict, path: Path, edge: int = 1200) -> Image.Image:
    _, image = decoded(result)
    assert image.mode == "RGB"
    expected = render_reference(path, result["page"], edge)
    assert image.size == expected.size
    assert max(ImageStat.Stat(ImageChops.difference(image, expected)).mean) < 3.0
    return image


def dark_pixels(image: Image.Image, box: tuple[float, float, float, float]) -> int:
    left, top, right, bottom = (round(value) for value in box)
    crop = image.crop((left, top, right, bottom)).convert("L")
    return sum(crop.histogram()[:128])


def index_plan(spec: dict) -> dict:
    def tree(nodes):
        return [{"title": node["title"], "page": node["page"],
                 "children": tree(node.get("children", []))} for node in nodes]
    public = {
        "pages": [{key: page[key] for key in ("id", "source", "index", "rotate", "label")
                   if key in page} for page in spec["pages"]],
        "bookmarks": tree(spec["bookmarks"]),
        "source_fingerprints": {"s": {"sha256": spec["source_fingerprints"]["s"]["sha256"]}},
    }
    return bookmark_index_preview({"binder": public})


def fixed(code: str) -> str:
    return f"RECIPIENT_PREVIEW_{code}: {MESSAGES[code]}"


def test_default_size_shape_and_independent_agreement(tmp_path):
    source = make_source(tmp_path / "SOURCE_PRIVATE_PATH.pdf")
    spec = plan(source)
    reference = export_reference(spec, tmp_path / "reference.pdf")
    expected_shapes = {1: (929, 1200), 2: (929, 1200), 3: (1200, 1200)}
    for page, shape in expected_shapes.items():
        result = preview(spec, page)
        assert set(result) == RESULT_KEYS
        assert result["page"] == page
        assert (result["page_count"], result["binder_page_count"],
                result["index_page_count"], result["page_kind"]) == (3, 3, 0, "binder")
        png, image = decoded(result)
        assert (result["width_px"], result["height_px"]) == image.size
        assert max(image.size) == 1200 and len(png) <= 2 * 1024 * 1024
        assert abs(image.width - shape[0]) <= 1 and abs(image.height - shape[1]) <= 1
        assert_matches_reference(result, reference)
    # The second page is landscape in the source and displayed upright.
    assert preview(spec, 2)["height_px"] > preview(spec, 2)["width_px"]
    # Repeating a request gives the same bytes.
    assert preview(spec, 1) == preview(spec, 1)


def test_marks_and_source_ink_land_where_a_recipient_sees_them(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    result = preview(plan(source), 1)
    _, image = decoded(result)
    scale = image.width / 612
    red = image.getpixel((round(172 * scale), round((792 - 630) * scale)))
    assert red[0] > 200 and red[1] < 60 and red[2] < 60
    # Unpainted paper is opaque white, not transparent black.
    assert image.getpixel((2, 2)) == (255, 255, 255)
    # The flattened tick sits at nx 0.8, ny 0.2 of the displayed page, and the
    # tape card is painted into the page too. Only the marks differ.
    bare = plan(source)
    bare["annotations"] = []
    _, plain = decoded(preview(bare, 1))
    difference = ImageChops.difference(image, plain)
    tick = tuple(round(value) for value in (
        0.8 * image.width - 30, 0.2 * image.height - 30,
        0.8 * image.width + 30, 0.2 * image.height + 30))
    assert difference.crop(tick).getbbox() is not None
    card = (0, round(0.24 * image.height), image.width, round(0.38 * image.height))
    assert difference.crop(card).getbbox() is not None
    assert plain.getpixel((round(172 * scale), round((792 - 630) * scale)))[0] > 200


def test_cropbox_and_rotation_shape_the_image(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    result = preview(spec, 3, max_edge=400)
    assert (result["width_px"], result["height_px"]) == (400, 400)
    _, image = decoded(result)
    centre = image.getpixel((200, 200))
    assert centre[1] > 100 and centre[0] < 80  # the green rectangle inside the crop
    rotated = preview(spec, 2, max_edge=400)
    assert rotated["height_px"] == 400 and rotated["width_px"] < 400


@pytest.mark.parametrize("page", [0, -1, True, False, 1.0, 1.5, "1", None, [1], {"n": 1}])
def test_invalid_page_values_are_refused(tmp_path, page):
    source = make_source(tmp_path / "source.pdf")
    error = refusal(plan(source), page=page)
    assert error.code == "INVALID_PAGE"
    assert str(error) == fixed("INVALID_PAGE")


def test_missing_page_is_refused(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    with pytest.raises(RecipientPreviewRefusal) as caught:
        recipient_page_preview({"cmd": "recipient_page_preview", "binder": plan(source)})
    assert caught.value.code == "INVALID_PAGE"


@pytest.mark.parametrize("edge", [0, 255, 1601, True, False, 1200.0, 512.5, "1200", None, [512]])
def test_invalid_sizes_are_refused(tmp_path, edge):
    source = make_source(tmp_path / "source.pdf")
    error = refusal(plan(source), max_edge=edge)
    assert error.code == "INVALID_MAX_EDGE"
    assert str(error) == fixed("INVALID_MAX_EDGE")


def test_size_boundaries_are_accepted(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    assert max(preview(spec, 1, max_edge=256)["width_px"], preview(spec, 1, max_edge=256)["height_px"]) == 256
    assert preview(spec, 1, max_edge=1600)["height_px"] == 1600


def make_sized(path: Path, size: tuple[float, float]) -> Path:
    canvas = Canvas(str(path), pagesize=size, invariant=1, pageCompression=0)
    canvas.setFillColorRGB(0.8, 0.1, 0.1)
    canvas.rect(size[0] * 0.1, size[1] * 0.1, size[0] * 0.5, size[1] * 0.3, fill=1, stroke=0)
    canvas.setFillColorRGB(0, 0, 0)
    canvas.setFont("Helvetica", 14)
    canvas.drawString(size[0] * 0.1, size[1] * 0.8, "Fractional page")
    canvas.showPage()
    canvas.save()
    return path


def single_page(source: Path, rotate: int = 0) -> dict:
    return bound({"s": source}, [{"id": "a", "source": "s", "index": 0, "rotate": rotate}])


@pytest.mark.parametrize("rotate, size", [(0, (937, 1200)), (90, (1200, 937))])
def test_fractional_page_stays_inside_the_cap_and_matches_the_reader(tmp_path, rotate, size):
    # At the exact long-edge ratio, floating-point rounding allocates 1201.
    source = make_sized(tmp_path / "fractional.pdf", (420.2, 538.7))
    spec = single_page(source, rotate)
    result = preview(spec, 1, max_edge=1200)
    assert (result["width_px"], result["height_px"]) == size
    reference = export_reference(spec, tmp_path / "reference.pdf")
    assert_matches_reference(result, reference, 1200)


def test_fractional_page_at_the_largest_cap_matches_the_reader(tmp_path):
    source = make_sized(tmp_path / "narrow.pdf", (150.4, 300.3))
    spec = single_page(source)
    result = preview(spec, 1, max_edge=1600)
    assert result["height_px"] == 1600 and result["width_px"] < 1600
    reference = export_reference(spec, tmp_path / "reference.pdf")
    assert_matches_reference(result, reference, 1600)


def test_native_scale_is_exact_when_the_cap_equals_the_long_edge(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    reference = export_reference(spec, tmp_path / "reference.pdf")
    result = preview(spec, 1, max_edge=792)
    assert (result["width_px"], result["height_px"]) == (612, 792)
    _, image = decoded(result)
    with pdfium.PdfDocument(str(reference)) as document:
        document.init_forms()
        bitmap = document[0].render(scale=1, may_draw_forms=True, draw_annots=True)
        try:
            native = bitmap.to_pil().convert("RGB").copy()
        finally:
            bitmap.close()
    assert image.size == native.size
    assert max(ImageStat.Stat(ImageChops.difference(image, native)).mean) < 3.0


def test_scale_is_lowered_only_when_rounding_would_exceed_the_cap():
    assert rpp._fit_scale(612, 792, 792) == 1.0
    assert rpp._fit_scale(200, 100, 400) == 2.0
    for width, height, edge in ((420.2, 538.7, 1200), (538.7, 420.2, 1200),
                                (150.4, 300.3, 1600), (612, 792, 1200), (14_000, 7_000, 1200),
                                (595.276, 841.89, 1000), (200, 100, 256)):
        scale = rpp._fit_scale(width, height, edge)
        ideal = edge / max(width, height)
        # Never raised, and lowered by a few representable steps at most.
        assert scale <= ideal
        assert scale >= ideal * (1 - 1e-12)
        assert math.ceil(max(width, height) * scale) == edge
        assert max(math.ceil(width * scale), math.ceil(height * scale)) <= edge


def test_page_bounds_are_checked_before_any_bitmap_is_allocated(tmp_path, monkeypatch):
    source = make_source(tmp_path / "source.pdf")
    monkeypatch.setattr(rpp, "MAX_PAGE_POINTS", 100)
    monkeypatch.setattr(pdfium.PdfPage, "render",
                        lambda *_args, **_kwargs: pytest.fail("a bitmap must not be allocated"))
    error = refusal(plan(source))
    assert (error.code, str(error)) == ("RENDER_FAILED", fixed("RENDER_FAILED"))


def test_out_of_range_pages_do_not_invent_index_pages(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    error = refusal(spec, page=4)
    assert (error.code, str(error)) == ("PAGE_OUT_OF_RANGE", fixed("PAGE_OUT_OF_RANGE"))
    assert refusal(spec, page=10_000).code == "PAGE_OUT_OF_RANGE"
    token = index_plan(spec)["preview_id"]
    with_index = deepcopy(spec)
    with_index["bookmark_index_preview_id"] = token
    last = preview(with_index, 4)["page_count"]
    assert refusal(with_index, page=last + 1).code == "PAGE_OUT_OF_RANGE"


@pytest.mark.parametrize("change", ["unknown key", "binder", "pages", "sources", "fingerprint"])
def test_invalid_requests_have_fixed_codes(tmp_path, change):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    request = {"cmd": "recipient_page_preview", "binder": spec, "page": 1}
    expected = "INVALID_BINDER"
    if change == "unknown key":
        request["include_variance"] = True
        expected = "INVALID_REQUEST"
    elif change == "binder":
        request["binder"] = []
    elif change == "pages":
        spec["pages"] = []
    elif change == "sources":
        spec["sources"] = {"s": 7}
    else:
        spec["source_fingerprints"] = {"s": "not a mapping"}
    with pytest.raises(RecipientPreviewRefusal) as caught:
        recipient_page_preview(request)
    assert caught.value.code == expected


def test_indexed_page_limit_is_enforced_before_any_export(tmp_path, monkeypatch):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    spec["pages"] = [{"id": str(i), "source": "s", "index": 0} for i in range(5_001)]
    spec["bookmark_index_preview_id"] = "a" * 64
    monkeypatch.setattr(rpp, "export_binder", lambda _spec: pytest.fail("export must not run"))
    assert refusal(spec).code == "INVALID_BINDER"
    assert refusal(spec, page=5_002).code == "INVALID_BINDER"
    # Exactly at the indexed limit the plan is accepted, so only the (here
    # stubbed) export decides. The appendix bound is unchanged too.
    spec["pages"] = spec["pages"][:5_000]
    monkeypatch.setattr(rpp, "export_binder", lambda _spec: (_ for _ in ()).throw(
        ValueError("The printable index exceeds 64 appendix pages.")))
    assert refusal(spec).code == "INDEX_INVALID"


def test_unindexed_preview_reaches_physical_page_ten_thousand(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    pages = [{"id": str(i), "source": "s", "index": 0, "rotate": 0} for i in range(9_999)]
    pages.append({"id": "last", "source": "s", "index": 2, "rotate": 0})
    spec = bound({"s": source}, pages)
    result = preview(spec, 10_000, max_edge=256)
    assert (result["page"], result["page_count"], result["binder_page_count"],
            result["index_page_count"], result["page_kind"]) == (10_000, 10_000, 10_000, 0, "binder")
    assert (result["width_px"], result["height_px"]) == (256, 256)
    _, image = decoded(result)
    # The last binder page is the cropped green square, not the first page's red.
    centre = image.getpixel((128, 128))
    assert centre[1] > 100 and centre[0] < 80
    assert refusal(spec, page=10_001).code == "PAGE_OUT_OF_RANGE"
    assert refusal(spec, page=2 ** 53 - 1).code == "PAGE_OUT_OF_RANGE"


def test_index_pages_follow_binder_pages_and_use_the_actual_token(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    spec["pages"][0]["label"] = PRIVATE_LABEL
    spec["bookmarks"] = [{"title": f"Section {index:03d} " + "title words " * 9,
                          "page": ("a", "b", "c")[index % 3], "children": []}
                         for index in range(120)]
    counts = index_plan(spec)
    assert counts["index_page_count"] > 1
    spec["bookmark_index_preview_id"] = counts["preview_id"]
    total = 3 + counts["index_page_count"]
    reference = export_reference({key: value for key, value in spec.items()
                                  if key != "bookmark_index_preview_id"},
                                 tmp_path / "indexed.pdf", counts["preview_id"])
    with pikepdf.open(reference) as pdf:
        assert len(pdf.pages) == total
    for page in range(1, total + 1):
        result = preview(spec, page, max_edge=700)
        assert (result["page_count"], result["binder_page_count"],
                result["index_page_count"]) == (total, 3, counts["index_page_count"])
        assert result["page_kind"] == ("binder" if page <= 3 else "index")
        image = assert_matches_reference(result, reference, 700)
        if page > 3:
            assert image.getextrema()[0][0] < 255  # printed index text, not a blank sheet
    without = deepcopy(spec)
    del without["bookmark_index_preview_id"]
    assert preview(without, 3)["page_count"] == 3
    assert refusal(without, page=4).code == "PAGE_OUT_OF_RANGE"


def test_stale_or_invalid_index_tokens_are_refused_with_codes(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    token = index_plan(spec)["preview_id"]
    spec["bookmark_index_preview_id"] = token
    assert preview(spec, 4)["page_kind"] == "index"
    for label, mutate in (
        ("title", lambda value: value["bookmarks"][0].update(title="Changed title")),
        ("order", lambda value: value["pages"].reverse()),
        ("digest", lambda value: value["source_fingerprints"]["s"].update(sha256="b" * 64)),
    ):
        stale = deepcopy(spec)
        mutate(stale)
        error = refusal(stale, page=4)
        assert (error.code, str(error)) == ("INDEX_STALE", fixed("INDEX_STALE")), label
    malformed = deepcopy(spec)
    malformed["bookmark_index_preview_id"] = "XYZ"
    assert refusal(malformed, page=4).code == "INDEX_INVALID"
    not_text = deepcopy(spec)
    not_text["bookmark_index_preview_id"] = 7
    assert refusal(not_text, page=4).code == "INVALID_BINDER"


def test_signed_variance_changes_the_pixels_both_ways(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    results = {}
    for label, variance in (("none", None), ("negative", "1 - V | Variance |   -50.00 |"),
                            ("positive", "1 - V | Variance |   +50.00 |")):
        spec = plan(source, lines=BASE_LINES + ([variance] if variance else []))
        reference = export_reference(spec, tmp_path / f"{label}.pdf")
        result = preview(spec, 1)
        assert_matches_reference(result, reference)
        results[label] = result["png_base64"]
    assert len(set(results.values())) == 3


def test_operator_destination_guard_session_and_flatten_are_not_used(tmp_path, monkeypatch):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    destination = tmp_path / "operator" / "chosen.pdf"
    spec.update(output=str(destination), output_guard={"sha256": "0" * 64},
                session={"private": "SESSION_SECRET_5521"}, flatten=False,
                unknown_field={"private": "FIELD_SECRET_5521"})
    seen = []
    real = rpp.export_binder
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def spy(request):
        seen.append(deepcopy(request))
        assert Path(request["output"]).parent.parent == scratch
        return real(request)

    monkeypatch.setattr(rpp, "export_binder", spy)
    result = preview(spec, 1)
    (request,) = seen
    assert request["flatten"] is True
    # The exporter checks the caller's own identities, not freshly made ones.
    assert request["source_fingerprints"] == spec["source_fingerprints"]
    assert not {"output_guard", "session", "unknown_field"} & set(request)
    assert request["output"] != str(destination)
    assert not destination.exists() and not destination.parent.exists()
    assert not list(scratch.iterdir())
    assert "SESSION_SECRET_5521" not in json.dumps(result)
    reference = export_reference(plan(source), tmp_path / "reference.pdf")
    assert_matches_reference(result, reference)


def test_validation_rejects_an_export_that_is_not_a_flattened_recipient_copy(tmp_path, monkeypatch):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    real = rpp.export_binder
    monkeypatch.setattr(rpp, "export_binder", lambda request: real({**request, "flatten": False}))
    assert refusal(spec).code == "OUTPUT_INVALID"
    monkeypatch.setattr(rpp, "export_binder", lambda request: {**real(request), "pages": 99})
    assert refusal(spec).code == "OUTPUT_INVALID"


def test_changed_missing_and_unreadable_sources_have_bounded_codes(tmp_path):
    source = make_source(tmp_path / "SOURCE_PRIVATE_PATH.pdf")
    spec = plan(source)
    with pikepdf.open(source) as pdf:
        pdf.docinfo[pikepdf.Name.Title] = "ALTERED"
        pdf.save(tmp_path / "altered.pdf")
    (tmp_path / "altered.pdf").replace(source)
    error = refusal(spec)
    assert (error.code, str(error)) == ("SOURCE_CHANGED", fixed("SOURCE_CHANGED"))
    assert "SOURCE_PRIVATE_PATH" not in str(error)
    # A source altered after the index token was cut is a stale source, not an index.
    token = index_plan(plan(source))["preview_id"]
    indexed = plan(source)
    indexed["bookmark_index_preview_id"] = token
    source.write_bytes(source.read_bytes() + b"\n%altered again\n")
    assert refusal(indexed, page=4).code == "SOURCE_CHANGED"
    # The identity was retained while the file has since gone: unavailable,
    # which is neither a missing identity nor a changed source.
    missing = plan(source, extra={"sources": {"s": str(tmp_path / "gone.pdf")}})
    assert refusal(missing).code == "SOURCE_UNAVAILABLE"
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(b"%PDF-1.4\nnot really a pdf\n")
    unreadable = plan(source, extra={"sources": {"s": str(damaged)},
                                     "source_fingerprints": {"s": fingerprint_file(str(damaged))}})
    assert refusal(unreadable).code == "SOURCE_UNSUPPORTED"


def test_source_changing_while_the_export_runs_is_refused(tmp_path, monkeypatch):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    real = binder_module.fingerprint_file
    calls = []

    def changes_after_the_first_read(path):
        calls.append(path)
        return real(path) if len(calls) == 1 else {"sha256": "f" * 64}

    # The exporter re-reads each fingerprint after materializing the PDF.
    monkeypatch.setattr(binder_module, "fingerprint_file", changes_after_the_first_read)
    error = refusal(spec)
    assert (error.code, str(error)) == ("SOURCE_CHANGED", fixed("SOURCE_CHANGED"))
    assert len(calls) == 2


def test_temp_files_are_private_and_removed_on_success_and_every_failure(tmp_path, monkeypatch):
    source = make_source(tmp_path / "SOURCE_PRIVATE_PATH.pdf")
    spec = plan(source)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = sorted(path.name for path in tmp_path.iterdir())
    preview(spec, 1)
    assert not list(scratch.iterdir())
    real = rpp.export_binder

    def leaves_a_file_then_fails(request):
        Path(request["output"]).write_bytes(b"%PDF-1.4 partial")
        raise RuntimeError(f"secret {source} {PRIVATE_TEXT}")

    monkeypatch.setattr(rpp, "export_binder", leaves_a_file_then_fails)
    error = refusal(spec)
    assert (error.code, str(error)) == ("EXPORT_FAILED", fixed("EXPORT_FAILED"))
    assert not list(scratch.iterdir())
    monkeypatch.setattr(rpp, "export_binder", real)

    def render_fails(*_args):
        raise ValueError(f"secret {source} {PRIVATE_TEXT}")

    monkeypatch.setattr(rpp, "_render", render_fails)
    error = refusal(spec)
    assert (error.code, str(error)) == ("RENDER_FAILED", fixed("RENDER_FAILED"))
    assert "SOURCE_PRIVATE_PATH" not in str(error) and PRIVATE_TEXT not in str(error)
    assert not list(scratch.iterdir())
    monkeypatch.undo()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_png_bytes_adapt_deterministically_to_the_limit(tmp_path, monkeypatch):
    assert rpp.MAX_PNG_BYTES == 2 * 1024 * 1024
    source = make_noisy(tmp_path / "noisy.pdf")
    spec = single_page(source)
    full = preview(spec, 1, max_edge=1600)
    assert len(decoded(full)[0]) <= rpp.MAX_PNG_BYTES
    monkeypatch.setattr(rpp, "MAX_PNG_BYTES", 120_000)
    first = preview(spec, 1, max_edge=1600)
    png, image = decoded(first)
    assert len(png) <= 120_000
    assert max(image.size) < 1600 and min(image.size) >= 1
    assert (first["width_px"], first["height_px"]) == image.size
    assert preview(spec, 1, max_edge=1600) == first
    monkeypatch.setattr(rpp, "MAX_PNG_BYTES", 100)
    assert refusal(spec, max_edge=1600).code == "TOO_LARGE"


def test_a_huge_page_is_rendered_at_the_requested_frame(tmp_path):
    canvas = Canvas(str(tmp_path / "huge.pdf"), pagesize=(14_000, 7_000), invariant=1)
    canvas.setFillColorRGB(1, 0, 0)
    canvas.rect(0, 0, 7_000, 3_500, fill=1, stroke=0)
    canvas.showPage()
    canvas.save()
    spec = single_page(tmp_path / "huge.pdf")
    result = preview(spec, 1)
    assert (result["width_px"], result["height_px"]) == (1200, 600)
    _, image = decoded(result)
    assert image.getpixel((300, 450))[0] > 200 and image.getpixel((900, 150)) == (255, 255, 255)


def test_form_widget_appearance_is_part_of_the_preview(tmp_path):
    counts = []
    for name, value in (("filled", "WWWWWWWWWW"), ("empty", "")):
        source = make_form(tmp_path / f"{name}.pdf", value)
        spec = single_page(source)
        result = preview(spec, 1)
        _, image = decoded(result)
        scale = image.width / 612
        counts.append(dark_pixels(image, (295 * scale, (792 - 270) * scale,
                                          435 * scale, (792 - 240) * scale)))
        assert_matches_reference(result, export_reference(spec, tmp_path / f"{name}-ref.pdf"))
    assert counts[0] > counts[1] + 50


def test_the_reply_contains_only_the_documented_fields(tmp_path):
    source = make_source(tmp_path / "SOURCE_PRIVATE_PATH.pdf")
    spec = plan(source)
    spec["pages"][0]["label"] = PRIVATE_LABEL
    spec["session"] = {"findings": ["FINDING_SECRET_5521"], "journal": ["JOURNAL_SECRET_5521"]}
    reply = handle({"cmd": "recipient_page_preview", "binder": spec, "page": 1})
    assert reply["ok"] is True and set(reply) == {"ok", "result"}
    result = reply["result"]
    assert set(result) == RESULT_KEYS
    assert all(type(result[key]) is int for key in RESULT_KEYS - {"page_kind", "png_base64"})
    text = json.dumps(result)
    png, _ = decoded(result)
    for private in ("SOURCE_PRIVATE_PATH", str(tmp_path), PRIVATE_LABEL, PRIVATE_NOTE,
                    "Letter schedule", "FINDING_SECRET_5521", "JOURNAL_SECRET_5521", "%PDF"):
        assert private not in text
        assert private.encode() not in png
    assert not result["png_base64"].startswith("data:")


def two_source_plan(tmp_path: Path) -> dict:
    first = make_source(tmp_path / "FIRST_PRIVATE_PATH.pdf")
    second = make_source(tmp_path / "SECOND_PRIVATE_PATH.pdf", fill=(0, 0.5, 0))
    return bound({"s": first, "t": second}, [
        {"id": "a", "source": "s", "index": 0, "rotate": 0},
        {"id": "b", "source": "t", "index": 0, "rotate": 0}])


def identity_message_is_actionable_and_path_free(error: RecipientPreviewRefusal) -> None:
    assert (error.code, str(error)) == ("SOURCE_IDENTITY_REQUIRED", fixed("SOURCE_IDENTITY_REQUIRED"))
    text = str(error)
    assert "PRIVATE_PATH" not in text and "/" not in text and "\\" not in text
    assert "Probe" in text and "source_fingerprints" in text and "same plan" in text


def test_a_plan_with_only_paths_is_refused_before_any_export(tmp_path, monkeypatch):
    source = make_source(tmp_path / "SOURCE_PRIVATE_PATH.pdf")
    monkeypatch.setattr(rpp, "export_binder", lambda _spec: pytest.fail("export must not run"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    without = single_page(source)
    del without["source_fingerprints"]
    empty = single_page(source)
    empty["source_fingerprints"] = {}
    blank = single_page(source)
    blank["source_fingerprints"]["s"] = {"size": 1}
    nulled = single_page(source)
    nulled["source_fingerprints"]["s"] = {"sha256": None}
    emptied = single_page(source)
    emptied["source_fingerprints"]["s"] = {"sha256": ""}
    for label, spec in (("absent", without), ("empty", empty), ("no digest", blank),
                        ("null digest", nulled), ("empty digest", emptied)):
        for page in (1, 2):  # out-of-range pages are refused for identity first
            identity_message_is_actionable_and_path_free(refusal(spec, page=page))
    assert not list(scratch.iterdir())


def test_partial_coverage_with_several_sources_is_refused_until_every_source_has_an_identity(
        tmp_path):
    spec = two_source_plan(tmp_path)
    assert preview(spec, 2)["page_kind"] == "binder"
    partial = deepcopy(spec)
    del partial["source_fingerprints"]["t"]
    identity_message_is_actionable_and_path_free(refusal(partial, page=1))
    identity_message_is_actionable_and_path_free(refusal(partial, page=2))
    half = deepcopy(spec)
    half["source_fingerprints"]["t"] = {"size": 3}
    identity_message_is_actionable_and_path_free(refusal(half))
    # A source that contributes no page needs no identity of its own.
    spare = make_source(tmp_path / "spare.pdf")
    unused = deepcopy(spec)
    unused["sources"]["u"] = str(spare)
    assert preview(unused, 1)["page_count"] == 2
    # Absent identity and changed bytes are different refusals.
    with pikepdf.open(tmp_path / "SECOND_PRIVATE_PATH.pdf", allow_overwriting_input=True) as pdf:
        pdf.docinfo[pikepdf.Name.Title] = "ALTERED"
        pdf.save(tmp_path / "SECOND_PRIVATE_PATH.pdf")
    changed = refusal(spec)
    assert (changed.code, str(changed)) == ("SOURCE_CHANGED", fixed("SOURCE_CHANGED"))
    assert str(changed) != str(refusal(partial))


@pytest.mark.parametrize("digest", ["B" * 64, "b" * 63, "b" * 65, "g" * 64, " " + "b" * 63,
                                    "not a digest", 7, True, ["b" * 64], {"sha256": "b" * 64}])
def test_malformed_identities_never_produce_a_picture(tmp_path, digest, monkeypatch):
    source = make_source(tmp_path / "source.pdf")
    monkeypatch.setattr(rpp, "export_binder", lambda _spec: pytest.fail("export must not run"))
    spec = single_page(source)
    spec["source_fingerprints"]["s"]["sha256"] = digest
    error = refusal(spec)
    assert (error.code, str(error)) == ("INVALID_BINDER", fixed("INVALID_BINDER"))
    for shape in (None, [], "text", 5):
        broken = single_page(source)
        broken["source_fingerprints"] = shape if shape is not None else {"s": None}
        assert refusal(broken).code == "INVALID_BINDER"
    stray = single_page(source)
    stray["source_fingerprints"]["other"] = {"sha256": "b" * 64}
    assert refusal(stray).code == "INVALID_BINDER"
    orphan = single_page(source)
    orphan["pages"][0]["source"] = "missing"
    assert refusal(orphan).code == "INVALID_BINDER"


def test_unchanged_plan_refuses_a_between_call_edit_and_keeps_prior_output(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    before = preview(spec, 1)
    final, editable = tmp_path / "out" / "final.pdf", tmp_path / "out" / "editable.pdf"
    final.parent.mkdir()
    for flatten, target in ((True, final), (False, editable)):
        export_binder({**deepcopy(spec), "flatten": flatten, "output": str(target)})
    prior = {path: path.read_bytes() for path in (final, editable)}
    # Ordinary replacement at the same path, visibly different, by a normal save.
    replacement = make_source(tmp_path / "replacement.pdf", fill=(0, 0, 0.9))
    replacement.replace(source)
    # The legacy path (a plan that carries no identities) happily follows it.
    legacy = deepcopy(spec)
    del legacy["source_fingerprints"]
    drifted = export_reference(legacy, tmp_path / "drifted.pdf")
    scale = 400 / 792
    spot = (round(172 * scale), round((792 - 630) * scale))
    old_pixel = render_reference(final, 1, 400).getpixel(spot)
    new_pixel = render_reference(drifted, 1, 400).getpixel(spot)
    assert old_pixel[0] > 200 and new_pixel[2] > 150 and new_pixel[0] < 60
    # The same bound plan does not: preview and export both refuse.
    error = refusal(spec)
    assert (error.code, str(error)) == ("SOURCE_CHANGED", fixed("SOURCE_CHANGED"))
    for flatten, target in ((True, final), (False, editable)):
        with pytest.raises(ValueError, match="source changed"):
            export_binder({**deepcopy(spec), "flatten": flatten, "output": str(target)})
        assert target.read_bytes() == prior[target]
    assert sorted(path.name for path in final.parent.iterdir()) == ["editable.pdf", "final.pdf"]
    assert before["png_base64"] and before["page"] == 1


def test_byte_identical_replacement_is_accepted_and_exports_the_same_plan(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    spec = plan(source)
    first = preview(spec, 1)
    original = source.read_bytes()
    stat_before = source.stat().st_mtime_ns
    # A normal save-over: new inode and new modification time, same bytes.
    scratch = tmp_path / "saved.pdf"
    scratch.write_bytes(original)
    scratch.replace(source)
    assert source.read_bytes() == original and source.stat().st_mtime_ns >= stat_before
    assert preview(spec, 1) == first
    output = tmp_path / "out.pdf"
    export_binder({**deepcopy(spec), "flatten": True, "output": str(output)})
    assert_matches_reference(first, output)


def test_probe_fingerprints_from_the_public_command_bind_a_plan(tmp_path):
    source = make_source(tmp_path / "source.pdf")
    probed = handle({"cmd": "probe", "path": str(source)})["probe"]["fingerprint"]
    assert probed == fingerprint_file(str(source))
    spec = plan(source, extra={"source_fingerprints": {"s": probed}})
    reply = handle({"cmd": "recipient_page_preview", "binder": spec, "page": 1})
    assert reply["ok"] is True and reply["result"] == preview(spec, 1)
    # Ordinary export without identities is untouched by the preview rule.
    legacy = deepcopy(spec)
    del legacy["source_fingerprints"]
    output = tmp_path / "ordinary.pdf"
    result = handle({"cmd": "export", "binder": {**legacy, "flatten": True, "output": str(output)}})
    assert result["ok"] is True and output.exists()
    with pytest.raises(RecipientPreviewRefusal) as caught:
        handle({"cmd": "recipient_page_preview", "binder": legacy, "page": 1})
    assert caught.value.code == "SOURCE_IDENTITY_REQUIRED"


def run_cli(payload: dict) -> tuple[subprocess.CompletedProcess[str], dict]:
    completed = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"],
                               cwd=ENGINE_ROOT, input=json.dumps(payload),
                               capture_output=True, text=True, check=False)
    return completed, json.loads(completed.stdout)


def test_cli_success_and_private_failure_envelopes(tmp_path):
    source = make_source(tmp_path / "SOURCE_PRIVATE_PATH.pdf")
    spec = plan(source)
    completed, reply = run_cli({"cmd": "recipient_page_preview", "binder": spec,
                                "page": 2, "max_edge": 512})
    assert completed.returncode == 0
    assert reply["ok"] is True and reply["result"]["page"] == 2
    assert max(reply["result"]["width_px"], reply["result"]["height_px"]) == 512
    for payload, code in (
        ({"cmd": "recipient_page_preview", "binder": spec, "page": 0}, "INVALID_PAGE"),
        ({"cmd": "recipient_page_preview", "binder": spec, "page": 9}, "PAGE_OUT_OF_RANGE"),
        ({"cmd": "recipient_page_preview", "binder": plan(
            source, extra={"sources": {"s": str(tmp_path / "gone.pdf")}}), "page": 1},
         "SOURCE_UNAVAILABLE"),
        ({"cmd": "recipient_page_preview", "binder": plan(
            source, extra={"source_fingerprints": {}}), "page": 1}, "SOURCE_IDENTITY_REQUIRED"),
        ({"cmd": "recipient_page_preview", "binder": "not a plan", "page": 1}, "INVALID_BINDER"),
    ):
        completed, reply = run_cli(payload)
        assert completed.returncode == 1
        assert reply == {"ok": False, "error": fixed(code)}
        assert "SOURCE_PRIVATE_PATH" not in completed.stdout + completed.stderr
        assert "trace" not in reply
