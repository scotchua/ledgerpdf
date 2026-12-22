"""Stage 1 baseline reproduction: legacy positional comparison shifts on inserted cover,
while preserving legacy compare_pdf_info / compare_pdf_pages / compare_pdf_range contracts.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.compare_pages import compare_pdf_info, compare_pdf_pages, compare_pdf_range


def _load_generator():
    script = Path(__file__).resolve().parents[2] / "tools" / "revision_validation" / "corpus_generator.py"
    spec = importlib.util.spec_from_file_location("revision_corpus_generator", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_legacy_positional_compare_exhibits_index_shift_on_inserted_cover(tmp_path: Path):
    before = tmp_path / "before.pdf"
    after = tmp_path / "after.pdf"

    cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
    ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
    ca.setFont("Helvetica", 12)
    ca.drawString(72, 700, "Inserted Cover Page 2026")
    ca.showPage()
    for i in range(3):
        text = f"Schedule {i + 1}: Identical Balance ${1000 * (i + 1):,.2f}"
        cb.setFont("Helvetica", 12)
        cb.drawString(72, 700, text)
        cb.showPage()
        ca.setFont("Helvetica", 12)
        ca.drawString(72, 700, text)
        ca.showPage()
    cb.save()
    ca.save()

    b_info = compare_pdf_info({"path": str(before)})
    a_info = compare_pdf_info({"path": str(after)})
    assert b_info["pageCount"] == 3
    assert a_info["pageCount"] == 4

    # Positional range reports all 3 overlapping positions as changed + position 3 afterOnly
    rng = compare_pdf_range({
        "beforePath": str(before), "afterPath": str(after),
        "beforeSha256": b_info["sha256"], "afterSha256": a_info["sha256"],
        "startPage": 0, "limit": 8,
    })
    assert len(rng["rows"]) == 4
    assert all(row["kind"] == "pair" and row["textChanged"] is True for row in rng["rows"][:3])
    assert rng["rows"][3]["kind"] == "afterOnly"

    # Yet explicit aligned pair (before 0 -> after 1) is byte-for-byte text/appearance equal
    aligned = compare_pdf_pages({
        "beforePath": str(before), "afterPath": str(after),
        "beforeSha256": b_info["sha256"], "afterSha256": a_info["sha256"],
        "beforePage": 0, "afterPage": 1,
    })
    assert aligned["textChanged"] is False
    assert aligned["appearanceChanged"] is False


def test_independent_corpus_generator_covers_12_families_disjoint_splits(tmp_path: Path):
    gen = _load_generator()
    manifest = gen.generate_corpus(tmp_path / "corpus", per_family_per_split=1, seed=42)
    assert manifest["familyCount"] == 12
    assert manifest["pairCount"] == 24
    assert manifest["devCount"] == 12
    assert manifest["holdoutCount"] == 12
    dev_ids = {p["pairId"] for p in manifest["pairs"] if p["split"] == "dev"}
    hold_ids = {p["pairId"] for p in manifest["pairs"] if p["split"] == "holdout"}
    assert dev_ids.isdisjoint(hold_ids)
    assert set(manifest["families"]) == {p["family"] for p in manifest["pairs"]}
