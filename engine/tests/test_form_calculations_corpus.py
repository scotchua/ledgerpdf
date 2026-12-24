"""Corpus verification for FORM-05 Acrobat-compatible form calculations (FC-1..FC-4)."""

from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
import itertools
import json
from pathlib import Path

import pikepdf
from pikepdf import Dictionary, Name
import pytest

from workpaper_engine.form_author import form_author_preview
from workpaper_engine.form_calc import (
    build_allowlisted_actions,
    describe_acrobat_calc_compatibility,
    evaluate_form,
    is_allowlisted_aa_dict,
    normalize_calc_spec,
    normalize_format_spec,
    parse_numeric,
    topological_calc_order,
)
from workpaper_engine.form_copy import (
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
)

REPO_DIR = Path(__file__).resolve().parents[2]
CORPUS_DIR = REPO_DIR / "docs" / "form-calculations" / "corpus"
MANIFEST_PATH = CORPUS_DIR / "manifest.json"


def _load_manifest() -> dict:
    assert MANIFEST_PATH.is_file(), f"Missing corpus manifest: {MANIFEST_PATH}"
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_fc1_allowlisted_prd_min_max_and_no_script_injection():
    cur2 = normalize_format_spec({"kind": "currency", "decimals": 2})
    # product emits PRD only when blanks count as zero, as they do in Acrobat
    prd_zero = build_allowlisted_actions(
        kind="text",
        fmt=cur2,
        calculation=normalize_calc_spec({"op": "product", "fields": ["qty", "price"], "blank_mode": "zero"}),
        allow_override=False,
        has_ledger_only_dependents=False,
    )
    assert prd_zero["C"] == 'AFSimple_Calculate("PRD", new Array("qty", "price"));'
    prd_skip = build_allowlisted_actions(
        kind="text",
        fmt=cur2,
        calculation=normalize_calc_spec({"op": "product", "fields": ["qty", "price"], "blank_mode": "skip"}),
        allow_override=False,
        has_ledger_only_dependents=False,
    )
    assert "C" not in prd_skip

    # simple MIN / MAX formula with blank_mode='zero' emits MIN / MAX
    min_act = build_allowlisted_actions(
        kind="text",
        fmt=cur2,
        calculation=normalize_calc_spec({"op": "formula", "expression": "MIN(tentative_ded, statutory_cap)", "blank_mode": "zero"}),
        allow_override=False,
        has_ledger_only_dependents=False,
    )
    assert min_act["C"] == 'AFSimple_Calculate("MIN", new Array("tentative_ded", "statutory_cap"));'
    max_act = build_allowlisted_actions(
        kind="text",
        fmt=cur2,
        calculation=normalize_calc_spec({"op": "formula", "expression": "MAX(a, b, c)", "blank_mode": "zero"}),
        allow_override=False,
        has_ledger_only_dependents=False,
    )
    assert max_act["C"] == 'AFSimple_Calculate("MAX", new Array("a", "b", "c"));'

    # Compound formula stays LedgerPDF-only
    compound = build_allowlisted_actions(
        kind="text",
        fmt=cur2,
        calculation=normalize_calc_spec({"op": "formula", "expression": "MIN(a, b) + c", "blank_mode": "zero"}),
        allow_override=False,
        has_ledger_only_dependents=False,
    )
    assert "C" not in compound


@pytest.mark.parametrize("blank_mode", ["zero", "skip", "propagate_blank"])
@pytest.mark.parametrize("fn", ["SUM", "PRD", "MIN", "MAX"])
def test_fc3_an_emitted_calculation_agrees_with_acrobat_when_boxes_are_blank(fn: str, blank_mode: str):
    """Acrobat reads a blank as zero, so a form labeled for Acrobat must agree for every mix of blanks."""
    cur2, int0 = {"kind": "currency", "decimals": 2}, {"kind": "number", "decimals": 0}
    spec = {
        "SUM": {"op": "sum", "fields": ["a", "b"]},
        "PRD": {"op": "product", "fields": ["a", "b"]},
        "MIN": {"op": "formula", "expression": "MIN(a, b)"},
        "MAX": {"op": "formula", "expression": "MAX(a, b)"},
    }[fn]
    labels = set()
    for a, b in itertools.product(("", "3", "-3", "0"), ("", "500.25", "-500.25")):
        fields = [
            {"name": "a", "kind": "text", "format": int0, "value": a},
            {"name": "b", "kind": "text", "format": cur2, "value": b},
            {"name": "total", "kind": "text", "format": cur2, "value": "", "allow_override": False,
             "calculation": {**spec, "blank_mode": blank_mode}},
        ]
        emitted = describe_acrobat_calc_compatibility(fields)[0]["acrobat_recalculates"]
        labels.add(emitted)
        if emitted:
            x, y = Decimal(a or "0"), Decimal(b or "0")
            acrobat = {"SUM": x + y, "PRD": x * y, "MIN": min(x, y), "MAX": max(x, y)}[fn]
            shown = parse_numeric(evaluate_form(fields)["values"]["total"], field="total", currency_symbol="$")
            assert shown == acrobat, (fn, blank_mode, a, b)
    # The label describes the form, so it cannot depend on which boxes happen to be filled in.
    assert labels == {blank_mode == "zero"}


