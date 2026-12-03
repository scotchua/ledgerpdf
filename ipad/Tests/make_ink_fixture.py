"""Ordinary three-page PDF for native ink writer checks."""
from pathlib import Path
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))
from workpaper_engine.page_labels import write_page_labels

folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
source = folder / "ledgerpdf-ink-test.pdf"
canvas = Canvas(str(source), pagesize=(612, 792), invariant=1)
for index in range(3):
    canvas.setFont("Helvetica", 14)
    if index == 0:
        canvas.drawString(90, 600, "Repeated 8,175.00")
        canvas.drawString(90, 560, "Repeated 8,175.00")
        canvas.setFillColorRGB(0, 0, 0)
        canvas.rect(260, 602, 20, 8, fill=1, stroke=0)
    else:
        canvas.drawString(100, 600, f"Rotated source {index}")
    canvas.showPage()
canvas.save()
with pikepdf.open(source) as pdf:
    pdf.pages[1].CropBox = Array([50, 100, 500, 700])
    pdf.pages[1].Rotate = 90
    pdf.pages[2].CropBox = Array([30, 80, 530, 740])
    pdf.pages[2].Rotate = 270
    link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                      Rect=Array([80, 690, 180, 720]),
                      Dest=Array([pdf.pages[1].obj, Name.Fit]))
    pdf.pages[0].Annots = Array([pdf.make_indirect(link)])
    appearance = pdf.make_stream(b"q 0.8 0 0 rg 0 0 30 16 re f Q")
    appearance.Type = Name.XObject
    appearance.Subtype = Name.Form
    appearance.BBox = Array([0, 0, 30, 16])
    appearance.Resources = Dictionary()
    stamp = Dictionary(Type=Name.Annot, Subtype=Name.Stamp,
                       Rect=Array([350, 300, 380, 316]),
                       Contents=pikepdf.String("Existing static stamp"),
                       F=4, AP=Dictionary(N=appearance))
    pdf.pages[2].Annots = Array([pdf.make_indirect(stamp)])
    write_page_labels(pdf, ["A", "A", "旋"])
    pdf.save(str(source) + ".tmp")
Path(str(source) + ".tmp").replace(source)

with pikepdf.open(source) as pdf:
    pdf.pages[0].Rotate = 180
    pdf.save(folder / "ink-180-source.pdf")

with pikepdf.open(source) as pdf:
    pdf.Root.OutputIntents = Array([])
    pdf.save(folder / "ink-output-intent.pdf")

mirror = folder / "ink-mirror-source.pdf"
canvas = Canvas(str(mirror), pagesize=(612, 792), invariant=1)
canvas.saveState()
canvas.translate(612, 0)
canvas.scale(-1, 1)
canvas.setFont("Helvetica", 14)
canvas.drawString(90, 600, "Mirrored ordinary page")
canvas.restoreState()
canvas.showPage()
canvas.save()

print(source)
