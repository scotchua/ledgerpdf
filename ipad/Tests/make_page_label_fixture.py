"""Create synthetic page-label trees for the offline iPad reader verifier."""
from pathlib import Path
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name, String
from reportlab.pdfgen.canvas import Canvas

folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
base = folder / "no-labels.pdf"
canvas = Canvas(str(base), pagesize=(300, 450), invariant=1)
for page in range(1, 17):
    canvas.drawString(25, 350, f"Fixture physical page {page}")
    canvas.showPage()
canvas.save()

with pikepdf.open(base) as pdf:
    sections = [
        (0, Dictionary(S=Name("/r"))), (2, Dictionary(S=Name("/D"))),
        (4, Dictionary(P=String(""))), (5, Dictionary(P=String(" "))),
        (6, Dictionary(P=String("5"))), (7, Dictionary(P=String("é"))),
        (8, Dictionary(P=String("e\u0301"))), (9, Dictionary(P=String("A\u202e-1"))),
        (10, Dictionary(S=Name("/A"), St=26)), (12, Dictionary(P=String("WP-"), S=Name("/D"), St=7)),
        (14, Dictionary(P=String("5")))
    ]
    def leaf(items):
        return pdf.make_indirect(Dictionary(Limits=Array([items[0][0], items[-1][0]]),
                                            Nums=Array([value for pair in items for value in pair])))
    pdf.Root.PageLabels = Dictionary(Kids=Array([leaf(sections[:6]), leaf(sections[6:])]))
    pdf.save(folder / "labels.pdf", deterministic_id=True)
    pdf.Root.PageLabels.Kids[1].Limits = [1, 14]
    pdf.save(folder / "malformed.pdf", deterministic_id=True)
