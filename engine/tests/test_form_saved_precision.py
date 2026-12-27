"""FORM-RAW-1: a total saved by Acrobat from unrounded boxes must not lose a cent here.

Acrobat adds what each box stores, not what it shows. The forms below are synthetic. The "external save"
is made by rewriting /V and the printed text of a checked-in or freshly authored form the way Acrobat
saves them; nothing here starts Acrobat.
"""

from decimal import Decimal, localcontext
from hashlib import sha256
import json
from pathlib import Path
import re

import pikepdf
from pikepdf import Name, String
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_calc import acrobat_raw_chain_fields, evaluate_form, parse_numeric
from workpaper_engine.form_copy import (
    FormCopyRefusal,
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
    form_fill_apply,
    form_fill_preview,
)

CORPUS = Path(__file__).resolve().parents[2] / "docs" / "form-calculations" / "corpus" / "01_schedule_c_chained_sums.pdf"
CUR2 = {"kind": "currency", "decimals": 2, "rounding": "half_up", "thousands_sep": True, "negative_style": "minus"}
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


def _locked(name: str, calculation: dict) -> dict:
    return {"name": name, "read_only": True, "allow_override": False, "calculation": {"blank_mode": "zero", **calculation}}


# Signed variants of the brief: wages 51000.004 and interest 1300.754 saved unrounded by Acrobat.
SCHEDULE_C = {
    "positive": {
        "saved": {"wages": ("51000.004", "$51,000.00"), "interest": ("1300.754", "$1,300.75"),
                  "gross_income": ("52300.758", "$52,300.76"), "combined_total": ("50505.258", "$50,505.26")},
        "after": {"wages": "$51,000.00", "interest": "$1,300.75", "gross_income": "$52,300.76",
                  "rent": "-$1,300.00", "total_expenses": "($1,895.50)", "combined_total": "$50,405.26"},
    },
    "negative": {
        "saved": {"wages": ("-51000.004", "-$51,000.00"), "interest": ("-1300.754", "-$1,300.75"),
                  "gross_income": ("-52300.758", "-$52,300.76"), "combined_total": ("-54096.258", "-$54,096.26")},
        "after": {"wages": "-$51,000.00", "interest": "-$1,300.75", "gross_income": "-$52,300.76",
                  "rent": "-$1,300.00", "total_expenses": "($1,895.50)", "combined_total": "-$54,196.26"},
    },
}


@pytest.fixture(params=sorted(SCHEDULE_C))
def schedule_c(request, tmp_path):
    case = SCHEDULE_C[request.param]
    corpus_before = CORPUS.read_bytes()
    external = _external_save(CORPUS, tmp_path / "external.pdf", case["saved"])
    yield external, case
    assert CORPUS.read_bytes() == corpus_before  # the checked-in fixture is only ever copied


def test_changing_one_input_keeps_the_saved_cents_of_the_others(schedule_c, tmp_path):
    external, case = schedule_c
    source_bytes = external.read_bytes()
    stored_before, drawn_before = _stored(external), _drawn(external)
    assert _values(external)["gross_income"] == case["after"]["gross_income"]

    out = tmp_path / "filled.pdf"
    preview, applied = _batch(external, out, {"rent": "-1300.00"})

    by_name = {row["name"]: row for row in preview["recalculated"]}
    assert by_name["gross_income"]["after"] == case["after"]["gross_income"]
    assert by_name["gross_income"]["before"] == by_name["gross_income"]["after"]
    assert by_name["combined_total"]["after"] == case["after"]["combined_total"]
    assert by_name["total_expenses"]["after"] == case["after"]["total_expenses"]
    assert {row["name"] for row in applied["recalculated"]} == set(by_name)

    # Read back from the saved copy.
    assert {k: v for k, v in _values(out).items() if k in case["after"]} == case["after"]
    stored_after, drawn_after = _stored(out), _drawn(out)
    for name in ("wages", "interest", "gross_income", "supplies", "neg_adj", "opt_credit"):
        assert stored_after[name] == stored_before[name], name
        assert drawn_after[name] == drawn_before[name], name
    for name in ("rent", "total_expenses", "combined_total"):
        assert drawn_after[name] != drawn_before[name], name
    assert stored_after["rent"] == "-1300"
    # The original is untouched and the copy is independent.
    assert external.read_bytes() == source_bytes
    assert applied["output_path"] == str(out) and applied["output_sha256"] == _sha(out) != _sha(external)


def test_single_field_fill_and_a_zero_edit_preview_keep_the_saved_cents(schedule_c, tmp_path):
    external, case = schedule_c
    quiet = form_calc_preview({"path": str(external), "source_sha256": _sha(external)})
    assert quiet["recalculated"] and all(not row["changed"] for row in quiet["recalculated"])
    assert {row["name"]: row["after"] for row in quiet["recalculated"]}["gross_income"] == case["after"]["gross_income"]

    rent_id = _listing(external)["rent"]["id"]
    command = {"path": str(external), "source_sha256": _sha(external), "page_index": 0, "field_id": rent_id,
               "value": "-1300.00", "include_images": False}
    preview = form_fill_preview(command)
    applied = form_fill_apply({**command, "preview_id": preview["preview_id"], "output_path": str(tmp_path / "one.pdf")})
    assert {row["name"]: row["after"] for row in applied["recalculated"]}["combined_total"] == case["after"]["combined_total"]
    assert _values(tmp_path / "one.pdf")["gross_income"] == case["after"]["gross_income"]


