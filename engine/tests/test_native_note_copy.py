"""Ordinary native sticky note written to a separate copy of one PDF page."""
from hashlib import sha256
import json

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import appearance, native_note_copy
from workpaper_engine.cli import handle
from workpaper_engine.geometry import PageGeom
from workpaper_engine.native_note_copy import NoteRefusal, native_note
from workpaper_engine.source_comments import source_comments

CROP = (10.0, 20.0, 410.0, 620.0)
AUTHOR = "Jordan Q. Reviewer, CPA"
CONTENTS = "Tie this balance to the lead sheet.\nSecond line."


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def document(path, rotation=0, annotations=True, extra=None):
    pen = Canvas(str(path), pagesize=(420, 640), invariant=1)
    pen.setFont("Helvetica", 18)
    pen.drawString(70, 500, "Native note fixture")
    pen.setFillColorRGB(0.2, 0.42, 0.7)
    pen.rect(70, 150, 100, 75, fill=1, stroke=0)
    pen.showPage()
    pen.drawString(20, 400, "Unaffected second page")
    pen.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        page.obj.CropBox = list(CROP)
        page.obj.Rotate = rotation
        if annotations:
            note = pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Text, Rect=[60, 400, 80, 420],
                Contents=String("Existing note"), T=String("Pat"), F=4, P=page.obj))
            highlight = pdf.make_indirect(Dictionary(
                Type=Name.Annot, Subtype=Name.Highlight, Rect=[100, 300, 220, 320],
                QuadPoints=[100, 320, 220, 320, 100, 300, 220, 300],
                Contents=String("Existing highlight"), T=String("Zoe"), F=4, C=[1, 1, 0], P=page.obj))
            page.obj.Annots = Array([note, highlight])
        if extra:
            extra(pdf)
        pdf.save(path)


def turn(x, y, degrees):
    degrees %= 360
    return {0: (x, y), 90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}[degrees]


def expected_user_center(rotation, sx, sy):
    """The documented visual to user-space mapping, written out independently."""
    x0, y0, x1, y1 = CROP
    w, h = x1 - x0, y1 - y0
    return {0: (x0 + sx * w, y1 - sy * h), 90: (x0 + sy * w, y0 + sx * h),
            180: (x1 - sx * w, y0 + sy * h), 270: (x1 - sy * w, y1 - sx * h)}[rotation]


def request(source, nx=0.3, ny=0.6, **more):
    return {"path": str(source), "source_sha256": digest(source), "page_index": 0, "nx": nx, "ny": ny,
            "author": AUTHOR, "contents": CONTENTS, **more}


def rows(path, pages=(0,)):
    result = source_comments({"path": str(path), "expected_sha256": digest(path), "pages": list(pages)})
    return result["pages"][0]["rows"]


def fresh_note(path):
    with pikepdf.open(path) as pdf:
        annots = list(pdf.pages[0].obj.Annots)
        old = {"Existing note", "Existing highlight"}
        found = [a for a in annots if str(a.get("/Contents")) not in old]
        assert len(found) == 1
        note = found[0]
        rect = [float(v) for v in note.Rect]
        return {"subtype": str(note.Subtype), "keys": sorted(str(key) for key in note.keys()),
                "center": ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2),
                "size": (rect[2] - rect[0], rect[3] - rect[1]), "author": str(note.T),
                "contents": str(note.Contents), "total": len(annots)}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("binder", [0, 90])
