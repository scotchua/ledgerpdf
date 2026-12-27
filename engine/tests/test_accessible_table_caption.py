"""A11Y-02: an explicit printed table caption must match real adjacent page text (synthetic data only)."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from pikepdf import Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.accessible_export import AccessibleExportRefusal
from workpaper_engine.binder import export_binder

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"
FONT = "LibSansPdfUACaption"

HEADERS = ["Account", "Current Year", "Prior Year"]
ROW = ["Cash", "$12,345.00", "$10,000.00"]
COLS = (72, 240, 390)


def _make_pdf(path: Path, lines: list[tuple[int, str]], table_rows: dict[int, list[str]]) -> None:
    """Draw single-run text lines at a y, and three-column rows at a y."""
    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=FONT, initialFontSize=11)
    c.setFont(FONT, 11)
    for y, text in lines:
        c.drawString(72, y, text)
    for y, cells in table_rows.items():
        for x, cell in zip(COLS, cells):
            c.drawString(x, y, cell)
    c.save()


def _spec(src: Path, out: Path, table: dict, headings: list[dict] | None = None) -> dict:
    meta: dict = {"title": "Synthetic Caption Check", "lang": "en-US", "tables": [table]}
    if headings:
        meta["headings"] = headings
    return {
        "sources": {"A": str(src)},
        "pages": [{"id": "p1", "source": "A", "index": 0}],
        "annotations": [],
        "links": [],
        "bookmarks": [],
        "flatten": True,
        "accessible": True,
        "accessible_meta": meta,
        "output": str(out),
    }


def _table(caption=...) -> dict:
    tbl: dict = {"pageIndex": 0, "headers": HEADERS, "rows": [ROW]}
    if caption is not ...:
        tbl["caption"] = caption
    return tbl


def _before_pdf(path: Path) -> None:
    _make_pdf(path, [(700, "Trial Balance")], {668: HEADERS, 648: ROW})


def _after_pdf(path: Path) -> None:
    _make_pdf(path, [(620, "Trial Balance")], {668: HEADERS, 648: ROW})


def _table_elem(path: Path):
    with pikepdf.open(path) as pdf:
        stack = [pdf.Root["/StructTreeRoot"]]
        while stack:
            node = stack.pop()
            kids = node.get("/K")
            items = list(kids) if isinstance(kids, pikepdf.Array) else ([kids] if kids is not None else [])
            for item in items:
                if isinstance(item, pikepdf.Dictionary):
                    if item.get("/S") == Name("/Table"):
                        return (
                            [k["/S"] for k in item["/K"]],
                            str(item["/T"]) if "/T" in item else None,
                        )
                    stack.append(item)
    raise AssertionError("no Table element")


def _assert_refused_and_preserved(tmp_path: Path, src: Path, spec: dict, secret: str | None) -> None:
    out = Path(spec["output"])
    src_before = src.read_bytes()
    out_before = out.read_bytes() if out.exists() else None
    before_listing = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_TABLE_CAPTION_MISMATCH") as caught:
        export_binder(spec)
    message = str(caught.value)
    assert "table 1" in message and "page 1" in message
    if secret:
        assert secret not in message
    assert src.read_bytes() == src_before
    if out_before is None:
        assert not out.exists()
    else:
        assert out.read_bytes() == out_before
    assert sorted(p.name for p in tmp_path.iterdir()) == before_listing


def test_caption_before_table_is_tagged_as_caption(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _before_pdf(src)
    export_binder(_spec(src, out, _table("  trial   BALANCE ")))
    kinds, title = _table_elem(out)
    assert kinds == [Name("/Caption"), Name("/TR"), Name("/TR")]
    assert title == "trial   BALANCE"


def test_caption_after_table_is_tagged_as_caption(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _after_pdf(src)
    export_binder(_spec(src, out, _table("Trial Balance")))
    kinds, _ = _table_elem(out)
    assert kinds == [Name("/TR"), Name("/TR"), Name("/Caption")]


@pytest.mark.parametrize("caption", ["", "   ", None, ...])
def test_blank_none_and_omitted_caption_tag_without_caption(tmp_path: Path, caption):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _before_pdf(src)
    export_binder(_spec(src, out, _table(caption)))
    kinds, title = _table_elem(out)
    assert kinds == [Name("/TR"), Name("/TR")]
    assert title is None


def test_mismatched_caption_is_refused_and_not_echoed(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _before_pdf(src)
    _assert_refused_and_preserved(tmp_path, src, _spec(src, out, _table("Incorrect caption")), "Incorrect caption")


def test_nonadjacent_caption_is_refused(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    # An unrelated line sits between the caption text and the header row.
    _make_pdf(src, [(710, "Trial Balance"), (690, "Prepared for review.")], {668: HEADERS, 648: ROW})
    _assert_refused_and_preserved(tmp_path, src, _spec(src, out, _table("Trial Balance")), None)


def test_nonadjacent_caption_after_table_is_refused(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _make_pdf(src, [(620, "Prepared for review."), (600, "Trial Balance")], {668: HEADERS, 648: ROW})
    _assert_refused_and_preserved(tmp_path, src, _spec(src, out, _table("Trial Balance")), None)


def test_caption_already_claimed_by_heading_is_refused(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _before_pdf(src)
    spec = _spec(
        src, out, _table("Trial Balance"),
        headings=[{"level": 1, "text": "Trial Balance", "pageIndex": 0}],
    )
    _assert_refused_and_preserved(tmp_path, src, spec, None)


def test_caption_already_claimed_by_earlier_table_is_refused(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _make_pdf(
        src,
        [(700, "Trial Balance")],
        {668: HEADERS, 648: ROW, 628: HEADERS, 608: ROW},
    )
    spec = _spec(src, out, _table("Trial Balance"))
    # Table 1 claims the single printed caption; table 2 has no adjacent unclaimed copy.
    spec["accessible_meta"]["tables"].append({
        "pageIndex": 0, "caption": "Trial Balance", "headers": HEADERS, "rows": [ROW],
    })
    with pytest.raises(AccessibleExportRefusal, match="PDFUA_TABLE_CAPTION_MISMATCH.*table 2"):
        export_binder(spec)
    assert not out.exists()


def test_refusal_preserves_preexisting_destination(tmp_path: Path):
    src, out = tmp_path / "src.pdf", tmp_path / "out.pdf"
    _before_pdf(src)
    out.write_bytes(b"%PDF-prior destination placeholder bytes\n")
    _assert_refused_and_preserved(tmp_path, src, _spec(src, out, _table("Incorrect caption")), "Incorrect caption")
