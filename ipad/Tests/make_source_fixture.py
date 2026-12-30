"""Deterministic, synthetic source-link acceptance PDF and changed revisions."""
from io import BytesIO
from pathlib import Path
import sys

import pikepdf
from reportlab.pdfgen.canvas import Canvas


def make(directory: Path):
    stream = BytesIO()
    canvas = Canvas(stream, pagesize=(612, 792), invariant=1)
    for i in range(4):
        canvas.setFont("Helvetica", 14)
        canvas.drawString(160, 664, f"Statement {i + 1}")
        for j, line in enumerate(("Sales 600.00", "Cash 400.00", "Reported 750.00",
                                  "Comparative 750.00", "Refund -12.34", "Rounded 1.005",
                                  "Credit (125.50)", "Tax 8.00%", "Balance 1000.00")):
            canvas.drawString(160, 620 - 52*j, line)
        canvas.showPage()
    canvas.save()
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("Evidence", "Insert", "Reorder", "Delete", "Shift", "SameSizeSwap"):
        with pikepdf.open(BytesIO(stream.getvalue())) as pdf:
            for i, page in enumerate(pdf.pages):
                page.CropBox = pikepdf.Array([37, 71, 560, 710])
                page.Rotate = i * 90
            if name == "Insert":
                pdf.add_blank_page()
                pdf.pages.insert(0, pdf.pages[-1])
                del pdf.pages[-1]
            elif name == "Reorder":
                pdf.pages.reverse()
            elif name == "Delete":
                del pdf.pages[0]
            elif name == "Shift":
                pdf.pages[0].CropBox = pikepdf.Array([38, 71, 561, 710])
            elif name == "SameSizeSwap":
                pdf.pages[0].Contents, pdf.pages[2].Contents = pdf.pages[2].Contents, pdf.pages[0].Contents
            labels = pikepdf.NumberTree.new(pdf)
            pdf.Root.PageLabels = labels.obj
            for i in range(len(pdf.pages)):
                labels[i] = pikepdf.Dictionary(P=pikepdf.String("A"))
            path = directory / (name + ".pdf")
            with path.open("xb") as file:
                pdf.save(file, deterministic_id=True)


if __name__ == "__main__":
    make(Path(sys.argv[1]))
