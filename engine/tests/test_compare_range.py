"""Bounded positional PDF overview, with no inferred page alignment."""
from __future__ import annotations

from hashlib import sha256

import pikepdf
from pikepdf import Array
import pytest
from reportlab.pdfgen import canvas

from workpaper_engine import compare_pages
from workpaper_engine.cli import handle
from workpaper_engine.compare_pages import compare_pdf_info, compare_pdf_pages, compare_pdf_range


def _make(path, pages, *, size=(612, 792), white_alpha=None):
    doc = canvas.Canvas(str(path), pagesize=size, invariant=1, pageCompression=0)
    for lines in pages:
        for index, line in enumerate(lines):
            doc.drawString(72, size[1] - 72 - 20 * index, line)
        if white_alpha is not None:
            doc.setFillColorRGB(1, 1, 1)
            doc.setFillAlpha(white_alpha)
            doc.rect(100, 500, 100, 100, fill=1, stroke=0)
        doc.showPage()
    doc.save()
    return path


def _command(before, after, *, start=0, limit=8):
    return {"beforePath": str(before), "afterPath": str(after),
            "beforeSha256": compare_pdf_info({"path": str(before)})["sha256"],
            "afterSha256": compare_pdf_info({"path": str(after)})["sha256"],
            "startPage": start, "limit": limit}


def test_cli_range_scalars_match_single_page_comparison_and_leave_files_untouched(tmp_path):
    before = _make(tmp_path / "before.pdf", [["A"], ["B"]])
    after = _make(tmp_path / "after.pdf", [["A"], ["Changed B"]])
    with pikepdf.open(after, allow_overwriting_input=True) as pdf:
        pdf.pages[1].obj.Rotate = 90
        pdf.save(after)
    original = before.read_bytes(), after.read_bytes()
    command = _command(before, after)
    response = handle({"cmd": "compare_pdf_range", **command})
    assert response["ok"] is True
    result = response["result"]
    assert result.keys() == {"beforeSha256", "afterSha256", "beforeCount", "afterCount", "startPage", "rows"}
    assert result["beforeCount"] == result["afterCount"] == 2
    assert [row["page"] for row in result["rows"]] == [0, 1]
    for index, row in enumerate(result["rows"]):
        single = compare_pdf_pages({**command, "beforePage": index, "afterPage": index})
        assert row == {"page": index, "kind": "pair", **{key: single[key] for key in (
            "appearanceChanged", "transparencyChanged", "geometryChanged", "textChanged", "textTruncated")}}
    assert result["rows"][0]["textChanged"] is False
    assert result["rows"][1]["textChanged"] is True
    assert result["rows"][1]["geometryChanged"] is True
    assert (before.read_bytes(), after.read_bytes()) == original


def test_no_text_alpha_and_geometry_flags_use_same_single_page_semantics(tmp_path):
    before = _make(tmp_path / "transparent.pdf", [[]], white_alpha=0)
    after = _make(tmp_path / "opaque.pdf", [[]], white_alpha=1)
    row = compare_pdf_range(_command(before, after))["rows"][0]
    assert row == {"page": 0, "kind": "pair", "appearanceChanged": False,
                   "transparencyChanged": True, "geometryChanged": False,
                   "textChanged": False, "textTruncated": False}
    cropped = tmp_path / "cropped.pdf"
    with pikepdf.open(before) as pdf:
        pdf.pages[0].obj.CropBox = Array([10, 20, 590, 760])
        pdf.save(cropped)
    geometry = compare_pdf_range(_command(before, cropped))["rows"][0]
    assert geometry["geometryChanged"] is True


def test_middle_insertion_is_positional_and_trailing_pages_are_explicit(tmp_path):
    before = _make(tmp_path / "before.pdf", [["A"], ["B"], ["C"]])
    after = _make(tmp_path / "after.pdf", [["A"], ["Inserted"], ["B"], ["C"]])
    result = compare_pdf_range(_command(before, after))
    assert [row["kind"] for row in result["rows"]] == ["pair", "pair", "pair", "afterOnly"]
    assert [row["textChanged"] for row in result["rows"][:3]] == [False, True, True]
    reverse = compare_pdf_range(_command(after, before, start=3))
    assert reverse["rows"] == [{"page": 3, "kind": "beforeOnly"}]


