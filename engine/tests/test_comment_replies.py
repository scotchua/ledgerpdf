"""Plain-text replies in the shared comment reader (`source_comments`)."""

from __future__ import annotations

import json
from hashlib import sha256

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from workpaper_engine.source_comments import MAX_REPLIES_PER_PARENT, source_comments

PARENT = [100, 500, 124, 524]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def pages(path, which=(0,)):
    result = source_comments({"path": str(path), "expected_sha256": digest(path), "pages": list(which)})
    return {page["index"]: page for page in result["pages"]}


def annot(pdf, page, subtype, rect, text, author="Pat", **extra):
    fields = dict(Type=Name.Annot, Subtype=Name("/" + subtype), Rect=Array(rect), Contents=String(text),
                  P=pdf.pages[page].obj, F=4, T=String(author))
    if subtype == "Highlight":
        left, bottom, right, top = rect
        fields["QuadPoints"] = Array([left, top, right, top, left, bottom, right, bottom])
    fields.update(extra)
    return pdf.make_indirect(Dictionary(**fields))


def build(path, make):
    with pikepdf.new() as pdf:
        for _ in range(2):
            pdf.add_blank_page(page_size=(612, 792))
        make(pdf)
        pdf.save(path)


def test_standard_replies_group_under_the_real_parent_and_flat_parents_stay_flat(tmp_path):
    path = tmp_path / "threads.pdf"

    def make(pdf):
        first = annot(pdf, 0, "Text", PARENT, "Same text")
        second = annot(pdf, 0, "Text", PARENT, "Same text")  # equal text, author and rectangle
        light = annot(pdf, 0, "Highlight", [100, 300, 220, 320], "Highlighted", author="Zoe")
        # No /RT at all is the default reply; /RT /R is the explicit one.
        default = annot(pdf, 0, "Text", [130, 500, 154, 524], "Default reply", author="Sam", IRT=first)
        explicit = annot(pdf, 0, "Text", [130, 500, 154, 524], "Explicit reply", author="Rae",
                         IRT=second, RT=Name("/R"))
        to_light = annot(pdf, 0, "Text", [130, 500, 154, 524], "Reply to highlight", author="Lee", IRT=light)
        pdf.pages[0].Annots = Array([first, second, light, default, explicit, to_light])

    build(path, make)
    page = pages(path)[0]
    first, second, light = page["rows"]
    assert first["id"] != second["id"] and first["rect"] == second["rect"]
    assert [reply["contents"] for reply in first["replies"]] == ["Default reply"]
    assert [reply["contents"] for reply in second["replies"]] == ["Explicit reply"]
    assert [reply["contents"] for reply in light["replies"]] == ["Reply to highlight"]
    reply = first["replies"][0]
    assert reply["author"] == "Sam" and reply["depth"] == 1 and reply["replyTo"] == first["id"]
    assert reply["slot"] == 3 and set(reply) == {"id", "slot", "author", "contents", "depth", "replyTo"}
    assert page["omitted"] == {"hidden": 0, "unsupported": 0, "invalid": 0, "empty": 0,
                               "overLimit": 0, "private": 0, "ambiguous": 0}


def test_parents_without_replies_keep_exactly_the_flat_shape(tmp_path):
    path = tmp_path / "flat.pdf"
    build(path, lambda pdf: setattr(pdf.pages[0], "Annots", Array([annot(pdf, 0, "Text", PARENT, "Alone")])))
    (row,) = pages(path)[0]["rows"]
    assert "replies" not in row
    assert set(row) == {"id", "slot", "kind", "rect", "author", "contents"}


