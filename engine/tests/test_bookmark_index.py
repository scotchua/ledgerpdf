"""Synthetic path-free preview and printed, clickable recipient appendix."""

from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import subprocess

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Name
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import bookmark_index as index_module
from workpaper_engine.binder import export_binder
from workpaper_engine.bookmark_index import (
    FONT_NAME, FONT_SIZE, LEFT, LINE_HEIGHT, PAGE_COLUMN,
    bookmark_index_preview, plan_index,
)
from workpaper_engine.cli import handle
from workpaper_engine.page_labels import explicit_page_labels
from workpaper_engine.probe import fingerprint_file


def source_pdf(path: Path, count: int = 3) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for index in range(count):
        canvas.setFont("Helvetica", 16)
        canvas.drawString(75, 700, f"Original workpaper {index + 1}")
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.docinfo[Name.Title] = "SOURCE_PRIVATE_TITLE"
        pdf.save(path.with_suffix(".prepared.pdf"), deterministic_id=True)
    path.with_suffix(".prepared.pdf").replace(path)


def plan(source: Path, *, labels: bool = True) -> dict:
    pages = [
        {"id": "third", "source": "s", "index": 2, "rotate": 90},
        {"id": "first", "source": "s", "index": 0, "rotate": 0},
        {"id": "second", "source": "s", "index": 1, "rotate": 180},
    ]
    if labels:
        for page, label in zip(pages, ("WP-C", "WP-A", "")):
            page["label"] = label
    return {
        "pages": pages,
        "bookmarks": [{"title": "Café parent", "page": "third", "children": [
            {"title": "A long ordinary workpaper title " * 7, "page": "first"},
            {"title": "Second child", "page": "second"},
        ]}],
        "source_fingerprints": {"s": {"sha256": fingerprint_file(str(source))["sha256"]}},
    }


def export_spec(source: Path, output: Path, public: dict, token: str | None) -> dict:
    fp = fingerprint_file(str(source))
    fp["sha256"] = public["source_fingerprints"]["s"]["sha256"]
    spec = {
        **deepcopy(public), "sources": {"s": str(source)},
        "source_fingerprints": {"s": fp}, "output": str(output),
        "annotations": [],
        "links": [{"page": "third", "target_page": "first",
                   "rect_n": [0.1, 0.1, 0.2, 0.2]}],
        "flatten": True,
        "session": {"private_follow_up_reason": "SECRET_REVIEW_REASON"},
    }
    if token is not None:
        spec["bookmark_index_preview_id"] = token
    return spec


def rendered(path: Path, index: int) -> bytes:
    with pdfium.PdfDocument(path) as pdf:
        return pdf[index].render(scale=1, draw_annots=True).to_pil().convert("RGB").tobytes()


def assert_row_links(pdf: pikepdf.Pdf, preview) -> None:
    for row in preview.rows:
        page = pdf.pages[preview.binder_page_count + row.index_page - 1]
        for x, lines in ((LEFT + row.depth * 14, row.title_lines),
                         (PAGE_COLUMN, row.label_lines)):
            for line_number, line in enumerate(lines):
                if not line.strip():
                    continue
                baseline = row.top - line_number * LINE_HEIGHT
                width = pdfmetrics.stringWidth(line, FONT_NAME, FONT_SIZE)
                expected = [x - 1, baseline - 3, x + width + 1,
                            baseline + FONT_SIZE + 2]
                matches = [annot for annot in page.Annots
                           if annot.Subtype == Name.Link and
                           annot.Dest[0] == pdf.pages[row.page_number - 1].obj and
                           list(map(float, annot.Rect)) == pytest.approx(expected)]
                assert len(matches) == 1, (row.title, line_number, expected)


