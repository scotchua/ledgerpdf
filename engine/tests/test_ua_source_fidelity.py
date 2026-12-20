"""Source-fidelity regressions for accessible export.

UA-BASE-01: whole BT..ET blocks share one MCID, so they are wrapped only when their text is
            already in reading order and contiguous in it.
UA-BASE-02: a source catalog's declared /Lang survives a fresh accessible binder.
UA-BASE-03: the direct structural audit requires exactly one owner reference per page MCID.
"""

from __future__ import annotations

from collections import defaultdict
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import ImageChops
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.accessible_export import (
    AccessibleExportRefusal,
    _decode_pdf_string,
    _extract_tounicode_map,
    _simple_encoding_table,
    apply_accessible_tagging,
    validate_pdfua_structural,
)
from workpaper_engine.binder import export_binder

FONT_PATH = Path(__file__).resolve().parents[2] / "tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf"
FONT_NAME = "UaSourceFidelityFont"


def _font() -> str:
    if FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT_NAME, str(FONT_PATH)))
    return FONT_NAME


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------

def _make_blocks(path: Path, blocks: list[list[tuple[float, float, str]]], size: float = 11) -> Path:
    """One BT..ET per block; runs inside a block are painted in the order listed."""
    font = _font()
    drawing = canvas.Canvas(str(path), pagesize=letter, initialFontName=font,
                            initialFontSize=size, pageCompression=0)
    for block in blocks:
        text = drawing.beginText()
        text.setFont(font, size)
        for x, y, content in block:
            text.setTextOrigin(x, y)
            text.textOut(content)
        drawing.drawText(text)
    drawing.save()
    return path


def _make_lines(path: Path, lines: list[tuple[float, float, str]]) -> Path:
    """One BT..ET per line (ordinary drawString output)."""
    return _make_blocks(path, [[line] for line in lines])


def _set_language(path: Path, lang: str | None) -> Path:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        if lang is None:
            if "/Lang" in pdf.Root:
                del pdf.Root["/Lang"]
        else:
            pdf.Root[Name("/Lang")] = pikepdf.String(lang)
        pdf.save(path)
    return path


def _tag(source: Path, target: Path, **kwargs) -> dict:
    with pikepdf.open(source) as pdf:
        info = apply_accessible_tagging(pdf, title="Fidelity Fixture", **kwargs)
        pdf.save(target)
    return info


# --------------------------------------------------------------------------------------------
# Observation helpers (independent of the tagging code under test)
# --------------------------------------------------------------------------------------------

def _mcid_texts(page: pikepdf.Page) -> dict[int, list[str]]:
    """Decoded text painted inside each MCID sequence, in stream order."""
    resources = page.obj.Resources
    fonts = resources.Font
    texts: dict[int, list[str]] = defaultdict(list)
    stack: list[int | None] = []
    current = None
    for operands, operator in pikepdf.parse_content_stream(page):
        op = str(operator)
        if op == "Tf":
            current = str(operands[0])
        elif op == "BDC":
            props = operands[1]
            stack.append(int(props["/MCID"]) if "/MCID" in props else None)
        elif op == "BMC":
            stack.append(None)
        elif op == "EMC":
            stack.pop()
        elif op in ("Tj", "TJ") and stack and stack[-1] is not None:
            font = fonts[current]
            cmap, code_len = _extract_tounicode_map(font)
            table = _simple_encoding_table(font)
            strings = (
                [item for item in operands[0] if isinstance(item, pikepdf.String)]
                if op == "TJ" else [operands[-1]]
            )
            for string in strings:
                texts[stack[-1]].append(_decode_pdf_string(bytes(string), font, cmap, code_len, table)[0])
    assert not stack
    return texts


def _structure_mcids(pdf: pikepdf.Pdf) -> list[int]:
    """Every MCID in document structure order (page 1 only fixtures)."""
    order: list[int] = []

    def walk(node) -> None:
        kids = node.get("/K")
        items = list(kids) if isinstance(kids, Array) else ([] if kids is None else [kids])
        for item in items:
            if isinstance(item, int) and not isinstance(item, bool):
                order.append(int(item))
            elif isinstance(item, Dictionary):
                if item.get("/Type") == Name("/MCR"):
                    order.append(int(item["/MCID"]))
                elif item.get("/Type") != Name("/OBJR"):
                    walk(item)

    walk(pdf.Root.StructTreeRoot)
    return order


