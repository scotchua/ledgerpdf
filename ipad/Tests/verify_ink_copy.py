"""Independent strict structure and PDFium/Poppler raster checks for iPad ink."""
from pathlib import Path
import re
import subprocess
import sys

import numpy as np
import pikepdf
import pypdfium2
from PIL import Image

folder = Path(sys.argv[1])
source = folder / "ledgerpdf-ink-test.pdf"
cases = [
    ("inked-0.pdf", 0, [
        [(100, 450), (137, 470), (185, 445), (210, 480)],
        [(310, 420), (335, 440), (375, 425)]]),
    ("inked-90.pdf", 1, [[(110, 470), (155, 490), (195, 455)]]),
    ("inked-270.pdf", 2, [[(120, 470), (180, 505), (225, 465)]]),
]


def visible(point, crop, rotation):
    x, y = point
    l, b, r, t = crop
    return {0: (x-l, t-y), 90: (y-b, x-l),
            180: (r-x, y-b), 270: (t-y, r-x)}[rotation]


def pdfium(path, index):
    with pypdfium2.PdfDocument(str(path)) as pdf:
        return np.asarray(pdf[index].render(scale=2, draw_annots=True)
                          .to_pil().convert("RGB"))


def poppler(path, index):
    prefix = folder / f"poppler-{path.stem}-{index}"
    subprocess.run(["pdftoppm", "-cropbox", "-f", str(index+1),
                    "-l", str(index+1), "-r", "144", "-singlefile",
                    "-png", str(path), str(prefix)], check=True, capture_output=True)
    return np.asarray(Image.open(str(prefix) + ".png").convert("RGB"))


def strict_xref(original, output, old_size, page_number):
    def offset(data):
        found = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", data)
        assert found
        return int(found.group(1))
    old_xref, new_xref = offset(original), offset(output)
    assert output[new_xref:new_xref+5] == b"xref\n"
    section = output[new_xref:]
    assert int(re.search(rb"/Prev\s+(\d+)", section).group(1)) == old_xref
    assert int(re.search(rb"/Size\s+(\d+)", section).group(1)) == old_size + 3
    entries = {}
    for found in re.finditer(rb"(?m)^(\d+) (\d+)\n((?:\d{10} 00000 n \n)+)", section):
        first, count = int(found.group(1)), int(found.group(2))
        lines = found.group(3).splitlines()
        assert len(lines) == count
        for index, line in enumerate(lines):
            number = first + index
            assert number not in entries
            entry = int(line[:10])
            assert output[entry:].startswith(f"{number} 0 obj\n".encode())
            entries[number] = entry
    assert set(entries) == {old_size, old_size+1, old_size+2, page_number}


