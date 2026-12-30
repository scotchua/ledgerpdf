"""Synthetic PDFKit fixture builder using already-installed test dependencies."""
from pathlib import Path
import os
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name, NumberTree, String
from reportlab.pdfgen.canvas import Canvas


def make(path: Path) -> None:
    # Independent DeviceRGB swatch for the host PDFKit thumbnail pipeline.
    reference = Canvas(str(path) + ".red.pdf", pagesize=(612, 792), invariant=1)
    reference.setFillColorRGB(1, 0, 0)
    reference.rect(300, 600, 100, 20, fill=1, stroke=0)
    reference.save()
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for index, title in enumerate(("First", "Second", "Third", "Fourth"), 1):
        canvas.setFont("Helvetica", 18)
        # Page 3 is cropped at y=700 and rotated. Keep its title well within
        # the visible CropBox so a landscape screenshot proves actual ink.
        canvas.drawString(72, 600 if index == 3 else 700,
                          f"{title} fixture page {index}")
        if index == 1:
            # A far-corner reading marker beside the second internal link
            # proves Back restored the actual zoomed/panned source viewport.
            canvas.setFillColorRGB(0.96, 0.42, 0.02)
            canvas.rect(470, 75, 40, 40, fill=1, stroke=0)
            canvas.setFillColorRGB(0, 0, 0)
        if index == 3:
            canvas.setFillColorRGB(0, 0.65, 0.1)
            canvas.rect(200, 400, 100, 50, fill=1, stroke=0)
            canvas.setFillColorRGB(0, 0, 0)
        if index == 4:
            # The explicit XYZ link targets (540,90). Purple ink makes
            # viewport centering measurable after a pan on the source page.
            canvas.setFillColorRGB(0.55, 0, 0.8)
            canvas.rect(525, 75, 30, 30, fill=1, stroke=0)
            canvas.setFillColorRGB(0, 0, 0)
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        labels = NumberTree.new(pdf)
        pdf.Root.PageLabels = labels.obj
        for index, label in enumerate(("", "重複", "重複", "WP-0007")):
            labels[index] = Dictionary(P=String(label))
        pdf.pages[2].CropBox = Array([50, 100, 500, 700])
        pdf.pages[2].Rotate = 90
        target = pdf.pages[3].obj
        link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                          Rect=Array([64, 620, 260, 650]),
                          Border=Array([0, 0, 1]),
                          A=Dictionary(S=Name.GoTo,
                                       D=Array([target, Name.XYZ, 540, 90, 0])))
        uri = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                         Rect=Array([64, 560, 260, 590]),
                         A=Dictionary(S=Name.URI,
                                      URI=String("https://example.invalid/no-fetch")))
        launch = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                            Rect=Array([64, 500, 260, 530]),
                            A=Dictionary(S=Name.Launch,
                                         F=String("/tmp/no-open")))
        lower_link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                Rect=Array([430, 120, 550, 155]),
                                Border=Array([0, 0, 1]),
                                A=Dictionary(S=Name.GoTo,
                                             D=Array([target, Name.XYZ, 540, 90, 0])))
        pdf.pages[0].Annots = Array([pdf.make_indirect(item) for item in
                                    (link, uri, launch, lower_link)])
        rotated_link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                  Rect=Array([40, 120, 100, 150]),
                                  A=Dictionary(S=Name.GoTo,
                                               D=Array([pdf.pages[1].obj, Name.XYZ, 120, 400, 0])))
        rotated_lower_link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                        Rect=Array([320, 400, 390, 435]),
                                        Border=Array([0, 0, 1]),
                                        A=Dictionary(S=Name.GoTo,
                                                     D=Array([pdf.pages[1].obj, Name.XYZ,
                                                              120, 400, 0])))
        pdf.pages[2].Annots = Array([pdf.make_indirect(rotated_link),
                                    pdf.make_indirect(rotated_lower_link)])
        appearance = pdf.make_stream(b"q 1 0 0 rg 0 0 40 20 re f Q")
        appearance.Type = Name.XObject
        appearance.Subtype = Name.Form
        appearance.BBox = Array([0, 0, 40, 20])
        appearance.Resources = Dictionary()
        stamp = Dictionary(Type=Name.Annot, Subtype=Name.Stamp,
                           Rect=Array([300, 600, 340, 620]), F=4,
                           AP=Dictionary(N=appearance), Contents=String("Printed red mark"))
        ink_appearance = pdf.make_stream(b"q 1 0 0 RG 5 w 0 10 m 50 10 l S Q")
        ink_appearance.Type = Name.XObject
        ink_appearance.Subtype = Name.Form
        ink_appearance.BBox = Array([0, 0, 50, 20])
        ink_appearance.Resources = Dictionary()
        ink = Dictionary(Type=Name.Annot, Subtype=Name.Ink,
                         Rect=Array([350, 600, 400, 620]), F=4,
                         InkList=Array([Array([350, 610, 400, 610])]),
                         AP=Dictionary(N=ink_appearance), Contents=String("Saved native ink"))
        pdf.pages[1].Annots = Array([pdf.make_indirect(stamp), pdf.make_indirect(ink)])
        pdf.save(str(path) + ".prepared")
    os.replace(str(path) + ".prepared", path)
    with pikepdf.open(path) as pdf:
        pdf.Root.OpenAction = Dictionary(S=Name.JavaScript,
                                         JS=String("app.alert('never run')"))
        pdf.save(str(path) + ".scripted.pdf")

    with pikepdf.open(path) as pdf:
        pdf.Root.OpenAction = Array([pdf.pages[2].obj, Name.Fit])
        pdf.save(str(path) + ".open-array.pdf")
    with pikepdf.open(path) as pdf:
        pdf.Root.OpenAction = Dictionary(S=Name.GoTo,
                                         D=Array([pdf.pages[1].obj, Name.FitH, 600]))
        pdf.save(str(path) + ".open-goto.pdf")
    with pikepdf.open(path) as pdf:
        pdf.Root.OpenAction = Dictionary(S=Name.GoToR, F=String("remote.pdf"),
                                         D=Array([0, Name.Fit]))
        pdf.save(str(path) + ".remote-open.pdf")

    with pikepdf.open(path) as pdf:
        target = pdf.pages[3].obj
        partial_top = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                 Rect=Array([260, 620, 64, 650]),
                                 Dest=Array([target, Name.XYZ, None, 410, 0]))
        partial_left = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                  Rect=Array([64, 550, 260, 580]),
                                  Dest=Array([target, Name.XYZ, 180, None, 0]))
        horizontal = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                                Rect=Array([64, 480, 260, 510]),
                                Dest=Array([target, Name.FitH, 540]))
        vertical = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                              Rect=Array([64, 420, 260, 450]),
                              Dest=Array([target, Name.FitV, 120]))
        pdf.pages[0].Annots = Array([pdf.make_indirect(item) for item in
                                    (partial_top, partial_left, horizontal, vertical)])
        pdf.save(str(path) + ".partial.pdf")

    with pikepdf.open(path) as pdf:
        target = pdf.pages[3].obj
        pdf.Root.Names = Dictionary(Dests=Dictionary(
            Names=Array([String("local-chapter"), Dictionary(D=Array([target, Name.FitR,
                                                                       70, 300, 180, 470]))])))
        named = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                           Rect=Array([64, 620, 260, 650]), Dest=String("local-chapter"))
        pdf.pages[0].Annots = Array([pdf.make_indirect(named)])
        pdf.save(str(path) + ".named.pdf")
    with pikepdf.open(path) as pdf:
        target = pdf.pages[3].obj
        pdf.Root.Dests = Dictionary(LocalPage=Array([target, Name.XYZ, 90, 520, 0]))
        named = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                           Rect=Array([64, 620, 260, 650]),
                           A=Dictionary(S=Name.GoTo, D=Name.LocalPage))
        pdf.pages[0].Annots = Array([pdf.make_indirect(named)])
        pdf.save(str(path) + ".legacy-named.pdf")
    with pikepdf.open(str(path) + ".legacy-named.pdf") as pdf:
        pdf.Root.Dests[Name("/LocalPage\x00Tail")] = Array([pdf.pages[1].obj, Name.Fit])
        pdf.pages[0].Annots[0].A.D = Name("/LocalPage\x00Tail")
        pdf.save(str(path) + ".compressed-legacy.pdf",
                 object_stream_mode=pikepdf.ObjectStreamMode.generate)
    compressed_bytes = Path(str(path) + ".compressed-legacy.pdf").read_bytes()
    assert b"#00" not in compressed_bytes and b"/ObjStm" in compressed_bytes
    with pikepdf.open(str(path) + ".compressed-legacy.pdf") as pdf:
        pdf.Root.OpenAction = Dictionary(S=Name.GoTo, D=Name("/LocalPage\x00Tail"))
        pdf.save(str(path) + ".compressed-legacy-open.pdf",
                 object_stream_mode=pikepdf.ObjectStreamMode.generate)
    with pikepdf.open(str(path) + ".open-array.pdf") as pdf:
        pdf.save(str(path) + ".compressed-explicit.pdf",
                 object_stream_mode=pikepdf.ObjectStreamMode.generate)
    with pikepdf.open(str(path) + ".named.pdf") as pdf:
        pdf.save(str(path) + ".compressed-name-tree.pdf",
                 object_stream_mode=pikepdf.ObjectStreamMode.generate)


if __name__ == "__main__":
    make(Path(sys.argv[1]))