# Each case: what Acrobat saved, then the exact /V and the text the three edited boxes must hold after
# rent is set to -1300. "second" is the combined total after typing 100.00 into opt_credit on the reopened copy.
_POS = SCHEDULE_C["positive"]["saved"]
_NEG = SCHEDULE_C["negative"]["saved"]
PUBLISHED = {
    "positive": {
        "saved": _POS,
        "stored": {"rent": "-1300", "total_expenses": "-1895.5", "combined_total": "50405.258"},
        "shown": {"total_expenses": "($1,895.50)", "combined_total": "$50,405.26"},
        "second": ("50505.258", "$50,505.26"),
    },
    "positive_supplies_offset": {
        "saved": {**_POS, "supplies": ("-345.504", "-$345.50"), "total_expenses": ("-1795.504", "($1,795.50)"),
                  "combined_total": ("50505.254", "$50,505.25")},
        "stored": {"rent": "-1300", "total_expenses": "-1895.504", "combined_total": "50405.254"},
        "shown": {"total_expenses": "($1,895.50)", "combined_total": "$50,405.25"},
        "second": ("50505.254", "$50,505.25"),
    },
    "negative": {
        "saved": _NEG,
        "stored": {"rent": "-1300", "total_expenses": "-1895.5", "combined_total": "-54196.258"},
        "shown": {"total_expenses": "($1,895.50)", "combined_total": "-$54,196.26"},
        "second": ("-54096.258", "-$54,096.26"),
    },
    # Opposite signs: negative income against a positive supplies figure that hides 0.004.
    "negative_supplies_offset": {
        "saved": {**_NEG, "supplies": ("345.496", "$345.50"), "total_expenses": ("-1104.504", "($1,104.50)"),
                  "combined_total": ("-53405.262", "-$53,405.26")},
        "stored": {"rent": "-1300", "total_expenses": "-1204.504", "combined_total": "-53505.262"},
        "shown": {"total_expenses": "($1,204.50)", "combined_total": "-$53,505.26"},
        "second": ("-53405.262", "-$53,405.26"),
    },
}


@pytest.mark.parametrize("case_name", sorted(PUBLISHED))
def test_published_totals_keep_the_exact_number_acrobat_would_store(case_name, tmp_path):
    case = PUBLISHED[case_name]
    corpus_before = CORPUS.read_bytes()
    external = _external_save(CORPUS, tmp_path / "external.pdf", case["saved"])
    source_bytes = external.read_bytes()
    stored_before, drawn_before = _stored(external), _drawn(external)

    # The fixture starts from totals its own inputs add up to, as an Acrobat save would.
    start = {name: parse_numeric(text, allow_extra_frac=True) or Decimal(0) for name, text in stored_before.items()
             if name in ("wages", "interest", "gross_income", "rent", "supplies", "neg_adj",
                         "total_expenses", "opt_credit", "combined_total")}
    assert start["gross_income"] == start["wages"] + start["interest"]
    assert start["total_expenses"] == start["rent"] + start["supplies"] + start["neg_adj"]
    assert start["combined_total"] == start["gross_income"] + start["total_expenses"] + start["opt_credit"]
    assert all(not row["changed"] for row in
               form_calc_preview({"path": str(external), "source_sha256": _sha(external)})["recalculated"])

    out = tmp_path / "filled.pdf"
    _batch(external, out, {"rent": "-1300.00"})

    # Read back from the saved copy: the stored number, and the rounded text the box prints.
    stored, values = _stored(out), _values(out)
    for name, text in case["stored"].items():
        assert stored[name] == text, name
    for name, text in case["shown"].items():
        assert values[name] == text, name
    for name in ("wages", "interest", "gross_income", "supplies", "neg_adj", "opt_credit"):
        assert stored[name] == stored_before[name] and _drawn(out)[name] == drawn_before[name], name
    assert external.read_bytes() == source_bytes and CORPUS.read_bytes() == corpus_before

    # Second edit on the reopened copy chains from the exact numbers just saved.
    again = tmp_path / "again.pdf"
    _batch(out, again, {"opt_credit": "100.00"})
    second_stored, second_shown = case["second"]
    assert _stored(again)["combined_total"] == second_stored
    assert _values(again)["combined_total"] == second_shown
    assert _stored(again)["total_expenses"] == case["stored"]["total_expenses"]
    assert _drawn(again)["total_expenses"] == _drawn(out)["total_expenses"]
    assert _stored(again)["opt_credit"] == "100"
    for name in ("wages", "interest", "gross_income", "supplies", "neg_adj"):
        assert _stored(again)[name] == stored_before[name], name


def _chain(folder: Path) -> Path:
    return _author(folder, [
        {"name": "a", "default_value": "10.00"},
        {"name": "b", "default_value": "20.00"},
        {"name": "c", "default_value": "1.00"},
        _locked("tot", {"op": "sum", "fields": ["a", "b"]}),
        _locked("nxt", {"op": "sum", "fields": ["tot", "c"]}),
    ])


