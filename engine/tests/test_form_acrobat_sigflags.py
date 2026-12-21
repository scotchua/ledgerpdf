"""Acrobat-saved ordinary form with /SigFlags 1 and one genuinely unsigned signature slot.

The fixture is synthetic (no client data). It has two text fields, a dropdown, a checkbox,
a two-option radio group (Accrual, then Cash) and a blank signature slot, with the static
Acrobat text appearance layout. Positive tests prove list, preview and apply to a separate
file; negative controls prove that signed, ambiguous, append-only, unknown, malformed or
scripted variants and tampered appearances are refused.
"""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pytest

from workpaper_engine.form_copy import (FormCopyRefusal, form_fields,
                                        form_fill_apply, form_fill_preview)

NAMES = ["client_id", "filing_date", "entity", "final_flag", "method", "signer_slot"]
PAGE_CONTENT = b"""0.8 0.8 0.9 rg 50 640 512 4 re f
0 G 1 w 50 400 512 80 re S
BT /F1 14 Tf 50 740 Td (Engagement worksheet) Tj ET
BT /F1 10 Tf 72 712 Td (Client) Tj ET
"""
ANY_REFUSAL = "FORM_UNSAFE_DOCUMENT|FORM_PROTECTED_FIELD|FORM_UNSUPPORTED_FIELD|FORM_INVALID_VALUE"


def _xobject(pdf, content: bytes, bbox, resources=None) -> Stream:
    stream = pdf.make_stream(content)
    stream[Name("/Type")] = Name("/XObject")
    stream[Name("/Subtype")] = Name("/Form")
    stream[Name("/BBox")] = Array(bbox)
    if resources is not None:
        stream[Name("/Resources")] = resources
    return stream


def _text_ap(pdf, helv, text: str, width: int = 200, height: int = 20) -> Stream:
    body = (f"q\n1 1 1 rg\n0 0 {width} {height} re\nf\n0 G\n0.5 0.5 {width - 1} {height - 1} re\ns\nQ\n"
            f"/Tx BMC\nq\n1 1 {width - 2} {height - 2} re\nW\nn\nBT\n/Helv 10 Tf\n0 g\n2 6 Td\n"
            f"({text}) Tj\nET\nQ\nEMC\n").encode("ascii")
    resources = Dictionary(Font=Dictionary(Helv=helv), ProcSet=Array([Name("/PDF"), Name("/Text")]))
    return _xobject(pdf, body, [0, 0, width, height], resources)


