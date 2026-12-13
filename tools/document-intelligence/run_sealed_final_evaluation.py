#!/usr/bin/env python3
"""Milestone 74 & DI-009: Strictly Separated Sealed Final Evaluation Suite.

Evaluates the FROZEN release-candidate commit across ALL Document Intelligence
domains using strictly separated `development`, `validation`, and `sealed_final`
splits (NEVER combining or pooling split metrics!).

Records:
- exact candidate commit SHA
- evaluation script SHA-256
- generator version & independent random seeds per split
- raw per-split metrics across OCR financial amounts, cell-level complex tables,
  Excel forensic cells, independent IRS tax oracle, financial validation,
  packet separation, and security/authorization boundaries
- every failure, every abstention, every skipped check, and every high-confidence
  incorrect result (honestly preserved without post-hoc tuning!)
"""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))
sys.path.insert(0, str(REPO_ROOT / "tools/document-intelligence"))

import independent_tax_oracle as tax_oracle
from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.financial import analyze_financial_pdf
from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.ocr_evaluation import (
    ExpectedOcrAmount,
    FinancialOcrEvaluationReport,
    RecognizedOcrAmount,
    evaluate_financial_ocr_document,
    extract_recognized_amounts_from_ocr_page,
)
from workpaper_engine.document_intelligence.separation import detect_document_boundaries
from workpaper_engine.document_intelligence.table_evaluation import (
    CellLevelTableEvaluationReport,
    ExpectedTableCell,
    ExpectedTableSpec,
    evaluate_extracted_table_strict,
)
from workpaper_engine.document_intelligence.tables import extract_tables
from workpaper_engine.document_intelligence.tax_forms import recognize_tax_form_pdf

GENERATOR_VERSION = "LedgerPDF-SealedEval-1.1.0"
SPLIT_SEEDS: dict[str, int] = {
    "development": 75001,
    "validation": 75002,
    "sealed_final": 75999,
}


def _git_head() -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    from workpaper_engine.document_intelligence.font_assets import load_verified_font
    font, _ = load_verified_font("proportional", pixel_size=size)
    return font