@pytest.mark.parametrize("sign", [1, -1], ids=["positive", "negative"])
def test_exact_total_changes_when_its_visible_text_does_not(tmp_path, sign):
    form = _chain(tmp_path)
    with pikepdf.open(form) as pdf:
        assert all("/C" in f.AA for f in pdf.Root.AcroForm.Fields if str(f.T) in ("tot", "nxt"))
    minus = "-" if sign < 0 else ""
    external = _external_save(form, tmp_path / "external.pdf", {
        "a": (f"{minus}10.004", f"{minus}$10.00"), "b": (f"{minus}20.001", f"{minus}$20.00"),
        "c": (f"{minus}1.003", f"{minus}$1.00"),
        "tot": (f"{minus}30.005", f"{minus}$30.01"), "nxt": (f"{minus}31.008", f"{minus}$31.01"),
    })
    stored_before, drawn_before = _stored(external), _drawn(external)

    out = tmp_path / "typed.pdf"
    preview, _ = _batch(external, out, {"a": f"{minus}10.01"})
    rows = {row["name"]: row for row in preview["recalculated"]}
    assert rows["tot"]["before"] == rows["tot"]["after"] == f"{minus}$30.01"
    assert rows["nxt"]["before"] == rows["nxt"]["after"] == f"{minus}$31.01"

    # Same text on the page, new exact numbers behind it; no appearance of an untouched box moves.
    stored, drawn = _stored(out), _drawn(out)
    assert stored["tot"] == f"{minus}30.011" and stored["nxt"] == f"{minus}31.014"
    assert stored["a"] == f"{minus}10.01"
    assert _values(out)["tot"] == f"{minus}$30.01" and _values(out)["nxt"] == f"{minus}$31.01"
    for name in ("tot", "nxt", "b", "c"):
        assert drawn[name] == drawn_before[name], name
    for name in ("b", "c"):
        assert stored[name] == stored_before[name], name

    # A second edit after reopening chains from the exact total, not from its rounded text.
    again = tmp_path / "again.pdf"
    _batch(out, again, {"c": f"{minus}1.50"})
    assert _stored(again)["nxt"] == f"{minus}31.511" and _values(again)["nxt"] == f"{minus}$31.51"
    assert _stored(again)["tot"] == f"{minus}30.011" and _drawn(again)["tot"] == drawn_before["tot"]


def test_saved_copy_is_checked_for_the_exact_number_not_only_the_visible_text(tmp_path, monkeypatch):
    from workpaper_engine import form_copy

    form = _chain(tmp_path)
    external = _external_save(form, tmp_path / "external.pdf", {
        "a": ("10.004", "$10.00"), "b": ("20.001", "$20.00"), "c": ("1.003", "$1.00"),
        "tot": ("30.005", "$30.01"), "nxt": ("31.008", "$31.01"),
    })
    real = form_copy._apply_to_pdf

    def rounding_only(pdf, item, wanted, exact=None):  # a writer that publishes the shown text, not the exact number
        return real(pdf, item, wanted, None)

    monkeypatch.setattr(form_copy, "_apply_to_pdf", rounding_only)
    with pytest.raises(FormCopyRefusal, match="disagrees with its calculated result"):
        _batch(external, tmp_path / "bad.pdf", {"a": "11.00"})
    assert not (tmp_path / "bad.pdf").exists()


def test_a_total_saved_in_acrobat_without_its_script_keeps_the_rounding_contract(tmp_path):
    saved = SCHEDULE_C["positive"]["saved"]
    external = _external_save(CORPUS, tmp_path / "bare.pdf", saved, drop_calc_action=("gross_income",))
    preview = form_calc_preview({"path": str(external), "source_sha256": _sha(external)})
    rows = {row["name"]: row for row in preview["recalculated"]}
    # Nothing vouches for the saved precision of this chain, so inputs are rounded to what they show.
    assert rows["gross_income"]["after"] == "$52,300.75" and rows["gross_income"]["changed"]


@pytest.mark.parametrize("sign", [1, -1], ids=["positive", "negative"])
def test_rounding_boundary_edit_contract_and_unrelated_fields(tmp_path, sign):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "10.00"},
        {"name": "b", "default_value": "20.00"},
        {"name": "memo", "default_value": "5.00"},
        {"name": "other", "default_value": "7.00"},
        _locked("tot", {"op": "sum", "fields": ["a", "b"]}),
    ])
    with pikepdf.open(form) as pdf:  # the authored chain is one Acrobat recalculates
        assert all("/C" in f.AA for f in pdf.Root.AcroForm.Fields if str(f.T) == "tot")
    minus = "-" if sign < 0 else ""
    external = _external_save(form, tmp_path / "external.pdf", {
        "a": (f"{minus}10.004", f"{minus}$10.00"), "b": (f"{minus}20.001", f"{minus}$20.00"),
        "tot": (f"{minus}30.005", f"{minus}$30.01"), "other": (f"{minus}7.005", f"{minus}$7.01"),
    })
    assert _values(external)["tot"] == f"{minus}$30.01"
    stored_before, drawn_before = _stored(external), _drawn(external)

    # An unrelated edit leaves the boundary total, and every saved box, exactly as saved.
    first = tmp_path / "unrelated.pdf"
    preview, _ = _batch(external, first, {"memo": "6.00"})
    assert preview["recalculated"] and all(row["before"] == row["after"] for row in preview["recalculated"])
    assert _values(first)["tot"] == f"{minus}$30.01" and _values(first)["other"] == f"{minus}$7.01"
    for name in ("a", "b", "tot", "other"):
        assert _stored(first)[name] == stored_before[name] and _drawn(first)[name] == drawn_before[name]

    # A typed figure is still rounded to what its box shows; the untouched box keeps its saved precision.
    # Unrounded, a would add up to 30.995 and show 31.00 here.
    second = tmp_path / "typed.pdf"
    _batch(external, second, {"a": f"{minus}10.994"})
    assert _values(second)["a"] == f"{minus}$10.99" and _values(second)["tot"] == f"{minus}$30.99"
    assert _stored(second)["b"] == stored_before["b"] and _stored(second)["other"] == stored_before["other"]


