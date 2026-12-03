"""Multi-page field plans publish one verified output from one source revision."""
from hashlib import sha256
import json
import shutil
import subprocess

from PIL import Image, ImageChops
import pikepdf
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import form_copy


def make_packet(path, *, overlapping=False):
    pdf = Canvas(str(path), pagesize=(410, 580), invariant=1)
    pdf.drawString(30, 520, "Summary")
    pdf.acroForm.textfield(name="Code", x=40, y=435, width=150, height=24, value="Draft")
    pdf.acroForm.checkbox(name="Reviewed", x=45, y=437 if overlapping else 355, size=16, checked=False)
    pdf.acroForm.textfield(name="Control", x=40, y=240, width=150, height=24, value="Keep")
    pdf.showPage()
    pdf.drawString(30, 520, "Schedule")
    pdf.acroForm.textfield(name="Reference", x=45, y=310, width=150, height=24, value="Old")
    pdf.showPage()
    pdf.drawString(30, 520, "Unchanged last page")
    pdf.save()
    with pikepdf.open(path, allow_overwriting_input=True) as native:
        native.pages[1].Rotate = 90
        native.save(path)


def plan_for(path):
    form = {}
    for page in (0, 1):
        result = form_copy.form_fields({"path": str(path), "page_index": page})
        for field in result["fields"]:
            form[field["label"]] = (page, field["id"])
    def change(label, value):
        page, field_id = form[label]
        return {"page_index": page, "field_id": field_id, "value": value}
    return {"path": str(path), "source_sha256": result["source_sha256"],
            "changes": [change("Reference", "Q4"), change("Reviewed", True), change("Code", "Final")]}


def test_saved_batch_and_reviewed_crops_match_every_field(tmp_path):
    source, target = tmp_path/"source.pdf", tmp_path/"filled.pdf"
    make_packet(source)
    before = source.read_bytes()
    plan = plan_for(source)
    preview = form_copy.form_batch_preview(plan)
    assert not target.exists()
    assert [(r["label"], r["before"], r["after"]) for r in preview["changes"]] == [
        ("Reference", "Old", "Q4"), ("Reviewed", False, True), ("Code", "Draft", "Final")]
    another = form_copy.form_batch_preview({**plan, "preview_field_id": plan["changes"][1]["field_id"]})
    assert another["preview_id"] == preview["preview_id"]
    assert another["before_png"] != preview["before_png"]
    assert another["after_png"] != another["before_png"]
    saved = form_copy.form_batch_apply({**plan, "preview_id": preview["preview_id"], "output_path": str(target)})
    assert saved["output_sha256"] == sha256(target.read_bytes()).hexdigest()
    assert "before_png" not in saved and saved["changes"] == preview["changes"]
    assert source.read_bytes() == before
    with pikepdf.open(target) as output:
        fields = {str(field.T): field for field in output.Root.AcroForm.Fields}
        assert {k: str(v.V) for k, v in fields.items()} == {
            "Reference":"Q4", "Reviewed":"/Yes", "Code":"Final", "Control":"Keep"}
        assert fields["Reviewed"].AS == fields["Reviewed"].V
        assert fields["Reference"].AP.N.read_bytes().find(b"(Q4)") != -1
        assert int(output.pages[1].Rotate) == 90


@pytest.mark.parametrize("invalid", ["duplicate", "invalid-middle", "changed-order", "empty", "too-many",
                                     "wrong-page", "unknown-crop", "reused-single-preview", "source-changed"])
def test_invalid_plan_never_leaves_partial_output(tmp_path, invalid):
    source, target = tmp_path/"source.pdf", tmp_path/"refused.pdf"
    make_packet(source)
    plan = plan_for(source)
    rows = plan["changes"]
    preview = form_copy.form_batch_preview({**plan, "include_images": False})
    assert "before_png" not in preview and "preview_field_id" not in preview
    cmd = {**plan, "preview_id": preview["preview_id"], "output_path": str(target)}
    if invalid == "duplicate": cmd["changes"] = [*rows, rows[0]]
    if invalid == "invalid-middle": cmd["changes"] = [rows[0], {**rows[1], "value": "yes"}, rows[2]]
    if invalid == "changed-order": cmd["changes"] = list(reversed(rows))
    if invalid == "empty": cmd["changes"] = []
    if invalid == "too-many": cmd["changes"] = rows*9
    if invalid == "wrong-page": cmd["changes"] = [rows[0], {**rows[1], "page_index": 1}]
    if invalid == "unknown-crop": cmd["preview_field_id"] = "0"*32
    if invalid == "reused-single-preview":
        single = form_copy.form_fill_preview({"path": str(source), "source_sha256": plan["source_sha256"], **rows[0]})
        cmd["preview_id"] = single["preview_id"]
    if invalid == "source-changed": source.write_bytes(source.read_bytes()+b"\n% new source revision\n")
    before = source.read_bytes()
    with pytest.raises(form_copy.FormCopyRefusal):
        form_copy.form_batch_apply(cmd)
    assert source.read_bytes() == before and not target.exists()