for filename, selected, strokes in cases:
    output = folder / filename
    old_bytes, new_bytes = source.read_bytes(), output.read_bytes()
    assert new_bytes.startswith(old_bytes)
    with pikepdf.open(source) as before, pikepdf.open(output) as after:
        assert after.check_pdf_syntax() == [] and after.get_warnings() == []
        assert len(before.pages) == len(after.pages) == 3
        strict_xref(old_bytes, new_bytes, int(before.trailer.Size),
                    before.pages[selected].obj.objgen[0])
        assert before.trailer.ID[0] == after.trailer.ID[0]
        assert before.trailer.ID[1] != after.trailer.ID[1]
        assert str(before.Root.PageLabels) == str(after.Root.PageLabels)
        for index, (old, new) in enumerate(zip(before.pages, after.pages)):
            for key in old.obj.keys():
                if index == selected and key == pikepdf.Name.Annots:
                    continue
                assert str(old.obj[key]) == str(new.obj[key]), (filename, index, key)
            prior = list(old.obj.get("/Annots", []))
            current = list(new.obj.get("/Annots", []))
            assert len(current) == len(prior) + (index == selected)
            for a, b in zip(prior, current):
                assert a.objgen == b.objgen and str(a) == str(b)
        annotation = after.pages[selected].Annots[-1]
        assert annotation.Subtype == pikepdf.Name.Ink
        assert annotation.P == after.pages[selected].obj
        assert str(annotation.NM).startswith("wpt-ink-")
        assert re.fullmatch(r"D:\d{14}Z", str(annotation.M))
        assert annotation.get("/Contents") is None
        assert int(annotation.F) == 4
        assert [float(x) for x in annotation.C] == [.12, .35, .95]
        assert float(annotation.BS.W) == 2
        assert [[float(n) for n in line] for line in annotation.InkList] == [
            [v for point in stroke for v in point] for stroke in strokes]
        xs = [point[0] for stroke in strokes for point in stroke]
        ys = [point[1] for stroke in strokes for point in stroke]
        rect = [min(xs)-1, min(ys)-1, max(xs)+1, max(ys)+1]
        assert [float(n) for n in annotation.Rect] == rect
        assert [float(n) for n in annotation.AP.N.BBox] == rect
        assert annotation.AP.N.Subtype == pikepdf.Name.Form
        ap = annotation.AP.N.read_raw_bytes()
        assert int(annotation.AP.N.Length) == len(ap)
        assert b"stream\n" + ap + b"\nendstream" in new_bytes
        assert ap.count(b" m\n") == len(strokes)
        assert ap.count(b" l\n") == sum(len(s)-1 for s in strokes)
        assert ap.count(b"\nS\n") == len(strokes)
        assert b"2 w\n1 J\n1 j\n" in ap
        crop = [float(v) for v in after.pages[selected].obj.get(
            "/CropBox", after.pages[selected].MediaBox)]
        rotation = int(after.pages[selected].obj.get("/Rotate", 0))

    for raster in (pdfium, poppler):
        for index in range(3):
            before_image = raster(source, index)
            after_image = raster(output, index)
            assert before_image.shape == after_image.shape
            diff = np.any(before_image != after_image, axis=2)
            if index != selected:
                assert not diff.any(), (raster.__name__, filename, index)
                continue
            assert diff.sum() > 100, (raster.__name__, filename)
            xs, ys = zip(*(visible(point, crop, rotation)
                           for stroke in strokes for point in stroke))
            allowed = np.zeros(diff.shape, dtype=bool)
            x0, x1 = max(0, int(min(xs)*2)-7), min(diff.shape[1], int(max(xs)*2)+8)
            y0, y1 = max(0, int(min(ys)*2)-7), min(diff.shape[0], int(max(ys)*2)+8)
            allowed[y0:y1, x0:x1] = True
            assert not np.any(diff & ~allowed), (raster.__name__, filename,
                                                  int((diff & ~allowed).sum()))

    before_kit = np.asarray(Image.open(folder / f"pdfkit-{filename}-before.tiff").convert("RGB"))
    after_kit = np.asarray(Image.open(folder / f"pdfkit-{filename}-after.tiff").convert("RGB"))
    assert before_kit.shape == after_kit.shape
    kit_diff = np.any(before_kit != after_kit, axis=2)
    assert kit_diff.sum() > 20, filename

for source_name, output_name, rotation in [
    ("ink-180-source.pdf", "inked-180.pdf", 180),
    ("ink-mirror-source.pdf", "inked-mirror.pdf", 0),
]:
    original, output = folder / source_name, folder / output_name
    assert output.read_bytes().startswith(original.read_bytes())
    with pikepdf.open(original) as before, pikepdf.open(output) as after:
        assert after.check_pdf_syntax() == [] and after.get_warnings() == []
        assert len(after.pages[0].Annots) == len(before.pages[0].obj.get("/Annots", [])) + 1
        assert after.pages[0].Annots[-1].Subtype == pikepdf.Name.Ink
        assert int(after.pages[0].obj.get("/Rotate", 0)) == rotation
        crop = [float(v) for v in after.pages[0].obj.get(
            "/CropBox", after.pages[0].MediaBox)]
    for raster in (pdfium, poppler):
        a, b = raster(original, 0), raster(output, 0)
        assert a.shape == b.shape
        diff = np.any(a != b, axis=2)
        assert diff.sum() > 100
        points = [(100, 450), (137, 470), (185, 445), (210, 480)]
        xs, ys = zip(*(visible(p, crop, rotation) for p in points))
        allowed = np.zeros(diff.shape, dtype=bool)
        allowed[max(0, int(min(ys)*2)-7):min(diff.shape[0], int(max(ys)*2)+8),
                max(0, int(min(xs)*2)-7):min(diff.shape[1], int(max(xs)*2)+8)] = True
        assert not np.any(diff & ~allowed), (raster.__name__, output_name)
    a = np.asarray(Image.open(folder / f"pdfkit-{output_name}-before.tiff").convert("RGB"))
    b = np.asarray(Image.open(folder / f"pdfkit-{output_name}-after.tiff").convert("RGB"))
    assert a.shape == b.shape and np.any(a != b)

print("PDFInkCopy independent PDFium/Poppler/PDFKit: PASS")
