"""Selected-page extraction keeps only bounded ordinary navigation."""
from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path
from hashlib import sha256

import pikepdf
from pikepdf import Array, Dictionary, Name, OutlineItem, String
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.extract_navigation import (navigation_matches, read_navigation,
                                                  write_navigation)
import workpaper_engine.extract_navigation as navigation


def _source(path: Path):
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for index in range(4):
        canvas.drawString(50, 700, f"Neutral page {index + 1}")
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        p = [page.obj for page in pdf.pages]

        def link(source, *, dest=None, action=None, rect=(40, 550, 170, 580), **style):
            annot = Dictionary(Type=Name("/Annot"), Subtype=Name("/Link"),
                               Rect=Array(rect), P=p[source])
            if dest is not None:
                annot[Name("/Dest")] = Array(dest)
            if action is not None:
                annot[Name("/A")] = action
            for key, value in style.items():
                annot[Name("/" + key)] = value
            pdf.pages[source].obj[Name("/Annots")].append(pdf.make_indirect(annot))

        for page in pdf.pages:
            page.obj[Name("/Annots")] = Array()
        link(2, dest=[p[0], Name("/XYZ"), Decimal("33.25"), Decimal("410.5"), Decimal("1.25")],
             Border=Array([0, 0, Decimal("1.5"), Array([3, 2])]), C=Array([0, 0, 1]),
             H=Name("/I"), Contents=String("Jump to first retained page"))
        link(2, dest=[p[1], Name("/FitH"), Decimal("222.125")], rect=(180, 550, 270, 580))
        link(2, action=Dictionary(S=Name("/GoTo"),
                                  D=Array([p[3], Name("/FitH"), Decimal("218.375")])),
             rect=(280, 550, 390, 580), BS=Dictionary(W=Decimal("2.25"), S=Name("/D"),
                                                      D=Array([2, 1])))
        link(2, action=Dictionary(S=Name("/URI"), URI=String("https://example.org/help?q=1")),
             rect=(400, 550, 510, 580), Border=Array([0, 0, 0]))
        link(0, dest=[p[2], Name("/FitR"), 10, 20, 300, 400],
             rect=(40, 500, 170, 530), QuadPoints=Array([40, 530, 170, 530, 40, 500, 170, 500]))

        with pdf.open_outline() as outline:
            parent = OutlineItem("Excluded parent", Array([p[1], Name("/Fit")]))
            child = OutlineItem("Promoted child", Array([p[2], Name("/XYZ"), Decimal("31.5"), 450, None]))
            child.color = (0.25, 0.5, 0.75)
            child.flags = pikepdf.OutlineItemFlag.Bold
            child.is_closed = True
            child.children.append(OutlineItem("Nested retained", Array([p[0], Name("/FitV"), 77])))
            parent.children.append(child)
            outline.root.append(parent)
            outline.root.append(OutlineItem("Retained third", Array([p[3], Name("/FitBH"), 620])))
        output = BytesIO()
        pdf.save(output)
    path.write_bytes(output.getvalue())


def _extract(source: Path, output: Path, indices=(2, 0, 3)):
    with pikepdf.open(source) as pdf:
        plan = read_navigation(pdf, list(indices))
        with pikepdf.Pdf.new() as out:
            for index in indices:
                out.pages.append(pdf.pages[index])
                # Assembly owns stripping original annotation objects before
                # the writer creates entirely new selected-page links.
                if Name("/Annots") in out.pages[-1].obj:
                    del out.pages[-1].obj[Name("/Annots")]
            write_navigation(out, plan)
            out.save(output)
    return plan