def test_hidden_precision_outside_a_supported_chain_is_refused_or_rounded_as_before(tmp_path):
    form = _author(tmp_path, [
        {"name": "x", "default_value": "10.00"},
        {"name": "y", "default_value": "20.00"},
        {"name": "z", "default_value": "3.00"},
        _locked("tot", {"op": "sum", "fields": ["x", "y"]}),
        _locked("d", {"op": "difference", "minuend": "x", "subtrahends": ["z"]}),
    ])
    with pikepdf.open(form) as pdf:
        scripts = {str(f.T): "/C" in f.AA if "/AA" in f else False for f in pdf.Root.AcroForm.Fields}
    assert scripts["tot"] and not scripts["d"]

    # x feeds Acrobat's total and LedgerPDF's own difference: the two cannot agree, so nothing is written.
    shared = _external_save(form, tmp_path / "shared.pdf", {"x": ("10.004", "$10.00")})
    with pytest.raises(FormCopyRefusal, match="more decimal places"):
        form_calc_preview({"path": str(shared), "source_sha256": _sha(shared)})
    ids = {label: field["id"] for label, field in _listing(shared).items()}
    with pytest.raises(FormCopyRefusal, match="more decimal places"):
        form_batch_preview({"path": str(shared), "source_sha256": _sha(shared), "include_images": False,
                            "changes": [{"page_index": 0, "field_id": ids["y"], "value": "21.00"}]})

    # z only feeds the LedgerPDF-only difference, so it keeps the existing rounding to 3.01.
    private = _external_save(form, tmp_path / "private.pdf", {"z": ("3.005", "$3.01")})
    rows = {row["name"]: row for row in
            form_calc_preview({"path": str(private), "source_sha256": _sha(private)})["recalculated"]}
    assert rows["d"]["after"] == "$6.99" and rows["tot"]["after"] == "$30.00" and not rows["tot"]["changed"]


