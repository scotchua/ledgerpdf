"""Conservative AcroForm copy: saved values, appearances, geometry and refusals."""
from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import ImageChops
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import session_store
from workpaper_engine.form_copy import (FormCopyRefusal, form_fields,
                                        form_fill_apply, form_fill_preview)


def make_form(path: Path, *, first: str = "Old", ready: bool = False) -> None:
    """Two-page ordinary form; also used by hidden desktop acceptance."""
    canvas = Canvas(str(path), pagesize=(600, 800), invariant=1)
    canvas.setFont("Helvetica", 12)
    canvas.drawString(70, 700, "Application details")
    canvas.acroForm.textfield(name="First", tooltip="First", x=70, y=620,
                              width=220, height=28, value=first, maxlen=40,
                              borderStyle="solid", forceBorder=True)
    canvas.acroForm.textfield(name="Second", tooltip="Second", x=70, y=560,
                              width=220, height=28, value="Control", maxlen=40,
                              borderStyle="solid", forceBorder=True)
    canvas.acroForm.checkbox(name="Ready", tooltip="Ready", x=70, y=500,
                             buttonStyle="check", checked=ready, forceBorder=True)
    canvas.showPage()
    canvas.drawString(70, 700, "Untouched second page")
    canvas.save()


def _find(listing: dict, label: str) -> dict:
    return next(field for field in listing["fields"] if field["label"] == label)


def _render(path: Path, index: int) -> bytes:
    with pdfium.PdfDocument(path) as pdf:
        pdf.init_forms()
        return pdf[index].render(scale=1.5, draw_annots=True).to_pil().convert("RGB").tobytes()


def _spec(source: Path, listing: dict, field: dict, value) -> dict:
    return {"path": str(source), "page_index": 0,
            "source_sha256": listing["source_sha256"], "field_id": field["id"],
            "value": value}


def _save_over(pdf, path: Path) -> None:
    output = BytesIO()
    pdf.save(output)
    path.write_bytes(output.getvalue())


def _appearance_bytes(field):
    appearance = field[Name("/AP")][Name("/N")]
    if isinstance(appearance, pikepdf.Stream):
        return appearance.read_bytes()
    return tuple(sorted((str(key), value.read_bytes()) for key, value in appearance.items()))


@pytest.mark.parametrize("label,value,before", [("First", "New", "Old"),
                                                   ("Ready", True, False)])
def test_preview_apply_saved_ap_and_unrelated_fields(tmp_path, label, value, before):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    make_form(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0,
                           "include_page_image": True})
    assert listing["source_sha256"] == sha256(original).hexdigest()
    assert listing["field_count"] == len(listing["fields"]) == 3
    assert listing["page_count"] == 2
    assert base64.b64decode(listing["page_png"]).startswith(b"\x89PNG")
    field = _find(listing, label)
    assert all(0 <= n <= 1 for n in field["rect"])
    spec = _spec(source, listing, field, value)
    preview = form_fill_preview(spec)
    assert preview["before"] == before and preview["after"] == value
    assert base64.b64decode(preview["before_png"]).startswith(b"\x89PNG")
    assert base64.b64decode(preview["after_png"]).startswith(b"\x89PNG")
    assert base64.b64decode(preview["before_png"]) != base64.b64decode(preview["after_png"])
    applied = form_fill_apply({**spec, "preview_id": preview["preview_id"],
                               "output_path": str(output)})
    assert output.exists() and source.read_bytes() == original
    assert applied["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert "before_png" not in applied and "after_png" not in applied
    after = form_fields({"path": str(output), "page_index": 0})
    assert _find(after, label)["value"] == value
    for other in listing["fields"]:
        if other["label"] != label:
            assert _find(after, other["label"])["value"] == other["value"]
    assert _render(source, 1) == _render(output, 1)
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        assert len(new.pages) == len(old.pages)
        assert new.pages[0].obj[Name("/MediaBox")] == old.pages[0].obj[Name("/MediaBox")]
        assert new.pages[0].obj[Name("/Contents")].read_bytes() == old.pages[0].obj[Name("/Contents")].read_bytes()
        for old_field, new_field in zip(old.Root.AcroForm.Fields, new.Root.AcroForm.Fields):
            if str(old_field[Name("/T")]) == label:
                if label == "Ready":
                    assert new_field[Name("/V")] == new_field[Name("/AS")] == Name("/Yes")
                    assert set(new_field[Name("/AP")][Name("/N")]) == set(old_field[Name("/AP")][Name("/N")])
                else:
                    assert str(new_field[Name("/V")]) == "New"
                    assert b"(New)" in new_field[Name("/AP")][Name("/N")].read_bytes()
            else:
                assert new_field[Name("/V")] == old_field[Name("/V")]
                assert _appearance_bytes(new_field) == _appearance_bytes(old_field)
    with pytest.raises(FormCopyRefusal, match="FORM_OUTPUT_EXISTS"):
        form_fill_apply({**spec, "preview_id": preview["preview_id"],
                         "output_path": str(output)})


def test_rotated_cropbox_rect_and_preview(tmp_path):
    source = tmp_path / "rotated.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.pages[0].obj[Name("/CropBox")] = Array([10, 10, 590, 790])
        _save_over(pdf, source)
    listing = form_fields({"path": str(source), "page_index": 0})
    first = _find(listing, "First")
    assert all(0 <= n <= 1 for n in first["rect"])
    preview = form_fill_preview(_spec(source, listing, first, "Turned"))
    assert preview["rect"] == first["rect"]


def test_stale_ids_preview_output_and_value_refusals(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    make_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    first = _find(listing, "First")
    spec = _spec(source, listing, first, "New")
    preview = form_fill_preview(spec)
    for changed, code in (({"source_sha256": "0" * 64}, "FORM_SOURCE_CHANGED"),
                          ({"field_id": "0" * 32}, "FORM_UNSUPPORTED_FIELD"),
                          ({"value": "Old"}, "FORM_INVALID_VALUE"),
                          ({"value": "New\nline"}, "FORM_INVALID_VALUE"),
                          ({"value": "é"}, "FORM_INVALID_VALUE"),
                          ({"value": "X" * 100}, "FORM_INVALID_VALUE")):
        with pytest.raises(FormCopyRefusal, match=code):
            form_fill_preview({**spec, **changed})
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": "stale", "output_path": str(output)})
    assert not output.exists()
    source.write_bytes(source.read_bytes() + b"\n% changed after listing\n")
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})
    assert not output.exists()


