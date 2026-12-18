"""Deterministic unit tests for engine.workpaper_engine.form_calc (FORM-05)."""
from __future__ import annotations

from decimal import Decimal
import pikepdf
from pikepdf import Dictionary, Name, String
import pytest

from workpaper_engine.form_calc import (
    FormCalcError,
    build_allowlisted_actions,
    evaluate_form,
    format_decimal,
    is_allowlisted_aa_dict,
    normalize_calc_spec,
    normalize_format_spec,
    parse_and_format_date,
    parse_formula,
    parse_numeric,
    round_decimal,
    topological_calc_order,
)


def test_zero_vs_missing_and_accounting_numeric_parsing():
    assert parse_numeric(None) is None
    assert parse_numeric("") is None
    assert parse_numeric("   ") is None
    assert parse_numeric("0") == Decimal("0")
    assert parse_numeric("$0.00") == Decimal("0.00")
    assert parse_numeric("($1,250.50)") == Decimal("-1250.50")
    assert parse_numeric("-$1,250.50") == Decimal("-1250.50")
    assert parse_numeric("1,250.50-") == Decimal("-1250.50")
    assert parse_numeric("21.5%") == Decimal("0.215")
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_INPUT"):
        parse_numeric("abc", field="amount")
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_INPUT"):
        parse_numeric("1,23,456", field="amount")
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_INPUT"):
        parse_numeric(True, field="flag")


def test_rounding_modes_and_currency_formatting():
    assert round_decimal(Decimal("1.005"), 2, "half_up") == Decimal("1.01")
    assert round_decimal(Decimal("1.015"), 2, "half_even") == Decimal("1.02")
    assert round_decimal(Decimal("1.025"), 2, "half_even") == Decimal("1.02")
    assert round_decimal(Decimal("1.029"), 2, "floor") == Decimal("1.02")
    assert round_decimal(Decimal("-1.021"), 2, "floor") == Decimal("-1.03")
    assert round_decimal(Decimal("1.021"), 2, "ceiling") == Decimal("1.03")

    cur_parens = normalize_format_spec({"kind": "currency", "decimals": 2, "negative_style": "parens"})
    assert format_decimal(Decimal("-1250.5"), cur_parens) == "($1,250.50)"
    assert format_decimal(Decimal("0"), cur_parens) == "$0.00"
    assert format_decimal(None, cur_parens) == ""

    pct_fmt = normalize_format_spec({"kind": "percent", "decimals": 2})
    assert format_decimal(Decimal("0.215"), pct_fmt) == "21.50%"


def test_strict_calendar_date_validation():
    assert parse_and_format_date("2024-02-29", "YYYY-MM-DD") == "2024-02-29"
    assert parse_and_format_date("2026-04-15", "MM/DD/YYYY") == "04/15/2026"
    assert parse_and_format_date("15/04/2026", "DD/MM/YYYY") == "15/04/2026"
    for bad, fmt in [("2025-02-29", "YYYY-MM-DD"), ("02/30/2026", "MM/DD/YYYY"), ("2026-13-01", "YYYY-MM-DD")]:
        with pytest.raises(FormCalcError, match="FORM_INVALID_DATE"):
            parse_and_format_date(bad, fmt, field="due_date")


