#!/usr/bin/env python3
"""Milestone 99: Cross-Platform Results Diff Comparator (Linux vs macOS vs Windows).

Usage:
  python3 compare_platform_results.py linux_baseline_results.json darwin_results.json [windows_results.json]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def compare_results(baseline_path: Path, other_paths: list[Path]) -> dict[str, Any]:
    base = json.loads(baseline_path.read_text(encoding="utf-8"))
    base_docs = {d["docId"]: d for d in base["documents"]}
    comparisons: list[dict[str, Any]] = []

    for op in other_paths:
        other = json.loads(op.read_text(encoding="utf-8"))
        other_docs = {d["docId"]: d for d in other["documents"]}
        diffs: list[dict[str, Any]] = []
        for doc_id, bd in base_docs.items():
            od = other_docs.get(doc_id)
            if od is None:
                diffs.append({"docId": doc_id, "issue": "MISSING_IN_TARGET"})
                continue
            if bd.get("passed") != od.get("passed") or bd.get("recognizedAmounts") != od.get("recognizedAmounts") or bd.get("exactValuesInReopenedExcel") != od.get("exactValuesInReopenedExcel"):
                diffs.append({
                    "docId": doc_id,
                    "baselinePassed": bd.get("passed"),
                    "targetPassed": od.get("passed"),
                    "baselineAmounts": bd.get("recognizedAmounts"),
                    "targetAmounts": od.get("recognizedAmounts"),
                    "baselineBackend": bd.get("backendEngine"),
                    "targetBackend": od.get("backendEngine"),
                })
        comparisons.append({
            "baselinePlatform": base["platform"],
            "targetPlatform": other["platform"],
            "sameFrozenManifest": base["frozenManifestSha256"] == other["frozenManifestSha256"],
            "baselineSummary": base["summary"],
            "targetSummary": other["summary"],
            "divergentDocuments": diffs,
            "parityAchieved": len(diffs) == 0 and base["frozenManifestSha256"] == other["frozenManifestSha256"],
        })
    return {"comparisons": comparisons}


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 compare_platform_results.py <baseline.json> <other1.json> [other2.json ...]")
        sys.exit(2)
    res = compare_results(Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]])
    print(json.dumps(res, indent=2))
    all_ok = all(c["parityAchieved"] for c in res["comparisons"])
    sys.exit(0 if all_ok else 1)
