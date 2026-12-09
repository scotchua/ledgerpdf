"""Add one plain-text reply to a listed comment in a separate PDF copy (`comment_reply_copy`)."""
from __future__ import annotations

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import cli, comment_reply_copy
from workpaper_engine.cli import handle
from workpaper_engine.comment_reply_copy import ReplyRefusal, comment_reply
from workpaper_engine.source_comments import MAX_REPLIES_PER_PARENT, source_comments

CROP = (10.0, 20.0, 410.0, 620.0)
AUTHOR = "Casey Reviewer, CPA"
CONTENTS = "Agreed, tied to the lead sheet.\nSecond line."
PARENT = [60, 400, 84, 424]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def note(pdf, page, subtype, rect, text, author="Pat", **extra):
    fields = dict(Type=Name.Annot, Subtype=Name("/" + subtype), Rect=Array(rect), Contents=String(text),
                  T=String(author), F=4, P=page.obj)
    if subtype == "Highlight":
        left, bottom, right, top = rect
        fields.update(QuadPoints=Array([left, top, right, top, left, bottom, right, bottom]),
                      C=Array([1, 1, 0]))
    fields.update(extra)
    return pdf.make_indirect(Dictionary(**fields))


def document(path, rotation=0, extra=None):
    """Page 0: two EQUAL notes (even equal rectangles), a highlight, an outside reader's ordinary reply to
    the first, a review-status entry and a group entry. Offset CropBox, optional /Rotate."""
    pen = Canvas(str(path), pagesize=(420, 640), invariant=1)
    pen.setFont("Helvetica", 18)
    pen.drawString(70, 500, "Reply fixture page")
    pen.setFillColorRGB(0.2, 0.42, 0.7)
    pen.rect(70, 150, 100, 75, fill=1, stroke=0)
    pen.showPage()
    pen.drawString(20, 400, "Unaffected second page")
    pen.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        page.obj.CropBox = list(CROP)
        page.obj.Rotate = rotation
        first = note(pdf, page, "Text", PARENT, "Same text")
        second = note(pdf, page, "Text", PARENT, "Same text")
        light = note(pdf, page, "Highlight", [100, 300, 220, 320], "Existing highlight", author="Zoe")
        outside = note(pdf, page, "Text", [90, 400, 114, 424], "Outside reply", author="Sam", IRT=first)
        status = note(pdf, page, "Text", [90, 400, 114, 424], "Accepted by Sam", author="Sam", IRT=first,
                      RT=Name("/R"), State=String("Accepted"), StateModel=String("Review"))
        group = note(pdf, page, "Text", [90, 400, 114, 424], "Grouped note", author="Sam", IRT=first,
                     RT=Name("/Group"))
        page.obj.Annots = Array([first, second, light, outside, status, group])
        if extra:
            extra(pdf)
        pdf.save(path)


def listing(path, pages=(0,)):
    result = source_comments({"path": str(path), "expected_sha256": digest(path), "pages": list(pages)})
    return result["pages"][0]


def parents(path):
    return listing(path)["rows"]


def command(source, parent, **more):
    return {"path": str(source), "source_sha256": digest(source), "page_index": 0,
            "parent_id": parent["id"] if isinstance(parent, dict) else parent,
            "author": AUTHOR, "contents": CONTENTS, **more}