def _structure_text(path: Path) -> list[str]:
    """The text a structure-order reader selects, one entry per MCID."""
    with pikepdf.open(path) as pdf:
        texts = _mcid_texts(pdf.pages[0])
        order = _structure_mcids(pdf)
        stream_mcids = sorted(texts)
    assert sorted(order) == stream_mcids, "every MCID must have exactly one structure reference"
    return [" ".join(texts[m]) for m in order]


def _paint_stream(path: Path) -> bytes:
    """The page's painting instructions with only the marked-content wrappers removed."""
    with pikepdf.open(path) as pdf:
        kept = [
            (list(operands), operator)
            for operands, operator in pikepdf.parse_content_stream(pdf.pages[0])
            if str(operator) not in ("BDC", "EMC")
        ]
        return pikepdf.unparse_content_stream(kept)


def _render(path: Path):
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[0]
        try:
            return page.render(scale=1.5).to_pil().convert("RGB")
        finally:
            page.close()
    finally:
        doc.close()


def _assert_visible_output_unchanged(source: Path, tagged: Path) -> None:
    assert _paint_stream(source) == _paint_stream(tagged)
    assert ImageChops.difference(_render(source), _render(tagged)).getbbox() is None


# --------------------------------------------------------------------------------------------
# UA-BASE-01: whole-block tagging versus reading order
# --------------------------------------------------------------------------------------------

def test_block_painted_lower_line_first_is_read_top_to_bottom(tmp_path):
    source = _make_blocks(tmp_path / "source.pdf", [[(72, 600, "Lower line"), (72, 612, "Upper line")]])
    tagged = tmp_path / "tagged.pdf"
    info = _tag(source, tagged)

    assert info["mcidCount"] == 2
    assert _structure_text(tagged) == ["Upper line", "Lower line"]
    _assert_visible_output_unchanged(source, tagged)
    assert validate_pdfua_structural(tagged.read_bytes())["passed"] is True


def test_interleaved_blocks_are_read_in_visual_order(tmp_path):
    source = _make_blocks(tmp_path / "source.pdf", [
        [(72, 700, "Alpha one"), (72, 676, "Alpha two")],
        [(72, 688, "Bravo one"), (72, 664, "Bravo two")],
    ])
    tagged = tmp_path / "tagged.pdf"
    info = _tag(source, tagged)

    assert info["mcidCount"] == 4
    assert _structure_text(tagged) == ["Alpha one", "Bravo one", "Alpha two", "Bravo two"]
    _assert_visible_output_unchanged(source, tagged)
    assert validate_pdfua_structural(tagged.read_bytes())["passed"] is True


def test_block_in_reading_order_keeps_one_marked_sequence(tmp_path):
    source = _make_blocks(tmp_path / "source.pdf", [
        [(72, 612, "First line"), (72, 600, "Second line")],
        [(72, 588, "Third line")],
    ])
    tagged = tmp_path / "tagged.pdf"
    info = _tag(source, tagged)

    assert info["mcidCount"] == 2
    assert _structure_text(tagged) == ["First line Second line", "Third line"]
    _assert_visible_output_unchanged(source, tagged)
    assert validate_pdfua_structural(tagged.read_bytes())["passed"] is True


def test_separate_blocks_painted_out_of_order_are_read_top_to_bottom(tmp_path):
    source = _make_lines(tmp_path / "source.pdf", [(72, 588, "Bottom"), (72, 612, "Top"), (72, 600, "Middle")])
    tagged = tmp_path / "tagged.pdf"
    _tag(source, tagged)

    assert _structure_text(tagged) == ["Top", "Middle", "Bottom"]
    _assert_visible_output_unchanged(source, tagged)


# --------------------------------------------------------------------------------------------
# UA-BASE-02: declared language
# --------------------------------------------------------------------------------------------

def _spec(output: Path, sources: dict[str, Path], order: list[tuple[str, int]], **meta) -> dict:
    return {
        "sources": {key: str(path) for key, path in sources.items()},
        "pages": [{"id": f"p{i}", "source": key, "index": index} for i, (key, index) in enumerate(order)],
        "flatten": True,
        "accessible": True,
        "accessible_meta": {"title": "Language Fixture", **meta},
        "output": str(output),
    }


