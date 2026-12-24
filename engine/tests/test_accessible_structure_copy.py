"""Regression tests for page-occurrence tagging during binder assembly."""
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine import binder as binder_module
from workpaper_engine import session_store
from workpaper_engine.accessible_export import AccessibleExportRefusal, apply_accessible_tagging
from workpaper_engine.accessible_structure_copy import install_source_structure, prepare_source_structure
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


@pytest.mark.parametrize("language", ["fr-FR", ""])
def test_preserves_direct_mcid_language_override(tmp_path, language):
    source = make_source(tmp_path, "source", ["Summary"], "en-US")
    overridden = tmp_path / "overridden.pdf"
    with pikepdf.open(source) as pdf:
        page = pdf.pages[0]
        instructions = pikepdf.parse_content_stream(page)
        for operands, operator in instructions:
            if str(operator) == "BDC" and operands[1].MCID == 1:
                operands[1].Lang = String(language)
        program = pikepdf.unparse_content_stream(instructions)
        page.obj.Contents = pdf.make_stream(program)
        pdf.save(overridden)

    output = tmp_path / "output.pdf"
    result = export_binder(spec(output, {"source": overridden}, [("source", 0, 0), ("source", 0, 90)]))
    assert result["accessible"]["mcidCount"] == 16
    with pikepdf.open(output) as pdf:
        assert pdf.Root.Lang == String("en-US")
        for page in pdf.pages:
            assert page.obj.Contents.read_bytes() == program
            overrides = {
                props.MCID: str(props.Lang)
                for operands, operator in pikepdf.parse_content_stream(page)
                if str(operator) == "BDC" and "/Lang" in (props := operands[1])
            }
            assert overrides == {1: language}


@pytest.mark.parametrize("extra, message", [
    (b"/Lang (fr FR)", "language is invalid"),
    (b"/Lang /French", "language is invalid"),
    (b"/Lang [(fr)]", "language is invalid"),
    (b"/Lang 7", "language is invalid"),
    (b"/Lang (fr) /ActualText (substituted)", "optional language"),
    (b"/Lang (fr) /Private << /Secret (hidden) >>", "optional language"),
])
def test_refuses_unsafe_direct_marked_content_properties(tmp_path, extra, message):
    source = make_source(tmp_path, "source", ["Summary"], "en-US")
    altered = tmp_path / "altered.pdf"
    with pikepdf.open(source) as pdf:
        page = pdf.pages[0]
        content = page.obj.Contents.read_bytes()
        program = content.replace(b"/MCID 1 >>", b"/MCID 1 " + extra + b" >>", 1)
        assert program != content
        page.obj.Contents = pdf.make_stream(program)
        pdf.save(altered)

    output = tmp_path / "output.pdf"
    marker = b"Leave this destination unchanged"
    output.write_bytes(marker)
    with pytest.raises(AccessibleExportRefusal, match=message):
        export_binder(spec(output, {"source": altered}, [("source", 0, 0)]))
    assert output.read_bytes() == marker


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


# Source layout: 0 and 1 are tagged text pages; 2 is blank (no content stream);
# 3 is blank with an empty ParentTree entry; 4 is artifact-only.
SEPARATOR_KEY = 10
ARTIFACT_RULE = b"/Artifact BMC 0.5 g 72 700 468 1 re f EMC\n"
EXPECTED_ROLES = ["/H1", "/Caption", "/TH", "/TH", "/TH", "/TD", "/TD", "/TD"]


def add_page(pdf, contents=None, **entries):
    page = pikepdf.Page(Dictionary(Type=Name.Page, MediaBox=Array([0, 0, 612, 792]), Resources=Dictionary()))
    if contents is not None:
        page.obj["/Contents"] = pdf.make_stream(contents)
    for key, value in entries.items():
        page.obj["/" + key] = value
    pdf.pages.append(page)