def test_preview_is_path_free_and_exact_ordered_rows(tmp_path):
    source = tmp_path / "SOURCE_PRIVATE_PATH.pdf"
    source_pdf(source)
    public = plan(source)
    first = bookmark_index_preview({"binder": public})
    assert first["binder_page_count"] == 3
    assert first["index_page_count"] == 1
    assert first["index_labels"] == ["INDEX-1-1"]
    assert first["outline_title"] == "Workpaper index"
    assert [(row["depth"], row["title"], row["page_number"], row["page_label"],
             row["index_page"]) for row in first["rows"]] == [
        (0, "Café parent", 1, "WP-C", 1),
        (1, ("A long ordinary workpaper title " * 7).strip(), 2, "WP-A", 1),
        (1, "Second child", 3, "", 1),
    ]
    assert len(first["preview_id"]) == 64
    assert first == handle({"cmd": "bookmark_index_preview", "binder": public})["result"]
    assert str(source) not in json.dumps(first)
    assert "SECRET_REVIEW_REASON" not in json.dumps(first)
    with pytest.raises(ValueError, match="only pages"):
        bookmark_index_preview({"binder": {**public, "sources": {"s": str(source)}}})
    with pytest.raises(ValueError, match="path-free source digest"):
        bookmark_index_preview({"binder": {
            **public, "source_fingerprints": {"s": fingerprint_file(str(source))}
        }})


def test_flattened_export_appendix_links_labels_reopen_and_print(tmp_path):
    source = tmp_path / "SOURCE_PRIVATE_PATH.pdf"
    source_pdf(source)
    public = plan(source)
    preview = plan_index(public)
    baseline = tmp_path / "baseline.pdf"
    tape = {
        "kind": "tape", "page": "third", "nx": 0.58, "ny": 0.55,
        "lines": ["1 - 1 | Source |      10.00 | +"],
        "tape": {"entries": [{"value": 10, "op": "+"}], "total": 10},
        "source_links": [{"entry_index": 0, "line_index": 0,
                          "target_page": "second", "rect_n": [0.1, 0.2, 0.2, 0.23]}],
    }
    baseline_spec = export_spec(source, baseline, public, None)
    baseline_spec["bookmarks"][0].update(color="red", bold=True)
    baseline_spec["annotations"] = [tape]
    result_base = export_binder(baseline_spec)
    assert result_base["pages"] == 3
    output = tmp_path / "recipient.pdf"
    spec = export_spec(source, output, public, preview.preview_id)
    spec["bookmarks"][0].update(color="red", bold=True)
    spec["annotations"] = [tape]
    result = export_binder(spec)
    assert result["pages"] == 4 and result["bookmark_index_pages"] == 1
    assert result["final_index"] == {"third": 0, "first": 1, "second": 2}
    assert b"SECRET_REVIEW_REASON" not in output.read_bytes()
    assert str(source).encode() not in output.read_bytes()
    with pikepdf.open(output) as pdf, pdf.open_outline() as outline:
        with pikepdf.open(baseline) as original:
            left, right = original.Root.Outlines.First, pdf.Root.Outlines.First
            assert (list(left.C), left.F, left.Count) == (list(right.C), right.F, right.Count)
        assert not pdf.check_pdf_syntax()
        assert len(pdf.pages) == 4
        assert explicit_page_labels(pdf) == {0: "WP-C", 1: "WP-A", 2: "", 3: "INDEX-1-1"}
        assert [item.title for item in outline.root] == ["Café parent", "Workpaper index"]
        assert [item.title for item in outline.root[0].children] == [
            ("A long ordinary workpaper title " * 7).strip(), "Second child"
        ]
        assert outline.root[1].destination[0] == pdf.pages[3].obj
        assert len(pdf.pages[0].Annots) == 2  # Connector and printed tape source link survive.
        assert pdf.pages[0].Annots[0].Dest[0] == pdf.pages[1].obj
        assert pdf.pages[0].Annots[1].Dest[0] == pdf.pages[2].obj
        assert pdf.pages[0].Annots[1].Dest[1] == Name.FitR
        annotations = list(pdf.pages[3].Annots)
        assert len(annotations) >= len(preview.rows) * 2
        destinations = {annot.Dest[0].objgen for annot in annotations}
        assert destinations == {pdf.pages[index].obj.objgen for index in range(3)}
        for annot in annotations:
            assert annot.Subtype == Name.Link and annot.Dest[1] == Name.Fit
            left, bottom, right, top = map(float, annot.Rect)
            assert 40 <= left < right <= 570 and 50 <= bottom < top <= 725
        assert_row_links(pdf, preview)
        assert pdf.pages[3].obj.get(Name("/WPT_Session")) is None
    with pdfium.PdfDocument(output) as reader:
        assert [reader.get_page_label(index) for index in range(4)] == [
            "WP-C", "WP-A", "", "INDEX-1-1"
        ]
        printed = reader[3].get_textpage().get_text_range()
        assert "Workpaper index" in printed and "Café parent" in printed
        assert "A long ordinary workpaper title" in printed
        assert "SECRET_REVIEW_REASON" not in printed
    for index in range(3):
        assert rendered(output, index) == rendered(baseline, index)
    print_path = tmp_path / "print-index"
    subprocess.run(["pdftoppm", "-f", "4", "-l", "4", "-singlefile",
                    "-png", str(output), str(print_path)], check=True, capture_output=True)
    assert print_path.with_suffix(".png").stat().st_size > 10_000


