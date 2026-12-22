"""Phase 6 tests: 100-doc assembly, nested groups, TOC, index, bookmarks, attachments, portfolios, manifests."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pikepdf
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.production.assembly import (
    add_attachment,
    assemble_documents,
    create_portfolio,
    extract_attachments,
    inspect_attachments,
    inspect_portfolio,
    load_assembly_manifest,
    regenerate_toc,
    remove_attachment,
    save_assembly_manifest,
)
from workpaper_engine.production.common import ProductionRefusal


def _make_doc(path: Path, title: str, pages: int = 1, *, bookmark: str | None = None) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    for i in range(pages):
        c.setFont("Helvetica", 11)
        c.drawString(54, 720, f"{title} — Page {i + 1}")
        c.showPage()
    c.save()
    if bookmark:
        with pikepdf.open(str(path), allow_overwriting_input=True) as pdf:
            with pdf.open_outline() as ol:
                oi = pikepdf.OutlineItem(bookmark, 0)
                if pages > 1:
                    oi.children.append(pikepdf.OutlineItem(f"{bookmark} Detail", 1))
                ol.root.append(oi)
            pdf.save(str(path))
    return path


def test_100_document_assembly_with_duplicate_names_and_toc(tmp_path: Path):
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    items = []
    for i in range(100):
        sub = docs_dir / f"d_{i:03d}"
        sub.mkdir()
        p = _make_doc(sub / "schedule.pdf", f"Schedule #{i + 1}", pages=1)
        items.append({"kind": "document", "sourcePath": str(p)})
    out = tmp_path / "assembled_100.pdf"
    res = assemble_documents(items, out, title="100-Doc Package", include_toc=True, include_index=True)
    assert res["documentsAssembled"] == 100
    assert res["tocPages"] == 3
    assert res["totalPages"] == 100 + 3 + 3  # 100 docs + 3 TOC + 3 Index
    # Duplicate filename disambiguation
    assert res["documents"][0]["displayName"] == "schedule.pdf"
    assert res["documents"][1]["displayName"] == "schedule (2).pdf"
    # Verify independent pdfinfo reads exact page count
    info_out = subprocess.run(["pdfinfo", str(out)], capture_output=True, text=True, check=True).stdout
    assert "Pages:           106" in info_out or "Pages:" in info_out and "106" in info_out


def test_nested_groups_bookmarks_toc_regeneration_and_missing_source(tmp_path: Path):
    d1 = _make_doc(tmp_path / "bs.pdf", "Balance Sheet", pages=2, bookmark="BS Root")
    d2 = _make_doc(tmp_path / "is.pdf", "Income Statement", pages=2, bookmark="IS Root")
    out = tmp_path / "grouped.pdf"
    res = assemble_documents([
        {"kind": "group", "title": "Financial Statements", "subtitle": "FY2025", "children": [
            {"kind": "document", "sourcePath": str(d1), "title": "Balance Sheet", "separatorAfter": True},
            {"kind": "document", "sourcePath": str(d2), "title": "Income Statement", "pageRange": "1"},
        ]},
    ], out, include_toc=True)
    assert res["documentsAssembled"] == 2
    assert res["brokenDestinations"], "Excluded page 2 bookmark child should be reported as broken destination"
    with pikepdf.open(str(out)) as pdf:
        # Clickable /GoTo link annotation exists on TOC page 0
        annots = pdf.pages[0].obj.get("/Annots")
        assert annots and len(annots) >= 2

    regen = tmp_path / "grouped_regen.pdf"
    r_toc = regenerate_toc(out, regen)
    assert r_toc["entries"] >= 2

    with pytest.raises(ProductionRefusal) as exc_miss:
        assemble_documents([{"kind": "document", "sourcePath": str(tmp_path / "missing.pdf")}], tmp_path / "bad.pdf")
    assert exc_miss.value.code == "MISSING_SOURCE"


def test_attachments_collision_portfolio_and_manifest(tmp_path: Path):
    base = _make_doc(tmp_path / "base.pdf", "Base Doc")
    att1 = tmp_path / "notes.txt"
    att1.write_text("Synthetic audit note $8,175.00", encoding="utf-8")

    with_att = tmp_path / "with_att.pdf"
    add_attachment(base, with_att, attachment_path=att1, description="Audit note")
    assert inspect_attachments(with_att)["count"] == 1

    ext_dir = tmp_path / "extracted"
    r_ext = extract_attachments(with_att, ext_dir)
    assert r_ext["extractedCount"] == 1
    assert (ext_dir / "notes.txt").read_text(encoding="utf-8") == "Synthetic audit note $8,175.00"

    with pytest.raises(ProductionRefusal) as exc_col:
        extract_attachments(with_att, ext_dir, collision_policy="refuse")
    assert exc_col.value.code == "ATTACHMENT_COLLISION"

    removed = tmp_path / "no_att.pdf"
    remove_attachment(with_att, removed, name="notes.txt")
    assert inspect_attachments(removed)["count"] == 0

    port = tmp_path / "portfolio.pdf"
    create_portfolio([
        {"sourcePath": str(base), "description": "Financial statements", "category": "Statements"},
        {"sourcePath": str(att1), "description": "Supporting notes", "category": "Notes"},
    ], port, title="Audit Portfolio")
    pinsp = inspect_portfolio(port)
    assert pinsp["isPortfolio"] is True
    assert pinsp["itemCount"] == 2

    man_p = tmp_path / "assembly.json"
    save_assembly_manifest({"title": "FY2025", "items": [{"sourcePath": str(base)}]}, man_p)
    loaded = load_assembly_manifest(man_p)
    assert loaded["title"] == "FY2025"