def make_acrobat_form(path: Path, *, sig_flags=1, mutate=None) -> None:
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    page = pdf.pages[0]
    body_font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"),
                                             BaseFont=Name("/Times-Roman")))
    helv = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"),
                                        BaseFont=Name("/Helvetica"), Name=Name("/Helv"),
                                        Encoding=Name("/WinAnsiEncoding")))
    page.obj[Name("/Resources")] = Dictionary(Font=Dictionary(F1=body_font))
    page.obj[Name("/Contents")] = pdf.make_stream(PAGE_CONTENT)

    def widget(rect, flags=4, **extra):
        return pdf.make_indirect(Dictionary(Type=Name("/Annot"), Subtype=Name("/Widget"),
                                            Rect=Array(rect), F=flags, P=page.obj, **extra))

    def text_widget(name, rect, value):
        return widget(rect, FT=Name("/Tx"), T=String(name), V=String(value),
                      DA=String("/Helv 10 Tf 0 g"),
                      AP=Dictionary(N=_text_ap(pdf, helv, value)))

    client_id = text_widget("client_id", [72, 690, 272, 710], "ACME-1001")
    filing_date = text_widget("filing_date", [72, 650, 272, 670], "2026-03-31")
    entity = widget([72, 610, 272, 630], FT=Name("/Ch"), Ff=1 << 17, T=String("entity"),
                    Opt=Array([String("LLC"), String("S Corp"), String("Partnership")]),
                    V=String("LLC"), DA=String("/Helv 10 Tf 0 g"),
                    AP=Dictionary(N=_text_ap(pdf, helv, "LLC")))
    box_on = _xobject(pdf, b"q 0 g 2 2 10 10 re f Q\n", [0, 0, 14, 14])
    box_off = _xobject(pdf, b"q Q\n", [0, 0, 14, 14])
    final_flag = widget([72, 570, 86, 584], FT=Name("/Btn"), T=String("final_flag"),
                        V=Name("/Off"), AS=Name("/Off"),
                        AP=Dictionary(N=Dictionary(Yes=box_on, Off=box_off)))
    method = pdf.make_indirect(Dictionary(FT=Name("/Btn"), Ff=49152, T=String("method"),
                                          V=Name("/Accrual")))
    radios = []
    for label, left in (("Accrual", 72), ("Cash", 172)):
        dot_on = _xobject(pdf, b"q 0.5 g 0 0 14 14 re S 0 g 4 4 6 6 re f Q\n", [0, 0, 14, 14])
        dot_off = _xobject(pdf, b"q 0.5 g 0 0 14 14 re S Q\n", [0, 0, 14, 14])
        radios.append(widget([left, 520, left + 14, 534], Parent=method, TU=String(label),
                             AS=Name("/Accrual") if label == "Accrual" else Name("/Off"),
                             AP=Dictionary(N=Dictionary(**{label: dot_on, "Off": dot_off}))))
    method[Name("/Kids")] = Array(radios)
    # Acrobat saves a blank slot as Print + Locked (132).
    slot = widget([72, 420, 272, 460], flags=132, FT=Name("/Sig"), T=String("signer_slot"),
                  AP=Dictionary(N=_xobject(pdf, b"q\nQ\n", [0, 0, 200, 40], Dictionary())))
    page.obj[Name("/Annots")] = Array([client_id, filing_date, entity, final_flag, *radios, slot])
    acro = Dictionary(Fields=Array([client_id, filing_date, entity, final_flag, method, slot]),
                      DA=String("/Helv 10 Tf 0 g"), DR=Dictionary(Font=Dictionary(Helv=helv)),
                      NeedAppearances=False)
    if sig_flags is not None:
        acro[Name("/SigFlags")] = sig_flags
    pdf.Root[Name("/AcroForm")] = pdf.make_indirect(acro)
    if mutate is not None:
        mutate(pdf)
    pdf.save(path)


def _field(pdf, name: str):
    return next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == name)


def _by_label(listing: dict) -> dict:
    return {field["label"]: field for field in listing["fields"]}


def _spec(source: Path, listing: dict, label: str, value) -> dict:
    return {"path": str(source), "page_index": 0, "source_sha256": listing["source_sha256"],
            "field_id": _by_label(listing)[label]["id"], "value": value}


def _fill(source: Path, output: Path, label: str, value) -> dict:
    listing = form_fields({"path": str(source), "page_index": 0})
    spec = _spec(source, listing, label, value)
    preview = form_fill_preview(spec)
    return form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})


def _ap_bytes(field):
    normal = field[Name("/AP")][Name("/N")]
    if isinstance(normal, Stream):
        return normal.read_bytes()
    return tuple(sorted((str(key), stream.read_bytes()) for key, stream in normal.items()))


def _annot_names(pdf) -> list[str]:
    return [str(a.T) if Name("/T") in a else f"{a.Parent.T}/{a.TU}" for a in pdf.pages[0].obj.Annots]


def _operators(stream) -> list[str]:
    return [str(inst.operator) for inst in pikepdf.parse_content_stream(stream)]


