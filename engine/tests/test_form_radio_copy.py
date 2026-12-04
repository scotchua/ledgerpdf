"""Ordinary radio groups retain static states and change only chosen apertures."""
from __future__ import annotations

import base64
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import zlib

from PIL import Image, ImageChops
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_copy import (FormCopyRefusal, form_batch_apply,
                                        form_batch_preview, form_fields,
                                        form_fill_apply, form_fill_preview)
import workpaper_engine.form_copy as form_copy


def make_radio_form(path: Path) -> None:
    """Three same-page choices plus independent fields and a second-page group."""
    canvas = Canvas(str(path), pagesize=(600, 800), invariant=1)
    canvas.setFont("Helvetica", 12)
    canvas.drawString(70, 720, "Payment method")
    for y, value, selected in ((620, "ACH", True), (580, "Check", False),
                                (540, "Wire", False)):
        canvas.acroForm.radio(name="Payment", tooltip="Payment", value=value,
                              selected=selected, x=70, y=y, size=18,
                              buttonStyle="circle", forceBorder=True)
        canvas.drawString(102, y+3, value)
    canvas.acroForm.textfield(name="Clerk", tooltip="Clerk", x=240, y=590,
                              width=150, height=28, value="Old", forceBorder=True)
    canvas.acroForm.checkbox(name="Ready", tooltip="Ready", x=240, y=540,
                             checked=False, forceBorder=True)
    canvas.showPage()
    canvas.drawString(70, 720, "Approval")
    for y, value, selected in ((620, "Approve", True), (580, "Decline", False)):
        canvas.acroForm.radio(name="Approval", tooltip="Approval", value=value,
                              selected=selected, x=70, y=y, size=18,
                              buttonStyle="circle", forceBorder=True)
        canvas.drawString(102, y+3, value)
    canvas.save()


def _field(listing: dict, label: str) -> dict:
    return next(item for item in listing["fields"] if item["label"] == label)


def _command(source: Path, listing: dict, field: dict, value: str) -> dict:
    return {"path": str(source), "page_index": listing["page_index"],
            "source_sha256": listing["source_sha256"], "field_id": field["id"],
            "value": value}


def _save_over(path: Path, edit) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        edit(pdf)
        pdf.save(path)


def _ap_signature(widget) -> tuple:
    entries = []
    for mode, states in widget.AP.items():
        variants = [("", states)] if isinstance(states, Stream) else list(states.items())
        for state, stream in variants:
            entries.append((str(mode), str(state), stream.read_bytes(),
                            str(stream.get(Name("/BBox"))), str(stream.get(Name("/Resources")))))
    return tuple(sorted(entries))


def _pdfium_image(path: Path, page: int) -> Image.Image:
    with pdfium.PdfDocument(path) as document:
        document.init_forms()
        current = document[page]
        try:
            bitmap = current.render(scale=2, draw_annots=True)
            try:
                return bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            current.close()


