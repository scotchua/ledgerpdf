"""FORM-AP-1: a calculated total that is negative but rounds to zero is painted the way Acrobat paints it.

Acrobat's number format keeps the negative style for a genuinely negative result that rounds to zero
("-$0.00", "($0.00)"). LedgerPDF used to paint "$0.00" for the same exact /V. These tests drive the real
batch preview and apply on synthetic forms, and read the saved appearance stream directly instead of
through form_fields. The "external save" rewrites /V and the printed text the way Acrobat leaves a
recalculated form; nothing here starts Acrobat or any other program.
"""

from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re

import pikepdf
from pikepdf import Name, String
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_calc import evaluate_form, format_decimal, signed_zero_text
from workpaper_engine.form_copy import (
    FormCopyRefusal,
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
)

CORPUS = Path(__file__).resolve().parents[2] / "docs" / "form-calculations" / "corpus" / "01_schedule_c_chained_sums.pdf"
CUR2 = {"kind": "currency", "decimals": 2, "rounding": "half_up", "thousands_sep": True, "negative_style": "minus"}
CUR2_PARENS = {**CUR2, "negative_style": "parens"}
NUM2 = {"kind": "number", "decimals": 2, "rounding": "half_up", "thousands_sep": True, "negative_style": "minus"}
_SHOWN_RUN = re.compile(rb"\(((?:\\.|[^\\()])*)\)\s*Tj")


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _listing(path: Path) -> dict:
    return {f["label"]: f for f in form_fields({"path": str(path), "page_index": 0})["fields"]}


def _values(path: Path) -> dict:
    return {label: field["value"] for label, field in _listing(path).items()}


def _stored(path: Path) -> dict:
    with pikepdf.open(path) as pdf:
        return {str(f.T): str(f.get("/V", "")) for f in pdf.Root.AcroForm.Fields}


def _drawn(path: Path) -> dict:
    with pikepdf.open(path) as pdf:
        return {str(f.T): f.AP.N.read_bytes() for f in pdf.Root.AcroForm.Fields}


def _painted(path: Path, name: str) -> str:
    """The text a box's saved appearance shows, read from its content stream and not through form_fields."""
    with pikepdf.open(path) as pdf:
        field = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == name)
        return "".join(bytes(inst.operands[0]).decode("latin-1")
                       for inst in pikepdf.parse_content_stream(field.AP.N) if str(inst.operator) == "Tj")


def _painted_raw(path: Path, name: str) -> str:
    """The same text, found by scanning the stream bytes for Tj runs (plain text only, no parentheses)."""
    return b"".join(_SHOWN_RUN.findall(_drawn(path)[name])).decode("latin-1")


def _external_save(src: Path, out: Path, saved: dict, drop_calc_action: tuple = ()) -> Path:
    """Store ``saved[name] = (stored /V text, text the box prints)`` the way Acrobat leaves a recalculated form."""
    with pikepdf.open(src) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            name = str(field.T)
            if name in saved:
                stored, shown = saved[name]
                normal = field.AP.N
                data = normal.read_bytes()
                run = _SHOWN_RUN.search(data)
                assert run is not None
                normal.write(data[:run.start(1)] + shown.encode("ascii") + data[run.end(1):])
                field[Name("/V")] = String(stored)
            if name in drop_calc_action:
                del field.AA[Name("/C")]
        pdf.save(out)
    return out


def _batch(src: Path, out: Path, values: dict) -> tuple[dict, dict]:
    ids = {label: field["id"] for label, field in _listing(src).items()}
    command = {"path": str(src), "source_sha256": _sha(src), "include_images": False,
               "changes": [{"page_index": 0, "field_id": ids[k], "value": v} for k, v in values.items()]}
    preview = form_batch_preview(command)
    applied = form_batch_apply({**command, "preview_id": preview["preview_id"], "output_path": str(out)})
    return preview, applied


def _author(folder: Path, fields: list[dict]) -> Path:
    src, out = folder / "blank.pdf", folder / "authored.pdf"
    canvas = Canvas(str(src), pagesize=(612, 792), invariant=1)
    canvas.drawString(72, 740, "Made-up form")
    canvas.save()
    rows = [{"kind": "text", "page_number": 1, "rect": [0.1, 0.1 + 0.1 * i, 0.28, 0.03], "format": CUR2, **f}
            for i, f in enumerate(fields)]
    command = {"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": rows}
    form_author_apply({**command, "preview_id": form_author_preview(command)["preview_id"], "output_path": str(out)})
    return out


def _locked(name: str, calculation: dict, fmt: dict = CUR2) -> dict:
    return {"name": name, "read_only": True, "allow_override": False, "format": fmt,
            "calculation": {"blank_mode": "zero", **calculation}}


