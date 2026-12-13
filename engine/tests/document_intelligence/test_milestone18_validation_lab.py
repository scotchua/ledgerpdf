"""Milestone 18 tests: Validation Laboratory across both dev and strictly held-out synthetic corpora."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from workpaper_engine.document_intelligence.validation_lab import (
    evaluate_corpus,
    generate_validation_corpus,
)


class Milestone18ValidationLabTests(unittest.TestCase):
    def test_dev_and_heldout_corpora_meet_high_accuracy_bars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for split in ("dev", "heldout"):
                manifest = generate_validation_corpus(td_p / "corpus", split=split)
                report = evaluate_corpus(manifest, work_dir=td_p / f"work_{split}")
                m = report["metrics"]
                self.assertLessEqual(m["ocrCer"], 0.10, f"[{split}] CER too high: {m}")
                self.assertGreaterEqual(m["numericalAccuracy"], 0.99, f"[{split}] Numerical accuracy: {m}")
                self.assertGreaterEqual(m["signAccuracy"], 0.99, f"[{split}] Sign accuracy: {m}")
                self.assertGreaterEqual(m["tablePrecision"], 0.99, f"[{split}] Table precision: {m}")
                self.assertGreaterEqual(m["tableRecall"], 0.99, f"[{split}] Table recall: {m}")
                self.assertGreaterEqual(m["cellAccuracy"], 0.99, f"[{split}] Cell accuracy: {m}")
                self.assertGreaterEqual(m["classificationAccuracy"], 0.99, f"[{split}] Classification: {m}")
                self.assertGreaterEqual(m["boundaryDetectionF1"], 0.99, f"[{split}] Boundary F1: {m}")
                self.assertGreaterEqual(m["excelConversionFidelity"], 0.99, f"[{split}] Excel fidelity: {m}")


if __name__ == "__main__":
    unittest.main()
