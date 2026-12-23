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

from workpaper_engine import split_pdf as split_pdf_module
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
    assert prev["parts"][0]["omitted_bookmarks"] == 0
    assert prev["kept_bookmarks"] == 3
    assert prev["omitted_bookmarks"] == 0
    assert any("link(s) will be removed" in w and "another part" in w for w in prev["warnings"])
    assert not any("bookmark" in w.lower() and "removed" in w.lower() for w in prev["warnings"])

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


# ---------------------------------------------------------------- SPL-1: isolation & form refusal
def test_spl1_form_refused_and_comment_reply_does_not_leak(tmp_path: Path):
    # (a) 2-page PDF with shared parent form field -> refused, no output written
    base = _make_multipage_pdf(tmp_path / "form_base.pdf", count=2)
    form_pdf = tmp_path / "shared_form.pdf"
    with pikepdf.open(base) as pdf:
        parent = pdf.make_indirect(Dictionary(FT=Name("/Tx"), T=String("SharedSSN"), V=String("999-00-1234")))
        w1 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([72, 600, 200, 620]), Parent=parent, P=pdf.pages[0].obj,
        ))
        w2 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([72, 600, 200, 620]), Parent=parent, P=pdf.pages[1].obj,
        ))
        parent[Name("/Kids")] = Array([w1, w2])
        pdf.pages[0].obj[Name("/Annots")] = Array([w1])
        pdf.pages[1].obj[Name("/Annots")] = Array([w2])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent]))
        pdf.save(form_pdf)

    with pytest.raises(SplitRefusal) as exc_form:
        split_pdf_info({"path": str(form_pdf)})
    assert exc_form.value.code == "SPLIT_UNSUPPORTED_FORM"

    # (b) 2-page PDF with comment on page 2 and /IRT reply on page 1 -> zero leak of page 2 text
    reply_pdf = tmp_path / "cross_reply.pdf"
    with pikepdf.open(base) as pdf:
        p2_comment = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([72, 600, 92, 620]),
            Contents=String("SECRET_PAGE_2_COMMENT"),
            P=pdf.pages[1].obj,
        ))
        p1_reply = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([72, 600, 92, 620]),
            Contents=String("Page 1 reply text"),
            IRT=p2_comment, RT=Name("/R"),
            P=pdf.pages[0].obj,
        ))
        p1_local_reply = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([100, 600, 120, 620]),
            Contents=String("Page 1 local follow-up"),
            IRT=p1_reply, RT=Name("/R"),
            P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([p1_reply, p1_local_reply])
        pdf.pages[1].obj[Name("/Annots")] = Array([p2_comment])
        pdf.save(reply_pdf)

    out_dir = tmp_path / "out_reply"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(reply_pdf)})
    prev = split_pdf(
        {"path": str(reply_pdf), "source_sha256": info["source_sha256"], "mode": "every_n", "pages_per_part": 1, "output_dir": str(out_dir)},
        apply=False,
    )
    assert any("reply link" in w.lower() and "detach" in w.lower() for w in prev["warnings"])
    applied = split_pdf(
        {
            "path": str(reply_pdf), "source_sha256": info["source_sha256"],
            "mode": "every_n", "pages_per_part": 1, "output_dir": str(out_dir),
            "preview_id": prev["preview_id"],
        },
        apply=True,
    )
    p1_bytes = Path(applied["outputs"][0]["path"]).read_bytes()
    assert b"SECRET_PAGE_2_COMMENT" not in p1_bytes
    with pikepdf.open(applied["outputs"][0]["path"]) as p1:
        p1_annots = list(p1.pages[0].obj.get(Name("/Annots"), []))
        assert len(p1_annots) == 2
        assert Name("/IRT") not in p1_annots[0]
        assert p1_annots[1][Name("/IRT")].objgen == p1_annots[0].objgen
        assert not any(
            isinstance(obj, Dictionary) and obj.get(Name("/Contents")) == String("SECRET_PAGE_2_COMMENT")
            for obj in p1.objects
        )


