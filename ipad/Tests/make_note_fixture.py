"""Synthetic ordinary PDF plus protected variants for the native note-copy pilot."""
from pathlib import Path
import re
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))
from workpaper_engine.page_labels import write_page_labels

folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
source = folder / "ordinary.pdf"
canvas = Canvas(str(source), pagesize=(612, 792), invariant=1)
for title in ("Source page one", "Source page two", "Source page three"):
    canvas.setFont("Helvetica", 18)
    canvas.drawString(72, 700, title)
    canvas.showPage()
canvas.save()
with pikepdf.open(source) as pdf:
    link = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                      Rect=Array([64, 620, 260, 650]),
                      Border=Array([0, 0, 1]),
                      A=Dictionary(S=Name.GoTo,
                                   D=Array([pdf.pages[2].obj, Name.XYZ, 120, 400, 0])))
    uri = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                     Rect=Array([64, 560, 260, 590]),
                     A=Dictionary(S=Name.URI,
                                  URI=pikepdf.String("https://example.invalid/no-fetch")))
    direct = Dictionary(Type=Name.Annot, Subtype=Name.Link,
                        Rect=Array([64, 500, 260, 530]),
                        Dest=Array([pdf.pages[1].obj, Name.FitH, 500]))
    pdf.pages[0].Annots = Array([pdf.make_indirect(link), pdf.make_indirect(uri),
                                pdf.make_indirect(direct)])
    page = pdf.pages[1]
    page.CropBox = Array([50, 100, 500, 700])
    page.Rotate = 90
    appearance = pdf.make_stream(b"q 0.9 0 0 rg 0 0 40 20 re f Q")
    appearance.Type = Name.XObject
    appearance.Subtype = Name.Form
    appearance.BBox = Array([0, 0, 40, 20])
    appearance.Resources = Dictionary()
    stamp = Dictionary(Type=Name.Annot, Subtype=Name.Stamp,
                       Rect=Array([300, 600, 340, 620]),
                       Contents=pikepdf.String("Saved static appearance"),
                       F=4, AP=Dictionary(N=appearance))
    pdf.pages[2].Annots = Array([pdf.make_indirect(stamp)])
    write_page_labels(pdf, ["A", "A", "C"])
    pdf.save(str(source) + ".tmp")
Path(str(source) + ".tmp").replace(source)

def variant(name, change):
    target = folder / name
    with pikepdf.open(source) as pdf:
        change(pdf)
        pdf.save(target)

variant("private.pdf", lambda pdf: pdf.Root.__setitem__(Name("/WPT_Data"), "private"))
variant("form.pdf", lambda pdf: pdf.Root.__setitem__(
    Name.AcroForm, Dictionary(Fields=Array([]))))
variant("tagged.pdf", lambda pdf: pdf.Root.__setitem__(
    Name.MarkInfo, Dictionary(Marked=True)))
variant("signed.pdf", lambda pdf: pdf.Root.__setitem__(
    Name.Perms, Dictionary()))
variant("attached.pdf", lambda pdf: pdf.Root.__setitem__(
    Name.Names, Dictionary(EmbeddedFiles=Dictionary())))
def unsafe_action(pdf):
    pdf.pages[0].Annots[1].A = Dictionary(S=Name.Launch, F=pikepdf.String("no-open"))
variant("action.pdf", unsafe_action)
def unsafe_uri(pdf):
    pdf.pages[0].Annots[1].A = Dictionary(S=Name.URI, URI=pikepdf.String("file:///tmp/not-open"))
variant("unsafe-uri.pdf", unsafe_uri)
def chained_action(pdf):
    pdf.pages[0].Annots[1].A.Next = Dictionary(S=Name.URI,
        URI=pikepdf.String("https://example.invalid/chained"))
variant("chained-action.pdf", chained_action)

with pikepdf.open(source) as pdf:
    # Ordinary bookmark title paths remain usable, including direct child
    # destinations and the standard linked outline sibling list.
    with pdf.open_outline() as outline:
        outline.root.append(pikepdf.OutlineItem("Section one", 0))
        outline.root.append(pikepdf.OutlineItem("Section two", 1))
    pdf.save(folder / "safe-outline.pdf")

with pikepdf.open(folder / "safe-outline.pdf") as pdf:
    item = pdf.Root.Outlines.First
    del item[Name.Dest]
    item.A = Dictionary(S=Name.URI, URI=pikepdf.String("https://example.invalid/no-fetch"))
    pdf.save(folder / "dynamic-outline.pdf")

def existing_matching_note(pdf):
    note = Dictionary(Type=Name.Annot, Subtype=Name.Text,
                      Rect=Array([188, 388, 212, 412]),
                      Contents=pikepdf.String("café 📝\nSecond line"),
                      NM=pikepdf.String("prior-identical-note"), F=4)
    pdf.pages[0].Annots.append(pdf.make_indirect(note))
variant("matching-note.pdf", existing_matching_note)

def wrong_annotation_parent(pdf):
    pdf.pages[0].Annots[0].P = pdf.pages[1].obj
variant("wrong-annot-parent.pdf", wrong_annotation_parent)

def repeated_annotation(pdf):
    pdf.pages[1].Annots = Array([pdf.pages[0].Annots[0]])
variant("repeated-annot.pdf", repeated_annotation)

def wrong_page_parent(pdf):
    pdf.pages[0].obj.Parent = pdf.pages[1].obj
variant("wrong-page-parent.pdf", wrong_page_parent)

def escaped_name(pdf):
    pdf.Root[Name("/Escaped#20Key")] = 1
variant("escaped-name.pdf", escaped_name)

# These classic-xref fixtures change only table metadata. The parser must
# refuse before PDFKit is asked to interpret their inconsistent references.
body = source.read_bytes()
assert b"0000000000 65535 f " in body and b"/Size 18 " in body
(folder / "xref-zero.pdf").write_bytes(body.replace(
    b"0000000000 65535 f ", b"0000000000 65535 n ", 1))
(folder / "xref-size.pdf").write_bytes(body.replace(b"/Size 18 ", b"/Size 10 ", 1))
first_object = re.search(rb"(?m)^([0-9]{10}) 00000 n $", body)
assert first_object
other_object = re.search(rb"(?m)^([0-9]{10}) 00000 n $", body[first_object.end():])
assert other_object
second_entry = other_object.group(0)
replacement = first_object.group(0)
(folder / "xref-header.pdf").write_bytes(body.replace(second_entry, replacement, 1))
trailer = body.index(b"trailer <<", body.index(b"\nxref\n"))
(folder / "xref-duplicate.pdf").write_bytes(
    body[:trailer] + b"0 1\n0000000000 65535 f \n" + body[trailer:])
(folder / "xref-range.pdf").write_bytes(
    body[:trailer] + b"9223372036854775807 2\n" + body[trailer:])
without_id = re.sub(rb"/ID \[<[^>]+><[^>]+>\]", b"", body, count=1)
assert without_id != body
(folder / "no-id.pdf").write_bytes(without_id)
