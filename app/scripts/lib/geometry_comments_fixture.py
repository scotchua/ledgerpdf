"""Synthetic three-page PDF with native comments on offset-CropBox and rotated pages.

Page 1: CropBox [100 200 400 500], one Text note.
Page 2: CropBox [50 100 500 700] and /Rotate 90, a Text note and a tall Highlight.
Page 3: /Rotate 270, one Text note.

Usage: python geometry_comments_fixture.py OUTPUT.pdf
"""
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name, String


def note(pdf, page, rect, text):
    return pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Text, Rect=Array(rect), Contents=String(text),
        P=pdf.pages[page].obj, F=4, T=String("Quinn")))


def highlight(pdf, page, rect, text):
    left, bottom, right, top = rect
    return pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Highlight, Rect=Array(rect), Contents=String(text),
        P=pdf.pages[page].obj, F=4,
        QuadPoints=Array([left, top, right, top, left, bottom, right, bottom])))


def main(output: str) -> None:
    with pikepdf.new() as pdf:
        for _ in range(3):
            pdf.add_blank_page(page_size=(612, 792))
        pdf.pages[0].obj.CropBox = Array([100, 200, 400, 500])
        pdf.pages[1].obj.CropBox = Array([50, 100, 500, 700])
        pdf.pages[1].obj.Rotate = 90
        pdf.pages[2].obj.Rotate = 270
        pdf.pages[0].obj.Annots = Array([note(pdf, 0, [110, 210, 134, 234], "cropped")])
        pdf.pages[1].obj.Annots = Array([
            note(pdf, 1, [210, 400, 234, 424], "rotated 90"),
            highlight(pdf, 1, [60, 120, 160, 140], "tall")])
        pdf.pages[2].obj.Annots = Array([note(pdf, 2, [10, 20, 34, 44], "rotated 270")])
        pdf.save(output)


if __name__ == "__main__":
    main(sys.argv[1])
