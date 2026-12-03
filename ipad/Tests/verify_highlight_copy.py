"""Independent raw-PDF and PDFium/Poppler checks of the native highlight copy."""
from pathlib import Path
import hashlib
import re
import subprocess
import sys

import numpy as np
import pikepdf
import pypdfium2
from PIL import Image

folder = Path(sys.argv[1])
source = folder / "highlight-source.pdf"
cases = [
    ("highlighted.pdf", 0, [(90, 596, 300, 616), (90, 556, 300, 576)]),
    ("rotated-90.pdf", 1, [(95, 594, 285, 618)]),
    ("rotated-270.pdf", 2, [(95, 594, 285, 618)]),
]


def quad(rect, rotation):
    l, b, r, t = rect
    return {
        0: [l, t, r, t, l, b, r, b],
        90: [l, b, l, t, r, b, r, t],
        180: [r, b, l, b, r, t, l, t],
        270: [r, t, r, b, l, t, l, b],
    }[rotation]


def visible_rect(rect, crop, rotation):
    l, b, r, t = rect
    x0, y0, x1, y1 = crop
    if rotation == 0:
        return l-x0, y1-t, r-x0, y1-b
    if rotation == 90:
        return b-y0, l-x0, t-y0, r-x0
    if rotation == 180:
        return x1-r, b-y0, x1-l, t-y0
    return y1-t, x1-r, y1-b, x1-l


def pdfium(path, page):
    with pypdfium2.PdfDocument(str(path)) as document:
        return np.asarray(document[page].render(scale=2, draw_annots=True)
                          .to_pil().convert("RGB"))


def poppler(path, page):
    prefix = folder / f"poppler-{path.stem}-{page}"
    subprocess.run(["pdftoppm", "-cropbox", "-f", str(page+1), "-l", str(page+1),
                    "-r", "144", "-singlefile", "-png", str(path), str(prefix)],
                   check=True, capture_output=True)
    return np.asarray(Image.open(str(prefix) + ".png").convert("RGB"))


def assert_strict_append(source_bytes, output_bytes, old_size, selected_page_number):
    def last_xref(data):
        match = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", data)
        assert match, "missing final startxref"
        offset = int(match.group(1))
        assert data[offset:offset+5] == b"xref\n"
        return offset
    source_xref = last_xref(source_bytes)
    offset = last_xref(output_bytes)
    section = output_bytes[offset:]
    assert int(re.search(rb"/Prev\s+(\d+)", section).group(1)) == source_xref
    assert int(re.search(rb"/Size\s+(\d+)", section).group(1)) == old_size + 3
    entries = {}
    for match in re.finditer(rb"(?m)^(\d+) (\d+)\n((?:\d{10} 00000 n \n)+)", section):
        first, count = int(match.group(1)), int(match.group(2))
        lines = match.group(3).splitlines()
        assert len(lines) == count
        for index, line in enumerate(lines):
            number = first + index
            assert number not in entries
            entry_offset = int(line[:10])
            assert output_bytes[entry_offset:].startswith(f"{number} 0 obj\n".encode())
            entries[number] = entry_offset
    assert set(entries) == {old_size, old_size+1, old_size+2, selected_page_number}


