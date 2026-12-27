"""Opt-in precision for typed values in verified Acrobat calculation chains."""

from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Name, String
import pytest

from workpaper_engine.form_copy import (
    FormCopyRefusal,
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
)

from test_form_saved_precision import _author, _locked


CORPUS = Path(__file__).resolve().parents[2] / "docs" / "form-calculations" / "corpus"
CAP = CORPUS / "03_percent_rounding_and_cap.pdf"


def _request(path, values, **options):
    digest = sha256(path.read_bytes()).hexdigest()
    fields = {f["label"]: f["id"] for f in form_fields({"path": str(path), "page_index": 0})["fields"]}
    return {"path": str(path), "source_sha256": digest, "include_images": False,
            "changes": [{"page_index": 0, "field_id": fields[name], "value": value}
                        for name, value in values.items()], **options}


def _save(command, output, preview=None):
    draft = preview or form_batch_preview(command)
    result = form_batch_apply({**command, "preview_id": draft["preview_id"], "output_path": str(output)})
    assert result["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    return result


def _display(result, name):
    return next(row["after"] for row in result["recalculated"] if row["name"] == name)


def _read(path, name):
    with pikepdf.open(path) as pdf:
        field = next(field for field in pdf.Root.AcroForm.Fields if str(field.T) == name)
        drawn = [str(inst.operands[0]) for inst in pikepdf.parse_content_stream(field.AP.N)
                 if str(inst.operator) == "Tj"]
        return str(field.get("/V", "")), drawn


def test_typed_currency_matches_acrobat_cent_and_preserves_legacy_control(tmp_path):
    before = CAP.read_bytes()
    command = _request(CAP, {"base_amt": "200.554", "carryover": "0.004"})
    legacy = form_batch_preview(command)
    explicit_false = form_batch_preview({**command, "preserve_input_precision": False})
    assert legacy == explicit_false
    precision_command = {**command, "preserve_input_precision": True}
    precise = form_batch_preview(precision_command)
    assert precise["changes"] == legacy["changes"]
    assert _display(legacy, "ded_total") == "$15,200.55"
    assert _display(precise, "ded_total") == "$15,200.56"
    assert _display(form_calc_preview(precision_command), "ded_total") == "$15,200.56"
    assert precise["preview_id"] != legacy["preview_id"]

    legacy_path = tmp_path / "legacy.pdf"
    precise_path = tmp_path / "precise.pdf"
    _save(command, legacy_path, legacy)
    _save(precision_command, precise_path, precise)
    assert _read(legacy_path, "base_amt") == ("200.55", ["$200.55"])
    assert _read(legacy_path, "carryover") == ("0", ["$0.00"])
    assert _read(legacy_path, "ded_total") == ("15200.55", ["$15,200.55"])
    assert _read(precise_path, "base_amt") == ("200.554", ["$200.55"])
    assert _read(precise_path, "carryover") == ("0.004", ["$0.00"])
    assert _read(precise_path, "ded_total") == ("15200.558", ["$15,200.56"])
    assert _display(form_calc_preview(_request(precise_path, {})), "ded_total") == "$15,200.56"
    assert _display(form_calc_preview(_request(precise_path, {"tentative_ded": "12000.00"})),
                    "ded_total") == "$12,200.56"
    assert CAP.read_bytes() == before


def test_same_display_edit_requires_a_new_preview_for_each_effective_number(tmp_path):
    command = _request(CAP, {"base_amt": "100.554"}, preserve_input_precision=True)
    draft = form_batch_preview({**command, "include_images": True})
    assert draft["changes"][0]["before"] == draft["changes"][0]["after"] == "$100.55"
    assert draft["before_png"] == draft["after_png"]

    new_value = {**command, "changes": [{**command["changes"][0], "value": "100.553"}]}
    output = tmp_path / "stale.pdf"
    with pytest.raises(FormCopyRefusal, match="preview changed"):
        _save(new_value, output, draft)
    assert not output.exists()

    non_opt_in = _request(CAP, {"base_amt": "200.554", "carryover": "0.004"})
    other_mode = {**non_opt_in, "preserve_input_precision": True}
    with pytest.raises(FormCopyRefusal, match="preview changed"):
        _save(other_mode, output, form_batch_preview(non_opt_in))
    with pytest.raises(FormCopyRefusal, match="preview changed"):
        _save(non_opt_in, output, form_batch_preview(other_mode))
    assert not output.exists()

    saved = tmp_path / "same-display.pdf"
    _save(command, saved, draft)
    assert _read(saved, "base_amt") == ("100.554", ["$100.55"])
    assert _read(saved, "ded_total") == ("15100.554", ["$15,100.55"])
    restored = tmp_path / "restored.pdf"
    _save(_request(saved, {"base_amt": "100.55"}, preserve_input_precision=True), restored)
    assert _read(restored, "base_amt") == ("100.55", ["$100.55"])
    assert _read(restored, "ded_total") == ("15100.55", ["$15,100.55"])


def test_signed_plain_number_blanks_and_text_identifiers(tmp_path):
    numeric = {"kind": "number", "decimals": 2, "negative_style": "parens"}
    form = _author(tmp_path, [
        {"name": "a", "default_value": "1.00", "format": numeric},
        {"name": "b", "default_value": "2.00", "format": numeric},
        {"name": "reference", "format": {"kind": "none"}, "default_value": "007"},
        _locked("total", {"op": "sum", "fields": ["a", "b"]}),
    ])
    command = _request(form, {"a": "(10.004)", "b": "20.001-", "reference": "000123.456"},
                       preserve_input_precision=True)
    signed = tmp_path / "signed.pdf"
    result = _save(command, signed)
    assert _read(signed, "a") == ("-10.004", ["(10.00)"])
    assert _read(signed, "b") == ("-20.001", ["(20.00)"])
    assert _read(signed, "total") == ("-30.005", ["-$30.01"])
    assert _read(signed, "reference") == ("000123.456", ["000123.456"])
    listed = form_fields({"path": str(signed), "page_index": 0})["fields"]
    assert all("display_value" not in field for field in listed)
    assert all("display_before" not in row for row in result["changes"])

    cleared = tmp_path / "cleared.pdf"
    _save(_request(signed, {"a": ""}, preserve_input_precision=True), cleared)
    assert _read(cleared, "a") == ("", [""])
    assert _read(cleared, "b") == ("-20.001", ["(20.00)"])
    assert _read(cleared, "total") == ("-20.001", ["-$20.00"])


@pytest.mark.parametrize(("style", "signed_zero"), [("minus", "-$0.00"), ("parens", "($0.00)")])
def test_typed_negative_zero_matches_acrobat_paint_and_keeps_legacy_format(tmp_path, style, signed_zero):
    fmt = {"kind": "currency", "decimals": 2, "negative_style": style}
    form = _author(tmp_path, [
        {"name": "a", "default_value": "1.00", "format": fmt},
        {"name": "b", "default_value": "2.00", "format": fmt},
        _locked("total", {"op": "sum", "fields": ["a", "b"]}),
    ])
    command = _request(form, {"a": "-0.004", "b": "-0.004"})
    legacy = tmp_path / "legacy.pdf"
    _save(command, legacy)
    assert _read(legacy, "a") == ("0", ["$0.00"])
    assert _read(legacy, "total") == ("0", ["$0.00"])

    precise = tmp_path / "precise.pdf"
    result = _save({**command, "preserve_input_precision": True}, precise)
    assert [row["after"] for row in result["changes"]] == [signed_zero, signed_zero]
    assert all("display_before" not in row for row in result["changes"])
    assert _read(precise, "a") == _read(precise, "b") == ("-0.004", [signed_zero])
    assert _read(precise, "total") == ("-0.008", ["-$0.01"])
    assert _display(form_calc_preview(_request(precise, {})), "total") == "-$0.01"

    revised = tmp_path / "revised.pdf"
    command = _request(precise, {"a": "-0.003"}, include_images=True, preserve_input_precision=True)
    draft = form_batch_preview(command)
    result = _save(command, revised, draft)
    listed = next(field for field in form_fields({"path": str(precise), "page_index": 0})["fields"]
                  if field["label"] == "a")
    for response in (draft, result):
        row = response["changes"][0]
        assert row["before"] == listed["value"] == "$0.00"
        assert row["display_before"] == listed["display_value"] == row["after"] == signed_zero
        assert response["before_png"] == response["after_png"]
    assert _read(revised, "a") == ("-0.003", [signed_zero])
    assert _read(revised, "b") == ("-0.004", [signed_zero])
    assert _read(revised, "total") == ("-0.007", ["-$0.01"])

    zeroed = tmp_path / "zeroed.pdf"
    command = _request(revised, {"a": "0"}, include_images=True, preserve_input_precision=True)
    result = _save(command, zeroed)
    assert result["changes"][0]["before"] == result["changes"][0]["after"] == "$0.00"
    assert result["changes"][0]["display_before"] == signed_zero
    assert result["before_png"] != result["after_png"]
    assert _read(zeroed, "a") == ("0", ["$0.00"])
    assert _read(zeroed, "b") == ("-0.004", [signed_zero])
    assert _read(zeroed, "total") == ("-0.004", ["-$0.00"])
    listed = {f["label"]: f for f in form_fields({"path": str(zeroed), "page_index": 0})["fields"]}
    assert "display_value" not in listed["a"] and "display_value" not in listed["total"]
    assert listed["b"]["display_value"] == signed_zero


@pytest.mark.parametrize("bad_flag", ["true", 1, None])
@pytest.mark.parametrize("call", [form_calc_preview, form_batch_preview, form_batch_apply])
def test_only_boolean_flags_are_accepted(call, bad_flag):
    with pytest.raises(FormCopyRefusal, match="FORM_INVALID_VALUE: .*must be true or false"):
        call({"preserve_input_precision": bad_flag})


@pytest.mark.parametrize("mismatch", ["order", "foreign-order-entry", "calculation", "format", "keystroke"])
def test_overprecise_input_needs_matching_saved_actions_and_order(tmp_path, mismatch):
    altered = tmp_path / "unsupported.pdf"
    with pikepdf.open(CAP) as pdf:
        acro = pdf.Root.AcroForm
        fields = {str(f.T): f for f in acro.Fields}
        if mismatch == "order":
            acro[Name("/CO")] = pikepdf.Array([fields["ded_total"], fields["allowed_ded"]])
        elif mismatch == "foreign-order-entry":
            widget = fields["tax_rate"]
            leaf = pdf.make_indirect(pikepdf.Dictionary(Kids=pikepdf.Array([widget])))
            for key in ("/T", "/FT", "/Ff", "/V", "/DV", "/AA"):
                if key in widget:
                    leaf[key] = widget[key]
                    del widget[key]
            group = pdf.make_indirect(pikepdf.Dictionary(T=String("group"), Kids=pikepdf.Array([leaf])))
            group[Name("/AA")] = pikepdf.Dictionary(C=fields["ded_total"].AA.C)
            leaf[Name("/Parent")] = group
            widget[Name("/Parent")] = leaf
            for index, field in enumerate(acro.Fields):
                if field.objgen == widget.objgen:
                    acro.Fields[index] = group
                    break
            acro.CO.append(group)
        elif mismatch == "calculation":
            fields["ded_total"].AA.C[Name("/JS")] = String(
                'AFSimple_Calculate("SUM", new Array("allowed_ded", "base_amt"));')
        elif mismatch == "format":
            fields["base_amt"].AA.F[Name("/JS")] = String('AFNumber_Format(3, 0, 0, 0, "$", true);')
        else:
            del fields["base_amt"].AA[Name("/K")]
        pdf.save(altered)
    command = _request(altered, {"base_amt": "200.554"}, preserve_input_precision=True)
    output = tmp_path / "refused.pdf"
    before = altered.read_bytes()
    assert _display(form_batch_preview({**command, "preserve_input_precision": False}),
                    "ded_total") == "$15,200.55"
    for call in (form_calc_preview, form_batch_preview, form_batch_apply):
        with pytest.raises(FormCopyRefusal, match="FORM_UNSUPPORTED_FIELD: .*more decimal places"):
            call({**command, "output_path": str(output)})
    assert altered.read_bytes() == before
    assert not output.exists()


def test_number_in_ledgerpdf_only_difference_can_still_be_edited_at_display_precision(tmp_path):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "1.00"},
        {"name": "b", "default_value": "2.00"},
        _locked("gap", {"op": "difference", "minuend": "a", "subtrahends": ["b"]}),
    ])
    with pytest.raises(FormCopyRefusal, match="more decimal places"):
        form_calc_preview(_request(form, {"a": "10.005"}, preserve_input_precision=True))

    destination = tmp_path / "allowed.pdf"
    _save(_request(form, {"a": "10.00"}, preserve_input_precision=True), destination)
    assert _read(destination, "a") == ("10", ["$10.00"])
    assert _read(destination, "gap") == ("8", ["$8.00"])


def test_override_and_unrelated_percentage_keep_existing_storage_rules(tmp_path):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "1.00"},
        {"name": "b", "default_value": "2.00"},
        {"name": "rate", "default_value": "2.00%", "format": {"kind": "percent", "decimals": 2}},
        {"name": "total", "read_only": True, "allow_override": True,
         "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}},
    ])
    output = tmp_path / "overridden.pdf"
    command = _request(form, {"rate": "12.345%"}, preserve_input_precision=True,
                       overrides={"total": "10.004"})
    _save(command, output)
    assert _read(output, "rate") == ("0.1235", ["12.35%"])
    assert _read(output, "total") == ("10", ["$10.00"])
