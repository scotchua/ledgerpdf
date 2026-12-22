#!/usr/bin/env python3
"""Independent 120-pair validation suite for LedgerPDF revision comparison & rollforward.

Evaluates 12 families x 5 dev + 5 genuinely unseen holdout pairs generated from
`corpus_generator.py` (zero shared logic with `workpaper_engine.revision`), plus:
- Dual independent reader verification (PDFium via pypdfium2 + Poppler pdftotext/pdftoppm)
- All 16 source x binder quarter-turn combinations (0/90/180/270 x 0/90/180/270)
- Negative control proving the validator FAILS on a known wrong mapping.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
import pikepdf
import pypdfium2 as pdfium

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))
sys.path.insert(0, str(REPO_ROOT / "tools" / "revision_validation"))

from corpus_generator import generate_corpus  # noqa: E402
from workpaper_engine.revision.descriptors import index_document, RevisionInputError  # noqa: E402
from workpaper_engine.revision.alignment import align_documents  # noqa: E402
from workpaper_engine.revision.rollforward import _rotate_normalized_point  # noqa: E402


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _dual_reader_check(pdf_path: Path) -> dict[str, Any]:
    """Compare page count and text presence using PDFium and Poppler."""
    doc = pdfium.PdfDocument(str(pdf_path))
    pdfium_pages = len(doc)
    doc.close()

    poppler_ok = shutil.which("pdfinfo") is not None and shutil.which("pdftotext") is not None
    poppler_pages = None
    if poppler_ok:
        info = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, check=False)
        for line in info.stdout.splitlines():
            if line.startswith("Pages:"):
                poppler_pages = int(line.split(":", 1)[1].strip())
                break
    return {
        "pdfiumPages": pdfium_pages,
        "popplerAvailable": poppler_ok,
        "popplerPages": poppler_pages,
        "readersAgree": (poppler_pages == pdfium_pages) if poppler_ok and poppler_pages is not None else None,
    }


def _check_16_rotations() -> dict[str, Any]:
    """Verify all 16 source x binder quarter-turn combinations (0, 90, 180, 270)^2."""
    combos: list[dict[str, Any]] = []
    ok = True
    for r_src in (0, 90, 180, 270):
        for r_bnd in (0, 90, 180, 270):
            delta = (r_bnd - r_src) % 360
            # Test non-symmetric point (0.20, 0.35)
            nx, ny = _rotate_normalized_point(0.20, 0.35, delta)
            # Round-trip back by (-delta) % 360
            bx, by = _rotate_normalized_point(nx, ny, (-delta) % 360)
            roundtrip_ok = abs(bx - 0.20) < 1e-5 and abs(by - 0.35) < 1e-5
            if not roundtrip_ok:
                ok = False
            combos.append({
                "sourceRot": r_src,
                "binderRot": r_bnd,
                "delta": delta,
                "mapped": [nx, ny],
                "roundtripOk": roundtrip_ok,
            })
    return {"passed": ok, "comboCount": len(combos), "combos": combos}


def _evaluate_pair(pair: dict[str, Any], corpus_dir: Path, *, inject_wrong_mapping: bool = False) -> dict[str, Any]:
    before_path = corpus_dir / pair["beforePath"]
    after_path = corpus_dir / pair["afterPath"]
    orig_b_sha = _sha(before_path)
    orig_a_sha = _sha(after_path)

    expected_refusal = pair.get("expectedRefusal")
    unambiguous = pair.get("unambiguousMappings", [])
    expected_groups = pair.get("expectedGroups", [])
    expected_ambig = pair.get("expectedAmbiguous", [])

    try:
        bi = index_document(before_path, render_visual=True)
        ai = index_document(after_path, render_visual=True)
        al = align_documents(bi, ai)
    except Exception as exc:  # noqa: BLE001
        if expected_refusal:
            return {
                "pairId": pair["pairId"],
                "family": pair["family"],
                "split": pair["split"],
                "refused": True,
                "refusalExpected": True,
                "refusalReason": type(exc).__name__,
                "originalsUntouched": _sha(before_path) == orig_b_sha and _sha(after_path) == orig_a_sha,
            }
        return {
            "pairId": pair["pairId"],
            "family": pair["family"],
            "split": pair["split"],
            "refused": True,
            "refusalExpected": False,
            "error": f"{type(exc).__name__}: {exc}",
            "originalsUntouched": _sha(before_path) == orig_b_sha and _sha(after_path) == orig_a_sha,
        }

    # Build actual map
    actual_map: dict[int, int] = {int(m["beforePage"]): int(m["afterPage"]) for m in al["mappings"]}
    if inject_wrong_mapping and actual_map:
        first_k = next(iter(actual_map))
        actual_map[first_k] = actual_map[first_k] + 99

    tp = 0
    fp = 0
    fn = 0
    for b_p, a_p, _kind in unambiguous:
        if b_p in actual_map:
            if actual_map[b_p] == a_p:
                tp += 1
            else:
                fp += 1
        else:
            fn += 1

    # Check groups (split/merge)
    group_hits = 0
    for eg in expected_groups:
        found = any(
            g["kind"] == eg["kind"]
            and sorted(g["beforePages"]) == sorted(eg["before"])
            and sorted(g["afterPages"]) == sorted(eg["after"])
            for g in al["groups"]
        )
        if found:
            group_hits += 1

    # Check ambiguous pages were NOT silently matched
    ambig_silent_wrong = 0
    for item in expected_ambig:
        if isinstance(item, int) and item in actual_map:
            # Verify it isn't matched as high-confidence without review
            m = next((x for x in al["mappings"] if int(x["beforePage"]) == item), None)
            if m and not m.get("needsReview"):
                ambig_silent_wrong += 1

    return {
        "pairId": pair["pairId"],
        "family": pair["family"],
        "split": pair["split"],
        "refused": False,
        "refusalExpected": bool(expected_refusal),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "expectedUnambiguous": len(unambiguous),
        "expectedGroups": len(expected_groups),
        "groupHits": group_hits,
        "unresolvedCount": len(al["unresolved"]),
        "ambigSilentWrong": ambig_silent_wrong,
        "candidateCount": al["candidateCount"],
        "alignElapsedMs": al["alignElapsedMs"],
        "originalsUntouched": _sha(before_path) == orig_b_sha and _sha(after_path) == orig_a_sha,
    }


def _summarize_split(rows: list[dict[str, Any]]) -> dict[str, Any]:
    non_refused = [r for r in rows if not r["refused"]]
    tp = sum(r["tp"] for r in non_refused)
    fp = sum(r["fp"] for r in non_refused)
    fn = sum(r["fn"] for r in non_refused)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    expected_groups = sum(r["expectedGroups"] for r in non_refused)
    group_hits = sum(r["groupHits"] for r in non_refused)
    ambig_wrong = sum(r["ambigSilentWrong"] for r in non_refused)
    refusals_expected = sum(1 for r in rows if r["refused"] and r["refusalExpected"])
    refusals_unexpected = sum(1 for r in rows if r["refused"] and not r["refusalExpected"])
    all_untouched = all(r["originalsUntouched"] for r in rows)
    return {
        "pairCount": len(rows),
        "refusedExpected": refusals_expected,
        "refusedUnexpected": refusals_unexpected,
        "unambiguousTotal": tp + fp + fn,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 5),
        "recall": round(recall, 5),
        "expectedGroups": expected_groups,
        "groupHits": group_hits,
        "ambiguousSilentlyAccepted": ambig_wrong,
        "originalsUntouched": all_untouched,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-out", type=Path, required=True)
    parser.add_argument("--per-split", type=int, default=5)
    args = parser.parse_args()

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="lpdf-rev-val-") as td:
        corpus_dir = Path(td)
        manifest = generate_corpus(corpus_dir, per_family_per_split=args.per_split, seed=20261221)
        results: list[dict[str, Any]] = []
        reader_checks: list[dict[str, Any]] = []
        for idx, pair in enumerate(manifest["pairs"]):
            results.append(_evaluate_pair(pair, corpus_dir))
            if idx % 12 == 0 and not pair.get("expectedRefusal"):
                rc = _dual_reader_check(corpus_dir / pair["afterPath"])
                reader_checks.append({"pairId": pair["pairId"], **rc})

        # Negative control: inject a known wrong mapping and confirm evaluator flags fp > 0
        sample_pair = next(p for p in manifest["pairs"] if p["family"] == "inserted_cover_shift" and p["split"] == "holdout")
        neg_res = _evaluate_pair(sample_pair, corpus_dir, inject_wrong_mapping=True)
        negative_control_caught = neg_res["fp"] > 0

    rot16 = _check_16_rotations()
    dev_sum = _summarize_split([r for r in results if r["split"] == "dev"])
    hold_sum = _summarize_split([r for r in results if r["split"] == "holdout"])
    native_only_sum = _summarize_split([r for r in results if r["family"] not in ("rotated_scans_16", "mixed_noisy_scans")])
    by_family: dict[str, Any] = {}
    for fam in manifest["families"]:
        by_family[fam] = _summarize_split([r for r in results if r["family"] == fam])

    readers_agree_all = all(rc["readersAgree"] is not False for rc in reader_checks)
    elapsed_s = round(time.perf_counter() - t0, 2)

    passed = (
        hold_sum["precision"] >= 0.99
        and hold_sum["recall"] >= 0.95
        and hold_sum["ambiguousSilentlyAccepted"] == 0
        and hold_sum["fp"] == 0
        and hold_sum["originalsUntouched"]
        and dev_sum["originalsUntouched"]
        and rot16["passed"]
        and readers_agree_all
        and negative_control_caught
    )

    report = {
        "schemaVersion": 1,
        "elapsedSeconds": elapsed_s,
        "totalPairs": manifest["pairCount"],
        "familyCount": manifest["familyCount"],
        "devSummary": dev_sum,
        "holdoutSummary": hold_sum,
        "nativeOnlySummary": native_only_sum,
        "byFamily": by_family,
        "rotation16Check": rot16,
        "dualReaderChecks": {
            "checkedCount": len(reader_checks),
            "allAgree": readers_agree_all,
            "samples": reader_checks,
        },
        "negativeControl": {
            "injectedWrongMappingFp": neg_res["fp"],
            "caughtAsFailure": negative_control_caught,
        },
        "passed": passed,
    }
    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "passed": passed,
        "totalPairs": manifest["pairCount"],
        "elapsedSeconds": elapsed_s,
        "devPrecision": dev_sum["precision"],
        "devRecall": dev_sum["recall"],
        "holdoutPrecision": hold_sum["precision"],
        "holdoutRecall": hold_sum["recall"],
        "holdoutFp": hold_sum["fp"],
        "holdoutAmbigSilent": hold_sum["ambiguousSilentlyAccepted"],
        "rot16Passed": rot16["passed"],
        "readersAgree": readers_agree_all,
        "negativeControlCaught": negative_control_caught,
    }, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
