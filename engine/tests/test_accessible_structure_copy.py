"""Regression tests for page-occurrence tagging during binder assembly."""
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.accessible_export import AccessibleExportRefusal, apply_accessible_tagging
from workpaper_engine.binder import export_binder


FONT = Path(__file__).resolve().parents[2] / "tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf"


def make_source(directory, name, titles, lang=None):
    raw = directory / f"{name}-raw.pdf"
    font = "StructureCopyTestFont"
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font, str(FONT)))
    drawing = canvas.Canvas(str(raw), initialFontName=font, pageCompression=0)
    for title in titles:
        drawing.drawString(72, 720, title)
        drawing.drawString(72, 680, "Trial Balance")
        for x, header, value in zip((72, 190, 310), ("Account", "Debit", "Credit"),
                                    ("Cash", "120.00", "0.00"), strict=True):
            drawing.drawString(x, 650, header)
            drawing.drawString(x, 620, value)
        drawing.showPage()
    drawing.save()
    if lang is None:
        return raw
    tagged = directory / f"{name}.pdf"
    with pikepdf.open(raw) as pdf:
        apply_accessible_tagging(
            pdf, lang=lang,
            headings=[dict(pageIndex=i, level=1, text=title) for i, title in enumerate(titles)],
            tables=[dict(pageIndex=i, caption="Trial Balance", headers=["Account", "Debit", "Credit"],
                         rows=[["Cash", "120.00", "0.00"]]) for i in range(len(titles))],
        )
        pdf.save(tagged)
    return tagged


def spec(output, sources, occurrences):
    return dict(
        sources={name: str(src) for name, src in sources.items()},
        pages=[dict(id=f"p{i}", source=name, index=index, rotate=turn)
               for i, (name, index, turn) in enumerate(occurrences)],
        accessible=True, flatten=True, output=str(output),
    )


def check_element(node, parent, page, inherited_lang, mcid_owners, roles):
    assert node.P.objgen == parent.objgen
    assert node.Pg.objgen == page.obj.objgen
    effective_lang = str(node.get("/Lang", inherited_lang))
    role = str(node.S)
    if role == "/TH":
        assert node.A.O == Name.Table
        assert node.A.Scope == Name.Column
    kids = list(node.K) if isinstance(node.K, Array) else [node.K]
    for child in kids:
        if isinstance(child, int):
            assert child not in mcid_owners
            mcid_owners[child] = node.objgen
            roles.append((role, child, effective_lang))
        else:
            check_element(child, node, page, effective_lang, mcid_owners, roles)


def test_selected_order_repeat_rotation_and_language(tmp_path):
    french = make_source(tmp_path, "french", ["Premier", "SECRET-DELETED-PAGE", "Troisieme"], "fr-CA")
    german = make_source(tmp_path, "german", ["Zweite Quelle"], "de-DE")
    reordered = tmp_path / "reordered.pdf"
    with pikepdf.open(german) as source:
        root = source.Root.StructTreeRoot
        row = root.K[0].K[0].K[1].K[1]
        first, second, third = row.K
        second.S = Name("/ColumnHeading")
        root.RoleMap.ColumnHeading = Name.TH
        row.K = Array([second, first, third])
        source.save(reordered)
    enriched = tmp_path / "enriched.pdf"
    with pikepdf.open(french) as source:
        doc = source.Root.StructTreeRoot.K[0]
        del doc.Lang  # Use the source catalog's language.
        doc.K[2].K[0].Lang = String("en-GB")  # A selected local override.
        doc.K[2].K[0].K = Dictionary(Type=Name.MCR, MCID=0, Pg=source.pages[2].obj)
        doc.K[1].K[0].ActualText = String("SECRET-DELETED-ALTERNATE")
        doc.T = String("SECRET-PRIVATE-TITLE")
        source.Root.PrivateSession = String("SECRET-PRIVATE-SESSION")
        tree = source.Root.StructTreeRoot.ParentTree
        leaf = source.make_indirect(Dictionary(Nums=tree.Nums, Limits=Array([0, 2])))
        del tree.Nums
        tree.Kids = Array([leaf])
        source.save(enriched)

    output = tmp_path / "out.pdf"
    before = [src.read_bytes() for src in (enriched, reordered)]
    order = [("french", 2, 90), ("german", 0, 0), ("french", 0, 0), ("french", 2, 270)]
    export_spec = spec(output, {"french": enriched, "german": reordered}, order)
    result = export_binder(export_spec)
    assert result["accessible"]["preservedExistingTree"]
    assert result["accessible"]["mcidCount"] == 32
    assert [src.read_bytes() for src in (enriched, reordered)] == before

    with pikepdf.open(output) as pdf:
        root = pdf.Root.StructTreeRoot
        doc = root.K
        assert len(pdf.pages) == 4
        assert [root.ParentTree.Nums[2 * i] for i in range(4)] == [0, 1, 2, 3]
        assert len({page.obj.objgen for page in pdf.pages}) == 4
        assert root.ParentTreeNextKey == 4
        expected_roles = ["/H1", "/Caption", "/TH", "/TH", "/TH", "/TD", "/TD", "/TD"]
        seen_owners = set()
        for i, (page, branch, lang, title_bytes, heading_lang) in enumerate(zip(
            pdf.pages, doc.K, ("fr-CA", "de-DE", "fr-CA", "fr-CA"),
            (b"Troisieme", b"Zweite Quelle", b"Premier", b"Troisieme"),
            ("en-GB", "de-DE", "fr-CA", "en-GB"), strict=True,
        )):
            assert page.obj.Rotate == order[i][2]
            assert page.obj.StructParents == i
            assert title_bytes in page.obj.Contents.read_bytes()
            owners, roles = {}, []
            check_element(branch, doc, page, str(pdf.Root.Lang), owners, roles)
            mcid_order = (0, 1, 3, 2, 4, 5, 6, 7) if i == 1 else range(8)
            assert roles == [(expected_roles[m], m, heading_lang if m == 0 else lang)
                             for m in mcid_order]
            actual = [owner.objgen for owner in root.ParentTree.Nums[2 * i + 1]]
            assert actual == [owners[j] for j in range(8)]
            assert not seen_owners.intersection(actual)
            seen_owners.update(actual)

        for obj in pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                assert b"SECRET-" not in obj.read_bytes()
            elif isinstance(obj, Dictionary):
                assert b"SECRET-" not in obj.unparse(resolved=True)

    ordinary = tmp_path / "ordinary.pdf"
    export_binder({**export_spec, "output": str(ordinary), "accessible": False})
    with pikepdf.open(ordinary) as pdf:
        assert "/StructTreeRoot" not in pdf.Root


