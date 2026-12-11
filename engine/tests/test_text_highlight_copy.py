"""Standard text Highlight on a separate copy of one page, selected by printed words."""
from hashlib import sha256
import json

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
import pytest
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import text_highlight_copy
from workpaper_engine.cli import handle
from workpaper_engine.source_comments import source_comments
from workpaper_engine.text_highlight_copy import HighlightRefusal, text_highlight

CROP = (10.0, 20.0, 410.0, 620.0)
AUTHOR = "Jordan Q. Reviewer, CPA"
FONT, SIZE, LEFT = "Helvetica", 14, 70
LINES = [(540, "Summary of balances"), (500, "Total cash on hand"), (480, "Total payables due"),
         (460, "Subtotal and Total reviewed"), (400, "The reviewer must confirm that the"),
         (380, "closing balance agrees to the ledger")]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def width(text):
    return stringWidth(text, FONT, SIZE)


def document(path, rotation=0, annotations=True, extra=None):
    pen = Canvas(str(path), pagesize=(420, 640), invariant=1)
    pen.setFont(FONT, SIZE)
    for y, line in LINES:
        pen.drawString(LEFT, y, line)
    # Invisible text (render mode 3), as an OCR layer would leave it. The graphics-state
    # save keeps the mode from leaking into the lines drawn afterwards.
    pen.saveState()
    hidden = pen.beginText(LEFT, 300)
    hidden.setTextRenderMode(3)
    hidden.textOut("Hidden words here")
    pen.drawText(hidden)
    pen.restoreState()
    pen.setFont(FONT, SIZE)
    pen.drawString(LEFT, 260, "Covered figure here")
    # A white rectangle painted over one word: its text is still in the layer, but not on the page.
    pen.saveState()
    pen.setFillColorRGB(1, 1, 1)
    pen.rect(LEFT + width("Covered ") - 1, 255, width("figure") + 2, 20, fill=1, stroke=0)
    pen.restoreState()
    pen.saveState()
    pen.translate(380, 200)
    pen.rotate(90)
    pen.drawString(0, 0, "Sideways note")
    pen.restoreState()
    pen.showPage()
    pen.drawString(20, 400, "Unaffected second page")
    pen.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        page.obj.CropBox = list(CROP)
        page.obj.Rotate = rotation
        if annotations:
            note = pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Text, Rect=[60, 60, 80, 80],
                Contents=String("Existing note"), T=String("Pat"), F=4, P=page.obj))
            light = pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Highlight, Rect=[100, 100, 220, 120],
                QuadPoints=[100, 120, 220, 120, 100, 100, 220, 100],
                Contents=String("Existing highlight"), T=String("Zoe"), F=4, C=[1, 1, 0], P=page.obj))
            page.obj.Annots = Array([note, light])
        if extra:
            extra(pdf)
        pdf.save(path)


def turn(x, y, degrees):
    return {0: (x, y), 90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}[degrees % 360]


def to_visual(rotation, ux, uy):
    """The documented user space to displayed mapping, written out independently."""
    x0, y0, x1, y1 = CROP
    w, h = x1 - x0, y1 - y0
    return {0: ((ux - x0) / w, (y1 - uy) / h), 90: ((uy - y0) / h, (ux - x0) / w),
            180: ((x1 - ux) / w, (uy - y0) / h), 270: ((y1 - uy) / h, (x1 - ux) / w)}[rotation]


def shown_box(rotation, binder, box):
    points = [turn(*to_visual(rotation, x, y), binder)
              for x, y in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    return [min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)]


def find(source, query, **more):
    return text_highlight({"path": str(source), "page_index": 0, "query": query, **more}, "find")


def ask(source, start, end, text, **more):
    return {"path": str(source), "source_sha256": digest(source), "page_index": 0, "start_word": start,
            "end_word": end, "expected_text": text, "author": AUTHOR, **more}


def choose(source, query, which=0, **more):
    match = find(source, query)["matches"][which]
    return ask(source, match["start_word"], match["end_word"], match["text"], **more), match