# ---------------------------------------------------------------- SPL-3: named destinations
def test_spl3_named_destinations_names_tree_and_legacy_dict(tmp_path: Path):
    base = _make_multipage_pdf(tmp_path / "named_base.pdf", count=4)
    named_pdf = tmp_path / "named_dests.pdf"
    with pikepdf.open(base) as pdf:
        # /Names /Dests tree + legacy /Dests dictionary
        d1 = Array([pdf.pages[0].obj, Name("/Fit")])
        d2 = Dictionary(D=Array([pdf.pages[1].obj, Name("/Fit")]))
        d3 = Array([pdf.pages[2].obj, Name("/Fit")])
        pdf.Root[Name("/Names")] = Dictionary(
            Dests=Dictionary(Names=Array([String("chap1"), d1, String("sub2"), d2]))
        )
        pdf.Root[Name("/Dests")] = Dictionary(chap2=d3)

        bm1 = pdf.make_indirect(Dictionary(Title=String("Chapter One"), Dest=String("chap1")))
        bm2 = pdf.make_indirect(Dictionary(Title=String("Chapter Two"), A=Dictionary(S=Name("/GoTo"), D=Name("/chap2"))))
        bm1[Name("/Next")] = bm2
        bm2[Name("/Prev")] = bm1
        pdf.Root[Name("/Outlines")] = pdf.make_indirect(Dictionary(Type=Name("/Outlines"), First=bm1, Last=bm2, Count=2))
        bm1[Name("/Parent")] = pdf.Root[Name("/Outlines")]
        bm2[Name("/Parent")] = pdf.Root[Name("/Outlines")]

        intra_link = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"),
            Rect=Array([72, 620, 200, 640]),
            A=Dictionary(S=Name("/GoTo"), D=String("sub2")),
            P=pdf.pages[0].obj,
        ))
        remote_link = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"),
            Rect=Array([72, 580, 200, 600]),
            A=Dictionary(S=Name("/GoToR"), F=String("other.pdf"), D=Array([0, Name("/Fit")])),
            P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([intra_link, remote_link])
        pdf.save(named_pdf)

    out_dir = tmp_path / "out_named"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(named_pdf)})
    assert [(b["title"], b["page"]) for b in info["top_level_bookmarks"]] == [("Chapter One", 1), ("Chapter Two", 3)]
    prev = split_pdf(
        {"path": str(named_pdf), "source_sha256": info["source_sha256"], "mode": "bookmarks", "output_dir": str(out_dir)},
        apply=False,
    )
    assert [p["page_indices"] for p in prev["parts"]] == [[0, 1], [2, 3]]
    assert prev["kept_links"] == 1
    assert prev["omitted_links"] == 1
    assert prev["omitted_bookmarks"] == 0

    applied = split_pdf(
        {
            "path": str(named_pdf), "source_sha256": info["source_sha256"],
            "mode": "bookmarks", "output_dir": str(out_dir), "preview_id": prev["preview_id"],
        },
        apply=True,
    )
    with pikepdf.open(applied["outputs"][0]["path"]) as p1:
        annots = list(p1.pages[0].obj.get(Name("/Annots"), []))
        assert len(annots) == 1
        assert annots[0][Name("/A")][Name("/S")] == Name("/GoTo")
        assert annots[0][Name("/A")][Name("/D")][0].objgen == p1.pages[1].obj.objgen
        with p1.open_outline() as ol:
            assert [it.title for it in ol.root] == ["Chapter One"]


# ---------------------------------------------------------------- SPL-4: accurate bookmark loss counts
def test_spl4_three_chapters_reports_zero_lost_bookmarks(tmp_path: Path):
    src = _make_multipage_pdf(
        tmp_path / "three_chapters.pdf",
        count=3,
        bookmarks=[("Chapter 1", 0), ("Chapter 2", 1), ("Chapter 3", 2)],
    )
    out_dir = tmp_path / "out_ch"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    prev = split_pdf(
        {"path": str(src), "source_sha256": info["source_sha256"], "mode": "bookmarks", "output_dir": str(out_dir)},
        apply=False,
    )
    assert len(prev["parts"]) == 3
    assert prev["kept_bookmarks"] == 3
    assert prev["omitted_bookmarks"] == 0
    assert all(p["omitted_bookmarks"] == 0 for p in prev["parts"])
    assert not any("bookmark" in w.lower() and "removed" in w.lower() for w in prev["warnings"])

    # Now add one unlinked bookmark -> exactly 1 lost bookmark reported
    with_dead = tmp_path / "three_plus_dead.pdf"
    with pikepdf.open(src) as pdf:
        with pdf.open_outline() as ol:
            ol.root.append(OutlineItem("No Destination"))
        pdf.save(with_dead)
    info2 = split_pdf_info({"path": str(with_dead)})
    prev2 = split_pdf(
        {"path": str(with_dead), "source_sha256": info2["source_sha256"], "mode": "bookmarks", "output_dir": str(out_dir)},
        apply=False,
    )
    assert prev2["kept_bookmarks"] == 3
    assert prev2["omitted_bookmarks"] == 1
    assert any("1 bookmark(s) have no page destination" in w for w in prev2["warnings"])