def test_review_status_and_groups_are_never_conversational_replies(tmp_path):
    path = tmp_path / "status.pdf"

    def make(pdf):
        parent = annot(pdf, 0, "Text", PARENT, "Parent")
        accepted = annot(pdf, 0, "Text", PARENT, "Accepted by Sam", author="Sam", IRT=parent,
                         RT=Name("/R"), State=String("Accepted"), StateModel=String("Review"))
        marked = annot(pdf, 0, "Text", PARENT, "Marked by Sam", author="Sam", IRT=parent,
                       State=String("Marked"), StateModel=String("Marked"))
        grouped = annot(pdf, 0, "Text", PARENT, "Grouped note", author="Sam", IRT=parent, RT=Name("/Group"))
        loose_state = annot(pdf, 0, "Text", PARENT, "State without a parent", State=String("Accepted"))
        odd_relation = annot(pdf, 0, "Text", PARENT, "Odd relation", IRT=parent, RT=String("R"))
        highlight_reply = annot(pdf, 0, "Highlight", PARENT, "Highlight as reply", IRT=parent)
        pdf.pages[0].Annots = Array([parent, accepted, marked, grouped, loose_state, odd_relation,
                                     highlight_reply])

    build(path, make)
    page = pages(path)[0]
    (parent,) = page["rows"]
    assert "replies" not in parent
    assert page["omitted"]["unsupported"] == 6
    encoded = json.dumps(page)
    for secret in ("Accepted by Sam", "Marked by Sam", "Grouped note", "State without a parent",
                   "Odd relation", "Highlight as reply"):
        assert secret not in encoded


def test_unsafe_ambiguous_cyclic_cross_page_and_stale_targets_are_not_followed(tmp_path):
    path = tmp_path / "unsafe.pdf"

    def make(pdf):
        parent = annot(pdf, 0, "Text", PARENT, "Parent")
        hidden = annot(pdf, 0, "Text", PARENT, "Hidden parent", F=2)
        a = annot(pdf, 0, "Text", PARENT, "Cycle A")
        b = annot(pdf, 0, "Text", PARENT, "Cycle B", IRT=a)
        a["/IRT"] = b
        itself = annot(pdf, 0, "Text", PARENT, "Reply to itself")
        itself["/IRT"] = itself
        direct = annot(pdf, 0, "Text", PARENT, "Direct target",
                       IRT=Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=Array(PARENT)))
        to_hidden = annot(pdf, 0, "Text", PARENT, "Reply to hidden", IRT=hidden)
        good = annot(pdf, 0, "Text", PARENT, "Good reply", author="Sam", IRT=parent)
        c1 = annot(pdf, 0, "Text", PARENT, "Depth one", IRT=parent)
        c2 = annot(pdf, 0, "Text", PARENT, "Depth two", IRT=c1)
        c3 = annot(pdf, 0, "Text", PARENT, "Depth three", IRT=c2)
        c4 = annot(pdf, 0, "Text", PARENT, "Depth four", IRT=c3)
        hidden_reply = annot(pdf, 0, "Text", PARENT, "Hidden reply", IRT=parent, F=2)
        pdf.pages[0].Annots = Array([parent, hidden, a, b, itself, direct, to_hidden, good,
                                     c1, c2, c3, c4, hidden_reply])
        # A reply on another page cannot attach to a parent on this one.
        cross = annot(pdf, 1, "Text", PARENT, "Cross page reply", IRT=parent)
        pdf.pages[1].Annots = Array([cross])

    build(path, make)
    result = pages(path, (0, 1))
    page, other = result[0], result[1]
    (parent,) = page["rows"]
    assert [(reply["contents"], reply["depth"]) for reply in parent["replies"]] == [
        ("Good reply", 1), ("Depth one", 1), ("Depth two", 2), ("Depth three", 3)]
    ids = {reply["contents"]: reply["id"] for reply in parent["replies"]}
    nested = {reply["contents"]: reply["replyTo"] for reply in parent["replies"]}
    assert nested["Depth two"] == ids["Depth one"] and nested["Depth three"] == ids["Depth two"]
    assert nested["Good reply"] == parent["id"]
    assert page["omitted"] == {"hidden": 2, "unsupported": 1, "invalid": 1, "empty": 0,
                               "overLimit": 1, "private": 0, "ambiguous": 3}
    assert other["rows"] == [] and other["omitted"]["invalid"] == 1
    encoded = json.dumps(result)
    for secret in ("Cycle A", "Cycle B", "Reply to itself", "Direct target", "Reply to hidden",
                   "Depth four", "Hidden reply", "Cross page reply"):
        assert secret not in encoded


