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
import re
import zlib

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
import pytest

from workpaper_engine.form_author import _signature_content
from workpaper_engine.form_copy import (FormCopyRefusal, _bounded_radio_stream,
                                        form_fields, form_fill_apply, form_fill_preview)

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


# ---------------------------------------------------------------------------------------------
# Acrobat resave: native unsigned-slot label plus a left-aligned dropdown that starts at the
# clip edge, on the same six-field PDF (synthetic ids only, no client data).
# ---------------------------------------------------------------------------------------------
SLOT_W, SLOT_H = Decimal("203.7000"), Decimal("45.7200")
ENTITY_CLIP = b"2 1 170.6 36.0999 re"
ENTITY_TD = b"2 14.598 Td"


def _native_label_stream(pdf, content: bytes | None = None, resources=None) -> Stream:
    if content is None:
        content = _signature_content(SLOT_W, SLOT_H)
    if resources is None:
        resources = Dictionary(Font=Dictionary(Helv=pdf.Root.AcroForm.DR.Font.Helv))
    return _xobject(pdf, content, [0, 0, SLOT_W, SLOT_H], resources)


def _entity_body(text: str = "S-Corp") -> bytes:
    return (b"q\n1 1 1 rg\n0 0 174.6 38.0999 re\nf\n0 G\n0.5 0.5 173.6 37.0999 re\ns\nQ\n"
            b"/Tx BMC\nq\n" + ENTITY_CLIP + b"\nW\nn\nBT\n/Helv 12 Tf\n0 g\n" + ENTITY_TD +
            b"\n(" + text.encode("ascii") + b") Tj\nET\nQ\nEMC\n")


def _native_client(pdf) -> None:
    client = _field(pdf, "client_id")
    client[Name("/V")] = String("STAG-99")
    ap = client[Name("/AP")][Name("/N")]
    ap.write(ap.read_bytes().replace(b"ACME-1001", b"STAG-99"))


def _native_entity(pdf) -> None:
    entity = _field(pdf, "entity")
    entity[Name("/Rect")] = Array([72, 610, Decimal("246.6"), Decimal("648.0999")])
    entity[Name("/Opt")] = Array([Array([String("S"), String("S-Corp")]),
                                  Array([String("C"), String("C-Corp")]),
                                  Array([String("L"), String("LLC")])])
    entity[Name("/V")] = String("S")
    entity[Name("/DA")] = String("/Helv 12 Tf 0 g")
    entity[Name("/AP")] = Dictionary(N=_xobject(pdf, _entity_body(), [0, 0, Decimal("174.6"), Decimal("38.0999")],
                                                Dictionary(Font=Dictionary(Helv=pdf.Root.AcroForm.DR.Font.Helv),
                                                           ProcSet=Array([Name("/PDF"), Name("/Text")]))))


def _native_slot(pdf) -> None:
    slot = _field(pdf, "signer_slot")
    slot[Name("/F")] = 4
    slot[Name("/Rect")] = Array([72, 420, Decimal("275.7"), Decimal("465.72")])
    slot[Name("/AP")] = Dictionary(N=_native_label_stream(pdf))


def _native_layout(pdf) -> None:
    _native_client(pdf)
    _native_entity(pdf)
    _native_slot(pdf)


def make_native_form(path: Path, *, mutate=None) -> None:
    def build(pdf):
        _native_layout(pdf)
        if mutate is not None:
            mutate(pdf)
    make_acrobat_form(path, mutate=build)


def _edit_ap(name: str, old: bytes, new: bytes):
    def change(pdf):
        ap = _field(pdf, name)[Name("/AP")][Name("/N")]
        content = ap.read_bytes()
        assert old in content
        ap.write(content.replace(old, new))
    return change


def _slot_stream(pdf):
    return _field(pdf, "signer_slot")[Name("/AP")][Name("/N")]


def _other_font(pdf, base="/Times-Roman"):
    return pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name(base),
                                        Encoding=Name("/WinAnsiEncoding")))


def test_native_unsigned_label_is_exactly_the_writer_output():
    content = _signature_content(SLOT_W, SLOT_H)
    assert b"(Signature \\(unsigned\\)) Tj" in content and b"0 0 203.7000 45.7200 re" in content
    assert b"/Helv 12 Tf" in content and b"1 0 0 1 4 19.26 Tm" in content


