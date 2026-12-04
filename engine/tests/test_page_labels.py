"""Native PDF label trees are resolved and written without touching page bytes."""

import pikepdf
import pypdfium2 as pdfium
import pytest
from pikepdf import Dictionary, Name, NumberTree, String

from workpaper_engine.page_labels import explicit_page_labels, write_page_labels
from workpaper_engine.probe import probe_pdf
from workpaper_engine.binder import export_binder


def test_native_ranges_match_independent_pdfium_reader(tmp_path):
    source = tmp_path / "ranges.pdf"
    with pikepdf.new() as pdf:
        for _ in range(7):
            pdf.add_blank_page()
        tree = NumberTree.new(pdf)
        pdf.Root.PageLabels = tree.obj
        tree[0] = Dictionary(S=Name.r)
        tree[2] = Dictionary(P=String("重複"))
        tree[4] = Dictionary(S=Name.D, P=String("Σ-"), St=7)
        tree[5] = Dictionary(S=Name.A, St=26)
        assert explicit_page_labels(pdf) == {
            0: "i", 1: "ii", 2: "重複", 3: "重複", 4: "Σ-7", 5: "Z", 6: "AA"
        }
        pdf.save(source)
    with pdfium.PdfDocument(source) as reader:
        assert [reader.get_page_label(i) for i in range(7)] == [
            "i", "ii", "重複", "重複", "Σ-7", "Z", "AA"
        ]


def test_exact_written_labels_include_duplicates_unicode_and_physical_fallback(tmp_path):
    output = tmp_path / "exact.pdf"
    labels = ["i", "2", "重複", "重複", "5", "WP-0007"]
    with pikepdf.new() as pdf:
        for _ in labels:
            pdf.add_blank_page()
        write_page_labels(pdf, labels)
        pdf.save(output)
    with pikepdf.open(output) as pdf:
        assert explicit_page_labels(pdf) == dict(enumerate(labels))
        assert list(NumberTree(pdf.Root.PageLabels)) == list(range(len(labels)))
    with pdfium.PdfDocument(output) as reader:
        assert [reader.get_page_label(i) for i in range(len(labels))] == labels


def test_unlabeled_pdf_has_no_explicit_labels():
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        assert explicit_page_labels(pdf) == {}
        with pytest.raises(ValueError, match="page count"):
            write_page_labels(pdf, [])


def test_empty_optional_label_tree_warns_and_preserves_pages():
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        pdf.Root.PageLabels = NumberTree.new(pdf).obj
        warnings = []
        assert explicit_page_labels(pdf, warnings) == {}
        assert warnings and "physical binder numbers" in warnings[0]
        assert len(pdf.pages) == 1


def test_unusable_label_ranges_warn_but_all_pages_still_import_and_export(tmp_path):
    source = tmp_path / "ordinary-metadata-issues.pdf"
    output = tmp_path / "binder.pdf"
    with pikepdf.new() as pdf:
        for _ in range(5):
            pdf.add_blank_page()
        tree = NumberTree.new(pdf)
        pdf.Root.PageLabels = tree.obj
        tree[0] = Dictionary(S=Name.Foo)  # unsupported style
        tree[1] = Dictionary(S=Name.D, St=0)  # invalid start
        tree[2] = Dictionary(S=Name.A, St=26625)  # exceeds the display-label cap
        tree[3] = 7  # not a page-label dictionary
        tree[4] = Dictionary(S=Name.r)  # a later valid range is still useful
        pdf.save(source)
    info = probe_pdf(str(source))
    assert info["n_pages"] == 5
    assert [page.get("source_label") for page in info["pages"]] == [None, None, None, None, "i"]
    assert len(info["warnings"]) == 4
    spec = {
        "sources": {"a": str(source)},
        "pages": [{"id": f"p{i}", "source": "a", "index": i,
                   **({"label": page["source_label"]} if "source_label" in page else {})}
                  for i, page in enumerate(info["pages"])],
        "annotations": [], "bookmarks": [], "output": str(output),
    }
    export_binder(spec)
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 5
    with pdfium.PdfDocument(output) as reader:
        assert [reader.get_page_label(i) for i in range(5)] == ["1", "2", "3", "4", "i"]
