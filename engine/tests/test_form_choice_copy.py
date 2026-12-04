"""Static dropdowns preserve export values and visible labels independently."""
from __future__ import annotations

import base64
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_copy import (FormCopyRefusal, form_batch_apply,
                                        form_batch_preview, form_fields,
                                        form_fill_apply, form_fill_preview)


def _fixture(path: Path):
    canvas = Canvas(str(path), pagesize=(600, 800), invariant=1)
    canvas.drawString(70, 710, "Ordinary choice form")
    # ReportLab receives (display, export), then writes /Opt [export, display].
    canvas.acroForm.choice(name="Month", tooltip="Month", x=70, y=620,
                           width=210, height=30,
                           options=[("January", "JAN"), ("February", "FEB")],
                           value="January", fieldFlags="combo", forceBorder=True)
    canvas.acroForm.textfield(name="Clerk", tooltip="Clerk", x=70, y=550,
                              width=210, height=30, value="A", forceBorder=True)
    canvas.acroForm.checkbox(name="Ready", tooltip="Ready", x=70, y=500,
                             checked=False, forceBorder=True)
    canvas.showPage()
    canvas.drawString(70, 710, "Control page")
    canvas.save()


def _blank_choice_fixture(path: Path, *, empty_value: bool, empty_index: bool, extra_flags: int = 0):
    """Use ReportLab's genuine empty text AP as a same-sized blank combo AP."""
    canvas = Canvas(str(path), pagesize=(600, 800), invariant=1)
    canvas.acroForm.choice(name="Month", tooltip="Month", x=70, y=620,
                           width=210, height=30,
                           options=[("January", "JAN"), ("February", "FEB")],
                           value="January", fieldFlags="combo", forceBorder=True)
    canvas.acroForm.textfield(name="Empty control", x=70, y=550,
                              width=210, height=30, value="", forceBorder=True)
    canvas.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        choice, blank = pdf.Root.AcroForm.Fields
        choice.AP[Name("/N")] = blank.AP.N
        assert b" Tj" not in choice.AP.N.read_bytes()
        if empty_value:
            choice.V = String("")
        else:
            del choice[Name("/V")]
        if empty_index:
            choice.I = Array([])
        else:
            del choice[Name("/I")]
        choice.Ff = (1 << 17) | extra_flags
        pdf.save(path)


def _field(listing, label):
    return next(item for item in listing["fields"] if item["label"] == label)


def _command(path, listing, field, value):
    return {"path": str(path), "page_index": 0, "source_sha256": listing["source_sha256"],
            "field_id": field["id"], "value": value}


def _render(path, index):
    with pdfium.PdfDocument(path) as doc:
        doc.init_forms()
        page = doc[index]
        try:
            bitmap = page.render(scale=1.5, draw_annots=True)
            try:
                return bitmap.to_pil().convert("RGB").tobytes()
            finally:
                bitmap.close()
        finally:
            page.close()


def _mutate(path, edit):
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        edit(pdf.Root.AcroForm.Fields[0])
        pdf.save(path)