# Acrobat-saved Schedule C copy: wages 1845.496 (shows $1,845.50) and interest 0. With supplies -345.50 and
# neg_adj -250.00 from the form, rent -1250 gives expenses of -1845.50 and a combined total of exactly -0.004.
ACROBAT_SAVED = {
    "wages": ("1845.496", "$1,845.50"), "interest": ("0", "$0.00"),
    "gross_income": ("1845.496", "$1,845.50"),
    "total_expenses": ("-1795.5", "($1,795.50)"), "combined_total": ("49.996", "$50.00"),
}


@pytest.mark.parametrize("rent,expenses,expenses_text,total_stored,total_text", [
    ("-1250", "-1845.5", "($1,845.50)", "-0.004", "-$0.00"),
    ("-1250.01", "-1845.51", "($1,845.51)", "-0.014", "-$0.01"),
])
def test_batch_total_that_rounds_to_negative_zero_is_painted_signed(
        tmp_path, rent, expenses, expenses_text, total_stored, total_text):
    corpus_before = CORPUS.read_bytes()
    external = _external_save(CORPUS, tmp_path / "external.pdf", ACROBAT_SAVED)
    source_bytes = external.read_bytes()
    stored_before, drawn_before = _stored(external), _drawn(external)

    out = tmp_path / "filled.pdf"
    preview, applied = _batch(external, out, {"rent": rent})

    # The preview and the apply report the text the saved box paints.
    for result in (preview, applied):
        rows = {row["name"]: row for row in result["recalculated"]}
        assert rows["combined_total"]["after"] == total_text
        assert rows["combined_total"]["before"] == "$50.00"
        assert rows["total_expenses"]["after"] == expenses_text

    # The saved appearance, read two independent ways, and the exact stored number.
    assert _painted(out, "combined_total") == total_text
    assert _painted_raw(out, "combined_total") == total_text
    assert _painted(out, "total_expenses") == expenses_text
    stored = _stored(out)
    assert stored["combined_total"] == total_stored
    assert stored["total_expenses"] == expenses
    assert stored["rent"] == rent

    # Reopening reports the same text, and a quiet recalculation has nothing to change.
    assert _values(out)["combined_total"] == total_text
    quiet = {row["name"]: row for row in form_calc_preview({"path": str(out), "source_sha256": _sha(out)})["recalculated"]}
    assert all(not row["changed"] for row in quiet.values())
    assert quiet["combined_total"]["before"] == quiet["combined_total"]["after"] == total_text

    # Untouched boxes keep their saved number and drawing; the original and the corpus are untouched.
    drawn_after = _drawn(out)
    for name in ("wages", "interest", "gross_income", "supplies", "neg_adj", "opt_credit"):
        assert stored[name] == stored_before[name], name
        assert drawn_after[name] == drawn_before[name], name
    assert external.read_bytes() == source_bytes
    assert applied["output_sha256"] == _sha(out) != _sha(external)
    assert CORPUS.read_bytes() == corpus_before


def test_signed_total_saved_by_acrobat_reads_back_and_chains(tmp_path):
    saved = {**ACROBAT_SAVED, "rent": ("-1250", "-$1,250.00"), "total_expenses": ("-1845.5", "($1,845.50)"),
             "combined_total": ("-0.004", "-$0.00")}
    external = _external_save(CORPUS, tmp_path / "external.pdf", saved)
    assert _painted(external, "combined_total") == "-$0.00"
    values = _values(external)
    assert values["combined_total"] == "-$0.00"  # the calculated total reports what its box prints
    assert values["wages"] == "$1,845.50"

    quiet = {row["name"]: row for row in form_calc_preview({"path": str(external), "source_sha256": _sha(external)})["recalculated"]}
    assert all(not row["changed"] for row in quiet.values())
    assert quiet["combined_total"]["before"] == quiet["combined_total"]["after"] == "-$0.00"

    # A later edit chains from the exact saved total, and the signed text is replaced like any other.
    out = tmp_path / "next.pdf"
    preview, _ = _batch(external, out, {"opt_credit": "100.00"})
    assert {row["name"]: row for row in preview["recalculated"]}["combined_total"]["before"] == "-$0.00"
    assert _stored(out)["combined_total"] == "99.996"
    assert _painted(out, "combined_total") == "$100.00" == _values(out)["combined_total"]

    # An edit that keeps the total at negative zero leaves its signed appearance exactly as saved.
    drawn_before = _drawn(external)
    keep = tmp_path / "keep.pdf"
    _batch(external, keep, {"opt_credit": "0.00"})
    assert _painted(keep, "combined_total") == "-$0.00"
    assert _drawn(keep)["combined_total"] == drawn_before["combined_total"]