def separator_source(directory, rotate=None):
    tagged = make_source(directory, "sep", ["First", "Second"], "en-US")
    result = directory / "sep-with-separators.pdf"
    with pikepdf.open(tagged) as pdf:
        add_page(pdf)
        add_page(pdf, b"", StructParents=SEPARATOR_KEY)
        add_page(pdf, ARTIFACT_RULE)
        nums = pdf.Root.StructTreeRoot.ParentTree.Nums
        nums.append(SEPARATOR_KEY)
        nums.append(Array())
        pdf.Root.StructTreeRoot.ParentTreeNextKey = SEPARATOR_KEY + 1
        if rotate is not None:
            for page in pdf.pages:
                page.obj.Rotate = rotate
        pdf.save(result)
    return result


def parent_keys(root):
    nums = root.ParentTree.Nums
    return [int(nums[2 * i]) for i in range(len(nums) // 2)]


def test_separators_sit_between_tagged_pages_in_any_order(tmp_path):
    source = separator_source(tmp_path)
    before = source.read_bytes()
    output = tmp_path / "out.pdf"
    order = [(0, 90), (2, 0), (1, 0), (4, 270), (3, 180), (0, 0), (2, 90), (1, 270), (4, 0)]
    result = export_binder(spec(output, {"s": source}, [("s", index, turn) for index, turn in order]))
    text_pages = [i for i, (index, _) in enumerate(order) if index < 2]
    assert result["accessible"]["preservedExistingTree"]
    assert result["accessible"]["mcidCount"] == 8 * len(text_pages)
    assert source.read_bytes() == before

    with pikepdf.open(output) as pdf:
        root = pdf.Root.StructTreeRoot
        doc = root.K
        assert len(pdf.pages) == len(order)
        assert parent_keys(root) == text_pages
        assert root.ParentTreeNextKey == len(order)
        assert len(doc.K) == len(text_pages)
        for i, (page, (index, turn)) in enumerate(zip(pdf.pages, order, strict=True)):
            assert int(page.obj.get("/Rotate", 0)) == turn
            if i not in text_pages:
                assert "/StructParents" not in page.obj
                assert "/Annots" not in page.obj
                continue
            position = text_pages.index(i)
            assert page.obj.StructParents == i
            assert (b"First" if index == 0 else b"Second") in page.obj.Contents.read_bytes()
            owners, roles = {}, []
            check_element(doc.K[position], doc, page, str(pdf.Root.Lang), owners, roles)
            assert roles == [(EXPECTED_ROLES[m], m, "en-US") for m in range(8)]
            assert [o.objgen for o in root.ParentTree.Nums[2 * position + 1]] == [owners[m] for m in range(8)]
        assert b"/Artifact BMC" in pdf.pages[3].obj.Contents.read_bytes()
        assert "/Contents" not in pdf.pages[1].obj
        assert {int(p.obj.StructParents) for p in pdf.pages if "/StructParents" in p.obj} == set(text_pages)


@pytest.mark.parametrize("source_turn", [90, 270])
def test_source_rotate_and_binder_turns_apply_to_text_and_separators(tmp_path, source_turn):
    source = separator_source(tmp_path, rotate=source_turn)
    output = tmp_path / "turned.pdf"
    order = [(0, 0), (2, 90), (4, 180), (1, 270), (3, 90), (0, 270)]
    export_binder(spec(output, {"s": source}, [("s", index, turn) for index, turn in order]))
    with pikepdf.open(output) as pdf:
        assert [int(p.obj.Rotate) for p in pdf.pages] == [(source_turn + turn) % 360 for _, turn in order]
        assert parent_keys(pdf.Root.StructTreeRoot) == [0, 3, 5]
        assert [i for i, p in enumerate(pdf.pages) if "/StructParents" in p.obj] == [0, 3, 5]


def test_flattened_session_exports_tagged_pages_and_separators(tmp_path):
    source = separator_source(tmp_path)
    output = tmp_path / "flattened.pdf"
    export_spec = spec(output, {"s": source}, [("s", 0, 0), ("s", 4, 0), ("s", 1, 0), ("s", 2, 90)])
    result = export_binder({**export_spec, "session": {"version": 1, "pages": []}})
    assert result["flattened"] and result["session_bytes"] == 0
    assert result["accessible"]["preservedExistingTree"]
    with pikepdf.open(output) as pdf:
        assert session_store.is_flattened_copy(pdf)
        assert len(pdf.attachments) == 0
        assert parent_keys(pdf.Root.StructTreeRoot) == [0, 2]
        assert "/StructParents" not in pdf.pages[1].obj
        assert "/StructParents" not in pdf.pages[3].obj


def refuse_export(tmp_path, source, export_spec, message):
    destination = Path(export_spec["output"])
    prior = b"%PDF-existing-destination"
    destination.write_bytes(prior)
    before = source.read_bytes()
    with pytest.raises(AccessibleExportRefusal, match=message):
        export_binder(export_spec)
    assert destination.read_bytes() == prior
    assert source.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp.pdf")]


@pytest.mark.parametrize("extra, message", [
    ({"annotations": [dict(kind="tick", page="p0", nx=.5, ny=.5)]}, "marks, links"),
    ({"annotations": [dict(kind="tick", page="p0", nx=.5, ny=.5)], "flatten": False}, "marks, links"),
    ({"links": [dict(page="p0", target_page="p1", rect_n=[0, 0, .1, .1])]}, "marks, links"),
    ({"session": {"version": 1}, "flatten": False}, "marks, links"),
    ({"accessible_meta": {"tables": [dict(text="Trial Balance")]}}, "already have tags"),
])
def test_new_marks_are_refused_with_separators_and_destination_is_unchanged(tmp_path, extra, message):
    source = separator_source(tmp_path)
    export_spec = {**spec(tmp_path / "dest.pdf", {"s": source}, [("s", 0, 0), ("s", 4, 0)]), **extra}
    refuse_export(tmp_path, source, export_spec, message)


@pytest.mark.parametrize("fault, target, message", [
    ("unmarked-paint", 4, "non-artifact vector"),
    ("unmarked-text", 4, "unassociated text"),
    ("hidden-layer", 4, "marked content may carry only"),
    ("plain-span", 4, "marked content may carry only"),
    ("xobject", 2, "external content objects"),
    ("flattened-source", 0, "external content objects"),
    ("annotation", 2, "annotations"),
    ("unowned-mcid", 4, "do not agree"),
    ("bad-index", 4, "invalid or repeated MCID"),
    ("stale-owner", 2, "do not agree"),
    ("stale-parents", 3, "separator page"),
    ("bad-key", 3, "separator page"),
    ("shared-key", 3, "separator page"),
])
def test_hidden_content_and_stale_parents_in_separators_are_refused(tmp_path, fault, target, message):
    clean = separator_source(tmp_path)
    altered = tmp_path / "altered-separators.pdf"
    with pikepdf.open(clean) as pdf:
        tree = pdf.Root.StructTreeRoot
        sect = tree.K[0].K[0]
        stream = {
            "unmarked-paint": b"0 0 9 9 re f",
            "unmarked-text": b"BT (Hidden) Tj ET",
            "hidden-layer": b"/OC /Hidden BDC 0 0 9 9 re f EMC",
            "plain-span": b"/Span BMC EMC",
            "unowned-mcid": b"/P <</MCID 0>> BDC BT (x) Tj ET EMC",
            "bad-index": b"/P <</MCID -1>> BDC BT (x) Tj ET EMC",
        }.get(fault)
        if stream is not None:
            pdf.pages[4].obj.Contents = pdf.make_stream(stream)
        elif fault == "xobject":
            pdf.pages[2].obj.Resources.XObject = Dictionary()
        elif fault == "flattened-source":
            mark = pdf.make_stream(b"")
            mark.Type, mark.Subtype, mark.BBox = Name.XObject, Name.Form, Array([0, 0, 1, 1])
            pdf.pages[0].obj.Resources.XObject = Dictionary(WptM0=mark)
        elif fault == "annotation":
            pdf.pages[2].obj.Annots = Array([pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Text, Rect=Array([0, 0, 24, 24]), Contents=String("Private"),
            ))])
        elif fault == "stale-owner":
            sect.K.append(Dictionary(Type=Name.MCR, Pg=pdf.pages[2].obj, MCID=0))
        elif fault == "stale-parents":
            nums = tree.ParentTree.Nums
            nums[len(nums) - 1] = Array([sect.K[0]])
        elif fault == "bad-key":
            pdf.pages[3].obj.StructParents = -1
        elif fault == "shared-key":
            pdf.pages[2].obj.StructParents = SEPARATOR_KEY
        pdf.save(altered)
    export_spec = spec(tmp_path / "dest.pdf", {"s": altered}, [("s", 0, 0), ("s", target, 0)])
    refuse_export(tmp_path, altered, export_spec, message)