def test_existing_single_preview_token_is_still_accepted(tmp_path):
    source, target = tmp_path / "source.pdf", tmp_path / "one-field.pdf"
    make_packet(source)
    plan = plan_for(source)
    row = plan["changes"][0]
    payload = [plan["source_sha256"], row["page_index"], row["field_id"], row["value"]]
    legacy_token = sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
    saved = form_copy.form_fill_apply({"path": str(source), "source_sha256": plan["source_sha256"],
                                       **row, "preview_id": legacy_token, "output_path": str(target)})
    assert saved["output_sha256"] == sha256(target.read_bytes()).hexdigest()


def test_overlapping_batch_widgets_refused(tmp_path):
    source = tmp_path/"overlap.pdf"
    make_packet(source, overlapping=True)
    with pytest.raises(form_copy.FormCopyRefusal, match="Overlapping"):
        form_copy.form_batch_preview(plan_for(source))


def test_each_target_needs_its_own_changed_pixels(tmp_path, monkeypatch):
    source = tmp_path/"unchanged-widget.pdf"
    make_packet(source)
    plan = plan_for(source)
    original_render = form_copy._render_page
    first_page_render = []
    checkbox_id = plan["changes"][1]["field_id"]
    listing = form_copy.form_fields({"path": str(source), "page_index": 0})
    checkbox_rect = next(f["rect"] for f in listing["fields"] if f["id"] == checkbox_id)

    def viewer_skips_checkbox(document, page_index):
        image = original_render(document, page_index)
        if page_index == 0 and first_page_render:
            old = first_page_render[0]
            rect = form_copy._render_box(checkbox_rect, image.size, pad=3)
            image.paste(old.crop(rect), rect)
        elif page_index == 0:
            first_page_render.append(image.copy())
        return image
    monkeypatch.setattr(form_copy, "_render_page", viewer_skips_checkbox)
    with pytest.raises(form_copy.FormCopyRefusal, match="did not visibly change"):
        form_copy.form_batch_preview(plan)


def test_unselected_page_must_remain_visually_identical(tmp_path, monkeypatch):
    source = tmp_path/"control-page.pdf"
    make_packet(source)
    plan = plan_for(source)
    native_render = form_copy._render_page
    original_seen = False

    def changed_last_page(document, index):
        nonlocal original_seen
        image = native_render(document, index)
        if index == 2 and original_seen:
            image.paste((0, 0, 0), (5, 5, 9, 9))
        elif index == 2:
            original_seen = True
        return image

    monkeypatch.setattr(form_copy, "_render_page", changed_last_page)
    with pytest.raises(form_copy.FormCopyRefusal, match="unrelated page"):
        form_copy.form_batch_preview(plan)


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="Poppler renderer unavailable")
def test_batch_in_independent_poppler_viewer(tmp_path):
    source, target = tmp_path/"source.pdf", tmp_path/"copy.pdf"
    make_packet(source)
    plan = plan_for(source)
    preview = form_copy.form_batch_preview(plan)
    form_copy.form_batch_apply({**plan, "preview_id": preview["preview_id"], "output_path": str(target)})
    for path in (source, target):
        subprocess.run(["pdftoppm", "-png", "-r", "96", str(path), str(path.with_suffix(""))],
                       check=True, capture_output=True)
    for index in range(3):
        with Image.open(tmp_path/f"source-{index+1}.png") as before, Image.open(tmp_path/f"copy-{index+1}.png") as after:
            delta = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
            for change in preview["changes"]:
                if change["page_index"] != index:
                    continue
                rect = form_copy._render_box(change["rect"], delta.size, pad=3)
                assert delta.crop(rect).getbbox() is not None, change["label"]
                delta.paste((0, 0, 0), rect)
            assert delta.getbbox() is None
