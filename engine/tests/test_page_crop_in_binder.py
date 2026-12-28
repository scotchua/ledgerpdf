"""A page cropped inside the binder: export, saved session and reopen."""
from __future__ import annotations

import json
from hashlib import sha256

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name

from workpaper_engine import binder, bookmark_index, session_store
from workpaper_engine.geometry import crop_page_object, page_geom, uncrop_page_object, user_to_visual

CROP = [0.1, 0.05, 0.8, 0.9]


def _source(path, *, media=(0, 0, 612, 792), box=None, rotate=0, pages=1):
    with pikepdf.new() as pdf:
        for number in range(pages):
            page = pdf.add_blank_page(page_size=(612, 792))
            page.obj.MediaBox = Array(list(media))
            if box:
                page.obj.CropBox = Array(list(box))
            if rotate:
                page.obj.Rotate = rotate
            page.obj.Contents = pdf.make_stream(b"0 0 1 rg 100 200 50 40 re f % page " + str(number).encode())
        pdf.save(path)
    return path


def _export(tmp_path, source, pages, name="out.pdf", **spec):
    output = tmp_path / name
    binder.export_binder({
        "output": str(output), "sources": {"s": str(source)}, "pages": pages,
        "bookmarks": [], "annotations": [], **spec,
    })
    return output


def _geom(path, index=0):
    with pikepdf.open(path) as pdf:
        return page_geom(pdf.pages[index].obj)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("own", [0, 90, 180, 270])
def test_the_visible_page_is_the_kept_part_at_every_turn(tmp_path, own, turn):
    box = (20, 30, 520, 730)
    source = _source(tmp_path / "s.pdf", box=box, rotate=own)
    before = _geom(source)
    out = _geom(_export(tmp_path, source, [
        {"id": "a", "source": "s", "index": 0, "rotate": turn, "crop": CROP}]))
    assert out.rotate == (own + turn) % 360

    # The same spot of the paper, seen on the source page and on the cropped page.
    spot = (box[0] + 200, box[1] + 300)
    x, y = user_to_visual(before, *spot)
    turned = {0: (x, y), 90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}[turn]
    x0, y0, x1, y1 = CROP
    kept = {0: CROP, 90: [1 - y1, x0, 1 - y0, x1], 180: [1 - x1, 1 - y1, 1 - x0, 1 - y0],
            270: [y0, 1 - x1, y1, 1 - x0]}[turn]
    expected = ((turned[0] - kept[0]) / (kept[2] - kept[0]), (turned[1] - kept[1]) / (kept[3] - kept[1]))
    assert user_to_visual(out, *spot) == pytest.approx(expected, abs=1e-6)


def test_only_the_visible_box_changes_and_a_repeated_page_keeps_its_own(tmp_path):
    source = _source(tmp_path / "s.pdf")
    original = source.read_bytes()
    out = _export(tmp_path, source, [
        {"id": "a", "source": "s", "index": 0, "rotate": 0, "crop": CROP},
        {"id": "b", "source": "s", "index": 0, "rotate": 0},
        {"id": "c", "source": "s", "index": 0, "rotate": 90, "crop": [0, 0, 1, 0.5]},
    ])
    assert source.read_bytes() == original
    with pikepdf.open(out) as pdf:
        assert [float(v) for v in pdf.pages[0].obj.CropBox] == pytest.approx([61.2, 79.2, 489.6, 752.4])
        assert [float(v) for v in pdf.pages[0].obj.MediaBox] == [0, 0, 612, 792]
        assert page_geom(pdf.pages[1].obj).crop == (0, 0, 612, 792)
        assert page_geom(pdf.pages[2].obj).crop == pytest.approx((0, 396, 612, 792))
        # Cropping hides the rest of the page. It does not remove it.
        assert pdf.pages[0].obj.Contents.read_bytes().startswith(b"0 0 1 rg")


def test_marks_are_placed_on_the_visible_page(tmp_path):
    source = _source(tmp_path / "s.pdf")
    out = _export(tmp_path, source, [{"id": "a", "source": "s", "index": 0, "rotate": 0, "crop": CROP}],
                  annotations=[{"kind": "tick", "page": "a", "nx": 0.5, "ny": 0.25, "size": 20}])
    with pikepdf.open(out) as pdf:
        x0, y0, x1, y1 = (float(v) for v in pdf.pages[0].obj.Annots[0].Rect)
    assert ((x0 + x1) / 2, (y0 + y1) / 2) == pytest.approx((61.2 + 428.4 / 2, 752.4 - 673.2 / 4), abs=0.01)