def test_selected_point_is_note_center_through_rotation_crop_and_binder_turn(tmp_path, rotation, binder):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source, rotation)
    original = source.read_bytes()
    cmd = request(source, binder_rotate=binder)
    info = native_note({"path": str(source), "page_index": 0, "binder_rotate": binder,
                        "include_images": True}, "info")
    assert info["before_png"] and info["rotation"] == rotation and info["crop_box"] == list(CROP)
    swapped = (rotation + binder) % 180 != 0
    assert info["display_size"] == ([600.0, 400.0] if swapped else [400.0, 600.0])
    preview = native_note({**cmd, "include_images": True}, "preview")
    assert preview["after_png"] != preview["before_png"] and not target.exists()
    assert preview["clamped"] is False and (preview["center_nx"], preview["center_ny"]) == pytest.approx((0.3, 0.6))
    result = native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert result["output_sha256"] == digest(target) and "after_png" not in result
    assert source.read_bytes() == original

    found = fresh_note(target)
    sx, sy = turn(0.3, 0.6, 360 - binder)
    assert found["center"] == pytest.approx(expected_user_center(rotation, sx, sy), abs=1e-2)
    assert found["size"] == pytest.approx((24, 24), abs=1e-2)
    assert found["subtype"] == "/Text" and found["author"] == AUTHOR and found["contents"] == CONTENTS
    assert found["total"] == 3
    # Ordinary: no private binder payload of any kind.
    assert not [key for key in found["keys"] if key.startswith("/WPT")]
    assert {"/AP", "/Contents", "/T", "/Rect", "/Subtype", "/P"} <= set(found["keys"])
    with pikepdf.open(source) as before, pikepdf.open(target) as after:
        for index in (0, 1):
            assert after.pages[index].Contents.read_bytes() == before.pages[index].Contents.read_bytes()
            assert after.pages[index].MediaBox == before.pages[index].MediaBox
        assert int(after.pages[0].Rotate) == rotation and [float(v) for v in after.pages[0].CropBox] == list(CROP)
    # Discoverable through the same reader binder_comments uses; prior rows are untouched.
    listed = rows(target)
    assert sorted((row["kind"], row.get("author"), row.get("contents")) for row in listed) == sorted([
        ("Text", "Pat", "Existing note"), ("Highlight", "Zoe", "Existing highlight"),
        ("Text", AUTHOR, CONTENTS)])
    new = next(row for row in listed if row["contents"] == CONTENTS)
    center = ((new["rect"][0] + new["rect"][2]) / 2, (new["rect"][1] + new["rect"][3]) / 2)
    assert center == pytest.approx((sx, sy), abs=1e-4)
    # No private text of other annotations or any path in a preview reply.
    encoded = json.dumps({k: v for k, v in preview.items() if not k.endswith("_png")})
    assert "Existing" not in encoded and str(source) not in encoded