def test_repeated_exports_keep_the_same_document_hierarchy(tmp_path):
    current = make_source(tmp_path, "source", ["Summary"], "fr-CA")
    for i in range(5):
        upcoming = tmp_path / f"reexport-{i}.pdf"
        export_binder(spec(upcoming, {"current": current}, [("current", 0, 0)]))
        with pikepdf.open(upcoming) as pdf:
            document = pdf.Root.StructTreeRoot.K
            assert document.S == Name.Document
            assert len(document.K) == 1
            section = document.K[0]
            assert section.S == Name.Sect
            assert section.Lang == String("fr-CA")
            assert section.K[0].S == Name.H1
        current = upcoming


@pytest.mark.parametrize("source_turn", [0, 90])
def test_ordinary_repeated_pages_rotate_from_their_source(tmp_path, source_turn):
    original = make_source(tmp_path, "original", ["Summary"])
    rotated = tmp_path / "rotated-source.pdf"
    with pikepdf.open(original) as pdf:
        pdf.pages[0].obj.Rotate = source_turn
        pdf.save(rotated)
    before = rotated.read_bytes()
    output = tmp_path / "repeated.pdf"
    turns = (90, 0, 180, 270)
    export_spec = spec(output, {"source": rotated}, [("source", 0, turn) for turn in turns])
    export_binder({**export_spec, "accessible": False})
    with pikepdf.open(output) as pdf:
        assert [page.obj.Rotate for page in pdf.pages] == [(source_turn + turn) % 360 for turn in turns]
    assert rotated.read_bytes() == before


@pytest.mark.parametrize("fault, message", [
    ("parent", "ParentTree does not point"),
    ("annotation", "annotations"),
    ("alternate", "unsupported properties"),
    ("cross-page", "spans multiple"),
    ("mixed", "tagged and untagged"),
    ("new-link", "marks, links"),
    ("new-map", "already have tags"),
])
def test_refusal_does_not_replace_destination(tmp_path, fault, message):
    source = make_source(tmp_path, "source", ["First", "Second"], "en-US")
    altered = tmp_path / "altered.pdf"
    with pikepdf.open(source) as pdf:
        tree = pdf.Root.StructTreeRoot
        heading = tree.K[0].K[0].K[0]
        if fault == "parent":
            tree.ParentTree.Nums[1][0] = tree.ParentTree.Nums[1][1]
        elif fault == "annotation":
            pdf.pages[0].obj.Annots = Array([pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Text, Rect=Array([0, 0, 24, 24]), Contents=String("Private"),
            ))])
        elif fault == "alternate":
            heading.ActualText = String("An alternate story")
        elif fault == "cross-page":
            heading.K = Array([0, Dictionary(Type=Name.MCR, Pg=pdf.pages[1].obj, MCID=0)])
        pdf.save(altered)

    destination = tmp_path / "existing.pdf"
    prior = source.read_bytes()
    destination.write_bytes(prior)
    export_spec = spec(destination, {"tagged": altered}, [("tagged", 0, 0)])
    if fault == "mixed":
        export_spec["sources"]["raw"] = str(make_source(tmp_path, "untagged", ["A plain page"]))
        export_spec["pages"].append(dict(id="raw", source="raw", index=0))
    elif fault == "new-link":
        export_spec["links"] = [dict(page="p0", target_page="p0", rect_n=[0, 0, .1, .1])]
    elif fault == "new-map":
        export_spec["accessible_meta"] = {"headings": [dict(text="First", level=1)]}

    with pytest.raises(AccessibleExportRefusal, match=message):
        export_binder(export_spec)
    assert destination.read_bytes() == prior
    assert source.read_bytes() == prior