for name, selected, lines in cases:
    output = folder / name
    source_bytes, output_bytes = source.read_bytes(), output.read_bytes()
    assert output_bytes.startswith(source_bytes)
    with pikepdf.open(source) as before, pikepdf.open(output) as after:
        assert after.check_pdf_syntax() == [] and after.get_warnings() == []
        assert_strict_append(source_bytes, output_bytes, int(before.trailer.Size),
                             before.pages[selected].obj.objgen[0])
        assert len(before.pages) == len(after.pages) == 3
        assert before.trailer.ID[0] == after.trailer.ID[0]
        assert before.trailer.ID[1] != after.trailer.ID[1]
        assert str(before.Root.PageLabels) == str(after.Root.PageLabels)
        for page_index in range(3):
            old, new = before.pages[page_index], after.pages[page_index]
            assert list(old.MediaBox) == list(new.MediaBox)
            assert list(old.get("/CropBox", old.MediaBox)) == list(new.get("/CropBox", new.MediaBox))
            assert old.get("/Rotate", 0) == new.get("/Rotate", 0)
            for key in old.obj.keys():
                if page_index == selected and key == pikepdf.Name.Annots:
                    continue
                assert str(old.obj[key]) == str(new.obj[key]), (name, page_index, key)
            prior = list(old.obj.get("/Annots", []))
            saved = list(new.obj.get("/Annots", []))
            assert len(saved) == len(prior) + (page_index == selected)
            for old_annotation, new_annotation in zip(prior, saved):
                assert old_annotation.objgen == new_annotation.objgen
                assert str(old_annotation) == str(new_annotation)
        page = after.pages[selected]
        annotation = page.Annots[-1]
        assert annotation.Subtype == pikepdf.Name.Highlight
        assert annotation.P == page.obj
        assert str(annotation.NM).startswith("wpt-highlight-")
        assert re.fullmatch(r"D:\d{14}Z", str(annotation.M))
        assert annotation.get("/Contents") is None
        assert annotation.BM == pikepdf.Name.Multiply
        assert annotation.AP.N.Subtype == pikepdf.Name.Form
        assert annotation.AP.N.Resources.ExtGState.GS0.BM == pikepdf.Name.Multiply
        assert float(annotation.AP.N.Resources.ExtGState.GS0.ca) == .38
        appearance_bytes = annotation.AP.N.read_raw_bytes()
        assert int(annotation.AP.N.Length) == len(appearance_bytes)
        assert b"stream\n" + appearance_bytes + b"\nendstream" in output_bytes
        union = [min(line[0] for line in lines), min(line[1] for line in lines),
                 max(line[2] for line in lines), max(line[3] for line in lines)]
        assert [float(value) for value in annotation.Rect] == union
        assert [float(value) for value in annotation.AP.N.BBox] == union
        rotation = int(page.obj.get("/Rotate", 0))
        expected_quads = [value for line in lines for value in quad(line, rotation)]
        assert [float(value) for value in annotation.QuadPoints] == expected_quads
        crop = [float(value) for value in page.obj.get("/CropBox", page.MediaBox)]
        assert before.pages[0].Annots[0].Subtype == after.pages[0].Annots[0].Subtype == pikepdf.Name.Link
        assert before.pages[0].Annots[0].Dest[1] == after.pages[0].Annots[0].Dest[1] == pikepdf.Name.Fit
        assert before.pages[2].Annots[0].Subtype == after.pages[2].Annots[0].Subtype == pikepdf.Name.Stamp

    for renderer in (pdfium, poppler):
        for page_index in range(3):
            before_pixels = renderer(source, page_index)
            after_pixels = renderer(output, page_index)
            assert before_pixels.shape == after_pixels.shape
            diff = np.any(before_pixels != after_pixels, axis=2)
            if page_index != selected:
                assert not np.any(diff), (renderer.__name__, name, page_index)
                continue
            assert int(np.sum(diff)) > 200, (renderer.__name__, name)
            allowed = np.zeros(diff.shape, dtype=bool)
            for line in lines:
                left, top, right, bottom = visible_rect(line, crop, rotation)
                x0, y0 = max(0, int(left*2)-3), max(0, int(top*2)-3)
                x1, y1 = min(diff.shape[1], int(right*2)+4), min(diff.shape[0], int(bottom*2)+4)
                allowed[y0:y1, x0:x1] = True
                assert np.any(diff[y0:y1, x0:x1]), (renderer.__name__, name, line)
            assert not np.any(diff & ~allowed), (renderer.__name__, name,
                                                  int(np.sum(diff & ~allowed)))
            if page_index == 0:
                # The union includes a 20-point unpainted gap between lines.
                assert not np.any(diff[2*(792-596)+1:2*(792-576)-1, 2*90:2*300]), renderer.__name__
                black_y, black_x = 2*(792-605), 2*270
                white_y, white_x = 2*(792-605), 2*100
                assert max(after_pixels[black_y, black_x]) < 20
                assert after_pixels[white_y, white_x, 2] < before_pixels[white_y, white_x, 2]

    # PDFKit may draw its own rounded Highlight edges instead of the supplied
    # /AP. Its actual raster must still land on the same source text and leave
    # distant page ink unchanged. Rotation can extend the rounded cap 14 px.
    before_kit = np.asarray(Image.open(folder / f"pdfkit-{name}-before.tiff").convert("RGB"))
    after_kit = np.asarray(Image.open(folder / f"pdfkit-{name}-after.tiff").convert("RGB"))
    assert before_kit.shape == after_kit.shape
    kit_diff = np.any(before_kit != after_kit, axis=2)
    assert int(np.sum(kit_diff)) > 100
    kit_allowed = np.zeros(kit_diff.shape, dtype=bool)
    for line in lines:
        l, t, r, b = visible_rect(line, crop, rotation)
        pad = 20 if rotation else 3
        kit_allowed[max(0, int(t)-pad):min(kit_diff.shape[0], int(b)+pad+1),
                    max(0, int(l)-pad):min(kit_diff.shape[1], int(r)+pad+1)] = True
    assert not np.any(kit_diff & ~kit_allowed), (name, int(np.sum(kit_diff & ~kit_allowed)))
    if selected == 0:
        assert not np.any(kit_diff[196:216, 90:300])