def test_acrobat_form_with_sigflags_one_lists_all_six_fields(tmp_path):
    source = tmp_path / "form.pdf"
    make_acrobat_form(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0, "include_page_image": True})
    assert listing["source_sha256"] == sha256(original).hexdigest()
    assert listing["field_count"] == 6 and listing["page_png"]
    assert [f["label"] for f in listing["fields"]] == NAMES
    assert [f["kind"] for f in listing["fields"]] == [
        "text", "text", "choice", "checkbox", "radio", "signature"]
    fields = _by_label(listing)
    assert fields["client_id"]["value"] == "ACME-1001"
    assert fields["filing_date"]["value"] == "2026-03-31"
    assert fields["entity"]["value"] == "LLC"
    assert [o["value"] for o in fields["entity"]["options"]] == ["LLC", "S Corp", "Partnership"]
    assert fields["final_flag"]["value"] is False
    assert fields["method"]["value"] == "Accrual"
    assert [o["label"] for o in fields["method"]["options"]] == ["Accrual", "Cash"]
    slot = fields["signer_slot"]
    assert slot["value"] == "" and slot["signed"] is False and slot["read_only"] is True
    assert source.read_bytes() == original


@pytest.mark.parametrize("sig_flags", [None, 0])
def test_same_form_without_signature_flags_still_lists(tmp_path, sig_flags):
    source = tmp_path / "form.pdf"
    make_acrobat_form(source, sig_flags=sig_flags)
    assert [f["label"] for f in form_fields({"path": str(source), "page_index": 0})["fields"]] == NAMES


def test_text_fill_previews_then_applies_to_separate_file_and_preserves_everything(tmp_path):
    source, output = tmp_path / "form.pdf", tmp_path / "filled.pdf"
    make_acrobat_form(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0})
    spec = _spec(source, listing, "client_id", "ACME-2002")
    preview = form_fill_preview(spec)
    assert preview["before"] == "ACME-1001" and preview["after"] == "ACME-2002"
    assert preview["before_png"] != preview["after_png"] and not output.exists()
    applied = form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})
    assert source.read_bytes() == original
    assert applied["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    with pytest.raises(FormCopyRefusal, match="FORM_OUTPUT_EXISTS"):
        form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})

    after = form_fields({"path": str(output), "page_index": 0})
    assert [f["label"] for f in after["fields"]] == NAMES
    after_fields, before_fields = _by_label(after), _by_label(listing)
    assert after_fields["client_id"]["value"] == "ACME-2002"
    for label in NAMES[1:]:
        assert after_fields[label]["value"] == before_fields[label]["value"]
        assert after_fields[label]["rect"] == before_fields[label]["rect"]
    assert after_fields["method"]["value"] == "Accrual"
    assert after_fields["signer_slot"]["signed"] is False

    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        assert new.Root.AcroForm.SigFlags == 1
        assert _annot_names(new) == _annot_names(old)
        assert [str(f.T) for f in new.Root.AcroForm.Fields] == NAMES
        assert new.pages[0].obj.Contents.read_bytes() == old.pages[0].obj.Contents.read_bytes() == PAGE_CONTENT
        old_slot, new_slot = _field(old, "signer_slot"), _field(new, "signer_slot")
        assert Name("/V") not in new_slot and Name("/Lock") not in new_slot
        assert new_slot.FT == Name("/Sig") and int(new_slot.F) == int(old_slot.F) == 132
        assert _ap_bytes(new_slot) == _ap_bytes(old_slot)
        old_radio, new_radio = _field(old, "method"), _field(new, "method")
        assert new_radio.V == old_radio.V == Name("/Accrual")
        assert [k.AS for k in new_radio.Kids] == [k.AS for k in old_radio.Kids] == [Name("/Accrual"), Name("/Off")]
        assert [_ap_bytes(k) for k in new_radio.Kids] == [_ap_bytes(k) for k in old_radio.Kids]
        for untouched in ("filing_date", "entity", "final_flag"):
            assert _ap_bytes(_field(new, untouched)) == _ap_bytes(_field(old, untouched))
            assert _field(new, untouched).V == _field(old, untouched).V
        changed_old = _field(old, "client_id")[Name("/AP")][Name("/N")]
        changed_new = _field(new, "client_id")[Name("/AP")][Name("/N")]
        assert b"(ACME-2002) Tj" in changed_new.read_bytes()
        assert _operators(changed_new) == _operators(changed_old)
        assert str(_field(new, "client_id").V) == "ACME-2002"


