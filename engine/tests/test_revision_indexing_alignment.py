"""Tests for Stage 2 (descriptors & bounded cache) and Stage 3 (sparse alignment)."""

from __future__ import annotations

from pathlib import Path

import pikepdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.revision.alignment import align_documents
from workpaper_engine.revision.descriptors import BoundedDescriptorCache, index_document


def _make_pdf(path: Path, pages: list[tuple[str, list[str]]], rotations: list[int] | None = None) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for title, lines in pages:
        if not title and not lines:
            c.showPage()
            continue
        c.setFont("Helvetica-Bold", 13)
        c.drawString(64, 720, title)
        c.setFont("Helvetica", 10)
        y = 696
        for ln in lines:
            c.drawString(64, y, ln)
            y -= 16
        c.showPage()
    c.save()
    if rotations:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            for i, r in enumerate(rotations):
                if i < len(pdf.pages):
                    pdf.pages[i].obj[pikepdf.Name("/Rotate")] = r
            pdf.save(path)


def test_inserted_cover_and_reorder_align_accurately(tmp_path: Path):
    before = tmp_path / "before.pdf"
    after = tmp_path / "after.pdf"
    _make_pdf(before, [
        ("Alpha Schedule", ["Anchor ALPHA-01", "Cash balance $1,000.00"]),
        ("Beta Schedule", ["Anchor BETA-02", "AR balance $2,500.00"]),
        ("Gamma Schedule", ["Anchor GAMMA-03", "AP balance $700.00"]),
    ])
    _make_pdf(after, [
        ("Revised Cover Sheet", ["Transmittal memo 2026"]),
        ("Gamma Schedule", ["Anchor GAMMA-03", "AP balance $700.00"]),
        ("Alpha Schedule", ["Anchor ALPHA-01", "Cash balance $1,000.00"]),
        ("Beta Schedule", ["Anchor BETA-02", "AR balance $2,500.01"]),
    ])
    bi = index_document(before)
    ai = index_document(after)
    res = align_documents(bi, ai)
    pairs = {(m["beforePage"], m["afterPage"]): m for m in res["mappings"]}
    assert (0, 2) in pairs and pairs[(0, 2)]["kind"] == "equal"
    assert (1, 3) in pairs and pairs[(1, 3)]["kind"] in ("modified", "moved")
    assert (2, 1) in pairs and pairs[(2, 1)]["kind"] == "equal"
    assert [a["afterPage"] for a in res["added"]] == [0]
    assert res["removed"] == []
    assert res["unresolved"] == []


def test_repeated_blank_and_template_pages_stay_unresolved(tmp_path: Path):
    before = tmp_path / "b.pdf"
    after = tmp_path / "a.pdf"
    _make_pdf(before, [
        ("Unique Cover", ["Anchor UNIQUE-1"]),
        ("Form W-9 Blank", ["Name: ______", "TIN: ______"]),
        ("Form W-9 Blank", ["Name: ______", "TIN: ______"]),
        ("", []),
        ("", []),
    ])
    _make_pdf(after, [
        ("Unique Cover", ["Anchor UNIQUE-1"]),
        ("Form W-9 Blank", ["Name: ______", "TIN: ______"]),
        ("Form W-9 Blank", ["Name: ______", "TIN: ______"]),
        ("", []),
        ("", []),
    ])
    res = align_documents(index_document(before), index_document(after))
    assert [(m["beforePage"], m["afterPage"]) for m in res["mappings"]] == [(0, 0)]
    amb_b = {u["beforePage"] for u in res["unresolved"] if u["side"] == "before"}
    assert amb_b == {1, 2, 3, 4}


def test_manual_pins_unpair_and_exclusions_survive_recomputation(tmp_path: Path):
    before = tmp_path / "b.pdf"
    after = tmp_path / "a.pdf"
    _make_pdf(before, [
        ("Form W-9 Blank", ["Name: ______"]),
        ("Form W-9 Blank", ["Name: ______"]),
        ("Unique Remove Me", ["Anchor REM-99"]),
    ])
    _make_pdf(after, [
        ("Form W-9 Blank", ["Name: ______"]),
        ("Form W-9 Blank", ["Name: ______"]),
    ])
    bi, ai = index_document(before), index_document(after)
    res = align_documents(bi, ai, overrides={
        "pins": [[1, 0]],
        "exclusions": {"before": [2], "after": []},
    })
    pinned = [m for m in res["mappings"] if m["kind"] == "pinned"]
    assert len(pinned) == 1 and (pinned[0]["beforePage"], pinned[0]["afterPage"]) == (1, 0)
    assert any(r["beforePage"] == 2 and r["kind"] == "excluded" for r in res["removed"])


def test_bounded_cache_lru_eviction_and_revocation(tmp_path: Path):
    p1 = tmp_path / "d1.pdf"
    p2 = tmp_path / "d2.pdf"
    p3 = tmp_path / "d3.pdf"
    _make_pdf(p1, [("Doc 1", ["Unique text 1"])])
    _make_pdf(p2, [("Doc 2", ["Unique text 2"])])
    _make_pdf(p3, [("Doc 3", ["Unique text 3"])])
    cache = BoundedDescriptorCache(max_entries=2, max_bytes=10 * 1024 * 1024)
    r1 = index_document(p1, cache=cache)
    assert r1["cacheHit"] is False
    r1b = index_document(p1, cache=cache)
    assert r1b["cacheHit"] is True
    index_document(p2, cache=cache)
    index_document(p3, cache=cache)
    assert cache.stats()["entries"] == 2
    assert cache.revoke(r3_sha := index_document(p3, cache=cache)["sha256"]) == 1
    assert cache.stats()["entries"] == 1
    assert r3_sha


def test_all_identical_100_page_worst_case_stays_bounded(tmp_path: Path):
    src = tmp_path / "identical100.pdf"
    _make_pdf(src, [("Identical Form", ["Same text on every single page"]) for _ in range(100)])
    bi = index_document(src, render_visual=False)
    res = align_documents(bi, bi)
    assert res["candidateCount"] == 0
    assert res["summary"]["unresolvedCount"] == 200
    assert res["alignElapsedMs"] < 2000


def test_split_and_merge_group_detection(tmp_path: Path):
    before = tmp_path / "b.pdf"
    after = tmp_path / "a.pdf"
    _make_pdf(before, [
        ("Combined Schedule", ["Alpha revenue one thousand", "Beta expense four hundred", "Gamma net six hundred", "Delta note unique"]),
        ("Part One", ["MergeTokenOne Assets Cash Bank Checking"]),
        ("Part Two", ["MergeTokenTwo Liabilities Payable Accrued"]),
    ])
    _make_pdf(after, [
        ("Combined Schedule Part 1", ["Alpha revenue one thousand", "Beta expense four hundred"]),
        ("Combined Schedule Part 2", ["Gamma net six hundred", "Delta note unique"]),
        ("Merged Balance Sheet", ["MergeTokenOne Assets Cash Bank Checking", "MergeTokenTwo Liabilities Payable Accrued"]),
    ])
    res = align_documents(index_document(before), index_document(after))
    kinds = {g["kind"] for g in res["groups"]}
    assert "split" in kinds and "merge" in kinds
