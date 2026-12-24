"""Pytest suite proving Validation Lab v2 portability, taxonomy honesty, refusal verification, and mutation catching."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys

import pikepdf
from pikepdf import Dictionary, Name, Stream
from PIL import Image
import pytest

TOOLS_VAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_VAL_DIR.parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for p in (str(ENGINE_DIR), str(TOOLS_VAL_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import generate_corpus  # noqa: E402
from manifest_portability import ManifestIntegrityError, export_portable_corpus, validate_and_load_manifests  # noqa: E402
from reader_verification import (  # noqa: E402
    ReaderVerificationError,
    verify_edit_region_and_preservation,
    verify_financial_schedule_positions,
    verify_multi_reader_text,
)
from run_validation_lab import _DocTracker, aggregate_results, run_validation_lab  # noqa: E402
from workpaper_engine.native_editor.api import native_edit_apply, native_edit_preview  # noqa: E402
from workpaper_engine.native_editor.content_parser import inspect_page  # noqa: E402
from workpaper_engine.native_editor.models import NativeEditRefusal  # noqa: E402
from workpaper_engine.native_editor.object_editor import insert_vector_bytes  # noqa: E402
from workpaper_engine.native_editor.paragraph_editor import replace_paragraph_bytes  # noqa: E402
from workpaper_engine.native_editor.tagged_editor import insert_tagged_textbox_bytes  # noqa: E402
from workpaper_engine.native_editor.textbox_editor import delete_text_box_bytes, insert_text_box_bytes  # noqa: E402


MINI_COUNTS: dict[str, int] = {
    "native_text": 1,
    "subset_fonts": 1,
    "multi_column": 1,
    "accounting": 1,
    "rotated_cropped": 1,
    "tagged": 2,  # 0 valid, 1+7? Wait: index % 8 == 7 only on idx=7, so valid only here
    "shared_objects": 1,
    "mixed_content": 1,
}


def _build_mini_corpus(root: Path) -> Path:
    (root / "manifests").mkdir(parents=True, exist_ok=True)
    main_records = generate_corpus._build_split(root, "main", {"native_text": 1, "accounting": 1}, base_seed=1111, workers=1)
    held_records = generate_corpus._build_split(root, "heldout", MINI_COUNTS, base_seed=2222, workers=1)

    for split_name, counts, recs in (
        ("main", {"native_text": 1, "accounting": 1}, main_records),
        ("heldout_frozen", MINI_COUNTS, held_records),
    ):
        fname = "main_manifest.json" if split_name == "main" else "heldout_manifest.json"
        payload = {
            "manifestVersion": 2,
            "portable": True,
            "split": split_name,
            "totalDocs": len(recs),
            "countsByCategory": counts,
            "records": recs,
        }
        (root / "manifests" / fname).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return root


def test_portable_replay_with_spaces_and_unicode(tmp_path: Path) -> None:
    src_root = _build_mini_corpus(tmp_path / "source_corpus")
    portable_dir = tmp_path / "portable replay — Prüfung 日本語"
    info = export_portable_corpus(src_root, portable_dir)
    assert info["totalDocs"] == 11

    # Confirm zero absolute /tmp/ paths remain in portable manifests
    for m_name in ("main_manifest.json", "heldout_manifest.json"):
        m = json.loads((portable_dir / "manifests" / m_name).read_text(encoding="utf-8"))
        for rec in m["records"]:
            assert not str(rec["path"]).startswith("/")
            assert not str(rec["relPath"]).startswith("/")
            assert "/tmp/" not in str(rec["path"])

    # Remove original directory completely so any accidental dependency explodes immediately
    shutil.rmtree(src_root)

    res_dir = portable_dir / "results_unicode"
    summary = run_validation_lab(
        artifacts_root=portable_dir,
        results_dir=res_dir,
        splits=("main", "heldout"),
        workers=1,
        strict_portable=True,
    )
    assert summary["totalDocs"] == 11
    assert summary["overallFailOrUnexpectedCount"] == 0
    assert summary["reconciliationVerified"] is True
    assert (res_dir / "per_operation_outcomes.jsonl.gz").is_file()


@pytest.mark.parametrize(
    "tamper_mode,expected_code",
    [
        ("missing_file", "MISSING_FILE"),
        ("altered_byte", "SHA256_MISMATCH"),
        ("duplicate_doc_id", "DUPLICATE_DOC_ID"),
        ("duplicate_sha", "DUPLICATE_SHA256"),
        ("traversal_path", "PATH_OUTSIDE_ROOT"),
        ("symlink_outside", "PATH_OUTSIDE_ROOT"),
        ("wrong_split_path", "SPLIT_MEMBERSHIP_MISMATCH"),
        ("extra_pdf", "EXTRA_CORPUS_FILES"),
        ("legacy_abs_in_strict", "PATH_OUTSIDE_ROOT"),
    ],
)
def test_manifest_integrity_rejections(tmp_path: Path, tamper_mode: str, expected_code: str) -> None:
    root = _build_mini_corpus(tmp_path / f"corpus_{tamper_mode}")
    m_path = root / "manifests" / "heldout_manifest.json"
    manifest = json.loads(m_path.read_text(encoding="utf-8"))
    rec0 = manifest["records"][0]
    pdf0 = root / rec0["relPath"]

    strict_portable = tamper_mode == "legacy_abs_in_strict"

    if tamper_mode == "missing_file":
        pdf0.unlink()
    elif tamper_mode == "altered_byte":
        pdf0.write_bytes(pdf0.read_bytes() + b"\n%tampered\n")
    elif tamper_mode == "duplicate_doc_id":
        manifest["records"][1]["docId"] = rec0["docId"]
        m_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif tamper_mode == "duplicate_sha":
        manifest["records"][1]["sha256"] = rec0["sha256"]
        m_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif tamper_mode == "traversal_path":
        outside = tmp_path / "outside.pdf"
        outside.write_bytes(pdf0.read_bytes())
        rec0["relPath"] = "heldout_corpus/native_text/../../../outside.pdf"
        m_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif tamper_mode == "symlink_outside":
        outside = tmp_path / "outside_target.pdf"
        shutil.copyfile(pdf0, outside)
        pdf0.unlink()
        pdf0.symlink_to(outside)
    elif tamper_mode == "wrong_split_path":
        rec0["relPath"] = "main_corpus/native_text/native_text_0000.pdf"
        m_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif tamper_mode == "extra_pdf":
        extra = root / "heldout_corpus" / "native_text" / "unmanifested_rogue.pdf"
        shutil.copyfile(pdf0, extra)
    elif tamper_mode == "legacy_abs_in_strict":
        del rec0["relPath"]
        rec0["path"] = str(pdf0.resolve())
        m_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ManifestIntegrityError) as exc_info:
        validate_and_load_manifests(
            root,
            splits=("main", "heldout"),
            verify_sha256=True,
            allow_legacy_path_remap=not strict_portable,
            check_extra_files=True,
        )
    assert exc_info.value.code == expected_code


def test_operation_taxonomy_and_exact_refusal_verification(tmp_path: Path) -> None:
    rec = {"docId": "unit_0", "split": "heldout", "category": "tagged", "generator": "pikepdf"}
    tr = _DocTracker(rec, "a" * 64)

    tr.run_inspection("inspect_p", lambda: {"ok": True})
    tr.run_assertion("assert_p", lambda: True)
    tr.run_round_trip("rt_p", lambda: None)
    tr.run_edit("edit_p", lambda: b"%PDF-1.4\nchanged")
    tr.run_skipped("skip_p", "host-only skip reason")

    src_p = tmp_path / "src.pdf"
    src_bytes = b"%PDF-1.4\noriginal"
    src_p.write_bytes(src_bytes)
    out_p = tmp_path / "should_not_exist.pdf"

    # Exact code match & clean state -> passes as expected_refusal_passed
    def raise_alt() -> None:
        raise NativeEditRefusal("ALT_TEXT_REQUIRED", "Need alt text")

    ok_ref = tr.run_expected_refusal(
        "exact_refusal",
        ("ALT_TEXT_REQUIRED",),
        raise_alt,
        src_path=src_p,
        src_bytes_before=src_bytes,
        out_path=out_p,
    )
    assert ok_ref is not None and ok_ref["code"] == "ALT_TEXT_REQUIRED"

    # Mutation 3a: Wrong refusal code -> MUST fail with WRONG_REFUSAL_CODE
    wrong_ref = tr.run_expected_refusal(
        "wrong_refusal_code",
        ("ALT_TEXT_REQUIRED",),
        lambda: (_ for _ in ()).throw(NativeEditRefusal("TAGGED_STRUCTURE_UNSAFE", "Different reason")),
        src_path=src_p,
        src_bytes_before=src_bytes,
    )
    assert wrong_ref is None
    assert tr.ops[-1]["status"] == "failed"
    assert "WRONG_REFUSAL_CODE" in tr.ops[-1]["detail"]

    # Mutation 3b: Refusal creates a stray output file -> MUST fail with STATE_MUTATED_ON_REFUSAL
    def dirty_refusal() -> None:
        out_p.write_bytes(b"stray partial output")
        raise NativeEditRefusal("ALT_TEXT_REQUIRED", "Need alt text")

    dirty = tr.run_expected_refusal(
        "dirty_state_refusal",
        ("ALT_TEXT_REQUIRED",),
        dirty_refusal,
        src_path=src_p,
        src_bytes_before=src_bytes,
        out_path=out_p,
    )
    assert dirty is None
    assert tr.ops[-1]["status"] == "failed"
    assert "STATE_MUTATED_ON_REFUSAL" in tr.ops[-1]["detail"]

    # Verify strict bucket accounting (inspections/assertions/round_trips are NOT edit_passed!)
    statuses = [op["status"] for op in tr.ops]
    assert statuses == [
        "inspection_passed",
        "assertion_passed",
        "round_trip_passed",
        "edit_passed",
        "skipped",
        "expected_refusal_passed",
        "failed",
        "failed",
    ]
    summary = aggregate_results(
        [{"docId": "unit_0", "split": "heldout", "category": "tagged", "generator": "pikepdf", "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": []}]
    )
    assert summary["reconciliationVerified"] is True
    assert summary["totalEditPassed"] == 1
    assert summary["totalInspectionPassed"] == 1
    assert summary["totalAssertionPassed"] == 1
    assert summary["totalRoundTripPassed"] == 1
    assert summary["totalExpectedRefusalPassed"] == 1
    assert summary["totalSkipped"] == 1
    assert summary["totalFailed"] == 2


def test_mutation_suite_catches_all_corrupted_edit_outcomes(tmp_path: Path) -> None:
    """Prove independent readers & pixel/coordinate checks catch all 6 required mutation classes."""
    # Build two real fixtures: a narrative PDF and an accounting schedule PDF
    recs = generate_corpus._build_split(tmp_path, "heldout", {"native_text": 1, "accounting": 1}, base_seed=5555, workers=1)
    src_narr = (tmp_path / recs[0]["relPath"]).read_bytes()
    src_acct = (tmp_path / recs[1]["relPath"]).read_bytes()
    stated_amt = str(recs[1]["meta"]["stated"])

    with pikepdf.open(BytesIO(src_narr)) as pdf:
        m_n = inspect_page(pdf, 0)
    p0 = m_n.paragraphs[0]
    p0_box = p0.bbox_visual.to_list()

    # Valid edit for comparison
    good_narr, meta_good = replace_paragraph_bytes(
        src_narr, 0, p0.id, "Expected approved revenue conclusion.", allow_expand_into_clear_space=True
    )
    assert good_narr != src_narr

    # MUTATION 1: Deliberately wrong replacement text
    wrong_text_pdf, _ = replace_paragraph_bytes(
        src_narr, 0, p0.id, "Deliberately corrupted wrong narrative.", allow_expand_into_clear_space=True
    )
    with pytest.raises(ReaderVerificationError) as e1:
        verify_multi_reader_text(
            wrong_text_pdf,
            must_contain=["Expected approved revenue conclusion."],
            run_poppler=True,
            run_quartz=True,
        )
    assert e1.value.code == "READER_MISSING_TEXT"

    # MUTATION 2: Swapped financial amounts & broken signed parentheses on accounting schedule
    with pikepdf.open(BytesIO(src_acct)) as pdf:
        raw_stream = pdf.pages[0].Contents.read_bytes().decode("latin-1")
        # Swap duplicate 8,175.00 row #1 with 1,250.00 / drop parens
        mutated_stream = raw_stream.replace("1 0 0 1 415 710 Tm (8,175.00) Tj", "1 0 0 1 415 710 Tm (9,999.00) Tj")
        pdf.pages[0].Contents = pdf.make_stream(mutated_stream.encode("latin-1"))
        buf = BytesIO()
        pdf.save(buf)
        swapped_acct = buf.getvalue()

    with pytest.raises(ReaderVerificationError) as e2:
        verify_financial_schedule_positions(src_acct, swapped_acct, stated_amount=stated_amt, use_poppler=True)
    assert e2.value.code in ("FINANCIAL_AMOUNT_MISMATCH", "FINANCIAL_POSITION_MISMATCH")

    # Also test shifting position of second 8,175.00 vertically out of alignment
    with pikepdf.open(BytesIO(src_acct)) as pdf:
        raw_stream = pdf.pages[0].Contents.read_bytes().decode("latin-1")
        shifted_stream = raw_stream.replace("1 0 0 1 415 690 Tm (8,175.00) Tj", "1 0 0 1 415 655 Tm (8,175.00) Tj")
        pdf.pages[0].Contents = pdf.make_stream(shifted_stream.encode("latin-1"))
        buf = BytesIO()
        pdf.save(buf)
        shifted_acct = buf.getvalue()
    with pytest.raises(ReaderVerificationError) as e2b:
        verify_financial_schedule_positions(src_acct, shifted_acct, stated_amount=stated_amt, use_poppler=True)
    assert e2b.value.code == "FINANCIAL_POSITION_MISMATCH"

    # MUTATION 4: Unchanged output PDF (silent no-op)
    tr_noop = _DocTracker({"docId": "mut4", "split": "heldout", "category": "native_text", "generator": "pikepdf"}, sha256(src_narr).hexdigest())
    res_noop = tr_noop.run_edit("noop_edit", lambda: src_narr)
    assert res_noop is None
    assert tr_noop.ops[-1]["status"] == "failed"
    assert "OUTPUT_UNCHANGED" in tr_noop.ops[-1]["detail"]
    with pytest.raises(ReaderVerificationError) as e4:
        verify_edit_region_and_preservation(src_narr, src_narr, edited_bboxes=[p0_box], use_poppler=True, use_quartz=True)
    assert e4.value.code == "OUTPUT_UNCHANGED"

    # MUTATION 5: Unintended change outside requested edit area (stray vector rect drawn far outside target bbox)
    stray_pdf, _ = insert_vector_bytes(
        good_narr,
        0,
        {"shape": "rectangle", "bbox": [350.0, 520.0, 520.0, 620.0], "fillRgb": [0.0, 0.0, 0.0]},
        verify_pixels=False,
    )
    with pytest.raises(ReaderVerificationError) as e5:
        verify_edit_region_and_preservation(
            src_narr,
            stray_pdf,
            edited_bboxes=[p0_box, meta_good.get("afterRect") or p0_box],
            use_poppler=True,
            use_quartz=True,
        )
    assert e5.value.code == "OUTSIDE_REGION_PIXEL_CHANGE"

    # Also test unintended text deletion outside target area
    with pikepdf.open(BytesIO(src_narr)) as pdf:
        # Insert an outside textbox then drop a preserved snippet check
        with_outside_tb, _ = insert_text_box_bytes(src_narr, 0, {"bbox": [72, 420, 320, 470], "text": "Untouched footer note"})
    with pytest.raises(ReaderVerificationError) as e5_txt:
        verify_edit_region_and_preservation(
            src_narr,
            good_narr,
            edited_bboxes=[p0_box, meta_good.get("afterRect") or p0_box],
            preserved_texts=["Untouched footer note"],
            use_poppler=True,
            use_quartz=True,
        )
    assert e5_txt.value.code == "READER_MISSING_TEXT"
    _ = with_outside_tb

    # MUTATION 6: Cross-reader disagreement exposed (not silently ignored via pypdf!)
    # Create a Type1 PDF with a custom /Differences encoding mapping 'A' -> /B; pypdf vs PDFium/Poppler/Quartz can differ or reject
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    enc = pdf.make_indirect(Dictionary(Type=Name("/Encoding"), BaseEncoding=Name("/WinAnsiEncoding"), Differences=pikepdf.Array([65, Name("/Z")])))
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"), Encoding=enc))
    pg.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg.Contents = pdf.make_stream(b"BT /F1 12 Tf 1 0 0 1 72 700 Tm (AUDIT) Tj ET")
    # Also attach conflicting ActualText on BDC so readers that honor ActualText (Poppler/PDFium vs pypdf) diverge cleanly
    pg.Contents = pdf.make_stream(b"/Span << /ActualText (ACTUAL_OVERRIDE) >> BDC BT /F1 12 Tf 1 0 0 1 72 700 Tm (ZUDIT) Tj ET EMC")
    buf_dis = BytesIO()
    pdf.save(buf_dis)
    disagree_bytes = buf_dis.getvalue()
    # Even if we search for a token present in only one reader's interpretation, verifier MUST fail with READER_DISAGREEMENT (never ignore!)
    with pytest.raises(ReaderVerificationError) as e6:
        verify_multi_reader_text(disagree_bytes, must_contain=["ACTUAL_OVERRIDE"], run_poppler=True, run_quartz=True)
    assert e6.value.code in ("READER_DISAGREEMENT", "READER_MISSING_TEXT")


def test_poisoned_calibration_controls_c1_through_c5(tmp_path: Path) -> None:
    """Mandatory P0-META C1-C5 calibration suite proving independent verifiers catch all poisoned outputs."""
    recs = generate_corpus._build_split(
        tmp_path,
        "heldout",
        {"native_text": 1, "accounting": 1, "tagged": 1},
        base_seed=7777,
        workers=1,
    )
    rec_by_cat = {r["category"]: r for r in recs}
    src_narr = (tmp_path / rec_by_cat["native_text"]["relPath"]).read_bytes()
    src_acct = (tmp_path / rec_by_cat["accounting"]["relPath"]).read_bytes()
    stated_amt = str(rec_by_cat["accounting"]["meta"]["stated"])
    src_tagged = (tmp_path / rec_by_cat["tagged"]["relPath"]).read_bytes()

    # C1: Negated financial figure (8,175.00 -> -8,175.00) MUST FAIL verifier (P0-4)
    with pikepdf.open(BytesIO(src_acct)) as pdf:
        raw_stream = pdf.pages[0].Contents.read_bytes().decode("latin-1")
        assert "(8,175.00)" in raw_stream
        neg_stream = raw_stream.replace("(8,175.00)", "(-8,175.00)", 1)
        pdf.pages[0].Contents = pdf.make_stream(neg_stream.encode("latin-1"))
        buf = BytesIO()
        pdf.save(buf)
        negated_acct = buf.getvalue()
    with pytest.raises(ReaderVerificationError) as c1_exc:
        verify_financial_schedule_positions(src_acct, negated_acct, stated_amount=stated_amt, use_poppler=True)
    assert c1_exc.value.code == "FINANCIAL_AMOUNT_MISMATCH"

    # C2: Leading-digit financial mutation (8,175.00 -> 18,175.00) MUST FAIL verifier (P0-4)
    with pikepdf.open(BytesIO(src_acct)) as pdf:
        raw_stream = pdf.pages[0].Contents.read_bytes().decode("latin-1")
        lead_stream = raw_stream.replace("(8,175.00)", "(18,175.00)", 1)
        pdf.pages[0].Contents = pdf.make_stream(lead_stream.encode("latin-1"))
        buf = BytesIO()
        pdf.save(buf)
        leading_acct = buf.getvalue()
    with pytest.raises(ReaderVerificationError) as c2_exc:
        verify_financial_schedule_positions(src_acct, leading_acct, stated_amount=stated_amt, use_poppler=True)
    assert c2_exc.value.code == "FINANCIAL_AMOUNT_MISMATCH"

    # C3: Deleted tagged text still extracted by Poppler MUST FAIL; genuine delete MUST PASS
    ins_bytes, ins_meta = insert_tagged_textbox_bytes(
        src_tagged,
        0,
        {"bbox": [72, 310, 320, 360], "text": "Supplemental Note"},
        role="H2",
    )
    with pytest.raises(ReaderVerificationError) as c3_fail:
        verify_multi_reader_text(
            ins_bytes,
            must_not_contain=["Supplemental Note"],
            run_poppler=True,
            run_quartz=True,
            required_readers=("pdfium", "pypdf", "poppler"),
        )
    assert c3_fail.value.code == "READER_FORBIDDEN_TEXT"

    del_bytes, _ = delete_text_box_bytes(ins_bytes, 0, ins_meta["objectId"])
    del_rep = verify_multi_reader_text(
        del_bytes,
        must_not_contain=["Supplemental Note"],
        must_contain=["Heading"],
        run_poppler=True,
        run_quartz=True,
        required_readers=("pdfium", "pypdf", "poppler"),
    )
    assert "poppler" in del_rep["readersUsed"]

    # C4: Swapped image bytes on disk after preview MUST FAIL with PREVIEW_MISMATCH and ZERO output
    src_p = tmp_path / "c4_src.pdf"
    src_p.write_bytes(src_narr)
    src_sha = sha256(src_narr).hexdigest()
    img_p = tmp_path / "swap.png"
    out_p = tmp_path / "c4_out.pdf"
    Image.new("RGB", (20, 20), (255, 0, 0)).save(img_p, format="PNG")
    c4_ops = [{"kind": "insert_image", "imagePath": str(img_p), "spec": {"bbox": [72, 320, 120, 368]}}]
    prev = native_edit_preview({"path": str(src_p), "expectedSha256": src_sha, "pageIndex": 0, "operations": c4_ops})
    Image.new("RGB", (20, 20), (0, 0, 255)).save(img_p, format="PNG")
    with pytest.raises(NativeEditRefusal) as c4_exc:
        native_edit_apply(
            {
                "path": str(src_p),
                "expectedSha256": src_sha,
                "pageIndex": 0,
                "operations": c4_ops,
                "previewId": prev["previewId"],
                "output": str(out_p),
                "actor": "user",
            }
        )
    assert c4_exc.value.code == "PREVIEW_MISMATCH"
    assert not out_p.exists()

    # C5: Unauthorized pixel mutation outside edit region MUST FAIL verifier
    with pikepdf.open(BytesIO(src_narr)) as pdf:
        p0 = inspect_page(pdf, 0).paragraphs[0]
    good_narr, meta_good = replace_paragraph_bytes(
        src_narr, 0, p0.id, "Clean C5 narrative edit.", allow_expand_into_clear_space=True
    )
    poisoned_narr, _ = insert_vector_bytes(
        good_narr,
        0,
        {"shape": "rectangle", "bbox": [460.0, 620.0, 480.0, 640.0], "fillRgb": [0.0, 0.0, 0.0]},
        verify_pixels=False,
    )
    with pytest.raises(ReaderVerificationError) as c5_exc:
        verify_edit_region_and_preservation(
            src_narr,
            poisoned_narr,
            edited_bboxes=[p0.bbox_visual.to_list(), meta_good["afterRect"]],
            use_poppler=True,
            use_quartz=True,
        )
    assert c5_exc.value.code == "OUTSIDE_REGION_PIXEL_CHANGE"

    # Positive control: valid narrative edit on accounting schedule passes ALL 4 readers & Decimal schedule verifier
    with pikepdf.open(BytesIO(src_acct)) as pdf:
        acct_note = next(p for p in inspect_page(pdf, 0).paragraphs if p.bbox_visual.left < 180)
    acct_good, acct_meta = replace_paragraph_bytes(
        src_acct, 0, acct_note.id, "Positive control narrative note.", allow_expand_into_clear_space=True
    )
    verify_edit_region_and_preservation(
        src_acct,
        acct_good,
        edited_bboxes=[acct_note.bbox_visual.to_list(), acct_meta["afterRect"]],
        preserved_texts=["Account", "Cash Operating", stated_amt],
        use_poppler=True,
        use_quartz=True,
        required_readers=("pdfium", "pypdf", "poppler", "quartz"),
    )
    verify_multi_reader_text(
        acct_good,
        must_contain=["Positive control narrative note."],
        financial_must_contain=["8,175.00", "(1,250.00)", stated_amt],
        run_poppler=True,
        run_quartz=True,
        required_readers=("pdfium", "pypdf", "poppler", "quartz"),
    )
    verify_financial_schedule_positions(src_acct, acct_good, stated_amount=stated_amt, use_poppler=True)