def _poppler_image(path: Path, page: int, target: Path) -> Image.Image:
    if not shutil.which("pdftoppm"):
        pytest.skip("Poppler is not installed on this test host")
    subprocess.run(["pdftoppm", "-f", str(page+1), "-l", str(page+1), "-r", "144",
                    "-png", "-singlefile", str(path), str(target)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with Image.open(target.with_suffix(".png")) as image:
        return image.convert("RGB")


def _box(rect: list[float], image: Image.Image, pad: int = 0) -> tuple[int, int, int, int]:
    x, y, w, h = rect
    return (max(0, int(x*image.width)-pad), max(0, int(y*image.height)-pad),
            min(image.width, int((x+w)*image.width+1)+pad),
            min(image.height, int((y+h)*image.height+1)+pad))


def _assert_only_radio_apertures_changed(before: Image.Image, after: Image.Image,
                                         options: list[dict], old: str, new: str) -> None:
    assert before.size == after.size
    difference = ImageChops.difference(before, after)
    allowed = []
    for option in options:
        region = _box(option["rect"], before)
        if option["value"] in (old, new):
            assert difference.crop(region).getbbox() is not None, option["value"]
            allowed.append(_box(option["rect"], before, pad=4))
        else:
            assert difference.crop(region).getbbox() is None, option["value"]
    for region in allowed:
        difference.paste((0, 0, 0), region)
    assert difference.getbbox() is None


def test_radio_single_saved_states_and_two_viewer_pixels(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    make_radio_form(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0,
                           "include_page_image": True})
    radio = _field(listing, "Payment")
    assert radio["kind"] == "radio" and radio["value"] == "ACH"
    assert [option["value"] for option in radio["options"]] == ["ACH", "Check", "Wire"]
    assert [option["label"] for option in radio["options"]] == ["ACH", "Check", "Wire"]
    assert all(len(option["rect"]) == 4 and all(0 <= n <= 1 for n in option["rect"])
               for option in radio["options"])
    assert base64.b64decode(listing["page_png"]).startswith(b"\x89PNG")
    spec = _command(source, listing, radio, "Check")
    preview = form_fill_preview(spec)
    assert preview["before"] == "ACH" and preview["after"] == "Check"
    assert preview["rect"] == radio["rect"]
    assert base64.b64decode(preview["before_png"]).startswith(b"\x89PNG")
    assert preview["before_png"] != preview["after_png"]
    result = form_fill_apply({**spec, "preview_id": preview["preview_id"],
                              "output_path": str(output)})
    assert result["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original
    assert "before_png" not in result and "after_png" not in result
    reopened = form_fields({"path": str(output), "page_index": 0})
    assert _field(reopened, "Payment")["value"] == "Check"
    assert _field(reopened, "Payment")["options"] == radio["options"]
    for name in ("Clerk", "Ready"):
        assert _field(reopened, name)["value"] == _field(listing, name)["value"]
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        assert len(new.pages) == 2 and new.check_pdf_syntax() == []
        old_radio, new_radio = old.Root.AcroForm.Fields[0], new.Root.AcroForm.Fields[0]
        assert old_radio.V == Name("/ACH") and new_radio.V == Name("/Check")
        assert [kid.AS for kid in old_radio.Kids] == [Name("/ACH"), Name("/Off"), Name("/Off")]
        assert [kid.AS for kid in new_radio.Kids] == [Name("/Off"), Name("/Check"), Name("/Off")]
        assert [_ap_signature(kid) for kid in new_radio.Kids] == [_ap_signature(kid) for kid in old_radio.Kids]
        assert old.pages[0].Contents.read_bytes() == new.pages[0].Contents.read_bytes()
        assert old.pages[1].Contents.read_bytes() == new.pages[1].Contents.read_bytes()
        for original_field, saved_field in zip(old.Root.AcroForm.Fields[1:], new.Root.AcroForm.Fields[1:]):
            assert original_field.get(Name("/V")) == saved_field.get(Name("/V"))
            if Name("/AP") in original_field:
                assert _ap_signature(original_field) == _ap_signature(saved_field)
    for viewer in (_pdfium_image,):
        _assert_only_radio_apertures_changed(viewer(source, 0), viewer(output, 0),
                                             radio["options"], "ACH", "Check")
        assert ImageChops.difference(viewer(source, 1), viewer(output, 1)).getbbox() is None
    _assert_only_radio_apertures_changed(
        _poppler_image(source, 0, tmp_path / "before"),
        _poppler_image(output, 0, tmp_path / "after"), radio["options"], "ACH", "Check")
    assert ImageChops.difference(_poppler_image(source, 1, tmp_path / "before2"),
                                 _poppler_image(output, 1, tmp_path / "after2")).getbbox() is None


def test_radio_blank_label_batch_and_stale_refusals(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "batch.pdf"
    make_radio_form(source)
    def blank(pdf):
        group = pdf.Root.AcroForm.Fields[0]
        del group[Name("/V")]
        for kid in group.Kids:
            kid.AS = Name("/Off")
        group.Kids[1].TU = String("Pay by check")
    _save_over(source, blank)
    first = form_fields({"path": str(source), "page_index": 0})
    second = form_fields({"path": str(source), "page_index": 1})
    payment, clerk, ready = (_field(first, label) for label in ("Payment", "Clerk", "Ready"))
    approval = _field(second, "Approval")
    assert payment["value"] == ""
    assert payment["options"][1]["label"] == "Pay by check"
    assert approval["value"] == "Approve"
    changes = [{"page_index": 0, "field_id": payment["id"], "value": "Check"},
               {"page_index": 0, "field_id": clerk["id"], "value": "New"},
               {"page_index": 0, "field_id": ready["id"], "value": True},
               {"page_index": 1, "field_id": approval["id"], "value": "Decline"}]
    command = {"path": str(source), "source_sha256": first["source_sha256"],
               "changes": changes, "include_images": False}
    preview = form_batch_preview(command)
    assert [(row["kind"], row["before"], row["after"]) for row in preview["changes"]] == [
        ("radio", "", "Check"), ("text", "Old", "New"),
        ("checkbox", False, True), ("radio", "Approve", "Decline")]
    for altered in ({**command, "changes": list(reversed(changes)), "preview_id": preview["preview_id"]},
                    {**command, "changes": changes[:-1], "preview_id": preview["preview_id"]},
                    {**command, "preview_id": "0"*64}):
        with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
            form_batch_apply({**altered, "output_path": str(output)})
    assert not output.exists()
    applied = form_batch_apply({**command, "preview_id": preview["preview_id"],
                                "output_path": str(output)})
    assert applied["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    after_first = form_fields({"path": str(output), "page_index": 0})
    after_second = form_fields({"path": str(output), "page_index": 1})
    assert [_field(after_first, label)["value"] for label in ("Payment", "Clerk", "Ready")] == [
        "Check", "New", True]
    assert _field(after_second, "Approval")["value"] == "Decline"
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        assert [_ap_signature(kid) for kid in old.Root.AcroForm.Fields[0].Kids] == [
            _ap_signature(kid) for kid in new.Root.AcroForm.Fields[0].Kids]
        assert [kid.AS for kid in new.Root.AcroForm.Fields[0].Kids] == [
            Name("/Off"), Name("/Check"), Name("/Off")]


@pytest.mark.parametrize("damage", [
    "duplicate_state", "other_page", "readonly", "hidden", "opt", "wrong_as",
    "action", "signature", "pushbutton", "unison", "unsupported_name",
])
def test_radio_refuses_ambiguous_protected_or_dynamic_forms(tmp_path, damage):
    source = tmp_path / "radio.pdf"
    make_radio_form(source)
    def mutate(pdf):
        group = pdf.Root.AcroForm.Fields[0]
        kids = group.Kids
        if damage == "duplicate_state":
            for mode in kids[1].AP:
                states = kids[1].AP[Name(mode)]
                states[Name("/ACH")] = states[Name("/Check")]
                del states[Name("/Check")]
        elif damage == "other_page":
            pdf.pages[0].Annots.remove(kids[2])
            pdf.pages[1].Annots.append(kids[2])
            kids[2].P = pdf.pages[1].obj
        elif damage == "readonly":
            group.Ff = int(group.Ff) | 1
        elif damage == "hidden":
            kids[1].F = 2
        elif damage == "opt":
            group.Opt = Array([String("ACH"), String("Check"), String("Wire")])
        elif damage == "wrong_as":
            kids[1].AS = Name("/Check")
        elif damage == "action":
            kids[1].AA = Dictionary()
        elif damage == "signature":
            pdf.Root.Perms = Dictionary()
        elif damage == "pushbutton":
            group.Ff = int(group.Ff) | (1 << 16)
        elif damage == "unison":
            group.Ff = int(group.Ff) | (1 << 25)
        elif damage == "unsupported_name":
            for mode in kids[1].AP:
                states = kids[1].AP[Name(mode)]
                states[Name("/Unsafe#20Name")] = states[Name("/Check")]
                del states[Name("/Check")]
    _save_over(source, mutate)
    with pytest.raises(FormCopyRefusal, match="FORM_(UNSUPPORTED_FIELD|PROTECTED_FIELD|UNSAFE_DOCUMENT)"):
        form_fields({"path": str(source), "page_index": 0})


def test_checkbox_in_gap_between_radio_widgets_does_not_block_preview(tmp_path):
    source = tmp_path / "between.pdf"
    make_radio_form(source)
    def place_between(pdf):
        other = next(field for field in pdf.Root.AcroForm.Fields if str(field.T) == "Ready")
        other.Rect = Array([70, 601, 88, 617])
    _save_over(source, place_between)
    info = form_fields({"path": str(source), "page_index": 0})
    radio = _field(info, "Payment")
    preview = form_batch_preview({"path": str(source), "source_sha256": info["source_sha256"],
                                  "changes": [{"page_index": 0, "field_id": radio["id"], "value": "Check"}]})
    assert preview["changes"][0]["after"] == "Check"


def test_physically_adjacent_radio_widgets_switch_without_touching_third(tmp_path):
    source, output = tmp_path / "adjacent.pdf", tmp_path / "adjacent-saved.pdf"
    canvas = Canvas(str(source), pagesize=(600, 800), invariant=1)
    for y, value, selected in ((620, "ACH", True), (601, "Check", False),
                               (582, "Wire", False)):
        canvas.acroForm.radio(name="Payment", tooltip="Payment", value=value,
                              selected=selected, x=70, y=y, size=18,
                              buttonStyle="circle", forceBorder=True)
        canvas.drawString(102, y + 3, value)
    canvas.save()
    original = source.read_bytes()
    listed = form_fields({"path": str(source), "page_index": 0})
    radio = _field(listed, "Payment")
    assert [option["value"] for option in radio["options"]] == ["ACH", "Check", "Wire"]
    for first, second in zip(radio["options"], radio["options"][1:]):
        assert first["rect"][1] + first["rect"][3] < second["rect"][1]
    spec = _command(source, listed, radio, "Check")
    preview = form_fill_preview({**spec, "include_images": False})
    assert preview["after"] == "Check"
    form_fill_apply({**spec, "preview_id": preview["preview_id"],
                     "output_path": str(output), "include_images": False})
    assert source.read_bytes() == original
    assert _field(form_fields({"path": str(output), "page_index": 0}), "Payment")["value"] == "Check"
    _assert_only_radio_apertures_changed(_pdfium_image(source, 0), _pdfium_image(output, 0),
                                         radio["options"], "ACH", "Check")
    _assert_only_radio_apertures_changed(
        _poppler_image(source, 0, tmp_path / "adjacent-before"),
        _poppler_image(output, 0, tmp_path / "adjacent-after"),
        radio["options"], "ACH", "Check")

    # A single changed raster pixel in the untouched, adjacent third option
    # must still fail even though it falls in Check's three-pixel allowance.
    before, after = Image.new("RGB", (1200, 1600), "white"), Image.new("RGB", (1200, 1600), "white")
    for option in radio["options"][:2]:
        x, y, w, h = option["rect"]
        after.putpixel((int((x + w/2) * 1200), int((y + h/2) * 1600)), (0, 0, 0))
    third = _box(radio["options"][2]["rect"], after)
    after.putpixel((third[0] + 1, third[1]), (0, 0, 0))
    row = {"field_id": radio["id"], "kind": "radio", "rect": radio["rect"],
           "before": "ACH", "after": "Check"}
    with pytest.raises(FormCopyRefusal, match="FORM_RENDER_MISMATCH"):
        form_copy._verify_visual_changes(before, after, (600, 800), [row],
            [{"id": radio["id"], "kind": "radio", "rect": radio["rect"],
              "options": radio["options"]}], None, batch=False)


def test_radio_rejects_physically_overlapping_widgets(tmp_path):
    source = tmp_path / "overlap.pdf"
    make_radio_form(source)
    def overlap(pdf):
        pdf.Root.AcroForm.Fields[0].Kids[1].Rect = Array([70, 610, 88, 628])
    _save_over(source, overlap)
    with pytest.raises(FormCopyRefusal, match="Radio widget apertures overlap"):
        form_fields({"path": str(source), "page_index": 0})


def test_shared_rounded_edge_cannot_prove_both_radio_states_changed():
    # The normalized rectangles are physically disjoint by 0.0001, but at
    # 10x10 pixels both floor/ceil boxes include row 3.
    old = {"value": "ACH", "rect": [0.1, 0.1, 0.3, 0.21]}
    new = {"value": "Check", "rect": [0.1, 0.3101, 0.3, 0.2]}
    assert old["rect"][1] + old["rect"][3] < new["rect"][1]
    row = {"field_id": "radio", "kind": "radio", "rect": [0.1, 0.1, 0.3, 0.4101],
           "before": "ACH", "after": "Check"}
    fields = [{"id": "radio", "kind": "radio", "rect": row["rect"], "options": [old, new]}]
    before = Image.new("RGB", (10, 10), "white")
    edge_only = before.copy()
    edge_only.putpixel((2, 3), (0, 0, 0))
    assert form_copy._render_box(old["rect"], before.size)[1:4:2] == (1, 4)
    assert form_copy._render_box(new["rect"], before.size)[1] == 3
    with pytest.raises(FormCopyRefusal, match="FORM_RENDER_MISMATCH"):
        form_copy._verify_visual_changes(before, edge_only, (10, 10), [row], fields,
                                         None, batch=False)
    independently_changed = edge_only.copy()
    independently_changed.putpixel((2, 2), (0, 0, 0))
    independently_changed.putpixel((2, 4), (0, 0, 0))
    assert form_copy._verify_visual_changes(before, independently_changed, (10, 10),
                                            [row], fields, None, batch=False) == {}


@pytest.mark.parametrize("damage", ["widget_oc", "font_resource", "bad_procset", "dynamic_draw"])
def test_radio_rejects_optional_or_dynamic_appearance(tmp_path, damage):
    source = tmp_path / "radio.pdf"
    make_radio_form(source)
    def mutate(pdf):
        child = pdf.Root.AcroForm.Fields[0].Kids[1]
        if damage == "widget_oc":
            child.OC = Dictionary(Type=Name("/OCG"), Name=String("Layer"))
        elif damage == "font_resource":
            child.AP.N[Name("/Check")].Resources.Font = Dictionary()
        elif damage == "bad_procset":
            child.AP.N[Name("/Check")].Resources.ProcSet = Array([Name("/PDF"), Name("/Text")])
        else:
            stream = child.AP.N[Name("/Check")]
            stream.write(stream.read_bytes() + b"\n/SomeImage Do\n")
    _save_over(source, mutate)
    with pytest.raises(FormCopyRefusal, match="FORM_(UNSAFE_DOCUMENT|UNSUPPORTED_FIELD)"):
        form_fields({"path": str(source), "page_index": 0})


def test_wrong_indirect_radio_parent_and_damaged_xref_refused(tmp_path):
    source = tmp_path / "bad-parent.pdf"
    make_radio_form(source)
    def replace_parent(pdf):
        parent = pdf.Root.AcroForm.Fields[0]
        parent.Kids[1].Parent = pdf.make_indirect(Dictionary(parent))
    _save_over(source, replace_parent)
    with pytest.raises(FormCopyRefusal):
        form_fields({"path": str(source), "page_index": 0})
    make_radio_form(source)
    raw = source.read_bytes()
    source.write_bytes(raw[:raw.rfind(b"startxref")])
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(source), "page_index": 0})


def test_radio_rejects_invalid_value_and_changed_source(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    make_radio_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    payment = _field(listing, "Payment")
    spec = _command(source, listing, payment, "Check")
    for value in ("ACH", "", "Made up", "Wire ", True):
        with pytest.raises(FormCopyRefusal, match="FORM_INVALID_VALUE"):
            form_fill_preview({**spec, "value": value})
    preview = form_fill_preview(spec)
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": "stale", "output_path": str(output)})
    source.write_bytes(source.read_bytes() + b"\n% changed after preview\n")
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": preview["preview_id"],
                         "output_path": str(output)})
    assert not output.exists()


def test_radio_accepts_bounded_raw_appearance_and_printable_option_label(tmp_path):
    source = tmp_path / "radio.pdf"
    make_radio_form(source)
    def change(pdf):
        child = pdf.Root.AcroForm.Fields[0].Kids[1]
        child.TU = String("Pay by check " + "!" * 107)  # exactly 120 ASCII characters
        for stream in child.AP.N.values():
            stream.write(stream.read_bytes(), filter=None)
    _save_over(source, change)
    info = form_fields({"path": str(source), "page_index": 0})
    radio = _field(info, "Payment")
    assert radio["options"][1]["label"] == "Pay by check " + "!" * 107
    preview = form_fill_preview(_command(source, info, radio, "Check"))
    assert preview["after"] == "Check"


@pytest.mark.parametrize("damage", ["flate_bomb", "raw_oversize", "flate_trailing",
                                     "unsupported_filter", "aggregate_budget"])
def test_radio_rejects_unbounded_or_ambiguous_appearance_decode(tmp_path, damage, monkeypatch):
    source = tmp_path / "radio.pdf"
    make_radio_form(source)
    if damage == "aggregate_budget":
        monkeypatch.setattr(form_copy, "MAX_RADIO_AP_TOTAL_BYTES", 100)
    else:
        def change(pdf):
            stream = pdf.Root.AcroForm.Fields[0].Kids[0].AP.N[Name("/ACH")]
            if damage == "flate_bomb":
                stream.write(zlib.compress(b" " * (form_copy.MAX_AP_BYTES + 1)),
                             filter=Name.FlateDecode)
            elif damage == "raw_oversize":
                stream.write(b" " * (form_copy.MAX_AP_BYTES + 1), filter=None)
            elif damage == "flate_trailing":
                stream.write(zlib.compress(stream.read_bytes()) + b"trailing",
                             filter=Name.FlateDecode)
            else:
                stream[Name("/Filter")] = Array([Name("/ASCII85Decode")])
        _save_over(source, change)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})


@pytest.mark.parametrize("label", [" ", "Café", "Bad\nlabel", "L" * 121, "Wire"])
def test_radio_rejects_blank_non_ascii_long_or_cross_value_labels(tmp_path, label):
    source = tmp_path / "radio.pdf"
    make_radio_form(source)
    def change(pdf):
        pdf.Root.AcroForm.Fields[0].Kids[1].TU = String(label)
    _save_over(source, change)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})