def test_second_fill_can_chain_from_the_first_output(tmp_path):
    source, first, second = tmp_path / "form.pdf", tmp_path / "one.pdf", tmp_path / "two.pdf"
    make_acrobat_form(source)
    _fill(source, first, "client_id", "ACME-2002")
    first_bytes = first.read_bytes()
    _fill(first, second, "filing_date", "2026-06-30")
    assert first.read_bytes() == first_bytes
    values = {f["label"]: f["value"] for f in form_fields({"path": str(second), "page_index": 0})["fields"]}
    assert values["client_id"] == "ACME-2002" and values["filing_date"] == "2026-06-30"
    assert values["signer_slot"] == "" and values["method"] == "Accrual"


@pytest.mark.parametrize("label,value", [("entity", "S Corp"), ("final_flag", True), ("method", "Cash")])
def test_other_ordinary_fields_fill_and_the_slot_stays_blank(tmp_path, label, value):
    source, output = tmp_path / "form.pdf", tmp_path / "filled.pdf"
    make_acrobat_form(source)
    before = _by_label(form_fields({"path": str(source), "page_index": 0}))
    _fill(source, output, label, value)
    after = _by_label(form_fields({"path": str(output), "page_index": 0}))
    assert after[label]["value"] == value
    for other in NAMES:
        if other != label:
            assert after[other]["value"] == before[other]["value"]
    with pikepdf.open(output) as new:
        assert new.Root.AcroForm.SigFlags == 1
        slot = _field(new, "signer_slot")
        assert Name("/V") not in slot and slot.FT == Name("/Sig")
        if label == "method":
            assert [k.AS for k in _field(new, "method").Kids] == [Name("/Off"), Name("/Cash")]


@pytest.mark.parametrize("value", ["Jane Doe", True, ""])
def test_signature_slot_cannot_be_filled_or_signed(tmp_path, value):
    source = tmp_path / "form.pdf"
    make_acrobat_form(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0})
    with pytest.raises(FormCopyRefusal, match="FORM_PROTECTED_FIELD"):
        form_fill_preview(_spec(source, listing, "signer_slot", value))
    assert source.read_bytes() == original


def test_stale_preview_and_changed_source_are_refused(tmp_path):
    source, output = tmp_path / "form.pdf", tmp_path / "filled.pdf"
    make_acrobat_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    spec = _spec(source, listing, "client_id", "ACME-2002")
    preview = form_fill_preview(spec)
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": "stale", "output_path": str(output)})
    source.write_bytes(source.read_bytes() + b"\n% changed after listing\n")
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})
    assert not output.exists()


def _set_flags(value):
    return lambda pdf: pdf.Root.AcroForm.__setitem__(Name("/SigFlags"), value)


def _signed_dictionary(pdf):
    return pdf.make_indirect(Dictionary(Type=Name("/Sig"), Filter=Name("/Adobe.PPKLite"),
                                        SubFilter=Name("/adbe.pkcs7.detached"),
                                        ByteRange=Array([0, 10, 20, 30]), Contents=String("00")))


def _drop_slot(pdf):
    acro = pdf.Root.AcroForm
    acro[Name("/Fields")] = Array([f for f in acro.Fields if str(f.T) != "signer_slot"])
    page = pdf.pages[0].obj
    page[Name("/Annots")] = Array([a for a in page.Annots
                                   if Name("/T") not in a or str(a.T) != "signer_slot"])


def _slot_set(key, make):
    return lambda pdf: _field(pdf, "signer_slot").__setitem__(Name(key), make(pdf))


def _slot_text(pdf):
    ap = _field(pdf, "signer_slot")[Name("/AP")][Name("/N")]
    ap.write(b"BT /F1 10 Tf 4 4 Td (Signed) Tj ET\n")