def test_replies_keep_the_existing_plain_content_hidden_private_and_action_exclusions(tmp_path):
    path = tmp_path / "excluded.pdf"

    def make(pdf):
        parent = annot(pdf, 0, "Text", PARENT, "Parent")
        rich = annot(pdf, 0, "Text", PARENT, "Rich reply", IRT=parent, RC=String("<b>x</b>"))
        action = annot(pdf, 0, "Text", PARENT, "Action reply", IRT=parent,
                       A=Dictionary(S=Name.URI, URI=String("https://example.invalid/never")))
        private = annot(pdf, 0, "Text", PARENT, "Private reply", IRT=parent, WPT_Kind=String("note"))
        blank_reply = annot(pdf, 0, "Text", PARENT, "   ", IRT=parent)
        huge = annot(pdf, 0, "Text", PARENT, "X" * 4_100, IRT=parent)
        layered = annot(pdf, 0, "Text", PARENT, "Layered reply", IRT=parent, OC=Dictionary(Type=Name.OCG))
        bad_author = annot(pdf, 0, "Text", PARENT, "Bad author reply", IRT=parent, T=Array([1]))
        shown = annot(pdf, 0, "Text", PARENT, "Ordinary reply", IRT=parent)
        pdf.pages[0].Annots = Array([parent, rich, action, private, blank_reply, huge, layered,
                                     bad_author, shown])

    build(path, make)
    page = pages(path)[0]
    (parent,) = page["rows"]
    assert [reply["contents"] for reply in parent["replies"]] == ["Ordinary reply"]
    assert page["omitted"] == {"hidden": 1, "unsupported": 2, "invalid": 1, "empty": 1,
                               "overLimit": 1, "private": 1, "ambiguous": 0}


def test_reply_count_per_parent_is_bounded_and_counted(tmp_path):
    path = tmp_path / "many.pdf"
    extra = 5

    def make(pdf):
        parent = annot(pdf, 0, "Text", PARENT, "Parent")
        replies = [annot(pdf, 0, "Text", PARENT, f"Reply {n}", IRT=parent)
                   for n in range(MAX_REPLIES_PER_PARENT + extra)]
        pdf.pages[0].Annots = Array([parent, *replies])

    build(path, make)
    page = pages(path)[0]
    (parent,) = page["rows"]
    assert len(parent["replies"]) == MAX_REPLIES_PER_PARENT
    assert [reply["contents"] for reply in parent["replies"]][:2] == ["Reply 0", "Reply 1"]
    assert page["omitted"]["overLimit"] == extra


def test_reply_text_is_plain_and_returned_unmodified(tmp_path):
    path = tmp_path / "text.pdf"
    text = "<b>bold?</b> & \"quotes\" ‮ RTL   line"

    def make(pdf):
        parent = annot(pdf, 0, "Text", PARENT, "Parent")
        reply = annot(pdf, 0, "Text", PARENT, text, author="Zoë <Admin>", IRT=parent)
        pdf.pages[0].Annots = Array([parent, reply])

    build(path, make)
    (parent,) = pages(path)[0]["rows"]
    assert parent["replies"][0]["contents"] == text and parent["replies"][0]["author"] == "Zoë <Admin>"


def test_a_shared_parent_object_has_no_single_page_and_takes_no_replies(tmp_path):
    path = tmp_path / "shared.pdf"

    def make(pdf):
        parent = annot(pdf, 0, "Text", PARENT, "Shared parent")
        reply = annot(pdf, 0, "Text", PARENT, "Reply to shared", IRT=parent)
        pdf.pages[0].Annots = Array([parent, reply])
        pdf.pages[1].Annots = Array([parent])

    build(path, make)
    result = pages(path, (0, 1))
    assert result[0]["rows"] == [] and result[1]["rows"] == []
    assert result[0]["omitted"]["ambiguous"] == 1 and result[0]["omitted"]["unsupported"] == 1
    assert "Reply to shared" not in json.dumps(result)