def run(cmd, target):
    preview = text_highlight(cmd, "preview")
    result = text_highlight({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    return preview, result


def fresh(path):
    """The annotations added after the two earlier ones, and the page's annotation count."""
    with pikepdf.open(path) as pdf:
        annots = list(pdf.pages[0].obj.Annots)
        added = []
        for annot in annots[2:]:
            quads = [float(v) for v in annot.QuadPoints]
            added.append({
                "subtype": str(annot.Subtype), "keys": sorted(str(key) for key in annot.keys()),
                "quads": [quads[i:i + 8] for i in range(0, len(quads), 8)],
                "rect": [float(v) for v in annot.Rect], "author": str(annot.T),
                "contents": str(annot.get("/Contents", "")), "color": [float(v) for v in annot.C],
                "blend": str(annot.AP.N.Resources.ExtGState.GS0.BM)})
        return len(annots), added


def render(path, rotation=0):
    with pdfium.PdfDocument(str(path)) as document_:
        page = document_[0]
        bitmap = page.render(scale=1, rotation=rotation)
        try:
            return bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
            page.close()


def is_yellow(pixel):
    red, green, blue = pixel
    return red > 200 and green > 200 and blue < 170


def yellow(image, box):
    """Share of pixels in a normalized displayed box that carry the highlight's yellow."""
    left, top = int(box[0] * image.width) + 1, int(box[1] * image.height) + 1
    right, bottom = int(box[2] * image.width) - 1, int(box[3] * image.height) - 1
    pixels = [image.getpixel((x, y)) for x in range(left, right) for y in range(top, bottom)]
    return sum(1 for pixel in pixels if is_yellow(pixel)) / max(1, len(pixels))


def word_box(y, prefix, word):
    left = LEFT + width(prefix)
    return (left, y - 4, left + width(word), y + 12)


def rows(path):
    return source_comments({"path": str(path), "expected_sha256": digest(path), "pages": [0]})["pages"][0]["rows"]


# ------------------------------------------------------------ duplicate occurrences


def test_repeated_word_occurrences_are_distinguished_and_only_the_chosen_one_is_marked(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "marked.pdf"
    document(source)
    found = find(source, "total")
    assert found["total"] == 3 and [m["occurrence"] for m in found["matches"]] == [1, 2, 3]
    assert len({m["start_word"] for m in found["matches"]}) == 3
    assert [m["line"] for m in found["matches"]] == [2, 3, 4]
    assert [m["context_after"].split()[:2] for m in found["matches"]] == [
        ["cash", "on"], ["payables", "due"], ["reviewed", "The"]]
    assert found["matches"][2]["context_before"].endswith("Subtotal and")
    assert all(m["selectable"] and m["occurrences"] == 3 for m in found["matches"])
    paged = find(source, "total", offset=1, limit=1)
    assert [m["occurrence"] for m in paged["matches"]] == [2] and paged["truncated"] is True

    cmd, match = choose(source, "total", 1)
    preview, result = run(cmd, target)
    assert preview["occurrence"] == 2 and preview["occurrences"] == 3 and preview["line"] == 3
    assert preview["context_after"].startswith("payables due") and result["output_sha256"] == digest(target)
    total, added = fresh(target)
    assert total == 3 and len(added) == 1 and len(added[0]["quads"]) == 1
    image = render(target)
    wanted = shown_box(0, 0, word_box(480, "", "Total"))
    assert yellow(image, wanted) > 0.2
    assert yellow(image, shown_box(0, 0, word_box(500, "", "Total"))) == 0
    assert yellow(image, shown_box(0, 0, word_box(460, "Subtotal and ", "Total"))) == 0


def test_endpoints_are_specific_occurrences_on_the_same_page(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "range.pdf"
    document(source)
    matches = find(source, "total")["matches"]
    start, end = matches[1], matches[2]
    text = "Total payables due Subtotal and Total"
    cmd = ask(source, start["start_word"], end["end_word"], text)
    preview, _ = run(cmd, target)
    assert preview["text"] == text and preview["line_count"] == 2
    _, added = fresh(target)
    assert len(added[0]["quads"]) == 2
    image = render(target)
    assert yellow(image, shown_box(0, 0, word_box(480, "", "Total payables due"))) > 0.2
    assert yellow(image, shown_box(0, 0, word_box(500, "", "Total cash on hand"))) == 0
    # The same text read from the other end is a different, refused range.
    with pytest.raises(HighlightRefusal) as stale:
        text_highlight({**cmd, "end_word": matches[1]["end_word"]}, "preview")
    assert str(stale.value).startswith("HIGHLIGHT_STALE_SELECTION")


def test_client_geometry_is_ignored(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    cmd, _ = choose(source, "ledger")
    plain = text_highlight(cmd, "preview")
    forged = text_highlight({**cmd, "quads": [[0, 0, 400, 600]], "rect": [0, 0, 9, 9], "nx": 0.1, "ny": 0.1,
                             "boxes": [[0, 0, 1, 1]]}, "preview")
    assert forged["preview_id"] == plain["preview_id"] and forged["rects"] == plain["rects"]


# ------------------------------------------------------------ wrapped phrase


def test_wrapped_phrase_gets_one_quadrilateral_per_line(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "wrapped.pdf"
    document(source)
    found = find(source, "that   the CLOSING balance")
    assert found["total"] == 1 and found["matches"][0]["lines"] == 2
    cmd, match = choose(source, "that the closing balance")
    preview, _ = run(cmd, target)
    assert preview["line_count"] == 2 and len(preview["rects"]) == 2
    _, added = fresh(target)
    quads = added[0]["quads"]
    assert len(quads) == 2 and added[0]["subtype"] == "/Highlight"
    first, second = quads
    for quad in quads:
        # upper-left, upper-right, lower-left, lower-right
        assert quad[0] == quad[4] and quad[2] == quad[6] and quad[1] == quad[3] and quad[5] == quad[7]
        assert quad[1] > quad[5] and quad[2] > quad[0] and 8 < quad[1] - quad[5] < 18
    # Two separate line boxes, not one rectangle stretched over both lines and the gap between them.
    assert first[5] > second[1] and first[1] - second[5] < 40
    assert first[0] == pytest.approx(LEFT + width("The reviewer must confirm "), abs=1.5)
    assert first[2] == pytest.approx(LEFT + width("The reviewer must confirm that the"), abs=1.5)
    assert second[0] == pytest.approx(LEFT, abs=1.5)
    assert second[2] == pytest.approx(LEFT + width("closing balance"), abs=1.5)
    height = max(first[1], second[1]) - min(first[5], second[5])
    assert added[0]["rect"] == pytest.approx([min(first[0], second[0]), second[5], first[2], first[1]], abs=1e-3)
    assert height > 25
    image = render(target)
    assert yellow(image, shown_box(0, 0, (first[0], first[5], first[2], first[1]))) > 0.2
    assert yellow(image, shown_box(0, 0, (second[0], second[5], second[2], second[1]))) > 0.2
    # The pixel row between the two lines (user y 395.5) is untouched: no rectangle spans the gap.
    between = int(CROP[3] - 395.5)
    assert not any(is_yellow(image.getpixel((x, between))) for x in range(60, 260))
    listed = [row for row in rows(target) if row["kind"] == "Highlight" and row.get("author") == AUTHOR]
    assert len(listed) == 1 and len(listed[0]["quads"]) == 2


# ------------------------------------------------------------ rotation, crop offset, binder turn


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("binder", [0, 90])
def test_rotated_offset_crop_page_places_the_quads_on_the_printed_words(tmp_path, rotation, binder):
    source, target = tmp_path / "source.pdf", tmp_path / "rotated.pdf"
    document(source, rotation)
    original = source.read_bytes()
    info = text_highlight({"path": str(source), "page_index": 0, "binder_rotate": binder, "include_images": True}, "info")
    assert info["rotation"] == rotation and info["crop_box"] == list(CROP) and info["before_png"]
    assert info["display_size"] == ([600.0, 400.0] if (rotation + binder) % 180 else [400.0, 600.0])
    chosen = next(w for w in info["words"] if w["t"] == "closing")
    expected = shown_box(rotation, binder, word_box(380, "", "closing"))
    assert chosen["box"] == pytest.approx(expected, abs=0.02)

    cmd, _ = choose(source, "closing balance", binder_rotate=binder, include_images=True)
    preview = text_highlight(cmd, "preview")
    assert preview["after_png"] != preview["before_png"] and not target.exists()
    result = text_highlight({**cmd, "preview_id": preview["preview_id"], "output_path": str(target),
                             "include_images": False}, "apply")
    assert "after_png" not in result and source.read_bytes() == original

    _, added = fresh(target)
    quad = added[0]["quads"][0]
    assert quad[0] == pytest.approx(LEFT, abs=1.5) and quad[2] == pytest.approx(LEFT + width("closing balance"), abs=1.5)
    assert quad[5] < 380 < quad[1]
    box = (quad[0], quad[5], quad[2], quad[1])
    assert preview["rects"][0] == pytest.approx(shown_box(rotation, binder, box), abs=2e-3)
    image = render(target, binder)
    assert yellow(image, shown_box(rotation, binder, box)) > 0.2
    assert yellow(image, shown_box(rotation, binder, word_box(400, "", "The reviewer must"))) == 0
    with pikepdf.open(target) as saved:
        assert int(saved.pages[0].Rotate) == rotation and [float(v) for v in saved.pages[0].CropBox] == list(CROP)
    new = next(row for row in rows(target) if row["kind"] == "Highlight" and row.get("author") == AUTHOR)
    visual = [turn(*to_visual(rotation, x, y), 0) for x, y in
              ((box[0], box[3]), (box[2], box[3]), (box[0], box[1]), (box[2], box[1]))]
    assert new["quads"][0] == pytest.approx([v for point in visual for v in point], abs=3e-4)


PHRASE = "confirm that the closing balance"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("binder", [0, 90, 180, 270])
def test_wrapped_phrase_is_exactly_five_words_on_two_lines_on_every_turned_page(tmp_path, rotation, binder):
    source, target = tmp_path / "source.pdf", tmp_path / "turned.pdf"
    document(source, rotation)
    info = text_highlight({"path": str(source), "page_index": 0, "binder_rotate": binder}, "info")
    texts = [entry["t"] for entry in info["words"]]
    at = texts.index("confirm")
    assert texts[at:at + 5] == PHRASE.split()
    assert texts.index("Summary") < texts.index("Total") < at < texts.index("ledger")
    found = find(source, PHRASE, binder_rotate=binder)
    assert found["total"] == 1
    match = found["matches"][0]
    assert (match["start_word"], match["end_word"], match["text"], match["lines"]) == (at, at + 4, PHRASE, 2)
    # Repeated words stay distinct and in printed order on the same page.
    totals = find(source, "total", binder_rotate=binder)
    assert [m["line"] for m in totals["matches"]] == [2, 3, 4]
    assert [m["start_word"] for m in totals["matches"]] == sorted(m["start_word"] for m in totals["matches"])

    cmd = ask(source, at, at + 4, PHRASE, binder_rotate=binder)
    preview, _ = run(cmd, target)
    assert preview["text"] == PHRASE and preview["line_count"] == 2
    _, added = fresh(target)
    first, second = added[0]["quads"]
    assert first[0] == pytest.approx(LEFT + width("The reviewer must "), abs=1.5)
    assert first[2] == pytest.approx(LEFT + width("The reviewer must confirm that the"), abs=1.5)
    assert second[0] == pytest.approx(LEFT, abs=1.5)
    assert second[2] == pytest.approx(LEFT + width("closing balance"), abs=1.5)
    assert first[5] > second[1]
    for rect, quad in zip(preview["rects"], (first, second)):
        assert rect == pytest.approx(shown_box(rotation, binder, (quad[0], quad[5], quad[2], quad[1])), abs=2e-3)
    # Dropping the last word, or one extra word, is a stale range, not a looser match.
    for bad in ({"end_word": at + 3}, {"end_word": at + 5}):
        with pytest.raises(HighlightRefusal) as stale:
            text_highlight({**cmd, **bad}, "preview")
        assert str(stale.value).startswith("HIGHLIGHT_STALE_SELECTION")


# ------------------------------------------------------------ prior annotations, source, standard form


def test_standard_highlight_keeps_prior_annotations_and_the_source(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "marked.pdf"
    document(source)
    original = source.read_bytes()
    cmd, _ = choose(source, "ledger", color="green", contents="Agrees to the ledger.")
    _, result = run(cmd, target)
    assert source.read_bytes() == original and result["output_sha256"] == digest(target)
    total, added = fresh(target)
    assert total == 3 and len(added) == 1
    item = added[0]
    assert item["subtype"] == "/Highlight" and item["author"] == AUTHOR and item["contents"] == "Agrees to the ledger."
    assert not [key for key in item["keys"] if key.startswith("/WPT")]
    assert {"/AP", "/QuadPoints", "/Rect", "/C", "/T", "/P", "/F", "/NM"} <= set(item["keys"])
    assert item["blend"] == "/Multiply" and item["color"] == pytest.approx([0.55, 0.9, 0.45])
    with pikepdf.open(source) as before, pikepdf.open(target) as after:
        assert len(after.pages) == 2
        for index in (0, 1):
            assert after.pages[index].Contents.read_bytes() == before.pages[index].Contents.read_bytes()
        for old, kept in zip(before.pages[0].Annots, list(after.pages[0].Annots)[:2]):
            assert str(old.Contents) == str(kept.Contents) and [float(v) for v in old.Rect] == [float(v) for v in kept.Rect]
        assert "/Annots" not in after.pages[1].obj
    listed = rows(target)
    assert sorted((row["kind"], row.get("author"), row.get("contents")) for row in listed) == sorted([
        ("Text", "Pat", "Existing note"), ("Highlight", "Zoe", "Existing highlight"),
        ("Highlight", AUTHOR, "Agrees to the ledger.")])


def _pinkish(pixel):
    red, green, blue = pixel
    return red - green > 25 and red > 90 and blue > green and red < 230


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("style,subtype,kind", [("underline", "/Underline", "Underline"),
                                                 ("strikeout", "/StrikeOut", "StrikeOut")])
def test_underline_and_strikeout_mark_the_words_on_every_rotation(tmp_path, rotation, style, subtype, kind):
    source, target = tmp_path / "source.pdf", tmp_path / "marked.pdf"
    document(source, rotation)
    cmd, _ = choose(source, "closing balance", color="pink", style=style)
    preview, result = run(cmd, target)
    assert preview["style"] == style and result["style"] == style
    _, added = fresh(target)
    assert len(added) == 1 and added[0]["subtype"] == subtype
    quad = added[0]["quads"][0]
    x0, y0, x1, y1 = quad[0], quad[5], quad[2], quad[1]
    # The appearance is one thin bar along the user-space baseline side, or through the middle.
    with pikepdf.open(target) as saved:
        ops = saved.pages[0].Annots[2].AP.N.read_bytes().decode("ascii").split()
    numbers = [float(v) for v in ops[ops.index("m") - 2:ops.index("m")]] + \
        [float(v) for v in ops[ops.index("m") + 4:ops.index("m") + 6]]
    bar_y0, bar_y1 = numbers[1], numbers[3]
    thickness = bar_y1 - bar_y0
    assert 0.5 <= thickness <= 0.1 * (y1 - y0) + 0.01
    if style == "underline":
        assert bar_y0 == pytest.approx(y0, abs=1e-3)
    else:
        assert (bar_y0 + bar_y1) / 2 == pytest.approx((y0 + y1) / 2, abs=1e-3)
    # It is drawn where the words are, and the reader lists it as the chosen kind.
    image = render(target, 0)
    box = shown_box(rotation, 0, (x0, y0, x1, y1))
    left, top = int(box[0] * image.width), int(box[1] * image.height)
    right, bottom = int(box[2] * image.width) + 1, int(box[3] * image.height) + 1
    assert any(_pinkish(image.getpixel((x, y))) for x in range(left, right) for y in range(top, bottom))
    listed = [row for row in rows(target) if row["kind"] == kind and row.get("author") == AUTHOR]
    assert len(listed) == 1 and len(listed[0]["quads"]) == 1


def test_plain_highlight_token_is_unchanged_by_the_style_option(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    cmd, _ = choose(source, "ledger")
    assert text_highlight(cmd, "preview")["preview_id"] == \
        text_highlight({**cmd, "style": "highlight"}, "preview")["preview_id"]
    assert text_highlight({**cmd, "style": "underline"}, "preview")["preview_id"] != \
        text_highlight(cmd, "preview")["preview_id"]
    with pytest.raises(HighlightRefusal):
        text_highlight({**cmd, "style": "squiggly"}, "preview")


def test_page_without_annotations_gains_exactly_one(tmp_path):
    source, target = tmp_path / "plain.pdf", tmp_path / "marked.pdf"
    document(source, annotations=False)
    cmd, _ = choose(source, "Summary")
    run(cmd, target)
    with pikepdf.open(source) as before, pikepdf.open(target) as after:
        assert "/Annots" not in before.pages[0].obj and len(after.pages[0].Annots) == 1
        assert "/Contents" not in after.pages[0].Annots[0]


def test_agent_author_is_qualified(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "agent.pdf"
    document(source)
    cmd, _ = choose(source, "ledger", by="agent", author="Review Agent")
    preview, _ = run(cmd, target)
    assert preview["author"] == "Review Agent (AI)" and preview["attribution"] == "agent"
    assert fresh(target)[1][0]["author"] == "Review Agent (AI)"


# ------------------------------------------------------------ unsupported placements


@pytest.mark.parametrize(("query", "reason"), [
    ("Hidden words here", "hidden or invisible"), ("figure", "no visible ink"), ("Sideways note", "rotated or vertical")])
def test_hidden_covered_or_rotated_text_is_not_selectable(tmp_path, query, reason):
    source = tmp_path / "source.pdf"
    document(source)
    found = find(source, query)
    assert found["total"] == 1 and found["matches"][0]["selectable"] is False
    assert reason in found["matches"][0]["reason"]
    match = found["matches"][0]
    with pytest.raises(HighlightRefusal) as refused:
        text_highlight(ask(source, match["start_word"], match["end_word"], match["text"]), "preview")
    assert str(refused.value).startswith("HIGHLIGHT_UNSUPPORTED_PLACEMENT") and str(source) not in str(refused.value)


@pytest.mark.parametrize("change", [
    {"start_word": -1}, {"start_word": 10_000, "end_word": 10_001}, {"end_word": 0, "start_word": 3},
    {"start_word": True}, {"end_word": "4"}, {"start_word": None}, {"page_index": 2}, {"page_index": True},
    {"binder_rotate": 45}, {"color": "red"}, {"end_word": 999}])
def test_invalid_selection_is_refused(tmp_path, change):
    source = tmp_path / "source.pdf"
    document(source)
    with pytest.raises(HighlightRefusal) as refused:
        text_highlight({**ask(source, 3, 3, "Total"), **change}, "preview")
    assert str(refused.value).startswith("HIGHLIGHT_INVALID_SELECTION") and str(source) not in str(refused.value)


@pytest.mark.parametrize("change", [{"author": ""}, {"author": "bad\u0007name"}, {"contents": "x" * 2001},
                                    {"contents": "bad\u0007"}, {"by": "robot"}])
def test_invalid_text_is_refused(tmp_path, change):
    source = tmp_path / "source.pdf"
    document(source)
    with pytest.raises(HighlightRefusal) as refused:
        text_highlight({**ask(source, 3, 3, "Total"), **change}, "preview")
    assert str(refused.value).startswith("HIGHLIGHT_INVALID_TEXT")


def test_unsafe_documents_and_bad_queries_are_refused(tmp_path):
    source, unsafe = tmp_path / "source.pdf", tmp_path / "unsafe.pdf"
    document(source)
    with pikepdf.open(source) as pdf:
        pdf.Root.OpenAction = Dictionary(S=Name.JavaScript, JS=String("app.alert(1)"))
        pdf.save(unsafe)
    with pytest.raises(HighlightRefusal) as refused:
        find(unsafe, "Total")
    assert str(refused.value).startswith("HIGHLIGHT_UNSUPPORTED_PDF")
    for query in ("", "   ", "x" * 201, " ".join(["a"] * 33), None, 7):
        with pytest.raises(HighlightRefusal) as bad:
            find(source, query)
        assert str(bad.value).startswith("HIGHLIGHT_INVALID_SELECTION")
    assert find(source, "absent phrase")["total"] == 0
    for more in ({"offset": -1}, {"limit": 0}, {"limit": 26}, {"limit": True}):
        with pytest.raises(HighlightRefusal):
            find(source, "Total", **more)


# ------------------------------------------------------------ stale, cancel, collision


def test_stale_preview_or_source_is_refused_and_nothing_is_published(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "marked.pdf"
    document(source)
    cmd, match = choose(source, "total", 0)
    preview = text_highlight(cmd, "preview")
    apply = {**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}
    other = find(source, "total")["matches"][1]
    for change in ({"start_word": other["start_word"], "end_word": other["end_word"]}, {"color": "blue"},
                   {"author": "Someone Else"}, {"contents": "added later"}, {"binder_rotate": 90},
                   {"preview_id": "0" * 64}, {"preview_id": None}):
        with pytest.raises(HighlightRefusal) as refused:
            text_highlight({**apply, **change}, "apply")
        assert str(refused.value).startswith("HIGHLIGHT_SOURCE_CHANGED"), change
    with pytest.raises(HighlightRefusal) as hash_mismatch:
        text_highlight({**apply, "source_sha256": "0" * 64}, "apply")
    assert str(hash_mismatch.value).startswith("HIGHLIGHT_SOURCE_CHANGED")
    with pytest.raises(HighlightRefusal) as missing_hash:
        text_highlight({k: v for k, v in apply.items() if k != "source_sha256"}, "preview")
    assert str(missing_hash.value).startswith("HIGHLIGHT_SOURCE_CHANGED")
    with source.open("ab") as stream:
        stream.write(b"\n% changed after the preview\n")
    with pytest.raises(HighlightRefusal) as changed:
        text_highlight(apply, "apply")
    assert str(changed.value).startswith("HIGHLIGHT_SOURCE_CHANGED")
    assert not target.exists() and sorted(p.name for p in tmp_path.iterdir()) == ["source.pdf"]


def test_nothing_is_written_until_apply_so_cancelling_leaves_everything_as_it_was(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    before = (source.read_bytes(), sorted(p.name for p in tmp_path.iterdir()))
    cmd, _ = choose(source, "ledger", include_images=True)
    info = text_highlight({"path": str(source), "page_index": 0, "include_images": True}, "info")
    preview = text_highlight(cmd, "preview")
    assert info["word_count"] > 20 and preview["after_png"]
    assert (source.read_bytes(), sorted(p.name for p in tmp_path.iterdir())) == before


def test_occupied_destination_is_refused_and_left_untouched(tmp_path):
    source, occupied = tmp_path / "source.pdf", tmp_path / "occupied.pdf"
    document(source)
    occupied.write_bytes(b"existing file")
    cmd, _ = choose(source, "ledger")
    preview = text_highlight(cmd, "preview")
    with pytest.raises(HighlightRefusal) as refused:
        text_highlight({**cmd, "preview_id": preview["preview_id"], "output_path": str(occupied)}, "apply")
    assert str(refused.value).startswith("HIGHLIGHT_OUTPUT_EXISTS")
    assert occupied.read_bytes() == b"existing file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["occupied.pdf", "source.pdf"]
    with pytest.raises(HighlightRefusal) as same:
        text_highlight({**cmd, "preview_id": preview["preview_id"], "output_path": str(source)}, "apply")
    assert str(same.value).startswith("HIGHLIGHT_OUTPUT_EXISTS")


def test_failed_verification_or_write_publishes_nothing(tmp_path, monkeypatch):
    source, target = tmp_path / "source.pdf", tmp_path / "marked.pdf"
    document(source)
    original = source.read_bytes()
    cmd, _ = choose(source, "ledger")
    preview = text_highlight(cmd, "preview")
    apply = {**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}

    def unverified(*_args, **_kwargs):
        raise HighlightRefusal("VERIFY_FAILED", "forced")
    monkeypatch.setattr(text_highlight_copy, "_verify", unverified)
    with pytest.raises(HighlightRefusal) as refused:
        text_highlight(apply, "apply")
    assert str(refused.value).startswith("HIGHLIGHT_VERIFY_FAILED")
    monkeypatch.undo()

    def unwritable(*_args, **_kwargs):
        raise OSError("disk full at /private/path")
    monkeypatch.setattr(text_highlight_copy, "publish_new_pdf", unwritable)
    with pytest.raises(HighlightRefusal) as failed:
        text_highlight(apply, "apply")
    assert str(failed.value).startswith("HIGHLIGHT_WRITE_FAILED") and "/private/path" not in str(failed.value)
    assert not target.exists() and source.read_bytes() == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source.pdf"]


# ------------------------------------------------------------ sidecar interface


def test_sidecar_commands_return_the_same_results(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "marked.pdf"
    document(source)
    reply = handle({"cmd": "text_highlight_find", "path": str(source), "page_index": 0, "query": "ledger"})
    assert reply["ok"] and reply["result"]["total"] == 1
    match = reply["result"]["matches"][0]
    cmd = ask(source, match["start_word"], match["end_word"], match["text"])
    preview = handle({"cmd": "text_highlight_preview", **cmd})["result"]
    applied = handle({"cmd": "text_highlight_apply", **cmd, "preview_id": preview["preview_id"],
                      "output_path": str(target)})["result"]
    assert applied["output_sha256"] == digest(target) and applied["text"] == "ledger"
    info = handle({"cmd": "text_highlight_info", "path": str(source), "page_index": 0})["result"]
    assert json.dumps(info) and info["source_sha256"] == digest(source) and "before_png" not in info