def test_native_slot_and_left_edge_dropdown_list_fill_and_reopen_together(tmp_path):
    source, output, second = tmp_path / "form.pdf", tmp_path / "one.pdf", tmp_path / "two.pdf"
    make_native_form(source)
    original = source.read_bytes()
    listing = form_fields({"path": str(source), "page_index": 0, "include_page_image": True})
    assert [f["label"] for f in listing["fields"]] == NAMES and listing["field_count"] == 6
    fields = _by_label(listing)
    assert fields["client_id"]["value"] == "STAG-99"
    assert fields["entity"]["value"] == "S"
    assert fields["entity"]["options"] == [{"value": "S", "label": "S-Corp"},
                                           {"value": "C", "label": "C-Corp"},
                                           {"value": "L", "label": "LLC"}]
    slot = fields["signer_slot"]
    assert slot["value"] == "" and slot["signed"] is False and slot["read_only"] is True
    assert source.read_bytes() == original

    spec = _spec(source, listing, "client_id", "00127")
    preview = form_fill_preview(spec)
    assert preview["before"] == "STAG-99" and preview["after"] == "00127"
    form_fill_apply({**spec, "preview_id": preview["preview_id"], "output_path": str(output)})
    after = _by_label(form_fields({"path": str(output), "page_index": 0}))
    assert [f["label"] for f in after.values()] == NAMES
    assert after["client_id"]["value"] == "00127"
    for label in NAMES[1:]:
        assert after[label]["value"] == fields[label]["value"]
        assert after[label]["rect"] == fields[label]["rect"]
    assert after["entity"]["options"] == fields["entity"]["options"]
    assert after["signer_slot"]["signed"] is False and after["signer_slot"]["read_only"] is True
    with pikepdf.open(source) as old, pikepdf.open(output) as new:
        assert new.Root.AcroForm.SigFlags == 1
        new_slot, old_slot = _field(new, "signer_slot"), _field(old, "signer_slot")
        assert Name("/V") not in new_slot and new_slot.FT == Name("/Sig") and int(new_slot.F) == 4
        assert _ap_bytes(new_slot) == _ap_bytes(old_slot)
        assert b"Signature \\(unsigned\\)" in _ap_bytes(new_slot)
        assert str(_field(new, "entity").V) == "S" and _ap_bytes(_field(new, "entity")) == _ap_bytes(_field(old, "entity"))
        assert b"(00127) Tj" in _ap_bytes(_field(new, "client_id"))

    # The dropdown itself fills from the left clip edge and the saved copy chains again.
    _fill(output, second, "entity", "L")
    chained = _by_label(form_fields({"path": str(second), "page_index": 0}))
    assert chained["entity"]["value"] == "L" and chained["client_id"]["value"] == "00127"
    with pikepdf.open(second) as new:
        assert b"(LLC) Tj" in _ap_bytes(_field(new, "entity"))
        assert b"2 14.598 Td" in _ap_bytes(_field(new, "entity"))
        assert Name("/V") not in _field(new, "signer_slot")


def test_each_half_of_the_resave_is_independently_supported(tmp_path):
    only_slot, only_entity = tmp_path / "slot.pdf", tmp_path / "entity.pdf"
    make_acrobat_form(only_slot, mutate=_native_slot)
    assert form_fields({"path": str(only_slot), "page_index": 0})["field_count"] == 6

    def entity_with_plain_blank_slot(pdf):
        _native_entity(pdf)
        slot = _field(pdf, "signer_slot")
        slot[Name("/AP")] = Dictionary(N=_xobject(pdf, b"q\nQ\n", [0, 0, 200, 40], Dictionary()))

    make_acrobat_form(only_entity, mutate=entity_with_plain_blank_slot)
    assert form_fields({"path": str(only_entity), "page_index": 0})["field_count"] == 6


@pytest.mark.parametrize("rewrite", [
    pytest.param(lambda c: re.sub(rb"(\d+\.\d*?)0+(?=\s)", rb"\1", c), id="trimmed-decimals"),
    pytest.param(lambda c: re.sub(rb"(\d+\.\d+)(?=\s)", rb"\g<1>000", c), id="padded-decimals"),
])
def test_equivalent_decimals_in_the_native_label_are_recognized(tmp_path, rewrite):
    source = tmp_path / "form.pdf"

    def mutate(pdf):
        stream = _slot_stream(pdf)
        content = stream.read_bytes()
        changed = rewrite(content)
        assert changed != content
        stream.write(changed)

    make_native_form(source, mutate=mutate)
    assert form_fields({"path": str(source), "page_index": 0})["field_count"] == 6