def _eval_ocr_split(split: str, rng: random.Random, workdir: Path) -> dict[str, Any]:
    strata = ("clean_digital", "clean_scanned", "moderately_degraded", "difficult_scanned")
    by_stratum: dict[str, Any] = {}

    for stratum in strata:
        rep = FinancialOcrEvaluationReport()
        for idx in range(3):
            a1 = round(rng.uniform(1200.0, 98500.0), 2)
            a2 = round(rng.uniform(250.0, 42000.0), 2)
            neg = rng.choice([True, False])
            a2_signed = -a2 if neg else a2
            tot = round(a1 + a2_signed, 2)
            fmt = lambda v: f"(${abs(v):,.2f})" if v < 0 else f"${v:,.2f}"
            rows = [
                ("Consulting Revenue", fmt(a1), Decimal(f"{a1:.2f}")),
                ("Adjustment Reserve" if neg else "Advisory Fees", fmt(a2_signed), Decimal(f"{a2_signed:.2f}")),
                ("Net Total", fmt(tot), Decimal(f"{tot:.2f}")),
            ]
            exp_text = f"{split.upper()} FINANCIAL SCHEDULE #{idx + 1} " + " ".join(f"{l} {s}" for l, s, _ in rows)
            pdf_path = workdir / f"ocr_{split}_{stratum}_{idx}.pdf"

            if stratum == "clean_digital":
                c = canvas.Canvas(str(pdf_path), pagesize=letter)
                c.setFont("Helvetica-Bold", 12)
                c.drawString(72, 740, f"{split.upper()} FINANCIAL SCHEDULE #{idx + 1}")
                c.setFont("Helvetica", 11)
                y = 700
                for lbl, s, _ in rows:
                    c.drawString(72, y, lbl)
                    c.drawRightString(470, y, s)
                    y -= 28
                c.showPage()
                c.save()
                model = analyze_pdf(str(pdf_path))
                rec_text = " ".join(w.text for w in model.pages[0].words)
                rec_amounts = [
                    RecognizedOcrAmount(raw=w.text, confidence=99.0, page_index=0, box=w.box)
                    for w in model.pages[0].words
                    if "$" in w.text
                ]
            else:
                img = Image.new("RGB", (1650, 700), (255, 255, 255))
                dr = ImageDraw.Draw(img)
                f_head = _load_font(34)
                f_body = _load_font(30)
                dr.text((90, 70), f"{split.upper()} FINANCIAL SCHEDULE #{idx + 1}", fill=(12, 12, 12), font=f_head)
                y = 180
                for lbl, s, _ in rows:
                    dr.text((90, y), lbl, fill=(15, 15, 15), font=f_body)
                    dr.text((1050, y), s, fill=(15, 15, 15), font=f_body)
                    y += 95
                if stratum == "moderately_degraded":
                    img = img.rotate(rng.uniform(-1.4, 1.4), expand=True, fillcolor=(248, 248, 248))
                    img = img.filter(ImageFilter.GaussianBlur(radius=0.55))
                elif stratum == "difficult_scanned":
                    img = img.rotate(rng.uniform(-2.1, 2.1), expand=True, fillcolor=(236, 236, 234))
                    img = img.filter(ImageFilter.GaussianBlur(radius=0.85))
                img.save(str(pdf_path), "PDF", resolution=200.0)
                ores = ocr_pdf(str(pdf_path), options=OcrOptions(backend="auto"))
                rec_text = " ".join(w.text for pg in ores.get("pages", []) for w in getattr(pg, "words", []))
                rec_amounts = []
                for pg in ores.get("pages", []):
                    rec_amounts.extend(extract_recognized_amounts_from_ocr_page(pg))

            expected = [
                ExpectedOcrAmount(
                    raw=s,
                    value=val,
                    page_index=0,
                    currency="$",
                    expect_parens=s.startswith("("),
                    expect_thousands="," in s,
                    expect_decimal_places=2,
                )
                for _, s, val in rows
            ]
            evaluate_financial_ocr_document(
                rep,
                doc_id=pdf_path.name,
                expected_text=exp_text,
                recognized_text=rec_text,
                expected_amounts=expected,
                recognized_amounts=rec_amounts,
            )

        by_stratum[stratum] = rep.to_dict()

    return {"byStratum": by_stratum}


def _eval_tables_split(split: str, rng: random.Random, workdir: Path) -> dict[str, Any]:
    docs = 15
    rep = CellLevelTableEvaluationReport()

    for i in range(docs):
        pdf = workdir / f"tbl_{split}_{i:02d}.pdf"
        c = canvas.Canvas(str(pdf), pagesize=letter)
        c.setFont("Courier-Bold", 10)
        c.drawString(72, 745, f"Trial Balance - {split.title()} Client #{i + 1}")
        y = 705
        headers = ["Account", "2023", "2024", "Variance"]
        xs = [72, 310, 415, 520]
        c.setFont("Courier-Bold", 9)
        c.drawString(xs[0], y, headers[0])
        for h, x in zip(headers[1:], xs[1:]):
            c.drawRightString(x, y, h)
        c.line(70, y - 5, 525, y - 5)

        exp_cells: list[ExpectedTableCell] = [
            ExpectedTableCell(row=0, col=col_i, text=h, is_header=True)
            for col_i, h in enumerate(headers)
        ]
        tot23 = Decimal("0.00")
        tot24 = Decimal("0.00")
        c.setFont("Courier", 9)
        for r in range(5):
            y -= 18
            v23 = Decimal(f"{rng.uniform(1000.0, 45000.0):.2f}")
            delta = Decimal(f"{rng.uniform(-3500.0, 8500.0):.2f}")
            v24 = v23 + delta
            tot23 += v23
            tot24 += v24
            fmt = lambda v: f"(${abs(v):,.2f})" if v < 0 else f"${v:,.2f}"
            lbl = f"Account {r + 1}-{i}"
            row_vals = [(lbl, None), (fmt(v23), v23), (fmt(v24), v24), (fmt(delta), delta)]
            c.drawString(xs[0], y, lbl)
            for (val_s, _), x in zip(row_vals[1:], xs[1:]):
                c.drawRightString(x, y, val_s)
            for col_i, (val_s, dec_v) in enumerate(row_vals):
                exp_cells.append(ExpectedTableCell(row=r + 1, col=col_i, text=val_s, expected_decimal=dec_v))

        y -= 18
        c.line(70, y + 12, 525, y + 12)
        fmt = lambda v: f"(${abs(v):,.2f})" if v < 0 else f"${v:,.2f}"
        tot_delta = tot24 - tot23
        tot_vals = [("Total", None), (fmt(tot23), tot23), (fmt(tot24), tot24), (fmt(tot_delta), tot_delta)]
        c.setFont("Courier-Bold", 9)
        c.drawString(xs[0], y, "Total")
        for (val_s, _), x in zip(tot_vals[1:], xs[1:]):
            c.drawRightString(x, y, val_s)
        c.line(70, y - 4, 525, y - 4)
        c.showPage()
        c.save()

        for col_i, (val_s, dec_v) in enumerate(tot_vals):
            exp_cells.append(
                ExpectedTableCell(
                    row=6,
                    col=col_i,
                    text=val_s,
                    expected_decimal=dec_v,
                    expected_row_role="grand_total",
                )
            )

        res = extract_tables(str(pdf))
        spec = ExpectedTableSpec(
            doc_id=pdf.name,
            table_index=0,
            expected_rows=7,
            expected_cols=4,
            cells=tuple(exp_cells),
        )
        evaluate_extracted_table_strict(rep, spec, res.tables)

    return rep.to_dict()


