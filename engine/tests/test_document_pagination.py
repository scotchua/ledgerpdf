"""Markdown/Word cover pagination: heading + labels + first row stay together,
the table itself still flows (no whole-table keep). Markdown labels repeat; Word
rows repeat only when contiguous from the top and enabled by w:tblHeader."""
import re

import pikepdf
import pypdfium2 as pdfium
import pytest
import reportlab.platypus as platypus
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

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


# --------------------------------------------------- Word tblHeader handling
# Only contiguous leading rows explicitly enabled by w:tblHeader repeat on
# continuation pages. Everything is verified from saved synthetic .docx files.

BG = (0xF1 / 255, 0xEF / 255, 0xE9 / 255)  # the first-row background fill
BARE = "bare"


def mark(row, flag):
    """flag: None (no element), BARE (element without w:val) or a w:val string."""
    if flag is None:
        return
    el = OxmlElement("w:tblHeader")
    if flag != BARE:
        el.set(qn("w:val"), flag)
    row._tr.get_or_add_trPr().append(el)


def word_table(tmp_path, flags, labels=1, n=45, bullets=0, name="tbl.docx"):
    """A saved Word table. The first `labels` rows are label rows (H1, H2...);
    the rest are transactions R01..Rnn. With labels=0 the first row is R01.
    `flags[i]` is the tblHeader flag applied to row i (missing means None)."""
    d = Document()
    for i in range(1, bullets + 1):
        d.add_paragraph(f"Review point {i}", style="List Bullet")
    t = d.add_table(rows=0, cols=4)
    rows = [[f"H{i + 1}", "Owner", "Status", "Note"] for i in range(labels)]
    rows[0:1] = [["Item", "Owner", "Status", "Note"]] if labels else []
    rows += [[f"R{i:02d}", f"Owner {i}", "Open", f"Note {i}"] for i in range(1, n + 1)]
    for idx, values in enumerate(rows):
        row = t.add_row()
        for c, v in zip(row.cells, values):
            c.text = v
        mark(row, flags[idx] if idx < len(flags) else None)
    path = tmp_path / name
    d.save(path)
    return path


def page_ink(path):
    """Per page: [(text, base font)] for shown strings, and whether the light
    first-row background colour is filled on that page."""
    pdf_path = path.with_suffix(".pdf")
    out = []
    with pikepdf.open(pdf_path) as pdf:
        for page in pdf.pages:
            fonts = {str(k): str(v.BaseFont).lstrip("/") for k, v in page.Resources.Font.items()}
            font, bg, shown = None, False, []
            for operands, op in pikepdf.parse_content_stream(page):
                o = str(op)
                if o == "Tf":
                    font = fonts.get(str(operands[0]))
                elif o == "rg":
                    vals = [float(x) for x in operands]
                    if all(abs(a - b) < 0.01 for a, b in zip(vals, BG)):
                        bg = True
                elif o == "Tj":
                    shown.append((bytes(operands[0]).decode("latin-1"), font))
                elif o == "TJ":
                    text = "".join(
                        bytes(x).decode("latin-1")
                        for x in operands[0]
                        if isinstance(x, pikepdf.String)
                    )
                    shown.append((text, font))
            out.append((shown, bg))
    return out


def font_of(ink_page, token):
    return [f for t, f in ink_page[0] if token in t]


@pytest.mark.parametrize("flag", [BARE, "true", "1", "on"])
def test_word_marked_labels_repeat_and_rows_once(tmp_path, flag):
    pages = page_texts(word_table(tmp_path, [flag]))
    assert len(pages) >= 2
    assert_rows_once_in_order(pages)
    assert all(labels_on(p) for p in pages)


@pytest.mark.parametrize("flag", [None, "false", "0", "off", "maybe", ""])
def test_word_unmarked_or_unrecognised_does_not_repeat(tmp_path, flag):
    pages = page_texts(word_table(tmp_path, [flag]))
    assert len(pages) >= 2
    assert_rows_once_in_order(pages)
    assert labels_on(pages[0])
    assert not any(labels_on(p) for p in pages[1:])


@pytest.mark.parametrize("flag", [None, "false", "maybe"])
def test_word_unmarked_data_first_row_not_duplicated(tmp_path, flag):
    path = word_table(tmp_path, [flag], labels=0)
    pages = page_texts(path)
    assert len(pages) >= 2
    assert_rows_once_in_order(pages)
    assert sum(p.count("R01") for p in pages) == 1


def test_word_unmarked_first_row_keeps_bold_and_background(tmp_path):
    path = word_table(tmp_path, [], labels=0)
    pages = page_texts(path)
    ink = page_ink(path)
    assert len(pages) >= 2
    assert "R01" in pages[0] and "R01" not in pages[1]
    assert font_of(ink[0], "R01") == ["Times-Bold"]
    assert font_of(ink[0], "R02") == ["Times-Roman"]
    assert ink[0][1] is True  # light background on the original occurrence
    assert ink[1][1] is False  # nothing repeats, so no background on page two


def test_word_marked_header_appears_styled_on_every_page(tmp_path):
    path = word_table(tmp_path, [BARE])
    pages = page_texts(path)
    ink = page_ink(path)
    assert len(pages) >= 2
    for i, (shown, bg) in enumerate(ink):
        assert bg is True
        assert [f for t, f in shown if t == "Item"] == ["Times-Bold"], i


def test_word_only_contiguous_leading_rows_repeat(tmp_path):
    # Rows 0 and 1 marked, row 2 not, row 3 marked again: only 0 and 1 repeat.
    path = word_table(tmp_path, [BARE, "true", None, BARE], labels=2)
    pages = page_texts(path)
    assert len(pages) >= 2
    assert_rows_once_in_order(pages)
    for p in pages:
        assert labels_on(p) and "H2" in p
    assert sum(p.count("R01") for p in pages) == 1


def test_word_marked_gap_at_top_means_nothing_repeats(tmp_path):
    path = word_table(tmp_path, [None, BARE], labels=2)
    pages = page_texts(path)
    assert len(pages) >= 2
    assert_rows_once_in_order(pages)
    assert not any("H2" in p for p in pages[1:])
    assert not any(labels_on(p) for p in pages[1:])


def test_word_marked_table_after_cover_text_keeps_page_fill(tmp_path):
    path = word_table(tmp_path, [BARE], bullets=2)
    pages = page_texts(path)
    assert len(rows_on(pages[0])) >= 10
    assert_rows_once_in_order(pages)
    assert all(labels_on(p) for p in pages)


def test_markdown_first_row_still_bold_with_background(tmp_path):
    path = tmp_path / "memo.md"
    path.write_text(cover_md(2), encoding="utf-8")
    pages = page_texts(path)
    ink = page_ink(path)
    assert len(pages) >= 2
    assert all(labels_on(p) for p in pages)
    assert [f for t, f in ink[0][0] if t == "Item"] == ["Times-Bold"]
    assert all(bg for _, bg in ink)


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
