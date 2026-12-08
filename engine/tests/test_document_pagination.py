"""Markdown/Word cover pagination: heading + labels + first row stay together,
the table itself still flows (no whole-table keep), labels repeat."""
import re

import pypdfium2 as pdfium
import pytest
import reportlab.platypus as platypus
from docx import Document

from workpaper_engine import documents

LABELS = "Item Owner Status Note"
LONG_HEADING = "Review of supporting receipts for operating expenses by the accounting team"


def table_md(n=45):
    rows = ["| Item | Owner | Status | Note |", "|---|---|---|---|"]
    rows += [f"| R{i:02d} | Owner {i} | Open | Note {i} |" for i in range(1, n + 1)]
    return "\n".join(rows)


def cover_md(bullets, heading="Input dispositions", rows=45):
    head = "# Cover memo\n\n## Needs human review\n\n"
    head += "\n".join(f"- Review point {i}" for i in range(1, bullets + 1))
    return f"{head}\n\n## {heading}\n\n{table_md(rows)}\n"


def page_texts(path):
    with documents.doc_to_pdf(path) as pdf:
        data = path.with_suffix(".pdf")
        pdf.save(data)
    doc = pdfium.PdfDocument(str(data))
    try:
        # Wrapped headings break lines mid-phrase; normalise whitespace.
        return [" ".join(p.get_textpage().get_text_range().split()) for p in doc]
    finally:
        doc.close()


def render(tmp_path, text, name="memo.md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return page_texts(path)


def rows_on(page):
    return re.findall(r"\bR(\d\d)\b", page)


def labels_on(page):
    return all(w in page for w in LABELS.split())


def assert_rows_once_in_order(pages, n=45):
    seen = [int(r) for p in pages for r in rows_on(p)]
    assert seen == list(range(1, n + 1))


def assert_no_orphans(pages, heading):
    first = next(i for i, p in enumerate(pages) if heading in p)
    assert labels_on(pages[first]) and "R01" in pages[first], "heading orphaned from labels/first row"


def no_cond_break(monkeypatch):
    monkeypatch.setattr(platypus, "CondPageBreak", lambda h: platypus.Spacer(0, 0))


def test_two_bullet_cover_keeps_room_for_real_data(tmp_path):
    pages = render(tmp_path, cover_md(2))
    assert "Input dispositions" in pages[0]
    assert labels_on(pages[0])
    assert len(rows_on(pages[0])) >= 10  # baseline fit about twenty
    assert_rows_once_in_order(pages)
    assert len(pages) >= 2
    assert labels_on(pages[1])  # labels repeat on the continuation
    assert "Input dispositions" not in pages[1]


def test_table_is_not_kept_whole_with_heading(tmp_path):
    pages = render(tmp_path, cover_md(2))
    assert len(rows_on(pages[0])) > 0 and len(rows_on(pages[-1])) > 0
    assert pages[0].count("R01") == 1


@pytest.mark.parametrize("bullets", range(20, 36))
def test_wrap_boundary_never_orphans_heading(tmp_path, bullets):
    pages = render(tmp_path, cover_md(bullets, LONG_HEADING))
    assert_no_orphans(pages, LONG_HEADING)
    assert_rows_once_in_order(pages)


def test_wrap_boundary_exact_case_28_bullets(tmp_path):
    pages = render(tmp_path, cover_md(28, LONG_HEADING))
    assert_no_orphans(pages, LONG_HEADING)
    assert_rows_once_in_order(pages)


def test_negative_control_detects_orphan_without_guard(tmp_path, monkeypatch):
    # Independent proof the check can fail: with the guard disabled, some
    # bullet count near the boundary strands the heading from its first row.
    no_cond_break(monkeypatch)
    orphaned = False
    for bullets in range(15, 40):
        pages = render(tmp_path, cover_md(bullets, LONG_HEADING), f"n{bullets}.md")
        first = next(i for i, p in enumerate(pages) if LONG_HEADING in p)
        if not (labels_on(pages[first]) and "R01" in pages[first]):
            orphaned = True
            break
    assert orphaned


def test_word_rendered_pages_heading_table_together(tmp_path):
    d = Document()
    d.add_heading("Cover memo", 1)
    for i in range(1, 29):
        d.add_paragraph(f"Review point {i}", style="List Bullet")
    d.add_heading(LONG_HEADING, 2)
    t = d.add_table(rows=1, cols=4)
    for c, w in zip(t.rows[0].cells, LABELS.split()):
        c.text = w
    for i in range(1, 46):
        cells = t.add_row().cells
        for c, v in zip(cells, (f"R{i:02d}", f"Owner {i}", "Open", f"Note {i}")):
            c.text = v
    path = tmp_path / "memo.docx"
    d.save(path)
    pages = page_texts(path)
    assert_no_orphans(pages, LONG_HEADING)
    assert_rows_once_in_order(pages)


def test_word_without_table_unchanged(tmp_path, monkeypatch):
    d = Document()
    for i in range(80):
        d.add_paragraph(f"Plain paragraph {i}")
    path = tmp_path / "plain.docx"
    d.save(path)
    guarded = page_texts(path)
    no_cond_break(monkeypatch)
    assert page_texts(path) == guarded
    assert len(guarded) >= 2