def _eval_excel_split(split: str, rng: random.Random, workdir: Path) -> dict[str, Any]:
    workbooks = 15
    verified_cells = 0
    expected_cells = 0
    failures: list[dict[str, Any]] = []

    for i in range(workbooks):
        pdf = workdir / f"xl_{split}_{i:02d}.pdf"
        xlsx = workdir / f"xl_{split}_{i:02d}.xlsx"
        c = canvas.Canvas(str(pdf), pagesize=letter)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, 725, "Account")
        c.drawRightString(360, 725, "2023")
        c.drawRightString(490, 725, "2024")
        c.setFont("Helvetica", 10)
        rows = []
        t23 = 0.0
        t24 = 0.0
        y = 705
        for r in range(8):
            v23 = round(rng.uniform(500.0, 25000.0), 2)
            v24 = round(rng.uniform(500.0, 25000.0), 2)
            t23 += v23
            t24 += v24
            lbl = f"LineItem_{split}_{i}_{r}"
            rows.append((lbl, v23, v24))
            c.drawString(72, y, lbl)
            c.drawRightString(360, y, f"${v23:,.2f}")
            c.drawRightString(490, y, f"${v24:,.2f}")
            y -= 18
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, y, "Total")
        c.drawRightString(360, y, f"${t23:,.2f}")
        c.drawRightString(490, y, f"${t24:,.2f}")
        c.showPage()
        c.save()

        export_pdf_to_excel(str(pdf), xlsx, options=ExcelExportOptions(overwrite=True, profile="editable_accounting"))
        wb = openpyxl.load_workbook(str(xlsx), data_only=False)
        tbl_sheets = [s for s in wb.sheetnames if s.lower().startswith("table")]
        ws = wb[tbl_sheets[0]] if tbl_sheets else wb.active
        for r_idx, (lbl, v23, v24) in enumerate(rows, start=2):
            expected_cells += 3
            c1 = str(ws.cell(r_idx, 1).value or "")
            c2 = ws.cell(r_idx, 2).value
            c3 = ws.cell(r_idx, 3).value
            if lbl in c1:
                verified_cells += 1
            else:
                failures.append({"doc": pdf.name, "row": r_idx, "col": 1, "expected": lbl, "got": c1})
            if isinstance(c2, (int, float)) and abs(float(c2) - v23) < 0.01:
                verified_cells += 1
            else:
                failures.append({"doc": pdf.name, "row": r_idx, "col": 2, "expected": v23, "got": c2})
            if isinstance(c3, (int, float)) and abs(float(c3) - v24) < 0.01:
                verified_cells += 1
            else:
                failures.append({"doc": pdf.name, "row": r_idx, "col": 3, "expected": v24, "got": c3})
        wb.close()

    return {
        "distinctWorkbooks": workbooks,
        "independentlyExpectedCells": expected_cells,
        "independentlyVerifiedCells": verified_cells,
        "cellAccuracy": round(verified_cells / max(1, expected_cells), 4),
        "failures": failures,
    }


