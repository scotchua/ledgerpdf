"""Build a benign four-page PDF with explicit saved internal/external links."""
from pathlib import Path
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name, NumberTree, String
from reportlab.pdfgen.canvas import Canvas


def make(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for index in range(4):
        canvas.setFont("Helvetica", 15)
        canvas.drawString(64, 700, f"Synthetic page {index + 1}")
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        labels = NumberTree.new(pdf)
        pdf.Root.PageLabels = labels.obj
        for index, label in enumerate(("", "同", "同", "TOTAL")):
            labels[index] = Dictionary(P=String(label))
        pdf.pages[2].CropBox = Array([50, 100, 500, 700])
        pdf.pages[2].Rotate = 90
        last = pdf.pages[3].obj
        first = pdf.pages[0].obj
        same_destination = Array([last, Name.XYZ, 540, 90, 0])
        def go(rect, destination, contents=None, flags=None, direct=False):
            value = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array(rect))
            if direct:
                value.Dest = destination
            else:
                value.A = Dictionary(S=Name.GoTo, D=destination)
            if contents is not None:
                value.Contents = String(contents)
            if flags is not None:
                value.F = flags
            return pdf.make_indirect(value)
        first_links = [
            go([64, 620, 260, 650], same_destination, "Review total"),       # 0
            pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link,  # 1 omitted URI
                Rect=Array([64, 590, 260, 610]),
                A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never")))),
            go([64, 540, 260, 570], Array([first, Name.FitR, 70, 300, 190, 350]),
               "Same-page detail", direct=True),                          # 2
            go([430, 120, 550, 155], same_destination, "Review total"),    # 3 same dest, distinct row
            go([64, 500, 260, 525], same_destination, "Hidden", flags=32),  # 4 omitted NoView
            go([64, 430, 260, 460], same_destination, "Collision A"),       # 5 omitted overlap
            go([100, 440, 280, 470], same_destination, "Collision B"),     # 6 omitted overlap
            go([64, 380, 260, 410], same_destination, "Both action and Dest"),  # 7 ambiguous
            pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Text,  # 8 ordinary note
                Rect=Array([300, 400, 330, 430]), Contents=String("Not a link"))),
        ]
        first_links[7].Dest = same_destination
        pdf.pages[0].Annots = Array(first_links)
        pdf.pages[2].Annots = Array([
            go([40, 120, 100, 150], Array([pdf.pages[1].obj, Name.XYZ, 120, 400, 0]),
               "Rotated crop link"),
            go([320, 400, 390, 435], Array([pdf.pages[1].obj, Name.FitH, 540]),
               "Second rotated link"),
        ])
        output = path.with_suffix(".prepared.pdf")
        pdf.save(output)
    output.replace(path)
    with pikepdf.open(path) as pdf:
        for index in range(504):
            pdf.pages[0].Annots.append(pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Text,
                Rect=Array([300, 500, 320, 520]),
                Contents=String(f"Synthetic note {index}"))))
        assert len(pdf.pages[0].Annots) == 513
        pdf.save(str(path) + ".many.pdf")
    with pikepdf.open(path) as pdf:
        pdf.pages[0].Annots[0].Contents = String("Review\u202e total")
        pdf.pages[0].Annots[3].Contents = String("A" * 600)
        pdf.save(str(path) + ".untrusted.pdf")
    with pikepdf.open(path) as pdf:
        pdf.pages[3].Annots = Name.Bad
        pdf.save(str(path) + ".malformed.pdf")
    with pikepdf.open(path) as pdf:
        page = pdf.pages[0]
        destination = Array([pdf.pages[3].obj, Name.Fit])
        page.Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([250, 630, 300, 660]),
            A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never")))))
        widget = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Widget, Rect=Array([250, 550, 290, 580]),
            FT=Name.Tx, T=String("Non-action widget")))
        page.Annots.append(widget)
        pdf.Root.AcroForm = Dictionary(Fields=Array([widget]), NeedAppearances=False)
        page.Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([540, 135, 575, 160]),
            Dest=destination, AA=Dictionary())))
        pdf.save(str(path) + ".overlap.pdf")
    with pikepdf.open(path) as pdf:
        page = pdf.pages[0]
        page.Annots.append(None)
        zero_widget = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Widget, Rect=Array([120, 630, 120, 645]),
            FT=Name.Tx, T=String("Zero-size control")))
        page.Annots.append(zero_widget)
        pdf.Root.AcroForm = Dictionary(Fields=Array([zero_widget]), NeedAppearances=False)
        page.Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Highlight,
            Rect=Array([100, 630, 150, 645]),
            QuadPoints=Array([100, 645, 150, 645, 100, 630, 150, 630]))))
        page.Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([260, 630, 300, 645]),
            A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never")))))
        pdf.save(str(path) + ".passive.pdf")
    with pikepdf.open(path) as pdf:
        pdf.pages[0].Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name("/UnknownInteractive"),
            A=Dictionary(S=Name.GoTo, D=Array([pdf.pages[3].obj, Name.Fit])))))
        pdf.save(str(path) + ".unknown.pdf")
    with pikepdf.open(path) as pdf:
        page = pdf.pages[0]
        page.Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, F=1,
            Rect=Array([250, 630, 300, 660]),
            A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never")))))
        no_view_widget = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Widget, F=32,
            Rect=Array([250, 550, 290, 580]), FT=Name.Tx,
            T=String("NoView control")))
        page.Annots.append(no_view_widget)
        pdf.Root.AcroForm = Dictionary(Fields=Array([no_view_widget]), NeedAppearances=False)
        page.Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, F=2,
            Rect=Array([540, 135, 575, 160]),
            A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never")))))
        pdf.save(str(path) + ".flags.pdf")
    with pikepdf.open(path) as pdf:
        bad_widget = pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Widget, Rect=String("malformed"),
            FT=Name.Tx, T=String("Unknown footprint")))
        pdf.pages[0].Annots.append(bad_widget)
        pdf.Root.AcroForm = Dictionary(Fields=Array([bad_widget]), NeedAppearances=False)
        pdf.save(str(path) + ".badwidget.pdf")
    with pikepdf.open(path) as pdf:
        last = pdf.pages[3].obj
        corners = [
            pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Link,
                Rect=Array([60 + i * 80, 600, 110 + i * 80, 630]),
                Dest=Array([last, Name.XYZ, x, y, 0]),
                Contents=String(f"Corner {i}")))
            for i, (x, y) in enumerate(((0, 0), (612, 0), (0, 792), (612, 792)))
        ]
        corners.extend([
            pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link,
                Rect=Array([60, 550, 110, 580]), Dest=Array([last, Name.FitH, 792]))),
            pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link,
                Rect=Array([140, 550, 190, 580]), Dest=Array([last, Name.FitV, 612]))),
            pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link,
                Rect=Array([220, 550, 270, 580]),
                Dest=Array([last, Name.FitR, 500, 680, 612, 792]))),
        ])
        pdf.pages[3].Annots = Array(corners)
        pdf.pages[2].Annots.append(pdf.make_indirect(Dictionary(
            Type=Name.Annot, Subtype=Name.Link, Rect=Array([120, 180, 180, 210]),
            Dest=Array([pdf.pages[2].obj, Name.XYZ, 500, 700, 0]),
            Contents=String("Crop corner"))))
        pdf.save(str(path) + ".corners.pdf")


if __name__ == "__main__":
    make(Path(sys.argv[1]))