def _document(pdf: pikepdf.Pdf):
    kids = pdf.Root.StructTreeRoot.K
    return kids[0] if isinstance(kids, Array) else kids


def _languages(path: Path) -> tuple[str, str, list[str]]:
    """(catalog /Lang, Document element language, effective language of each page section)."""
    with pikepdf.open(path) as pdf:
        root_lang = str(pdf.Root.Lang)
        doc = _document(pdf)
        doc_lang = str(doc.get("/Lang", root_lang))
        pages = [str(sect.get("/Lang", doc_lang)) for sect in doc.K]
        xmp = bytes(pdf.Root.Metadata.read_bytes()).decode("utf-8")
    assert f"<rdf:li>{root_lang}</rdf:li>" in xmp
    return root_lang, doc_lang, pages


def _language_source(tmp_path: Path, name: str, lang: str | None, text: str) -> Path:
    return _set_language(_make_lines(tmp_path / f"{name}.pdf", [(72, 700, text)]), lang)


def test_single_input_keeps_declared_language(tmp_path):
    source = _language_source(tmp_path, "french", "fr-FR", "Bilan")
    output = tmp_path / "out.pdf"
    export_binder(_spec(output, {"A": source}, [("A", 0)]))

    assert _languages(output) == ("fr-FR", "fr-FR", ["fr-FR"])
    assert validate_pdfua_structural(output.read_bytes())["passed"] is True


def test_undeclared_language_still_defaults(tmp_path):
    source = _language_source(tmp_path, "plain", None, "Balance")
    output = tmp_path / "out.pdf"
    export_binder(_spec(output, {"A": source}, [("A", 0)]))

    assert _languages(output) == ("en-US", "en-US", ["en-US"])


def test_unusable_declared_language_is_not_copied(tmp_path):
    source = _language_source(tmp_path, "odd", "not a tag!", "Balance")
    output = tmp_path / "out.pdf"
    export_binder(_spec(output, {"A": source}, [("A", 0)]))

    assert _languages(output) == ("en-US", "en-US", ["en-US"])


def test_explicit_language_overrides_the_source(tmp_path):
    french = _language_source(tmp_path, "french", "fr-FR", "Bilan")
    german = _language_source(tmp_path, "german", "de-DE", "Bilanz")
    output = tmp_path / "out.pdf"
    export_binder(_spec(output, {"F": french, "G": german}, [("F", 0), ("G", 0)], lang="es-MX"))

    assert _languages(output) == ("es-MX", "es-MX", ["es-MX", "es-MX"])


def test_mixed_languages_follow_reordered_and_repeated_pages(tmp_path):
    french = _language_source(tmp_path, "french", "fr-FR", "Bilan")
    german = _language_source(tmp_path, "german", "de-DE", "Bilanz")
    plain = _language_source(tmp_path, "plain", None, "Balance")
    output = tmp_path / "out.pdf"
    order = [("G", 0), ("F", 0), ("G", 0), ("P", 0), ("F", 0)]
    export_binder(_spec(output, {"F": french, "G": german, "P": plain}, order))

    assert _languages(output) == (
        "de-DE", "de-DE", ["de-DE", "fr-FR", "de-DE", "en-US", "fr-FR"],
    )
    assert validate_pdfua_structural(output.read_bytes())["passed"] is True

    reversed_output = tmp_path / "reversed.pdf"
    export_binder(_spec(reversed_output, {"F": french, "G": german}, [("F", 0), ("G", 0)]))
    assert _languages(reversed_output) == ("fr-FR", "fr-FR", ["fr-FR", "de-DE"])


def test_existing_tags_keep_their_language(tmp_path):
    raw = _make_lines(tmp_path / "raw.pdf", [(72, 700, "Bilan")])
    tagged = tmp_path / "tagged.pdf"
    _tag(raw, tagged, lang="fr-CA")
    output = tmp_path / "out.pdf"
    result = export_binder(_spec(output, {"A": tagged}, [("A", 0)]))

    assert result["accessible"]["preservedExistingTree"] is True
    root_lang, doc_lang, _ = _languages(output)
    assert (root_lang, doc_lang) == ("fr-CA", "fr-CA")


