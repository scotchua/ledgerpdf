"""Synthetic, offline outline PDFs for the native iPad model verifier."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, NumberTree, String
from reportlab.pdfgen.canvas import Canvas


def page_pdf(path: Path, count: int) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for number in range(1, count + 1):
        canvas.setFont("Helvetica", 16)
        canvas.drawString(72, 640, f"Outline fixture physical page {number}")
        canvas.showPage()
    canvas.save()


def node(pdf: pikepdf.Pdf, title: str, **fields):
    return pdf.make_indirect(Dictionary(Title=String(title), **fields))


def chain(parent, members):
    parent.First = members[0]
    parent.Last = members[-1]
    for index, item in enumerate(members):
        item.Parent = parent
        if index:
            item.Prev = members[index - 1]
        if index + 1 < len(members):
            item.Next = members[index + 1]


def ordinary(path: Path) -> None:
    page_pdf(path, 5)
    with pikepdf.open(path) as pdf:
        labels = NumberTree.new(pdf)
        pdf.Root.PageLabels = labels.obj
        for index, label in enumerate(("", "同", "同", "ROT", "5")):
            labels[index] = Dictionary(P=String(label))
        pdf.pages[3].CropBox = Array([50, 100, 500, 700])
        pdf.pages[3].Rotate = 90
        target = [page.obj for page in pdf.pages]
        pdf.Root.Names = Dictionary(Dests=Dictionary(Names=Array([
            String("rotation-spot"), Dictionary(D=Array([
                target[3], Name.XYZ, 410, 560, 0])),
            String("fifth-box"), Array([target[4], Name.FitR, 400, 100, 520, 230]),
        ])))
        pdf.Root.Dests = Dictionary(Legacy=Array([target[0], Name.FitH, 600]))
        root = pdf.make_indirect(Dictionary(Type=Name.Outlines))
        heading = node(pdf, "Sections")
        duplicate_a = node(pdf, "Duplicate", Dest=Array([target[1], Name.Fit]))
        duplicate_b = node(pdf, "Duplicate", A=Dictionary(
            S=Name.GoTo, D=Array([target[2], Name.XYZ, None, 470, 0])))
        rotation = node(pdf, "Rotated crop", Dest=String("rotation-spot"))
        box = node(pdf, "Box", A=Dictionary(S=Name.GoTo, D=String("fifth-box")))
        legacy = node(pdf, "Blank label", Dest=Name.Legacy)
        chain(heading, [duplicate_a, duplicate_b, rotation, box, legacy])
        heading.Count = 5
        uri = node(pdf, "Inert URI", A=Dictionary(S=Name.URI,
                                                  URI=String("https://example.invalid/no-fetch")))
        remote = node(pdf, "Inert remote", A=Dictionary(S=Name.GoToR,
                                                        F=String("remote.pdf"), D=Array([0, Name.Fit])))
        both = node(pdf, "Ambiguous", Dest=Array([target[0], Name.Fit]),
                    A=Dictionary(S=Name.GoTo, D=Array([target[1], Name.Fit])))
        chained = node(pdf, "Chained", A=Dictionary(S=Name.GoTo,
            D=Array([target[0], Name.Fit]), Next=Dictionary(S=Name.URI,
                                                            URI=String("https://example.invalid"))))
        missing = node(pdf, "Missing name", Dest=String("absent"))
        chain(root, [heading, uri, remote, both, chained, missing])
        root.Count = 11
        pdf.Root.Outlines = root
        prepared = Path(str(path) + ".prepared")
        pdf.save(prepared)
    os.replace(prepared, path)
    with pikepdf.open(path) as pdf:
        entries = pdf.Root.Names.Dests.Names
        entries.extend([String("rotation-spot"), Array([
            pdf.pages[1].obj, Name.Fit])])
        pdf.save(str(path) + ".ambiguous.pdf")
    with pikepdf.open(path) as pdf:
        children = pdf.Root.Outlines.First.First
        first = children
        second = first.Next
        third = second.Next
        pdf.Root.Dests[Name.Collision] = Array([pdf.pages[0].obj, Name.Fit])
        pdf.Root.Names.Dests.Names.extend([
            String("Collision"), Array([pdf.pages[4].obj, Name.Fit]),
            String(bytes([0xff])), Array([pdf.pages[3].obj, Name.Fit]),
        ])
        first.Dest = String("Collision")
        second.A = Dictionary(S=Name.GoTo, D=Name.Collision)
        third.Dest = String(bytes([0xff]))
        pdf.save(str(path) + ".namespace.pdf")
    with pikepdf.open(path) as pdf:
        last_child = pdf.Root.Outlines.First.First.Next.Next.Next.Next
        pdf.Root.Dests[Name.Alias] = Array([pdf.pages[0].obj, Name.Fit])
        last_child.Dest = Name("/Alias000Tail")
        nul_path = Path(str(path) + ".nul-name.pdf")
        pdf.save(nul_path)
    # A length-preserving PDF-name escape keeps classic xref offsets intact.
    # CoreGraphics exposes the decoded name only as a C string; this benign
    # synthetic key tests refusal rather than a prefix lookup of /Alias.
    original = nul_path.read_bytes()
    assert original.count(b"/Alias000Tail") == 1
    nul_path.write_bytes(original.replace(b"/Alias000Tail", b"/Alias#00Tail"))
    with pikepdf.open(path) as pdf:
        pdf.docinfo["/Title"] = "Benign synthetic #00 marker"
        pdf.save(str(path) + ".nul-guard.pdf")
    with pikepdf.open(path) as pdf:
        last_child = pdf.Root.Outlines.First.First.Next.Next.Next.Next
        pdf.Root.Dests[Name.Alias] = Array([pdf.pages[0].obj, Name.Fit])
        pdf.Root.Dests[Name("/Alias\x00Tail")] = Array([pdf.pages[4].obj, Name.Fit])
        last_child.Dest = Name("/Alias\x00Tail")
        compressed = Path(str(path) + ".compressed-legacy.pdf")
        pdf.save(compressed, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    # The marker is inside a compressed object stream. A global raw #00 scan
    # would incorrectly authorize the truncated C-string lookup of /Alias.
    compressed_bytes = compressed.read_bytes()
    assert b"#00" not in compressed_bytes and b"/ObjStm" in compressed_bytes
    compressed_xref = int(re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", compressed_bytes).group(1))
    assert not compressed_bytes[compressed_xref:].startswith(b"xref")
    with pikepdf.open(path) as pdf:
        pdf.Root.Outlines.First.Title = String("Section\u202eX\nControl\u2028Tail")
        pdf.save(str(path) + ".unsafe-title.pdf")
    with pikepdf.open(path) as pdf:
        root_number, root_generation = pdf.Root.objgen
        size = int(pdf.trailer.Size)
    original = path.read_bytes()
    prior = int(re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", original).group(1))
    appendix = (f"\nxref\n0 1\n0000000000 65535 f \n"
                f"trailer << /Size {size} /Root {root_number} {root_generation} R /Prev {prior} >>\n"
                f"startxref\n{len(original) + 1}\n%%EOF\n").encode("ascii")
    Path(str(path) + ".incremental-legacy.pdf").write_bytes(original + appendix)


def deep(path: Path) -> None:
    page_pdf(path, 1)
    with pikepdf.open(path) as pdf:
        root = pdf.make_indirect(Dictionary(Type=Name.Outlines))
        parent = root
        for depth in range(20):
            child = node(pdf, f"Level {depth}",
                         Dest=Array([pdf.pages[0].obj, Name.Fit]))
            chain(parent, [child])
            parent.Count = 1
            parent = child
        pdf.Root.Outlines = root
        prepared = Path(str(path) + ".prepared")
        pdf.save(prepared)
    os.replace(prepared, path)


def large(path: Path) -> None:
    page_pdf(path, 330)
    with pikepdf.open(path) as pdf:
        root = pdf.make_indirect(Dictionary(Type=Name.Outlines))
        target = pdf.pages[-1].obj
        members = [node(pdf, f"Section {index:04d}",
                        Dest=Array([target, Name.Fit])) for index in range(1_100)]
        chain(root, members)
        root.Count = len(members)
        pdf.Root.Outlines = root
        prepared = Path(str(path) + ".prepared")
        pdf.save(prepared)
    os.replace(prepared, path)


if __name__ == "__main__":
    base = Path(sys.argv[1])
    ordinary(base)
    large(Path(str(base) + ".large.pdf"))
    deep(Path(str(base) + ".deep.pdf"))
