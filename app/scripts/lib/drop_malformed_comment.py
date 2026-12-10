"""Remove the one intentionally malformed annotation (page reference points at another page)
from the synthetic comments source, so a reopened desktop session rebuilds the same rows
the raw source lists. Usage: drop_malformed_comment.py SOURCE.pdf (rewritten in place)."""
import sys
from pathlib import Path

import pikepdf
from pikepdf import Array

path = Path(sys.argv[1])
temp = path.with_suffix(".clean.pdf")
with pikepdf.open(path) as pdf:
    removed = 0
    for index, page in enumerate(pdf.pages):
        keep = Array()
        for annot in page.get("/Annots", []):
            owner = annot.get("/P")
            if owner is not None and owner.objgen != page.obj.objgen:
                removed += 1
                continue
            keep.append(annot)
        page.Annots = keep
    assert removed == 1, f"expected one malformed annotation, found {removed}"
    pdf.save(temp)
temp.replace(path)
