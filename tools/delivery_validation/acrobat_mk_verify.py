"""Live Acrobat checks for MK-04 (review status) and MK-05 (comment exchange both ways, nothing lost)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import tempfile

from acrobat_driver import ACROBAT_TEMP, main, run

import pikepdf
from pikepdf import Array, Dictionary, Name
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.comment_status_copy import read_comment_statuses, set_comment_status_copy
from workpaper_engine.xfdf_exchange import export_xfdf, import_xfdf

STATUSES = ("Accepted", "Rejected", "Cancelled", "Completed")
LIST = ("this.syncAnnotScan();var a=this.getAnnots()||[],o=[];for(var i=0;i<a.length;i++)"
        "o.push([a[i].page,a[i].type,a[i].name,a[i].author,a[i].contents,a[i].inReplyTo||'',a[i].state||'']);return o;")


def _blank(path: Path) -> Path:
    canvas = Canvas(str(path), invariant=1)
    for page in (1, 2):
        canvas.drawString(72, 740, f"Made-up workpaper page {page}")
        canvas.showPage()
    canvas.save()
    return path


def _corpus(path: Path) -> Path:
    """Every comment kind the exchange carries, on two pages, with a reply, repeats and accented text."""
    quad = {"QuadPoints": Array([72, 652, 200, 652, 72, 640, 200, 640])}
    shapes = [
        ("Text", [72, 690, 92, 710], {}), ("Highlight", [72, 640, 200, 652], quad),
        ("Underline", [72, 640, 200, 652], quad), ("StrikeOut", [72, 640, 200, 652], quad),
        ("Squiggly", [72, 640, 200, 652], quad), ("Square", [72, 580, 140, 620], {}),
        ("Circle", [160, 580, 230, 620], {}), ("Line", [72, 540, 220, 560], {"L": Array([74, 542, 218, 558])}),
        ("Ink", [72, 500, 220, 530], {"InkList": Array([Array([74, 502, 120, 528, 218, 504])])}),
        ("FreeText", [72, 440, 260, 480], {"DA": "/Helv 11 Tf 0 g"}),
    ]
    _blank(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for index, page in enumerate(pdf.pages):
            notes = [pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/" + kind), Rect=Array(rect), NM=f"p{index}-{kind}",
                T="Reviewer 日本語", Contents="Ties to café invoice, €100", C=Array([1, 0.8, 0]), F=4,
                P=page.obj, **extra)) for kind, rect, extra in shapes]
            notes.append(pdf.make_indirect(Dictionary(
                Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([72, 690, 92, 710]), NM=f"p{index}-reply",
                T="Preparer", Contents="Agreed", IRT=notes[0], RT=Name("/R"), F=4, P=page.obj)))
            page.obj[Name("/Annots")] = Array(notes)
        pdf.save(path)
    return path


def _status(src: Path, out: Path, status: str) -> Path:
    set_comment_status_copy({"path": str(src), "output_path": str(out), "page_index": 0,
                             "parent_name": "p0-Text", "status": status, "author": "Manager A"})
    return out


def _same(before: list, after: list) -> None:
    lost, extra = (Counter(map(tuple, x)) for x in (before, after))
    assert lost == extra, {"lost": list((lost - extra).elements()), "extra": list((extra - lost).elements())}


def mk04_each_status_shows_in_acrobat():
    seen = {}
    with tempfile.TemporaryDirectory(prefix="lpdf-mk04-") as folder:
        base = _corpus(Path(folder) / "comments.pdf")
        for status in STATUSES:
            marked, saved = Path(folder) / f"{status}.pdf", Path(folder) / f"{status}-acrobat.pdf"
            rows = run(_status(base, marked, status), LIST, saved)
            states = [(row[5], row[6]) for row in rows if row[6]]
            assert states == [("p0-Text", status)], states
            latest = read_comment_statuses({"path": str(saved)})["latestStatusByParent"]
            assert latest.get("p0-Text") == status, latest
            seen[status] = states
    return seen


def mk05_ledgerpdf_to_acrobat():
    with tempfile.TemporaryDirectory(prefix="lpdf-mk05-") as folder:
        source = _status(_corpus(Path(folder) / "comments.pdf"), Path(folder) / "marked.pdf", "Accepted")
        xfdf, target = Path(folder) / "ours.xfdf", _blank(Path(folder) / "target.pdf")
        sent = export_xfdf({"path": str(source), "output_path": str(xfdf)})
        assert sent["exportedCount"] == 23 and sent["unsupportedCount"] == 0, sent
        before = run(source, LIST)
        load = f"this.importAnXFDF({str(xfdf)!r});"
        _same(before, run(target, load + LIST, Path(folder) / "once.pdf"))
        _same(before, run(Path(folder) / "once.pdf", load + LIST))
        return {"comments": len(before), "imported_twice": len(before)}


def mk05_acrobat_to_ledgerpdf():
    given = str(ACROBAT_TEMP / "ledgerpdf-check.xfdf")
    with tempfile.TemporaryDirectory(prefix="lpdf-mk05-") as folder:
        source = _status(_corpus(Path(folder) / "comments.pdf"), Path(folder) / "marked.pdf", "Accepted")
        before = run(source, LIST)
        xfdf, target = Path(folder) / "acrobat.xfdf", _blank(Path(folder) / "target.pdf")
        xfdf.write_text(run(source, f"this.exportAsXFDF({{bAllFields:false,bAnnotations:true,cPath:{given!r}}});"
                                    f"return util.stringFromStream(util.readFileIntoStream({given!r}),'utf-8');"),
                        encoding="utf-8")
        # Acrobat keeps this file between runs. The export names its source, so an old one cannot pass.
        assert Path(folder).name in xfdf.read_text(encoding="utf-8"), "Acrobat did not write a new export"
        once, twice = Path(folder) / "once.pdf", Path(folder) / "twice.pdf"
        first = import_xfdf({"path": str(target), "xfdf_path": str(xfdf), "output_path": str(once)})
        assert first["importedCount"] == 23 and first["unsupportedCount"] == 0, first
        second = import_xfdf({"path": str(once), "xfdf_path": str(xfdf), "output_path": str(twice)})
        assert second["importedCount"] == 0 and second["skippedDuplicatesCount"] == 23, second
        _same(before, run(twice, LIST))
        return {"comments": first["importedCount"], "skipped_second_time": second["skippedDuplicatesCount"]}


if __name__ == "__main__":
    raise SystemExit(main("Acrobat comments", [
        mk04_each_status_shows_in_acrobat, mk05_ledgerpdf_to_acrobat, mk05_acrobat_to_ledgerpdf]))