def test_choice_export_value_ap_label_and_other_fields_survive_new_copy(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    _fixture(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0})
    choice = _field(listing, "Month")
    assert choice == {"id": choice["id"], "label": "Month", "kind": "choice", "value": "JAN",
                      "rect": choice["rect"], "options": [
                          {"value": "JAN", "label": "January"},
                          {"value": "FEB", "label": "February"}]}
    command = _command(source, listing, choice, "FEB")
    preview = form_fill_preview(command)
    assert preview["before"] == "JAN" and preview["after"] == "FEB"
    assert base64.b64decode(preview["before_png"]).startswith(b"\x89PNG")
    assert base64.b64decode(preview["after_png"]).startswith(b"\x89PNG")
    assert preview["before_png"] != preview["after_png"]
    result = form_fill_apply({**command, "preview_id": preview["preview_id"],
                              "output_path": str(output)})
    assert result["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert source.read_bytes() == original
    after = form_fields({"path": str(output), "page_index": 0})
    assert _field(after, "Month")["value"] == "FEB"
    assert _field(after, "Month")["options"] == choice["options"]
    for label in ("Clerk", "Ready"):
        assert _field(after, label)["value"] == _field(listing, label)["value"]
    assert _render(source, 1) == _render(output, 1)
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        prior, filled = old.Root.AcroForm.Fields[0], new.Root.AcroForm.Fields[0]
        assert str(prior.V) == "JAN" and str(filled.V) == "FEB"
        assert list(filled.I) == [1]
        assert str(prior.DV) == str(filled.DV) == "JAN"
        assert str(prior.Opt) == str(filled.Opt)
        assert prior.Ff == filled.Ff
        assert b"(January) Tj" in prior.AP.N.read_bytes()
        assert b"(February) Tj" in filled.AP.N.read_bytes()
        assert old.Root.AcroForm.Fields[1].AP.N.read_bytes() == new.Root.AcroForm.Fields[1].AP.N.read_bytes()
        assert old.pages[0].Contents.read_bytes() == new.pages[0].Contents.read_bytes()
    assert _render(source, 0) != _render(output, 0)
    if shutil.which("pdftotext"):
        text = subprocess.check_output(["pdftotext", "-enc", "UTF-8", "-layout", str(output), "-"],
                                       text=True, encoding="utf-8")
        assert "February" in text and "JAN" not in text


def test_choice_without_index_and_scalar_options_preserve_original_shape(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    _fixture(source)
    def edit(field):
        field.Opt = Array([String("January"), String("February")])
        field.V = String("January")
        field.DV = String("January")
        del field[Name("/I")]
    _mutate(source, edit)
    listing = form_fields({"path": str(source), "page_index": 0})
    choice = _field(listing, "Month")
    assert choice["options"] == [{"value": "January", "label": "January"},
                                  {"value": "February", "label": "February"}]
    command = _command(source, listing, choice, "February")
    preview = form_fill_preview(command)
    form_fill_apply({**command, "preview_id": preview["preview_id"], "output_path": str(output)})
    with pikepdf.open(output) as pdf:
        field = pdf.Root.AcroForm.Fields[0]
        assert Name("/I") not in field
        assert str(field.V) == "February"
        assert b"(February) Tj" in field.AP.N.read_bytes()


@pytest.mark.parametrize("empty_value,empty_index,extra_flags", [
    (False, False, 0), (True, True, 0), (False, True, 0), (True, False, 0),
    (False, False, 1 << 1), (True, True, 1 << 2),
    (False, False, (1 << 1) | (1 << 2)),
])
def test_genuine_blank_choice_and_ordinary_field_flags(tmp_path, empty_value, empty_index, extra_flags):
    source, output = tmp_path / "blank.pdf", tmp_path / "filled.pdf"
    _blank_choice_fixture(source, empty_value=empty_value, empty_index=empty_index,
                          extra_flags=extra_flags)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0, "include_page_image": True})
    choice = _field(listing, "Month")
    assert choice["kind"] == "choice" and choice["value"] == ""
    assert choice["options"] == [{"value": "JAN", "label": "January"},
                                  {"value": "FEB", "label": "February"}]
    command = _command(source, listing, choice, "FEB")
    preview = form_fill_preview(command)
    assert preview["before"] == "" and preview["after"] == "FEB"
    assert preview["before_png"] != preview["after_png"]
    form_fill_apply({**command, "preview_id": preview["preview_id"], "output_path": str(output)})
    assert source.read_bytes() == original
    after = form_fields({"path": str(output), "page_index": 0})
    assert _field(after, "Month")["value"] == "FEB"
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        prior, filled = old.Root.AcroForm.Fields[0], new.Root.AcroForm.Fields[0]
        assert prior.Ff == filled.Ff == ((1 << 17) | extra_flags)
        assert str(filled.V) == "FEB"
        assert (Name("/I") in filled) is empty_index
        if empty_index:
            assert list(filled.I) == [1]
        assert b" Tj" not in prior.AP.N.read_bytes()
        assert b"(February) Tj" in filled.AP.N.read_bytes()
        assert old.Root.AcroForm.Fields[1].AP.N.read_bytes() == new.Root.AcroForm.Fields[1].AP.N.read_bytes()
    assert _render(source, 0) != _render(output, 0)
    if shutil.which("pdftotext"):
        before_text = subprocess.check_output(["pdftotext", "-enc", "UTF-8", "-layout", str(source), "-"],
                                              text=True, encoding="utf-8")
        after_text = subprocess.check_output(["pdftotext", "-enc", "UTF-8", "-layout", str(output), "-"],
                                             text=True, encoding="utf-8")
        assert "January" not in before_text and "February" in after_text