def test_fc2_fc3_corpus_hashes_allowlist_exact_cents_and_checklist_edits(tmp_path: Path):
    manifest = _load_manifest()
    assert len(manifest["forms"]) == 4
    checklist_text = (REPO_DIR / "docs" / "form-calculations" / "ACROBAT-CHECKLIST.md").read_text(encoding="utf-8")

    for form in manifest["forms"]:
        pdf_path = CORPUS_DIR / form["filename"]
        assert pdf_path.is_file(), f"Missing corpus PDF: {pdf_path}"
        assert sha256(pdf_path.read_bytes()).hexdigest() == form["sha256"]
        assert form["filename"] in checklist_text, f"Checklist missing filename {form['filename']}"

        # 1. Zero non-allowlisted JS anywhere; /CO matches /AA /C fields in exact topological order
        with pikepdf.open(pdf_path) as pdf:
            assert "/OpenAction" not in pdf.Root
            names = pdf.Root.get("/Names")
            if isinstance(names, Dictionary):
                assert "/JavaScript" not in names
            # Every indirect object carrying /AA must satisfy the strict allowlist
            for obj in pdf.objects:
                if isinstance(obj, Dictionary) and "/AA" in obj:
                    assert is_allowlisted_aa_dict(obj["/AA"]), f"Non-allowlisted indirect /AA in {form['filename']}"
            acro = pdf.Root["/AcroForm"]
            c_fields_by_name: dict[str, str] = {}
            for field in acro["/Fields"]:
                fname = str(field["/T"])
                if "/AA" in field:
                    assert is_allowlisted_aa_dict(field["/AA"]), f"Non-allowlisted /AA on {form['filename']}:{fname}"
                    if "/C" in field["/AA"]:
                        c_fields_by_name[fname] = str(field["/AA"]["/C"]["/JS"])
            co_names = [str(obj["/T"]) for obj in acro.get("/CO", [])]
            expected_topo = [
                n for n in topological_calc_order(form["fields"]) if n in c_fields_by_name
            ]
            assert co_names == expected_topo, (
                f"/CO order mismatch in {form['filename']}: got {co_names}, expected {expected_topo}"
            )

        # 2. Exact /AA /C match against describe_acrobat_calc_compatibility
        compat_by_name = {c["name"]: c for c in form["acrobat_calculations"]}
        for fname, info in compat_by_name.items():
            assert info["reason"], f"Missing plain-English reason for {form['filename']}:{fname}"
            if info["acrobat_recalculates"]:
                assert info["label"] == "Acrobat & LedgerPDF"
                assert c_fields_by_name.get(fname) == info["action"]
            else:
                assert info["label"] == "LedgerPDF only"
                assert fname not in c_fields_by_name

        # 3. Saved PDF values and recompute-on-reopen agree to the cent (display text AND numeric Decimal)
        listed = form_fields({"path": str(pdf_path), "page_index": 0})
        listed_vals = {f["label"]: f["value"] for f in listed["fields"]}
        id_by_name = {f["label"]: f["id"] for f in listed["fields"]}
        fields_by_name = {f["name"]: f for f in form["fields"]}
        assert set(listed_vals.keys()) == set(fields_by_name.keys())
        for fname, expected_disp in form["expected_display_text"].items():
            assert listed_vals[fname] == expected_disp, (
                f"{form['filename']}:{fname} expected {expected_disp!r}, got {listed_vals[fname]!r}"
            )
            expected_num = form["expected_numeric_values"][fname]
            if expected_num is not None:
                fmt = fields_by_name[fname].get("format") or {}
                actual_num = parse_numeric(
                    listed_vals[fname], field=fname, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True
                )
                assert actual_num == Decimal(expected_num), (
                    f"{form['filename']}:{fname} numeric expected {expected_num!r}, got {actual_num!r}"
                )
        recheck = form_calc_preview({"path": str(pdf_path), "source_sha256": form["sha256"]})
        assert all(not r["changed"] for r in recheck["recalculated"])
        for r in recheck["recalculated"]:
            assert r["after"] == form["expected_display_text"][r["name"]]

        # 4. Checklist single-input edit produces exact expected display text AND numeric Decimals
        edit = form["checklist_edit"]
        assert edit["field"] in checklist_text
        assert edit["new_value"] in checklist_text
        edited_out = tmp_path / f"edited_{form['filename']}"
        changes = [{"page_index": 0, "field_id": id_by_name[edit["field"]], "value": edit["new_value"]}]
        bp = form_batch_preview({
            "path": str(pdf_path),
            "source_sha256": form["sha256"],
            "changes": changes,
            "include_images": False,
        })
        form_batch_apply({
            "path": str(pdf_path),
            "source_sha256": form["sha256"],
            "changes": changes,
            "preview_id": bp["preview_id"],
            "include_images": False,
            "output_path": str(edited_out),
        })
        after_listing = form_fields({"path": str(edited_out), "page_index": 0})
        after_vals = {f["label"]: f["value"] for f in after_listing["fields"]}
        for k, exp_v in edit["expected_after_display"].items():
            assert exp_v in checklist_text, f"Checklist missing expected value {exp_v!r} for {form['filename']}:{k}"
            assert after_vals[k] == exp_v, (
                f"{form['filename']} edit {edit['field']}->{edit['new_value']}: {k} expected {exp_v!r}, got {after_vals[k]!r}"
            )
            exp_num = edit["expected_after_numeric"][k]
            fmt = fields_by_name[k].get("format") or {}
            actual_num = parse_numeric(
                after_vals[k], field=k, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True
            )
            assert actual_num == Decimal(exp_num), (
                f"{form['filename']} numeric after edit: {k} expected {exp_num!r}, got {actual_num!r}"
            )

    # Verify form 04 is explicitly all LedgerPDF-only with zero /AA /C
    form4 = next(f for f in manifest["forms"] if f["filename"].startswith("04_"))
    assert all(not c["acrobat_recalculates"] and c["label"] == "LedgerPDF only" for c in form4["acrobat_calculations"])
    # Verify forms 01, 02, 03 all carry Acrobat-recalculable fields
    for prefix in ("01_", "02_", "03_"):
        fm = next(f for f in manifest["forms"] if f["filename"].startswith(prefix))
        assert all(c["acrobat_recalculates"] and c["label"] == "Acrobat & LedgerPDF" for c in fm["acrobat_calculations"])


