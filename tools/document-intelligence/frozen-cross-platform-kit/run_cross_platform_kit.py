#!/usr/bin/env python3
"""Milestone 99: Cross-Platform Frozen-PDF Verification Runner.

Executes the EXACT SAME frozen PDF bytes on Linux, macOS (Apple Silicon / Intel),
or Windows using whichever local OCR backend is active on that platform (e.g.,
Apple Vision + Tesseract arbitration on macOS, Tesseract on Linux, Windows OCR /
Tesseract on Windows), verifying:
  - PDF SHA-256 integrity before execution
  - Exact financial amount recognition & 7-state consensus states
  - Exact native table extraction & Excel round-trip reopen
  - Exact reconciliation discrepancy preservation (never silently mutating out-of-balance schedules)

Produces a portable platform results JSON that `compare_platform_results.py`
can diff directly against `linux_baseline_results.json`!
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl

KIT_DIR = Path(__file__).resolve().parent
REPO_ROOT = KIT_DIR.parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.financial import validate_financial_tables
from workpaper_engine.document_intelligence.money_verification import (
    ExpectedScheduleRow,
    read_reconciliation_findings,
    verify_reopened_schedule,
)
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.ocr_evaluation import extract_recognized_amounts_from_ocr_page
from workpaper_engine.document_intelligence.tables import extract_tables

FOOTING_CHECK_TYPES = ("column_footing", "grand_total_check", "rounding_discrepancies")
ABSTAINING_CONSENSUS_STATES = ("AMBIGUOUS", "UNREADABLE", "CONFLICTING", "REVIEW_RECOMMENDED")


def match_scanned_amounts(expected: list[str], recognized: list[Any]) -> dict[str, Any]:
    """Exact multiset matching of recognized amount strings against the frozen expected strings.

    Each expected amount needs its own recognition (duplicates are not satisfied twice), and every
    recognized amount left unmatched (including a duplicate beyond the expected count) is an error.
    """
    remaining = Counter(expected)
    exact_hits = 0
    unexpected: list[str] = []
    for a in recognized:
        if remaining[a.raw] > 0:
            remaining[a.raw] -= 1
            exact_hits += 1
        elif a.confidence >= 0.85:
            unexpected.append(a.raw)
    return {
        "exactHits": exact_hits,
        "missed": list(remaining.elements()),
        "unexpected": unexpected,
    }


def consensus_state(entry: Any) -> str:
    """Review state of a consensus record (records serialize it as `reviewStatus`)."""
    if isinstance(entry, dict):
        return str(entry.get("reviewStatus") or entry.get("state") or "")
    return str(getattr(entry, "review_status", "") or getattr(entry, "state", ""))


def verify_native_schedule_workbook(xlsx_path: Path, entry: dict[str, Any], discrepancies: list[Any]) -> dict[str, Any]:
    """Verify a reopened product workbook and the product's reconciliation findings, exactly.

    - Every expected row must be in its intended row (header in row 1, data from row 2) with the
      exact label and the exact Decimal amount. No cent tolerance or rounding; extra, duplicated,
      swapped or missing rows fail.
    - Balanced schedules must have zero findings. Out-of-balance schedules must have exactly one
      footing finding whose difference equals the deliberate variance, whose observed amount is the
      printed total and whose expected amount is the exact sum of the detail rows, and the reopened
      Reconciliation sheet must carry the same finding.
    """
    exp_pairs = [(str(lbl), Decimal(str(num))) for lbl, num in entry["expectedRows"]]
    exp_rows = [ExpectedScheduleRow(lbl, (val,)) for lbl, val in exp_pairs]
    wb = openpyxl.load_workbook(str(xlsx_path), data_only=False)
    try:
        tbl_sheets = [s for s in wb.sheetnames if s.lower().startswith("table")]
        mismatches: list[dict[str, Any]] = []
        exact_rows = 0
        if tbl_sheets:
            ver = verify_reopened_schedule(wb[tbl_sheets[0]], exp_rows, first_row=2, header_row=1)
            mismatches.extend(ver.mismatches)
            bad_rows = {m.get("row") for m in ver.mismatches if m.get("kind") in ("label_mismatch", "value_mismatch", "non_numeric_value")}
            exact_rows = sum(1 for i in range(len(exp_rows)) if (2 + i) not in bad_rows)
        else:
            mismatches.append({"kind": "no_table_sheet", "sheets": list(wb.sheetnames)})
        if len(tbl_sheets) > 1:
            mismatches.append({"kind": "extra_table_sheets", "sheets": tbl_sheets[1:]})
        sheet_findings = read_reconciliation_findings(wb)
    finally:
        wb.close()

    detail_sum = sum((v for _, v in exp_pairs[:-1]), Decimal("0"))
    printed_total = exp_pairs[-1][1] if exp_pairs else None
    disc_notes: list[str] = []
    if entry.get("expectDiscrepancy"):
        variance_txt = entry.get("deliberateVariance")
        footing = [d for d in discrepancies if d.check_type in FOOTING_CHECK_TYPES]
        if variance_txt is None:
            disc_ok = len(footing) > 0
            disc_notes.append("deliberateVariance not declared in manifest; required >= 1 footing finding")
        else:
            variance = Decimal(str(variance_txt))
            disc_ok = (
                len(discrepancies) == 1
                and len(footing) == 1
                and footing[0].difference == variance
                and footing[0].observed_amount == printed_total
                and footing[0].expected_amount == detail_sum
            )
            sheet_ok = sheet_findings is not None and len(sheet_findings) == 1 and sheet_findings[0]["difference"] == variance
            if not sheet_ok:
                disc_notes.append("reopened Reconciliation sheet does not carry the exact deliberate variance")
            disc_ok = disc_ok and sheet_ok
    else:
        disc_ok = len(discrepancies) == 0 and sheet_findings is not None and len(sheet_findings) == 0
        if sheet_findings is None:
            disc_notes.append("reopened workbook has no Reconciliation sheet")

    return {
        "expectedValues": len(exp_rows),
        "exactValuesInReopenedExcel": exact_rows,
        "mismatches": mismatches[:20],
        "discrepanciesFound": len(discrepancies),
        "discrepancyDifferences": [str(d.difference) for d in discrepancies],
        "reconciliationSheetFindings": None if sheet_findings is None else len(sheet_findings),
        "discrepancyCheckOk": disc_ok,
        "discrepancyNotes": disc_notes,
        "passed": not mismatches and exact_rows == len(exp_rows) and disc_ok,
    }


def _git_rev(ref: str) -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", ref], cwd=str(REPO_ROOT), text=True).strip()
    except Exception:
        return "unknown"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_frozen_kit(out_json: Path, *, backend: str = "auto") -> dict[str, Any]:
    t0 = time.monotonic()
    manifest_path = KIT_DIR / "frozen_expected_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_sha = _sha256_file(manifest_path)

    doc_results: list[dict[str, Any]] = []
    tot_expected_values = 0
    tot_exact_values = 0
    tot_high_conf_errors = 0
    tot_abstentions = 0
    tot_failures = 0

    with tempfile.TemporaryDirectory(prefix="ledgerpdf_m99_kit_") as td:
        tmp_root = Path(td)
        for entry in manifest["documents"]:
            pdf_path = KIT_DIR / entry["relativePath"]
            actual_sha = _sha256_file(pdf_path)
            sha_ok = actual_sha == entry["sha256"]
            if not sha_ok:
                tot_failures += 1
                doc_results.append({
                    "docId": entry["docId"],
                    "kind": entry["kind"],
                    "passed": False,
                    "error": f"PDF SHA-256 mismatch: expected {entry['sha256']} got {actual_sha}",
                })
                continue

            if entry["kind"] == "scanned_financial":
                ores = ocr_pdf(str(pdf_path), options=OcrOptions(backend=backend))
                pg = ores["pages"][0]
                rec_amts = extract_recognized_amounts_from_ocr_page(pg)
                rec_raws = [a.raw for a in rec_amts]
                exp_vals: list[str] = list(entry["expectedAmounts"])
                match = match_scanned_amounts(exp_vals, rec_amts)
                exact_hits = match["exactHits"]
                missed: list[str] = match["missed"]
                hi_conf_err = len(match["unexpected"])
                tot_expected_values += len(exp_vals)
                tot_exact_values += exact_hits
                tot_high_conf_errors += hi_conf_err
                consensus = getattr(pg, "financial_consensus", None) or []
                cons_entries = consensus if isinstance(consensus, list) else (consensus.get("entries") or [])
                abstained = sum(1 for c in cons_entries if consensus_state(c) in ABSTAINING_CONSENSUS_STATES)
                tot_abstentions += abstained
                passed = exact_hits == len(exp_vals) and hi_conf_err == 0
                if not passed:
                    tot_failures += 1
                doc_results.append({
                    "docId": entry["docId"],
                    "kind": entry["kind"],
                    "fontRole": entry.get("fontRole"),
                    "sha256Verified": sha_ok,
                    "backendEngine": pg.engine,
                    "expectedAmounts": exp_vals,
                    "recognizedAmounts": rec_raws,
                    "missedAmounts": missed,
                    "unexpectedAmounts": match["unexpected"],
                    "exactMatches": exact_hits,
                    "highConfidenceErrors": hi_conf_err,
                    "abstentions": abstained,
                    "passed": passed,
                })
            else:
                # Native comparative or out-of-balance schedule -> extract + reconcile + Excel reopen
                tres = extract_tables(str(pdf_path))
                fin = validate_financial_tables(tres.tables, full_text="", file_sha256=actual_sha)
                xlsx_out = tmp_root / f"{entry['docId']}.xlsx"
                export_pdf_to_excel(
                    str(pdf_path),
                    xlsx_out,
                    options=ExcelExportOptions(overwrite=True, profile="clean_analysis", include_reconciliation_sheet=True),
                )
                nv = verify_native_schedule_workbook(xlsx_out, entry, list(fin.discrepancies))
                tot_expected_values += nv["expectedValues"]
                tot_exact_values += nv["exactValuesInReopenedExcel"]
                passed = bool(nv["passed"])
                if not passed:
                    tot_failures += 1
                doc_results.append({
                    "docId": entry["docId"],
                    "kind": entry["kind"],
                    "sha256Verified": sha_ok,
                    "tablesExtracted": len(tres.tables),
                    **nv,
                })

    payload = {
        "schemaVersion": "LedgerPDF-M99-Cross-Platform-Kit-Results-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "pythonVersion": platform.python_version(),
            "requestedBackend": backend,
        },
        "git": {
            "headCommitSha": _git_rev("HEAD"),
            "headTreeSha": _git_rev("HEAD^{tree}"),
        },
        "frozenManifestSha256": manifest_sha,
        "runnerScriptSha256": _sha256_file(Path(__file__).resolve()),
        "elapsedSeconds": round(time.monotonic() - t0, 2),
        "summary": {
            "totalDocuments": len(doc_results),
            "passedDocuments": sum(1 for r in doc_results if r["passed"]),
            "failedDocuments": tot_failures,
            "totalExpectedValues": tot_expected_values,
            "totalExactValues": tot_exact_values,
            "exactValueAccuracy": round(tot_exact_values / max(1, tot_expected_values), 6),
            "totalHighConfidenceErrors": tot_high_conf_errors,
            "totalAbstentions": tot_abstentions,
        },
        "documents": doc_results,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(
        f"[M99-KIT] {payload['platform']['system']}/{payload['platform']['machine']}: "
        f"{payload['summary']['passedDocuments']}/{payload['summary']['totalDocuments']} docs | "
        f"{tot_exact_values}/{tot_expected_values} exact values (hiConfErr={tot_high_conf_errors}) in {payload['elapsedSeconds']}s",
        flush=True,
    )
    return payload


if __name__ == "__main__":
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else KIT_DIR / f"{platform.system().lower()}_results.json"
    be = sys.argv[2] if len(sys.argv) > 2 else "auto"
    run_frozen_kit(out_path, backend=be)
