"""Read-only listing of native PDF Text and Highlight comments (`source_comments`)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from workpaper_engine.source_comments import (
    CommentsRefusal, CommentsSourceChanged, MAX_TEXT_BYTES, source_comments,
)

ENGINE = Path(__file__).resolve().parents[1]
FIXTURE = ENGINE.parent / "ipad" / "Tests" / "make_comments_fixture.py"


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def read(path: Path, pages: list[int]) -> dict:
    return source_comments({"path": str(path), "expected_sha256": digest(path), "pages": pages})


@pytest.fixture(scope="module")
def ipad_fixture(tmp_path_factory) -> Path:
    pytest.importorskip("reportlab")
    spec = importlib.util.spec_from_file_location("make_comments_fixture", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = tmp_path_factory.mktemp("comments") / "comments.pdf"
    module.ordinary(base)
    return base


def test_reference_fixture_lists_only_visible_text_and_highlights(ipad_fixture):
    before = ipad_fixture.read_bytes()
    result = read(ipad_fixture, [0, 1, 2])
    assert ipad_fixture.read_bytes() == before, "listing must not modify the source"
    pages = {page["index"]: page for page in result["pages"]}
    assert result["sha256"] == digest(ipad_fixture) and result["page_count"] == 3
    first, second = pages[0]["rows"]
    assert first["kind"] == second["kind"] == "Text"
    assert first["contents"] == second["contents"] == "Review this amount"
    assert first["author"] == second["author"] == "Pat"
    # Equal notes on one page, and on another page, stay distinct rows.
    cross = pages[1]["rows"][0]
    assert len({first["id"], second["id"], cross["id"]}) == 3
    assert [row["slot"] for row in pages[0]["rows"]] == [0, 1]
    # Normalized to the displayed page, top-left origin. The second note's /Rect is reversed.
    assert first["rect"] == pytest.approx([100 / 612, 1 - 524 / 792, 124 / 612, 1 - 500 / 792], abs=1e-5)
    assert second["rect"] == pytest.approx([140 / 612, 1 - 524 / 792, 164 / 612, 1 - 500 / 792], abs=1e-5)
    highlight = pages[1]["rows"][1]
    assert highlight["kind"] == "Highlight" and highlight["author"] == "Zoë"
    assert highlight["contents"] == "Résumé 同 ₹‮AB"
    assert len(highlight["quads"]) == 1 and len(highlight["quads"][0]) == 8
    assert highlight["quads"][0][:2] == pytest.approx([200 / 612, 1 - 420 / 792], abs=1e-5)
    # Hidden, rich text, action, off-page, wrong-page, attachment, blank,
    # squiggly and a mismatched highlight are never rows. A valid strike-out is
    # listed, like a highlight, since underline and strike-out comments exist.
    assert len(pages[0]["rows"]) == 2 and len(pages[1]["rows"]) == 3
    assert pages[1]["rows"][2]["kind"] == "StrikeOut" and len(pages[1]["rows"][2]["quads"]) >= 1
    assert [row["kind"] for row in pages[2]["rows"]] in (["Underline"], ["StrikeOut"]), \
        [row["kind"] for row in pages[2]["rows"]]
    omitted = pages[0]["omitted"]
    assert omitted["hidden"] == 1 and omitted["unsupported"] == 3 and omitted["invalid"] == 2
    assert omitted["empty"] == 1
    # The ordinary /IRT reply (no /RT) is not a row; it is grouped under the first note it names,
    # and the second note, equal in every visible way, has none.
    assert [(reply["contents"], reply["author"]) for reply in first["replies"]] == [("Reply not listed", "Pat")]
    assert first["replies"][0]["replyTo"] == first["id"] and "replies" not in second
    encoded = json.dumps(result)
    for secret in ("Hidden comment", "Ambiguous rich comment",
                   "Action not listed", "never-open", "Wrong physical page", "Off page",
                   "Rich content", "File action"):
        assert secret not in encoded
    # Strike-out and underline comments are listed now, each as its own kind.
    listed = {row.get("contents"): row["kind"] for page in pages.values() for row in page["rows"]}
    assert listed.get("Strike this") == "StrikeOut" and listed.get("Rotated underline") == "Underline", listed


def test_stale_revision_is_refused_before_parsing(ipad_fixture):
    with pytest.raises(CommentsSourceChanged) as stale:
        source_comments({"path": str(ipad_fixture), "expected_sha256": "0" * 64, "pages": [0]})
    assert str(stale.value).startswith("COMMENTS_SOURCE_CHANGED")
    assert str(ipad_fixture) not in str(stale.value)


@pytest.mark.parametrize("pages", [[], [-1], [True], "0", list(range(257)), [1.5]])
def test_page_requests_are_bounded(ipad_fixture, pages):
    with pytest.raises(CommentsRefusal):
        source_comments({"path": str(ipad_fixture), "expected_sha256": digest(ipad_fixture), "pages": pages})


def test_missing_page_and_missing_file_are_reported_without_paths(ipad_fixture, tmp_path):
    page = read(ipad_fixture, [0, 9])["pages"][1]
    assert page["status"] == "missing" and page["rows"] == []
    with pytest.raises(CommentsRefusal) as refused:
        source_comments({"path": str(tmp_path / "absent.pdf"), "expected_sha256": "a" * 64, "pages": [0]})
    assert "absent" not in str(refused.value)


def test_shared_annotation_objects_have_no_single_owner(ipad_fixture):
    for variant in (".shared.pdf", ".shared-compressed.pdf"):
        path = Path(str(ipad_fixture) + variant)
        pages = {page["index"]: page for page in read(path, [0, 1, 2])["pages"]}
        assert [row["slot"] for row in pages[1]["rows"]] == [0]
        assert pages[1]["rows"][0]["contents"] == "One physical note"
        assert pages[2]["rows"] == []
        assert pages[1]["omitted"]["ambiguous"] == 2 and pages[1]["omitted"]["invalid"] == 1


def test_user_unit_does_not_change_normalized_geometry(ipad_fixture):
    plain = read(ipad_fixture, [1])["pages"][0]["rows"]
    scaled = read(Path(str(ipad_fixture) + ".userunit.pdf"), [1])["pages"][0]["rows"]
    assert [row["rect"] for row in scaled] == [row["rect"] for row in plain]


def test_row_and_string_limits(ipad_fixture):
    limited = read(Path(str(ipad_fixture) + ".limits.pdf"), [0])["pages"][0]
    assert len(limited["rows"]) == 1_000 and limited["omitted"]["overLimit"] == 2
    over = read(Path(str(ipad_fixture) + ".overtext.pdf"), [0])["pages"][0]
    assert len(over["rows"]) == 2 and over["omitted"]["overLimit"] == 1
    assert all(len(row["contents"]) < 4_097 for row in limited["rows"] + over["rows"])


def _note(pdf, page, rect, text, **extra):
    fields = dict(Type=Name.Annot, Subtype=Name.Text, Rect=Array(rect), Contents=String(text),
                  P=pdf.pages[page].obj, F=4, T=String("Quinn"))
    fields.update(extra)
    return pdf.make_indirect(Dictionary(**fields))


def test_row_budget_defers_later_pages_instead_of_reading_without_bound(tmp_path):
    path = tmp_path / "busy.pdf"
    with pikepdf.new() as pdf:
        for _ in range(3):
            pdf.add_blank_page(page_size=(612, 792))
        for page in range(3):
            pdf.pages[page].obj.Annots = Array([
                _note(pdf, page, [70, 500, 94, 524], f"row {page}-{n}") for n in range(1_000)])
        pdf.save(path)
    result = read(path, [2, 0, 1])
    assert [page["index"] for page in result["pages"]] == [2, 0]
    assert result["pending"] == [1]
    assert sum(len(page["rows"]) for page in result["pages"]) == 2_000


def _highlight(pdf, page, rect, text):
    left, bottom, right, top = rect
    return pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Highlight, Rect=Array(rect), Contents=String(text),
        P=pdf.pages[page].obj, F=4,
        QuadPoints=Array([left, top, right, top, left, bottom, right, bottom])))


def test_rotation_and_offset_crop_box_follow_the_displayed_page(tmp_path):
    path = tmp_path / "geometry.pdf"
    with pikepdf.new() as pdf:
        for _ in range(3):
            pdf.add_blank_page(page_size=(612, 792))
        pdf.pages[0].obj.CropBox = Array([100, 200, 400, 500])
        pdf.pages[1].obj.CropBox = Array([50, 100, 500, 700])
        pdf.pages[1].obj.Rotate = 90
        pdf.pages[2].obj.Rotate = 270
        pdf.pages[0].obj.Annots = Array([_note(pdf, 0, [110, 210, 134, 234], "cropped")])
        pdf.pages[1].obj.Annots = Array([
            _note(pdf, 1, [210, 400, 234, 424], "rotated 90"),
            _highlight(pdf, 1, [60, 120, 160, 140], "tall")])
        pdf.pages[2].obj.Annots = Array([_note(pdf, 2, [10, 20, 34, 44], "rotated 270")])
        pdf.save(path)
    pages = {page["index"]: page for page in read(path, [0, 1, 2])["pages"]}
    # Offset CropBox: normalized to the box, not the MediaBox.
    assert pages[0]["rows"][0]["rect"] == pytest.approx(
        [10 / 300, 1 - 34 / 300, 34 / 300, 1 - 10 / 300], abs=1e-5)
    # /Rotate 90: x' = (y - cy0) / H, y' = (x - cx0) / W.
    assert pages[1]["rows"][0]["rect"] == pytest.approx(
        [300 / 600, 160 / 450, 324 / 600, 184 / 450], abs=1e-5)
    quad = pages[1]["rows"][1]["quads"][0]
    assert min(quad[0::2]) == pytest.approx(20 / 600, abs=1e-5)
    assert max(quad[0::2]) == pytest.approx(40 / 600, abs=1e-5)
    assert min(quad[1::2]) == pytest.approx(10 / 450, abs=1e-5)
    assert max(quad[1::2]) == pytest.approx(110 / 450, abs=1e-5)
    # /Rotate 270: x' = (cy1 - y) / H, y' = (cx1 - x) / W.
    assert pages[2]["rows"][0]["rect"] == pytest.approx(
        [(792 - 44) / 792, (612 - 34) / 612, (792 - 20) / 792, (612 - 10) / 612], abs=1e-5)


def test_inherited_page_boxes_and_private_workpaper_marks(tmp_path):
    path = tmp_path / "inherited.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        del pdf.pages[0].obj[Name.MediaBox]
        pdf.Root.Pages.MediaBox = Array([0, 0, 612, 792])
        pdf.Root.Pages.Rotate = 180
        pdf.pages[0].obj.Annots = Array([
            _note(pdf, 0, [10, 20, 34, 44], "inherited"),
            _note(pdf, 0, [10, 60, 34, 84], "private", WPT_Kind=String("note"), WPT_Data=String("{}"))])
        pdf.save(path)
    page = read(path, [0])["pages"][0]
    assert [row["contents"] for row in page["rows"]] == ["inherited"]
    assert page["omitted"]["private"] == 1
    assert page["rows"][0]["rect"] == pytest.approx(
        [(612 - 34) / 612, 20 / 792, (612 - 10) / 612, 44 / 792], abs=1e-5)


def test_cli_returns_only_fixed_path_free_errors(ipad_fixture):
    command = {"cmd": "source_comments", "path": str(ipad_fixture),
               "expected_sha256": "f" * 64, "pages": [0]}
    run = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"], input=json.dumps(command),
                         text=True, capture_output=True, cwd=ENGINE, timeout=60)
    reply = json.loads(run.stdout)
    assert run.returncode == 1 and reply["ok"] is False
    assert reply["error"].startswith("COMMENTS_SOURCE_CHANGED") and "trace" not in reply
    assert str(ipad_fixture) not in run.stdout


def test_oversized_author_is_omitted_like_oversized_contents(tmp_path):
    path = tmp_path / "long_author.pdf"
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(612, 792))
        long_author = "A" * (MAX_TEXT_BYTES + 1)
        note = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Text,
            Rect=Array([10, 10, 34, 34]),
            Contents=String("hello"),
            T=String(long_author),
            P=pdf.pages[0].obj, F=4))
        pdf.pages[0].obj.Annots = Array([note])
        pdf.save(path)
    result = read(path, [0])
    page = result["pages"][0]
    assert page["rows"] == []
    assert page["omitted"]["overLimit"] == 1