def _label(pdf) -> bytes:
    return _slot_stream(pdf).read_bytes()


def _slot_edit(old: bytes, new: bytes):
    return _edit_ap("signer_slot", old, new)


def _slot_append(extra: bytes):
    return lambda pdf: _slot_stream(pdf).write(_label(pdf) + extra)


def _slot_states(pdf):
    stream = _slot_stream(pdf)
    slot = _field(pdf, "signer_slot")
    slot[Name("/AP")] = Dictionary(N=Dictionary(Off=stream, On=_native_label_stream(pdf)))


def _slot_resources(edit):
    return lambda pdf: edit(pdf, _slot_stream(pdf))


@pytest.mark.parametrize("mutate", [
    pytest.param(_slot_edit(b"(Signature \\(unsigned\\))", b"(Approved by J. Doe)"), id="arbitrary-text"),
    pytest.param(_slot_edit(b"(Signature \\(unsigned\\))", b"(Signature \\(signed\\))"), id="near-label"),
    pytest.param(_slot_edit(b"(Signature \\(unsigned\\))", b"(Signature \\(unsigned\\) ) "), id="padded-label"),
    pytest.param(_slot_append(b"0 0 10 10 re\nf\n"), id="vector-mark"),
    pytest.param(_slot_edit(b"\nET\n", b"\nET\n/Fm0 Do\n"), id="external-content"),
    pytest.param(_slot_edit(b"\nET\n", b"\nET\nBT\n/Helv 12 Tf\n1 0 0 1 4 4 Tm\n(Extra) Tj\nET\n"), id="second-text-run"),
    pytest.param(_slot_edit(b"/Helv 12 Tf", b"/Helv 6 Tf"), id="wrong-size"),
    pytest.param(_slot_edit(b"1 0 0 1 4 19.26 Tm", b"1 0 0 1 4 5 Tm"), id="wrong-placement"),
    pytest.param(_slot_edit(b"1 0 0 1 4 19.26 Tm", b"2 0 0 2 4 19.26 Tm"), id="scaled-text"),
    pytest.param(_slot_edit(b"0 0 203.7000 45.7200 re", b"0 0 100 45.7200 re"), id="background-not-bbox"),
    pytest.param(_slot_edit(b"1 1 201.7000 43.7200 re", b"0 0 300 300 re"), id="clip-too-large"),
    pytest.param(_slot_edit(b"0.35 0.35 0.35 rg", b"1 0 0 rg"), id="foreign-colour"),
    pytest.param(_slot_edit(b"\nQ\n", b"\n"), id="unbalanced-state"),
    pytest.param(_slot_edit(b"Tj\nET", b"Tj\nET\n(unterminated"), id="malformed-content"),
    pytest.param(_slot_edit(b"/Helv 12 Tf", b"/Nope 12 Tf"), id="unknown-font-name"),
    pytest.param(lambda pdf: _slot_stream(pdf).write(_label(pdf) + b"% " + b"x" * 70000 + b"\n"), id="oversized"),
    pytest.param(_slot_states, id="appearance-states"),
    pytest.param(_slot_resources(lambda pdf, s: s.Resources.__setitem__(Name("/XObject"), Dictionary())),
                 id="foreign-resource-kind"),
    pytest.param(_slot_resources(lambda pdf, s: s.Resources.__setitem__(
        Name("/ProcSet"), Array([Name("/PDF"), Name("/Text")]))), id="procset-resource"),
    pytest.param(_slot_resources(lambda pdf, s: s.Resources.Font.__setitem__(Name("/F1"), _other_font(pdf))),
                 id="second-font"),
    pytest.param(_slot_resources(lambda pdf, s: s.Resources.__setitem__(
        Name("/Font"), Dictionary(Helv=_other_font(pdf)))), id="non-helvetica-font"),
    pytest.param(_slot_resources(lambda pdf, s: s.Resources.__setitem__(
        Name("/Font"), Dictionary(Helv=_other_font(pdf, "/Helvetica-Bold")))), id="bold-font"),
    pytest.param(_slot_resources(lambda pdf, s: s.Resources.__setitem__(
        Name("/Font"), Dictionary(Helv=pdf.make_indirect(Dictionary(
            Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"),
            FontDescriptor=Dictionary()))))), id="font-descriptor"),
    pytest.param(_slot_resources(lambda pdf, s: s.__setitem__(Name("/Matrix"), Array([2, 0, 0, 2, 0, 0]))),
                 id="transformed"),
    pytest.param(_slot_resources(lambda pdf, s: s.__setitem__(Name("/Group"), Dictionary())), id="transparency-group"),
    pytest.param(lambda pdf: _field(pdf, "signer_slot").__setitem__(Name("/F"), 132), id="locked-flag-on-label"),
    pytest.param(lambda pdf: _field(pdf, "signer_slot").__setitem__(Name("/F"), 6), id="hidden-flag-on-label"),
    pytest.param(lambda pdf: _field(pdf, "signer_slot").__setitem__(Name("/V"), String("typed")), id="value"),
    pytest.param(lambda pdf: _field(pdf, "signer_slot").__setitem__(
        Name("/A"), Dictionary(S=Name("/URI"), URI=String("https://example.invalid/"))), id="action"),
    pytest.param(lambda pdf: _field(pdf, "signer_slot").__setitem__(
        Name("/AA"), Dictionary(Fo=JS_ACTION(pdf))), id="script"),
])
def test_native_label_matching_refuses_every_variant(tmp_path, mutate):
    source = tmp_path / "variant.pdf"
    make_native_form(source, mutate=mutate)
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match=ANY_REFUSAL) as error:
        form_fields({"path": str(source), "page_index": 0})
    assert "STAG" not in str(error.value)
    assert source.read_bytes() == original


