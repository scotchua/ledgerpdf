"""Apple PDFKit needs a local resource dictionary to paint RGB annotation ink."""
from io import BytesIO

import pikepdf
from pikepdf import Array, Dictionary, Name

from workpaper_engine.appearance import make_mark
from workpaper_engine.geometry import page_geom


def test_saved_mark_appearances_declare_their_own_resources():
    saved = BytesIO()
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(420, 520))
        page.obj.Rotate = 90
        geom = page_geom(page.obj)
        marks = []
        for kind in ("tick", "cross", "note", "text"):
            spec = {"kind": kind, "nx": .25, "ny": .5, "by": "agent", "text": "F"}
            marks.append(make_mark(pdf, geom, spec, kind))
        page.obj.Annots = Array(marks)
        pdf.save(saved)

    with pikepdf.open(saved) as pdf:
        for annot in pdf.pages[0].Annots:
            resources = annot.AP.N.Resources
            assert isinstance(resources, Dictionary)
            if str(annot[Name("/WPT_Kind")]) == "text":
                assert Name("/F1") in resources.Font
            else:
                assert len(resources) == 0