def test_total_saved_unsigned_by_an_earlier_version_is_repaired_on_recalculation(tmp_path):
    saved = {**ACROBAT_SAVED, "rent": ("-1250", "-$1,250.00"), "total_expenses": ("-1845.5", "($1,845.50)"),
             "combined_total": ("-0.004", "$0.00")}
    external = _external_save(CORPUS, tmp_path / "external.pdf", saved)
    assert _values(external)["combined_total"] == "$0.00"  # painted unsigned: reported as painted
    row = {r["name"]: r for r in form_calc_preview({"path": str(external), "source_sha256": _sha(external)})["recalculated"]}
    assert row["combined_total"]["before"] == "$0.00" and row["combined_total"]["after"] == "-$0.00"
    assert row["combined_total"]["changed"]

    # Save a recalculated copy, then read the repaired box back from the file.
    out = tmp_path / "repaired.pdf"
    _, applied = _batch(external, out, {"opt_credit": "0.00"})
    saved_row = {r["name"]: r for r in applied["recalculated"]}["combined_total"]
    assert (saved_row["before"], saved_row["after"]) == ("$0.00", "-$0.00")
    assert _stored(out)["combined_total"] == "-0.004"
    assert _painted(out, "combined_total") == _painted_raw(out, "combined_total") == "-$0.00"
    assert _values(out)["combined_total"] == "-$0.00"
    quiet = form_calc_preview({"path": str(out), "source_sha256": _sha(out)})["recalculated"]
    assert all(not r["changed"] for r in quiet)
    assert _stored(external)["combined_total"] == "-0.004" and _painted(external, "combined_total") == "$0.00"


def test_total_without_its_calculation_script_keeps_the_rounding_contract(tmp_path):
    saved = {key: value for key, value in ACROBAT_SAVED.items() if key != "total_expenses"}
    external = _external_save(CORPUS, tmp_path / "bare.pdf", saved, drop_calc_action=("gross_income",))
    out = tmp_path / "filled.pdf"
    _batch(external, out, {"rent": "-1250"})
    # Nothing vouches for the saved precision, so wages count as $1,845.50 and the total is a true zero.
    assert _painted(out, "combined_total") == "$0.00" == _values(out)["combined_total"]
    assert _stored(out)["combined_total"] == "0"  # raw text: Decimal would also accept "-0"


def _three(folder: Path, style: str) -> Path:
    fmt = CUR2_PARENS if style == "parens" else CUR2
    return _author(folder, [
        {"name": "a", "default_value": "10.00"},
        {"name": "b", "default_value": "20.00"},
        _locked("tot", {"op": "sum", "fields": ["a", "b"]}, fmt),
    ])


def _neg(style: str, zero: str) -> str:
    return f"({zero})" if style == "parens" else f"-{zero}"


# Saved b, the exact total after a is typed as 5.00, and the text it is painted with (minus, parentheses).
AROUND_ZERO = [
    ("-5.004", "-$5.00", "-0.004", ("-$0.00", "($0.00)")),
    ("-5.014", "-$5.01", "-0.014", ("-$0.01", "($0.01)")),
    ("-5", "-$5.00", "0", ("$0.00", "$0.00")),            # exact zero stays unsigned
    ("-4.996", "-$5.00", "0.004", ("$0.00", "$0.00")),    # a tiny positive is never signed
]


@pytest.mark.parametrize("style", ["minus", "parens"])
@pytest.mark.parametrize("b_stored,b_shown,total_stored,total_text", AROUND_ZERO)
def test_controls_around_zero_in_both_negative_styles(tmp_path, style, b_stored, b_shown, total_stored, total_text):
    form = _three(tmp_path, style)
    with pikepdf.open(form) as pdf:
        assert all("/C" in f.AA for f in pdf.Root.AcroForm.Fields if str(f.T) == "tot")
    external = _external_save(form, tmp_path / "external.pdf", {
        "a": ("10.004", "$10.00"), "b": (b_stored, b_shown), "tot": ("5", "$5.00"),
    })
    out = tmp_path / "typed.pdf"
    preview, _ = _batch(external, out, {"a": "5.00"})
    expected = total_text[1 if style == "parens" else 0]
    assert {row["name"]: row for row in preview["recalculated"]}["tot"]["after"] == expected
    assert _painted(out, "tot") == expected == _values(out)["tot"]
    assert _stored(out)["tot"] == total_stored
    assert _stored(out)["b"] == b_stored  # the untouched input keeps its saved number
    again = {row["name"]: row for row in form_calc_preview({"path": str(out), "source_sha256": _sha(out)})["recalculated"]}
    assert again["tot"]["before"] == again["tot"]["after"] == expected and not again["tot"]["changed"]