def test_native_label_is_not_accepted_as_a_blanket_text_permission(tmp_path):
    source = tmp_path / "other.pdf"
    make_acrobat_form(source, mutate=_slot_text)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(source), "page_index": 0})


def test_native_label_slot_still_cannot_be_filled_or_signed(tmp_path):
    source = tmp_path / "form.pdf"
    make_native_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    for value in ("Jane Doe", True, ""):
        with pytest.raises(FormCopyRefusal, match="FORM_PROTECTED_FIELD"):
            form_fill_preview(_spec(source, listing, "signer_slot", value))


@pytest.mark.parametrize("mutate", [
    pytest.param(_edit_ap("entity", ENTITY_TD, b"1.5 14.598 Td"), id="left-overhang"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"1 14.598 Td"), id="left-of-clip"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2.5 14.598 Td"), id="inside-clip-without-padding"),
    pytest.param(_edit_ap("entity", ENTITY_CLIP, b"2 1 30 36.0999 re"), id="right-overflow"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2 0 Td"), id="below-clip"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2 33 Td"), id="above-clip"),
    pytest.param(_edit_ap("entity", b"/Helv 12 Tf", b"/Helv 40 Tf"), id="oversized-font"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2 /Name Td"), id="name-operand"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2 true Td"), id="boolean-operand"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"(2) 14.598 Td"), id="string-operand"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2 Td"), id="missing-operand"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"2 14.598 3 Td"), id="extra-operand"),
    pytest.param(_edit_ap("entity", ENTITY_TD, b"[2] 14.598 Td"), id="array-operand"),
    pytest.param(_edit_ap("entity", b"(S-Corp)", b"(C-Corp)"), id="shown-text-disagrees"),
])
def test_left_edge_dropdown_keeps_every_fit_safeguard(tmp_path, mutate):
    source = tmp_path / "variant.pdf"
    make_native_form(source, mutate=mutate)
    with pytest.raises(FormCopyRefusal, match=ANY_REFUSAL):
        form_fields({"path": str(source), "page_index": 0})


def test_left_edge_origin_is_not_extended_to_text_fields(tmp_path):
    source = tmp_path / "text.pdf"
    make_native_form(source, mutate=_edit_ap("client_id", b"1 1 198 18 re", b"2 1 196 18 re"))
    # client_id keeps its 2 6 Td origin, which now sits exactly on the new clip edge.
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD|FORM_INVALID_VALUE"):
        form_fields({"path": str(source), "page_index": 0})


def test_left_edge_dropdown_refuses_a_label_that_cannot_fit(tmp_path):
    source = tmp_path / "form.pdf"

    def long_label(pdf):
        options = list(_field(pdf, "entity").Opt)
        options.append(Array([String("W"), String("Wholly Owned Subsidiary Partnership LLC Trust Estate Foundation")]))
        _field(pdf, "entity")[Name("/Opt")] = Array(options)

    make_native_form(source, mutate=long_label)
    listing = form_fields({"path": str(source), "page_index": 0})
    with pytest.raises(FormCopyRefusal, match="FORM_INVALID_VALUE"):
        form_fill_preview(_spec(source, listing, "entity", "W"))