def test_previously_unlabeled_original_pages_keep_physical_labels(tmp_path):
    source = tmp_path / "unlabeled.pdf"
    source_pdf(source)
    public = plan(source, labels=False)
    preview = plan_index(public)
    assert [row.page_label for row in preview.rows] == ["1", "2", "3"]
    output = tmp_path / "recipient.pdf"
    export_binder(export_spec(source, output, public, preview.preview_id))
    with pdfium.PdfDocument(output) as reader:
        assert [reader.get_page_label(index) for index in range(4)] == [
            "1", "2", "3", "INDEX-1-1"
        ]


def test_multi_page_wrapping_links_and_distinct_appendix_labels(tmp_path):
    source = tmp_path / "many.pdf"
    source_pdf(source)
    public = plan(source)
    public["pages"][0]["label"] = "INDEX-1-1"  # Candidate prefix must avoid collision.
    public["bookmarks"] = [
        {"title": f"Section {index:03d} " + "title words " * 9,
         "page": ("third", "first", "second")[index % 3]}
        for index in range(120)
    ]
    preview = plan_index(public)
    assert preview.index_page_count > 1
    assert len(preview.rows) == 120
    assert all(label not in preview.original_labels for label in preview.index_labels)
    assert preview.rows[0].index_page == 1
    assert preview.rows[-1].index_page == preview.index_page_count
    output = tmp_path / "multi.pdf"
    export_binder(export_spec(source, output, public, preview.preview_id))
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 3 + preview.index_page_count
        for relative in range(preview.index_page_count):
            assert pdf.pages[3 + relative].Annots
        assert_row_links(pdf, preview)
    with pdfium.PdfDocument(output) as reader:
        text = " ".join(reader[3 + index].get_textpage().get_text_range()
                        for index in range(preview.index_page_count))
        assert "Section 000" in text and "Section 119" in text


def test_token_binds_source_revision_order_rotation_title_and_label(tmp_path):
    source = tmp_path / "source.pdf"
    source_pdf(source)
    public = plan(source)
    token = plan_index(public).preview_id
    for change in ("title", "page order", "rotate", "label", "digest"):
        altered = deepcopy(public)
        if change == "title":
            altered["bookmarks"][0]["title"] = "Changed title"
        elif change == "page order":
            altered["pages"].reverse()
        elif change == "rotate":
            altered["pages"][0]["rotate"] = 0
        elif change == "label":
            altered["pages"][1]["label"] = "Changed label"
        else:
            altered["source_fingerprints"]["s"]["sha256"] = "b" * 64
        assert plan_index(altered).preview_id != token, change
        output = tmp_path / f"{change.replace(' ', '-')}.pdf"
        with pytest.raises(ValueError, match="preview is stale"):
            export_binder(export_spec(source, output, altered, token))
        assert not output.exists()
    output = tmp_path / "editable.pdf"
    with pytest.raises(ValueError, match="flattened export"):
        export_binder({**export_spec(source, output, public, token), "flatten": False})
    assert not output.exists()
    with pikepdf.open(source) as pdf:
        pdf.docinfo[Name.Title] = "CHANGED_SOURCE_METADATA"
        pdf.save(tmp_path / "changed.pdf")
    (tmp_path / "changed.pdf").replace(source)
    with pytest.raises(ValueError, match="source changed since import"):
        export_binder(export_spec(source, output, public, token))
    assert not output.exists()