def test_evaluate_form_keeps_saved_precision_only_when_asked():
    def fields(trust: bool) -> list[dict]:
        extra = {"trust_raw": True} if trust else {}
        return [
            {"name": "a", "kind": "text", "value": "10.004", "format": CUR2, "allow_extra_frac": True, **extra},
            {"name": "b", "kind": "text", "value": "10.001", "format": CUR2, "allow_extra_frac": True, **extra},
            {"name": "tot", "kind": "text", "value": "", "format": CUR2, "allow_override": False, **extra,
             "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}},
            {"name": "c", "kind": "text", "value": "0.004", "format": CUR2, "allow_extra_frac": True, **extra},
            {"name": "next", "kind": "text", "value": "", "format": CUR2, "allow_override": False, **extra,
             "calculation": {"op": "sum", "fields": ["tot", "c"], "blank_mode": "zero"}},
        ]

    assert evaluate_form(fields(False))["values"]["tot"] == "$20.00"
    trusted = evaluate_form(fields(True))["values"]
    assert trusted["tot"] == "$20.01" and trusted["next"] == "$20.01" and trusted["a"] == "$10.00"
    assert evaluate_form(fields(False))["values"]["next"] == "$20.00"
    # Only a trusted total reports its exact number, for /V; every other record is unchanged.
    exact = {row["name"]: row.get("exact_value") for row in evaluate_form(fields(True))["calculated"]}
    assert exact == {"tot": "20.005", "next": "20.009"}
    assert all("exact_value" not in row for row in evaluate_form(fields(False))["calculated"])


def test_acrobat_raw_chain_needs_the_exact_script_and_a_closed_chain():
    action_a = 'AFSimple_Calculate("SUM", new Array("a", "b"));'
    action_n = 'AFSimple_Calculate("SUM", new Array("tot", "c"));'
    fields = [
        {"name": n, "kind": "text", "value": "1.00", "format": CUR2} for n in ("a", "b", "c")
    ] + [
        {"name": "tot", "kind": "text", "value": "2.00", "format": CUR2, "allow_override": False,
         "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}},
        {"name": "next", "kind": "text", "value": "3.00", "format": CUR2, "allow_override": False,
         "calculation": {"op": "sum", "fields": ["tot", "c"], "blank_mode": "zero"}},
    ]
    assert acrobat_raw_chain_fields(fields, {"tot": action_a, "next": action_n}, ["tot", "next"]) == {"a", "b", "c", "tot", "next"}
    assert acrobat_raw_chain_fields(fields, {"tot": action_a}, ["tot", "next"]) == frozenset()          # downstream script missing
    assert acrobat_raw_chain_fields(fields, {"tot": action_a, "next": "AFSimple_Calculate(\"SUM\", new Array(\"c\"));"},
                                    ["tot", "next"]) == frozenset()
    assert acrobat_raw_chain_fields(fields, {}, []) == frozenset()
    # An input that also feeds a calculation LedgerPDF alone computes is never kept unrounded.
    fields.append({"name": "gap", "kind": "text", "value": "0.00", "format": CUR2, "allow_override": False,
                   "calculation": {"op": "difference", "minuend": "a", "subtrahends": ["c"], "blank_mode": "zero"}})
    # a and c also feed "gap", so only b stays unrounded; the totals themselves are still a closed chain.
    assert acrobat_raw_chain_fields(fields, {"tot": action_a, "next": action_n}, ["tot", "next"]) == {"b", "tot", "next"}


def _precision_command(src, values=None, **options):
    fields = _listing(src)
    return {"path": str(src), "source_sha256": _sha(src), "include_images": False,
            "changes": [{"page_index": 0, "field_id": fields[k]["id"], "value": v}
                        for k, v in (values or {}).items()], **options}


def _save_and_read_precision(command, out, expected):
    source = Path(command["path"])
    source_before = source.read_bytes()
    calc = form_calc_preview(command)
    preview = form_batch_preview(command)
    applied = form_batch_apply({**command, "preview_id": preview["preview_id"], "output_path": str(out)})
    stored = _stored(out)
    reopened = _values(out)
    drawn = _drawn(out)
    for name, (exact, display) in expected.items():
        for response in (calc, preview, applied):
            assert {row["name"]: row["after"] for row in response["recalculated"]}[name] == display
        assert stored[name] == exact
        assert reopened[name] == display
        assert _SHOWN_RUN.search(drawn[name]).group(1).decode("ascii") == display
    assert source.read_bytes() == source_before
    assert _sha(out) == applied["output_sha256"]
    return preview


def _refuse_precision(command, out, message):
    source = Path(command["path"])
    source_before = source.read_bytes()
    for invoke in (form_calc_preview, form_batch_preview, form_batch_apply):
        with pytest.raises(FormCopyRefusal, match=message):
            invoke({**command, "output_path": str(out)})
        assert not out.exists()
    assert source.read_bytes() == source_before


def _rewrite_precision_fixture(src, out, *, order=None, change_script=None, overridable=False):
    with pikepdf.open(src) as pdf:
        acro = pdf.Root.AcroForm
        fields = {str(f.T): f for f in acro.Fields}
        if order == []:
            del acro[Name("/CO")]
        elif order is not None:
            acro[Name("/CO")] = pikepdf.Array([fields[name] for name in order])
        if change_script:
            fields["tot"].AA.C[Name("/JS")] = String(change_script)
        if overridable:
            meta = json.loads(str(acro.LedgerCalc))
            meta["fields"]["tot"]["allow_override"] = True
            acro[Name("/LedgerCalc")] = String(json.dumps(meta))
        pdf.save(out)
    return out


@pytest.mark.parametrize(("old", "expected"), [
    ("-0", ("-0.004", "-$0.00")),
    ("-0", ("0", "$0.00")),
    ("-0.004", ("0", "$0.00")),
], ids=["signed-zero-to-negative", "signed-zero-to-zero", "negative-to-zero"])
def test_known_saved_signed_zero_uses_its_validated_appearance(tmp_path, old, expected):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "1.00"}, {"name": "b", "default_value": "20.00"},
        _locked("tot", {"op": "sum", "fields": ["a", "b"]}),
    ])
    saved = _external_save(form, tmp_path / "signed.pdf", {
        "a": (expected[0], "-$0.00" if expected[0].startswith("-") else "$0.00"),
        "tot": (old, "-$0.00"),
    })
    out = tmp_path / "out.pdf"
    preview = _save_and_read_precision(_precision_command(saved, {"b": "0.00"}), out, {"tot": expected})
    assert preview["recalculated"][0]["before"] == "-$0.00"
    if expected[1] == "-$0.00":
        assert _drawn(out)["tot"] == _drawn(saved)["tot"]


@pytest.mark.parametrize("order", [[], ["tot"], ["nxt", "tot"], ["tot", "tot", "nxt"]],
                         ids=["absent", "missing-dependent", "reversed", "duplicate"])
def test_saved_actions_need_unique_membership_in_dependency_order(tmp_path, order):
    form = _chain(tmp_path)
    hidden = _external_save(form, tmp_path / "hidden.pdf", {"a": ("10.004", "$10.00")})
    saved = _rewrite_precision_fixture(hidden, tmp_path / "wrong-order.pdf", order=order)
    _refuse_precision(_precision_command(saved, {"b": "20.01"}), tmp_path / "out.pdf", "decimal places")