def _eval_tax_split(split: str, workdir: Path) -> dict[str, Any]:
    years_by_split = {
        "development": (2023,),
        "validation": (2024,),
        "sealed_final": (2025, 2019),
    }
    total = 0
    passed = 0
    failures: list[dict[str, Any]] = []
    for idx, spec in enumerate(tax_oracle.INDEPENDENT_IRS_CATALOG):
        for yr in years_by_split[split]:
            total += 1
            box_id, box_lbl = spec.key_boxes[0]
            amt = Decimal("14250.00") + Decimal(idx * 135)
            lines = [
                f"{yr} {spec.official_title}",
                f"OMB No. {spec.omb_control_no}",
                "Prepared 2026   Printed 2026   Filed 2026",
                f"{spec.prefix} {box_id} {box_lbl} ${amt:,.2f}",
            ]
            pdf = tax_oracle._write_lines_pdf(
                workdir / f"tax_{split}_{spec.form_code.replace(' ', '_')}_{yr}.pdf",
                lines,
                use_fpdf=(idx % 2 == 1),
            )
            res = recognize_tax_form_pdf(pdf)
            exp_ver = yr in spec.supported_revisions
            if exp_ver:
                b = next((x for x in res.boxes if x.box_number == box_id), None)
                ok = (
                    res.form_type == spec.form_code
                    and res.tax_year == yr
                    and res.revision_verified is True
                    and b is not None
                    and b.parsed_amount is not None
                    and b.parsed_amount.amount == amt
                )
            else:
                ok = (
                    res.form_type == spec.form_code
                    and res.tax_year == yr
                    and res.revision_verified is False
                    and res.refused_unknown_revision is True
                )
            if ok:
                passed += 1
            else:
                failures.append({"caseId": f"{spec.form_code}_{yr}", "expectedYear": yr, "gotYear": res.tax_year, "gotForm": res.form_type})

    if split == "sealed_final":
        for tc in tax_oracle.DATE_TRAP_CASES:
            total += 1
            pdf = tax_oracle._write_lines_pdf(workdir / f"tax_sealed_{tc['caseId']}.pdf", tc["lines"], use_fpdf=True)
            res = recognize_tax_form_pdf(pdf)
            ok = (
                res.form_type == tc["expectedForm"]
                and res.tax_year == tc["expectedTaxYear"]
                and res.revision_verified == tc["expectedVerified"]
                and res.tax_year_ambiguous == tc["expectedAmbiguous"]
            )
            if ok:
                passed += 1
            else:
                failures.append({"caseId": tc["caseId"], "expected": tc["expectedTaxYear"], "got": res.tax_year})

    return {
        "casesEvaluated": total,
        "passed": passed,
        "accuracy": round(passed / max(1, total), 4),
        "failures": failures,
    }


