"""Review history requires a uniquely placed indirect parent annotation."""

from hashlib import sha256

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest

from workpaper_engine.comment_status_copy import (
    CommentStatusRefusal,
    read_comment_statuses,
    set_comment_status_copy,
)
from workpaper_engine.source_comments import _identity


def _save_fixture(path, placement, *, review_reply=False):
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page()
        other = pdf.add_blank_page()
        parent = pdf.make_indirect(Dictionary(
            Type=Name.Annot,
            Subtype=Name.Text,
            Rect=Array([20, 30, 40, 50]),
            Contents="Review this note",
            NM="fixture-note",
            P=page.obj,
        ))
        page.Annots = Array([] if placement in {"missing", "unplaced"} else [parent])
        if placement == "same page":
            page.Annots.append(parent)
        if placement == "other page":
            other.Annots = Array([parent])
        if review_reply:
            reply = pdf.make_indirect(Dictionary(
                Type=Name.Annot,
                Subtype=Name.Text,
                Rect=Array([20, 30, 40, 50]),
                StateModel="Review",
                State="Accepted",
                RT=Name.R,
                P=page.obj,
            ))
            if placement != "missing":
                reply.IRT = parent
            page.Annots.append(reply)
        pdf.save(path)


@pytest.mark.parametrize("placement", ["same page", "other page", "unique"])
@pytest.mark.parametrize("selector", ["parent_id", "parent_name"])
def test_write_requires_unique_placement(tmp_path, placement, selector):
    source = tmp_path / "source.pdf"
    output = tmp_path / "reviewed.pdf"
    _save_fixture(source, placement)
    source_bytes = source.read_bytes()
    with pikepdf.open(source) as pdf:
        first_id = _identity(sha256(source_bytes).hexdigest(), 0, 0, pdf.pages[0].Annots[0].objgen)
    command = {
        "path": str(source),
        "output_path": str(output),
        "page_index": 0,
        "status": "Accepted",
        selector: first_id if selector == "parent_id" else "fixture-note",
    }
    if placement == "unique":
        set_comment_status_copy(command)
        result = read_comment_statuses({"path": str(output)})
        assert result["latestStatusByParent"] == {"fixture-note": "Accepted"}
        entry, = result["historyByParent"]["fixture-note"]
        assert (entry["parentPageIndex"], entry["parentSlot"]) == (0, 0)
    else:
        with pytest.raises(CommentStatusRefusal, match="STATUS_PARENT_NOT_FOUND"):
            set_comment_status_copy(command)
        assert not output.exists()
    assert source.read_bytes() == source_bytes


@pytest.mark.parametrize(
    ("placement", "error"),
    [
        ("missing", "STATUS_PARENT_NOT_FOUND: .*no indirect parent"),
        ("unplaced", "STATUS_PARENT_NOT_FOUND: .*parent is absent"),
        ("same page", "STATUS_PARENT_AMBIGUOUS: .*parent occurs in multiple"),
        ("other page", "STATUS_PARENT_AMBIGUOUS: .*parent occurs in multiple"),
    ],
)
def test_read_reports_existing_review_reply_with_invalid_placement(tmp_path, placement, error):
    source = tmp_path / "existing.pdf"
    _save_fixture(source, placement, review_reply=True)
    source_bytes = source.read_bytes()
    with pytest.raises(CommentStatusRefusal, match=error):
        read_comment_statuses({"path": str(source)})
    assert source.read_bytes() == source_bytes