def test_mismatching_saved_action_cannot_access_hidden_unlisted_operand(tmp_path):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "10.00"}, {"name": "b", "default_value": "20.00"},
        {"name": "c", "default_value": "30.00"}, _locked("tot", {"op": "sum", "fields": ["a", "b"]}),
    ])
    hidden = _external_save(form, tmp_path / "hidden.pdf", {"c": ("30.006", "$30.01")})
    script = 'AFSimple_Calculate("SUM", new Array("a", "c"));'
    saved = _rewrite_precision_fixture(hidden, tmp_path / "different-dependency.pdf", change_script=script)
    _refuse_precision(_precision_command(saved, {"a": "11.00"}),
                      tmp_path / "out.pdf", "Field 'c' holds more decimal places")


def test_override_and_reset_use_the_actions_that_will_be_saved(tmp_path):
    form = _author(tmp_path, [
        {"name": "a", "default_value": "10.00"}, {"name": "b", "default_value": "20.00"},
        {"name": "note", "default_value": "1.00"}, _locked("tot", {"op": "sum", "fields": ["a", "b"]}),
    ])
    hidden = _external_save(form, tmp_path / "hidden.pdf", {
        "a": ("10.004", "$10.00"), "b": ("20.001", "$20.00"), "tot": ("30.005", "$30.01"),
    })
    source = _rewrite_precision_fixture(hidden, tmp_path / "overridable.pdf", overridable=True)
    overridden = tmp_path / "overridden.pdf"
    _save_and_read_precision(_precision_command(source, overrides={"tot": "40.00"}), overridden,
                             {"tot": ("40", "$40.00")})
    with pikepdf.open(overridden) as pdf:
        assert [str(f.T) for f in pdf.Root.AcroForm.CO] == ["tot"]
        assert "/C" not in pdf.Root.AcroForm.CO[0].AA
    kept = tmp_path / "kept.pdf"
    _save_and_read_precision(_precision_command(overridden, {"note": "2.00"}), kept,
                             {"tot": ("40", "$40.00")})
    incomplete_order = _rewrite_precision_fixture(kept, tmp_path / "missing-order.pdf", order=[])
    _refuse_precision(_precision_command(incomplete_order, reset_overrides=["tot"]),
                      tmp_path / "rejected-reset.pdf", "decimal places")
    reset = tmp_path / "reset.pdf"
    _save_and_read_precision(_precision_command(kept, reset_overrides=["tot"]), reset,
                             {"tot": ("30.005", "$30.01")})
    with pikepdf.open(reset) as pdf:
        assert str(pdf.Root.AcroForm.CO[0].AA.C.JS) == 'AFSimple_Calculate("SUM", new Array("a", "b"));'
    _save_and_read_precision(_precision_command(reset, {"note": "3.00"}), tmp_path / "next.pdf",
                             {"tot": ("30.005", "$30.01")})


HELD = "Manual overrides saved with more decimal places than they show: "


def _saved_override(folder, tot, nxt):
    """tot = a + b, overridden to 1.23, feeds nxt = tot + note; then another program saves both boxes."""
    form = _author(folder, [
        {"name": "a", "default_value": "10.00"}, {"name": "b", "default_value": "20.00"},
        {"name": "note", "default_value": "1.00"}, _locked("tot", {"op": "sum", "fields": ["a", "b"]}),
        _locked("nxt", {"op": "sum", "fields": ["tot", "note"]}),
    ])
    source = _rewrite_precision_fixture(form, folder / "overridable.pdf", overridable=True)
    overridden = folder / "overridden.pdf"
    _save_and_read_precision(_precision_command(source, overrides={"tot": "1.23"}), overridden,
                             {"tot": ("1.23", "$1.23"), "nxt": ("2.23", "$2.23")})
    return _external_save(overridden, folder / "held.pdf", {"tot": tot, "nxt": nxt})


HELD_OVERRIDES = {
    "extra-digit": (("1.234", "$1.23"), ("2.234", "$2.23")),
    "signed-zero": (("-0.004", "-$0.00"), ("0.996", "$1.00")),
}


@pytest.mark.parametrize("preserve", [False, True], ids=["default", "opt-in"])
@pytest.mark.parametrize("case", sorted(HELD_OVERRIDES))
def test_override_with_hidden_digits_refuses_other_edits(tmp_path, case, preserve):
    held = _saved_override(tmp_path, *HELD_OVERRIDES[case])
    assert _values(held)["tot"] == HELD_OVERRIDES[case][0][1]  # it can still be listed and inspected
    command = _precision_command(held, {"note": "2.00"}, preserve_input_precision=preserve)
    _refuse_precision(command, tmp_path / "out.pdf", HELD + "'tot'. Replace or reset each one by name")

    single = {"path": command["path"], "source_sha256": command["source_sha256"], **command["changes"][0],
              "output_path": str(tmp_path / "out.pdf")}
    for invoke in (form_fill_preview, form_fill_apply):
        with pytest.raises(FormCopyRefusal, match=HELD):
            invoke(single)
    assert not (tmp_path / "out.pdf").exists()