def _root_set(key, make):
    return lambda pdf: pdf.Root.__setitem__(Name(key), make(pdf))


JS_ACTION = lambda pdf: Dictionary(S=Name("/JavaScript"), JS=String("app.alert(1)"))  # noqa: E731


@pytest.mark.parametrize("mutate,code", [
    pytest.param(_set_flags(3), "FORM_UNSAFE_DOCUMENT", id="signed-and-append-only-3"),
    pytest.param(_set_flags(2), "FORM_UNSAFE_DOCUMENT", id="append-only-2"),
    pytest.param(_set_flags(4), "FORM_UNSAFE_DOCUMENT", id="unknown-bit-4"),
    pytest.param(_set_flags(-1), "FORM_UNSAFE_DOCUMENT", id="negative"),
    pytest.param(_set_flags(True), "FORM_UNSAFE_DOCUMENT", id="boolean"),
    pytest.param(_set_flags(Name("/Bogus")), "FORM_UNSAFE_DOCUMENT", id="name"),
    pytest.param(_set_flags(Decimal("1.5")), "FORM_UNSAFE_DOCUMENT", id="real"),
    pytest.param(_set_flags(String("1")), "FORM_UNSAFE_DOCUMENT", id="string"),
    pytest.param(_drop_slot, "FORM_UNSAFE_DOCUMENT", id="flag-without-any-slot"),
    pytest.param(_slot_set("/V", _signed_dictionary), "FORM_PROTECTED_FIELD|FORM_UNSAFE_DOCUMENT", id="signed-dictionary"),
    pytest.param(_slot_set("/V", lambda pdf: String("typed name")), "FORM_PROTECTED_FIELD", id="slot-value"),
    pytest.param(_slot_set("/DV", lambda pdf: String("x")), "FORM_PROTECTED_FIELD", id="slot-default"),
    pytest.param(_slot_set("/SV", lambda pdf: Dictionary(Type=Name("/SV"))), "FORM_PROTECTED_FIELD", id="slot-seed"),
    pytest.param(_slot_set("/Lock", lambda pdf: Dictionary(Action=Name("/All"))), "FORM_PROTECTED_FIELD", id="slot-lock"),
    pytest.param(_slot_set("/A", lambda pdf: Dictionary(S=Name("/URI"), URI=String("https://example.invalid/"))),
                 "FORM_PROTECTED_FIELD|FORM_UNSAFE_DOCUMENT", id="slot-action"),
    pytest.param(_slot_set("/AA", lambda pdf: Dictionary(Fo=JS_ACTION(pdf))),
                 "FORM_PROTECTED_FIELD|FORM_UNSAFE_DOCUMENT", id="slot-javascript"),
    pytest.param(_slot_text, "FORM_UNSAFE_DOCUMENT", id="slot-shows-text"),
    pytest.param(_root_set("/Stray", _signed_dictionary), "FORM_UNSAFE_DOCUMENT", id="stray-signed-dictionary"),
    pytest.param(_root_set("/DSS", lambda pdf: Dictionary()), "FORM_UNSAFE_DOCUMENT", id="validation-store"),
    pytest.param(_root_set("/Perms", lambda pdf: Dictionary(DocMDP=Dictionary())), "FORM_UNSAFE_DOCUMENT", id="certified"),
    pytest.param(_root_set("/OpenAction", JS_ACTION), "FORM_UNSAFE_DOCUMENT", id="open-action"),
    pytest.param(_root_set("/Names", lambda pdf: Dictionary(JavaScript=Dictionary(Names=Array()))),
                 "FORM_UNSAFE_DOCUMENT", id="document-javascript"),
    pytest.param(lambda pdf: pdf.Root.AcroForm.__setitem__(Name("/NeedAppearances"), True),
                 "FORM_UNSAFE_DOCUMENT", id="need-appearances"),
    pytest.param(lambda pdf: pdf.Root.AcroForm.__setitem__(Name("/XFA"), String("dynamic")),
                 "FORM_UNSAFE_DOCUMENT", id="xfa"),
    pytest.param(lambda pdf: _field(pdf, "client_id").__setitem__(Name("/AA"), Dictionary(K=JS_ACTION(pdf))),
                 "FORM_UNSAFE_DOCUMENT", id="field-javascript"),
])
def test_signed_ambiguous_scripted_or_malformed_variants_are_refused(tmp_path, mutate, code):
    source = tmp_path / "variant.pdf"
    make_acrobat_form(source, mutate=mutate)
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match=code) as error:
        form_fields({"path": str(source), "page_index": 0})
    assert "ACME" not in str(error.value)
    assert source.read_bytes() == original