def test_typed_and_saved_inputs_keep_their_unsigned_text(tmp_path):
    form = _three(tmp_path, "minus")
    external = _external_save(form, tmp_path / "external.pdf", {
        "a": ("-0.004", "-$0.00"), "b": ("0", "$0.00"), "tot": ("-0.004", "-$0.00"),
    })
    values = _values(external)
    assert values["a"] == "$0.00"             # an uncalculated input reports what it always did
    assert values["tot"] == "-$0.00"          # a calculated total reports what it paints
    listed = _listing(external)
    assert listed["a"]["display_value"] == "-$0.00"
    assert all("display_value" not in listed[name] for name in ("b", "tot"))
    out = tmp_path / "legacy-edit.pdf"
    preview, applied = _batch(external, out, {"a": "1"})
    for reply in (preview, applied):
        assert reply["changes"][0]["before"] == listed["a"]["value"]
        assert reply["changes"][0]["display_before"] == listed["a"]["display_value"]
        assert reply["changes"][0]["after"] == "$1.00"
    unsigned_external = _external_save(form, tmp_path / "unsigned-legacy.pdf", {
        "a": ("-0.004", "$0.00"), "tot": ("-0.004", "$0.00"),
    })
    assert "display_value" not in _listing(unsigned_external)["a"]
    external = _external_save(form, tmp_path / "second.pdf", {
        "a": ("10.004", "$10.00"), "b": ("0", "$0.00"), "tot": ("10.004", "$10.00"),
    })
    out = tmp_path / "typed.pdf"
    preview, applied = _batch(external, out, {"a": "-0.004"})    # typed text is rounded to its box
    assert all("display_before" not in reply["changes"][0] for reply in (preview, applied))
    assert _painted(out, "a") == "$0.00" == _values(out)["a"]
    assert "display_value" not in _listing(out)["a"]
    assert _stored(out)["a"] == "0"
    assert _painted(out, "tot") == "$0.00" and _stored(out)["tot"] == "0"


@pytest.mark.parametrize("style", ["minus", "parens"])
@pytest.mark.parametrize("exact", [False, True], ids=["default", "opt-in"])
@pytest.mark.parametrize("chained", [False, True], ids=["alone", "in-chain"])
def test_typing_zero_over_a_printed_signed_zero_is_a_real_edit(tmp_path, style, exact, chained):
    fmt = CUR2_PARENS if style == "parens" else CUR2
    form = _author(tmp_path, [{"name": "a", "default_value": "1.00", "format": fmt}] + (
        [{"name": "b", "default_value": "2.00"}, _locked("tot", {"op": "sum", "fields": ["a", "b"]})] if chained else []))
    signed = _neg(style, "$0.00")
    external = _external_save(form, tmp_path / "external.pdf", {"a": ("-0.004", signed)})
    source_bytes = external.read_bytes()
    listed = _listing(external)["a"]
    assert (listed["value"], listed["display_value"]) == ("$0.00", signed)

    command = {"path": str(external), "source_sha256": _sha(external), "include_images": False,
               "preserve_input_precision": exact, "changes": [{"page_index": 0, "field_id": listed["id"], "value": "0.00"}]}
    form_calc_preview(command)
    preview = form_batch_preview(command)
    out = tmp_path / "zero.pdf"
    applied = form_batch_apply({**command, "preview_id": preview["preview_id"], "output_path": str(out)})
    for reply in (preview, applied):
        row = reply["changes"][0]
        assert (row["before"], row["display_before"], row["after"]) == ("$0.00", signed, "$0.00")
    assert _stored(out)["a"] == "0" and _painted(out, "a") == "$0.00"
    assert "display_value" not in _listing(out)["a"]
    if chained:
        assert _stored(out)["tot"] == "2" and _painted(out, "tot") == "$2.00"
    assert external.read_bytes() == source_bytes

    # Zero over a true zero is still no change, and so is the same small negative.
    again = {**command, "path": str(out), "source_sha256": _sha(out),
             "changes": [{"page_index": 0, "field_id": _listing(out)["a"]["id"], "value": "0.00"}]}
    same = {**command, "changes": [{**command["changes"][0], "value": "-0.004"}]}
    for unchanged in (again, same):
        with pytest.raises(FormCopyRefusal, match="already has that value"):
            form_batch_preview(unchanged)


