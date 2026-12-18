"""Authoring blank named text and checkbox fields on ordinary static PDFs."""
from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path

from PIL import Image
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import cli, form_author
from workpaper_engine.form_author import (FormAuthorRefusal, form_author_apply,
                                          form_author_preview)
from workpaper_engine.form_copy import (MAX_IMAGE_BYTES, form_batch_apply, form_batch_preview,
                                        form_fields, form_fill_apply, form_fill_preview)

TEXT = {"kind": "text", "name": "Client name", "page_number": 1, "rect": [0.1, 0.1, 0.4, 0.04]}
BOX = {"kind": "checkbox", "name": "Agree", "page_number": 1, "rect": [0.1, 0.2, 0.04, 0.03]}
SECOND = {"kind": "checkbox", "name": "Second page box", "page_number": 2,
          "rect": [0.3, 0.3, 0.05, 0.04]}
PNG = b"\x89PNG\r\n\x1a\n"


def make_pdf(path: Path, pages: int = 2) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for number in range(pages):
        canvas.drawString(72, 720, f"Static page {number + 1}")
        canvas.rect(60, 100, 200, 40)
        canvas.showPage()
    canvas.save()


def make_form(path: Path) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.drawString(72, 720, "Existing form")
    canvas.acroForm.textfield(name="First", tooltip="First", x=72, y=620, width=220, height=28,
                              value="Old", maxlen=40, borderStyle="solid", forceBorder=True)
    canvas.save()


def digest(path: Path) -> str:
    return sha256(Path(path).read_bytes()).hexdigest()


def request(path, fields, page: int = 1, **extra) -> dict:
    return {"path": str(path), "expected_sha256": digest(path), "fields": fields,
            "preview_page_number": page, **extra}


def author(source: Path, target: Path, fields, page: int = 1) -> dict:
    preview = form_author_preview(request(source, fields, page))
    return form_author_apply({**request(source, fields, page),
                              "preview_id": preview["preview_id"], "output_path": str(target)})


def edit(path: Path, change) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        change(pdf)
        pdf.save(path)


def render(path: Path, index: int) -> bytes:
    with pdfium.PdfDocument(path) as pdf:
        pdf.init_forms()
        return pdf[index].render(scale=1.5, draw_annots=True).to_pil().convert("RGB").tobytes()


def find(listing: dict, label: str) -> dict:
    return next(field for field in listing["fields"] if field["label"] == label)


def temporary_files(folder: Path) -> list[str]:
    return [item.name for item in folder.iterdir() if item.name.startswith(".ledgerpdf-edit-")]