def _edit_text_ap(old: bytes, new: bytes):
    def change(pdf):
        ap = _field(pdf, "client_id")[Name("/AP")][Name("/N")]
        content = ap.read_bytes()
        assert old in content
        ap.write(content.replace(old, new))
    return change


def _resource_edit(edit):
    return lambda pdf: edit(_field(pdf, "client_id")[Name("/AP")][Name("/N")])


@pytest.mark.parametrize("mutate", [
    pytest.param(_edit_text_ap(b"\nET\n", b"\nET\n/Fm0 Do\n"), id="extra-operator"),
    pytest.param(_edit_text_ap(b"(ACME-1001)", b"(ACME-9999)"), id="value-and-appearance-disagree"),
    pytest.param(_edit_text_ap(b"2 6 Td", b"2 30 Td"), id="text-outside-clip"),
    pytest.param(_edit_text_ap(b"0 0 200 20 re", b"0 0 100 20 re"), id="background-not-bbox"),
    pytest.param(_edit_text_ap(b"1 1 198 18 re", b"1 1 400 18 re"), id="clip-outside-bbox"),
    pytest.param(_edit_text_ap(b"/Helv 10 Tf", b"/Nope 10 Tf"), id="missing-font"),
    pytest.param(_edit_text_ap(b"/Helv 10 Tf", b"/Helv 0 Tf"), id="automatic-size"),
    pytest.param(_edit_text_ap(b"/Tx BMC", b"/Foo BMC"), id="wrong-marked-content"),
    pytest.param(_resource_edit(lambda ap: ap.Resources.__setitem__(Name("/XObject"), Dictionary())),
                 id="extra-resource-kind"),
    pytest.param(_resource_edit(lambda ap: ap.Resources.__setitem__(
        Name("/ProcSet"), Array([Name("/PDF"), Name("/ImageB")]))), id="odd-procset"),
    pytest.param(_resource_edit(lambda ap: ap.__setitem__(
        Name("/Matrix"), Array([2, 0, 0, 2, 0, 0]))), id="transformed"),
    pytest.param(_resource_edit(lambda ap: ap.Resources.Font.Helv.__setitem__(
        Name("/FontDescriptor"), Dictionary())), id="embedded-font-descriptor"),
])
def test_tampered_acrobat_text_appearance_is_not_admitted(tmp_path, mutate):
    source = tmp_path / "tampered.pdf"
    make_acrobat_form(source, mutate=mutate)
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match=ANY_REFUSAL):
        form_fields({"path": str(source), "page_index": 0})
    assert source.read_bytes() == original


def test_unsupported_values_still_refused_on_the_acrobat_layout(tmp_path):
    source = tmp_path / "form.pdf"
    make_acrobat_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    for value, code in (("ACME-1001", "FORM_INVALID_VALUE"), ("café", "FORM_INVALID_VALUE"),
                        ("line\nbreak", "FORM_INVALID_VALUE"), ("X" * 150, "FORM_INVALID_VALUE")):
        with pytest.raises(FormCopyRefusal, match=code):
            form_fill_preview(_spec(source, listing, "client_id", value))