def _chain_fields(fmt: dict, a: str, b: str, **extra) -> list[dict]:
    return [
        {"name": "a", "kind": "text", "value": a, "format": CUR2, "allow_extra_frac": True, "trust_raw": True},
        {"name": "b", "kind": "text", "value": b, "format": CUR2, "allow_extra_frac": True, "trust_raw": True},
        {"name": "tot", "kind": "text", "value": "", "format": fmt, "allow_override": False, "trust_raw": True,
         "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}, **extra},
    ]


def test_evaluate_form_signs_only_a_trusted_negative_total_that_rounds_to_zero():
    for fmt, shown in ((CUR2, "-$0.00"), (CUR2_PARENS, "($0.00)"), (NUM2, "-0.00")):
        result = evaluate_form(_chain_fields(fmt, "10.000", "-10.004"))
        row = result["calculated"][0]
        assert result["values"]["tot"] == row["formatted_value"] == row["calculated_value"] == row["after"] == shown
        assert row["exact_value"] == "-0.004" and row["changed"]
    # Exact zero and a tiny positive result stay unsigned.
    for a, b, exact in (("10.000", "-10.000", "0"), ("10.000", "-9.996", "0.004")):
        row = evaluate_form(_chain_fields(CUR2, a, b))["calculated"][0]
        assert row["formatted_value"] == "$0.00" and row["exact_value"] == exact
    # Without trust the inputs are rounded first, so the total is a true zero.
    plain = [{key: value for key, value in f.items() if key != "trust_raw"} for f in _chain_fields(CUR2, "10.000", "-10.004")]
    row = evaluate_form(plain)["calculated"][0]
    assert row["formatted_value"] == "$0.00" and "exact_value" not in row
    # A nonzero rounded result already carries its own sign.
    assert evaluate_form(_chain_fields(CUR2, "10.000", "-10.014"))["values"]["tot"] == "-$0.01"


def test_override_is_shown_as_typed_not_as_a_signed_zero():
    fields = _chain_fields(CUR2, "10.000", "-10.004")
    fields[2] = {**fields[2], "allow_override": True}
    result = evaluate_form(fields, overrides={"tot": "-0.004"})
    row = result["calculated"][0]
    assert row["overridden"] and row["formatted_value"] == "$0.00" and "exact_value" not in row
    assert evaluate_form(fields)["values"]["tot"] == "-$0.00"
    assert evaluate_form(fields, overrides={"tot": "-0.014"})["values"]["tot"] == "-$0.01"


def test_the_general_formatter_and_helper_leave_zero_unsigned():
    for fmt in (CUR2, CUR2_PARENS, {**CUR2, "negative_style": "trailing_minus"}):
        assert format_decimal(Decimal("-0.004"), fmt) == format_decimal(Decimal("0"), fmt) == "$0.00"
    assert format_decimal(Decimal("-0.004"), NUM2) == format_decimal(Decimal("0"), NUM2) == "0.00"
    assert format_decimal(Decimal("-0.014"), CUR2) == "-$0.01"
    assert format_decimal(Decimal("-0.014"), CUR2_PARENS) == "($0.01)"
    assert format_decimal(Decimal("-0"), CUR2) == "$0.00"
    zero = Decimal("0.00")
    assert signed_zero_text(Decimal("-0.004"), zero, CUR2) == "-$0.00"
    assert signed_zero_text(Decimal("-0.004"), zero, CUR2_PARENS) == "($0.00)"
    assert signed_zero_text(Decimal("-0.004"), zero, NUM2) == "-0.00"
    assert signed_zero_text(Decimal("0"), zero, CUR2) is None
    assert signed_zero_text(Decimal("-0"), zero, CUR2) is None
    assert signed_zero_text(Decimal("0.004"), zero, CUR2) is None
    assert signed_zero_text(Decimal("-0.014"), Decimal("-0.01"), CUR2) is None
    assert signed_zero_text(Decimal("-0.004"), zero, {**CUR2, "negative_style": "trailing_minus"}) is None
    assert signed_zero_text(Decimal("-0.00004"), zero, {"kind": "percent", "decimals": 2}) is None
    assert signed_zero_text(None, zero, CUR2) is None and signed_zero_text(Decimal("-1"), None, CUR2) is None


@pytest.mark.parametrize("style,raw", [("trailing_minus", "-0.004"), ("minus", "-0")])
def test_do_not_expose_an_unverified_extra_precision_sign(tmp_path, style, raw):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "10.00", "format": {**CUR2, "negative_style": style}},
    ])
    external = _external_save(form, tmp_path / "external.pdf", {"a": (raw, "-$0.00")})
    field = _listing(external)["a"]
    assert field["value"] == "$0.00"
    assert "display_value" not in field