def test_fc3_form_author_preview_returns_acrobat_compatibility_labels(tmp_path: Path):
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    bg = tmp_path / "bg.pdf"
    c = canvas.Canvas(str(bg), pagesize=letter)
    c.drawString(72, 720, "Compat label test")
    c.save()
    digest = sha256(bg.read_bytes()).hexdigest()

    prev = form_author_preview({
        "path": str(bg),
        "expected_sha256": digest,
        "preview_page_number": 1,
        "fields": [
            {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.2, 0.2, 0.04],
             "format": {"kind": "currency", "decimals": 2}},
            {"kind": "text", "name": "b", "page_number": 1, "rect": [0.1, 0.3, 0.2, 0.04],
             "format": {"kind": "currency", "decimals": 2}},
            {"kind": "text", "name": "ok_sum", "page_number": 1, "rect": [0.1, 0.4, 0.2, 0.04],
             "format": {"kind": "currency", "decimals": 2}, "allow_override": False,
             "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}},
            {"kind": "text", "name": "diff_only", "page_number": 1, "rect": [0.1, 0.5, 0.2, 0.04],
             "format": {"kind": "currency", "decimals": 2}, "allow_override": False,
             "calculation": {"op": "difference", "minuend": "a", "subtrahends": ["b"], "blank_mode": "zero"}},
        ],
    })
    by_name = {item["name"]: item for item in prev["acrobat_calculations"]}
    assert by_name["ok_sum"]["acrobat_recalculates"] is True
    assert by_name["ok_sum"]["label"] == "Acrobat & LedgerPDF"
    assert by_name["diff_only"]["acrobat_recalculates"] is False
    assert by_name["diff_only"]["label"] == "LedgerPDF only"
    assert "difference" in by_name["diff_only"]["reason"]
    # Also check checklist file exists (FC-4)
    assert (REPO_DIR / "docs" / "form-calculations" / "ACROBAT-CHECKLIST.md").is_file()
