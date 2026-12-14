"""Milestone 24 tests: Independent validation lab generator/evaluator integrity & SHA-256 freeze verification."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "document-intelligence" / "validation_lab_2300.py"
_SPEC = importlib.util.spec_from_file_location("validation_lab_2300", str(_SCRIPT))
_MOD = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
_SPEC.loader.exec_module(_MOD)


class Milestone24ValidationLab2300Tests(unittest.TestCase):
    def test_quotas_sum_to_2300_and_scaled_independent_corpus_evaluates_honestly(self) -> None:
        self.assertEqual(sum(_MOD.CATEGORY_QUOTAS.values()), 2300)
        self.assertEqual(len(_MOD.CATEGORY_QUOTAS), 10)
        with tempfile.TemporaryDirectory() as td:
            manifest, sha = _MOD.generate_and_freeze_2300_corpus(Path(td), scale=0.02)
            self.assertEqual(len(sha), 64)
            rep = _MOD.evaluate_frozen_2300_corpus(manifest, ocr_sample_limit=4, excel_strict_sample_limit=2)
            self.assertGreaterEqual(rep["totalDocuments"], 40)
            self.assertGreater(rep["passRate"], 0.70)
            self.assertEqual(rep["frozenGroundTruthSha256"], sha)
            self.assertIn("expectedCalibrationError", rep["calibrationAndAbstentions"])


if __name__ == "__main__":
    unittest.main()
