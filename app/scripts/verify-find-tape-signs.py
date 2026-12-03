"""Synthetic native PDF proof that separated signs never become linkable amounts."""
from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from reportlab.pdfgen.canvas import Canvas
import pikepdf

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "engine"))
from workpaper_engine.text import extract_text  # noqa: E402


def check(rotation: int) -> None:
    with TemporaryDirectory(prefix="ledgerpdf-find-signs-") as folder:
        path = Path(folder) / "separate-signs.pdf"
        pdf = Canvas(str(path), pagesize=(500, 500), pageCompression=0, invariant=1)
        pdf.setFont("Helvetica", 14)
        figures = (
            (410, "(", "1,234.00", ")"),
            (360, "", "2,345.00", "-"),
            (310, "-", "3,456.00", ""),
            (260, "", "4,567.00", "CR"),
        )
        for y, before, number, after in figures:
            if before:
                pdf.drawString(25, y, before)
            pdf.drawString(40, y, number)
            if after:
                pdf.drawString(40 + pdf.stringWidth(number, "Helvetica", 14) + 5, y, after)
        pdf.drawString(40, 160, "321.00")
        pdf.drawString(280, 160, "654.00")
        pdf.save()
        if rotation:
            with pikepdf.open(path, allow_overwriting_input=True) as doc:
                doc.pages[0].Rotate = rotation
                doc.save(path)
        raw = extract_text({"path": str(path), "pages": [0]})["pages"][0]["words"]
        checked = extract_text({"path": str(path), "pages": [0],
                                "validated_pdf_words": True})["pages"][0]["words"]
        raw_counts = {text: sum(word["t"] == text for word in raw)
                      for text in ("1,234.00", "2,345.00", "3,456.00", "4,567.00")}
        assert all(count == 1 for count in raw_counts.values()), raw_counts
        retained = {word["t"] for word in checked if any(char.isdigit() for char in word["t"])}
        assert retained == {"321.00", "654.00"}, (rotation, retained)


for turn in (0, 90):
    check(turn)
print("PASS separated native signs: parentheses, trailing/leading minus, CR; clean columns retained")