def test_preview_binds_input_and_plan_and_shows_placement(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    original = source.read_bytes()
    preview = form_author_preview(request(source, [TEXT, BOX]))
    assert preview["source_sha256"] == digest(source)
    assert preview["page_count"] == 2 and preview["preview_page_number"] == 1
    assert preview["fields"] == [TEXT, BOX]
    assert preview["preview_id"] == form_author_preview(request(source, [TEXT, BOX]))["preview_id"]
    assert preview["preview_id"] != form_author_preview(request(source, [BOX, TEXT]))["preview_id"]
    assert preview["preview_id"] != form_author_preview(request(source, [TEXT]))["preview_id"]
    data = base64.b64decode(preview["page_png"])
    assert data.startswith(PNG) and len(data) <= MAX_IMAGE_BYTES
    image = Image.open(BytesIO(data)).convert("RGB")
    assert max(image.size) <= 1200
    x, y, w, h = TEXT["rect"]
    centre = image.getpixel((int((x + w / 2) * image.width), int((y + h / 2) * image.height)))
    assert centre != (255, 255, 255) and min(centre) > 200, centre  # tinted field, not page white
    assert image.getpixel((int(.9 * image.width), int(.9 * image.height))) == (255, 255, 255)
    other = form_author_preview(request(source, [TEXT, BOX], page=2))
    assert other["preview_id"] == preview["preview_id"] and other["page_png"] != preview["page_png"]
    assert source.read_bytes() == original
    assert temporary_files(tmp_path) == []


def test_apply_publishes_genuine_blank_widgets_and_preserves_pages(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "authored.pdf"
    make_pdf(source)
    original = source.read_bytes()
    saved = author(source, target, [TEXT, BOX, SECOND])
    assert saved["output_sha256"] == digest(target) and saved["page_count"] == 2
    assert saved["fields"] == [TEXT, BOX, SECOND] and "page_png" not in saved
    assert saved["output_path"] == str(target)
    assert source.read_bytes() == original and temporary_files(tmp_path) == []
    with pikepdf.open(source) as old, pikepdf.open(target) as new:
        assert len(new.pages) == len(old.pages) == 2
        for before, after in zip(old.pages, new.pages):
            assert before.Contents.read_bytes() == after.Contents.read_bytes()
            assert [float(v) for v in before.MediaBox] == [float(v) for v in after.MediaBox]
        acro = new.Root.AcroForm
        assert not bool(acro.get("/NeedAppearances", False))
        assert [str(field.T) for field in acro.Fields] == [TEXT["name"], BOX["name"], SECOND["name"]]
        text, box, second = list(acro.Fields)
        assert text.Subtype == Name.Widget and text.FT == Name.Tx and Name.V not in text
        assert text.P.objgen == new.pages[0].obj.objgen and int(text.F) == 4
        expected = [61.2, 681.12, 306.0, 712.8]
        assert [float(v) for v in text.Rect] == pytest.approx(expected, abs=2e-4)
        assert box.FT == Name.Btn and box.V == Name.Off and box.AS == Name.Off
        assert set(box.AP.N.keys()) == {"/Off", "/Yes"}
        assert second.P.objgen == new.pages[1].obj.objgen
        assert [str(a.T) for a in new.pages[0].Annots] == [TEXT["name"], BOX["name"]]
        assert [str(a.T) for a in new.pages[1].Annots] == [SECOND["name"]]
        # Each state is a complete, self-contained form XObject.
        for state in ("/Off", "/Yes"):
            stream = box.AP.N[state]
            assert stream.Subtype == Name.Form and len(stream.BBox) == 4
            assert Name.Resources in stream and b" re" in stream.read_bytes()
        assert b" m" in box.AP.N["/Yes"].read_bytes() and b" m" not in box.AP.N["/Off"].read_bytes()
        assert b"/Tx BMC" in text.AP.N.read_bytes() and Name.Font in text.AP.N.Resources
    assert render(source, 1) != render(target, 1)  # page two gained a widget
    assert render(source, 0) != render(target, 0)


def test_fill_save_and_reopen_with_existing_tools(tmp_path):
    source, authored = tmp_path / "source.pdf", tmp_path / "authored.pdf"
    make_pdf(source)
    author(source, authored, [TEXT, BOX, SECOND])
    listing = form_fields({"path": str(authored), "page_index": 0})
    assert [(f["label"], f["kind"], f["value"]) for f in listing["fields"]] == [
        (TEXT["name"], "text", ""), (BOX["name"], "checkbox", False)]
    for item, spec in zip(listing["fields"], (TEXT, BOX)):
        assert all(abs(a - b) < 1e-5 for a, b in zip(item["rect"], spec["rect"]))
    text, box = find(listing, TEXT["name"]), find(listing, BOX["name"])
    single = {"path": str(authored), "page_index": 0, "source_sha256": listing["source_sha256"],
              "field_id": text["id"], "value": "Acme Co"}
    filled = tmp_path / "filled-text.pdf"
    form_fill_apply({**single, "preview_id": form_fill_preview(single)["preview_id"],
                     "output_path": str(filled)})
    assert find(form_fields({"path": str(filled), "page_index": 0}), TEXT["name"])["value"] == "Acme Co"

    plan = {"path": str(authored), "source_sha256": listing["source_sha256"], "changes": [
        {"page_index": 0, "field_id": text["id"], "value": "Acme Co"},
        {"page_index": 0, "field_id": box["id"], "value": True}]}
    both = tmp_path / "filled-both.pdf"
    form_batch_apply({**plan, "preview_id": form_batch_preview(plan)["preview_id"],
                      "output_path": str(both)})
    reread = form_fields({"path": str(both), "page_index": 0})
    assert find(reread, TEXT["name"])["value"] == "Acme Co"
    assert find(reread, BOX["name"])["value"] is True
    with pikepdf.open(both) as pdf:
        checkbox = list(pdf.Root.AcroForm.Fields)[1]
        assert checkbox.V == checkbox.AS == Name.Yes
    # A saved, filled form accepts another authoring pass and keeps its values.
    more = tmp_path / "more.pdf"
    extra = {"kind": "text", "name": "Notes", "page_number": 2, "rect": [0.1, 0.5, 0.4, 0.04]}
    author(both, more, [extra])
    after = form_fields({"path": str(more), "page_index": 0})
    assert find(after, TEXT["name"])["value"] == "Acme Co" and find(after, BOX["name"])["value"] is True
    assert find(form_fields({"path": str(more), "page_index": 1}), "Notes")["value"] == ""


def test_existing_form_is_kept_and_names_cannot_collide(tmp_path):
    source, target = tmp_path / "form.pdf", tmp_path / "authored.pdf"
    make_form(source)
    new = {"kind": "checkbox", "name": "Extra", "page_number": 1, "rect": [0.1, 0.1, 0.04, 0.03]}
    author(source, target, [new])
    listing = form_fields({"path": str(target), "page_index": 0})
    assert find(listing, "First")["value"] == "Old" and find(listing, "Extra")["value"] is False
    clash = {**new, "name": "First"}
    with pytest.raises(FormAuthorRefusal, match="FORM_NAME_CONFLICT"):
        form_author_preview(request(source, [clash]))
    overlap = {**new, "rect": [0.12, 0.17, 0.04, 0.03]}  # on top of First (y 620..648 of 792)
    with pytest.raises(FormAuthorRefusal, match="FORM_INVALID_VALUE"):
        form_author_preview(request(source, [overlap]))


def test_cropbox_offset_is_mapped_to_user_space(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "authored.pdf"
    make_pdf(source, pages=1)
    edit(source, lambda pdf: setattr(pdf.pages[0].obj, "CropBox", Array([50, 60, 562, 732])))
    box = {"kind": "checkbox", "name": "Offset", "page_number": 1, "rect": [0.25, 0.25, 0.25, 0.1]}
    author(source, target, [box])
    with pikepdf.open(target) as pdf:
        widget = pdf.pages[0].Annots[0]
        assert [float(v) for v in widget.Rect] == pytest.approx([178, 496.8, 306, 564], abs=2e-4)
    item = form_fields({"path": str(target), "page_index": 0})["fields"][0]
    assert all(abs(a - b) < 1e-5 for a, b in zip(item["rect"], box["rect"]))


def test_rotated_page_checkbox_is_upright_and_fillable(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "authored.pdf"
    make_pdf(source)
    edit(source, lambda pdf: setattr(pdf.pages[1].obj, "Rotate", 90))
    box = {"kind": "checkbox", "name": "Turned", "page_number": 2, "rect": [0.05, 0.05, 0.1, 0.1]}
    author(source, target, [box])
    with pikepdf.open(target) as pdf:
        widget = pdf.pages[1].Annots[0]
        assert [float(v) for v in widget.Rect] == pytest.approx([30.6, 39.6, 91.8, 118.8], abs=2e-4)
        assert int(widget.MK.R) == 90
        off = widget.AP.N["/Off"]
        assert [float(v) for v in off.Matrix] == [0, 1, -1, 0, 0, 0]
        assert [float(v) for v in off.BBox] == pytest.approx([0, 0, 79.2, 61.2], abs=2e-4)
    listing = form_fields({"path": str(target), "page_index": 1})
    item = find(listing, "Turned")
    assert all(abs(a - b) < 1e-5 for a, b in zip(item["rect"], box["rect"]))
    spec = {"path": str(target), "page_index": 1, "source_sha256": listing["source_sha256"],
            "field_id": item["id"], "value": True}
    out = tmp_path / "checked.pdf"
    form_fill_apply({**spec, "preview_id": form_fill_preview(spec)["preview_id"], "output_path": str(out)})
    assert find(form_fields({"path": str(out), "page_index": 1}), "Turned")["value"] is True


def test_unsupported_pages_are_refused(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    # Invalid rotation angle must be refused cleanly.
    edit(source, lambda pdf: setattr(pdf.pages[1].obj, "Rotate", 45))
    rotated_text = {**TEXT, "page_number": 2}
    with pytest.raises(FormAuthorRefusal, match="FORM_UNSUPPORTED_PAGE"):
        form_author_preview(request(source, [rotated_text]))
    # Zero or negative /UserUnit must be refused cleanly.
    unit = tmp_path / "unit.pdf"
    make_pdf(unit, pages=1)
    edit(unit, lambda pdf: setattr(pdf.pages[0].obj, "UserUnit", 0))
    with pytest.raises(FormAuthorRefusal, match="FORM_UNSUPPORTED_PAGE"):
        form_author_preview(request(unit, [BOX]))


def test_rotated_page_text_and_positive_user_unit_supported(tmp_path):
    rotated = tmp_path / "rotated.pdf"
    make_pdf(rotated)
    edit(rotated, lambda pdf: setattr(pdf.pages[1].obj, "Rotate", 90))
    rotated_text = {**TEXT, "page_number": 2}
    out_rot = tmp_path / "out-rot.pdf"
    author(rotated, out_rot, [rotated_text])
    with pikepdf.open(out_rot) as pdf:
        w = pdf.pages[1].Annots[0]
        assert int(w.MK.R) == 90
        assert [float(v) for v in w.AP.N.Matrix] == [0, 1, -1, 0, 0, 0]
    listing = form_fields({"path": str(out_rot), "page_index": 1})
    item = find(listing, TEXT["name"])
    assert item["kind"] == "text"
    # Fill -> save -> reopen round-trip on rotated text field (AF-author1-1, AF-tests-7).
    filled_rot = tmp_path / "filled-rot.pdf"
    spec = {"path": str(out_rot), "page_index": 1, "source_sha256": listing["source_sha256"],
            "field_id": item["id"], "value": "Sideways"}
    form_fill_apply({**spec, "preview_id": form_fill_preview(spec)["preview_id"], "output_path": str(filled_rot)})
    assert find(form_fields({"path": str(filled_rot), "page_index": 1}), TEXT["name"])["value"] == "Sideways"

    unit = tmp_path / "unit.pdf"
    make_pdf(unit, pages=1)
    edit(unit, lambda pdf: setattr(pdf.pages[0].obj, "UserUnit", 2))
    out_unit = tmp_path / "out-unit.pdf"
    author(unit, out_unit, [BOX])
    with pikepdf.open(out_unit) as pdf:
        box_w = pdf.pages[0].Annots[0]
        r_vals = [float(v) for v in box_w.Rect]
        assert (r_vals[2] - r_vals[0]) == pytest.approx(612 * BOX["rect"][2], abs=1e-2)
    assert find(form_fields({"path": str(out_unit), "page_index": 0}), BOX["name"])["kind"] == "checkbox"


def _many():
    return [{"kind": "checkbox", "name": f"Box {n}", "page_number": 1,
             "rect": [0.01, 0.002 * n, 0.02, 0.001]} for n in range(101)]


INVALID = {
    "empty": [],
    "not-a-list": "fields",
    "unknown-kind": [{**TEXT, "kind": "radio"}],
    "extra-key": [{**TEXT, "extra": 1}],
    "missing-key": [{k: v for k, v in TEXT.items() if k != "name"}],
    "blank-name": [{**TEXT, "name": ""}],
    "dotted-name": [{**TEXT, "name": "a.b"}],
    "edge-space": [{**TEXT, "name": " lead"}],
    "long-name": [{**TEXT, "name": "n" * 121}],
    "non-ascii-name": [{**TEXT, "name": "Naïve"}],
    "control-name": [{**TEXT, "name": "a\tb"}],
    "numeric-name": [{**TEXT, "name": 7}],
    "duplicate-name": [TEXT, {**BOX, "name": TEXT["name"]}],
    "page-zero": [{**TEXT, "page_number": 0}],
    "page-past-end": [{**TEXT, "page_number": 3}],
    "page-bool": [{**TEXT, "page_number": True}],
    "page-float": [{**TEXT, "page_number": 1.0}],
    "rect-short": [{**TEXT, "rect": [0.1, 0.1, 0.4]}],
    "rect-outside": [{**TEXT, "rect": [0.8, 0.1, 0.4, 0.04]}],
    "rect-below": [{**TEXT, "rect": [0.1, 0.98, 0.4, 0.04]}],
    "rect-negative": [{**TEXT, "rect": [-0.1, 0.1, 0.4, 0.04]}],
    "rect-zero-width": [{**TEXT, "rect": [0.1, 0.1, 0, 0.04]}],
    "rect-nan": [{**TEXT, "rect": [float("nan"), 0.1, 0.4, 0.04]}],
    "rect-infinite": [{**TEXT, "rect": [0.1, 0.1, float("inf"), 0.04]}],
    "rect-bool": [{**TEXT, "rect": [True, 0.1, 0.4, 0.04]}],
    "rect-string": [{**TEXT, "rect": ["0.1", 0.1, 0.4, 0.04]}],
    "text-too-small": [{**TEXT, "rect": [0.1, 0.1, 0.02, 0.02]}],
    "checkbox-too-small": [{**BOX, "rect": [0.1, 0.1, 0.005, 0.005]}],
    "overlap": [TEXT, {**BOX, "rect": [0.2, 0.11, 0.04, 0.02]}],
    "too-many": _many(),
}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_plans_are_refused_without_output(tmp_path, case):
    source, target = tmp_path / "source.pdf", tmp_path / "refused.pdf"
    make_pdf(source)
    original = source.read_bytes()
    fields = INVALID[case]
    with pytest.raises(FormAuthorRefusal, match="FORM_"):
        form_author_preview(request(source, fields))
    with pytest.raises(FormAuthorRefusal, match="FORM_"):
        form_author_apply({**request(source, fields), "preview_id": "0" * 64, "output_path": str(target)})
    assert source.read_bytes() == original and not target.exists()
    assert temporary_files(tmp_path) == []


@pytest.mark.parametrize("change", ["no-hash", "bad-hash", "preview-page-zero", "preview-page-past-end",
                                    "preview-page-bool", "missing-source"])
def test_bad_request_envelope_is_refused(tmp_path, change):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    command = request(source, [TEXT])
    if change == "no-hash": del command["expected_sha256"]
    if change == "bad-hash": command["expected_sha256"] = "xyz"
    if change == "preview-page-zero": command["preview_page_number"] = 0
    if change == "preview-page-past-end": command["preview_page_number"] = 3
    if change == "preview-page-bool": command["preview_page_number"] = True
    if change == "missing-source": command["path"] = str(tmp_path / "missing.pdf")
    with pytest.raises(FormAuthorRefusal, match="FORM_"):
        form_author_preview(command)


def test_changed_source_or_plan_or_preview_is_refused(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "authored.pdf"
    make_pdf(source)
    command = request(source, [TEXT, BOX])
    preview = form_author_preview(command)
    apply = {**command, "preview_id": preview["preview_id"], "output_path": str(target)}
    for bad in ({**apply, "fields": [BOX, TEXT]}, {**apply, "fields": [TEXT]},
                {**apply, "fields": [TEXT, {**BOX, "rect": [0.1, 0.21, 0.04, 0.03]}]},
                {**apply, "preview_id": "0" * 64}, {**apply, "preview_id": None},
                {key: value for key, value in apply.items() if key != "preview_id"}):
        with pytest.raises(FormAuthorRefusal, match="FORM_SOURCE_CHANGED"):
            form_author_apply(bad)
    assert not target.exists()
    original = source.read_bytes()
    source.write_bytes(original + b"\n% changed after preview\n")
    changed = source.read_bytes()
    with pytest.raises(FormAuthorRefusal, match="FORM_SOURCE_CHANGED"):
        form_author_apply(apply)
    # A new revision needs its own hash and its own preview.
    refreshed = request(source, [TEXT, BOX])
    with pytest.raises(FormAuthorRefusal, match="FORM_SOURCE_CHANGED"):
        form_author_apply({**refreshed, "preview_id": preview["preview_id"], "output_path": str(target)})
    assert source.read_bytes() == changed and not target.exists()
    assert temporary_files(tmp_path) == []


def test_output_collision_and_publication_race_leave_nothing(tmp_path, monkeypatch):
    source, target = tmp_path / "source.pdf", tmp_path / "authored.pdf"
    make_pdf(source)
    command = request(source, [TEXT])
    apply = {**command, "preview_id": form_author_preview(command)["preview_id"],
             "output_path": str(target)}
    target.write_bytes(b"existing")
    with pytest.raises(FormAuthorRefusal, match="FORM_OUTPUT_EXISTS"):
        form_author_apply(apply)
    assert target.read_bytes() == b"existing"
    target.unlink()
    for bad in ("out.txt", "", None, 5):
        with pytest.raises(FormAuthorRefusal, match="FORM_INVALID_VALUE"):
            form_author_apply({**apply, "output_path": bad})
    real = form_author.publish_new_pdf

    def racing(output, data, *, before_publish=None):
        source.write_bytes(source.read_bytes() + b"\n% raced\n")
        return real(output, data, before_publish=before_publish)

    monkeypatch.setattr(form_author, "publish_new_pdf", racing)
    with pytest.raises(FormAuthorRefusal, match="FORM_SOURCE_CHANGED"):
        form_author_apply(apply)
    assert not target.exists() and temporary_files(tmp_path) == []


def test_unsafe_documents_are_refused_without_mutation(tmp_path):
    base = tmp_path / "base.pdf"
    make_pdf(base, pages=1)
    box = {**BOX}
    cases = {}

    encrypted = tmp_path / "encrypted.pdf"
    with pikepdf.open(base) as pdf:
        pdf.save(encrypted, encryption=pikepdf.Encryption(user="user", owner="owner"))
    cases["encrypted"] = encrypted

    scripted = tmp_path / "scripted.pdf"
    with pikepdf.open(base) as pdf:
        pdf.Root.OpenAction = Dictionary({"/S": Name("/JavaScript"), "/JS": String("app.alert(1)")})
        pdf.save(scripted)
    cases["scripted"] = scripted

    layered = tmp_path / "layered.pdf"
    with pikepdf.open(base) as pdf:
        pdf.Root.OCProperties = Dictionary({"/OCGs": Array([])})
        pdf.save(layered)
    cases["layered"] = layered

    authored = tmp_path / "authored.pdf"
    author(base, authored, [box])
    dynamic = tmp_path / "dynamic.pdf"
    with pikepdf.open(authored) as pdf:
        pdf.Root.AcroForm.NeedAppearances = True
        pdf.save(dynamic)
    cases["need-appearances"] = dynamic
    orphaned = tmp_path / "orphaned.pdf"
    with pikepdf.open(authored) as pdf:
        del pdf.Root.AcroForm
        pdf.save(orphaned)
    cases["orphaned-widget"] = orphaned

    not_pdf = tmp_path / "not.pdf"
    not_pdf.write_bytes(b"plain text")
    cases["not-a-pdf"] = not_pdf

    for name, path in cases.items():
        before = path.read_bytes()
        target = tmp_path / f"{name}-out.pdf"
        other = {**BOX, "name": "Another", "rect": [0.5, 0.5, 0.04, 0.03]}
        command = {"path": str(path), "expected_sha256": digest(path), "fields": [other],
                   "preview_page_number": 1}
        with pytest.raises(FormAuthorRefusal, match="FORM_"):
            form_author_preview(command)
        with pytest.raises(FormAuthorRefusal, match="FORM_"):
            form_author_apply({**command, "preview_id": "0" * 64, "output_path": str(target)})
        assert path.read_bytes() == before and not target.exists(), name
    assert temporary_files(tmp_path) == []


def test_preview_raster_is_bounded():
    noise = Image.frombytes("RGB", (1200, 1600), os.urandom(1200 * 1600 * 3))
    data = base64.b64decode(form_author._preview_png(noise))
    assert data.startswith(PNG) and len(data) <= MAX_IMAGE_BYTES
    assert max(Image.open(BytesIO(data)).size) <= 1200


def test_cli_dispatch_and_refusal_shape(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    reply = cli.handle({"cmd": "form_author_preview", **request(source, [TEXT])})
    assert reply["ok"] is True and len(reply["result"]["preview_id"]) == 64
    with pytest.raises(FormAuthorRefusal, match="FORM_INVALID_VALUE"):
        cli.handle({"cmd": "form_author_apply", **request(source, []), "preview_id": "0" * 64,
                    "output_path": str(tmp_path / "x.pdf")})


def test_scan_object_cap_is_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(form_author, "MAX_SCAN_OBJECTS", 0)
    source = tmp_path / "source.pdf"
    make_pdf(source, pages=1)
    with pytest.raises(FormAuthorRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_author_preview(request(source, [TEXT]))