def test_font_or_actual_wrap_change_invalidates_preview(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    source_pdf(source)
    public = plan(source)
    original = plan_index(public)
    monkeypatch.setattr(index_module, "TITLE_RIGHT", 300.0)
    changed_wrap = plan_index(public)
    assert changed_wrap.rows[1].title_lines != original.rows[1].title_lines
    assert changed_wrap.preview_id != original.preview_id
    output = tmp_path / "must-not-publish.pdf"
    with pytest.raises(ValueError, match="preview is stale"):
        export_binder(export_spec(source, output, public, original.preview_id))
    assert not output.exists()
    monkeypatch.setattr(index_module, "TITLE_RIGHT", 444.0)
    monkeypatch.setattr(index_module, "_font_sha256", lambda: "f" * 64)
    changed_font = plan_index(public)
    assert changed_font.rows == original.rows
    assert changed_font.preview_id != original.preview_id


def test_existing_workpaper_index_outline_title_stays_on_original_page(tmp_path):
    source = tmp_path / "source.pdf"
    source_pdf(source)
    public = plan(source)
    public["bookmarks"] = [{"title": "Workpaper index", "page": "second"}]
    preview = plan_index(public)
    assert preview.outline_title == "Workpaper index (appendix)"
    output = tmp_path / "recipient.pdf"
    export_binder(export_spec(source, output, public, preview.preview_id))
    with pikepdf.open(output) as pdf, pdf.open_outline() as outline:
        assert [item.title for item in outline.root] == [
            "Workpaper index", "Workpaper index (appendix)"]
        assert outline.root[0].destination[0] == pdf.pages[2].obj
        assert outline.root[1].destination[0] == pdf.pages[3].obj
        assert_row_links(pdf, preview)
    public["bookmarks"].append({"title": "Workpaper index (appendix)", "page": "first"})
    assert plan_index(public).outline_title == "Workpaper index (appendix 2)"


@pytest.mark.parametrize("mutation, message", [
    (lambda p: p.update(bookmarks=[]), "at least one bookmark"),
    (lambda p: p["bookmarks"][0].update(title="☃"), r"Index row 1 title.*U\+2603"),
    (lambda p: p["bookmarks"][0].update(title="bad\nline"), r"U\+000A"),
    (lambda p: p["bookmarks"][0].update(title="X" * 513), "length limit"),
    (lambda p: p["bookmarks"][0].update(page="missing"), "no current binder destination"),
    (lambda p: p["pages"][0].update(label="重複"), r"Physical page 1 label.*U\+91CD"),
    (lambda p: p["source_fingerprints"]["s"].update(sha256="0"), "current source SHA"),
])
def test_explicit_refusals(tmp_path, mutation, message):
    source = tmp_path / "source.pdf"
    source_pdf(source)
    public = plan(source)
    mutation(public)
    with pytest.raises(ValueError, match=message):
        plan_index(public)


def test_bounds_and_empty_rendered_label(tmp_path):
    source = tmp_path / "source.pdf"
    source_pdf(source)
    public = plan(source)
    public["bookmarks"] = [{"title": f"Row {index}", "page": "first"}
                           for index in range(501)]
    with pytest.raises(ValueError, match="500 bookmark rows"):
        plan_index(public)
    public = plan(source)
    deep = {"title": "Deep", "page": "first"}
    root = deep
    for _ in range(13):
        child = {"title": "Deep", "page": "first"}
        root["children"] = [child]
        root = child
    public["bookmarks"] = [deep]
    with pytest.raises(ValueError, match="12 bookmark levels"):
        plan_index(public)
    public = plan(source)
    public["pages"][0]["label"] = "W" * 1_024
    with pytest.raises(ValueError, match="too tall"):
        plan_index(public)
    public = plan(source)
    public["bookmarks"] = [{"title": "W" * 512, "page": "first"}
                           for _ in range(500)]
    with pytest.raises(ValueError, match="64 appendix pages"):
        plan_index(public)