@pytest.mark.parametrize("preserve", [False, True], ids=["default", "opt-in"])
@pytest.mark.parametrize(("case", "options", "tot", "nxt", "later"), [
    ("extra-digit", {"overrides": {"tot": "1.24"}}, ("1.24", "$1.24"), ("3.24", "$3.24"), ("4.24", "$4.24")),
    ("extra-digit", {"overrides": {"tot": "1.23"}}, ("1.23", "$1.23"), ("3.23", "$3.23"), ("4.23", "$4.23")),
    ("extra-digit", {"reset_overrides": ["tot"]}, ("30", "$30.00"), ("32", "$32.00"), ("33", "$33.00")),
    ("signed-zero", {"overrides": {"tot": "0"}}, ("0", "$0.00"), ("2", "$2.00"), ("3", "$3.00")),
    ("signed-zero", {"reset_overrides": ["tot"]}, ("30", "$30.00"), ("32", "$32.00"), ("33", "$33.00")),
], ids=["replace", "replace-same-display", "reset", "replace-signed-zero", "reset-signed-zero"])
def test_replacing_or_resetting_the_override_unblocks_the_form(tmp_path, preserve, case, options, tot, nxt, later):
    held = _saved_override(tmp_path, *HELD_OVERRIDES[case])
    resolved = tmp_path / "resolved.pdf"
    _save_and_read_precision(_precision_command(held, {"note": "2.00"}, preserve_input_precision=preserve, **options),
                             resolved, {"tot": tot, "nxt": nxt})
    # The reopened copy takes ordinary edits again, and the resolved total and its dependent stay exact.
    _save_and_read_precision(_precision_command(resolved, {"note": "3.00"}, preserve_input_precision=preserve),
                             tmp_path / "later.pdf", {"tot": tot, "nxt": later})


@pytest.mark.parametrize(("case", "value", "tot", "nxt"), [
    ("extra-digit", "1.23", ("1.23", "$1.23"), ("2.23", "$2.23")),
    ("signed-zero", "0", ("0", "$0.00"), ("1", "$1.00")),
])
def test_replacing_only_the_override_also_updates_its_dependents_stored_number(tmp_path, case, value, tot, nxt):
    held = _saved_override(tmp_path, *HELD_OVERRIDES[case])
    # nxt prints the same text before and after, but its stored number still included the hidden digits.
    _save_and_read_precision(_precision_command(held, overrides={"tot": value}), tmp_path / "out.pdf",
                             {"tot": tot, "nxt": nxt})


@pytest.mark.parametrize("preserve", [False, True], ids=["default", "opt-in"])
def test_every_override_with_hidden_digits_must_be_resolved(tmp_path, preserve):
    def overridable(name, fields):
        return {**_locked(name, {"op": "sum", "fields": fields}), "allow_override": True}

    form = _author(tmp_path, [
        {"name": "a", "default_value": "10.00"}, {"name": "b", "default_value": "20.00"},
        {"name": "note", "default_value": "1.00"}, overridable("tot", ["a", "b"]), overridable("alt", ["b", "note"]),
        _locked("nxt", {"op": "sum", "fields": ["tot", "alt"]}),
    ])
    overridden = tmp_path / "overridden.pdf"
    _save_and_read_precision(_precision_command(form, overrides={"tot": "1.23", "alt": "2.50"}), overridden,
                             {"tot": ("1.23", "$1.23"), "alt": ("2.5", "$2.50"), "nxt": ("3.73", "$3.73")})
    held = _external_save(overridden, tmp_path / "held.pdf", {"tot": ("1.234", "$1.23"), "alt": ("2.504", "$2.50")})

    out = tmp_path / "out.pdf"
    for options, names in (({}, "'tot', 'alt'"), ({"overrides": {"tot": "1.24"}}, "'alt'"),
                           ({"reset_overrides": ["tot"]}, "'alt'"), ({"reset_overrides": ["alt"]}, "'tot'")):
        command = _precision_command(held, {"a": "11.00"}, preserve_input_precision=preserve, **options)
        _refuse_precision(command, out, HELD + names + r"\. ")
    _save_and_read_precision(
        _precision_command(held, {"a": "11.00"}, preserve_input_precision=preserve,
                           overrides={"tot": "1.24"}, reset_overrides=["alt"]),
        out, {"tot": ("1.24", "$1.24"), "alt": ("21", "$21.00"), "nxt": ("22.24", "$22.24")})


def test_override_whose_extra_digits_are_only_zeros_is_still_kept(tmp_path):
    saved = _saved_override(tmp_path, ("1.230", "$1.23"), ("2.23", "$2.23"))
    _save_and_read_precision(_precision_command(saved, {"note": "2.00"}), tmp_path / "out.pdf",
                             {"tot": ("1.230", "$1.23"), "nxt": ("3.23", "$3.23")})


@pytest.mark.parametrize("stale", [("pending", "pending"), ("6000000000000", "$6,000,000,000,000.00")],
                         ids=["text", "oversized"])
