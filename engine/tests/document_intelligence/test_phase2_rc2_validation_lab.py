"""Phase 2 RC2 Tests (Milestones 82-85): Zero-Import Independent Ground Truth, 25k Lab Accounting & 1,000 Adversarial Cases."""

from __future__ import annotations

import ast
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_m83_independent_ground_truth_has_zero_production_imports() -> None:
    """M83: AST-verify that independent_financial_ground_truth.py imports ZERO production workpaper_engine code!"""
    src_path = REPO_ROOT / "tools/document-intelligence/independent_financial_ground_truth.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert not a.name.startswith("workpaper_engine"), f"Forbidden production import: {a.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("workpaper_engine"), f"Forbidden production import: {node.module}"


def test_m82_m84_validation_lab_25k_manifest_and_stratified_run() -> None:
    """M82 & M84: Verify 25,000-page / 550,000-value schema, honest generated-vs-specified accounting, and stratified execution."""
    import sys
    sys.path.insert(0, str(REPO_ROOT / "tools/document-intelligence"))
    import eval_validation_lab_25k as lab

    meta = lab.build_25k_manifest_summary()
    assert meta["pagesSpecified"] == 25000
    assert meta["expectedValuesSpecified"] >= 500000
    assert len(meta["quotasByCategory"]) == 13

    with tempfile.TemporaryDirectory() as td:
        res = lab.run_stratified_evaluation(
            Path(td) / "lab_smoke.json",
            digital_per_split=6,
            scanned_per_stratum_per_split=1,
        )
    acc = res["executionAccounting"]
    assert acc["pagesSpecified"] == 25000
    assert acc["pagesPhysicallyGenerated"] == 27
    assert acc["pagesActuallyProcessed"] == 27
    assert acc["pagesSkipped"] == 25000 - 27
    assert set(res["splits"].keys()) == {"development", "validation", "sealed_final"}
    for sp in ("development", "validation", "sealed_final"):
        dig = res["splits"][sp]["byDifficultyStratum"]["clean_digital"]
        assert dig["exactAmountAccuracy"] == 1.0, (sp, dig)


def test_m85_adversarial_1000_cases_pass() -> None:
    """M85: All 1,000 adversarial cases across all 20 financial failure/refusal classes pass."""
    import sys
    sys.path.insert(0, str(REPO_ROOT / "tools/document-intelligence"))
    import eval_adversarial_1000 as adv

    with tempfile.TemporaryDirectory() as td:
        rep = adv.run_adversarial_1000(Path(td) / "adv.json")
    assert rep["totalAdversarialCases"] == 1000
    assert rep["totalPassed"] == 1000, rep["failures"][:5]
