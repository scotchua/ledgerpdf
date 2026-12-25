"""FORM-05 black-box tax arithmetic round trip on the synthetic ``tax_return_3page`` fixture.

Flow per case: real public author preview/apply, then real batch fill preview/apply, then an
independent readback (pypdf plus pikepdf only, no production parser) of the saved PDF.

ASSERTED HERE (deterministic, no Acrobat, no JavaScript execution)
• Original fixture hash matches the corpus manifest, and neither the source nor any intermediate
  PDF is mutated by author or fill.
• Explicit Decimal expectations (hand derived, cross-checked by a test-local Decimal reference
  model) equal the saved numeric value: the field /V string parsed back to Decimal, and the
  /AcroForm /LedgerCalc ``calculated_value``.
• Displayed result equals the saved value: every widget appearance stream text, including both
  widgets of the two-page parent ``tax_due``, equals the field /V after reopen.
• Parent and intermediate values (net_income, effective_credit, tax_rate, every input).
• Blank vs explicit zero fallback credit, the dependency order and dependency lists, overrides,
  override persistence across an unrelated edit, and reset.
• Recompute on reopen: a calculation preview of each saved PDF changes nothing.
• Structural only: no saved field carries an /AA /C calculate action, so a viewer that runs
  scripts has nothing to recompute the chain with (inference from structure, not an observation).

RECORDED OBSERVATIONS (numeric, from a separate experimental Acrobat fixture run)
• ``RECORDED_ACROBAT_OBSERVATIONS`` holds, for three synthetic Acrobat-resaved PDFs inspected
  independently, the exact input values, intermediate values (net_income, effective_credit) and
  final tax_due, by field. They are numeric observations of that separate run, not re-measured
  here. This suite makes no assertion that Acrobat actively recalculates on this build. The test
  checks that LedgerPDF's saved numbers, field by field, equal them. A blank field is recorded as
  None and is distinct from an explicit zero. Recorded display strings, persist and recompute
  behavior are not available and nothing is invented for them.
• Controls: the other scenarios (explicit 500 loss, explicit zero loss, and the Q2 increase chain
  with rev_q2 20100.00) are separate LedgerPDF controls, not part of the recorded observations.

NOT ASSERTED (needs live Acrobat, which is never launched by this suite)
• How Acrobat renders the values (for example the negative parentheses style), whether it saves
  them as /V, and whether it recomputes dependents when an input is edited. The /AA /F and /K
  display scripts on inputs and the absence of /AA /C on every calculated field here are the
  structural facts those questions depend on.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from hashlib import sha256
import json
from pathlib import Path
import sys

import pikepdf
from pikepdf import Name
import pypdf
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.forms_validation.generate_corpus import generate_corpus  # noqa: E402
from workpaper_engine.form_author import form_author_apply, form_author_preview  # noqa: E402
from workpaper_engine.form_copy import (  # noqa: E402
    FormCopyRefusal,
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
)

CASE_ID = "tax_return_3page_full_dag"
CALC_ORDER = ["effective_credit", "net_income", "tax_due"]
CALC_NAMES = frozenset(CALC_ORDER)
CALC_DEPENDENCIES = {
    "effective_credit": ["fallback_credit"],
    "net_income": ["rev_q1", "rev_q2", "cogs"],
    "tax_due": ["net_income", "tax_rate", "effective_credit"],
}
# Zero based page of every widget of every field, in widget order.
WIDGET_PAGES = {
    "rev_q1": [0], "rev_q2": [0], "cogs": [0], "net_income": [0],
    "tax_rate": [1], "fallback_credit": [1], "effective_credit": [1],
    "tax_due": [0, 2],
}

# Numeric observations from a separate experimental Acrobat fixture run (see module docstring).
# None means the field was blank (absent), which is not the same as an explicit 0.00.
_RATE_21 = Decimal("0.21")
RECORDED_ACROBAT_OBSERVATIONS = {
    "q1_increase": {
        "rev_q1": Decimal("80100.12"), "rev_q2": Decimal("20000.00"), "cogs": Decimal("40000.12"),
        "fallback_credit": Decimal("0.00"), "tax_rate": _RATE_21,
        "net_income": Decimal("60100.00"), "effective_credit": Decimal("0.00"),
        "tax_due": Decimal("12621.00"),
    },
    "loss_blank_credit": {
        "rev_q1": Decimal("1000.00"), "rev_q2": Decimal("0.00"), "cogs": Decimal("2000.00"),
        "fallback_credit": None, "tax_rate": _RATE_21,
        "net_income": Decimal("-1000.00"), "effective_credit": Decimal("500.00"),
        "tax_due": Decimal("-710.00"),
    },
    "half_up_tie": {
        "rev_q1": Decimal("100.50"), "rev_q2": Decimal("0.00"), "cogs": Decimal("0.00"),
        "fallback_credit": Decimal("0.00"), "tax_rate": _RATE_21,
        "net_income": Decimal("100.50"), "effective_credit": Decimal("0.00"),
        "tax_due": Decimal("21.11"),
    },
}


# ---------------------------------------------------------------------------
# Expectation model (independent of production)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Cell:
    value: Decimal | None            # saved numeric value; None means blank
    display: str | None              # exact saved /V text; None skips the literal check
    calc_value: Decimal | None = None    # formula result kept in /LedgerCalc (calculated fields)
    calc_display: str | None = None
    overridden: bool | None = None       # None for non-calculated fields


def inp(value: str | None, display: str) -> Cell:
    return Cell(None if value is None else Decimal(value), display)


def calc(value: str, display: str, *, formula: str | None = None, formula_display: str | None = None,
         overridden: bool = False) -> Cell:
    return Cell(Decimal(value), display, Decimal(formula or value), formula_display or display, overridden)


RATE = Cell(Decimal("0.21"), None)


def _reference_tax_due(q1: str, q2: str, cogs: str, credit: str | None, *, rounding=ROUND_HALF_UP) -> Decimal:
    """Test-local model: ROUND(net * 21% - credit, 2); a blank credit falls back to 500."""
    net = Decimal(q1) + Decimal(q2) - Decimal(cogs)
    effective = Decimal("500") if credit is None else Decimal(credit)
    return (net * Decimal("0.21") - effective).quantize(Decimal("0.01"), rounding=rounding)


def _parse_display(text: str) -> Decimal | None:
    """Independent reader for the display strings these formats write."""
    s = text.strip()
    if s == "":
        return None
    negative = s.startswith("(") and s.endswith(")")
    if negative:
        s = s[1:-1]
    if s.startswith("-"):
        negative, s = (not negative), s[1:]
    percent = s.endswith("%")
    s = s.rstrip("%").replace("$", "").replace(",", "")
    number = Decimal(s)
    if percent:
        number /= Decimal(100)
    return -number if negative else number


@dataclass(frozen=True)
class Scenario:
    id: str
    fills: dict
    state: dict
    tax_inputs: tuple  # (q1, q2, cogs, credit or None) for the reference model


S_LOSS_BLANK = Scenario(
    "loss_blank_credit",
    {"rev_q1": "1000", "rev_q2": "0", "cogs": "2000"},
    {
        "rev_q1": inp("1000.00", "$1,000.00"), "rev_q2": inp("0.00", "$0.00"),
        "cogs": inp("2000.00", "$2,000.00"), "fallback_credit": inp(None, ""), "tax_rate": RATE,
        "net_income": calc("-1000.00", "($1,000.00)"),
        "effective_credit": calc("500.00", "$500.00"),
        "tax_due": calc("-710.00", "($710.00)"),
    },
    ("1000", "0", "2000", None),
)
S_LOSS_EXPLICIT_500 = Scenario(
    "loss_explicit_500",
    {"rev_q1": "1000", "rev_q2": "0", "cogs": "2000", "fallback_credit": "500"},
    {
        "rev_q1": inp("1000.00", "$1,000.00"), "rev_q2": inp("0.00", "$0.00"),
        "cogs": inp("2000.00", "$2,000.00"), "fallback_credit": inp("500.00", "$500.00"), "tax_rate": RATE,
        "net_income": calc("-1000.00", "($1,000.00)"),
        "effective_credit": calc("500.00", "$500.00"),
        "tax_due": calc("-710.00", "($710.00)"),
    },
    ("1000", "0", "2000", "500"),
)
S_LOSS_EXPLICIT_ZERO = Scenario(
    "loss_explicit_zero",
    {"rev_q1": "1000", "rev_q2": "0", "cogs": "2000", "fallback_credit": "0"},
    {
        "rev_q1": inp("1000.00", "$1,000.00"), "rev_q2": inp("0.00", "$0.00"),
        "cogs": inp("2000.00", "$2,000.00"), "fallback_credit": inp("0.00", "$0.00"), "tax_rate": RATE,
        "net_income": calc("-1000.00", "($1,000.00)"),
        "effective_credit": calc("0.00", "$0.00"),
        "tax_due": calc("-210.00", "($210.00)"),
    },
    ("1000", "0", "2000", "0"),
)
S_HALF_UP_TIE = Scenario(
    "half_up_tie",
    {"rev_q1": "100.50", "rev_q2": "0", "cogs": "0", "fallback_credit": "0"},
    {
        "rev_q1": inp("100.50", "$100.50"), "rev_q2": inp("0.00", "$0.00"),
        "cogs": inp("0.00", "$0.00"), "fallback_credit": inp("0.00", "$0.00"), "tax_rate": RATE,
        "net_income": calc("100.50", "$100.50"),
        "effective_credit": calc("0.00", "$0.00"),
        "tax_due": calc("21.11", "$21.11"),   # 100.50 * 0.21 = 21.105 exactly, half up gives 21.11
    },
    ("100.50", "0", "0", "0"),
)
SCENARIOS = [S_LOSS_BLANK, S_LOSS_EXPLICIT_500, S_LOSS_EXPLICIT_ZERO, S_HALF_UP_TIE]

# Chain: 60000 net baseline, then +100 revenue, then credit cleared back to blank.
STATE_60000 = {
    "rev_q1": inp("80000.12", "$80,000.12"), "rev_q2": inp("20000.00", "$20,000.00"),
    "cogs": inp("40000.12", "$40,000.12"), "fallback_credit": inp("0.00", "$0.00"), "tax_rate": RATE,
    "net_income": calc("60000.00", "$60,000.00"),
    "effective_credit": calc("0.00", "$0.00"),
    "tax_due": calc("12600.00", "$12,600.00"),
}
STATE_60100 = {
    **STATE_60000,
    "rev_q2": inp("20100.00", "$20,100.00"),
    "net_income": calc("60100.00", "$60,100.00"),
    "tax_due": calc("12621.00", "$12,621.00"),
}
STATE_Q1_INCREASE = {
    **STATE_60000,
    "rev_q1": inp("80100.12", "$80,100.12"),
    "net_income": calc("60100.00", "$60,100.00"),
    "tax_due": calc("12621.00", "$12,621.00"),
}
STATE_60100_BLANK_CREDIT = {
    **STATE_60100,
    "fallback_credit": inp(None, ""),
    "effective_credit": calc("500.00", "$500.00"),
    "tax_due": calc("12121.00", "$12,121.00"),
}
STATE_OVERRIDE = {
    **STATE_60100,
    "net_income": calc("50000.00", "$50,000.00", formula="60100.00", formula_display="$60,100.00", overridden=True),
    "tax_due": calc("10500.00", "$10,500.00"),
}
STATE_OVERRIDE_CREDIT_500 = {
    **STATE_OVERRIDE,
    "fallback_credit": inp("500.00", "$500.00"),
    "effective_credit": calc("500.00", "$500.00"),
    "tax_due": calc("10000.00", "$10,000.00"),
}
STATE_RESET_CREDIT_500 = {
    **STATE_60100,
    "fallback_credit": inp("500.00", "$500.00"),
    "effective_credit": calc("500.00", "$500.00"),
    "tax_due": calc("12121.00", "$12,121.00"),
}


# ---------------------------------------------------------------------------
# Independent PDF readback (pypdf + pikepdf, no production parser)
# ---------------------------------------------------------------------------

@dataclass
class SavedField:
    v: str
    pypdf_v: str
    ap: list
    pages: list
    aa_events: list


@dataclass
class Readback:
    fields: dict
    meta_fields: dict
    need_appearances: bool


def _ap_text(widget) -> str:
    ap = widget.get(Name("/AP"))
    normal = ap.get(Name("/N")) if ap is not None else None
    if not isinstance(normal, pikepdf.Stream):
        raise AssertionError("widget has no normal appearance stream")
    parts: list = []
    for instruction in pikepdf.parse_content_stream(normal):
        operator = str(instruction.operator)
        if operator == "Tj":
            parts.append(str(instruction.operands[0]))
        elif operator == "TJ":
            parts.extend(str(item) for item in instruction.operands[0] if isinstance(item, pikepdf.String))
        elif operator in ("'", '"'):
            parts.append(str(instruction.operands[-1]))
    return "".join(parts)


def _readback(path: Path) -> Readback:
    py_fields = pypdf.PdfReader(str(path)).get_fields() or {}
    with pikepdf.open(path) as pdf:
        acro = pdf.Root.AcroForm
        annot_page: dict = {}
        for index, page in enumerate(pdf.pages):
            for annot in page.obj.get(Name("/Annots"), []):
                annot_page[tuple(annot.objgen)] = index
        fields: dict = {}
        for field in acro.Fields:
            if Name("/T") not in field:
                continue
            name = str(field.get(Name("/T")))
            kids = list(field.Kids) if Name("/Kids") in field else [field]
            value = field.get(Name("/V"))
            py_value = (py_fields.get(name) or {}).get("/V")
            events: list = []
            for obj in (field, *kids):
                aa = obj.get(Name("/AA"))
                if isinstance(aa, pikepdf.Dictionary):
                    events.extend(str(key) for key in aa.keys())
            fields[name] = SavedField(
                v="" if value is None else str(value),
                pypdf_v="" if py_value is None else str(py_value),
                ap=[_ap_text(w) for w in kids],
                pages=[annot_page[tuple(w.objgen)] for w in kids],
                aa_events=events,
            )
        raw_meta = acro.get(Name("/LedgerCalc"))
        meta = json.loads(str(raw_meta)) if raw_meta is not None else {}
        return Readback(fields, dict(meta.get("fields") or {}), bool(acro.get(Name("/NeedAppearances"), False)))


def _verify_saved(path: Path, expected: dict) -> None:
    """Saved numeric AND displayed result, for parents, widgets and the calculated metadata."""
    rb = _readback(path)
    assert rb.need_appearances is False
    for name, cell in expected.items():
        saved = rb.fields[name]
        assert saved.pypdf_v == saved.v, f"{name}: pypdf /V disagrees with pikepdf /V"
        assert saved.ap == [saved.ap[0]] * len(saved.ap), f"{name}: widgets show different text {saved.ap}"
        # /V holds the plain number Acrobat's own functions can read; the widget shows it formatted.
        assert not set(saved.v) & set("$,%()"), f"{name}: /V {saved.v!r} is not a plain number"
        assert _parse_display(saved.ap[0]) == cell.value, f"{name}: widget shows {saved.ap[0]!r}, not {cell.value}"
        assert saved.pages == WIDGET_PAGES[name], f"{name}: widget pages {saved.pages}"
        if cell.display is not None:
            assert saved.ap[0] == cell.display, f"{name}: displayed {saved.ap[0]!r} != {cell.display!r}"
        assert _parse_display(saved.v) == cell.value, f"{name}: saved numeric {saved.v!r} != {cell.value}"
        if name in CALC_NAMES:
            entry = rb.meta_fields[name]
            assert entry["overridden"] is cell.overridden, f"{name}: overridden flag {entry['overridden']!r}"
            assert entry["calculated_value"] == cell.calc_display
            assert _parse_display(entry["calculated_value"]) == cell.calc_value
            assert "saved_c_action" not in entry
    # Structural only: no calculate script anywhere, so nothing external recomputes the chain.
    for name, saved in rb.fields.items():
        assert "/C" not in saved.aa_events, f"{name}: unexpected /AA /C {saved.aa_events}"


def _verify_recompute_is_stable(path: Path, expected: dict) -> None:
    """Recomputing the reopened file must reproduce exactly what was saved."""
    digest = sha256(path.read_bytes()).hexdigest()
    preview = form_calc_preview({"path": str(path), "source_sha256": digest})
    assert preview["order"] == CALC_ORDER
    assert [row["name"] for row in preview["recalculated"]] == CALC_ORDER
    for row in preview["recalculated"]:
        cell = expected[row["name"]]
        assert row["after"] == cell.display
        assert row["calculated_value"] == cell.calc_display
        assert row["overridden"] is cell.overridden
        assert row["dependencies"] == CALC_DEPENDENCIES[row["name"]]
        assert row["changed"] is False, f"{row['name']}: recompute on reopen changed the saved value"


# ---------------------------------------------------------------------------
# Public API drivers
# ---------------------------------------------------------------------------

def _field_ids(path: Path) -> dict:
    ids: dict = {}
    page_count = len(pypdf.PdfReader(str(path)).pages)
    for page_index in range(page_count):
        for field in form_fields({"path": str(path), "page_index": page_index})["fields"]:
            ids.setdefault(field["name"], (page_index, field["id"]))
    return ids


def _fill(src: Path, out: Path, fills: dict, expected: dict, *, overrides=None, resets=None) -> Path:
    before = src.read_bytes()
    digest = sha256(before).hexdigest()
    ids = _field_ids(src)
    command: dict = {
        "path": str(src), "source_sha256": digest,
        "changes": [{"page_index": ids[n][0], "field_id": ids[n][1], "value": v} for n, v in fills.items()],
    }
    if overrides is not None:
        command["overrides"] = dict(overrides)
    if resets is not None:
        command["reset_overrides"] = list(resets)
    preview = form_batch_preview(command)
    assert not out.exists(), "preview must not publish an output"
    applied = form_batch_apply({**command, "preview_id": preview["preview_id"], "output_path": str(out)})
    assert src.read_bytes() == before, "fill mutated its input PDF"
    assert applied["source_sha256"] == digest
    assert applied["output_sha256"] == sha256(out.read_bytes()).hexdigest()
    for result in (preview, applied):
        assert [row["name"] for row in result["recalculated"]] == CALC_ORDER
        for row in result["recalculated"]:
            cell = expected[row["name"]]
            assert row["after"] == cell.display
            assert row["calculated_value"] == cell.calc_display
            assert row["overridden"] is cell.overridden
    _verify_saved(out, expected)
    _verify_recompute_is_stable(out, expected)
    return out


# ---------------------------------------------------------------------------
# Fixture: real corpus, real author preview/apply
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def authored(tmp_path_factory):
    root = tmp_path_factory.mktemp("tax_roundtrip")
    manifest = generate_corpus(root)
    case = next(c for c in manifest["cases"] if c["id"] == CASE_ID)
    source = root / "corpus" / case["source_pdf"]
    original_bytes = source.read_bytes()
    original_sha = sha256(original_bytes).hexdigest()
    assert original_sha == case["source_sha256"]
    fields = copy.deepcopy(case["author_fields"])
    target = root / "authored" / "tax_return_3page_authored.pdf"
    target.parent.mkdir()
    command = {"path": str(source), "expected_sha256": original_sha, "preview_page_number": 1,
               "tab_order_mode": case.get("tab_order_mode", "explicit"), "fields": fields}
    preview = form_author_preview(command)
    form_author_apply({**command, "preview_id": preview["preview_id"], "output_path": str(target)})
    assert source.read_bytes() == original_bytes, "author mutated the original fixture"
    return {"source": source, "source_sha": original_sha, "case": case, "path": target,
            "bytes": target.read_bytes(), "root": root}


@pytest.fixture(autouse=True)
def _authored_base_untouched(request):
    yield
    if "authored" in request.fixturenames:
        base = request.getfixturevalue("authored")
        assert base["path"].read_bytes() == base["bytes"], "a test mutated the shared authored PDF"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_fixture_contract_and_blank_authored_base(authored):
    by_name = {f["name"]: f for f in authored["case"]["author_fields"]}
    assert by_name["net_income"]["calculation"]["expression"] == "SUM(rev_q1, rev_q2) - cogs"
    assert by_name["effective_credit"]["calculation"] == {"op": "if_blank", "field": "fallback_credit", "else_value": "500"}
    assert by_name["tax_due"]["calculation"]["expression"] == "ROUND(net_income * tax_rate - effective_credit, 2)"
    assert by_name["tax_due"]["allow_override"] is False
    assert by_name["net_income"]["allow_override"] is True
    assert by_name["tax_rate"]["default_value"] == "0.21"
    assert "rounding" not in by_name["tax_due"]["format"] and "rounding" not in by_name["tax_due"]["calculation"]

    rb = _readback(authored["path"])
    for name in ("rev_q1", "rev_q2", "cogs", "fallback_credit"):
        assert rb.fields[name].v == "", f"{name} must start blank"
        assert rb.fields[name].pages == WIDGET_PAGES[name]
    assert _parse_display(rb.fields["tax_rate"].v) == Decimal("0.21")
    assert rb.fields["tax_due"].pages == WIDGET_PAGES["tax_due"]
    for name, saved in rb.fields.items():
        assert "/C" not in saved.aa_events
    preview = form_calc_preview({"path": str(authored["path"]), "source_sha256": sha256(authored["bytes"]).hexdigest()})
    assert preview["order"] == CALC_ORDER
    assert [(r["name"], r["dependencies"]) for r in preview["recalculated"]] == list(CALC_DEPENDENCIES.items())


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_scenarios_from_authored_base(authored, tmp_path, scenario):
    q1, q2, cogs, credit = scenario.tax_inputs
    assert scenario.state["tax_due"].value == _reference_tax_due(q1, q2, cogs, credit)
    _fill(authored["path"], tmp_path / f"{scenario.id}.pdf", scenario.fills, scenario.state)


def test_half_up_tie_is_a_real_tie():
    assert _reference_tax_due("100.50", "0", "0", "0", rounding=ROUND_HALF_UP) == Decimal("21.11")
    assert _reference_tax_due("100.50", "0", "0", "0", rounding=ROUND_HALF_EVEN) == Decimal("21.10")
    assert _reference_tax_due("1000", "0", "2000", None) == Decimal("-710.00")
    assert _reference_tax_due("1000", "0", "2000", "500") == Decimal("-710.00")
    assert _reference_tax_due("1000", "0", "2000", "0") == Decimal("-210.00")
    assert _reference_tax_due("80000.12", "20000.00", "40000.12", "0") == Decimal("12600.00")
    assert _reference_tax_due("80000.12", "20100.00", "40000.12", "0") == Decimal("12621.00")


def test_blank_credit_falls_back_but_explicit_zero_does_not(authored, tmp_path):
    taxes = {}
    credits = {}
    for scenario in (S_LOSS_BLANK, S_LOSS_EXPLICIT_500, S_LOSS_EXPLICIT_ZERO):
        out = _fill(authored["path"], tmp_path / f"{scenario.id}.pdf", scenario.fills, scenario.state)
        rb = _readback(out)
        taxes[scenario.id] = _parse_display(rb.fields["tax_due"].v)
        credits[scenario.id] = _parse_display(rb.fields["effective_credit"].v)
    assert credits == {"loss_blank_credit": Decimal("500.00"), "loss_explicit_500": Decimal("500.00"),
                       "loss_explicit_zero": Decimal("0.00")}
    assert taxes == {"loss_blank_credit": Decimal("-710.00"), "loss_explicit_500": Decimal("-710.00"),
                     "loss_explicit_zero": Decimal("-210.00")}


def test_revenue_increase_chain_recomputes_from_reopened_state(authored, tmp_path):
    baseline = _fill(authored["path"], tmp_path / "s0.pdf",
                     {"rev_q1": "80000.12", "rev_q2": "20000.00", "cogs": "40000.12", "fallback_credit": "0"},
                     STATE_60000)
    increased = _fill(baseline, tmp_path / "s1.pdf", {"rev_q2": "20100.00"}, STATE_60100)
    assert _parse_display(_readback(increased).fields["tax_due"].v) == Decimal("12621.00")
    # Clearing the explicit zero returns the field to blank, which restores the 500 fallback.
    _fill(increased, tmp_path / "s2.pdf", {"fallback_credit": ""}, STATE_60100_BLANK_CREDIT)


def test_override_persists_across_unrelated_edit_and_reset_restores_formula(authored, tmp_path):
    baseline = _fill(authored["path"], tmp_path / "s0.pdf",
                     {"rev_q1": "80000.12", "rev_q2": "20100.00", "cogs": "40000.12", "fallback_credit": "0"},
                     STATE_60100)
    overridden = _fill(baseline, tmp_path / "o1.pdf", {}, STATE_OVERRIDE, overrides={"net_income": "50000"})
    kept = _fill(overridden, tmp_path / "o2.pdf", {"fallback_credit": "500"}, STATE_OVERRIDE_CREDIT_500)
    _fill(kept, tmp_path / "o3.pdf", {}, STATE_RESET_CREDIT_500, resets=["net_income"])


def test_protected_fields_refuse_without_mutation(authored):
    path = authored["path"]
    digest = sha256(authored["bytes"]).hexdigest()
    ids = _field_ids(path)
    with pytest.raises(FormCopyRefusal, match=r"^FORM_CALC_INVALID_SPEC"):
        form_batch_preview({"path": str(path), "source_sha256": digest, "changes": [],
                            "overrides": {"tax_due": "100"}})
    page_index, field_id = ids["net_income"]
    with pytest.raises(FormCopyRefusal, match=r"^FORM_PROTECTED_FIELD"):
        form_batch_preview({"path": str(path), "source_sha256": digest,
                            "changes": [{"page_index": page_index, "field_id": field_id, "value": "1"}]})
    assert path.read_bytes() == authored["bytes"]


def test_saved_results_equal_recorded_acrobat_observations(authored, tmp_path):
    """Inputs, intermediates and finals by field equal the numeric observations of a separate
    experimental Acrobat fixture run. No claim that Acrobat recalculates on this build."""
    states = {"q1_increase": STATE_Q1_INCREASE, "loss_blank_credit": S_LOSS_BLANK.state,
              "half_up_tie": S_HALF_UP_TIE.state}
    fills = {
        "q1_increase": {"rev_q1": "80100.12", "rev_q2": "20000.00", "cogs": "40000.12", "fallback_credit": "0"},
        "loss_blank_credit": S_LOSS_BLANK.fills,
        "half_up_tie": S_HALF_UP_TIE.fills,
    }
    assert set(states) == set(fills) == set(RECORDED_ACROBAT_OBSERVATIONS)
    for key, recorded in RECORDED_ACROBAT_OBSERVATIONS.items():
        out = _fill(authored["path"], tmp_path / f"{key}.pdf", fills[key], states[key])
        saved = _readback(out).fields
        assert set(recorded) == set(WIDGET_PAGES), key
        produced = {name: _parse_display(saved[name].v) for name in recorded}
        assert produced == recorded, key
        for name, value in recorded.items():
            # Blank (None) is a different stored value from an explicit zero.
            assert (saved[name].v == "") is (value is None), f"{key}.{name}: blank vs zero"
    # Exact quarter allocation: the Q1 increase is not the Q2 increase chain, same net and tax.
    q1 = RECORDED_ACROBAT_OBSERVATIONS["q1_increase"]
    assert (q1["rev_q1"], q1["rev_q2"]) == (Decimal("80100.12"), Decimal("20000.00"))
    assert q1["rev_q1"] + q1["rev_q2"] - q1["cogs"] == q1["net_income"]
    assert _reference_tax_due("80100.12", "20000.00", "40000.12", "0") == q1["tax_due"]
    loss = RECORDED_ACROBAT_OBSERVATIONS["loss_blank_credit"]
    assert loss["fallback_credit"] is None and loss["effective_credit"] == Decimal("500.00")
    assert _reference_tax_due("1000", "0", "2000", None) == loss["tax_due"]
