"""Whole-page section discovery never guesses at an incomplete PDF outline."""
from __future__ import annotations

from hashlib import sha256

import pikepdf
from pikepdf import Array, Name, OutlineItem
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.extract_pages import extract_info, extract_selection
from workpaper_engine.extract_navigation import read_navigation
from workpaper_engine.extract_bookmark_sections import bookmark_sections
import workpaper_engine.extract_bookmark_sections as discovery
from workpaper_engine.binder import export_binder


def _source(path, pages=6):
    canvas = Canvas(str(path), pagesize=(400, 500), invariant=1)
    for index in range(pages):
        canvas.drawString(40, 450, f"Synthetic source page {index + 1}")
        canvas.showPage()
    canvas.save()


def _outline(path, starts=(1, 3, 5), *, titles=("Duplicate", "Duplicate", "End"),
             child_pages=(2, 3, 5), modes=(Name.Fit, Name.FitB, Name.Fit)):
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        with pdf.open_outline() as tree:
            tree.root.clear()
            for index, (page, title, child_page, mode) in enumerate(zip(starts, titles, child_pages, modes)):
                parent = OutlineItem(title, Array([pdf.pages[page].obj, mode]))
                parent.children.append(OutlineItem(f"Child {index}",
                    Array([pdf.pages[child_page].obj, Name.XYZ, 20, 300, None])))
                tree.root.append(parent)
        pdf.save(path)


def test_complete_ranges_duplicate_titles_leading_prefix_and_source_binding(tmp_path):
    path = tmp_path / "ordinary.pdf"
    _source(path)
    _outline(path)
    before = path.read_bytes()
    info = extract_info({"path": str(path)})
    assert path.read_bytes() == before and info["source_sha256"] == sha256(before).hexdigest()
    assert info["bookmark_sections_status"] == "available"
    assert [(row["ordinal"], row["title"], row["first_page"], row["last_page"])
            for row in info["bookmark_sections"]] == [
        (1, "Duplicate", 2, 3), (2, "Duplicate", 4, 5), (3, "End", 6, 6)]
    ids = [row["section_id"] for row in info["bookmark_sections"]]
    assert len(set(ids)) == 3 and all(len(value) == 64 and value == value.lower() for value in ids)
    with pikepdf.open(path) as pdf:
        plan = read_navigation(pdf, [1, 2])
        assert plan.bookmarks[0].title == "Duplicate"
        assert plan.bookmarks[0].children[0].destination.page == 1
    preview = extract_selection({"path": str(path), "source_sha256": info["source_sha256"],
                                 "page_indices": [1, 2]}, apply=False)
    assert preview["page_indices"] == [1, 2]
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.Root.Producer = pikepdf.String("synthetic revision")
        pdf.save(path)
    changed = extract_info({"path": str(path)})
    assert changed["bookmark_sections_status"] == "available"
    assert [row["section_id"] for row in changed["bookmark_sections"]] != ids
    assert changed["source_sha256"] != info["source_sha256"]
    try:
        extract_selection({"path": str(path), "source_sha256": info["source_sha256"],
                           "page_indices": [1, 2]}, apply=False)
    except ValueError as error:
        assert "EXTRACT_SOURCE_CHANGED" in str(error)
    else:
        raise AssertionError("A stale source revision was extracted")


def test_absent_outline_is_none(tmp_path):
    path = tmp_path / "plain.pdf"
    _source(path)
    info = extract_info({"path": str(path)})
    assert info["bookmark_sections_status"] == "none"
    assert "bookmark_sections" not in info


