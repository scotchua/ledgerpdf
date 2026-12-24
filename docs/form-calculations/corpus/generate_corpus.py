#!/usr/bin/env python3
"""Generate the checked-in synthetic tax-form calculation corpus (FC-2 / FC-4)."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
import tempfile

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
REPO_DIR = HERE.parents[2]
sys.path.insert(0, str(REPO_DIR / "engine"))

from workpaper_engine.form_author import form_author_apply, form_author_preview  # noqa: E402
from workpaper_engine.form_calc import describe_acrobat_calc_compatibility, parse_numeric  # noqa: E402
from workpaper_engine.form_copy import (  # noqa: E402
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
)


def _numeric_map(values: dict[str, str], fields: list[dict]) -> dict[str, str | None]:
    by_name = {f["name"]: f for f in fields}
    out: dict[str, str | None] = {}
    for name, raw in values.items():
        fmt = (by_name.get(name) or {}).get("format") or {}
        if fmt.get("kind") in ("number", "currency", "percent"):
            parsed = parse_numeric(raw, field=name, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True)
            out[name] = None if parsed is None else str(parsed)
        else:
            out[name] = None
    return out

CUR2 = {"kind": "currency", "decimals": 2, "rounding": "half_up", "thousands_sep": True, "negative_style": "minus"}
CUR2_PARENS = {"kind": "currency", "decimals": 2, "rounding": "half_up", "thousands_sep": True, "negative_style": "parens"}
INT0 = {"kind": "number", "decimals": 0, "rounding": "half_up", "thousands_sep": True, "negative_style": "minus"}
PCT2 = {"kind": "percent", "decimals": 2, "rounding": "half_up", "thousands_sep": True, "negative_style": "minus"}
NUM4 = {"kind": "number", "decimals": 4, "rounding": "half_up", "thousands_sep": False, "negative_style": "minus"}


def _make_background(path: Path, title: str, rows: list[tuple[str, float]]) -> str:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setTitle(title)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 742, title)
    c.setFont("Helvetica", 10)
    c.drawString(72, 724, "Synthetic LedgerPDF FORM-05 corpus fixture — no real taxpayer data.")
    c.setFont("Helvetica", 11)
    for label, top_frac in rows:
        y = 792 * (1 - top_frac) - 12
        c.drawString(72, y, label)
    c.save()
    return sha256(path.read_bytes()).hexdigest()


def _build_pdf(
    out_path: Path,
    title: str,
    labels: list[tuple[str, float]],
    fields: list[dict],
    initial_values: dict[str, str],
) -> dict:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        bg = td_path / "bg.pdf"
        authored = td_path / "authored.pdf"
        bg_sha = _make_background(bg, title, labels)

        prev = form_author_preview({
            "path": str(bg),
            "expected_sha256": bg_sha,
            "preview_page_number": 1,
            "fields": fields,
        })
        applied = form_author_apply({
            "path": str(bg),
            "expected_sha256": bg_sha,
            "preview_page_number": 1,
            "preview_id": prev["preview_id"],
            "fields": fields,
            "output_path": str(authored),
        })
        auth_sha = applied["output_sha256"]

        # Apply any initial values that differ from the authored defaults through form_batch_apply
        if out_path.exists():
            out_path.unlink()
        authored_listing = form_fields({"path": str(authored), "page_index": 0})
        id_by_name = {f["label"]: f["id"] for f in authored_listing["fields"]}
        current_by_name = {f["label"]: f["value"] for f in authored_listing["fields"]}
        by_name = {f["name"]: f for f in fields}
        changes = []
        for name, val in initial_values.items():
            cur = current_by_name.get(name, "")
            if val == cur:
                continue
            fmt = by_name[name].get("format") or {}
            if fmt.get("kind") in ("number", "currency", "percent") and val != "" and cur != "":
                p_val = parse_numeric(val, field=name, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True)
                p_cur = parse_numeric(cur, field=name, currency_symbol=fmt.get("currency_symbol", "$"), allow_extra_frac=True)
                if p_val == p_cur:
                    continue
                if fmt.get("kind") in ("number", "currency", "percent") and val != "":
                    from workpaper_engine.form_calc import format_decimal
                    if format_decimal(p_val, fmt, field=name) == cur:
                        continue
            changes.append({"page_index": 0, "field_id": id_by_name[name], "value": val})
        if changes:
            bp = form_batch_preview({
                "path": str(authored),
                "source_sha256": auth_sha,
                "changes": changes,
                "include_images": False,
            })
            form_batch_apply({
                "path": str(authored),
                "source_sha256": auth_sha,
                "changes": changes,
                "preview_id": bp["preview_id"],
                "include_images": False,
                "output_path": str(out_path),
            })
        else:
            shutil.copy2(authored, out_path)
        out_sha = sha256(out_path.read_bytes()).hexdigest()
        saved_listing = form_fields({"path": str(out_path), "page_index": 0})
        saved_values = {f["label"]: f["value"] for f in saved_listing["fields"]}
        recalc = form_calc_preview({"path": str(out_path), "source_sha256": out_sha})
        assert all(not r["changed"] for r in recalc["recalculated"]), recalc["recalculated"]
        compat = describe_acrobat_calc_compatibility([
            {
                "name": f["name"],
                "kind": f["kind"],
                "format": f.get("format"),
                "date_format": f.get("date_format"),
                "calculation": f.get("calculation"),
                "allow_override": f.get("allow_override", True),
                "overridden": False,
                "value": saved_values.get(f["name"], ""),
            }
            for f in fields
        ])
        return {
            "filename": out_path.name,
            "sha256": out_sha,
            "title": title,
            "fields": fields,
            "initial_values": initial_values,
            "expected_display_text": saved_values,
            "expected_numeric_values": _numeric_map(saved_values, fields),
            "acrobat_calculations": compat,
        }


def main() -> int:
    forms_spec = [
        {
            "filename": "01_schedule_c_chained_sums.pdf",
            "title": "01 - Synthetic Schedule C Chained Sums",
            "labels": [
                ("Wages", 0.14), ("Interest", 0.19), ("Gross Income (SUM)", 0.24),
                ("Rent", 0.31), ("Supplies", 0.36), ("Negative Adjustment", 0.41),
                ("Total Expenses (SUM, parens)", 0.46), ("Optional Adjustment (blank)", 0.51),
                ("Combined Total (SUM chain)", 0.57),
            ],
            "fields": [
                {"kind": "text", "name": "wages", "page_number": 1, "rect": [0.46, 0.135, 0.28, 0.03], "format": CUR2, "default_value": "50000.00"},
                {"kind": "text", "name": "interest", "page_number": 1, "rect": [0.46, 0.185, 0.28, 0.03], "format": CUR2, "default_value": "1250.75"},
                {"kind": "text", "name": "gross_income", "page_number": 1, "rect": [0.46, 0.235, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "sum", "fields": ["wages", "interest"], "blank_mode": "zero"}},
                {"kind": "text", "name": "rent", "page_number": 1, "rect": [0.46, 0.305, 0.28, 0.03], "format": CUR2, "default_value": "-1200.00"},
                {"kind": "text", "name": "supplies", "page_number": 1, "rect": [0.46, 0.355, 0.28, 0.03], "format": CUR2, "default_value": "-345.50"},
                {"kind": "text", "name": "neg_adj", "page_number": 1, "rect": [0.46, 0.405, 0.28, 0.03], "format": CUR2, "default_value": "-250.00"},
                {"kind": "text", "name": "total_expenses", "page_number": 1, "rect": [0.46, 0.455, 0.28, 0.03], "format": CUR2_PARENS, "read_only": True, "allow_override": False,
                 "calculation": {"op": "sum", "fields": ["rent", "supplies", "neg_adj"], "blank_mode": "zero"}},
                {"kind": "text", "name": "opt_credit", "page_number": 1, "rect": [0.46, 0.505, 0.28, 0.03], "format": CUR2},
                {"kind": "text", "name": "combined_total", "page_number": 1, "rect": [0.46, 0.565, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "sum", "fields": ["gross_income", "total_expenses", "opt_credit"], "blank_mode": "zero"}},
            ],
            "initial_values": {
                "wages": "50000.00", "interest": "1250.75", "rent": "-1200.00",
                "supplies": "-345.50", "neg_adj": "-250.00", "opt_credit": "",
            },
            "checklist_edit": {
                "field": "wages",
                "new_value": "51000.00",
                "expected_after_display": {
                    "gross_income": "$52,250.75",
                    "total_expenses": "($1,795.50)",
                    "combined_total": "$50,455.25",
                },
                "expected_after_numeric": {
                    "gross_income": "52250.75",
                    "total_expenses": "-1795.50",
                    "combined_total": "50455.25",
                },
            },
        },
        {
            "filename": "02_invoice_exact_product_and_total.pdf",
            "title": "02 - Synthetic Invoice Exact Product & Total",
            "labels": [
                ("Line 1 Quantity (integer)", 0.14), ("Line 1 Unit Price", 0.19), ("Line 1 Total (PRD)", 0.24),
                ("Line 2 Quantity (credit)", 0.32), ("Line 2 Unit Price", 0.37), ("Line 2 Total (PRD, parens)", 0.42),
                ("Invoice Total (SUM chain)", 0.50),
            ],
            "fields": [
                {"kind": "text", "name": "qty_1", "page_number": 1, "rect": [0.46, 0.135, 0.28, 0.03], "format": INT0, "default_value": "12"},
                {"kind": "text", "name": "price_1", "page_number": 1, "rect": [0.46, 0.185, 0.28, 0.03], "format": CUR2, "default_value": "149.95"},
                {"kind": "text", "name": "line1_total", "page_number": 1, "rect": [0.46, 0.235, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "product", "fields": ["qty_1", "price_1"], "blank_mode": "skip"}},
                {"kind": "text", "name": "qty_2", "page_number": 1, "rect": [0.46, 0.315, 0.28, 0.03], "format": INT0, "default_value": "-2"},
                {"kind": "text", "name": "price_2", "page_number": 1, "rect": [0.46, 0.365, 0.28, 0.03], "format": CUR2, "default_value": "62.75"},
                {"kind": "text", "name": "line2_total", "page_number": 1, "rect": [0.46, 0.415, 0.28, 0.03], "format": CUR2_PARENS, "read_only": True, "allow_override": False,
                 "calculation": {"op": "product", "fields": ["qty_2", "price_2"], "blank_mode": "skip"}},
                {"kind": "text", "name": "invoice_total", "page_number": 1, "rect": [0.46, 0.495, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "sum", "fields": ["line1_total", "line2_total"], "blank_mode": "zero"}},
            ],
            "initial_values": {
                "qty_1": "12", "price_1": "149.95", "qty_2": "-2", "price_2": "62.75",
            },
            "checklist_edit": {
                "field": "qty_1",
                "new_value": "15",
                "expected_after_display": {
                    "line1_total": "$2,249.25",
                    "line2_total": "($125.50)",
                    "invoice_total": "$2,123.75",
                },
                "expected_after_numeric": {
                    "line1_total": "2249.25",
                    "line2_total": "-125.50",
                    "invoice_total": "2123.75",
                },
            },
        },
        {
            "filename": "03_percent_rounding_and_cap.pdf",
            "title": "03 - Synthetic Percent, Rounding & MIN Cap",
            "labels": [
                ("Tax Rate (%)", 0.14), ("Prior Year Change (%)", 0.19), ("Zero Adjustment (%)", 0.24),
                ("Tentative Deduction", 0.32), ("Statutory Cap", 0.37),
                ("Allowed Deduction (MIN)", 0.42),
                ("Base Amount", 0.50), ("Carryover (blank)", 0.55), ("Deduction Total (SUM)", 0.60),
            ],
            "fields": [
                {"kind": "text", "name": "tax_rate", "page_number": 1, "rect": [0.46, 0.135, 0.28, 0.03], "format": PCT2, "default_value": "21.00%"},
                {"kind": "text", "name": "yoy_change", "page_number": 1, "rect": [0.46, 0.185, 0.28, 0.03], "format": PCT2, "default_value": "-5.25%"},
                {"kind": "text", "name": "zero_pct", "page_number": 1, "rect": [0.46, 0.235, 0.28, 0.03], "format": PCT2, "default_value": "0.00%"},
                {"kind": "text", "name": "tentative_ded", "page_number": 1, "rect": [0.46, 0.315, 0.28, 0.03], "format": CUR2, "default_value": "18450.56"},
                {"kind": "text", "name": "statutory_cap", "page_number": 1, "rect": [0.46, 0.365, 0.28, 0.03], "format": CUR2, "default_value": "15000.00"},
                {"kind": "text", "name": "allowed_ded", "page_number": 1, "rect": [0.46, 0.415, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "formula", "expression": "MIN(tentative_ded, statutory_cap)", "blank_mode": "skip"}},
                {"kind": "text", "name": "base_amt", "page_number": 1, "rect": [0.46, 0.495, 0.28, 0.03], "format": CUR2, "default_value": "100.55"},
                {"kind": "text", "name": "carryover", "page_number": 1, "rect": [0.46, 0.545, 0.28, 0.03], "format": CUR2},
                {"kind": "text", "name": "ded_total", "page_number": 1, "rect": [0.46, 0.595, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "sum", "fields": ["allowed_ded", "base_amt", "carryover"], "blank_mode": "zero"}},
            ],
            "initial_values": {
                "tax_rate": "21.00%", "yoy_change": "-5.25%", "zero_pct": "0.00%",
                "tentative_ded": "18450.555", "statutory_cap": "15000.00",
                "base_amt": "100.554", "carryover": "",
            },
            "checklist_edit": {
                "field": "tentative_ded",
                "new_value": "12000.00",
                "expected_after_display": {
                    "allowed_ded": "$12,000.00",
                    "ded_total": "$12,100.55",
                },
                "expected_after_numeric": {
                    "allowed_ded": "12000.00",
                    "ded_total": "12100.55",
                },
            },
        },
        {
            "filename": "04_ledgerpdf_only_tax_worksheet.pdf",
            "title": "04 - Synthetic LedgerPDF-Only Tax Worksheet",
            "labels": [
                ("Gross Income", 0.14), ("Total Deductions", 0.19),
                ("Net Income (DIFF - LedgerPDF only)", 0.24),
                ("Tax Rate (4 decimals)", 0.31),
                ("Tax Due (frac PRD - LedgerPDF only)", 0.36),
                ("Effective Rate (PCT - LedgerPDF only)", 0.41),
                ("Optional Credit (blank)", 0.48),
                ("Effective Credit (IF_BLANK - LedgerPDF only)", 0.53),
            ],
            "fields": [
                {"kind": "text", "name": "gross_income", "page_number": 1, "rect": [0.48, 0.135, 0.28, 0.03], "format": CUR2, "default_value": "100000.00"},
                {"kind": "text", "name": "total_ded", "page_number": 1, "rect": [0.48, 0.185, 0.28, 0.03], "format": CUR2, "default_value": "25000.00"},
                {"kind": "text", "name": "net_income", "page_number": 1, "rect": [0.48, 0.235, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "difference", "minuend": "gross_income", "subtrahends": ["total_ded"], "blank_mode": "zero"}},
                {"kind": "text", "name": "tax_rate", "page_number": 1, "rect": [0.48, 0.305, 0.28, 0.03], "format": NUM4, "default_value": "0.2100"},
                {"kind": "text", "name": "tax_due", "page_number": 1, "rect": [0.48, 0.355, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "product", "fields": ["net_income", "tax_rate"], "blank_mode": "skip"}},
                {"kind": "text", "name": "eff_rate", "page_number": 1, "rect": [0.48, 0.405, 0.28, 0.03], "format": PCT2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "percent", "numerator": "tax_due", "denominator": "gross_income", "blank_mode": "zero"}},
                {"kind": "text", "name": "opt_credit", "page_number": 1, "rect": [0.48, 0.475, 0.28, 0.03], "format": CUR2},
                {"kind": "text", "name": "eff_credit", "page_number": 1, "rect": [0.48, 0.525, 0.28, 0.03], "format": CUR2, "read_only": True, "allow_override": False,
                 "calculation": {"op": "if_blank", "field": "opt_credit", "else_value": "500.00"}},
            ],
            "initial_values": {
                "gross_income": "100000.00", "total_ded": "25000.00",
                "tax_rate": "0.2100", "opt_credit": "",
            },
            "checklist_edit": {
                "field": "gross_income",
                "new_value": "120000.00",
                "expected_after_display": {
                    "net_income": "$95,000.00",
                    "tax_due": "$19,950.00",
                    "eff_rate": "16.63%",
                    "eff_credit": "$500.00",
                },
                "expected_after_numeric": {
                    "net_income": "95000.00",
                    "tax_due": "19950.00",
                    "eff_rate": "0.1663",
                    "eff_credit": "500.00",
                },
            },
        },
    ]

    entries = []
    for spec in forms_spec:
        out_path = HERE / spec["filename"]
        entry = _build_pdf(
            out_path,
            spec["title"],
            spec["labels"],
            spec["fields"],
            spec["initial_values"],
        )
        entry["checklist_edit"] = spec["checklist_edit"]
        entries.append(entry)
        print(f"Generated {spec['filename']} ({entry['sha256'][:12]}...)")

    manifest = {
        "version": 1,
        "description": "Synthetic FORM-05 Acrobat calculation & LedgerPDF parity corpus.",
        "forms": entries,
    }
    (HERE / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
