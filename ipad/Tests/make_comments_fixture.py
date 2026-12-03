"""Synthetic saved PDF comments for the read-only iPad comments model."""
from __future__ import annotations

import sys
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, NumberTree, String
from reportlab.pdfgen.canvas import Canvas


def blank_pdf(path: Path, pages: int) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for number in range(pages):
        canvas.setFont("Helvetica", 12)
        canvas.drawString(72, 660, f"Comments fixture physical page {number + 1}")
        canvas.showPage()
    canvas.save()


def note(pdf: pikepdf.Pdf, page: int, rect: list[int], text: str,
         *, kind: str = "Text", author: str | None = "Pat", **extra):
    fields = dict(Type=Name.Annot, Subtype=Name("/" + kind), Rect=Array(rect),
                  Contents=String(text), P=pdf.pages[page].obj, F=4)
    if author is not None:
        fields["T"] = String(author)
    fields.update(extra)
    return pdf.make_indirect(Dictionary(**fields))


def quads(left: int, bottom: int, right: int, top: int) -> Array:
    return Array([left, top, right, top, left, bottom, right, bottom])


def ordinary(path: Path) -> None:
    blank_pdf(path, 3)
    with pikepdf.open(path) as pdf:
        labels = NumberTree.new(pdf)
        pdf.Root.PageLabels = labels.obj
        for index, label in enumerate(("同", "同", "ROT")):
            labels[index] = Dictionary(P=String(label))
        pdf.pages[2].CropBox = Array([50, 100, 500, 700])
        pdf.pages[2].Rotate = 90
        first = note(pdf, 0, [100, 500, 124, 524], "Review this amount")
        second = note(pdf, 0, [164, 524, 140, 500], "Review this amount")
        popup = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Popup,
                                            Rect=Array([124, 500, 230, 600]), Parent=first))
        hidden = note(pdf, 0, [180, 500, 204, 524], "Hidden comment", F=2)
        rich = note(pdf, 0, [220, 500, 244, 524], "Ambiguous rich comment",
                    RC=String("<b>Rich content</b>"))
        reply = note(pdf, 0, [260, 500, 284, 524], "Reply not listed", IRT=first)
        action = note(pdf, 0, [300, 500, 324, 524], "Action not listed",
                      A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never-open")))
        off_page = note(pdf, 0, [900, 500, 924, 524], "Off page")
        misplaced = note(pdf, 0, [340, 500, 364, 524], "Wrong physical page", P=pdf.pages[1].obj)
        unsupported = note(pdf, 0, [380, 500, 404, 524], "File action",
                           kind="FileAttachment")
        empty = note(pdf, 0, [420, 500, 444, 524], "   ")
        pdf.pages[0].Annots = Array([first, second, popup, hidden, rich, reply, action,
                                    off_page, misplaced, unsupported, empty])

        cross = note(pdf, 1, [100, 500, 124, 524], "Review this amount")
        unicode_mark = note(pdf, 1, [200, 400, 360, 420], "Résumé 同 ₹\u202eAB",
                            kind="Highlight", author="Zoë", QuadPoints=quads(200, 400, 360, 420))
        strike = note(pdf, 1, [200, 350, 360, 370], "Strike this", kind="StrikeOut",
                      QuadPoints=quads(200, 350, 360, 370))
        pdf.pages[1].Annots = Array([cross, unicode_mark, strike])

        underline = note(pdf, 2, [210, 400, 380, 420], "Rotated underline",
                         kind="Underline", QuadPoints=quads(210, 400, 380, 420))
        squiggly = note(pdf, 2, [210, 350, 380, 370], "Rotated squiggly",
                        kind="Squiggly", QuadPoints=quads(210, 350, 380, 370))
        bad_quad = note(pdf, 2, [210, 300, 480, 340], "Wide mismatch",
                        kind="Highlight", QuadPoints=quads(210, 300, 250, 320))
        pdf.pages[2].Annots = Array([underline, squiggly, bad_quad])
        pdf.save(path.with_suffix(".tmp.pdf"))
    path.with_suffix(".tmp.pdf").replace(path)

    with pikepdf.open(path) as pdf:
        pdf.pages[2].obj[Name("/UserUnit")] = 2
        pdf.save(str(path) + ".userunit.pdf")

    with pikepdf.open(path) as pdf:
        many = Array()
        for index in range(1_002):
            many.append(note(pdf, 0, [70, 500, 94, 524], f"Limit row {index}"))
        pdf.pages[0].Annots = many
        pdf.save(str(path) + ".limits.pdf")

    with pikepdf.open(path) as pdf:
        pdf.pages[0].Annots.append(note(pdf, 0, [460, 500, 484, 524], "X" * 4_100))
        pdf.save(str(path) + ".overtext.pdf")

    with pikepdf.open(path) as pdf:
        pdf.pages[0].Annots = Array()
        own = note(pdf, 1, [60, 400, 84, 424], "One physical note")
        shared = note(pdf, 1, [90, 400, 114, 424], "Ambiguous owner")
        del shared[Name.P]
        invalid_author = note(pdf, 1, [130, 400, 154, 424], "Undecodable author", T=Array([1]))
        pdf.pages[1].Annots = Array([own, own, shared, invalid_author])
        pdf.pages[2].Annots = Array([shared])
        pdf.save(str(path) + ".shared.pdf")
        pdf.save(str(path) + ".shared-compressed.pdf",
                 object_stream_mode=pikepdf.ObjectStreamMode.generate)


def main() -> None:
    path = Path(sys.argv[1])
    path.parent.mkdir(parents=True, exist_ok=True)
    ordinary(path)
    blank_pdf(Path(str(path) + ".empty.pdf"), 2)
    blank_pdf(Path(str(path) + ".note-source.pdf"), 1)


if __name__ == "__main__":
    main()