# ---------------------------------------------------------------- SPL-5: loss disclosures
def test_spl5_discloses_tag_and_attachment_loss(tmp_path: Path):
    base = _make_multipage_pdf(tmp_path / "loss_base.pdf", count=2)
    tagged_att = tmp_path / "tagged_attached.pdf"
    with pikepdf.open(base) as pdf:
        pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot"), K=Array()))
        pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
        ef_stream = pdf.make_stream(b"synthetic attachment")
        filespec = pdf.make_indirect(Dictionary(Type=Name("/Filespec"), F=String("note.txt"), EF=Dictionary(F=ef_stream)))
        pdf.Root[Name("/Names")] = Dictionary(EmbeddedFiles=Dictionary(Names=Array([String("note.txt"), filespec])))
        pdf.save(tagged_att)

    info = split_pdf_info({"path": str(tagged_att)})
    assert info["has_structure_tags"] is True
    assert info["has_attachments"] is True
    assert any("accessibility" in w.lower() or "structure tags" in w.lower() for w in info["warnings"])
    assert any("attachment" in w.lower() for w in info["warnings"])

    out_dir = tmp_path / "out_loss"
    out_dir.mkdir()
    prev = split_pdf(
        {"path": str(tagged_att), "source_sha256": info["source_sha256"], "mode": "every_n", "pages_per_part": 1, "output_dir": str(out_dir)},
        apply=False,
    )
    assert prev["has_structure_tags"] is True
    assert prev["has_attachments"] is True
    assert any("structure tags" in w.lower() for w in prev["warnings"])
    assert any("attachment" in w.lower() for w in prev["warnings"])


# ---------------------------------------------------------------- SPL-6: exclusive publish on all OSes
def test_spl6_publish_uses_exclusive_helper_and_rolls_back_on_race(tmp_path: Path, monkeypatch):
    from workpaper_engine import split_pdf as split_mod

    out_dir = tmp_path / "out_excl"
    out_dir.mkdir()
    calls: list[Path] = []
    real_pub = split_mod._publish_exclusively

    def spy_publish(tmp: str, dst: Path) -> None:
        calls.append(dst)
        if len(calls) == 2:
            raise FileExistsError("Simulated concurrent file creation")
        real_pub(tmp, dst)

    monkeypatch.setattr(split_mod, "_publish_exclusively", spy_publish)
    with pytest.raises(SplitRefusal) as exc:
        split_mod._publish_all_or_nothing(
            out_dir,
            [("01_a.pdf", b"%PDF-1.7\n1"), ("02_b.pdf", b"%PDF-1.7\n2")],
            before_commit=lambda: None,
        )
    assert exc.value.code == "SPLIT_OUTPUT_EXISTS"
    assert len(calls) == 2
    assert list(out_dir.iterdir()) == []


# ---------------------------------------------------------------- SPL-7: direct /V signatures
def test_spl7_refuses_direct_v_signatures_inherited_and_widgetless(tmp_path: Path):
    base = _make_multipage_pdf(tmp_path / "sig_base.pdf", count=2)

    # (a) Widget inheriting /FT /Sig from parent with direct /V dictionary
    inh_sig = tmp_path / "sig_inherited_direct_v.pdf"
    with pikepdf.open(base) as pdf:
        direct_v = Dictionary(Filter=Name("/Adobe.PPKLite"), SubFilter=Name("/adbe.pkcs7.detached"), Contents=String(b"\x01\x02"))
        parent = pdf.make_indirect(Dictionary(FT=Name("/Sig"), T=String("Signature1"), V=direct_v))
        widget = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Widget"),
            Rect=Array([72, 100, 200, 140]), Parent=parent, P=pdf.pages[0].obj,
        ))
        parent[Name("/Kids")] = Array([widget])
        pdf.pages[0].obj[Name("/Annots")] = Array([widget])
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([parent]))
        pdf.save(inh_sig)

    with pytest.raises(SplitRefusal) as exc_a:
        split_pdf_info({"path": str(inh_sig)})
    assert exc_a.value.code == "SPLIT_SIGNED_PDF"

    # (b) Signature field in /AcroForm /Fields with direct /V and NO page widget
    nowidget_sig = tmp_path / "sig_nowidget_direct_v.pdf"
    with pikepdf.open(base) as pdf:
        direct_v = Dictionary(Filter=Name("/Adobe.PPKLite"), Contents=String(b"\x01\x02"))
        field = pdf.make_indirect(Dictionary(FT=Name("/Sig"), T=String("HiddenSig"), V=direct_v))
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([field]))
        pdf.save(nowidget_sig)

    with pytest.raises(SplitRefusal) as exc_b:
        split_pdf_info({"path": str(nowidget_sig)})
    assert exc_b.value.code == "SPLIT_SIGNED_PDF"


