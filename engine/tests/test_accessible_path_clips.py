"""Read the actual marked operators, including runs omitted from the tag tree."""
from pathlib import Path

import pikepdf
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.accessible_export import AccessibleExportRefusal
from workpaper_engine.binder import export_binder


FONT = "PathClipSans"
TTF = Path(__file__).resolve().parents[2] / "tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf"
TABLE = {"pageIndex": 0, "headers": ["Item", "Current"], "rows": [["Sales", "125.00"]]}


def source(tmp_path, prefix, suffix="Q", *, target="Extra", rotation=0):
    pdfmetrics.registerFont(TTFont(FONT, str(TTF)))
    src = tmp_path / "source.pdf"
    c = Canvas(str(src), pagesize=(612, 792), initialFontName=FONT, initialFontSize=11)
    c.setFont(FONT, 11)
    for x, y, text in [(72, 650, "Item"), (260, 650, "Current"), (72, 600, "Sales"),
                       (260, 600, "125.00"), (100, 350, "Extra"), (100, 250, "Restored")]:
        if text == target:
            c.addLiteral(prefix)
        c.drawString(x, y, text)
        if text == target:
            c.addLiteral(suffix)
    c.save()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.pages[0].CropBox = [35, 40, 560, 730]
        pdf.pages[0].Rotate = rotation
        pdf.save(src)
    return src


def export(src, out):
    before = src.read_bytes()
    try:
        export_binder({
            "sources": {"A": str(src)}, "pages": [{"id": "p", "source": "A", "index": 0}],
            "annotations": [], "links": [], "bookmarks": [], "flatten": True, "accessible": True,
            "accessible_meta": {"title": "Sales", "lang": "en-US", "tables": [TABLE]},
            "output": str(out),
        })
    finally:
        assert src.read_bytes() == before


def read_marks(path):
    marks = {}
    with pikepdf.open(path) as pdf:
        stack = []
        for args, op in pikepdf.parse_content_stream(pdf.pages[0]):
            if str(op) in ("BDC", "BMC"):
                stack.append(str(args[0]))
            elif str(op) == "EMC":
                stack.pop()
            elif str(op) == "Tj":
                marks[str(args[0])] = stack[-1]
        assert not stack
    return marks


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("rule", ["W", "W*"])
def test_nested_clip_intersects_and_restores(tmp_path, rotation, rule):
    # The inner rectangle alone contains Extra, but the outer one excludes it.
    src = source(tmp_path, f"q 40 180 440 120 re {rule} n q 30 50 500 650 re W n",
                 "Q Q", rotation=rotation)
    out = tmp_path / "tagged.pdf"
    export(src, out)
    marks = read_marks(out)
    assert [key for key, mark in marks.items() if mark == "/Artifact"] == ["Extra"]
    assert "Restored" in marks


@pytest.mark.parametrize("path,hidden", [
    ("20 20 1 1 re n 40 270 300 200 re W n", False),
    ("340 470 -300 -200 re W* n", False),
    ("40 270 m 340 270 l 340 470 l 40 470 l h W n", False),
    ("40 270 m 340 270 l 340 470 l 40 470 l 40 270 l W* n", False),
    ("1 0 0 1 200 0 cm 40 270 300 200 re W n 1 0 0 1 -200 0 cm", True),
    ("0 1 -1 0 500 0 cm 270 160 200 300 re W n 0 -1 1 0 0 500 cm", False),
    ("40 270 300 200 re W n 1 0 0 1 300 0 cm", True),
])
def test_rectangles_in_page_space(tmp_path, path, hidden):
    src = source(tmp_path, "q " + path)
    out = tmp_path / "tagged.pdf"
    export(src, out)
    marks = read_marks(out)
    assert (marks["Extra"] == "/Artifact") == hidden
    assert marks["Restored"] != "/Artifact"


@pytest.mark.parametrize("target", ["Current", "125.00"])
def test_hidden_table_content_refused(tmp_path, target):
    src = source(tmp_path, "q 40 50 20 20 re W n", target=target)
    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_TABLE_CONTENT_MISMATCH") as exc:
        export(src, out)
    assert "page 1" in str(exc.value) and "fully visible" in str(exc.value)
    assert target not in str(exc.value) and not out.exists()


@pytest.mark.parametrize("path", [
    "40 270 73 200 re W n",  # cuts through Extra
    "40 270 300 200 re 60 300 150 100 re W* n",  # hole
    "40 270 m 340 270 l 40 470 l h W n",  # triangle
    "40 270 m 40 450 60 270 80 420 c h W n",
    "1 0.1 0 1 0 0 cm 40 270 300 200 re W n",
    "40 270 300 200 re W",  # no path terminator
    "40 270 300 200 re W n 2 Tr",  # stroke bounds unknown
])
def test_uncertain_clip_preserves_existing_destination(tmp_path, path):
    src = source(tmp_path, "q " + path)
    out = tmp_path / "tagged.pdf"
    out.write_bytes(b"existing")
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_UNCERTAIN_TEXT_CLIP") as exc:
        export(src, out)
    assert "Page 1" in str(exc.value) and "fully visible" in str(exc.value)
    assert out.read_bytes() == b"existing"


def test_partially_cropped_run_is_not_read_as_complete(tmp_path):
    src = source(tmp_path, "q 1 0 0 1 450 0 cm")
    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_UNCERTAIN_TEXT_CLIP"):
        export(src, out)
    assert not out.exists()


def test_inner_restore_keeps_outer_clip_until_its_own_restore(tmp_path):
    src = source(tmp_path, "q 40 180 440 120 re W n q 50 190 10 10 re W* n Q")
    out = tmp_path / "tagged.pdf"
    export(src, out)
    marks = read_marks(out)
    assert marks["Extra"] == "/Artifact"
    assert marks["Restored"] != "/Artifact"


@pytest.mark.parametrize("paint", ["S", "f*", "B"])
def test_painted_clipping_path_is_still_real_content(tmp_path, paint):
    src = source(tmp_path, f"q 40 270 300 200 re W {paint}")
    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_UNSUPPORTED_CONTENT"):
        export(src, out)
    assert not out.exists()