def test_stale_intermediate_does_not_disable_exact_recalculation(tmp_path, stale):
    hidden = _external_save(_chain(tmp_path), tmp_path / "stale.pdf", {
        "a": ("10.004", "$10.00"), "b": ("20.001", "$20.00"), "tot": stale,
    })
    _save_and_read_precision(_precision_command(hidden, {"c": "2.00"}), tmp_path / "out.pdf",
                             {"tot": ("30.005", "$30.01"), "nxt": ("32.005", "$32.01")})


@pytest.mark.parametrize("places", [27, 34, 40])
@pytest.mark.parametrize("sign", [-1, 1], ids=["negative", "positive"])
@pytest.mark.parametrize("side", [-1, 0, 1], ids=["below-tie", "tie", "above-tie"])
def test_full_saved_precision_at_the_half_cent(tmp_path, places, sign, side):
    with localcontext() as ctx:
        ctx.prec = 100
        a = sign * (Decimal(".005") + side * Decimal(1).scaleb(-places))
        nxt = a + sign * Decimal(".01")
    minus = "-" if sign < 0 else ""
    display = f"{minus}$0.0{int(side >= 0)}"
    saved = _external_save(_chain(tmp_path), tmp_path / "fine.pdf", {
        "a": (format(a, "f"), display), "c": (f"{minus}0.01", f"{minus}$0.01"),
    })
    _save_and_read_precision(_precision_command(saved, {"b": "0.00"}), tmp_path / "out.pdf",
                             {"tot": (format(a, "f").rstrip("0"), display),
                              "nxt": (format(nxt, "f").rstrip("0"), f"{minus}$0.0{1 + int(side >= 0)}")})


def test_keeps_tiny_offsets_in_distinct_addends_at_a_half_cent(tmp_path):
    with localcontext() as ctx:
        ctx.prec = 100
        epsilon = Decimal("1e-34")
        expected = Decimal("0.005") - epsilon
    source = _external_save(_chain(tmp_path), tmp_path / "offset.pdf", {
        "a": ("0.005", "$0.01"), "b": (format(-epsilon, "f"), "-$0.00"),
    })
    _save_and_read_precision(_precision_command(source, {"c": "0.00"}), tmp_path / "out.pdf",
                             {"tot": (format(expected, "f"), "$0.00"),
                              "nxt": (format(expected, "f"), "$0.00")})


def test_recomputed_operand_must_still_pass_the_external_magnitude_bound(tmp_path):
    saved = _external_save(_chain(tmp_path), tmp_path / "tiny.pdf", {
        "a": ("10.004", "$10.00"), "c": ("100000000000", "$100,000,000,000.00"),
    })
    # b itself stays in bounds for tot. The newly computed tot (not its small saved value)
    # combines with c and exceeds the scaled magnitude bound for nxt.
    _refuse_precision(_precision_command(saved, {"b": "5600000000000.00"}), tmp_path / "refused.pdf",
                      "Field 'nxt': Sum magnitude exceeds Acrobat safe binary64 range")
    _save_and_read_precision(_precision_command(saved, {"b": "5500000000000.00"}), tmp_path / "allowed.pdf",
                             {"tot": ("5500000000010.004", "$5,500,000,000,010.00"),
                              "nxt": ("5600000000010.004", "$5,600,000,000,010.00")})


def test_same_display_untrusted_total_saves_the_value_used_by_its_external_dependent(tmp_path):
    saved = _external_save(_chain(tmp_path), tmp_path / "stale.pdf", {"tot": ("30.004", "$30.00")},
                           drop_calc_action=("tot",))
    out = tmp_path / "out.pdf"
    _save_and_read_precision(_precision_command(saved, {"c": "2.00"}), out,
                             {"tot": ("30", "$30.00"), "nxt": ("32", "$32.00")})
    assert _drawn(out)["tot"] == _drawn(saved)["tot"]


@pytest.mark.parametrize("op", ["product", "MIN", "MAX"])
def test_supported_non_sum_actions_keep_exact_calculation_operands(tmp_path, op):
    inputs = {"kind": "currency", "decimals": 1}
    spec = ({"op": "product", "fields": ["a", "b"]} if op == "product"
            else {"op": "formula", "expression": f"{op}(a, b)"})
    form = _author(tmp_path, [{"name": "a", "default_value": "0.2", "format": inputs},
                              {"name": "b", "default_value": "0.3", "format": inputs},
                              {"name": "note", "default_value": "1.00"}, _locked("tot", spec)])
    with localcontext() as ctx:
        ctx.prec = 100
        a = Decimal("0.2") + Decimal("1e-33")
        b = Decimal("0.3")
        exact, shown = {"product": (a * b, "$0.06"), "MIN": (a, "$0.20"), "MAX": (b, "$0.30")}[op]
    saved = _external_save(form, tmp_path / "exact.pdf", {"a": (format(a, "f"), "$0.2")})
    _save_and_read_precision(_precision_command(saved, {"note": "2.00"}), tmp_path / "out.pdf",
                             {"tot": (format(exact, "f"), shown)})
    if op == "product":
        too_many_digits = _external_save(saved, tmp_path / "too-many-digits.pdf", {
            "b": ("0.300000000001", "$0.3"),
        })
        _refuse_precision(_precision_command(too_many_digits, {"note": "2.00"}), tmp_path / "refused.pdf",
                          "Field 'tot' exceeds the supported saved decimal precision")