@pytest.mark.parametrize("alter,code", [
    (lambda pdf: pdf.Root.AcroForm.__setitem__(Name("/Q"), 1), "FORM_UNSUPPORTED_FIELD"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/TU"), String("Field\u202e1")), "FORM_UNSUPPORTED_FIELD"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/MaxLen"), True), "FORM_INVALID_VALUE"),
    (lambda pdf: pdf.Root.__setitem__(Name("/Names"), Dictionary(JavaScript=Dictionary(Names=Array()))), "FORM_UNSAFE_DOCUMENT"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/AA"), Dictionary()), "FORM_UNSAFE_DOCUMENT"),
    (lambda pdf: pdf.Root.AcroForm.__setitem__(Name("/NeedAppearances"), True), "FORM_UNSAFE_DOCUMENT"),
    (lambda pdf: pdf.Root.AcroForm.__setitem__(Name("/XFA"), String("dynamic")), "FORM_UNSAFE_DOCUMENT"),
    (lambda pdf: pdf.Root.__setitem__(Name("/OpenAction"), Dictionary(S=Name("/JavaScript"), JS=String("app.alert(1)"))), "FORM_UNSAFE_DOCUMENT"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/Ff"), 1 << 13), "FORM_PROTECTED_FIELD"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/F"), 2), "FORM_PROTECTED_FIELD"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/T"), String("Second")), "FORM_UNSUPPORTED_FIELD"),
    (lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/AP"), Dictionary()), "FORM_UNSUPPORTED_FIELD"),
])
def test_unsafe_or_ambiguous_forms_refused_before_values(tmp_path, alter, code):
    source = tmp_path / "unsafe.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        alter(pdf)
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match=code) as error:
        form_fields({"path": str(source), "page_index": 0})
    assert "Old" not in str(error.value) and "Control" not in str(error.value)


def test_private_review_binder_refused_without_value_leak(tmp_path):
    source = tmp_path / "binder.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        session_store.embed_session(pdf, {"formatVersion": 8, "pages": [], "sources": [],
                                          "marks": [], "tapes": [], "footingExceptions": []})
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(source), "page_index": 0})


def test_grouped_widgets_and_signature_markers_refused(tmp_path):
    source = tmp_path / "unsafe.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        first = pdf.Root.AcroForm.Fields[0]
        child = pdf.make_indirect(Dictionary(Subtype=Name("/Widget"), Parent=first,
                                             Rect=first[Name("/Rect")], F=4))
        first[Name("/Kids")] = Array([child, child])
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})
    make_form(source)
    with pikepdf.open(source) as pdf:
        pdf.Root.AcroForm[Name("/SigFlags")] = 3
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(source), "page_index": 0})


def test_source_rechecked_immediately_before_exclusive_publication(tmp_path, monkeypatch):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    make_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    spec = _spec(source, listing, _find(listing, "First"), "Changed")
    preview = form_fill_preview(spec)
    import workpaper_engine.form_copy as module
    publisher = module.publish_new_pdf

    def mutate_then_publish(path, data, *, before_publish):
        source.write_bytes(source.read_bytes() + b"\n% late source edit\n")
        return publisher(path, data, before_publish=before_publish)

    monkeypatch.setattr(module, "publish_new_pdf", mutate_then_publish)
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})
    assert not output.exists()


def test_blank_text_and_checked_checkbox_supported(tmp_path):
    source = tmp_path / "blank.pdf"
    make_form(source, first="", ready=True)
    listing = form_fields({"path": str(source), "page_index": 0})
    assert _find(listing, "First")["value"] == ""
    assert _find(listing, "Ready")["value"] is True
    assert form_fill_preview(_spec(source, listing, _find(listing, "First"), "Filled"))["after"] == "Filled"
    assert form_fill_preview(_spec(source, listing, _find(listing, "Ready"), False))["after"] is False