def test_page_without_annotations_gains_exactly_one(tmp_path):
    source, target = tmp_path / "plain.pdf", tmp_path / "noted.pdf"
    document(source, annotations=False)
    preview = native_note(request(source), "preview")
    native_note({**request(source), "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    with pikepdf.open(source) as before, pikepdf.open(target) as after:
        assert "/Annots" not in before.pages[0].obj and len(after.pages[0].Annots) == 1
        assert "/Annots" not in after.pages[1].obj


@pytest.mark.parametrize(("nx", "ny", "expected"), [(0, 0, (12, 12)), (1, 1, (388, 588)), (0.001, 0.5, (12, 300))])
def test_edge_placement_is_clamped_and_reported_never_cut_off(tmp_path, nx, ny, expected):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source, 0)
    preview = native_note(request(source, nx, ny), "preview")
    assert preview["clamped"] is True
    assert (preview["center_nx"] * 400, preview["center_ny"] * 600) == pytest.approx(expected, abs=1e-3)
    native_note({**request(source, nx, ny), "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    with pikepdf.open(target) as saved:
        annots = list(saved.pages[0].Annots)
        rect = [float(value) for value in annots[len(annots) - 1].Rect]
    assert rect[0] >= CROP[0] - 1e-6 and rect[2] <= CROP[2] + 1e-6
    assert rect[1] >= CROP[1] - 1e-6 and rect[3] <= CROP[3] + 1e-6
    assert any(row["contents"] == CONTENTS for row in rows(target))


@pytest.mark.parametrize("change", [
    {"nx": -0.01}, {"nx": 1.01}, {"ny": float("nan")}, {"nx": True}, {"ny": "0.5"}, {"nx": None},
    {"page_index": 2}, {"page_index": -1}, {"page_index": True}, {"binder_rotate": 45}, {"binder_rotate": "90"},
])
def test_invalid_placement_is_refused(tmp_path, change):
    source = tmp_path / "source.pdf"
    document(source)
    with pytest.raises(NoteRefusal) as refused:
        native_note({**request(source), **change}, "preview")
    assert str(refused.value).startswith("NOTE_INVALID_PLACEMENT") and str(source) not in str(refused.value)


@pytest.mark.parametrize("change", [
    {"author": ""}, {"author": "   "}, {"author": "x" * 121}, {"author": "Pat‮Evil"}, {"author": "a\nb"},
    {"contents": ""}, {"contents": " \n "}, {"contents": "x" * 2001}, {"contents": "bell\x07"},
    {"contents": "⁦hidden"}, {"contents": "caf\ud800"}, {"by": "robot"}, {"author": 7},
])
def test_author_and_contents_are_bounded(tmp_path, change):
    source = tmp_path / "source.pdf"
    document(source)
    with pytest.raises(NoteRefusal) as refused:
        native_note({**request(source), **change}, "preview")
    assert str(refused.value).startswith("NOTE_INVALID_TEXT")


def test_text_at_the_bounds_round_trips_through_the_comment_reader(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source)
    author, contents = "名" * 120, "café ₹\n" + "n" * 1980
    cmd = request(source, author=author, contents=contents)
    preview = native_note(cmd, "preview")
    native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert any(row.get("author") == author and row.get("contents") == contents for row in rows(target))


def test_agent_note_is_visibly_attributed_to_ai_like_workpaper_marks(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source)
    cmd = request(source, author="Scott Edwards", by="agent")
    preview = native_note(cmd, "preview")
    assert preview["author"] == "Scott Edwards (AI)" and preview["attribution"] == "agent"
    native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert fresh_note(target)["author"] == "Scott Edwards (AI)"
    assert any(row.get("author") == "Scott Edwards (AI)" for row in rows(target))
    # The shared convention itself.
    assert appearance._display_author({"author": "SE", "by": "agent"}) == "SE (AI)"
    # A person's note is not qualified, and the preview id depends on who wrote it.
    assert native_note(request(source, author="Scott Edwards"), "preview")["author"] == "Scott Edwards"
    assert native_note(request(source, author="Scott Edwards"), "preview")["preview_id"] != preview["preview_id"]


def test_workpaper_notes_keep_their_private_payload_and_stay_out_of_the_comment_reader(tmp_path):
    with pikepdf.new() as pdf:
        pdf.add_blank_page(page_size=(200, 200))
        page = pdf.pages[0]
        geom = PageGeom(crop=(0, 0, 200, 200), rotate=0)
        mark = appearance.make_mark(pdf, geom, {"kind": "note", "nx": 0.5, "ny": 0.5, "size": 20,
                                                "note": "workpaper", "author": "SE"}, "wpt-note-0001")
        plain = appearance.make_native_note(pdf, geom, {"nx": 0.25, "ny": 0.25, "author": "SE",
                                                        "contents": "ordinary"}, "plain-note")
        assert str(mark.Subtype) == str(plain.Subtype) == "/Text"
        assert "/WPT_Kind" in mark and "/WPT_Data" in mark
        assert not [key for key in plain.keys() if str(key).startswith("/WPT")]
        page.obj.Annots = Array([mark, plain])
        path = tmp_path / "both.pdf"
        pdf.save(path)
    listed = rows(path)
    assert [row["contents"] for row in listed] == ["ordinary"]


def test_source_hash_preview_id_and_destination_are_enforced(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source)
    cmd = request(source)
    preview = native_note(cmd, "preview")
    with pytest.raises(NoteRefusal, match="NOTE_SOURCE_CHANGED"):
        native_note({**cmd, "source_sha256": "0" * 64}, "preview")
    with pytest.raises(NoteRefusal, match="NOTE_SOURCE_CHANGED"):
        native_note({**cmd, "source_sha256": None}, "preview")
    for changed in ({"nx": 0.31}, {"contents": "Different"}, {"author": "Someone Else"}, {"by": "agent"},
                    {"binder_rotate": 90}, {"page_index": 1}):
        with pytest.raises(NoteRefusal, match="NOTE_SOURCE_CHANGED"):
            native_note({**cmd, **changed, "preview_id": preview["preview_id"],
                         "output_path": str(target)}, "apply")
    with pytest.raises(NoteRefusal, match="NOTE_SOURCE_CHANGED"):
        native_note({**cmd, "preview_id": "0" * 64, "output_path": str(target)}, "apply")
    assert not target.exists()
    occupied = tmp_path / "occupied.pdf"
    occupied.write_bytes(b"existing")
    with pytest.raises(NoteRefusal, match="NOTE_OUTPUT_EXISTS"):
        native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(occupied)}, "apply")
    assert occupied.read_bytes() == b"existing"
    with pytest.raises(NoteRefusal, match="NOTE_OUTPUT_EXISTS"):
        native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(source)}, "apply")
    with pytest.raises(NoteRefusal, match="NOTE_WRITE_FAILED"):
        native_note({**cmd, "preview_id": preview["preview_id"],
                     "output_path": str(tmp_path / "missing-folder" / "noted.pdf")}, "apply")
    with pytest.raises(NoteRefusal, match="NOTE_WRITE_FAILED"):
        native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(tmp_path / "noted.txt")}, "apply")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["occupied.pdf", "source.pdf"]


def test_source_changed_during_publication_is_refused_without_output(tmp_path, monkeypatch):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source)
    cmd = request(source)
    preview = native_note(cmd, "preview")
    real = native_note_copy.publish_new_pdf

    def swapped(output, data, *, before_publish=None):
        with source.open("ab") as stream:
            stream.write(b"\n% edited while the copy was being published\n")
        return real(output, data, before_publish=before_publish)

    monkeypatch.setattr(native_note_copy, "publish_new_pdf", swapped)
    with pytest.raises(NoteRefusal, match="NOTE_SOURCE_CHANGED"):
        native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert not target.exists() and [p.name for p in tmp_path.iterdir()] == ["source.pdf"]


