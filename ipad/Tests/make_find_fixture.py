"""Synthetic native-text PDF for the isolated iPad Find model check."""
import os
import sys

import pikepdf
from reportlab.pdfgen.canvas import Canvas

target = sys.argv[1]
canvas = Canvas(target, pagesize=(612, 792), invariant=1)
canvas.setFont("Helvetica", 14)
canvas.drawString(80, 700, "February receipt alpha")
canvas.setFillColorRGB(0.08, 0.05, 0.75)
canvas.drawString(80, 155, "February receipt beta")
canvas.showPage()
canvas.setFillColorRGB(0.08, 0.05, 0.75)
canvas.drawString(100, 300, "February receipt rotated ninety")
canvas.showPage()
canvas.drawString(100, 300, "February receipt rotated two-seventy")
canvas.showPage()
canvas.showPage()  # no native text; could be blank or scanned
canvas.drawString(1000, 500, " ".join(["needle"] * 600))  # wholly outside CropBox
canvas.showPage()
canvas.drawString(80, 700, "Invoice 1,100,000")
canvas.drawString(80, 650, "Tax 100.25")
canvas.drawString(80, 600, "Standalone 100")
canvas.drawString(80, 550, "Currency $100")
canvas.drawString(80, 500, "Parentheses (1,100)")
canvas.drawString(80, 450, "Sentence 100.")
canvas.drawString(80, 400, "Clause 100, then continue")
canvas.drawString(80, 350, "Minus -100")
canvas.drawString(80, 300, "Plus +100")
canvas.showPage()
text = canvas.beginText(80, 700)
text.setFont("Helvetica", 14)
text.textLine("Cross")
text.textLine("line")
canvas.drawText(text)
canvas.drawString(80, 600, "April\u00a0receipt")
canvas.showPage()
canvas.save()
with pikepdf.open(target) as pdf:
    pdf.pages[2].obj.WPT_SearchableCopy = pikepdf.Dictionary(Version=1, Backend=pikepdf.String("tesseract"))
    for index in (1, 2):
        page = pdf.pages[index]
        page.MediaBox = pikepdf.Array([50, 100, 500, 700])
        page.CropBox = pikepdf.Array([50, 100, 500, 700])
        page.Rotate = 90 if index == 1 else 270
    pdf.Root.PageLabels = pikepdf.Dictionary(Nums=pikepdf.Array([
        0, pikepdf.Dictionary(P="A"),
        1, pikepdf.Dictionary(P="A"),
        2, pikepdf.Dictionary(P="C"),
        3, pikepdf.Dictionary(P="D"),
        4, pikepdf.Dictionary(P="E"),
        5, pikepdf.Dictionary(P="F"),
        6, pikepdf.Dictionary(P="G"),
    ]))
    pdf.save(target + ".prepared")
os.replace(target + ".prepared", target)