def test_blank_dropdown_refuses_inherited_nonempty_value(tmp_path):
    source = tmp_path / "inherited.pdf"
    _blank_choice_fixture(source, empty_value=False, empty_index=False)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        acro = pdf.Root.AcroForm
        choice = acro.Fields[0]
        child = pdf.make_indirect(Dictionary(T=String("Month"), FT=Name("/Ch"),
                                            Ff=1 << 17, Opt=choice.Opt, DV=choice.DV,
                                            DA=choice.DA, Kids=Array([choice])))
        parent = pdf.make_indirect(Dictionary(T=String("Group"), V=String("JAN"), Kids=Array([child])))
        child.Parent = parent
        choice.Parent = child
        del choice[Name("/T")]
        acro.Fields = Array([parent, acro.Fields[1]])
        pdf.save(source)
    with pytest.raises(FormCopyRefusal, match="inherited selected value"):
        form_fields({"path": str(source), "page_index": 0})


@pytest.mark.parametrize("pair", [("   ", "January"), ("JAN", "   ")])
def test_whitespace_only_export_or_label_cannot_be_selected(tmp_path, pair):
    source = tmp_path / "space.pdf"
    _fixture(source)
    _mutate(source, lambda field: field.__setitem__(Name("/Opt"), Array([
        Array([String(pair[0]), String(pair[1])]),
        Array([String("FEB"), String("February")])])))
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})


def test_blank_value_requires_blank_ap_and_no_selected_index(tmp_path):
    source = tmp_path / "blank-inconsistent.pdf"
    _blank_choice_fixture(source, empty_value=True, empty_index=True)
    _mutate(source, lambda field: field.__setitem__(Name("/I"), Array([0])))
    with pytest.raises(FormCopyRefusal, match="selected index"):
        form_fields({"path": str(source), "page_index": 0})
    _fixture(source)
    def clear_only_value(field):
        field.V = String("")
        field.I = Array([])
    _mutate(source, clear_only_value)
    with pytest.raises(FormCopyRefusal, match="saved text value|saved appearance|single-run"):
        form_fields({"path": str(source), "page_index": 0})


@pytest.mark.parametrize("change", [
    lambda f: f.__setitem__(Name("/Ff"), (1 << 17) | (1 << 18)),  # editable combo
    lambda f: f.__setitem__(Name("/Ff"), (1 << 17) | (1 << 21)),  # multi-select
    lambda f: f.__setitem__(Name("/I"), Array([1])),
    lambda f: f.__setitem__(Name("/V"), String("MAR")),
    lambda f: f.__setitem__(Name("/Opt"), Array([
        Array([String("JAN"), String("January")]),
        Array([String("JAN"), String("February")])])),
    lambda f: f.__setitem__(Name("/Opt"), Array([
        Array([String("JAN"), String("January")]),
        Array([String("FEB"), String("January")])])),
    lambda f: f.__setitem__(Name("/Opt"), Array([
        Array([String("JAN"), String("January")]),
        Array([String("January"), String("February")])])),
    lambda f: f.__setitem__(Name("/Opt"), Array([String("X") for _ in range(101)])),
])
def test_ambiguous_or_unsupported_dropdown_refused_before_listing(tmp_path, change):
    source = tmp_path / "source.pdf"
    _fixture(source)
    _mutate(source, change)
    before = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0, "include_page_image": True})
    assert source.read_bytes() == before


def test_choice_requires_exact_export_and_current_preview(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    _fixture(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    choice = _field(listing, "Month")
    for wrong in ("February", "MAR", "", True, 1):
        with pytest.raises(FormCopyRefusal, match="FORM_INVALID_VALUE"):
            form_fill_preview(_command(source, listing, choice, wrong))
    command = _command(source, listing, choice, "FEB")
    preview = form_fill_preview(command)
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**command, "preview_id": "0" * 64, "output_path": str(output)})
    assert not output.exists()


def test_choice_and_text_batch_use_export_value_without_changing_other_widgets(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    _fixture(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    changes = [_command(source, listing, _field(listing, "Month"), "FEB"),
               _command(source, listing, _field(listing, "Clerk"), "B")]
    command = {"path": str(source), "source_sha256": listing["source_sha256"], "changes": changes}
    preview = form_batch_preview(command)
    assert [row["after"] for row in preview["changes"]] == ["FEB", "B"]
    form_batch_apply({**command, "preview_id": preview["preview_id"], "output_path": str(output)})
    after = form_fields({"path": str(output), "page_index": 0})
    assert [_field(after, label)["value"] for label in ("Month", "Clerk", "Ready")] == ["FEB", "B", False]