def test_visible_attachment_icon_is_refused_in_plain_words_and_writes_nothing(tmp_path: Path) -> None:
    src = tmp_path / "icon.pdf"
    with pikepdf.Pdf.new() as pdf:
        for _ in range(2):
            pdf.add_blank_page(page_size=(300, 300))
        look = pdf.make_stream(b"1 0 0 rg 0 0 20 20 re f")
        look[Name("/Type")] = Name("/XObject")
        look[Name("/Subtype")] = Name("/Form")
        look[Name("/BBox")] = Array([0, 0, 20, 20])
        attached = Dictionary(Type=Name("/Filespec"), F=String("note.txt"), EF=Dictionary(F=pdf.make_stream(b"note")))
        pdf.pages[1].obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/FileAttachment"), Rect=Array([50, 50, 70, 70]),
            F=4, FS=attached, AP=Dictionary(N=look)))])
        pdf.save(src)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    with pytest.raises(SplitRefusal, match="Page 2 shows an attached file icon"):
        split_pdf({"path": str(src), "source_sha256": info["source_sha256"], "mode": "every_n",
                   "pages_per_part": 1, "output_dir": str(out_dir)}, apply=False)
    assert list(out_dir.iterdir()) == []


@pytest.mark.parametrize("annots", ["hidden attachment", "not a list"])
def test_attachment_icon_is_not_blamed_for_another_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, annots: str
) -> None:
    src = tmp_path / "other.pdf"
    with pikepdf.Pdf.new() as pdf:
        for _ in range(2):
            pdf.add_blank_page(page_size=(300, 300))
        attached = Dictionary(Type=Name("/Filespec"), F=String("note.txt"), EF=Dictionary(F=pdf.make_stream(b"note")))
        pdf.pages[0].obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/FileAttachment"), Rect=Array([50, 50, 70, 70]), F=2, FS=attached,
        ))]) if annots == "hidden attachment" else 7
        pdf.save(src)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    # No two drawings ever match, so the pages differ for a reason that is not the attachment.
    drawn = iter(range(1000))
    monkeypatch.setattr(split_pdf_module, "_render_digest", lambda *_: next(drawn))
    with pytest.raises(SplitRefusal) as refused:
        split_pdf({"path": str(src), "source_sha256": info["source_sha256"], "mode": "every_n",
                   "pages_per_part": 1, "output_dir": str(out_dir)}, apply=False)
    assert refused.value.code == "SPLIT_VERIFY_FAILED"
    assert "renders differently" in str(refused.value)
    assert list(out_dir.iterdir()) == []


def test_removed_email_link_is_not_described_as_a_link_to_another_part(tmp_path: Path) -> None:
    src = tmp_path / "mail.pdf"
    with pikepdf.Pdf.new() as pdf:
        for _ in range(2):
            pdf.add_blank_page(page_size=(300, 300))
        pdf.pages[0].obj[Name("/Annots")] = Array([pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Link"), Rect=Array([50, 50, 70, 70]), Border=Array([0, 0, 0]),
            A=Dictionary(S=Name("/URI"), URI=String("mailto:someone@example.test"))))])
        pdf.save(src)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    info = split_pdf_info({"path": str(src)})
    prev = split_pdf({"path": str(src), "source_sha256": info["source_sha256"], "mode": "every_n",
                      "pages_per_part": 1, "output_dir": str(out_dir)}, apply=False)
    assert prev["omitted_links"] == 1
    assert any("email address" in w and "cross-part" not in w for w in prev["warnings"])