# ---------------------------------------------------------------------------------------------
# Unsigned-slot appearance replaced on the /SigFlags 1 fixture: only a genuinely empty or
# no-paint balanced state (or the exact native label) is admitted.
# ---------------------------------------------------------------------------------------------
def _slot_content(content: bytes, flate: bool = False):
    def change(pdf):
        if flate:
            # pikepdf stores the bytes verbatim when a filter is named, so supply real zlib data.
            _slot_stream(pdf).write(zlib.compress(content), filter=Name("/FlateDecode"))
        else:
            _slot_stream(pdf).write(content)
    return change


def _assert_slot_stored(path: Path, content: bytes, flate: bool) -> None:
    """Reopen the saved fixture and prove what the slot stream actually holds."""
    with pikepdf.open(path) as pdf:
        stream = _slot_stream(pdf)
        assert stream.read_bytes() == content
        if flate:
            filters = stream.get(Name("/Filter"))
            if isinstance(filters, Array):
                assert list(filters) == [Name("/FlateDecode")]
            else:
                assert filters == Name("/FlateDecode")
            assert stream.read_raw_bytes() == zlib.compress(content)


@pytest.mark.parametrize("content,flate", [
    pytest.param(b"", False, id="empty"),
    pytest.param(b"\n", False, id="whitespace-only"),
    pytest.param(b"q\nQ\n", False, id="q-Q"),
    pytest.param(b"q Q", False, id="q-Q-single-line"),
    pytest.param(b"q\nq\nQ\nQ\n", False, id="nested-balanced"),
    pytest.param(b"q\nQ\nq\nQ\n", False, id="sequential-balanced"),
    pytest.param(b"q\nQ\n", True, id="q-Q-flate"),
    pytest.param(b"", True, id="empty-flate"),
])
def test_empty_or_balanced_no_paint_slot_appearance_is_admitted(tmp_path, content, flate):
    source = tmp_path / "blank.pdf"
    make_acrobat_form(source, mutate=_slot_content(content, flate))
    _assert_slot_stored(source, content, flate)
    listing = form_fields({"path": str(source), "page_index": 0})
    assert listing["field_count"] == 6
    assert _by_label(listing)["signer_slot"]["signed"] is False


@pytest.mark.parametrize("content,flate", [
    pytest.param(b"1 1 20 20 re f", False, id="vector-only-fill"),
    pytest.param(b"1 1 20 20 re\nf\n", False, id="vector-fill-lines"),
    pytest.param(b"q\n1 1 20 20 re\nf\nQ\n", False, id="vector-fill-inside-state"),
    pytest.param(b"0 0 200 40 re S", False, id="vector-stroke"),
    pytest.param(b"1 1 20 20 re f", True, id="vector-only-fill-flate"),
    pytest.param(b"1 q Q", False, id="stray-operand-before"),
    pytest.param(b"q Q 1", False, id="stray-operand-after"),
    pytest.param(b"q 1 2 Q", False, id="stray-operands-inside"),
    pytest.param(b"q Q /Name", False, id="stray-name"),
    pytest.param(b"q Q (text)", False, id="stray-string"),
    pytest.param(b"q Q [1 2]", False, id="stray-array"),
    pytest.param(b"Q", False, id="unmatched-Q"),
    pytest.param(b"q", False, id="unclosed-q"),
    pytest.param(b"q q Q", False, id="unclosed-nested-q"),
    pytest.param(b"q Q Q", False, id="extra-Q"),
    pytest.param(b"Q q", False, id="Q-before-q"),
    pytest.param(b"q Q zz", False, id="unknown-command"),
    pytest.param(b"q zz Q", False, id="unknown-command-inside"),
    pytest.param(b"qQ", False, id="glued-tokens"),
    pytest.param(b"q Q % note", False, id="comment"),
    pytest.param(b"q n Q", False, id="no-op-path-end"),
    pytest.param(b"q 0 0 10 10 re W n Q", False, id="clip-only"),
    pytest.param(b"q 1 0 0 rg Q", False, id="colour-state"),
    pytest.param(b"q 2 0 0 2 0 0 cm Q", False, id="transform-state"),
    pytest.param(b"q /Fm0 Do Q", False, id="external-content"),
    pytest.param(b"q /Sh0 sh Q", False, id="shading"),
    pytest.param(b"q BI /W 1 /H 1 /BPC 8 /CS /G ID \x00 EI Q", False, id="inline-image"),
    pytest.param(b"q BT /Helv 10 Tf (x) Tj ET Q", False, id="text-run"),
    pytest.param(b"q Q (unterminated", False, id="malformed-string"),
    pytest.param(b"q Q [1 2", False, id="malformed-array"),
    pytest.param(b"q Q <<", False, id="malformed-dictionary"),
])
def test_arbitrary_drawing_or_malformed_slot_appearance_is_refused(tmp_path, content, flate):
    source = tmp_path / "variant.pdf"
    make_acrobat_form(source, mutate=_slot_content(content, flate))
    _assert_slot_stored(source, content, flate)
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match=ANY_REFUSAL):
        form_fields({"path": str(source), "page_index": 0})
    assert source.read_bytes() == original


