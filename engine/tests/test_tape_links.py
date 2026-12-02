"""Exported tape links, checked in real PDF coordinates."""

from __future__ import annotations

import pikepdf
import pytest
from pikepdf import Array, Name

from workpaper_engine import appearance, binder, session_store
from workpaper_engine.geometry import page_geom, user_to_visual, visual_to_user


def _source_pdf(path, rotate: int) -> None:
    with pikepdf.new() as pdf:
        for _ in range(2):
            page = pdf.add_blank_page(page_size=(700, 900))
            page.CropBox = Array([45, 65, 645, 845])
            page.Rotate = rotate
        pdf.save(path)


def _spec(source, output, *, flatten: bool) -> dict:
    lines = [
        "1 - 0 |          |          |  ",
        "1 - 1 | A        |   8,175.00 | +",
        "1 - 2 | B        |   8,175.00 | +",
        "1 - 3 | Credit   |    -250.00 | -",
        "1 - T | Total    |  16,100.00 | *",
        "1 - V | Variance |     +250.00 |  ",
    ]
    entries = [
        {"value": 8175, "op": "+"},
        {"value": 8175, "op": "+"},
        {"value": 250, "op": "-"},
    ]
    return {
        "sources": {"a": str(source)},
        "pages": [
            {"id": "tape", "source": "a", "index": 0},
            {"id": "source", "source": "a", "index": 1},
        ],
        "annotations": [{
            "kind": "tape", "page": "tape", "nx": 0.58, "ny": 0.55,
            "lines": lines, "tape": {"entries": entries, "total": 16100},
            "source_links": [
                {"entry_index": 0, "line_index": 1, "target_page": "source", "rect_n": [0.12, 0.20, 0.28, 0.23]},
                {"entry_index": 1, "line_index": 2, "target_page": "source", "rect_n": [0.12, 0.33, 0.28, 0.36]},
                {"entry_index": 2, "line_index": 3, "target_page": "source", "rect_n": [0.12, 0.45, 0.28, 0.48]},
                {"entry_index": 2, "line_index": 3, "target_page": "deleted", "rect_n": [0.12, 0.45, 0.28, 0.48]},
            ],
        }],
        "flatten": flatten,
        "output": str(output),
        **({} if flatten else {"session": {"formatVersion": 7, "pages": []}}),
    }


def _visual_box(geom, rect):
    a = user_to_visual(geom, float(rect[0]), float(rect[1]))
    b = user_to_visual(geom, float(rect[2]), float(rect[3]))
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("delta", [0, 90])
@pytest.mark.parametrize("flatten", [False, True])
def test_tape_row_links_fit_exact_source_regions(tmp_path, rotate, delta, flatten) -> None:
    source = tmp_path / "source.pdf"
    output = tmp_path / "binder.pdf"
    _source_pdf(source, rotate)
    spec = _spec(source, output, flatten=flatten)
    spec["pages"][1]["rotate"] = delta
    binder.export_binder(spec)

    with pikepdf.open(output) as pdf:
        page = pdf.pages[0]
        geom = page_geom(page.obj)
        target_geom = page_geom(pdf.pages[1].obj)
        links = [a for a in page.Annots if a.Subtype == Name.Link]
        if flatten:
            appearances = [obj.read_bytes() for obj in page.Resources.XObject.values()]
        else:
            appearances = [a.AP.N.read_bytes() for a in page.Annots if a.Subtype == Name.Stamp]
        assert any(b"+250.00" in stream for stream in appearances)
        assert len(links) == 3  # the negative row links; deleted destination does not
        assert [str(a.NM) for a in links] == [
            "wpt-tape-link-0000-0000", "wpt-tape-link-0000-0001", "wpt-tape-link-0000-0002"
        ]
        w, h = appearance.tape_size(spec["annotations"][0]["lines"])
        _, line_h, pad = appearance.tape_metrics()
        dw, dh = geom.display_size
        card_top = 0.55 * dh - h / 2
        for row, link in enumerate(links):
            box = _visual_box(geom, link.Rect)
            assert box[0] == pytest.approx((0.58 * dw - w / 2 + pad / 2) / dw)
            assert box[2] == pytest.approx((0.58 * dw + w / 2 - pad / 2) / dw)
            assert box[1] == pytest.approx((card_top + pad + (row + 1) * line_h) / dh)
            assert box[3] == pytest.approx((card_top + pad + (row + 2) * line_h) / dh)
            assert link.Dest[0].objgen == pdf.pages[1].obj.objgen
            assert link.Dest[1] == Name.FitR
            fit = [float(v) for v in link.Dest[2:]]
            source_rect = spec["annotations"][0]["source_links"][row]["rect_n"]
            corners = [visual_to_user(target_geom, x, y) for x, y in
                       ((source_rect[0], source_rect[1]), (source_rect[2], source_rect[3]))]
            assert fit[0] <= min(p[0] for p in corners) < max(p[0] for p in corners) <= fit[2]
            assert fit[1] <= min(p[1] for p in corners) < max(p[1] for p in corners) <= fit[3]
            raw_w = max(p[0] for p in corners) - min(p[0] for p in corners)
            raw_h = max(p[1] for p in corners) - min(p[1] for p in corners)
            assert fit[2] - fit[0] <= raw_w + 4.000001
            assert fit[3] - fit[1] <= raw_h + 4.000001
        recovered = session_store.read_session(pdf)
        if flatten:
            assert recovered["found"] is False and recovered["flattened"] is True
        else:
            assert recovered["found"] is True
            assert recovered["payload_intact"] is True
            assert recovered["session"] == spec["session"]


def test_editable_reexport_replaces_tape_links(tmp_path) -> None:
    source = tmp_path / "source.pdf"
    first = tmp_path / "first.pdf"
    clean = tmp_path / "clean.pdf"
    second = tmp_path / "second.pdf"
    _source_pdf(source, 90)
    binder.export_binder(_spec(source, first, flatten=False))
    session_store.clean_copy(str(first), str(clean))
    with pikepdf.open(clean) as pdf:
        assert all(a.Subtype != Name.Link for page in pdf.pages for a in page.get(Name.Annots, []))
    spec = _spec(clean, second, flatten=False)
    spec["pages"][0]["index"] = 0
    spec["pages"][1]["index"] = 1
    binder.export_binder(spec)
    with pikepdf.open(second) as pdf:
        assert len([a for a in pdf.pages[0].Annots if a.Subtype == Name.Link]) == 3
