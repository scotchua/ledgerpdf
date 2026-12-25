"""A copy is never made from a file that took the place of the one the person opened."""
from hashlib import sha256

import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.compress_copy import compress_copy
from workpaper_engine.page_export import export_pages
from workpaper_engine.sanitize_copy import sanitize_copy
from workpaper_engine.searchable_copy import searchable_copy_batch
from workpaper_engine.stamp_copy import stamp_copy
from workpaper_engine.table_export import table_export

TOOLS = {
    "sanitize": (sanitize_copy, {}), "compress": (compress_copy, {}), "ocr": (searchable_copy_batch, {}),
    "stamp": (stamp_copy, {"footer": {"center": "Page {page}"}}), "table": (table_export, {"page": 1}),
    "pages": (export_pages, {"pages": [1], "format": "png"}),
}


def page(path, amount):
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for y, name in ((700, "Cash"), (680, "Loans")):
        canvas.drawString(60, y, name)
        canvas.drawString(300, y, amount)
    canvas.showPage()
    canvas.save()
    return sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("kind", TOOLS)
def test_a_swapped_file_is_refused_and_nothing_is_written(tmp_path, kind):
    source, out = tmp_path / "Statement.pdf", tmp_path / "out"
    out.mkdir()
    opened = page(source, "1,250.00")
    page(source, "9,999.00")
    run, extra = TOOLS[kind]
    where = {"output_dir": str(out)} if kind == "pages" else {
        "output_path": str(out / ("copy.xlsx" if kind == "table" else "copy.pdf"))}
    with pytest.raises(ValueError, match="changed"):
        run({"path": str(source), "expected_sha256": opened, **extra, **where})
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("kind", ["sanitize", "stamp", "table", "pages"])
def test_the_opened_file_is_copied(tmp_path, kind):
    source, out = tmp_path / "Statement.pdf", tmp_path / "out"
    out.mkdir()
    opened = page(source, "1,250.00")
    run, extra = TOOLS[kind]
    where = {"output_dir": str(out)} if kind == "pages" else {
        "output_path": str(out / ("copy.xlsx" if kind == "table" else "copy.pdf"))}
    run({"path": str(source), "expected_sha256": opened, **extra, **where})
    assert list(out.iterdir())
