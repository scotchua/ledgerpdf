"""Independent saved-structure and renderer checks for the in-memory note copy."""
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
source = folder / "ordinary.pdf"
output = folder / "noted.pdf"
rotated = folder / "rotated-noted.pdf"
assert output.read_bytes().startswith(source.read_bytes())

with pikepdf.open(source) as before, pikepdf.open(output) as after:
    assert len(before.pages) == len(after.pages) == 3
    assert all(child.Type == pikepdf.Name.Page for child in before.Root.Pages.Kids)
    assert before.trailer.ID[0] == after.trailer.ID[0]
    assert before.trailer.ID[1] != after.trailer.ID[1]
    assert [str(x) for x in before.Root.PageLabels.Nums] == [str(x) for x in after.Root.PageLabels.Nums]
    for i in range(3):
        old, new = before.pages[i], after.pages[i]
        assert list(old.MediaBox) == list(new.MediaBox)
        assert list(old.get(pikepdf.Name.CropBox, old.MediaBox)) == list(
            new.get(pikepdf.Name.CropBox, new.MediaBox))
        assert old.get(pikepdf.Name.Rotate, 0) == new.get(pikepdf.Name.Rotate, 0)
        for key in old.obj.keys():
            if i == 0 and key == pikepdf.Name.Annots:
                continue
            assert str(old.obj[key]) == str(new.obj[key]), (i, key)
        if i != 0:
            assert old.obj.objgen == new.obj.objgen
    old_annots, new_annots = before.pages[0].Annots, after.pages[0].Annots
    assert len(new_annots) == len(old_annots) + 1
    for old, new in zip(old_annots, new_annots):
        assert old.objgen == new.objgen
        assert str(old) == str(new)
    note = new_annots[-1]
    assert note.Subtype == pikepdf.Name.Text
    assert str(note.Contents) == "café 📝\nSecond line"
    assert str(note.NM).startswith("wpt-note-")
    assert note.P == after.pages[0].obj
    assert re.fullmatch(r"D:\d{14}Z", str(note.M))
    assert pikepdf.Name.T not in note
    assert note.AP.N.Subtype == pikepdf.Name.Form
    assert before.pages[0].Annots[0].A.S == after.pages[0].Annots[0].A.S == pikepdf.Name.GoTo
    assert before.pages[0].Annots[1].A.S == after.pages[0].Annots[1].A.S == pikepdf.Name.URI

with pikepdf.open(folder / "safe-outline.pdf") as before, \
        pikepdf.open(folder / "outlined-noted.pdf") as after:
    assert str(before.Root.Outlines.First.Title) == str(after.Root.Outlines.First.Title) == "Section one"
    assert before.Root.Outlines.First.Dest[1] == after.Root.Outlines.First.Dest[1] == pikepdf.Name.Fit
    assert len(after.pages[0].Annots) == len(before.pages[0].Annots) + 1

with pikepdf.open(folder / "no-id.pdf") as before, \
        pikepdf.open(folder / "no-id-noted.pdf") as after:
    assert before.trailer.get("/ID") is None
    assert len(after.trailer.ID) == 2
    assert bytes(after.trailer.ID[0]) == hashlib.sha256((folder / "no-id.pdf").read_bytes()).digest()[:16]
    assert after.trailer.ID[0] != after.trailer.ID[1]

with pikepdf.open(folder / "matching-note.pdf") as before, \
        pikepdf.open(folder / "matching-noted.pdf") as after:
    assert len(after.pages[0].Annots) == len(before.pages[0].Annots) + 1
    identical = [a for a in after.pages[0].Annots
                 if str(a.get("/Contents", "")) == "café 📝\nSecond line"
                 and list(a.Rect) == [188, 388, 212, 412]]
    assert len(identical) == 2
    assert str(identical[-1].NM) != str(identical[0].NM)


def pdfium(path, page):
    doc = pypdfium2.PdfDocument(str(path))
    return np.asarray(doc[page].render(scale=2).to_pil().convert("RGB"))


def poppler(path, page):
    prefix = folder / f"poppler-{path.stem}-{page}"
    subprocess.run(["pdftoppm", "-f", str(page + 1), "-l", str(page + 1),
                    "-r", "144", "-singlefile", "-png", str(path), str(prefix)],
                   check=True, capture_output=True)
    return np.asarray(Image.open(str(prefix) + ".png").convert("RGB"))


for renderer in (pdfium, poppler):
    for page in range(3):
        original_pixels, saved_pixels = renderer(source, page), renderer(output, page)
        assert original_pixels.shape == saved_pixels.shape
        diff = np.any(original_pixels != saved_pixels, axis=2)
        if page == 0:
            # Note rectangle is [188,388,212,412] in a 612x792 source page.
            permitted = np.zeros(diff.shape, dtype=bool)
            permitted[2 * (792 - 412 - 4):2 * (792 - 388 + 4),
                      2 * (188 - 4):2 * (212 + 4)] = True
            assert not np.any(diff & ~permitted), (renderer.__name__, int(np.sum(diff & ~permitted)))
            assert np.any(diff), renderer.__name__
        else:
            assert not np.any(diff), (renderer.__name__, page)
    assert not np.any(renderer(source, 0) != renderer(rotated, 0))
    assert not np.any(renderer(source, 2) != renderer(rotated, 2))
    old_rotated, new_rotated = renderer(source, 1), renderer(rotated, 1)
    assert old_rotated.shape == new_rotated.shape
    changed_y, changed_x = np.where(np.any(old_rotated != new_rotated, axis=2))
    assert len(changed_x) > 0
    assert changed_x.max() - changed_x.min() <= 49
    assert changed_y.max() - changed_y.min() <= 49

for path in (source, output, rotated):
    result = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                            check=True, capture_output=True, text=True)
    assert all(s in result.stdout for s in ("Source page one", "Source page two", "Source page three"))

print("PDFNoteCopy independent PDFium/Poppler: PASS")