@pytest.mark.parametrize("crop", [
    [0, 0, 1], [0, 0, 1, 1.01], [0.5, 0, 0.5, 1], [0, 0, "1", 1], [0, 0, True, 1], [0, 0, 0.001, 1],
    [float("nan"), 0, 1, 1], "all", {}])
def test_a_damaged_crop_stops_the_export(tmp_path, crop):
    source = _source(tmp_path / "s.pdf")
    with pytest.raises(ValueError, match="crop"):
        _export(tmp_path, source, [{"id": "a", "source": "s", "index": 0, "rotate": 0, "crop": crop}])
    assert not (tmp_path / "out.pdf").exists()


# --------------------------------------------------------------- saved session

def _session(pages, version=16, **more):
    return {"formatVersion": version, "sources": [], "pages": pages, "seq": 1, **more}


def _reopen(path, tmp_path, name="clean.pdf"):
    clean = tmp_path / name
    return session_store.clean_copy(str(path), str(clean)), clean


@pytest.mark.parametrize("own", [0, 90, 180, 270])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_reopening_shows_the_whole_page_again_so_the_crop_can_be_removed(tmp_path, own, turn):
    box = (12.345, 30, 520.5, 730.25)
    source = _source(tmp_path / "s.pdf", box=box, rotate=own, pages=2)
    pages = [{"id": "a", "source": "s", "index": 0, "rotate": turn, "crop": CROP},
             {"id": "b", "source": "s", "index": 1, "rotate": 0}]
    out = _export(tmp_path, source, pages, session=_session(pages))
    result, clean = _reopen(out, tmp_path)
    assert result["uncropped_pages"] == [0]
    assert _geom(clean).crop == pytest.approx(box, abs=1e-9)
    assert _geom(clean).rotate == (own + turn) % 360
    assert _geom(clean, 1).crop == pytest.approx(box)
    # The saved binder itself still opens cropped in any other program.
    assert _geom(out).crop != pytest.approx(box, abs=1)


def test_many_saves_do_not_move_the_page(tmp_path):
    box = (12.345, 30.001, 520.499, 730.25)
    source = _source(tmp_path / "s.pdf", box=box)
    pages = [{"id": "a", "source": "s", "index": 0, "rotate": 0, "crop": [1 / 3, 1 / 7, 2 / 3, 6 / 7]}]
    at = source
    for turn in range(12):
        out = _export(tmp_path, at, pages, f"o{turn}.pdf", session=_session(pages))
        at = _reopen(out, tmp_path, f"c{turn}.pdf")[1]
    assert _geom(at).crop == pytest.approx(box, abs=1e-9)


def test_a_binder_changed_elsewhere_is_not_guessed_at(tmp_path):
    source = _source(tmp_path / "s.pdf")
    pages = [{"id": "a", "source": "s", "index": 0, "rotate": 0, "crop": CROP}]
    out = _export(tmp_path, source, pages, session=_session(pages))
    with pikepdf.open(out, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj.CropBox = Array([100, 100, 300, 300])
        pdf.save(out)
    result, clean = _reopen(out, tmp_path)
    assert result["uncropped_pages"] == []
    assert _geom(clean).crop == (100, 100, 300, 300)


def test_an_uncropped_or_plain_pdf_reopens_as_before(tmp_path):
    source = _source(tmp_path / "s.pdf")
    pages = [{"id": "a", "source": "s", "index": 0, "rotate": 0}]
    out = _export(tmp_path, source, pages, session=_session(pages, 8))
    assert _reopen(out, tmp_path)[0]["uncropped_pages"] == []
    assert _reopen(source, tmp_path)[0]["uncropped_pages"] == []


@pytest.mark.parametrize("page,version", [
    ({"id": "a", "crop": CROP}, 15),
    ({"id": "a", "evidenceOrigin": {"fingerprint": "a" * 64, "sourceIndex": 0, "kept": CROP}}, 15),
    ({"id": "a", "crop": [0, 0, 1, 2]}, 16),
    ({"id": "a", "evidenceOrigin": {"fingerprint": "a" * 64, "sourceIndex": 0, "kept": [1, 0, 0, 1]}}, 16),
])
def test_a_crop_needs_format_16_and_must_be_sound(page, version):
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError, match="crop"):
            session_store.embed_session(pdf, _session([page], version))