_GOOD_FLATE = zlib.compress(b"q\nQ\n")


@pytest.mark.parametrize("raw", [
    pytest.param(b"not zlib data at all", id="garbage"),
    pytest.param(_GOOD_FLATE[:-3], id="truncated"),
    pytest.param(_GOOD_FLATE[:2], id="header-only"),
    pytest.param(_GOOD_FLATE + b"x", id="trailing-bytes"),
    pytest.param(_GOOD_FLATE[:-1] + bytes([_GOOD_FLATE[-1] ^ 0xFF]), id="bad-checksum"),
])
def test_malformed_compressed_slot_appearance_is_refused(tmp_path, raw):
    source = tmp_path / "malformed.pdf"

    def change(pdf):
        _slot_stream(pdf).write(raw, filter=Name("/FlateDecode"))

    make_acrobat_form(source, mutate=change)
    with pikepdf.open(source) as pdf:
        stream = _slot_stream(pdf)
        assert stream.get(Name("/Filter")) == Name("/FlateDecode")
        assert stream.read_raw_bytes() == raw
    original = source.read_bytes()
    with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
        form_fields({"path": str(source), "page_index": 0})
    assert source.read_bytes() == original


def test_zero_length_stream_is_admitted_only_with_the_slot_opt_in(tmp_path):
    path = tmp_path / "zero.pdf"
    with pikepdf.new() as pdf:
        empty = pdf.make_stream(b"")
        empty.write(b"", filter=Name("/FlateDecode"))
        bad = pdf.make_stream(b"")
        bad.write(b"garbage", filter=Name("/FlateDecode"))
        pdf.Root[Name("/Probe")] = Array([empty, bad])
        pdf.save(path)
    with pikepdf.open(path) as pdf:
        empty, bad = list(pdf.Root.Probe)
        assert empty.read_raw_bytes() == b"" and empty.get(Name("/Filter")) == Name("/FlateDecode")
        with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
            _bounded_radio_stream(empty)
        assert _bounded_radio_stream(empty, allow_empty=True) == b""
        for opt_in in (False, True):
            with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD"):
                _bounded_radio_stream(bad, allow_empty=opt_in)


def test_native_label_and_empty_slot_stay_the_only_admitted_appearances(tmp_path):
    native, blank = tmp_path / "native.pdf", tmp_path / "blank.pdf"
    make_native_form(native)
    make_acrobat_form(blank)
    for path in (native, blank):
        assert form_fields({"path": str(path), "page_index": 0})["field_count"] == 6
    drawn = tmp_path / "drawn.pdf"
    make_native_form(drawn, mutate=_slot_content(b"1 1 20 20 re f"))
    with pytest.raises(FormCopyRefusal, match=ANY_REFUSAL):
        form_fields({"path": str(drawn), "page_index": 0})


def test_unsupported_values_still_refused_on_the_acrobat_layout(tmp_path):
    source = tmp_path / "form.pdf"
    make_acrobat_form(source)
    listing = form_fields({"path": str(source), "page_index": 0})
    for value, code in (("ACME-1001", "FORM_INVALID_VALUE"), ("café", "FORM_INVALID_VALUE"),
                        ("line\nbreak", "FORM_INVALID_VALUE"), ("X" * 150, "FORM_INVALID_VALUE")):
        with pytest.raises(FormCopyRefusal, match=code):
            form_fill_preview(_spec(source, listing, "client_id", value))