def test_existing_destination_created_during_publication_is_never_replaced(tmp_path, monkeypatch):
    source, target = tmp_path / "source.pdf", tmp_path / "noted.pdf"
    document(source)
    cmd = request(source)
    preview = native_note(cmd, "preview")
    real = native_note_copy.publish_new_pdf

    def raced(output, data, *, before_publish=None):
        def create_then_check():
            target.write_bytes(b"won the race")
            if before_publish:
                before_publish()
        return real(output, data, before_publish=create_then_check)

    monkeypatch.setattr(native_note_copy, "publish_new_pdf", raced)
    with pytest.raises(NoteRefusal, match="NOTE_OUTPUT_EXISTS"):
        native_note({**cmd, "preview_id": preview["preview_id"], "output_path": str(target)}, "apply")
    assert target.read_bytes() == b"won the race"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".ledgerpdf-edit-")]


def javascript(pdf):
    action = Dictionary(S=Name.JavaScript, JS=String("app.alert('x')"))
    link = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 5, 5], A=action))
    pdf.pages[1].obj.Annots = Array([link])


def signed(pdf):
    pdf.Root.AcroForm = Dictionary(Fields=Array([]), SigFlags=3)


def layered(pdf):
    pdf.Root.OCProperties = Dictionary(OCGs=Array([]), D=Dictionary())


def attached(pdf):
    spec = pdf.make_indirect(Dictionary(Type=Name.Filespec, F=String("a.txt")))
    pdf.pages[1].obj.Annots = Array([pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name("/FileAttachment"), Rect=[0, 0, 5, 5], FS=spec))])


def nested_in_array(pdf):
    action = Dictionary(S=Name.Launch, F=String("x.exe"))
    pdf.pages[1].obj.Annots = Array([pdf.make_indirect(Dictionary(
        Type=Name.Annot, Subtype=Name.Link, Rect=[0, 0, 5, 5], Extra=Array([Array([action])])))])


def nested_in_stream(pdf):
    stream = pdf.make_stream(b"unrelated")
    stream.Meta = Dictionary(Inner=Array([Dictionary(JS=String("app.alert(1)"))]))
    pdf.Root.Extra = stream


def cyclic_but_safe(pdf):
    first = pdf.make_indirect(Dictionary(Name="first"))
    second = pdf.make_indirect(Dictionary(Other=first))
    first.Other = second
    pdf.Root.Extra = Array([first, second, first])


@pytest.mark.parametrize("make", [javascript, signed, layered, attached, nested_in_array, nested_in_stream])
def test_unsafe_or_hidden_documents_are_refused(tmp_path, make):
    source = tmp_path / "unsafe.pdf"
    document(source, extra=make)
    with pytest.raises(NoteRefusal, match="NOTE_UNSUPPORTED_PDF"):
        native_note({"path": str(source), "page_index": 0}, "info")
    with pytest.raises(NoteRefusal, match="NOTE_UNSUPPORTED_PDF"):
        native_note(request(source), "preview")


def test_reference_cycles_and_repeats_are_scanned_once_and_allowed(tmp_path):
    source = tmp_path / "cyclic.pdf"
    document(source, extra=cyclic_but_safe)
    assert native_note({"path": str(source), "page_index": 0}, "info")["page_count"] == 2


def test_scan_work_is_bounded(tmp_path, monkeypatch):
    source = tmp_path / "plain.pdf"
    document(source)
    monkeypatch.setattr(native_note_copy, "MAX_SCAN_WORK", 5)
    with pytest.raises(NoteRefusal, match="NOTE_UNSUPPORTED_PDF"):
        native_note({"path": str(source), "page_index": 0}, "info")


def test_encrypted_and_non_pdf_sources_are_refused(tmp_path):
    source = tmp_path / "locked.pdf"
    document(source)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.save(source, encryption=pikepdf.Encryption(user="", owner="owner"))
    with pytest.raises(NoteRefusal, match="NOTE_UNSUPPORTED_PDF"):
        native_note({"path": str(source), "page_index": 0}, "info")
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"not a pdf at all")
    with pytest.raises(NoteRefusal, match="NOTE_UNSUPPORTED_PDF"):
        native_note({"path": str(fake), "page_index": 0}, "info")
    with pytest.raises(NoteRefusal) as refused:
        native_note({"path": str(tmp_path / "absent.pdf"), "page_index": 0}, "info")
    assert "absent" not in str(refused.value)


def test_cli_dispatch_and_errors_carry_no_private_detail(tmp_path):
    source = tmp_path / "source.pdf"
    document(source)
    reply = handle({"cmd": "native_note_info", "path": str(source), "page_index": 0})
    assert reply["ok"] and reply["result"]["page_count"] == 2
    cmd = {"cmd": "native_note_preview", **request(source)}
    assert handle(cmd)["result"]["preview_id"]
