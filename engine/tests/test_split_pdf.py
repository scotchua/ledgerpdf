"""Comprehensive tests for Split PDF (NAV-05): SP-1 through SP-6."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, OutlineItem, String
from PIL import Image
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.binder import export_binder
from workpaper_engine.split_pdf import SplitRefusal, safe_part_filename, split_pdf, split_pdf_info


def _make_multipage_pdf(path: Path, count: int = 6, *, bookmarks=None, links=None, rotate_map=None) -> Path:
    raw = path.with_suffix(".raw.pdf")
    c = Canvas(str(raw), pagesize=(612, 792), invariant=1)
    for i in range(count):
        c.setFont("Helvetica", 14)
        c.drawString(72, 700, f"Document Page {i + 1} Unique Token P{i + 1:02d}")
        c.setFont("Helvetica", 11)
        c.drawString(72, 670, f"Amount on page {i + 1}: ${(i + 1) * 1000:,.2f}")
        c.showPage()
    c.save()

    with pikepdf.open(raw) as pdf:
        if rotate_map:
            for idx, deg in rotate_map.items():
                pdf.pages[idx].obj[Name("/Rotate")] = deg
        if bookmarks:
            with pdf.open_outline() as outline:
                for title, target_page in bookmarks:
                    if target_page is None:
                        item = OutlineItem(title)
                        outline.root.append(item)
                    else:
                        item = OutlineItem(title, Array([pdf.pages[target_page].obj, Name("/Fit")]))
                        outline.root.append(item)
        if links:
            for src_page, dst_page, rect in links:
                annot = pdf.make_indirect(Dictionary(
                    Type=Name("/Annot"),
                    Subtype=Name("/Link"),
                    Rect=Array(rect),
                    Dest=Array([pdf.pages[dst_page].obj, Name("/Fit")]),
                ))
                existing = pdf.pages[src_page].obj.get(Name("/Annots"), Array())
                existing.append(annot)
                pdf.pages[src_page].obj[Name("/Annots")] = existing
        pdf.save(path)
    raw.unlink(missing_ok=True)
    return path


def _pdfium_text(pdf_path: Path, page_idx: int) -> str:
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        tp = doc[page_idx].get_textpage()
        try:
            return tp.get_text_range()
        finally:
            tp.close()
    finally:
        doc.close()


def _poppler_text(pdf_path: Path, page_number: int) -> str:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext not installed")
    return subprocess.run(
        ["pdftotext", "-f", str(page_number), "-l", str(page_number), "-enc", "UTF-8", str(pdf_path), "-"],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout


def _pdfium_rgb(pdf_path: Path, page_idx: int) -> np.ndarray:
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        return np.asarray(doc[page_idx].render(scale=1.0).to_pil().convert("RGB"), dtype=np.int16)
    finally:
        doc.close()


def _poppler_rgb(pdf_path: Path, page_number: int, tmp_path: Path, stem: str) -> np.ndarray:
    if not shutil.which("pdftoppm"):
        pytest.skip("pdftoppm not installed")
    subprocess.run(
        ["pdftoppm", "-r", "72", "-f", str(page_number), "-l", str(page_number), "-png", "-singlefile", str(pdf_path), str(tmp_path / stem)],
        check=True,
    )
    return np.asarray(Image.open(tmp_path / f"{stem}.png").convert("RGB"), dtype=np.int16)


# ---------------------------------------------------------------- SP-1 & SP-2
def test_sp1_sp2_every_n_verified_page_for_page_dual_readers(tmp_path: Path):
    src = _make_multipage_pdf(tmp_path / "src.pdf", count=5, rotate_map={2: 90})
    orig_bytes = src.read_bytes()
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    info = split_pdf_info({"path": str(src)})
    assert info["page_count"] == 5

    prev = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "every_n",
            "pages_per_part": 2,
            "output_dir": str(out_dir),
        },
        apply=False,
    )
    assert len(prev["parts"]) == 3
    assert [p["page_indices"] for p in prev["parts"]] == [[0, 1], [2, 3], [4]]
    assert list(out_dir.iterdir()) == []

    applied = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "every_n",
            "pages_per_part": 2,
            "output_dir": str(out_dir),
            "preview_id": prev["preview_id"],
        },
        apply=True,
    )
    assert src.read_bytes() == orig_bytes
    assert len(applied["outputs"]) == 3

    seen_pages: list[int] = []
    for part, out_info in zip(prev["parts"], applied["outputs"]):
        p_path = Path(out_info["path"])
        assert p_path.exists()
        with pikepdf.open(p_path) as pdf:
            assert len(pdf.pages) == len(part["page_indices"])
        for local_i, src_i in enumerate(part["page_indices"]):
            seen_pages.append(src_i)
            assert _pdfium_text(p_path, local_i) == _pdfium_text(src, src_i)
            assert _poppler_text(p_path, local_i + 1) == _poppler_text(src, src_i + 1)
            assert np.array_equal(_pdfium_rgb(p_path, local_i), _pdfium_rgb(src, src_i))
            assert np.array_equal(
                _poppler_rgb(p_path, local_i + 1, tmp_path, f"sp_{src_i}_out"),
                _poppler_rgb(src, src_i + 1, tmp_path, f"sp_{src_i}_src"),
            )
    assert seen_pages == [0, 1, 2, 3, 4]


# ---------------------------------------------------------------- SP-3
def test_sp3_bookmark_edge_cases_leading_duplicates_missing_and_out_of_order(tmp_path: Path):
    # Pages 0..1 before first bookmark; two bookmarks on page 2; missing-dest bookmark; out-of-order bookmark
    src = _make_multipage_pdf(
        tmp_path / "messy_outline.pdf",
        count=6,
        bookmarks=[
            ("Section B (Late)", 4),
            ("Unlinked Header", None),
            ("Section A", 2),
            ("Section A Duplicate", 2),
        ],
    )
    out_dir = tmp_path / "out_bm"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    prev = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "bookmarks",
            "output_dir": str(out_dir),
        },
        apply=False,
    )
    assert [p["page_indices"] for p in prev["parts"]] == [[0, 1], [2, 3], [4, 5]]
    assert prev["parts"][0]["title"] == "Pages before first bookmark"
    assert prev["parts"][1]["merged_titles"] == ["Section A", "Section A Duplicate"]
    assert prev["skipped_bookmarks"] == [{"title": "Unlinked Header", "reason": "no local page destination"}]
    assert any("Out-of-order" in w for w in prev["warnings"])
    assert any("Merged 2 bookmarks" in w for w in prev["warnings"])
    assert any("before the first bookmark" in w for w in prev["warnings"])

    applied = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "bookmarks",
            "output_dir": str(out_dir),
            "preview_id": prev["preview_id"],
        },
        apply=True,
    )
    assert len(applied["outputs"]) == 3

    # No-bookmark PDF refused cleanly
    no_bm = _make_multipage_pdf(tmp_path / "no_bm.pdf", count=2)
    info2 = split_pdf_info({"path": str(no_bm)})
    with pytest.raises(SplitRefusal) as exc:
        split_pdf(
            {"path": str(no_bm), "source_sha256": info2["source_sha256"], "mode": "bookmarks", "output_dir": str(out_dir)},
            apply=False,
        )
    assert exc.value.code == "SPLIT_NO_BOOKMARKS"


# ---------------------------------------------------------------- SP-4
def test_sp4_safe_filenames_no_overwrite_and_atomic_rollback(tmp_path: Path):
    used: set[str] = set()
    n1 = safe_part_filename(0, 3, "CON", used)
    n2 = safe_part_filename(1, 3, 'Q1: Revenue / Expenses * "Draft"?', used)
    n3 = safe_part_filename(2, 3, 'Q1: Revenue / Expenses * "Draft"?', used)
    assert all(ch not in n for n in (n1, n2, n3) for ch in '<>:"/\\|?*')
    assert n1.endswith(".pdf") and "_CON" not in n1.upper() or n1.startswith("01__CON")
    assert n2 != n3

    src = _make_multipage_pdf(tmp_path / "atomic.pdf", count=4)
    out_dir = tmp_path / "out_atomic"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    prev = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "every_n",
            "pages_per_part": 2,
            "output_dir": str(out_dir),
        },
        apply=False,
    )

    # Atomic rollback: simulate mid-write failure on part 2 -> ZERO files left!
    with pytest.raises(OSError):
        split_pdf(
            {
                "path": str(src),
                "source_sha256": info["source_sha256"],
                "mode": "every_n",
                "pages_per_part": 2,
                "output_dir": str(out_dir),
                "preview_id": prev["preview_id"],
            },
            apply=True,
            _fail_on_part=1,
        )
    assert list(out_dir.iterdir()) == []

    # Overwrite refusal: plant first target file -> ZERO new files written, planted file intact
    planted = out_dir / prev["parts"][0]["filename"]
    planted.write_bytes(b"keep-existing")
    with pytest.raises(SplitRefusal) as exc_ow:
        split_pdf(
            {
                "path": str(src),
                "source_sha256": info["source_sha256"],
                "mode": "every_n",
                "pages_per_part": 2,
                "output_dir": str(out_dir),
                "preview_id": prev["preview_id"],
            },
            apply=True,
        )
    assert exc_ow.value.code == "SPLIT_OUTPUT_EXISTS"
    assert planted.read_bytes() == b"keep-existing"
    assert len(list(out_dir.iterdir())) == 1


# ---------------------------------------------------------------- SP-5
def test_sp5_preserves_in_part_links_and_bookmarks_removes_cross_part(tmp_path: Path):
    src = _make_multipage_pdf(
        tmp_path / "linked.pdf",
        count=4,
        bookmarks=[
            ("Part 1", 0),
            ("Part 1 Sub", 1),
            ("Part 2", 2),
        ],
        links=[
            (0, 1, [72, 650, 200, 670]),  # intra-part (kept!)
            (0, 3, [72, 600, 200, 620]),  # cross-part (removed!)
        ],
    )
    out_dir = tmp_path / "out_links"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    prev = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "every_n",
            "pages_per_part": 2,
            "output_dir": str(out_dir),
        },
        apply=False,
    )
    assert prev["kept_links"] == 1
    assert prev["omitted_links"] == 1
    assert prev["parts"][0]["kept_links"] == 1
    assert prev["parts"][0]["omitted_links"] == 1
    assert prev["parts"][0]["kept_bookmarks"] == 2
    assert prev["parts"][0]["omitted_bookmarks"] == 1
    assert any("cross-part link" in w for w in prev["warnings"])
    assert any("cross-part bookmark" in w for w in prev["warnings"])

    applied = split_pdf(
        {
            "path": str(src),
            "source_sha256": info["source_sha256"],
            "mode": "every_n",
            "pages_per_part": 2,
            "output_dir": str(out_dir),
            "preview_id": prev["preview_id"],
        },
        apply=True,
    )
    with pikepdf.open(applied["outputs"][0]["path"]) as p1:
        annots = list(p1.pages[0].obj.get(Name("/Annots"), []))
        assert len(annots) == 1
        assert annots[0][Name("/Dest")][0].objgen == p1.pages[1].obj.objgen
        with p1.open_outline() as ol:
            titles = [it.title for it in ol.root]
            assert titles == ["Part 1", "Part 1 Sub"]


# ---------------------------------------------------------------- SP-6
def test_sp6_refuses_signed_encrypted_changed_source_and_handles_real_binder(tmp_path: Path):
    # Signed PDF refused
    signed = tmp_path / "signed.pdf"
    base = _make_multipage_pdf(tmp_path / "base.pdf", count=2)
    with pikepdf.open(base) as pdf:
        sig = pdf.make_indirect(Dictionary(
            Type=Name("/Sig"),
            ByteRange=Array([0, 10, 20, 30]),
            Contents=String(b"\x00" * 16),
        ))
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=sig)
        pdf.save(signed)
    with pytest.raises(SplitRefusal) as exc_sig:
        split_pdf_info({"path": str(signed)})
    assert exc_sig.value.code == "SPLIT_SIGNED_PDF"

    # Encrypted PDF refused
    enc = tmp_path / "encrypted.pdf"
    with pikepdf.open(base) as pdf:
        pdf.save(enc, encryption=pikepdf.Encryption(owner="o", user="u", R=4))
    with pytest.raises(SplitRefusal) as exc_enc:
        split_pdf_info({"path": str(enc)})
    assert exc_enc.value.code == "SPLIT_ENCRYPTED_PDF"

    # Changed source refused
    out_dir = tmp_path / "out_sp6"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(base)})
    prev = split_pdf(
        {"path": str(base), "source_sha256": info["source_sha256"], "mode": "every_n", "pages_per_part": 1, "output_dir": str(out_dir)},
        apply=False,
    )
    base.write_bytes(base.read_bytes() + b"\n% changed\n")
    with pytest.raises(SplitRefusal) as exc_chg:
        split_pdf(
            {
                "path": str(base),
                "source_sha256": info["source_sha256"],
                "mode": "every_n",
                "pages_per_part": 1,
                "output_dir": str(out_dir),
                "preview_id": prev["preview_id"],
            },
            apply=True,
        )
    assert exc_chg.value.code == "SPLIT_SOURCE_CHANGED"
    assert list(out_dir.iterdir()) == []

    # Real LedgerPDF binder with ticks, tape, and note -> warns, requires confirm_strip_session, strips session cleanly
    binder_src = _make_multipage_pdf(tmp_path / "b_src.pdf", count=2)
    binder_pdf = tmp_path / "binder.pdf"
    session = {
        "formatVersion": 2,
        "title": "Split Binder Test",
        "sources": [{"id": "s1", "name": binder_src.name, "pages": 2}],
        "pages": [
            {"id": "pg_1", "source": "s1", "index": 0, "rotate": 0},
            {"id": "pg_2", "source": "s1", "index": 1, "rotate": 0},
        ],
        "marks": [
            {"id": "mk_1", "page": "pg_1", "kind": "tick", "nx": 0.72, "ny": 0.22, "color": "green", "label": "PY"},
            {"id": "mk_2", "page": "pg_2", "kind": "note", "nx": 0.65, "ny": 0.35, "color": "amber", "label": "Note"},
        ],
        "tapes": [
            {
                "id": "tp_1", "page": "pg_1", "nx": 0.55, "ny": 0.55, "title": "Cash tie-out",
                "entries": [{"op": "+", "value": 1000.0, "label": "Cash"}],
            }
        ],
        "bookmarks": [],
    }
    export_binder({
        "sources": {"s1": str(binder_src)},
        "pages": session["pages"],
        "annotations": [
            {"kind": "tick", "page": "pg_1", "nx": 0.72, "ny": 0.22, "color": "green", "label": "PY"},
            {"kind": "note", "page": "pg_2", "nx": 0.65, "ny": 0.35, "color": "amber", "label": "Note"},
            {"kind": "tape", "page": "pg_1", "nx": 0.55, "ny": 0.55,
             "lines": ["Cash", "  1,000.00 T"],
             "tape": {"id": "tp_1", "title": "Cash", "entries": [{"op": "+", "value": 1000.0}]}},
        ],
        "bookmarks": [],
        "output": str(binder_pdf),
        "session": session,
    })

    b_info = split_pdf_info({"path": str(binder_pdf)})
    assert b_info["has_binder_session"] is True
    b_dir = tmp_path / "out_binder"
    b_dir.mkdir()
    b_prev = split_pdf(
        {"path": str(binder_pdf), "source_sha256": b_info["source_sha256"], "mode": "every_n", "pages_per_part": 1, "output_dir": str(b_dir)},
        apply=False,
    )
    assert b_prev["has_binder_session"] is True
    assert b_prev["will_strip_binder_session"] is True
    assert any("stripped" in w.lower() for w in b_prev["warnings"])

    with pytest.raises(SplitRefusal) as exc_conf:
        split_pdf(
            {
                "path": str(binder_pdf),
                "source_sha256": b_info["source_sha256"],
                "mode": "every_n",
                "pages_per_part": 1,
                "output_dir": str(b_dir),
                "preview_id": b_prev["preview_id"],
            },
            apply=True,
        )
    assert exc_conf.value.code == "SPLIT_CONFIRMATION_REQUIRED"
    assert list(b_dir.iterdir()) == []

    b_applied = split_pdf(
        {
            "path": str(binder_pdf),
            "source_sha256": b_info["source_sha256"],
            "mode": "every_n",
            "pages_per_part": 1,
            "output_dir": str(b_dir),
            "preview_id": b_prev["preview_id"],
            "confirm_strip_session": True,
        },
        apply=True,
    )
    assert len(b_applied["outputs"]) == 2
    for out_item in b_applied["outputs"]:
        info_out = split_pdf_info({"path": out_item["path"]})
        assert info_out["has_binder_session"] is False