def save(tmp_path, source, parent, name="replied.pdf", **more):
    cmd = command(source, parent, **more)
    preview = comment_reply(cmd, "preview")
    target = tmp_path / name
    result = comment_reply({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    return target, preview, result


def relation(path):
    """What the PDF itself says, read without the comment reader."""
    with pikepdf.open(path) as pdf:
        annots = list(pdf.pages[0].obj.Annots)
        added = annots[-1]
        irt = added.get("/IRT")
        return {"total": len(annots), "parent_slots": [at for at, item in enumerate(annots[:-1])
                                                        if irt is not None and item.objgen == irt.objgen],
                "subtype": str(added.Subtype), "rt": str(added.get("/RT")), "contents": str(added.Contents),
                "author": str(added.T), "keys": sorted(str(key) for key in added.keys()),
                "page_ok": added.P.objgen == pdf.pages[0].obj.objgen, "irt_indirect": irt.objgen != (0, 0)}


@pytest.mark.parametrize("rotation", [0, 90])
def test_reply_to_the_second_of_two_equal_parents_uses_the_real_object(tmp_path, rotation):
    source = tmp_path / "source.pdf"
    document(source, rotation)
    original = source.read_bytes()
    before = listing(source)
    first, second, light = before["rows"]
    assert first["id"] != second["id"] and first["rect"] == second["rect"]
    assert [reply["contents"] for reply in first["replies"]] == ["Outside reply"]
    assert "replies" not in second and before["omitted"]["unsupported"] == 2

    info = comment_reply({"path": str(source), "page_index": 0, "parent_id": second["id"],
                          "include_images": True}, "info")
    assert info["parent"] == {"id": second["id"], "kind": "Text", "ordinal": 2, "reply_count": 0,
                              "author": "Pat", "contents": "Same text"}
    assert info["before_png"] and info["rotation"] == rotation

    target, preview, result = save(tmp_path, source, second, include_images=True)
    assert preview["after_png"] and preview["author"] == AUTHOR and preview["attribution"] == "user"
    assert result["output_sha256"] == digest(target) and result["parent"]["ordinal"] == 2
    assert source.read_bytes() == original, "the source must never be written"

    # The PDF itself: an ordinary /Text annotation whose /IRT is the SECOND parent's own object.
    found = relation(target)
    assert found["total"] == 7 and found["parent_slots"] == [1], found
    assert found["subtype"] == "/Text" and found["rt"] == "/R" and found["irt_indirect"] and found["page_ok"]
    assert found["contents"] == CONTENTS and found["author"] == AUTHOR
    assert not [key for key in found["keys"] if key.startswith("/WPT")], found["keys"]

    # Reopened through the same reader: under the second parent only; the earlier thread is untouched.
    after = listing(target)
    new_first, new_second, new_light = after["rows"]
    assert [reply["contents"] for reply in new_first["replies"]] == ["Outside reply"]
    assert [(reply["contents"], reply["author"], reply["depth"]) for reply in new_second["replies"]] == [
        (CONTENTS, AUTHOR, 1)]
    assert new_second["replies"][0]["replyTo"] == new_second["id"]
    assert "replies" not in new_light
    assert after["omitted"] == before["omitted"], "status and group entries must stay excluded"
    with pikepdf.open(source) as old, pikepdf.open(target) as new:
        for a, b in zip(old.pages, new.pages):
            assert a.Contents.read_bytes() == b.Contents.read_bytes()
        assert int(new.pages[0].Rotate) == rotation and [float(v) for v in new.pages[0].CropBox] == list(CROP)
        # Every earlier annotation is kept as it was, unsupported status entries included.
        for slot, old_annot in enumerate(old.pages[0].obj.Annots):
            kept = new.pages[0].obj.Annots[slot]
            assert sorted(map(str, old_annot.keys())) == sorted(map(str, kept.keys()))
            assert str(old_annot.get("/Contents")) == str(kept.get("/Contents"))
            assert ("/State" in old_annot) == ("/State" in kept)
        status = new.pages[0].obj.Annots[4]
        assert str(status.State) == "Accepted" and str(status.StateModel) == "Review"
        assert status.IRT.objgen == new.pages[0].obj.Annots[0].objgen


def test_reply_to_the_first_parent_threads_after_the_outside_reply(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    first = parents(source)[0]
    target, _, _ = save(tmp_path, source, first)
    found = relation(target)
    assert found["parent_slots"] == [0]
    new_first = listing(target)["rows"][0]
    assert [reply["contents"] for reply in new_first["replies"]] == ["Outside reply", CONTENTS]


def test_reply_to_a_highlight_parent_with_agent_attribution(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    light = parents(source)[2]
    assert light["kind"] == "Highlight"
    target, preview, result = save(tmp_path, source, light, by="agent", author="Review Agent")
    assert preview["author"] == "Review Agent (AI)" and preview["attribution"] == "agent"
    assert result["author"] == "Review Agent (AI)"
    found = relation(target)
    assert found["parent_slots"] == [2] and found["author"] == "Review Agent (AI)"
    new_light = listing(target)["rows"][2]
    assert new_light["kind"] == "Highlight" and len(new_light["quads"]) == 1
    assert new_light["replies"][0]["author"] == "Review Agent (AI)"


def test_parent_is_only_the_exact_listed_identity(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    first, second, light = parents(source)
    reply = first["replies"][0]
    for parent, code in ((reply["id"], "PARENT_NOT_FOUND"),   # a reply is not a parent
                         ("0" * 64, "PARENT_NOT_FOUND"),      # no such comment
                         ("f" * 64, "PARENT_NOT_FOUND"),
                         ("not-an-id", "INVALID_PARENT"), (None, "INVALID_PARENT"),
                         (7, "INVALID_PARENT"), (first["id"].upper(), "INVALID_PARENT")):
        with pytest.raises(ReplyRefusal, match=f"REPLY_{code}"):
            comment_reply(command(source, parent), "preview")
    # Author, text and geometry never select a parent, and an object number is not an argument.
    cmd = command(source, second)
    cmd.pop("parent_id")
    with pytest.raises(ReplyRefusal, match="REPLY_INVALID_PARENT"):
        comment_reply({**cmd, "parent_author": "Pat", "parent_text": "Same text", "rect": PARENT,
                       "objnum": 9}, "preview")
    # A page other than the parent's refuses the same id.
    with pytest.raises(ReplyRefusal, match="REPLY_PARENT_NOT_FOUND"):
        comment_reply({**command(source, second), "page_index": 1}, "preview")
    # An id minted for another revision of the file is never accepted for this one.
    other = tmp_path / "other.pdf"
    document(other)
    with pikepdf.open(other, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj.Annots[0]["/Contents"] = String("Edited")
        pdf.save(other)
    with pytest.raises(ReplyRefusal, match="REPLY_PARENT_NOT_FOUND"):
        comment_reply(command(other, second), "preview")


def test_status_group_and_cross_page_entries_are_never_parents_or_replies_here(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    target, _, _ = save(tmp_path, source, parents(source)[1])
    text = repr(listing(target))
    assert "Accepted by Sam" not in text and "Grouped note" not in text


def test_preview_binds_source_parent_text_and_author_before_anything_is_written(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "replied.pdf"
    document(source)
    first, second, _ = parents(source)
    cmd = command(source, second)
    preview = comment_reply(cmd, "preview")
    with pytest.raises(ReplyRefusal, match="REPLY_SOURCE_CHANGED"):
        comment_reply({**cmd, "source_sha256": "0" * 64}, "preview")
    with pytest.raises(ReplyRefusal, match="REPLY_SOURCE_CHANGED"):
        comment_reply({**cmd, "source_sha256": None}, "preview")
    for changed in ({"contents": "Different"}, {"author": "Someone Else"}, {"by": "agent"},
                    {"binder_rotate": 90}, {"parent_id": first["id"]}):
        with pytest.raises(ReplyRefusal, match="REPLY_SOURCE_CHANGED"):
            comment_reply({**cmd, **changed, "preview_id": preview["preview_id"],
                           "output_path": str(target)}, "apply")
    with pytest.raises(ReplyRefusal, match="REPLY_SOURCE_CHANGED"):
        comment_reply({**cmd, "preview_id": "0" * 64, "output_path": str(target)}, "apply")
    with pytest.raises(ReplyRefusal, match="REPLY_SOURCE_CHANGED"):
        comment_reply({**cmd, "output_path": str(target)}, "apply")
    assert not target.exists() and [p.name for p in tmp_path.iterdir()] == ["source.pdf"]
    # Preview alone never writes.
    assert comment_reply(cmd, "preview")["preview_id"] == preview["preview_id"]
    assert [p.name for p in tmp_path.iterdir()] == ["source.pdf"]


@pytest.mark.parametrize("change", [{"author": ""}, {"author": "x" * 121}, {"contents": " "},
                                    {"contents": "x" * 2001}, {"contents": "bad\u0007text"},
                                    {"author": "bid‮i"}, {"by": "robot"}, {"contents": 5}])
def test_author_and_reply_text_are_bounded(tmp_path, change):
    source = tmp_path / "source.pdf"
    document(source)
    with pytest.raises(ReplyRefusal, match="REPLY_INVALID_TEXT"):
        comment_reply({**command(source, parents(source)[1]), **change}, "preview")


def test_occupied_stale_and_racing_destinations_never_replace_or_publish(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    document(source)
    second = parents(source)[1]
    cmd = command(source, second)
    preview = comment_reply(cmd, "preview")
    occupied = tmp_path / "occupied.pdf"
    occupied.write_bytes(b"existing")
    for target in (occupied, source):
        with pytest.raises(ReplyRefusal, match="REPLY_OUTPUT_EXISTS"):
            comment_reply({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert occupied.read_bytes() == b"existing"
    with pytest.raises(ReplyRefusal, match="REPLY_WRITE_FAILED"):
        comment_reply({**cmd, "preview_id": preview["preview_id"],
                       "output_path": str(tmp_path / "missing-folder" / "replied.pdf")}, "apply")
    with pytest.raises(ReplyRefusal, match="REPLY_WRITE_FAILED"):
        comment_reply({**cmd, "preview_id": preview["preview_id"], "output_path": str(tmp_path / "replied.txt")},
                      "apply")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["occupied.pdf", "source.pdf"]

    # A source that changed after the preview is refused and nothing is written.
    real = comment_reply_copy.publish_new_pdf
    pristine = source.read_bytes()

    def swapped(output, data, *, before_publish=None):
        with source.open("ab") as stream:
            stream.write(b"\n% edited while the copy was being published\n")
        return real(output, data, before_publish=before_publish)

    target = tmp_path / "replied.pdf"
    monkeypatch.setattr(comment_reply_copy, "publish_new_pdf", swapped)
    with pytest.raises(ReplyRefusal, match="REPLY_SOURCE_CHANGED"):
        comment_reply({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert not target.exists() and not [p for p in tmp_path.iterdir() if p.name.startswith(".ledgerpdf-edit-")]
    source.write_bytes(pristine)

    def raced(output, data, *, before_publish=None):
        def create_then_check():
            target.write_bytes(b"won the race")
            if before_publish:
                before_publish()
        return real(output, data, before_publish=create_then_check)

    monkeypatch.setattr(comment_reply_copy, "publish_new_pdf", raced)
    with pytest.raises(ReplyRefusal, match="REPLY_OUTPUT_EXISTS"):
        comment_reply({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert target.read_bytes() == b"won the race"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".ledgerpdf-edit-")]


def test_a_comment_stored_directly_in_the_page_cannot_be_replied_to(tmp_path):
    source = tmp_path / "direct.pdf"

    def direct(pdf):
        page = pdf.pages[0]
        page.obj.Annots = Array([Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=Array(PARENT),
                                            Contents=String("Direct note"), T=String("Pat"), F=4, P=page.obj)])

    document(source, extra=direct)
    (row,) = parents(source)
    assert row["contents"] == "Direct note"
    with pytest.raises(ReplyRefusal, match="REPLY_PARENT_UNSUPPORTED"):
        comment_reply(command(source, row), "preview")


def test_a_parent_with_the_most_listable_replies_takes_no_more(tmp_path):
    source = tmp_path / "busy.pdf"

    def busy(pdf):
        page = pdf.pages[0]
        parent = note(pdf, page, "Text", PARENT, "Busy parent")
        replies = [note(pdf, page, "Text", PARENT, f"Reply {n}", IRT=parent) for n in range(MAX_REPLIES_PER_PARENT)]
        page.obj.Annots = Array([parent, *replies])

    document(source, extra=busy)
    (row,) = parents(source)
    assert len(row["replies"]) == MAX_REPLIES_PER_PARENT
    with pytest.raises(ReplyRefusal, match="REPLY_LIMIT_REACHED"):
        comment_reply(command(source, row), "preview")


def javascript(pdf):
    action = Dictionary(S=Name.JavaScript, JS=String("app.alert('x')"))
    link = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 5, 5], A=action))
    pdf.pages[1].obj.Annots = Array([link])


def signed(pdf):
    pdf.Root.AcroForm = Dictionary(Fields=Array([]), SigFlags=3)


def layered(pdf):
    pdf.Root.OCProperties = Dictionary(OCGs=Array([]), D=Dictionary())


@pytest.mark.parametrize("make", [javascript, signed, layered])
def test_unsafe_documents_are_refused(tmp_path, make):
    source = tmp_path / "unsafe.pdf"
    document(source, extra=make)
    parent = parents(source)[1]
    with pytest.raises(ReplyRefusal, match="REPLY_UNSUPPORTED_PDF"):
        comment_reply(command(source, parent), "preview")


def test_encrypted_missing_and_non_pdf_sources_are_refused_without_paths(tmp_path):
    source = tmp_path / "locked.pdf"
    document(source)
    parent = parents(source)[1]
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.save(source, encryption=pikepdf.Encryption(user="", owner="owner"))
    with pytest.raises(ReplyRefusal, match="REPLY_UNSUPPORTED_PDF"):
        comment_reply({"path": str(source), "page_index": 0, "parent_id": parent["id"]}, "info")
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"not a pdf at all")
    with pytest.raises(ReplyRefusal, match="REPLY_UNSUPPORTED_PDF"):
        comment_reply({"path": str(fake), "page_index": 0, "parent_id": parent["id"]}, "info")
    with pytest.raises(ReplyRefusal) as refused:
        comment_reply({"path": str(tmp_path / "absent.pdf"), "page_index": 0, "parent_id": parent["id"]}, "info")
    assert "absent" not in str(refused.value)


def test_cli_dispatch_and_errors_carry_no_private_detail(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    second = parents(source)[1]
    reply = handle({"cmd": "comment_reply_info", "path": str(source), "page_index": 0, "parent_id": second["id"]})
    assert reply["ok"] and reply["result"]["parent"]["ordinal"] == 2
    cmd = {"cmd": "comment_reply_preview", **command(source, second)}
    assert handle(cmd)["result"]["preview_id"]
    engine = Path(cli.__file__).resolve().parents[1]
    bad = {**cmd, "parent_id": "0" * 64}
    run = subprocess.run([sys.executable, "-m", "workpaper_engine.cli"], input=json.dumps(bad), text=True,
                         capture_output=True, cwd=engine, timeout=120)
    answer = json.loads(run.stdout)
    assert run.returncode == 1 and answer["ok"] is False and "trace" not in answer
    assert answer["error"].startswith("REPLY_PARENT_NOT_FOUND") and str(source) not in run.stdout
    assert "Same text" not in run.stdout and CONTENTS not in run.stdout