def test_encrypted_form_and_signature_object_refused(tmp_path):
    source = tmp_path / "ordinary.pdf"
    encrypted = tmp_path / "encrypted.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        pdf.save(encrypted, encryption=pikepdf.Encryption(user="reader", owner="owner", R=6))
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(encrypted), "page_index": 0})
    with pikepdf.open(source) as pdf:
        signature = pdf.make_indirect(Dictionary(Type=Name("/Sig"), ByteRange=Array([0, 1, 2, 3])))
        pdf.Root[Name("/SignatureMarker")] = signature
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(source), "page_index": 0})


def test_replacement_must_fit_actual_saved_clip_not_only_bbox(tmp_path):
    source, output = tmp_path / "clipped.pdf", tmp_path / "should-not-exist.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        appearance = pdf.Root.AcroForm.Fields[0][Name("/AP")][Name("/N")]
        content = appearance.read_bytes()
        assert b"2 2 216 24 re" in content
        appearance.write(content.replace(b"2 2 216 24 re", b"2 2 40 24 re"))
        _save_over(pdf, source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0})
    first = _find(listing, "First")
    with pytest.raises(FormCopyRefusal, match="FORM_INVALID_VALUE"):
        form_fill_preview(_spec(source, listing, first, "A longer answer would clip"))
    assert source.read_bytes() == original and not output.exists()


@pytest.mark.parametrize("change", [
    lambda ap: ap.write(ap.read_bytes().replace(b"1 0 0 1 4 14 Tm", b"2 0 0 1 4 14 Tm")),
    lambda ap: ap.write(ap.read_bytes().replace(b"1 0 0 1 4 14 Tm", b"1 0 0 1 4 30 Tm")),
    lambda ap: ap.__setitem__(Name("/BBox"), Array([1, 0, 220, 28])),
    lambda ap: ap.__setitem__(Name("/Group"), Dictionary(S=Name("/Transparency"))),
    lambda ap: ap.__setitem__(Name("/OC"), Dictionary(Type=Name("/OCG"))),
])
def test_unproven_text_geometry_or_stream_semantics_refused(tmp_path, change):
    source = tmp_path / "unproven.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        change(pdf.Root.AcroForm.Fields[0][Name("/AP")][Name("/N")])
        _save_over(pdf, source)
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD|FORM_INVALID_VALUE|FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(source), "page_index": 0, "include_page_image": True})
    assert source.read_bytes() == original


@pytest.mark.parametrize("change", [
    lambda pdf: pdf.Root.__setitem__(Name("/OCProperties"), Dictionary()),
    lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/OC"), Dictionary(Type=Name("/OCG"))),
    lambda pdf: pdf.Root.AcroForm.Fields[0][Name("/AP")].__setitem__(Name("/R"),
                                                                      pdf.Root.AcroForm.Fields[0][Name("/AP")][Name("/N")]),
])
def test_optional_content_and_rollover_refused_before_listing(tmp_path, change):
    source = tmp_path / "optional.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        change(pdf)
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT|FORM_UNSUPPORTED_FIELD") as error:
        form_fields({"path": str(source), "page_index": 0, "include_page_image": True})
    assert "First" not in str(error.value)


@pytest.mark.parametrize("change", [
    lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/Ff"), String("bad")),
    lambda pdf: pdf.Root.AcroForm.Fields[0].__setitem__(Name("/Kids"), String("bad")),
    lambda pdf: pdf.pages[0].obj.__setitem__(Name("/Annots"), String("bad")),
])
def test_malformed_field_tree_is_typed_refusal(tmp_path, change):
    source = tmp_path / "malformed.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        change(pdf)
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})


@pytest.mark.filterwarnings("ignore:This document has .* form widget annotation")
def test_deep_field_tree_has_bounded_typed_refusal(tmp_path):
    source = tmp_path / "deep.pdf"
    make_form(source)
    with pikepdf.open(source) as pdf:
        child = pdf.Root.AcroForm.Fields[0]
        for index in range(34):
            parent = pdf.make_indirect(Dictionary(T=String(f"Level{index}")))
            parent[Name("/Kids")] = Array([child])
            child[Name("/Parent")] = parent
            child = parent
        pdf.Root.AcroForm[Name("/Fields")] = Array([child])
        _save_over(pdf, source)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})


def test_apply_requires_matching_preview_id(tmp_path):
    source, output = tmp_path / "source.pdf", tmp_path / "filled.pdf"
    make_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    spec = _spec(source, listing, _find(listing, "First"), "New")
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "output_path": str(output)})
    assert source.read_bytes() == original and not output.exists()


def test_cli_contract(tmp_path):
    from workpaper_engine.cli import handle
    source = tmp_path / "source.pdf"
    make_form(source)
    listed = handle({"cmd": "form_fields", "path": str(source), "page_index": 0})
    assert listed["ok"] is True and listed["result"]["field_count"] == 3