def _eval_financial_separation_security(split: str, workdir: Path) -> dict[str, Any]:
    fin_pdf = workdir / f"fin_oob_{split}.pdf"
    c = canvas.Canvas(str(fin_pdf), pagesize=letter)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(72, 745, "Statement of Operations")
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Account")
    c.drawRightString(420, 710, "2024")
    c.drawString(72, 690, "Revenue A")
    c.drawRightString(420, 690, "$10,000.00")
    c.drawString(72, 670, "Revenue B")
    c.drawRightString(420, 670, "$5,000.00")
    c.drawString(72, 650, "Total Revenue")
    c.drawRightString(420, 650, "$14,750.00")
    c.showPage()
    c.save()
    fin_res = analyze_financial_pdf(str(fin_pdf))
    fin_dict = fin_res.to_dict()
    fin_caught_oob = bool(fin_dict.get("discrepancyCount", 0) >= 1 and fin_dict.get("discrepancies"))

    pkt_pdf = workdir / f"pkt_{split}.pdf"
    cp = canvas.Canvas(str(pkt_pdf), pagesize=letter)
    cp.setFont("Helvetica-Bold", 14)
    cp.drawString(72, 730, "INVOICE #INV-9001")
    cp.setFont("Helvetica", 11)
    cp.drawString(72, 700, "Bill To: Client Corp — Engagement Advisory Services")
    cp.drawString(72, 675, "Amount Due: $4,250.00   Terms: Net 30   Date: 2024-11-15")
    cp.showPage()
    cp.setFont("Helvetica-Bold", 14)
    cp.drawString(72, 730, "Form W-2 Wage and Tax Statement 2024")
    cp.setFont("Helvetica", 11)
    cp.drawString(72, 700, "Employer: Apex Holdings LLC   OMB No. 1545-0008")
    cp.drawString(72, 675, "Box 1 Wages, tips, other compensation $92,000.00")
    cp.showPage()
    cp.setFont("Helvetica-Bold", 14)
    cp.drawString(72, 730, "BANK STATEMENT - PAGE 1 OF 1")
    cp.setFont("Helvetica", 11)
    cp.drawString(72, 700, "Account Ending 4421 — Beginning Balance $25,000.00")
    cp.drawString(72, 675, "Ending Balance $29,400.00 — Statement Period: Dec 2024")
    cp.showPage()
    cp.save()
    sep = detect_document_boundaries(str(pkt_pdf))
    sep_groups = sep.to_dict().get("groups") or []
    sep_ok = len(sep_groups) == 3

    sec_dir = workdir / f"sec_{split}"
    sec_dir.mkdir()
    allowed = sec_dir / "allowed.pdf"
    sibling = sec_dir / "sibling_secret.pdf"
    allowed.write_bytes(fin_pdf.read_bytes())
    sibling.write_bytes(fin_pdf.read_bytes())
    orig_sha = hashlib.sha256(allowed.read_bytes()).hexdigest()
    adapter = SecureMcpAdapter([], approved_files=[allowed], approved_outputs=[sec_dir / "out.xlsx"], state_dir=sec_dir / ".state")
    ok_allowed = adapter.invoke("document_analyze", {"path": str(allowed)})["ok"]
    blocked_sib = not adapter.invoke("document_analyze", {"path": str(sibling)})["ok"]
    unchanged = hashlib.sha256(allowed.read_bytes()).hexdigest() == orig_sha

    return {
        "financialDiscrepancyDetected": fin_caught_oob,
        "packetSeparationExact3Segments": sep_ok,
        "securitySingleFileIsolationPassed": bool(ok_allowed and blocked_sib and unchanged),
    }


def run_sealed_evaluation(out_json: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    script_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    commit_sha = _git_head()

    splits_out: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="ledgerpdf_m74_sealed_") as td:
        root = Path(td)
        for split, seed in SPLIT_SEEDS.items():
            rng = random.Random(seed)
            sdir = root / split
            sdir.mkdir()
            print(f"[M74] Evaluating split='{split}' (seed={seed})...", flush=True)
            splits_out[split] = {
                "seed": seed,
                "ocrFinancialAmounts": _eval_ocr_split(split, rng, sdir),
                "complexTablesCellLevel": _eval_tables_split(split, rng, sdir),
                "excelForensicCells": _eval_excel_split(split, rng, sdir),
                "taxFormsIndependentOracle": _eval_tax_split(split, sdir),
                "financialSeparationSecurity": _eval_financial_separation_security(split, sdir),
            }

    payload = {
        "schemaVersion": "LedgerPDF-Sealed-Final-Evaluation-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "candidateCommitSha": commit_sha,
        "generatorVersion": GENERATOR_VERSION,
        "evaluationScriptSha256": script_sha,
        "splitsNeverCombinedPolicy": "STRICT — development, validation, and sealed_final are strictly separated and never pooled (DI-009).",
        "elapsedSeconds": round(time.monotonic() - t0, 2),
        "skippedTests": [
            "Native macOS Vision OCR & Darwin Electron acceptance (NOT TESTED on Linux host)",
            "Native Windows OCR & Windows Electron acceptance (NOT TESTED on Linux host)",
            "Live hidden Chromium/Playwright Electron GUI launch (NOT TESTED in offline sandbox without Electron/Playwright binaries)",
        ],
        "splits": splits_out,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[M74] Sealed final evaluation complete in {payload['elapsedSeconds']}s -> {out_json}", flush=True)
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "tools/document-intelligence/validation-results/m74_sealed_final_evaluation.json"
    run_sealed_evaluation(target)
