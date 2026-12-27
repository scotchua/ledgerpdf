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


def export(src, out, *, existing=False):
    before = src.read_bytes()
    try:
        export_binder({
            "sources": {"A": str(src)}, "pages": [{"id": "p", "source": "A", "index": 0}],
            "annotations": [], "links": [], "bookmarks": [], "flatten": True, "accessible": True,
            "accessible_meta": {"title": "Sales", "lang": "en-US", "tables": [] if existing else [TABLE]},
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


def change_crop(src, box):
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.pages[0].CropBox = box
        pdf.save(src)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("path", ["", "650 300 300 100 re W n", "650 300 300 100 re W* n"])
def test_oversized_crop_cannot_enlarge_media(tmp_path, rotation, path):
    src = source(tmp_path, f"q {path} 1 0 0 1 600 0 cm", rotation=rotation)
    change_crop(src, [0, 0, 1000, 792])
    out = tmp_path / "tagged.pdf"
    export(src, out)
    # Inspect the actual MCID association. A text extractor may independently
    # clip the string, leaving a misleadingly empty paragraph in its report.
    marks = read_marks(out)
    assert marks["Extra"] == "/Artifact"
    assert marks["Restored"] != "/Artifact"


@pytest.mark.parametrize("box,code", [
    ([0, 0, 1000, 792], "UNCERTAIN_TEXT_CLIP"),
    ([650, 100, 900, 700], "INVALID_PAGE_BOX"),
])
def test_partial_or_empty_media_intersection_is_refused(tmp_path, box, code):
    src = source(tmp_path, "q 1 0 0 1 502 0 cm")
    change_crop(src, box)
    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match=f"PDFUA_{code}: Page 1"):
        export(src, out)
    assert not out.exists()


@pytest.mark.parametrize("operators,code", [
    ("3 Tr", "UNVERIFIED_INVISIBLE_TEXT"),
    ("1 Tr 1 0 0 1 480 0 cm", "UNCERTAIN_TEXT_CLIP"),
    ("2 Tr 1 0 0 1 480 0 cm", "UNCERTAIN_TEXT_CLIP"),
    ("7 Tr", "UNCERTAIN_TEXT_CLIP"),
    ("8 Tr", "UNCERTAIN_TEXT_CLIP"),
])
def test_unproven_visibility_is_not_treated_as_a_cell_or_paragraph(tmp_path, operators, code):
    src = source(tmp_path, "q " + operators)
    out = tmp_path / "tagged.pdf"
    out.write_bytes(b"previous")
    with pytest.raises(AccessibleExportRefusal, match=f"PDFUA_{code}: Page 1") as exc:
        export(src, out)
    assert "Extra" not in str(exc.value)
    assert out.read_bytes() == b"previous"


def test_unused_invisible_mode_does_not_hide_later_visible_text(tmp_path):
    src = source(tmp_path, "q 3 Tr 0 Tr")
    out = tmp_path / "tagged.pdf"
    export(src, out)
    assert read_marks(out)["Extra"] == "/P"


def test_existing_tagged_overlay_keeps_its_semantic_text(tmp_path):
    # Synthetic OCR-style overlay. The visible duplicate is artifact ink and
    # only the matching non-painting run belongs to the verified structure.
    src = source(tmp_path, "q")
    tagged = tmp_path / "tagged.pdf"
    export(src, tagged)
    with pikepdf.open(tagged, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        raw = page.Contents.read_bytes()
        start = raw.rindex(b"BT", 0, raw.index(b"(Extra) Tj"))
        end = raw.index(b"ET", start) + 2
        ink = raw[start:end]
        page.Contents = pikepdf.Stream(
            pdf, b"/Artifact BMC\n" + ink + b"\nEMC\n" +
            raw[:start] + ink.replace(b"BT", b"BT 3 Tr") + raw[end:]
        )
        pdf.save(tagged)
    out = tmp_path / "reopened.pdf"
    export(tagged, out, existing=True)
    with pikepdf.open(out) as pdf:
        content = pdf.pages[0].Contents.read_bytes()
        assert content.count(b"(Extra) Tj") == 2
        assert b"3 Tr" in content
    assert read_marks(out)["Extra"] == "/P"


def test_unknown_ink_bounds_on_cropped_sheet_refuse(tmp_path):
    src = source(tmp_path, "q")
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        for _, font in pdf.pages[0].Resources.Font.items():
            if font.Subtype == pikepdf.Name.TrueType:
                del font.FontDescriptor["/FontBBox"]
        pdf.save(src)
    out = tmp_path / "tagged.pdf"
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_UNCERTAIN_TEXT_CLIP: Page 1"):
        export(src, out)
    assert not out.exists()