with pikepdf.open(folder / "noted.pdf") as noted:
    assert noted.pages[0].Annots[-1].Subtype == pikepdf.Name.Text
    assert str(noted.pages[0].Annots[-1].Contents) == "Ordinary note"
assert (folder / "noted.pdf").read_bytes().startswith(source.read_bytes())
assert hashlib.sha256(source.read_bytes()).hexdigest()
if len(sys.argv) > 2:
    ui_source = Path(sys.argv[2])
    ui_output = folder / "ui-highlighted.pdf"
    assert ui_output.read_bytes().startswith(ui_source.read_bytes())
    with pikepdf.open(ui_source) as old, pikepdf.open(ui_output) as new:
        assert len(old.pages) == len(new.pages) == 10
        assert new.check_pdf_syntax() == [] and new.get_warnings() == []
        assert len(new.pages[0].Annots) == len(old.pages[0].obj.get("/Annots", [])) + 1
        assert new.pages[0].Annots[-1].Subtype == pikepdf.Name.Highlight
        assert new.pages[0].Annots[-1].get("/Contents") is None
    for renderer in (pdfium, poppler):
        before_ui, after_ui = renderer(ui_source, 0), renderer(ui_output, 0)
        assert before_ui.shape == after_ui.shape and np.any(before_ui != after_ui)
        assert not np.any(renderer(ui_source, 1) != renderer(ui_output, 1))
with pikepdf.open(folder / "overlap.pdf") as overlap:
    assert overlap.check_pdf_syntax() == []
    ap = overlap.pages[0].Annots[-1].AP.N.read_bytes()
    assert ap.count(b" re\n") == 2 and ap.count(b"\nf\n") == 1
for renderer in (pdfium, poppler):
    overlap_pixels = renderer(folder / "overlap.pdf", 0)
    # Three points are in the same source-white band: left-only, overlap and
    # right-only. One path fill keeps the overlap from darkening twice.
    assert np.array_equal(overlap_pixels[2*(792-510), 2*120],
                          overlap_pixels[2*(792-510), 2*160])
    assert np.array_equal(overlap_pixels[2*(792-510), 2*160],
                          overlap_pixels[2*(792-510), 2*210])
print("PDFHighlightCopy independent PDFium/Poppler: PASS")