def assemble(source, indexes):
    entries = [dict(source="s", index=index) for index in indexes]
    occurrences = prepare_source_structure({"s": source}, entries)
    out = pikepdf.new()
    for index in indexes:
        out.add_pages_from(source, [index])
    return out, occurrences


def test_install_drops_separator_keys_and_leaves_no_dangling_parent_key(tmp_path):
    with pikepdf.open(separator_source(tmp_path)) as source:
        out, occurrences = assemble(source, [0, 2, 1, 4, 3])
        assert out.pages[4].obj.StructParents == SEPARATOR_KEY  # Copied with the source page.
        install_source_structure(out, occurrences)
        root = out.Root.StructTreeRoot
        assert parent_keys(root) == [0, 2]
        assert [i for i, p in enumerate(out.pages) if "/StructParents" in p.obj] == [0, 2]
        assert root.ParentTreeNextKey == 5
        assert len(root.K.K) == 2


@pytest.mark.parametrize("change, message", [
    ("lose-text", "no longer matches"),
    ("new-mark", "no longer matches"),
    ("mark-on-separator", "no longer matches"),
    ("unmarked-text", "unassociated text"),
    ("unmarked-paint", "non-artifact vector"),
    ("new-xobject", "external content objects"),
    ("new-annotation", "annotations"),
    ("extra-page", "added pages"),
])
def test_changed_output_fails_closed_before_the_tree_is_installed(tmp_path, change, message):
    with pikepdf.open(separator_source(tmp_path)) as source:
        out, occurrences = assemble(source, [0, 2, 1, 4])
        keys = [p.obj.get("/StructParents") for p in out.pages]
        if change == "lose-text":
            out.pages[0].obj.Contents = out.make_stream(b"")
        elif change == "new-mark":
            out.pages[0].contents_add(b"/P <</MCID 99>> BDC BT (x) Tj ET EMC\n")
        elif change == "mark-on-separator":
            out.pages[3].contents_add(b"/P <</MCID 0>> BDC BT (x) Tj ET EMC\n")
        elif change == "unmarked-text":
            out.pages[3].contents_add(b"BT (x) Tj ET\n")
        elif change == "unmarked-paint":
            out.pages[3].contents_add(b"0 0 5 5 re f\n")
        elif change == "new-xobject":
            out.pages[0].obj.Resources.XObject = Dictionary()
        elif change == "new-annotation":
            out.pages[1].obj.Annots = Array([Dictionary(
                Type=Name.Annot, Subtype=Name.Text, Rect=Array([0, 0, 1, 1]))])
        else:
            out.add_blank_page()
        with pytest.raises(AccessibleExportRefusal, match=message):
            install_source_structure(out, occurrences)
        assert "/StructTreeRoot" not in out.Root
        assert [p.obj.get("/StructParents") for p in list(out.pages)[:4]] == keys


@pytest.mark.parametrize("injected, message", [
    (b"BT (Injected) Tj ET\n", "unassociated text"),
    (b"/P <</MCID 99>> BDC BT (Injected) Tj ET EMC\n", "no longer matches"),
])
def test_export_refuses_content_changed_during_assembly(tmp_path, monkeypatch, injected, message):
    source = separator_source(tmp_path)
    original = binder_module.session_store.strip_embedded_session

    def tamper(pdf):
        original(pdf)
        pdf.pages[0].contents_add(injected)

    monkeypatch.setattr(binder_module.session_store, "strip_embedded_session", tamper)
    export_spec = spec(tmp_path / "dest.pdf", {"s": source}, [("s", 0, 0), ("s", 2, 0), ("s", 1, 0)])
    refuse_export(tmp_path, source, export_spec, message)


def test_all_separator_selection_is_refused(tmp_path):
    source = separator_source(tmp_path)
    export_spec = spec(tmp_path / "dest.pdf", {"s": source}, [("s", 2, 0), ("s", 4, 0)])
    refuse_export(tmp_path, source, export_spec, "no tagged text page")