# --------------------------------------------------------------------------------------------
# UA-BASE-03: exactly one owner reference per page MCID
# --------------------------------------------------------------------------------------------

def _two_paragraph_source(tmp_path: Path) -> Path:
    return _make_lines(tmp_path / "source.pdf", [(72, 700, "First paragraph"), (72, 500, "Second paragraph")])


def _mutated(source: Path, mutate) -> bytes:
    """Tag `source`, apply `mutate(first_p, second_p, sect, doc, pdf)`, return the saved bytes."""
    with pikepdf.open(source) as pdf:
        apply_accessible_tagging(pdf, title="Fidelity Fixture")
        doc = _document(pdf)
        sect = doc.K[0]
        first, second = sect.K
        mutate(first, second, sect, doc, pdf)
        buffer = BytesIO()
        pdf.save(buffer)
    return buffer.getvalue()


def _repeat_in_same_element(first, second, sect, doc, pdf):
    first.K = Array([0, 0])


def _repeat_as_reference_in_same_element(first, second, sect, doc, pdf):
    first.K = Array([0, Dictionary(Type=Name("/MCR"), Pg=pdf.pages[0].obj, MCID=0)])


def _claimed_by_two_elements(first, second, sect, doc, pdf):
    second.K = Array([0, 1])


def _claimed_by_two_elements_as_reference(first, second, sect, doc, pdf):
    second.K = Array([1, Dictionary(Type=Name("/MCR"), Pg=pdf.pages[0].obj, MCID=0)])


def _wrong_parent(first, second, sect, doc, pdf):
    first.P = doc


def _shared_element(first, second, sect, doc, pdf):
    doc.K.append(first)


FAULTS = [
    _repeat_in_same_element,
    _repeat_as_reference_in_same_element,
    _claimed_by_two_elements,
    _claimed_by_two_elements_as_reference,
    _wrong_parent,
    _shared_element,
]


def test_untouched_tagging_passes_direct_validation_and_preservation(tmp_path):
    source = _two_paragraph_source(tmp_path)
    tagged = tmp_path / "tagged.pdf"
    _tag(source, tagged)

    assert validate_pdfua_structural(tagged.read_bytes())["passed"] is True
    with pikepdf.open(tagged) as pdf:
        assert apply_accessible_tagging(pdf, title="Fidelity Fixture")["preservedExistingTree"] is True


@pytest.mark.parametrize("fault", FAULTS, ids=lambda f: f.__name__.lstrip("_"))
def test_direct_validation_rejects_ambiguous_owners(tmp_path, fault):
    data = _mutated(_two_paragraph_source(tmp_path), fault)
    report = validate_pdfua_structural(data)

    assert report["passed"] is False
    consistency = next(c for c in report["checks"] if c["rule"] == "mcid_parent_tree_consistent")
    assert consistency["passed"] is False


@pytest.mark.parametrize("fault", FAULTS, ids=lambda f: f.__name__.lstrip("_"))
def test_preservation_refuses_ambiguous_owners(tmp_path, fault):
    data = _mutated(_two_paragraph_source(tmp_path), fault)
    with pikepdf.open(BytesIO(data)) as pdf:
        with pytest.raises(AccessibleExportRefusal) as caught:
            apply_accessible_tagging(pdf, title="Fidelity Fixture")
    assert caught.value.code == "INVALID_EXISTING_STRUCTURE"


@pytest.mark.parametrize("fault", [
    _repeat_in_same_element, _repeat_as_reference_in_same_element,
    _claimed_by_two_elements, _claimed_by_two_elements_as_reference,
], ids=lambda f: f.__name__.lstrip("_"))
def test_binder_refuses_and_keeps_the_prior_destination(tmp_path, fault):
    altered = tmp_path / "altered.pdf"
    altered.write_bytes(_mutated(_two_paragraph_source(tmp_path), fault))
    output = tmp_path / "out.pdf"
    output.write_bytes(b"prior good destination")

    with pytest.raises(AccessibleExportRefusal):
        export_binder(_spec(output, {"A": altered}, [("A", 0)]))

    assert output.read_bytes() == b"prior good destination"
    assert not list(tmp_path.glob(".out.pdf.*"))