@pytest.mark.parametrize("action", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_integer_local_page_operand_never_establishes_a_section_boundary(tmp_path, action, nested):
    path = tmp_path / "integer-page.pdf"
    _source(path)
    _outline(path)
    for valid in (True, False):
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            node = pdf.Root.Outlines.First.First if nested else pdf.Root.Outlines.First
            index = 2 if nested else 1
            destination = Array([pdf.pages[index].obj if valid else index, Name.Fit])
            if action:
                if Name.Dest in node:
                    del node.Dest
                node.A = pikepdf.Dictionary(S=Name.GoTo, D=destination)
            else:
                node.Dest = destination
            pdf.save(path)
        info = extract_info({"path": str(path)})
        assert info["bookmark_sections_status"] == ("available" if valid else "ambiguous")
        assert ("bookmark_sections" in info) == valid


def test_manual_info_survives_optional_outline_read_failure(tmp_path, monkeypatch):
    path = tmp_path / "outline-unavailable.pdf"
    _source(path)
    def unavailable(_pdf):
        raise pikepdf.DeletedObjectError("outline object unavailable")
    monkeypatch.setattr(discovery, "_read", unavailable)
    info = extract_info({"path": str(path)})
    assert info["page_count"] == 6
    assert info["bookmark_sections_status"] == "ambiguous"


def test_ambiguous_top_level_order_same_page_midpage_and_displaced_child(tmp_path):
    cases = [
        ((3, 1, 5), (3, 1, 5), (Name.Fit, Name.Fit, Name.Fit)),
        ((1, 1, 5), (1, 1, 5), (Name.Fit, Name.Fit, Name.Fit)),
        ((1, 3, 5), (3, 3, 5), (Name.Fit, Name.Fit, Name.Fit)),
        ((1, 3, 5), (2, 3, 5), (Name.XYZ, Name.Fit, Name.Fit)),
        ((1, 3, 5), (2, 3, 5), (Name.FitH, Name.Fit, Name.Fit)),
        ((1, 3, 5), (2, 3, 5), (Name.FitR, Name.Fit, Name.Fit)),
    ]
    for index, (starts, children, modes) in enumerate(cases):
        path = tmp_path / f"ambiguous-{index}.pdf"
        _source(path)
        if modes[0] in (Name.XYZ, Name.FitH, Name.FitR):
            with pikepdf.open(path, allow_overwriting_input=True) as pdf:
                with pdf.open_outline() as tree:
                    tree.root.clear()
                    first = (Array([pdf.pages[1].obj, Name.XYZ, 25, 250, None])
                             if modes[0] == Name.XYZ else
                             Array([pdf.pages[1].obj, Name.FitH, 250])
                             if modes[0] == Name.FitH else
                             Array([pdf.pages[1].obj, Name.FitR, 10, 100, 190, 300]))
                    tree.root.extend([OutlineItem("Mid-page", first),
                                      OutlineItem("Following", Array([pdf.pages[3].obj, Name.Fit]))])
                pdf.save(path)
        else:
            _outline(path, starts=starts, child_pages=children, modes=modes)
        info = extract_info({"path": str(path)})
        assert info["bookmark_sections_status"] == "ambiguous", index
        assert "bookmark_sections" not in info


def test_overlimit_range_remains_visible_but_not_a_valid_extract_selection(tmp_path):
    path = tmp_path / "long.pdf"
    _source(path, pages=103)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        with pdf.open_outline() as tree:
            tree.root.clear()
            tree.root.extend([
                OutlineItem("Long section", Array([pdf.pages[0].obj, Name.Fit])),
                OutlineItem("Short section", Array([pdf.pages[102].obj, Name.Fit]))])
        pdf.save(path)
    info = extract_info({"path": str(path)})
    assert info["bookmark_sections_status"] == "available"
    assert [(item["first_page"], item["last_page"]) for item in info["bookmark_sections"]] == [(1, 102), (103, 103)]
    try:
        extract_selection({"path": str(path), "source_sha256": info["source_sha256"],
                           "page_indices": list(range(102))}, apply=False)
    except ValueError as error:
        assert "EXTRACT_INVALID_PAGES" in str(error)
    else:
        raise AssertionError("A 102-page range bypassed the 100-page extraction limit")


def test_unresolved_action_cycle_and_bound_are_all_ambiguous(tmp_path, monkeypatch):
    path = tmp_path / "ordinary.pdf"
    _source(path)
    _outline(path)
    with pikepdf.open(path) as pdf:
        root = pdf.Root.Outlines
        first = root.First
        last = root.Last
        last.Next = first
        assert bookmark_sections(pdf, sha256(path.read_bytes()).hexdigest()) == {
            "bookmark_sections_status": "ambiguous"}
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.Root.Outlines.First.Dest = Name("/MissingSection")
        pdf.save(path)
    info = extract_info({"path": str(path)})
    assert info["bookmark_sections_status"] == "ambiguous"
    assert "bookmark_sections" not in info
    _outline(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        first = pdf.Root.Outlines.First
        first.A = pikepdf.Dictionary(S=Name.URI, URI=pikepdf.String("https://example.invalid"))
        del first[Name.Dest]
        pdf.save(path)
    assert extract_info({"path": str(path)})["bookmark_sections_status"] == "ambiguous"
    _outline(path)
    monkeypatch.setattr(discovery, "MAX_BOOKMARKS", 3)
    assert extract_info({"path": str(path)})["bookmark_sections_status"] == "ambiguous"


def test_actual_ledgerpdf_flattened_outline_uses_whole_page_destinations(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "recipient.pdf"
    _source(source)
    pages = [{"id": f"pg_{index}", "source": "original", "index": index}
             for index in range(6)]
    export_binder({"sources": {"original": str(source)}, "pages": pages,
                   "bookmarks": [
                       {"title": "First section", "page": "pg_0", "children": [
                           {"title": "Detail", "page": "pg_1", "children": []}]},
                       {"title": "Second section", "page": "pg_3", "children": []}],
                   "annotations": [], "links": [], "flatten": True,
                   "output": str(output)})
    info = extract_info({"path": str(output)})
    assert info["bookmark_sections_status"] == "available"
    assert [(row["first_page"], row["last_page"]) for row in info["bookmark_sections"]] == [(1, 3), (4, 6)]
    with pikepdf.open(output) as pdf:
        plan = read_navigation(pdf, [0, 1, 2])
        assert plan.bookmarks[0].title == "First section"


def test_section_selection_binds_range_and_preview_token(tmp_path):
    path = tmp_path / "sections.pdf"
    _source(path)
    _outline(path)
    info = extract_info({"path": str(path)})
    section_id = info["bookmark_sections"][0]["section_id"]
    base = {"path": str(path), "source_sha256": info["source_sha256"],
            "page_indices": [1, 2]}
    manual = extract_selection(base, apply=False)
    section = extract_selection({**base, "section_id": section_id}, apply=False)
    assert manual["preview_id"] != section["preview_id"]
    assert manual["preview_id"] == sha256(
        ('["extract-v1","' + info["source_sha256"] + '",[1,2]]').encode()).hexdigest()

    for request, token in (({**base, "section_id": section_id}, manual["preview_id"]),
                           (base, section["preview_id"])):
        output = tmp_path / f"replay-{len(list(tmp_path.glob('replay-*')))}.pdf"
        with pytest.raises(ValueError, match="EXTRACT_SOURCE_CHANGED"):
            extract_selection({**request, "preview_id": token,
                               "output_path": str(output)}, apply=True)
        assert not output.exists()

    for wrong in ({**base, "page_indices": [1], "section_id": section_id},
                  {**base, "page_indices": [0, 1], "section_id": section_id}):
        with pytest.raises(ValueError, match="EXTRACT_INVALID_PAGES"):
            extract_selection(wrong, apply=False)
    with pytest.raises(ValueError, match="EXTRACT_SOURCE_CHANGED"):
        extract_selection({**base, "section_id": "F" * 64}, apply=False)

    output = tmp_path / "selected.pdf"
    applied = extract_selection({**base, "section_id": section_id,
                                 "preview_id": section["preview_id"],
                                 "output_path": str(output)}, apply=True)
    assert output.exists() and applied["preview_id"] == section["preview_id"]
    assert applied["page_indices"] == [1, 2]

    other = tmp_path / "other.pdf"
    _source(other)
    _outline(other)
    with pikepdf.open(other, allow_overwriting_input=True) as pdf:
        pdf.Root.Producer = pikepdf.String("different source")
        pdf.save(other)
    other_info = extract_info({"path": str(other)})
    assert other_info["source_sha256"] != info["source_sha256"]
    with pytest.raises(ValueError, match="EXTRACT_SOURCE_CHANGED"):
        extract_selection({**base, "section_id": other_info["bookmark_sections"][0]["section_id"]},
                          apply=False)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.Root.Producer = pikepdf.String("new revision")
        pdf.save(path)
    revised = extract_info({"path": str(path)})
    with pytest.raises(ValueError, match="EXTRACT_SOURCE_CHANGED"):
        extract_selection({**base, "source_sha256": revised["source_sha256"],
                           "section_id": section_id}, apply=False)


def test_ambiguous_outline_still_allows_manual_pages(tmp_path):
    path = tmp_path / "midpage.pdf"
    _source(path)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        with pdf.open_outline() as tree:
            tree.root.extend([OutlineItem("Mid-page", Array([pdf.pages[1].obj, Name.XYZ, 25, 250, None])),
                              OutlineItem("Following", Array([pdf.pages[3].obj, Name.Fit]))])
        pdf.save(path)
    info = extract_info({"path": str(path)})
    assert info["bookmark_sections_status"] == "ambiguous"
    request = {"path": str(path), "source_sha256": info["source_sha256"], "page_indices": [1, 2]}
    preview = extract_selection(request, apply=False)
    output = tmp_path / "manual.pdf"
    result = extract_selection({**request, "preview_id": preview["preview_id"],
                                "output_path": str(output)}, apply=True)
    assert output.exists() and result["preview_id"] == preview["preview_id"]