def test_all_operations_zero_vs_missing_and_dag_order():
    fields = [
        {"name": "gross_tax", "kind": "text", "value": "",
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
         "calculation": {"op": "product", "fields": ["net_income", "tax_rate"], "decimals": 2, "blank_mode": "propagate_blank"}},
        {"name": "effective_rate", "kind": "text", "value": "",
         "format": {"kind": "percent", "decimals": 2},
         "calculation": {"op": "percent", "numerator": "gross_tax", "denominator": "revenue", "scale": "1", "decimals": 4}},
        {"name": "net_income", "kind": "text", "value": "",
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
         "calculation": {"op": "difference", "minuend": "revenue", "subtrahends": ["expenses"]}},
        {"name": "margin_ratio", "kind": "text", "value": "",
         "format": {"kind": "number", "decimals": 4},
         "calculation": {"op": "ratio", "numerator": "net_income", "denominator": "revenue"}},
        {"name": "bonus_base", "kind": "text", "value": "",
         "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "if_blank", "field": "adjustment", "else_field": "net_income"}},
        {"name": "revenue", "kind": "text", "value": "$100,000.00"},
        {"name": "expenses", "kind": "text", "value": "$40,000.00"},
        {"name": "tax_rate", "kind": "text", "value": "21%", "format": {"kind": "percent", "decimals": 2}},
        {"name": "adjustment", "kind": "text", "value": ""},
    ]
    res = evaluate_form(fields)
    # net_income must come before gross_tax and bonus_base; gross_tax before effective_rate.
    order = res["order"]
    assert order.index("net_income") < order.index("gross_tax") < order.index("effective_rate")
    assert order.index("net_income") < order.index("bonus_base")
    assert res["values"]["net_income"] == "$60,000.00"
    assert res["values"]["gross_tax"] == "$12,600.00"
    assert res["values"]["effective_rate"] == "12.60%"
    assert res["values"]["margin_ratio"] == "0.6000"
    assert res["values"]["bonus_base"] == "$60,000.00"

    # Explicit zero in adjustment is NOT blank -> keeps $0.00 rather than falling back to net_income.
    fields[-1]["value"] = "0"
    res_zero = evaluate_form(fields)
    assert res_zero["values"]["bonus_base"] == "$0.00"

    # Negative net_income prints with accounting parentheses.
    fields[5]["value"] = "$30,000.00"
    res_loss = evaluate_form(fields)
    assert res_loss["values"]["net_income"] == "($10,000.00)"
    assert res_loss["values"]["gross_tax"] == "($2,100.00)"


def test_formula_ast_sum_round_and_overrides_reset():
    fields = [
        {"name": "q1", "kind": "text", "value": "$100.125"},
        {"name": "q2", "kind": "text", "value": "$200.125"},
        {"name": "q3", "kind": "text", "value": ""},
        {"name": "subtotal", "kind": "text", "value": "",
         "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "formula", "expression": "ROUND(SUM(q1, q2, IF_BLANK(q3, 50)), 2)", "blank_mode": "skip"},
         "allow_override": True},
        {"name": "double_sub", "kind": "text", "value": "",
         "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "formula", "expression": "subtotal * 2"}},
    ]
    base = evaluate_form(fields)
    assert base["values"]["subtotal"] == "$350.25"
    assert base["values"]["double_sub"] == "$700.50"

    # Transparent override propagates to dependents while preserving calculated_value.
    overridden = evaluate_form(fields, overrides={"subtotal": "400.00"})
    sub_entry = next(f for f in overridden["fields"] if f["name"] == "subtotal")
    assert sub_entry["value"] == "$400.00"
    assert sub_entry["calculated_value"] == "$350.25"
    assert sub_entry["overridden"] is True
    assert overridden["values"]["double_sub"] == "$800.00"

    # Reset restores formula value cleanly.
    reset_in = [dict(f, overridden=(f["name"] == "subtotal"), value=("$400.00" if f["name"] == "subtotal" else f["value"])) for f in fields]
    reset = evaluate_form(reset_in, reset_overrides=["subtotal"])
    sub_reset = next(f for f in reset["fields"] if f["name"] == "subtotal")
    assert sub_reset["value"] == "$350.25"
    assert sub_reset["overridden"] is False
    assert reset["values"]["double_sub"] == "$700.50"


def test_cycle_unknown_ref_div_zero_and_overflow_diagnostics():
    # Cycle detection
    with pytest.raises(FormCalcError, match="FORM_CALC_CYCLE") as cyc:
        topological_calc_order([
            {"name": "A", "kind": "text", "calculation": {"op": "sum", "fields": ["B"]}},
            {"name": "B", "kind": "text", "calculation": {"op": "formula", "expression": "A + 1"}},
        ])
    assert cyc.value.diagnostics[0]["cycle"] == ["A", "B", "A"]

    # Unknown reference
    with pytest.raises(FormCalcError, match="FORM_CALC_UNKNOWN_REF") as unk:
        evaluate_form([{"name": "tot", "kind": "text", "value": "",
                       "calculation": {"op": "sum", "fields": ["missing_line"]}}])
    assert unk.value.diagnostics[0]["source_field"] == "missing_line"

    # Division by zero
    with pytest.raises(FormCalcError, match="FORM_CALC_DIV_ZERO") as dz:
        evaluate_form([
            {"name": "n", "kind": "text", "value": "100"},
            {"name": "d", "kind": "text", "value": "0"},
            {"name": "r", "kind": "text", "value": "", "calculation": {"op": "ratio", "numerator": "n", "denominator": "d"}},
        ])
    assert dz.value.diagnostics[0]["field"] == "r"

    # Overflow guard
    with pytest.raises(FormCalcError, match="FORM_CALC_OVERFLOW"):
        evaluate_form([
            {"name": "big", "kind": "text", "value": "999999999999999"},
            {"name": "bigger", "kind": "text", "value": "",
             "calculation": {"op": "product", "fields": ["big"], "constant": "10"}},
        ])


def test_formula_rejects_code_injection():
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_SPEC"):
        parse_formula("__import__('os').system('id')")
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_SPEC"):
        parse_formula("eval('1+1')")
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_SPEC"):
        parse_formula("UNKNOWN_FN(a)")


def test_allowlisted_aa_validation():
    # AF-calc-3: allow_override=True (default) must NOT emit /AA /C; only explicit False does.
    actions_overridable = build_allowlisted_actions(
        kind="text",
        fmt={"kind": "currency", "decimals": 2, "thousands_sep": True, "negative_style": "parens", "currency_symbol": "$"},
        calculation={"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"},
    )
    assert set(actions_overridable) == {"F", "K"}

    actions = build_allowlisted_actions(
        kind="text",
        fmt={"kind": "currency", "decimals": 2, "thousands_sep": True, "negative_style": "parens", "currency_symbol": "$"},
        calculation={"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"},
        allow_override=False,
    )
    assert set(actions) == {"F", "K", "C"}
    aa_good = Dictionary()
    for k, v in actions.items():
        aa_good[Name(f"/{k}")] = Dictionary(S=Name("/JavaScript"), JS=String(v))
    assert is_allowlisted_aa_dict(aa_good) is True

    # AF-calc-1: product with constant must emit NO C action.
    actions_const = build_allowlisted_actions(
        kind="text",
        fmt={"kind": "number", "decimals": 0},
        calculation={"op": "product", "fields": ["qty"], "constant": "10", "blank_mode": "zero"},
        allow_override=False,
    )
    assert "C" not in actions_const
    prod_res = evaluate_form([
        {"name": "qty", "kind": "text", "value": "12", "format": {"kind": "number", "decimals": 0}},
        {"name": "scaled", "kind": "text", "value": "", "format": {"kind": "number", "decimals": 0},
         "calculation": {"op": "product", "fields": ["qty"], "constant": "10", "blank_mode": "zero"}, "allow_override": False},
    ])
    assert prod_res["values"]["scaled"] == "120"

    # AF-calc-2: trailing_minus, half_even, and MMM DD, YYYY must emit no F/K.
    assert build_allowlisted_actions(
        kind="text", fmt={"kind": "number", "decimals": 2, "negative_style": "trailing_minus"}, calculation=None
    ) == {}
    assert build_allowlisted_actions(
        kind="text", fmt={"kind": "currency", "decimals": 2, "rounding": "half_even"}, calculation=None
    ) == {}
    assert build_allowlisted_actions(
        kind="date", fmt={"kind": "date", "date_format": "MMM DD, YYYY"}, calculation=None
    ) == {}

    # Empty /AA must be rejected (existing test_form_copy.py invariant)
    assert is_allowlisted_aa_dict(Dictionary()) is False

    # Arbitrary script or extra event keys must be rejected
    aa_evil = Dictionary(C=Dictionary(S=Name("/JavaScript"), JS=String("app.alert(1);")))
    assert is_allowlisted_aa_dict(aa_evil) is False
    aa_eval = Dictionary(C=Dictionary(S=Name("/JavaScript"), JS=String('AFSimple_Calculate("SUM", new Array("a")); eval("x")')))
    assert is_allowlisted_aa_dict(aa_eval) is False
    aa_open = Dictionary(O=Dictionary(S=Name("/JavaScript"), JS=String('AFNumber_Format(2, 0, 0, 0, "$", true);')))
    assert is_allowlisted_aa_dict(aa_open) is False


def test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta():
    from workpaper_engine.form_calc import parse_and_format_date, parse_ledger_calc_metadata, topological_calc_order

    # AF-calc-4: Save/reopen rounding drift prevention: 1.235 formatted to $1.24 feeds $1.24 downstream.
    first = evaluate_form([
        {"name": "fee", "kind": "text", "value": "1.235", "format": {"kind": "currency", "decimals": 2}},
        {"name": "ten_x", "kind": "text", "value": "", "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "product", "fields": ["fee"], "constant": "10"}},
    ])
    assert first["values"]["fee"] == "$1.24"
    assert first["values"]["ten_x"] == "$12.40"
    reopened = evaluate_form([
        {"name": "fee", "kind": "text", "value": first["values"]["fee"], "format": {"kind": "currency", "decimals": 2}},
        {"name": "ten_x", "kind": "text", "value": "", "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "product", "fields": ["fee"], "constant": "10"}},
    ])
    assert reopened["values"]["ten_x"] == first["values"]["ten_x"]

    # AF-calc-5: Deep/oversized metadata rejected safely without raising RecursionError.
    assert parse_ledger_calc_metadata("[" * 5000 + "1" + "]" * 5000) is None
    assert parse_ledger_calc_metadata('{"version":1,"fields":{}}' + (" " * 70000)) is None

    # AF-calc-6: Bare hyphenated syntax tokenizes as subtraction unless bracketed.
    sub_res = evaluate_form([
        {"name": "Income", "kind": "text", "value": "500"},
        {"name": "Expenses", "kind": "text", "value": "120"},
        {"name": "Net", "kind": "text", "value": "", "calculation": {"op": "formula", "expression": "Income-Expenses"}},
    ])
    assert sub_res["values"]["Net"] == "380"
    brk_res = evaluate_form([
        {"name": "Income-Expenses", "kind": "text", "value": "225"},
        {"name": "Copy", "kind": "text", "value": "", "calculation": {"op": "formula", "expression": "[Income-Expenses]"}},
    ])
    assert brk_res["values"]["Copy"] == "225"

    # AF-calc-8: Reject digits/numeric signs in currency_symbol.
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_SPEC"):
        evaluate_form([
            {"name": "x", "kind": "text", "value": "5", "format": {"kind": "currency", "currency_symbol": "1"}},
        ])

    # AF-calc-9: Strict zero-padded dates & locale-independent English MMM DD, YYYY.
    assert parse_and_format_date("2026-04-05", "MMM DD, YYYY") == "Apr 05, 2026"
    with pytest.raises(FormCalcError, match="FORM_INVALID_DATE"):
        parse_and_format_date("2026-4-5", "YYYY-MM-DD")
    with pytest.raises(FormCalcError, match="FORM_INVALID_DATE"):
        parse_and_format_date("4/5/2026", "MM/DD/YYYY")

    # AF-calc-10 & AF-tests-9: Missing field name raises FormCalcError, not KeyError; non-exact ROUND tie.
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_SPEC"):
        topological_calc_order([{"kind": "text", "calculation": {"op": "sum", "fields": ["a"]}}])
    tie_half_even = evaluate_form([
        {"name": "a", "kind": "text", "value": "1.005"},
        {"name": "r", "kind": "text", "value": "", "calculation": {"op": "formula", "expression": "ROUND(a, 2)", "rounding": "half_even"}},
    ])
    assert tie_half_even["values"]["r"] == "1"  # Decimal('1.00') stripped format '1' under half_even vs 1.01 under half_up!
    tie_half_up = evaluate_form([
        {"name": "a", "kind": "text", "value": "1.005"},
        {"name": "r", "kind": "text", "value": "", "calculation": {"op": "formula", "expression": "ROUND(a, 2)", "rounding": "half_up"}},
    ])
    assert tie_half_up["values"]["r"] == "1.01"


def test_percent_rounding_no_truncation_all_modes_positive_negative_and_ties():
    cases = [
        ("1.005000000001%", "half_even", 2, "1.01%"),
        ("-1.005000000001%", "half_even", 2, "-1.01%"),
        ("1.005%", "half_even", 2, "1.00%"),
        ("1.005%", "half_up", 2, "1.01%"),
        ("-1.005%", "half_even", 2, "-1.00%"),
        ("-1.005%", "half_up", 2, "-1.01%"),
        ("0.000000000001%", "ceiling", 6, "0.000001%"),
        ("-0.000000000001%", "floor", 6, "-0.000001%"),
        ("0.000000000001%", "truncate", 6, "0.000000%"),
        ("1.005%", "half_down", 2, "1.00%"),
        ("12.5", "half_up", 2, "1,250.00%"),
        ("0.125", "half_up", 2, "12.50%"),
    ]
    for raw, mode, dec, exp in cases:
        res = evaluate_form([
            {"name": "p", "kind": "text", "value": raw,
             "format": {"kind": "percent", "decimals": dec, "rounding": mode}}
        ])
        assert res["values"]["p"] == exp, f"{raw} ({mode}, dec={dec}) -> {res['values']['p']} != {exp}"


def test_exponent_notation_rejected_and_binary_mul_vs_prod_skip():
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_INPUT"):
        evaluate_form([{"name": "x", "kind": "text", "value": "1E-30", "format": {"kind": "number", "decimals": 2}}])

    # Under blank_mode="skip": a*b treats one blank operand symmetrically as 0, while PROD(a,b) skips blank.
    res = evaluate_form([
        {"name": "a", "kind": "text", "value": "10"},
        {"name": "b", "kind": "text", "value": ""},
        {"name": "infix", "kind": "text", "value": "",
         "calculation": {"op": "formula", "expression": "a * b", "blank_mode": "skip"}},
        {"name": "func", "kind": "text", "value": "",
         "calculation": {"op": "formula", "expression": "PROD(a, b)", "blank_mode": "skip"}},
    ])
    assert res["values"]["infix"] == "0"
    assert res["values"]["func"] == "10"


def test_acrobat_binary_float_stored_value_quantized_on_reopen():
    # AF-calc-11: stored >12-fraction-digit Acrobat binary float `/V` is tolerated on read (allow_extra_frac=True),
    # while user-entered edits still reject >12 fractional digits.
    res = evaluate_form([
        {"name": "x", "kind": "text", "value": "0.30000000000000004", "allow_extra_frac": True,
         "format": {"kind": "number", "decimals": 2}},
    ])
    assert res["values"]["x"] == "0.30"
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_INPUT"):
        evaluate_form([
            {"name": "x", "kind": "text", "value": "0.30000000000000004",
             "format": {"kind": "number", "decimals": 2}},
        ])


def test_unit_level_allow_override_false_and_non_numeric_override_refused():
    spec = {"op": "sum", "fields": ["a"]}
    fields = [
        {"name": "a", "kind": "text", "value": "10"},
        {"name": "locked_tot", "kind": "text", "value": "", "calculation": spec, "allow_override": False},
        {"name": "open_tot", "kind": "text", "value": "", "calculation": spec, "allow_override": True},
    ]
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_SPEC"):
        evaluate_form(fields, overrides={"locked_tot": "99"})
    with pytest.raises(FormCalcError, match="FORM_CALC_INVALID_INPUT"):
        evaluate_form(fields, overrides={"open_tot": "not-numeric"})


def test_mixed_chain_omits_aa_c_on_upstream_sum():
    actions_solo = build_allowlisted_actions(
        kind="text",
        fmt={"kind": "currency", "decimals": 2, "rounding": "half_up", "negative_style": "minus"},
        calculation={"op": "sum", "fields": ["a", "b"], "blank_mode": "zero", "rounding": "half_up"},
        allow_override=False,
        has_ledger_only_dependents=False,
    )
    assert "C" in actions_solo
    actions_mixed = build_allowlisted_actions(
        kind="text",
        fmt={"kind": "currency", "decimals": 2, "rounding": "half_up", "negative_style": "minus"},
        calculation={"op": "sum", "fields": ["a", "b"], "blank_mode": "zero", "rounding": "half_up"},
        allow_override=False,
        has_ledger_only_dependents=True,
    )
    assert "C" not in actions_mixed


def test_ledger_calc_utf8_byte_limit():
    from workpaper_engine.form_calc import parse_ledger_calc_metadata

    # Multi-byte UTF-8 under 65536 chars but > 65536 UTF-8 bytes must return None cleanly.
    payload = '{"version":1,"fields":{"k":"' + ("é" * 33000) + '"}}'
    assert len(payload) < 65536 and len(payload.encode("utf-8")) > 65536
    assert parse_ledger_calc_metadata(payload) is None