def test_window_bounds_and_one_snapshot_pair_per_request(tmp_path, monkeypatch):
    before = _make(tmp_path / "before.pdf", [[f"B{i}"] for i in range(10)])
    after = _make(tmp_path / "after.pdf", [[f"A{i}"] for i in range(10)])
    command = _command(before, after, start=2, limit=8)
    original_snapshot = compare_pages._snapshot
    paths = []
    def counted(path):
        paths.append(path)
        return original_snapshot(path)
    monkeypatch.setattr(compare_pages, "_snapshot", counted)
    result = compare_pdf_range(command)
    assert [row["page"] for row in result["rows"]] == list(range(2, 10))
    assert paths == [str(before), str(after), str(before), str(after)]
    assert [row["page"] for row in compare_pdf_range({**command, "startPage": 9})["rows"]] == [9]
    for changed in ({"startPage": 10}, {"startPage": -1}, {"startPage": True},
                    {"limit": 0}, {"limit": 9}, {"limit": 1.5}, {"limit": True}):
        with pytest.raises(ValueError):
            compare_pdf_range({**command, **changed})


def test_bad_hash_and_midflight_source_change_fail_whole_request(tmp_path, monkeypatch):
    before = _make(tmp_path / "before.pdf", [["A"], ["B"]])
    after = _make(tmp_path / "after.pdf", [["A"], ["B"]])
    command = _command(before, after)
    with pytest.raises(ValueError, match="changed"):
        compare_pdf_range({**command, "afterSha256": "0" * 64})
    original_pair = compare_pages._range_pair
    changed = False
    def changed_after_first(*args):
        nonlocal changed
        row = original_pair(*args)
        if not changed:
            changed = True
            after.write_bytes(after.read_bytes() + b"\n% changed after the snapshot\n")
        return row
    monkeypatch.setattr(compare_pages, "_range_pair", changed_after_first)
    with pytest.raises(ValueError, match="changed during comparison"):
        compare_pdf_range(command)
    assert sha256(before.read_bytes()).hexdigest() == command["beforeSha256"]


def test_bad_individual_page_is_unavailable_and_next_page_continues(tmp_path):
    before = _make(tmp_path / "before.pdf", [["A"], ["B"], ["C"]])
    after = _make(tmp_path / "after.pdf", [["A"], ["B"], ["C"]])
    with pikepdf.open(after, allow_overwriting_input=True) as pdf:
        pdf.pages[1].obj.CropBox = Array([500, 500, 400, 400])
        pdf.save(after)
    result = compare_pdf_range(_command(before, after))
    assert [row["kind"] for row in result["rows"]] == ["pair", "unavailable", "pair"]
    assert result["rows"][0]["appearanceChanged"] is False
    assert result["rows"][2]["appearanceChanged"] is False
    assert result["rows"][1] == {"page": 1, "kind": "unavailable"}


def test_unexpected_per_page_exception_propagates_instead_of_becoming_unavailable(tmp_path, monkeypatch):
    before = _make(tmp_path / "before.pdf", [["A"]])
    after = _make(tmp_path / "after.pdf", [["A"]])

    def broken_geometry(_page):
        raise ValueError("Unexpected geometry implementation error")

    monkeypatch.setattr(compare_pages, "_geometry", broken_geometry)
    with pytest.raises(ValueError, match="Unexpected geometry implementation error"):
        compare_pdf_range(_command(before, after))


def test_invalid_whole_pdf_is_not_disguised_as_unavailable_pages(tmp_path):
    before = _make(tmp_path / "before.pdf", [["A"]])
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(b"%PDF-1.7\nno page tree or xref\n")
    command = {"beforePath": str(before), "afterPath": str(damaged),
               "beforeSha256": sha256(before.read_bytes()).hexdigest(),
               "afterSha256": sha256(damaged.read_bytes()).hexdigest(),
               "startPage": 0, "limit": 1}
    with pytest.raises(pikepdf.PdfError):
        compare_pdf_range(command)


def test_truncated_native_text_is_null_without_hiding_visual_flags(tmp_path, monkeypatch):
    before = _make(tmp_path / "before.pdf", [["A"]])
    after = _make(tmp_path / "after.pdf", [["Changed A"]])
    original = compare_pages._native_lines
    calls = 0
    def truncated_once(data, index, geom):
        nonlocal calls
        calls += 1
        return ([], True, True) if calls == 1 else original(data, index, geom)
    monkeypatch.setattr(compare_pages, "_native_lines", truncated_once)
    row = compare_pdf_range(_command(before, after))["rows"][0]
    assert row["kind"] == "pair" and row["textChanged"] is None
    assert row["textTruncated"] is True and row["appearanceChanged"] is True