def test_reordered_links_nested_bookmarks_precise_destinations_and_reopen(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "selected.pdf"
    _source(source)
    digest = sha256(source.read_bytes()).hexdigest()
    plan = _extract(source, output)
    assert plan.page_indices == (2, 0, 3)
    assert plan.omitted_links == 1 and plan.omitted_bookmarks == 1
    assert len(plan.links) == 4
    assert [node.title for node in plan.bookmarks] == ["Promoted child", "Retained third"]
    assert plan.bookmarks[0].children[0].title == "Nested retained"
    assert plan.bookmarks[0].color == (Decimal("0.25"), Decimal("0.5"), Decimal("0.75"))
    assert plan.bookmarks[0].flags == 2 and plan.bookmarks[0].closed
    assert plan.links[0].destination.page == 1
    assert plan.links[0].destination.mode == "/XYZ"
    assert plan.links[0].destination.args == (Decimal("33.25"), Decimal("410.5"), Decimal("1.25"))
    assert source.read_bytes() and sha256(source.read_bytes()).hexdigest() == digest
    with pikepdf.open(output) as reopened:
        assert len(reopened.pages) == 3
        assert navigation_matches(reopened, plan)
        page_map = {page.obj.objgen for page in reopened.pages}
        for page in reopened.pages:
            for annot in page.obj.get(Name("/Annots"), []):
                dest = annot.get(Name("/Dest"))
                if dest is None:
                    action = annot.get(Name("/A"))
                    if action.get(Name("/S")) == Name("/GoTo"):
                        dest = action[Name("/D")]
                if dest is not None:
                    assert dest[0].objgen in page_map
        assert sum(obj.get(Name("/Type")) == Name("/Page") for obj in reopened.objects
                   if isinstance(obj, Dictionary)) == 3
        assert reopened.pages[0].obj[Name("/Annots")][0][Name("/Border")][2] == Decimal("1.5")


@pytest.mark.parametrize("mutation", [
    lambda pdf: pdf.pages[2].obj[Name("/Annots")].append(pdf.make_indirect(
        Dictionary(Type=Name("/Annot"), Subtype=Name("/Text"), Rect=Array([10, 10, 20, 20])))),
    lambda pdf: pdf.pages[2].obj[Name("/Annots")][0].__setitem__(
        Name("/Dest"), Name("/named-destination")),
    lambda pdf: pdf.pages[2].obj[Name("/Annots")][3][Name("/A")].__setitem__(
        Name("/URI"), String("javascript:alert(1)")),
    lambda pdf: pdf.pages[2].obj[Name("/Annots")][0].__setitem__(
        Name("/AP"), Dictionary()),
])
def test_unsupported_selected_navigation_refuses_without_output(tmp_path, mutation):
    source, output = tmp_path / "source.pdf", tmp_path / "selected.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        mutation(pdf)
        revised = BytesIO()
        pdf.save(revised)
    source.write_bytes(revised.getvalue())
    with pytest.raises(ValueError):
        _extract(source, output)
    assert not output.exists()


def test_invalid_selection_and_output_mismatch(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        for indices in ([], [0, 0], [4], ["1"], None):
            with pytest.raises(ValueError):
                read_navigation(pdf, indices)
        plan = read_navigation(pdf, [2, 0, 3])
        with pikepdf.Pdf.new() as wrong:
            wrong.pages.append(pdf.pages[0])
            with pytest.raises(ValueError):
                write_navigation(wrong, plan)


def test_no_navigation_and_goto_bookmark_action(tmp_path):
    plain, empty_output = tmp_path / "plain.pdf", tmp_path / "plain-selected.pdf"
    canvas = Canvas(str(plain), pagesize=(612, 792), invariant=1)
    canvas.drawString(50, 700, "Ordinary page")
    canvas.save()
    plan = _extract(plain, empty_output, (0,))
    assert plan.manifest == ((), ()) and plan.omitted_links == plan.omitted_bookmarks == 0
    with pikepdf.open(empty_output) as reopened:
        assert navigation_matches(reopened, plan)

    source, output = tmp_path / "source.pdf", tmp_path / "selected.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        with pdf.open_outline() as outline:
            retained = outline.root[1].obj
        retained[Name("/A")] = Dictionary(S=Name("/GoTo"),
                                            D=retained[Name("/Dest")])
        del retained[Name("/Dest")]
        bytes_out = BytesIO()
        pdf.save(bytes_out)
    source.write_bytes(bytes_out.getvalue())
    plan = _extract(source, output)
    assert plan.bookmarks[1].destination.mode == "/FitBH"
    with pikepdf.open(output) as reopened:
        assert navigation_matches(reopened, plan)


def test_named_bookmark_destination_refused(tmp_path):
    source = tmp_path / "source.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        with pdf.open_outline() as outline:
            retained = outline.root[1].obj
        retained[Name("/Dest")] = Name("/Chapter")
        revised = BytesIO()
        pdf.save(revised)
    source.write_bytes(revised.getvalue())
    with pikepdf.open(source) as pdf, pytest.raises(ValueError, match="Named or malformed"):
        read_navigation(pdf, [2, 0, 3])


def test_outline_depth_is_not_silently_truncated(tmp_path):
    source = tmp_path / "deep.pdf"
    _source(source)
    with pikepdf.open(source) as pdf:
        with pdf.open_outline(max_depth=64, strict=True) as outline:
            outline.root.clear()
            root = OutlineItem("Level 0", Array([pdf.pages[0].obj, Name("/Fit")]))
            item = root
            for depth in range(1, 34):
                child = OutlineItem(f"Level {depth}", Array([pdf.pages[0].obj, Name("/Fit")]))
                item.children.append(child)
                item = child
            outline.root.append(root)
        revised = BytesIO()
        pdf.save(revised)
    source.write_bytes(revised.getvalue())
    with pikepdf.open(source) as pdf, pytest.raises(ValueError, match="deep|Malformed"):
        read_navigation(pdf, [0])


def test_selected_annotation_limit_counts_omitted_links(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    _source(source)
    # The omitted page-1 target counts toward the read bound too: four
    # annotations on page 3 plus one on page 1 exceed the cap of four.
    monkeypatch.setattr(navigation, "MAX_LINKS", 4)
    with pikepdf.open(source) as pdf, pytest.raises(ValueError, match="Too many"):
        read_navigation(pdf, [2, 0])