def test_one_printed_figure_is_recognized_on_two_differently_cropped_copies():
    def figure(page, rect):
        return {"page": page, "fingerprint": "b" * 64, "sourceIndex": 0, "text": "125.00", "rect": rect}

    def state(line, total):
        return _session(
            [{"id": "a", "rotate": 0, "crop": [0, 0, 1, 0.5]}, {"id": "b", "rotate": 90, "crop": [0, 0, 0.5, 1]}],
            tapes=[{"id": "tp", "page": "a", "entries": [{"value": 125, "op": "+", "source": line}],
                    "footing": {"expectedCents": 12500, "toleranceCents": 0, "statedSource": total}}])

    # Whole page: [0.2, 0.1, 0.3, 0.12]. On copy a the height is halved; copy b is turned and halved too.
    on_a = figure("a", [0.2, 0.2, 0.3, 0.24])
    same_on_b = figure("b", [0.88, 0.4, 0.9, 0.6])
    other_on_b = figure("b", [0.78, 0.4, 0.8, 0.6])
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        with pytest.raises(ValueError, match="reuses an addend"):
            session_store.embed_session(pdf, state(on_a, same_on_b))
        session_store.embed_session(pdf, state(on_a, other_on_b))


def test_the_printed_index_plan_follows_the_crop():
    def plan(crop):
        page = {"id": "a", "source": "s", "index": 0, "rotate": 0}
        return bookmark_index.plan_index({
            "pages": [{**page, "crop": crop} if crop is not None else page],
            "bookmarks": [{"title": "Cash", "page": "a", "children": []}],
            "source_fingerprints": {"s": {"sha256": "c" * 64}}}).preview_id

    assert plan(None) != plan(CROP) != plan([0, 0, 1, 0.5])
    with pytest.raises(ValueError):
        plan([0, 0, 1, 2])


def test_a_tampered_session_never_moves_a_page(tmp_path):
    source = _source(tmp_path / "s.pdf")
    pages = [{"id": "a", "source": "s", "index": 0, "rotate": 0, "crop": CROP}]
    out = _export(tmp_path, source, pages, session=_session(pages))
    with pikepdf.open(out) as pdf:
        envelope = json.loads(session_store._read_catalog_attachment(pdf))
        assert envelope["payload_sha256"] == sha256(
            json.dumps(envelope["session"], separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        envelope["session"]["pages"][0]["crop"] = [0.4, 0.4, 0.6, 0.6]
        forged = json.dumps(envelope).encode()
        original = session_store._read_catalog_attachment, session_store._read_page_attachment
        try:
            session_store._read_catalog_attachment = session_store._read_page_attachment = lambda _pdf: forged
            assert session_store._restore_cropped_pages(pdf) == []
        finally:
            session_store._read_catalog_attachment, session_store._read_page_attachment = original


def test_crop_and_uncrop_are_exact_inverses_on_an_offset_page():
    for own in (0, 90, 180, 270):
        page = Dictionary(Type=Name.Page, MediaBox=Array([-50, 25, 450, 775]), Rotate=own)
        crop_page_object(page, CROP)
        assert page_geom(page).crop != (-50, 25, 450, 775)
        uncrop_page_object(page, CROP, 0)
        assert page_geom(page).crop == pytest.approx((-50, 25, 450, 775), abs=1e-9)


def test_a_cropped_page_moved_elsewhere_can_still_be_uncropped(tmp_path):
    source = _source(tmp_path / "s.pdf", pages=3)
    pages = [{"id": f"p{i}", "source": "s", "index": i, "rotate": 0, "w": 612, "h": 792,
              **({"crop": CROP} if i == 0 else {})} for i in range(3)]
    out = _export(tmp_path, source, pages, session=_session(pages))
    with pikepdf.open(out, allow_overwriting_input=True) as pdf:
        kids = list(pdf.Root.Pages.Kids)
        pdf.Root.Pages.Kids = Array([kids[2], kids[0], kids[1]])
        pdf.save(out)
    result = session_store.clean_copy(str(out), str(tmp_path / "working.pdf"))
    assert result["uncropped_pages"] == [1]
    assert _geom(tmp_path / "working.pdf", 1).crop == pytest.approx((0, 0, 612, 792))
