"""Generated ordinary PDF for exact native Find-to-highlight geometry tests."""
import os
import sys

import pikepdf
from reportlab.pdfgen.canvas import Canvas

target = sys.argv[1]
canvas = Canvas(target, pagesize=(612, 792), invariant=1)
canvas.setFont("Helvetica", 14)
canvas.drawString(80, 700, "Alpha 8,175.00 receipt")
canvas.drawString(80, 610, "Beta 8,175.00 receipt")
canvas.showPage()
text = canvas.beginText(80, 700)
text.setFont("Helvetica", 14)
text.textLine("Cross")
text.textLine("line")
canvas.drawText(text)
canvas.showPage()
canvas.saveState()
canvas.translate(180, 250)
canvas.rotate(90)  # counter-rotates against the page's clockwise /Rotate 90
canvas.drawString(0, 0, "Counter 8,175.00 reading")
canvas.restoreState()
canvas.showPage()
canvas.drawString(100, 300, "Vertical 8,175.00 reading")
canvas.showPage()
canvas.saveState()
canvas.translate(100, 300)
canvas.rotate(15)
canvas.drawString(0, 0, "Skew 8,175.00 reading")
canvas.restoreState()
canvas.showPage()
wide = canvas.beginText(100, 300)
wide.setFont("Helvetica", 14)
wide.setCharSpace(24)
wide.textOut("8,175.00")
canvas.drawText(wide)
canvas.showPage()
canvas.drawString(100, 300, "OCR 8,175.00 reading")
canvas.showPage()
canvas.drawString(43, 300, "8,175.00 clipped")
canvas.showPage()
canvas.drawString(80, 700, "Far")
canvas.drawString(80, 520, "line")
canvas.showPage()
canvas.drawString(80, 700, "Left")
canvas.drawString(340, 700, "right")
canvas.showPage()
canvas.save()
with pikepdf.open(target) as pdf:
    for index in (2, 3):
        page = pdf.pages[index]
        page.MediaBox = pikepdf.Array([50, 100, 500, 700])
        page.CropBox = pikepdf.Array([50, 100, 500, 700])
        page.Rotate = 90
    pdf.pages[7].CropBox = pikepdf.Array([50, 100, 500, 700])
    pdf.Root.PageLabels = pikepdf.Dictionary(Nums=pikepdf.Array([
        0, pikepdf.Dictionary(P="A"),
        1, pikepdf.Dictionary(P="B"),
        2, pikepdf.Dictionary(P="C"),
        3, pikepdf.Dictionary(P="D"),
        4, pikepdf.Dictionary(P="E"),
        5, pikepdf.Dictionary(P="F"),
        6, pikepdf.Dictionary(P="G"),
        7, pikepdf.Dictionary(P="H"),
        8, pikepdf.Dictionary(P="I"),
        9, pikepdf.Dictionary(P="J"),
    ]))
    pdf.save(target + ".prepared", deterministic_id=True)
os.replace(target + ".prepared", target)
with pikepdf.open(target) as pdf:
    pdf.pages[6].obj.WPT_SearchableCopy = pikepdf.Dictionary(Version=1)
    stem, extension = os.path.splitext(target)
    pdf.save(stem + "-saved-ocr" + extension, deterministic_id=True)

# Separate benign defensive variants keep the ordinary positive fixture byte
# identical. These exercise parsed paint and annotation admission, not a new
# search/annotation writer path.
stem, extension = os.path.splitext(target)
beta_prefix = b"BT 1 0 0 1 80 610 Tm (Beta 8,175.00 receipt) Tj T* ET"


def variant(name, replacement=None, decorate=None):
    with pikepdf.open(target) as copy:
        page = copy.pages[0]
        if replacement is not None:
            content = page.Contents.read_bytes()
            assert content.count(beta_prefix) == 1
            page.Contents = pikepdf.Stream(copy, content.replace(beta_prefix, replacement))
        if decorate is not None:
            decorate(copy, page)
        copy.save(stem + "-" + name + extension, deterministic_id=True)


variant("hidden-text", beta_prefix.replace(b"BT ", b"BT 3 Tr "))
variant("white-text", beta_prefix.replace(b"BT ", b"BT 1 g "))
variant("faint-text", beta_prefix.replace(b"BT ", b"BT .8 g "))
variant("red-text", beta_prefix.replace(b"BT ", b"BT 1 0 0 rg "))
variant("clipped-text", b"q 112 606 1 14 re W n " + beta_prefix + b" Q")
variant("covered-text", beta_prefix + b" 0 g 112 606 56 15 re f")
variant("overlap-text", beta_prefix + b" BT 1 0 0 1 125 610 Tm (X) Tj ET")


def transparent(copy, page):
    page.Resources.ExtGState = pikepdf.Dictionary(
        GS0=pikepdf.Dictionary(ca=0, CA=0))


variant("transparent-text", beta_prefix.replace(b"BT ", b"/GS0 gs BT "), transparent)


def overlapping_annotation(copy, page):
    page.Annots = pikepdf.Array([copy.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Square,
        Rect=pikepdf.Array([112, 606, 168, 622])))])


variant("overlap-annotation", decorate=overlapping_annotation)


def disjoint_annotation(copy, page):
    page.Annots = pikepdf.Array([copy.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Square,
        Rect=pikepdf.Array([400, 400, 430, 430])))])


variant("disjoint-annotation", decorate=disjoint_annotation)


def owned_highlight(copy, page):
    page.Annots = pikepdf.Array([copy.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Highlight,
        NM="wpt-highlight-fixture", C=pikepdf.Array([1, 1, 0]),
        Rect=pikepdf.Array([112, 606, 168, 622]),
        QuadPoints=pikepdf.Array([112, 622, 168, 622, 112, 606, 168, 606])))])


variant("owned-highlight", decorate=owned_highlight)


def optional_content(copy, page):
    layer = copy.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name="Optional ink"))
    copy.Root.OCProperties = pikepdf.Dictionary(
        OCGs=pikepdf.Array([layer]), D=pikepdf.Dictionary(ON=pikepdf.Array([layer])))


variant("optional-content", decorate=optional_content)


def image_on_page(copy, page):
    image = pikepdf.Stream(copy, b"\x00\x00\x00")
    image.Type = pikepdf.Name.XObject
    image.Subtype = pikepdf.Name.Image
    image.Width = 1
    image.Height = 1
    image.BitsPerComponent = 8
    image.ColorSpace = pikepdf.Name.DeviceRGB
    page.Resources.XObject = pikepdf.Dictionary(Im0=copy.make_indirect(image))


variant("painted-image", beta_prefix + b" q 10 0 0 10 400 400 cm /Im0 Do Q", image_on_page)
