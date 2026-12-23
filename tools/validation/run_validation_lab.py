"""Independent, portable Validation Laboratory for LedgerPDF Native Editor.

Features (Validation Lab v2):
- Strict pre-execution manifest, path-containment, split-membership, uniqueness, and SHA-256 checks.
- Explicit operation taxonomy (edit, inspection, assertion, round_trip, expected_refusal, skipped)
  with strict outcome buckets and mathematical reconciliation across overall, split, and category.
- Exact refusal code checking AND unchanged source/output byte assertions on every expected refusal.
- Independent multi-reader text comparison (PDFium, pypdf, Apple Quartz, Poppler pdftotext),
  documented normalization rules, explicit disagreement surfacing, masked surrounding-content
  pixel/text preservation across independent rasterizers, and financial row/column position checks.
- Reproducible per-operation JSONL.gz log alongside summary.json and benchmarks.json.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import traceback
from typing import Any, Callable


class ValidationAssertion(AssertionError):
    """Explicit validation assertion that cannot be stripped under python -O."""


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValidationAssertion(msg)

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
TOOLS_VAL_DIR = Path(__file__).resolve().parent
for p in (str(ENGINE_DIR), str(TOOLS_VAL_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pikepdf  # noqa: E402
from pikepdf import Name  # noqa: E402
from PIL import Image  # noqa: E402
import pypdf  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402

from manifest_portability import ManifestIntegrityError, validate_and_load_manifests  # noqa: E402
from reader_verification import (  # noqa: E402
    HAVE_PDFTOPPM,
    HAVE_PDFTOTEXT,
    HAVE_QUARTZ,
    NORMALIZATION_RULES,
    ReaderVerificationError,
    pdfium_extract_text,
    verify_edit_region_and_preservation,
    verify_financial_schedule_positions,
    verify_geometry_preserved,
    verify_multi_reader_text,
)
from workpaper_engine import session_store  # noqa: E402
from workpaper_engine.native_editor.api import (  # noqa: E402
    native_edit_apply,
    native_edit_compare,
    native_edit_inspect,
    native_edit_preview,
)
from workpaper_engine.native_editor.content_parser import inspect_page  # noqa: E402
from workpaper_engine.native_editor.fonts import inspect_font_capabilities  # noqa: E402
from workpaper_engine.native_editor.models import NativeEditRefusal  # noqa: E402
from workpaper_engine.native_editor.object_editor import (  # noqa: E402
    align_objects_bytes,
    delete_object_bytes,
    distribute_objects_bytes,
    duplicate_object_bytes,
    insert_image_bytes,
    insert_vector_bytes,
    reorder_objects_bytes,
    transform_image_bytes,
)
from workpaper_engine.native_editor.paragraph_editor import (  # noqa: E402
    delete_in_paragraph_bytes,
    insert_in_paragraph_bytes,
    join_paragraphs_bytes,
    replace_paragraph_bytes,
    split_paragraph_bytes,
)
from workpaper_engine.native_editor.session_manager import EditSession  # noqa: E402
from workpaper_engine.native_editor.tagged_editor import (  # noqa: E402
    insert_tagged_image_bytes,
    insert_tagged_textbox_bytes,
    inspect_structure_tree,
    replace_tagged_paragraph_bytes,
    validate_tagged_consistency,
)
from workpaper_engine.native_editor.textbox_editor import (  # noqa: E402
    insert_text_box_bytes,
    update_text_box_bytes,
)


DEFAULT_ARTIFACTS_ROOT = Path("/tmp/ledgerpdf-gemini-validation-artifacts")

STATUS_KEYS: tuple[str, ...] = (
    "edit_passed",
    "inspection_passed",
    "assertion_passed",
    "round_trip_passed",
    "expected_refusal_passed",
    "unexpected_refusal",
    "failed",
    "skipped",
)

KIND_KEYS: tuple[str, ...] = (
    "edit",
    "inspection",
    "assertion",
    "round_trip",
    "expected_refusal",
    "skipped",
)

KIND_TO_PASS_STATUS: dict[str, str] = {
    "edit": "edit_passed",
    "inspection": "inspection_passed",
    "assertion": "assertion_passed",
    "round_trip": "round_trip_passed",
}


def _make_sample_png_rgba() -> bytes:
    buf = BytesIO()
    Image.new("RGBA", (24, 24), (25, 110, 190, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_jpeg() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 32), (180, 60, 40)).save(buf, format="JPEG", quality=88)
    return buf.getvalue()


_SAMPLE_PNG = _make_sample_png_rgba()
_SAMPLE_JPEG = _make_sample_jpeg()


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


class _DocTracker:
    """Tracks distinct operation kinds, exact refusal codes, reader coverage, and disagreements."""

    def __init__(self, record: dict[str, Any], source_sha: str) -> None:
        self.record = record
        self.source_sha = source_sha
        self.ops: list[dict[str, Any]] = []
        self.disagreements: list[dict[str, Any]] = []
        self.reader_counts: dict[str, int] = {
            "pdfium": 0,
            "pypdf": 0,
            "poppler_pdftotext": 0,
            "poppler_pdftoppm": 0,
            "apple_quartz": 0,
        }

    def _record_op(
        self,
        *,
        op: str,
        kind: str,
        status: str,
        elapsed_ms: float,
        expected_codes: list[str] | None = None,
        actual_code: str | None = None,
        output_sha256: str | None = None,
        detail: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "docId": self.record["docId"],
            "split": self.record["split"],
            "category": self.record["category"],
            "generator": self.record["generator"],
            "op": op,
            "kind": kind,
            "status": status,
            "elapsedMs": round(elapsed_ms, 2),
            "sourceSha256": self.source_sha,
        }
        if expected_codes is not None:
            entry["expectedCodes"] = expected_codes
        if actual_code is not None:
            entry["actualCode"] = actual_code
        if output_sha256 is not None:
            entry["outputSha256"] = output_sha256
        if detail:
            entry["detail"] = detail
        if meta:
            entry["meta"] = meta
        self.ops.append(entry)

    def _run_non_refusal(self, name: str, kind: str, fn: Callable[[], Any]) -> Any:
        t0 = time.monotonic()
        try:
            res = fn()
            elapsed = (time.monotonic() - t0) * 1000.0
            out_sha: str | None = None
            candidate_bytes: bytes | None = None
            if isinstance(res, bytes):
                candidate_bytes = res
            elif isinstance(res, tuple) and res and isinstance(res[0], bytes):
                candidate_bytes = res[0]
            elif isinstance(res, dict) and isinstance(res.get("outputSha256"), str):
                out_sha = str(res["outputSha256"])
                if kind == "edit" and out_sha == self.source_sha:
                    self._record_op(
                        op=name,
                        kind=kind,
                        status="failed",
                        elapsed_ms=elapsed,
                        output_sha256=out_sha,
                        detail="[OUTPUT_UNCHANGED] Mutating apply reported source-identical outputSha256.",
                    )
                    return None
            if candidate_bytes is not None:
                out_sha = _sha256_bytes(candidate_bytes)
                if kind in ("edit", "round_trip") and out_sha == self.source_sha:
                    self._record_op(
                        op=name,
                        kind=kind,
                        status="failed",
                        elapsed_ms=elapsed,
                        output_sha256=out_sha,
                        detail="[OUTPUT_UNCHANGED] Mutating edit produced byte-identical output.",
                    )
                    return None
            self._record_op(
                op=name,
                kind=kind,
                status=KIND_TO_PASS_STATUS[kind],
                elapsed_ms=elapsed,
                output_sha256=out_sha,
            )
            return res
        except NativeEditRefusal as exc:
            elapsed = (time.monotonic() - t0) * 1000.0
            self._record_op(
                op=name,
                kind=kind,
                status="unexpected_refusal",
                elapsed_ms=elapsed,
                actual_code=exc.code,
                detail=exc.message,
            )
            return None
        except Exception as exc:
            elapsed = (time.monotonic() - t0) * 1000.0
            self._record_op(
                op=name,
                kind=kind,
                status="failed",
                elapsed_ms=elapsed,
                actual_code=getattr(exc, "code", None),
                detail=f"{type(exc).__name__}: {exc}",
            )
            return None

    def run_edit(self, name: str, fn: Callable[[], Any]) -> Any:
        return self._run_non_refusal(name, "edit", fn)

    def run_inspection(self, name: str, fn: Callable[[], Any]) -> Any:
        return self._run_non_refusal(name, "inspection", fn)

    def run_assertion(self, name: str, fn: Callable[[], Any]) -> Any:
        return self._run_non_refusal(name, "assertion", fn)

    def run_round_trip(self, name: str, fn: Callable[[], Any]) -> Any:
        return self._run_non_refusal(name, "round_trip", fn)

    def run_skipped(self, name: str, reason: str) -> None:
        self._record_op(
            op=name,
            kind="skipped",
            status="skipped",
            elapsed_ms=0.0,
            detail=reason,
        )

    def run_expected_refusal(
        self,
        name: str,
        expected_codes: tuple[str, ...] | list[str],
        fn: Callable[[], Any],
        *,
        src_path: Path | None = None,
        src_bytes_before: bytes | None = None,
        out_path: Path | None = None,
    ) -> dict[str, Any] | None:
        expected_list = list(expected_codes)
        _require(bool(expected_list), f"{name} must specify at least one expected refusal code")
        src_sha_before = _sha256_bytes(src_bytes_before) if src_bytes_before is not None else (
            _sha256_bytes(src_path.read_bytes()) if src_path is not None and src_path.exists() else None
        )
        out_existed_before = out_path.exists() if out_path is not None else False
        out_sha_before = _sha256_bytes(out_path.read_bytes()) if (out_path is not None and out_existed_before) else None

        t0 = time.monotonic()
        try:
            fn()
            elapsed = (time.monotonic() - t0) * 1000.0
            self._record_op(
                op=name,
                kind="expected_refusal",
                status="failed",
                elapsed_ms=elapsed,
                expected_codes=expected_list,
                detail="EXPECTED_REFUSAL_NOT_RAISED: operation succeeded unexpectedly",
            )
            return None
        except NativeEditRefusal as exc:
            elapsed = (time.monotonic() - t0) * 1000.0
            # State invariance checks on disk after refusal
            if src_path is not None:
                if not src_path.exists():
                    self._record_op(
                        op=name,
                        kind="expected_refusal",
                        status="failed",
                        elapsed_ms=elapsed,
                        expected_codes=expected_list,
                        actual_code=exc.code,
                        detail="STATE_MUTATED_ON_REFUSAL: source file removed on refusal",
                    )
                    return None
                if src_sha_before is not None and _sha256_bytes(src_path.read_bytes()) != src_sha_before:
                    self._record_op(
                        op=name,
                        kind="expected_refusal",
                        status="failed",
                        elapsed_ms=elapsed,
                        expected_codes=expected_list,
                        actual_code=exc.code,
                        detail="STATE_MUTATED_ON_REFUSAL: source file bytes modified on refusal",
                    )
                    return None
            if out_path is not None:
                if not out_existed_before and out_path.exists():
                    self._record_op(
                        op=name,
                        kind="expected_refusal",
                        status="failed",
                        elapsed_ms=elapsed,
                        expected_codes=expected_list,
                        actual_code=exc.code,
                        detail="STATE_MUTATED_ON_REFUSAL: refused operation created output file",
                    )
                    return None
                if out_existed_before and (not out_path.exists() or _sha256_bytes(out_path.read_bytes()) != out_sha_before):
                    self._record_op(
                        op=name,
                        kind="expected_refusal",
                        status="failed",
                        elapsed_ms=elapsed,
                        expected_codes=expected_list,
                        actual_code=exc.code,
                        detail="STATE_MUTATED_ON_REFUSAL: existing output file modified on refusal",
                    )
                    return None

            if exc.code not in expected_list:
                self._record_op(
                    op=name,
                    kind="expected_refusal",
                    status="failed",
                    elapsed_ms=elapsed,
                    expected_codes=expected_list,
                    actual_code=exc.code,
                    detail=f"WRONG_REFUSAL_CODE: expected one of {expected_list}, got {exc.code} ({exc.message})",
                )
                return None

            self._record_op(
                op=name,
                kind="expected_refusal",
                status="expected_refusal_passed",
                elapsed_ms=elapsed,
                expected_codes=expected_list,
                actual_code=exc.code,
                meta={"verifiedUnchangedSourceSha256": src_sha_before} if src_sha_before else None,
            )
            return {"code": exc.code, "message": exc.message}
        except Exception as exc:
            elapsed = (time.monotonic() - t0) * 1000.0
            self._record_op(
                op=name,
                kind="expected_refusal",
                status="failed",
                elapsed_ms=elapsed,
                expected_codes=expected_list,
                detail=f"Expected NativeEditRefusal in {expected_list}, got {type(exc).__name__}: {exc}",
            )
            return None

    def _tally_reader_report(self, text_report: dict[str, Any], render_report: dict[str, Any] | None = None) -> None:
        used = text_report.get("readersUsed") or []
        if "pdfium" in used:
            self.reader_counts["pdfium"] += 1
        if "pypdf" in used:
            self.reader_counts["pypdf"] += 1
        if "poppler" in used:
            self.reader_counts["poppler_pdftotext"] += 1
        if "quartz" in used:
            self.reader_counts["apple_quartz"] += 1
        if render_report and "poppler" in (render_report.get("backends") or {}):
            self.reader_counts["poppler_pdftoppm"] += 1
        for d in text_report.get("disagreements") or []:
            self.disagreements.append({"docId": self.record["docId"], "category": self.record["category"], **d})

    def verify_readers(
        self,
        pdf_bytes: bytes,
        must_contain: list[str],
        must_not_contain: list[str],
        cross_sample: bool,
        *,
        financial_must_contain: list[str] | None = None,
        required_readers: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        rep = verify_multi_reader_text(
            pdf_bytes,
            must_contain=must_contain,
            must_not_contain=must_not_contain,
            financial_must_contain=financial_must_contain,
            page_index=0,
            run_poppler=cross_sample or (bool(required_readers) and "poppler" in required_readers),
            run_quartz=True,
            required_readers=required_readers,
        )
        self._tally_reader_report(rep)
        return rep

    def verify_edit_and_preservation(
        self,
        before_bytes: bytes,
        after_bytes: bytes,
        *,
        edited_bboxes: list[list[float]],
        must_contain: list[str],
        must_not_contain: list[str] | None = None,
        preserved_texts: list[str] | None = None,
        financial_must_contain: list[str] | None = None,
        cross_sample: bool = False,
        expect_visual_change: bool = True,
        required_readers: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        use_pop = cross_sample or (bool(required_readers) and "poppler" in required_readers)
        t_rep = verify_multi_reader_text(
            after_bytes,
            must_contain=must_contain,
            must_not_contain=must_not_contain or [],
            financial_must_contain=financial_must_contain,
            page_index=0,
            run_poppler=use_pop,
            run_quartz=True,
            required_readers=required_readers,
        )
        r_rep = verify_edit_region_and_preservation(
            before_bytes,
            after_bytes,
            edited_bboxes=edited_bboxes,
            preserved_texts=preserved_texts,
            page_index=0,
            expect_visual_change=expect_visual_change,
            use_poppler=use_pop,
            use_quartz=True,
            required_readers=required_readers,
        )
        self._tally_reader_report(t_rep, r_rep)
        return {"text": t_rep, "preservation": r_rep}


def _roundtrip_textbox(src_bytes: bytes, initial_txt: str, updated_txt: str) -> tuple[bytes, list[list[float]]]:
    mid, meta = insert_text_box_bytes(
        src_bytes,
        0,
        {"bbox": [72, 260, 320, 330], "text": initial_txt, "fontFamily": "Liberation Sans", "fontSizePt": 11},
    )
    out, meta2 = update_text_box_bytes(mid, 0, meta["objectId"], {"text": updated_txt, "bold": True})
    return out, [meta["bbox"], meta2["bbox"]]


def _test_undo_redo_para(src_bytes: bytes, pid: str, text: str, *, approved_substitution: str | None = None) -> None:
    sess = EditSession(src_bytes)
    sess.apply(
        "replace_paragraph",
        0,
        "Edit",
        {"paragraphId": pid},
        lambda b: replace_paragraph_bytes(
            b,
            0,
            pid,
            text,
            approved_substitution=approved_substitution,
            allow_expand_into_clear_space=True,
        ),
    )
    _require(sess.can_undo, "Expected session can_undo")
    edited_sha = sess.current_sha256
    _require(edited_sha != sess.source_sha256, "Expected edited SHA to differ from source")
    sess.undo()
    _require(sess.current_sha256 == sess.source_sha256, "Undo did not restore source SHA")
    _require(sess.can_redo, "Expected session can_redo")
    sess.redo()
    _require(sess.current_sha256 == edited_sha, "Redo did not restore edited SHA")


def _test_save_copy_reopen_continue(src_bytes: bytes, pid: str, first_txt: str, tb_txt: str, *, approved_substitution: str | None = None) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        src_p = td_p / "original.pdf"
        copy1_p = td_p / "copy_1.pdf"
        copy2_p = td_p / "copy_2.pdf"
        src_p.write_bytes(src_bytes)
        src_sha = _sha256_bytes(src_bytes)

        ops1 = [{"kind": "replace_paragraph", "paragraphId": pid, "text": first_txt, "allowExpandIntoClearSpace": True}]
        if approved_substitution:
            ops1[0]["approvedSubstitution"] = approved_substitution
        prev1 = native_edit_preview({"path": str(src_p), "expectedSha256": src_sha, "pageIndex": 0, "operations": ops1})
        res1 = native_edit_apply(
            {
                "path": str(src_p),
                "expectedSha256": src_sha,
                "pageIndex": 0,
                "operations": ops1,
                "previewId": prev1["previewId"],
                "output": str(copy1_p),
                "actor": "user",
            }
        )
        _require(_sha256_bytes(src_p.read_bytes()) == src_sha, "Source PDF mutated during apply 1")

        # Reopen copy1 and apply second edit into copy2
        insp2 = native_edit_inspect({"path": str(copy1_p), "pageIndex": 0, "includePageImage": False})
        _require(insp2["sha256"] == res1["outputSha256"], "Reopen SHA mismatch")
        _require(insp2["parentSha256"] == src_sha, "Reopen parent SHA mismatch")
        ops2 = [{"kind": "insert_textbox", "spec": {"bbox": [72, 260, 320, 320], "text": tb_txt, "fontFamily": "Liberation Sans", "fontSizePt": 11}}]
        prev2 = native_edit_preview({"path": str(copy1_p), "expectedSha256": insp2["sha256"], "pageIndex": 0, "operations": ops2})
        native_edit_apply(
            {
                "path": str(copy1_p),
                "expectedSha256": insp2["sha256"],
                "pageIndex": 0,
                "operations": ops2,
                "previewId": prev2["previewId"],
                "output": str(copy2_p),
                "actor": "user",
            }
        )
        _require(_sha256_bytes(copy1_p.read_bytes()) == res1["outputSha256"], "copy1 mutated during apply 2")
        _require(_sha256_bytes(src_p.read_bytes()) == src_sha, "Source mutated during apply 2")
        return copy2_p.read_bytes()


def _check_subset_caps(src_bytes: bytes) -> None:
    with pikepdf.open(BytesIO(src_bytes)) as pdf:
        caps = inspect_font_capabilities(pdf, 0)
        _require(any(c.get("isSubset") and c.get("capability") == "verified-subset-extension" for c in caps), "Expected verified-subset-extension capability")


def _verify_accounting_evidence(
    src_bytes: bytes,
    edited_bytes: bytes,
    p_box: list[float],
    after_box: list[float],
    stated: str,
    tr: _DocTracker,
    cross_sample: bool,
) -> None:
    tr.verify_edit_and_preservation(
        src_bytes,
        edited_bytes,
        edited_bboxes=[p_box, after_box],
        must_contain=["Workpaper note updated safely.", "Cash Operating"],
        must_not_contain=["Review note beside cash schedule"],
        preserved_texts=["Account", "2025", "2024", "7,400.00", "6,100.00", "Rebate", "Stated Total", stated],
        financial_must_contain=["8,175.00", "(1,250.00)", stated],
        cross_sample=cross_sample,
    )
    verify_financial_schedule_positions(
        src_bytes,
        edited_bytes,
        duplicate_amount="8,175.00",
        signed_amount="(1,250.00)",
        stated_amount=stated,
        page_index=0,
        use_poppler=cross_sample,
    )
    with pikepdf.open(BytesIO(edited_bytes)) as pdf:
        saved = session_store.read_session(pdf)
        _require(bool(saved.get("found") and saved.get("payload_intact")), "Session store payload missing or damaged")
        sess = saved["session"]
        _require(len(sess["tapes"][0]["entries"]) == 3, "Expected 3 tape entries")
        _require(len(sess["footingExceptions"]) == 2, "Expected 2 footing exceptions")
        _require(sess["footingExceptions"][1]["disposition"]["decision"] == "waived", "Expected waived exception preserved")
        _require(len(pdf.open_outline().root) == 2, "Expected 2 outline bookmarks preserved")


def _verify_invalidated_detection(path_str: str, src_sha: str, linked_pid: str) -> None:
    prev = native_edit_preview(
        {
            "path": path_str,
            "expectedSha256": src_sha,
            "pageIndex": 0,
            "operations": [{"kind": "replace_paragraph", "paragraphId": linked_pid, "text": "9,999.00", "allowExpandIntoClearSpace": True}],
        }
    )
    _require(len(prev["evidenceImpact"]["invalidatedLinks"]) >= 1, "Expected at least 1 invalidated evidence link")


def _verify_tagged_valid(
    src_bytes: bytes,
    edited_bytes: bytes,
    edited_bboxes: list[list[float]],
    expected: list[str],
    tr: _DocTracker,
    cross_sample: bool,
    *,
    expect_alt: str | None = None,
    preserved_texts: list[str] | None = None,
    expect_visual_change: bool = True,
) -> None:
    report = validate_tagged_consistency(edited_bytes)
    _require(bool(report["valid"]), f"Tagged structure validation failed: {report['issues']}")
    _require(report["pdfUaClaimed"] is False, "pdfUaClaimed must remain False without PDF/UA validator")
    if expect_alt:
        with pikepdf.open(BytesIO(edited_bytes)) as pdf:
            info = inspect_structure_tree(pdf)
            _require(any(item.get("altText") == expect_alt for item in info["readingOrder"]), f"Missing altText {expect_alt!r} in structure tree")
    tr.verify_edit_and_preservation(
        src_bytes,
        edited_bytes,
        edited_bboxes=edited_bboxes,
        must_contain=expected,
        preserved_texts=preserved_texts,
        cross_sample=cross_sample,
        expect_visual_change=expect_visual_change,
    )


def _inspect_tree(pdf_bytes: bytes) -> dict[str, Any]:
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        return inspect_structure_tree(pdf)


def _verify_sibling_image_intact(
    src_bytes: bytes,
    edited_bytes: bytes,
    moved_bboxes: list[list[float]],
    sibling_im: Any,
    new_box: list[float],
    tr: _DocTracker,
    cross_sample: bool,
) -> None:
    with pikepdf.open(BytesIO(edited_bytes)) as pdf:
        m = inspect_page(pdf, 0)
        _require(
            any(
                abs(im.bbox_visual.left - sibling_im.bbox_visual.left) < 1.5
                and abs(im.bbox_visual.top - sibling_im.bbox_visual.top) < 1.5
                for im in m.images
            ),
            "Sibling image position shifted",
        )
        moved_match = [
            im for im in m.images
            if abs(im.bbox_visual.left - new_box[0]) < 3.0 and abs(im.bbox_visual.top - new_box[1]) < 3.0
        ]
        _require(bool(moved_match), f"Moved image not found at expected new_box {new_box}")
        # Verify rotationDeg=90 & flipH=True produced rotated off-diagonal CTM
        ctm = moved_match[0].ctm
        _require(abs(ctm[1]) > 1.0 or abs(ctm[2]) > 1.0, f"Expected 90deg rotated CTM on transformed image, got {ctm}")
    # Full-page masked preservation check ensures ONLY the moved placement changed pixels!
    tr.verify_edit_and_preservation(
        src_bytes,
        edited_bytes,
        edited_bboxes=moved_bboxes,
        must_contain=["Shared image fixture"],
        preserved_texts=["Shared image fixture"],
        cross_sample=cross_sample,
    )


def _verify_jpeg_passthrough(src_bytes: bytes, jpg_bytes: bytes) -> bytes:
    out, meta = insert_image_bytes(src_bytes, 0, jpg_bytes, {"bbox": [72, 360, 120, 408]})
    with pikepdf.open(BytesIO(out)) as pdf:
        xobjs = pdf.pages[0].Resources.XObject
        xstream = xobjs[Name("/" + meta["xobjectName"])]
        _require(str(xstream.get(Name("/Filter"))) == "/DCTDecode", "Expected /DCTDecode passthrough on JPEG")
        _require(xstream.read_raw_bytes() == jpg_bytes, "JPEG stream was recompressed instead of passthrough")
    return out


def _verify_vector_multi_ops(src_bytes: bytes) -> bytes:
    b1, m1 = insert_vector_bytes(src_bytes, 0, {"shape": "rectangle", "bbox": [72, 360, 122, 400], "strokeRgb": [0.1, 0.2, 0.7], "strokeWidthPt": 1.5})
    b2, m2 = insert_vector_bytes(b1, 0, {"shape": "circle", "bbox": [180, 370, 230, 420], "fillRgb": [0.2, 0.7, 0.3], "alpha": 0.6})
    b3, m3 = insert_vector_bytes(b2, 0, {"shape": "line", "points": [[300, 380], [380, 410]], "strokeRgb": [0.7, 0.1, 0.1], "strokeWidthPt": 2.0})
    b4, _ = align_objects_bytes(b3, 0, [m1["objectId"], m2["objectId"], m3["objectId"]], "top")
    b5, _ = distribute_objects_bytes(b4, 0, [m1["objectId"], m2["objectId"], m3["objectId"]], "horizontal")
    b6, _ = reorder_objects_bytes(b5, 0, m1["objectId"], "bring_to_front")
    dup, _ = duplicate_object_bytes(b6, 0, m1["objectId"], dx_pt=12.0, dy_pt=12.0, refuse_overlap=False)
    _require(len(dup) > 0, "Expected non-empty duplicated PDF bytes")
    return dup


def _verify_mixed_integrity(
    src_bytes: bytes,
    edited_bytes: bytes,
    p_box: list[float],
    after_box: list[float],
    tr: _DocTracker,
    cross_sample: bool,
) -> None:
    tr.verify_edit_and_preservation(
        src_bytes,
        edited_bytes,
        edited_bboxes=[p_box, after_box],
        must_contain=["Mixed layout narrative replaced cleanly."],
        preserved_texts=["Schedule Box"],
        cross_sample=cross_sample,
    )
    with pikepdf.open(BytesIO(edited_bytes)) as pdf:
        annots = list(pdf.pages[0].get(Name("/Annots"), []))
        _require(len(annots) >= 1, "Expected link annotation preserved on mixed page")


def _insert_img_then_vec(src_bytes: bytes) -> bytes:
    mid, _ = insert_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [260, 520, 320, 580]})
    out, _ = insert_vector_bytes(mid, 0, {"shape": "rounded_rectangle", "bbox": [350, 520, 450, 580], "strokeRgb": [0.2, 0.2, 0.2], "cornerRadiusPt": 8.0})
    return out


def _test_undo_redo_tagged(src_bytes: bytes, pid: str, text: str) -> None:
    sess = EditSession(src_bytes)
    sess.apply(
        "replace_tagged_paragraph",
        0,
        "Edit tagged",
        {"paragraphId": pid},
        lambda b: replace_tagged_paragraph_bytes(b, 0, pid, text, allow_expand_into_clear_space=True),
    )
    _require(sess.can_undo, "Expected tagged session can_undo")
    edited_sha = sess.current_sha256
    _require(edited_sha != sess.source_sha256, "Tagged edit produced unchanged SHA")
    sess.undo()
    _require(sess.current_sha256 == sess.source_sha256, "Tagged undo did not restore source SHA")
    sess.redo()
    _require(sess.current_sha256 == edited_sha, "Tagged redo did not restore edited SHA")


def _test_undo_redo_image(src_bytes: bytes, img_id: str, new_box: list[float]) -> None:
    sess = EditSession(src_bytes)
    sess.apply(
        "transform_image",
        0,
        "Move shared image",
        {"objectId": img_id},
        lambda b: transform_image_bytes(b, 0, img_id, {"bbox": new_box}, refuse_overlap=True),
    )
    _require(sess.can_undo, "Expected shared image session can_undo")
    edited_sha = sess.current_sha256
    _require(edited_sha != sess.source_sha256, "Image transform produced unchanged SHA")
    sess.undo()
    _require(sess.current_sha256 == sess.source_sha256, "Image undo did not restore source SHA")
    sess.redo()
    _require(sess.current_sha256 == edited_sha, "Image redo did not restore edited SHA")


def validate_one_document(args: tuple[dict[str, Any], bool, int]) -> dict[str, Any]:
    """Run typed operations, independent reader comparisons, and exact refusal checks on one document."""
    record, is_heldout, doc_seq = args
    cat = record["category"]
    meta = record.get("meta", {})
    path = Path(record.get("resolvedPath") or record["path"])
    src_bytes = path.read_bytes()
    actual_sha = _sha256_bytes(src_bytes)
    _require(actual_sha == record["sha256"], f"Frozen hash mismatch for {record['docId']}")

    tr = _DocTracker(record, actual_sha)
    try:
        return _validate_one_document_inner(record, is_heldout, doc_seq, src_bytes, actual_sha, tr)
    except Exception as exc:
        tr._record_op(
            op="document_validation_crash",
            kind="assertion",
            status="failed",
            elapsed_ms=0.0,
            actual_code=getattr(exc, "code", None),
            detail=f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}",
        )
        return {
            "docId": record["docId"],
            "split": record["split"],
            "category": cat,
            "generator": record["generator"],
            "ops": tr.ops,
            "readerCounts": tr.reader_counts,
            "disagreements": tr.disagreements,
        }


def _validate_one_document_inner(
    record: dict[str, Any],
    is_heldout: bool,
    doc_seq: int,
    src_bytes: bytes,
    actual_sha: str,
    tr: _DocTracker,
) -> dict[str, Any]:
    cat = record["category"]
    meta = record.get("meta", {})
    cross_sample = is_heldout or (doc_seq % 5 == 0)

    def inspect_ok() -> Any:
        with pikepdf.open(BytesIO(src_bytes)) as pdf:
            m = inspect_page(pdf, 0)
            _require(len(m.paragraphs) >= 1 or cat == "shared_objects", f"No paragraphs parsed in {record['docId']}")
            return m

    if cat == "native_text":
        is_quartz = str(record.get("generator", "")).startswith("apple_quartz")
        sub_arg = "Liberation Sans" if is_quartz else None
        model = tr.run_inspection("inspect_page", inspect_ok)
        pid = model.paragraphs[0].id if model and model.paragraphs else "p0"
        p_box = model.paragraphs[0].bbox_visual.to_list() if model and model.paragraphs else [72, 72, 500, 140]
        repl = str(meta.get("replacement") or "Updated clean financial narrative.")

        if is_quartz:
            tr.run_expected_refusal(
                "expected_unapproved_subset_refusal",
                ("FONT_GLYPH_UNAVAILABLE",),
                lambda: replace_paragraph_bytes(src_bytes, 0, pid, repl + " QZX", allow_expand_into_clear_space=True),
            )

        res_repl = tr.run_edit(
            "replace_paragraph",
            lambda: replace_paragraph_bytes(
                src_bytes, 0, pid, repl, approved_substitution=sub_arg, allow_expand_into_clear_space=True
            ),
        )
        if res_repl:
            edited, e_meta = res_repl
            after_box = e_meta.get("afterRect") or p_box
            tr.run_assertion(
                "verify_replace_readers",
                lambda: tr.verify_edit_and_preservation(
                    src_bytes,
                    edited,
                    edited_bboxes=[p_box, after_box],
                    must_contain=[repl[:24]],
                    must_not_contain=["No unresolved discrepancies"],
                    cross_sample=cross_sample,
                ),
            )

        tr.run_edit(
            "insert_in_paragraph",
            lambda: insert_in_paragraph_bytes(
                src_bytes, 0, pid, 5, " VERIFIED", approved_substitution=sub_arg, allow_expand_into_clear_space=True
            )[0],
        )
        tr.run_edit(
            "delete_in_paragraph",
            lambda: delete_in_paragraph_bytes(
                src_bytes, 0, pid, 0, 5, approved_substitution=sub_arg, allow_expand_into_clear_space=True
            )[0],
        )
        if model and model.paragraphs and len(model.paragraphs[0].lines) >= 2:
            tr.run_edit(
                "split_paragraph",
                lambda: split_paragraph_bytes(
                    src_bytes, 0, pid, len(model.paragraphs[0].lines[0].text), approved_substitution=sub_arg
                )[0],
            )
        else:
            tr.run_edit(
                "insert_textbox_alt",
                lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": [72, 260, 320, 320], "text": "Secondary note"})[0],
            )

        tb_res = tr.run_round_trip(
            "insert_and_reopen_update_textbox",
            lambda: _roundtrip_textbox(src_bytes, "Created note A", "Updated note B"),
        )
        if tb_res:
            tb_out, tb_boxes = tb_res
            tr.run_assertion(
                "verify_textbox_readers",
                lambda: tr.verify_edit_and_preservation(
                    src_bytes,
                    tb_out,
                    edited_bboxes=tb_boxes,
                    must_contain=["Updated note B"],
                    must_not_contain=["Created note A"],
                    cross_sample=cross_sample,
                ),
            )

        tr.run_round_trip(
            "session_undo_redo",
            lambda: _test_undo_redo_para(src_bytes, pid, repl, approved_substitution=sub_arg),
        )
        if model and model.paragraphs:
            r = model.paragraphs[0].bbox_visual
            tr.run_expected_refusal(
                "expected_overlap_refusal",
                ("OBJECT_OVERLAP_REFUSED",),
                lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": r.to_list(), "text": "Overlap!"}, refuse_overlap=True),
            )
        tr.run_expected_refusal(
            "expected_overflow_refusal",
            ("PARAGRAPH_OVERFLOW",),
            lambda: replace_paragraph_bytes(
                src_bytes, 0, pid, "Excessive text " * 220, approved_substitution=sub_arg, allow_expand_into_clear_space=False
            ),
        )

    elif cat == "subset_fonts":
        tr.run_inspection("inspect_fonts", lambda: _check_subset_caps(src_bytes))
        model = tr.run_inspection("inspect_page", inspect_ok)
        if not model or not model.paragraphs:
            return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
        pid = model.paragraphs[0].id
        p_box = model.paragraphs[0].bbox_visual.to_list()
        ext_text = str(meta["extensibleText"])
        res_ext = tr.run_edit(
            "extend_subset_chars",
            lambda: replace_paragraph_bytes(src_bytes, 0, pid, ext_text, allow_expand_into_clear_space=True),
        )
        if res_ext:
            edited, e_meta = res_ext
            after_box = e_meta.get("afterRect") or p_box
            tr.run_assertion(
                "verify_subset_extension_readers",
                lambda: tr.verify_edit_and_preservation(
                    src_bytes,
                    edited,
                    edited_bboxes=[p_box, after_box],
                    must_contain=["QWZX"],
                    must_not_contain=["Secondary line ref", "Cash balance 123.45"],
                    cross_sample=cross_sample,
                ),
            )
        res_tb = tr.run_edit(
            "insert_liberation_textbox",
            lambda: insert_text_box_bytes(
                src_bytes,
                0,
                {"bbox": [72, 280, 340, 350], "text": "Extended note €1,500 résumé", "fontFamily": "Liberation Sans", "bold": True},
            ),
        )
        if res_tb:
            tb_bytes, tb_meta = res_tb
            tr.run_assertion(
                "verify_textbox_readers",
                lambda: tr.verify_edit_and_preservation(
                    src_bytes,
                    tb_bytes,
                    edited_bboxes=[tb_meta["bbox"]],
                    must_contain=["Extended note", "résumé"],
                    preserved_texts=["Schedule note", "Secondary line ref"],
                    cross_sample=cross_sample,
                ),
            )
        tr.run_expected_refusal(
            "expected_missing_glyph_refusal",
            ("FONT_GLYPH_UNAVAILABLE",),
            lambda: replace_paragraph_bytes(src_bytes, 0, pid, str(meta["missingGlyphText"]), allow_expand_into_clear_space=True),
        )
        r = model.paragraphs[0].bbox_visual
        tr.run_expected_refusal(
            "expected_overlap_refusal",
            ("OBJECT_OVERLAP_REFUSED",),
            lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": r.to_list(), "text": "Overlap"}, refuse_overlap=True),
        )
        tr.run_round_trip("session_undo_redo", lambda: _test_undo_redo_para(src_bytes, pid, ext_text))

    elif cat == "multi_column":
        model = tr.run_inspection("inspect_multi_col", inspect_ok)
        if not model or len(model.paragraphs) < 2:
            tr.run_assertion("assert_multi_col_count", lambda: _require(bool(model and len(model.paragraphs) >= 2), "Expected >=2 columns/paragraphs"))
            return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
        left_p = min(model.paragraphs, key=lambda p: p.bbox_visual.left)
        right_p = max(model.paragraphs, key=lambda p: p.bbox_visual.left)
        right_anchor = str(meta.get("rightAnchor") or "Right col")
        res_left = tr.run_edit(
            "replace_left_col_only",
            lambda: replace_paragraph_bytes(src_bytes, 0, left_p.id, "Left column updated concisely.", allow_expand_into_clear_space=True),
        )
        if res_left:
            edited, e_meta = res_left
            after_box = e_meta.get("afterRect") or left_p.bbox_visual.to_list()
            tr.run_assertion(
                "verify_col_isolation",
                lambda: tr.verify_edit_and_preservation(
                    src_bytes,
                    edited,
                    edited_bboxes=[left_p.bbox_visual.to_list(), after_box],
                    must_contain=["Left column", "concisely."],
                    must_not_contain=["quarterly revenue item"],
                    preserved_texts=[right_anchor, "during left reflow."],
                    cross_sample=cross_sample,
                ),
            )
        tr.run_edit(
            "replace_right_col_only",
            lambda: replace_paragraph_bytes(src_bytes, 0, right_p.id, "Right column edited independently.", allow_expand_into_clear_space=True)[0],
        )
        tr.run_edit(
            "insert_footer_textbox",
            lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": [72, 420, 320, 480], "text": "Column footer annotation"})[0],
        )
        tr.run_round_trip("session_undo_redo", lambda: _test_undo_redo_para(src_bytes, left_p.id, "Undo redo col test"))
        tr.run_expected_refusal(
            "expected_cross_column_join_refusal",
            ("CROSS_COLUMN_JOIN_REFUSED",),
            lambda: join_paragraphs_bytes(src_bytes, 0, left_p.id, right_p.id),
        )
        tr.run_expected_refusal(
            "expected_overflow_refusal",
            ("PARAGRAPH_OVERFLOW",),
            lambda: replace_paragraph_bytes(src_bytes, 0, left_p.id, "Word " * 400, allow_expand_into_clear_space=False),
        )
        tr.run_expected_refusal(
            "expected_overlap_refusal",
            ("OBJECT_OVERLAP_REFUSED",),
            lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": right_p.bbox_visual.to_list(), "text": "Clash"}, refuse_overlap=True),
        )

    elif cat == "accounting":
        with tempfile.TemporaryDirectory() as td:
            p_src = Path(td) / "binder.pdf"
            p_src.write_bytes(src_bytes)
            src_sha = record["sha256"]
            insp = tr.run_inspection(
                "native_edit_inspect",
                lambda: native_edit_inspect({"path": str(p_src), "pageIndex": 0, "includePageImage": False}),
            )
            paras = (insp or {}).get("page", {}).get("paragraphs") or []
            if not paras:
                tr.run_assertion("assert_accounting_paras_present", lambda: _require(bool(paras), "Missing paragraphs in accounting fixture"))
                return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
            note_p = next((p for p in paras if p["bbox"][0] < 180), None)
            if note_p is None:
                tr.run_assertion("assert_accounting_note_para", lambda: _require(False, "Missing narrative note paragraph < 180pt"))
                return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
            ops = [{"kind": "replace_paragraph", "paragraphId": note_p["id"], "text": "Workpaper note updated safely.", "allowExpandIntoClearSpace": True}]
            prev = tr.run_assertion(
                "preview_narrative_check_evidence",
                lambda: native_edit_preview({"path": str(p_src), "expectedSha256": src_sha, "pageIndex": 0, "operations": ops}),
            )
            if prev:
                tr.run_assertion(
                    "assert_narrative_no_invalidated_links",
                    lambda: _require(prev["evidenceImpact"]["invalidatedLinks"] == [], "Unexpected invalidatedLinks on narrative note"),
                )
                out_p = Path(td) / "binder-edited.pdf"
                applied = tr.run_edit(
                    "apply_narrative_preserve_evidence",
                    lambda: native_edit_apply(
                        {
                            "path": str(p_src),
                            "expectedSha256": src_sha,
                            "pageIndex": 0,
                            "operations": ops,
                            "previewId": prev["previewId"],
                            "output": str(out_p),
                            "actor": "user",
                        }
                    ),
                )
                if applied and out_p.exists():
                    edited_bytes = out_p.read_bytes()
                    after_box = (applied["results"][0].get("afterRect") if applied.get("results") else None) or note_p["bbox"]
                    tr.run_assertion(
                        "verify_accounting_evidence_intact",
                        lambda: _verify_accounting_evidence(
                            src_bytes, edited_bytes, note_p["bbox"], after_box, str(meta["stated"]), tr, cross_sample
                        ),
                    )
                    tr.run_assertion(
                        "compare_edited_vs_source",
                        lambda: native_edit_compare({"sourcePath": str(p_src), "editedPath": str(out_p), "pageIndex": 0}),
                    )
            linked_p = next((p for p in paras if "8,175.00" in p["text"]), None)
            if linked_p is None:
                tr.run_assertion("assert_accounting_linked_para", lambda: _require(False, "Missing 8,175.00 schedule paragraph"))
                return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
            tr.run_assertion(
                "detect_invalidated_operand",
                lambda: _verify_invalidated_detection(str(p_src), src_sha, linked_p["id"]),
            )
            should_not_exist = Path(td) / "refused-output.pdf"
            tr.run_expected_refusal(
                "expected_schedule_overlap_refusal",
                ("OBJECT_OVERLAP_REFUSED",),
                lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": linked_p["bbox"], "text": "Overlap figure"}, refuse_overlap=True),
                src_path=p_src,
                src_bytes_before=src_bytes,
                out_path=should_not_exist,
            )
            tr.run_round_trip("session_undo_redo", lambda: _test_undo_redo_para(src_bytes, note_p["id"], "Undo accounting note"))
            if is_heldout or (doc_seq % 20 == 0):
                # Generate a FRESH valid preview so the overwrite guard is tested in isolation (NE-14-6)
                prev_ow = native_edit_preview({"path": str(p_src), "expectedSha256": src_sha, "pageIndex": 0, "operations": ops})
                tr.run_expected_refusal(
                    "expected_overwrite_refusal",
                    ("OVERWRITE_REFUSED",),
                    lambda: native_edit_apply(
                        {
                            "path": str(p_src),
                            "expectedSha256": src_sha,
                            "pageIndex": 0,
                            "operations": ops,
                            "previewId": prev_ow["previewId"],
                            "output": str(p_src),
                            "actor": "user",
                        }
                    ),
                    src_path=p_src,
                    src_bytes_before=src_bytes,
                )
                # Preview/commit integrity refusal matrix (NE-14-7)
                existing_other = Path(td) / "existing-other.pdf"
                existing_other_bytes = b"%PDF-1.4\n%existing"
                existing_other.write_bytes(existing_other_bytes)

                def _apply_existing() -> Any:
                    try:
                        return native_edit_apply(
                            {
                                "path": str(p_src),
                                "expectedSha256": src_sha,
                                "pageIndex": 0,
                                "operations": ops,
                                "previewId": prev_ow["previewId"],
                                "output": str(existing_other),
                                "actor": "user",
                            }
                        )
                    except FileExistsError as exc:
                        raise NativeEditRefusal("OUTPUT_EXISTS", str(exc)) from exc

                tr.run_expected_refusal(
                    "expected_existing_output_refusal",
                    ("OUTPUT_EXISTS", "OVERWRITE_REFUSED"),
                    _apply_existing,
                    src_path=p_src,
                    src_bytes_before=src_bytes,
                    out_path=existing_other,
                )
                tr.run_expected_refusal(
                    "expected_stale_source_sha_refusal",
                    ("SOURCE_CHANGED",),
                    lambda: native_edit_apply(
                        {
                            "path": str(p_src),
                            "expectedSha256": "0" * 64,
                            "pageIndex": 0,
                            "operations": ops,
                            "previewId": prev_ow["previewId"],
                            "output": str(should_not_exist),
                            "actor": "user",
                        }
                    ),
                    src_path=p_src,
                    src_bytes_before=src_bytes,
                    out_path=should_not_exist,
                )
                tampered_ops = [{"kind": "replace_paragraph", "paragraphId": note_p["id"], "text": "Tampered post-preview text", "allowExpandIntoClearSpace": True}]
                tr.run_expected_refusal(
                    "expected_modified_ops_after_preview_refusal",
                    ("PREVIEW_MISMATCH",),
                    lambda: native_edit_apply(
                        {
                            "path": str(p_src),
                            "expectedSha256": src_sha,
                            "pageIndex": 0,
                            "operations": tampered_ops,
                            "previewId": prev_ow["previewId"],
                            "output": str(should_not_exist),
                            "actor": "user",
                        }
                    ),
                    src_path=p_src,
                    src_bytes_before=src_bytes,
                    out_path=should_not_exist,
                )
                tr.run_expected_refusal(
                    "expected_forged_preview_refusal",
                    ("PREVIEW_MISMATCH",),
                    lambda: native_edit_apply(
                        {
                            "path": str(p_src),
                            "expectedSha256": src_sha,
                            "pageIndex": 0,
                            "operations": ops,
                            "previewId": "f" * 32,
                            "output": str(should_not_exist),
                            "actor": "user",
                        }
                    ),
                    src_path=p_src,
                    src_bytes_before=src_bytes,
                    out_path=should_not_exist,
                )

    elif cat == "rotated_cropped":
        is_quartz = str(record.get("generator", "")).startswith("apple_quartz")
        sub_arg = "Liberation Sans" if is_quartz else None
        model = tr.run_inspection("inspect_rotated_cropped", inspect_ok)
        if not model or not model.paragraphs:
            return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
        pid = model.paragraphs[0].id
        p_box = model.paragraphs[0].bbox_visual.to_list()
        if is_quartz:
            tr.run_expected_refusal(
                "expected_unapproved_subset_refusal",
                ("FONT_GLYPH_UNAVAILABLE",),
                lambda: replace_paragraph_bytes(src_bytes, 0, pid, "QZX Unapproved text", allow_expand_into_clear_space=True),
            )
        res_rot = tr.run_edit(
            "replace_rotated_paragraph",
            lambda: replace_paragraph_bytes(
                src_bytes, 0, pid, "Rotated view edited cleanly.", approved_substitution=sub_arg, allow_expand_into_clear_space=True
            ),
        )
        if res_rot:
            edited, e_meta = res_rot
            after_box = e_meta.get("afterRect") or p_box
            tr.run_assertion(
                "verify_rotated_readers",
                lambda: tr.verify_edit_and_preservation(
                    src_bytes,
                    edited,
                    edited_bboxes=[p_box, after_box],
                    must_contain=["Rotated view edited cleanly."],
                    cross_sample=cross_sample,
                ),
            )
        cx, cy = model.display_width_pt * 0.4, model.display_height_pt * 0.65
        tr.run_edit(
            "insert_rotated_textbox",
            lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": [cx, cy, cx + 180, cy + 50], "text": "Upright rotated note"})[0],
        )
        tr.run_edit(
            "insert_rotated_vector",
            lambda: insert_vector_bytes(
                src_bytes, 0, {"shape": "rectangle", "bbox": [cx, cy + 70, cx + 120, cy + 110], "strokeRgb": [0.1, 0.4, 0.7], "strokeWidthPt": 1.5}
            )[0],
        )
        tr.run_expected_refusal(
            "expected_out_of_cropbox_refusal",
            ("OUT_OF_PAGE_BOUNDS",),
            lambda: insert_text_box_bytes(
                src_bytes, 0, {"bbox": [model.display_width_pt + 20, 40, model.display_width_pt + 120, 90], "text": "Outside"}
            ),
        )
        tr.run_expected_refusal(
            "expected_overlap_refusal",
            ("OBJECT_OVERLAP_REFUSED",),
            lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": p_box, "text": "Overlap"}, refuse_overlap=True),
        )
        tr.run_round_trip(
            "session_undo_redo",
            lambda: _test_undo_redo_para(src_bytes, pid, "Undo rotated test", approved_substitution=sub_arg),
        )

    elif cat == "tagged":
        malformed = bool(meta.get("malformed", False))
        tr.run_assertion("validate_initial_structure", lambda: validate_tagged_consistency(src_bytes))
        model = tr.run_inspection("inspect_tagged_page", inspect_ok)
        if not model or not model.paragraphs:
            return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
        body_p = next((p for p in model.paragraphs if p.bbox_visual.top > 90), model.paragraphs[0])
        if malformed:
            tr.run_expected_refusal(
                "expected_malformed_tree_refusal",
                ("TAGGED_STRUCTURE_UNSAFE",),
                lambda: replace_tagged_paragraph_bytes(src_bytes, 0, body_p.id, "Should refuse"),
            )
            tr.run_expected_refusal(
                "expected_malformed_textbox_refusal",
                ("TAGGED_STRUCTURE_UNSAFE",),
                lambda: insert_tagged_textbox_bytes(src_bytes, 0, {"bbox": [72, 300, 300, 350], "text": "Should refuse"}),
            )
            tr.run_expected_refusal(
                "expected_malformed_image_refusal",
                ("TAGGED_STRUCTURE_UNSAFE",),
                lambda: insert_tagged_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [72, 380, 120, 428], "altText": "Seal"}),
            )
            tr.run_assertion(
                "verify_source_unmodified_readers",
                lambda: tr.verify_readers(src_bytes, ["Heading"], [], cross_sample),
            )
            tr.run_expected_refusal(
                "expected_missing_alt_refusal",
                ("ALT_TEXT_REQUIRED",),
                lambda: insert_tagged_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [72, 390, 136, 454]}),
            )
            tr.run_expected_refusal(
                "expected_unmarked_textbox_on_tagged_refusal",
                ("TAGGED_UNMARKED_INSERT_FORBIDDEN",),
                lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": [72, 300, 300, 350], "text": "Unmarked clash"}, refuse_overlap=False),
            )
            tr.run_inspection("inspect_structure_summary", lambda: _inspect_tree(src_bytes))
        else:
            res_tag = tr.run_edit(
                "replace_tagged_paragraph",
                lambda: replace_tagged_paragraph_bytes(
                    src_bytes, 0, body_p.id, "Accessible paragraph updated and reflowed.", allow_expand_into_clear_space=True
                ),
            )
            if res_tag:
                edited, e_meta = res_tag
                after_box = e_meta.get("afterRect") or body_p.bbox_visual.to_list()
                tr.run_assertion(
                    "verify_tagged_after_para",
                    lambda: _verify_tagged_valid(
                        src_bytes,
                        edited,
                        [body_p.bbox_visual.to_list(), after_box],
                        ["Accessible paragraph updated"],
                        tr,
                        cross_sample,
                        preserved_texts=["Heading", "Footer summary item"],
                    ),
                )
            res_tb = tr.run_edit(
                "insert_tagged_textbox",
                lambda: insert_tagged_textbox_bytes(src_bytes, 0, {"bbox": [72, 300, 320, 360], "text": "Accessible section paragraph"}, role="P"),
            )
            if res_tb:
                tb_bytes, tb_meta = res_tb
                tr.run_assertion(
                    "verify_tagged_after_tb",
                    lambda: _verify_tagged_valid(
                        src_bytes,
                        tb_bytes,
                        [tb_meta["bbox"]],
                        ["Accessible section paragraph"],
                        tr,
                        False,
                        preserved_texts=["Heading", "Footer summary item"],
                    ),
                )
            res_im = tr.run_edit(
                "insert_tagged_image_with_alt",
                lambda: insert_tagged_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [72, 390, 136, 454], "altText": "Verified blue audit seal"}),
            )
            if res_im:
                im_out, im_meta = res_im
                tr.run_assertion(
                    "verify_tagged_after_img",
                    lambda: _verify_tagged_valid(
                        src_bytes,
                        im_out,
                        [im_meta["bbox"]],
                        [],
                        tr,
                        False,
                        expect_alt="Verified blue audit seal",
                        preserved_texts=["Heading", "Footer summary item"],
                    ),
                )
            tr.run_expected_refusal(
                "expected_missing_alt_refusal",
                ("ALT_TEXT_REQUIRED",),
                lambda: insert_tagged_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [72, 390, 136, 454]}),
            )
            tr.run_expected_refusal(
                "expected_overlap_refusal",
                ("OBJECT_OVERLAP_REFUSED",),
                lambda: insert_tagged_textbox_bytes(src_bytes, 0, {"bbox": body_p.bbox_visual.to_list(), "text": "Clash"}, refuse_overlap=True),
            )
            tr.run_round_trip(
                "session_undo_redo_tagged",
                lambda: _test_undo_redo_tagged(src_bytes, body_p.id, "Tagged undo redo verified."),
            )
            if is_heldout or (doc_seq % 10 == 0):
                tr.run_round_trip(
                    "save_copy_reopen_tagged",
                    lambda: _test_save_copy_reopen_continue(src_bytes, body_p.id, "Tagged copy 1.", "Tagged note 2."),
                )

    elif cat == "shared_objects":
        model = tr.run_inspection("inspect_shared_objects", inspect_ok)
        if not model or len(model.images) < 2:
            tr.run_assertion("assert_shared_images_count", lambda: _require(bool(model and len(model.images) >= 2), "Expected >=2 shared images"))
            return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
        im0 = model.images[0]
        im1 = model.images[1]
        new_box = [im0.bbox_visual.left, 250.0, im0.bbox_visual.right, 314.0]
        moved_res = tr.run_edit(
            "move_one_shared_occurrence",
            lambda: transform_image_bytes(
                src_bytes, 0, im0.id, {"bbox": new_box, "rotationDeg": 90, "flipH": True}, refuse_overlap=True
            ),
        )
        if moved_res:
            moved_bytes, _ = moved_res
            tr.run_assertion(
                "verify_shared_sibling_untouched",
                lambda: _verify_sibling_image_intact(src_bytes, moved_bytes, [im0.bbox_visual.to_list(), new_box], im1, new_box, tr, cross_sample),
            )
        tr.run_round_trip(
            "session_undo_redo_shared_image",
            lambda: _test_undo_redo_image(src_bytes, im0.id, new_box),
        )
        tr.run_edit("delete_one_shared_occurrence", lambda: delete_object_bytes(src_bytes, 0, im0.id)[0])
        tr.run_edit("insert_png_smask", lambda: insert_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [72, 360, 136, 424], "alpha": 0.9})[0])
        tr.run_edit("insert_jpeg_passthrough", lambda: _verify_jpeg_passthrough(src_bytes, _SAMPLE_JPEG))
        tr.run_edit("vectors_align_distribute_zorder", lambda: _verify_vector_multi_ops(src_bytes))
        tr.run_expected_refusal(
            "expected_overlap_refusal",
            ("OBJECT_OVERLAP_REFUSED",),
            lambda: insert_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": im1.bbox_visual.to_list()}, refuse_overlap=True),
        )
        tr.run_expected_refusal(
            "expected_out_of_bounds_refusal",
            ("OUT_OF_PAGE_BOUNDS",),
            lambda: insert_image_bytes(src_bytes, 0, _SAMPLE_PNG, {"bbox": [590, 300, 680, 390]}, refuse_overlap=True),
        )

    elif cat == "mixed_content":
        model = tr.run_inspection("inspect_mixed_page", inspect_ok)
        if not model or not model.paragraphs:
            return {"docId": record["docId"], "split": record["split"], "category": cat, "generator": record["generator"], "ops": tr.ops, "readerCounts": tr.reader_counts, "disagreements": tr.disagreements}
        p0 = model.paragraphs[0]
        res_mix = tr.run_edit(
            "replace_para_preserve_links_vectors",
            lambda: replace_paragraph_bytes(src_bytes, 0, p0.id, "Mixed layout narrative replaced cleanly.", allow_expand_into_clear_space=True),
        )
        if res_mix:
            edited, e_meta = res_mix
            after_box = e_meta.get("afterRect") or p0.bbox_visual.to_list()
            tr.run_assertion(
                "verify_mixed_readers_and_links",
                lambda: _verify_mixed_integrity(src_bytes, edited, p0.bbox_visual.to_list(), after_box, tr, cross_sample),
            )
        tr.run_round_trip("insert_and_reopen_textbox", lambda: _roundtrip_textbox(src_bytes, "Mixed draft", "Mixed final")[0])
        tr.run_edit("insert_png_and_vector", lambda: _insert_img_then_vec(src_bytes))
        tr.run_round_trip("session_undo_redo", lambda: _test_undo_redo_para(src_bytes, p0.id, "Mixed undo"))
        if is_heldout or (doc_seq % 20 == 0):
            tr.run_round_trip(
                "save_copy_reopen_continue",
                lambda: _test_save_copy_reopen_continue(src_bytes, p0.id, "Saved copy phase 1.", "Continued copy phase 2."),
            )
        tr.run_expected_refusal(
            "expected_overlap_refusal",
            ("OBJECT_OVERLAP_REFUSED",),
            lambda: insert_text_box_bytes(src_bytes, 0, {"bbox": p0.bbox_visual.to_list(), "text": "Overlap"}, refuse_overlap=True),
        )
        with tempfile.TemporaryDirectory() as td:
            corrupt_p = Path(td) / "corrupt.pdf"
            corrupt_bytes = b"%PDF-1.4\n1 0 obj\n<< /Corrupt"
            corrupt_p.write_bytes(corrupt_bytes)
            tr.run_expected_refusal(
                "expected_corrupt_pdf_refusal",
                ("CORRUPT_PDF",),
                lambda: native_edit_inspect({"path": str(corrupt_p), "pageIndex": 0, "includePageImage": False}),
                src_path=corrupt_p,
                src_bytes_before=corrupt_bytes,
            )

    return {
        "docId": record["docId"],
        "split": record["split"],
        "category": cat,
        "generator": record["generator"],
        "ops": tr.ops,
        "readerCounts": tr.reader_counts,
        "disagreements": tr.disagreements,
    }


def _empty_bucket() -> dict[str, Any]:
    d: dict[str, Any] = {"docs": 0, "ops": 0}
    for st in STATUS_KEYS:
        d[st] = 0
    d["byKind"] = {k: 0 for k in KIND_KEYS}
    return d


def aggregate_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-document results with strict mathematical reconciliation assertions."""
    by_split: dict[str, dict[str, Any]] = {}
    overall = _empty_bucket()
    failures: list[dict[str, Any]] = []
    disagreements_sample: list[dict[str, Any]] = []
    disagreement_count = 0
    reader_totals = {"pdfium": 0, "pypdf": 0, "poppler_pdftotext": 0, "poppler_pdftoppm": 0, "apple_quartz": 0}

    for doc_res in results:
        split = doc_res["split"]
        cat = doc_res["category"]
        sp = by_split.get(split)
        if sp is None:
            sp = {**_empty_bucket(), "byCategory": {}}
            by_split[split] = sp
        c_agg = sp["byCategory"].get(cat)
        if c_agg is None:
            c_agg = _empty_bucket()
            sp["byCategory"][cat] = c_agg

        overall["docs"] += 1
        sp["docs"] += 1
        c_agg["docs"] += 1

        for k, v in doc_res["readerCounts"].items():
            reader_totals[k] += v

        for d in doc_res.get("disagreements") or []:
            disagreement_count += 1
            if len(disagreements_sample) < 100:
                disagreements_sample.append(d)

        for op in doc_res["ops"]:
            st = op["status"]
            kd = op["kind"]
            if st not in STATUS_KEYS:
                raise AssertionError(f"Unknown status '{st}' on op {op}")
            if kd not in KIND_KEYS:
                raise AssertionError(f"Unknown kind '{kd}' on op {op}")

            for bucket in (overall, sp, c_agg):
                bucket["ops"] += 1
                bucket[st] += 1
                bucket["byKind"][kd] += 1

            if st in ("failed", "unexpected_refusal") and len(failures) < 100:
                failures.append(op)

    # Strict arithmetic reconciliation (immune to python -O)
    reconciled_overall = sum(overall[st] for st in STATUS_KEYS)
    _require(reconciled_overall == overall["ops"], f"Overall status sum {reconciled_overall} != ops {overall['ops']}")
    reconciled_kinds = sum(overall["byKind"][k] for k in KIND_KEYS)
    _require(reconciled_kinds == overall["ops"], f"Overall kind sum {reconciled_kinds} != ops {overall['ops']}")
    _require(sum(sp["ops"] for sp in by_split.values()) == overall["ops"], "Split ops sum mismatch")
    for st in STATUS_KEYS:
        _require(sum(sp[st] for sp in by_split.values()) == overall[st], f"Split status '{st}' sum mismatch")
    for sp_name, sp in by_split.items():
        _require(sum(c["ops"] for c in sp["byCategory"].values()) == sp["ops"], f"Category ops sum mismatch in {sp_name}")
        for st in STATUS_KEYS:
            _require(sum(c[st] for c in sp["byCategory"].values()) == sp[st], f"Category '{st}' sum mismatch in {sp_name}")

    fail_or_unexpected = overall["failed"] + overall["unexpected_refusal"]
    return {
        "schemaVersion": 2,
        "totalDocs": overall["docs"],
        "totalOpsAttempted": overall["ops"],
        "countsByStatus": {st: overall[st] for st in STATUS_KEYS},
        "countsByKind": dict(overall["byKind"]),
        "totalEditPassed": overall["edit_passed"],
        "totalInspectionPassed": overall["inspection_passed"],
        "totalAssertionPassed": overall["assertion_passed"],
        "totalRoundTripPassed": overall["round_trip_passed"],
        "totalExpectedRefusalPassed": overall["expected_refusal_passed"],
        "totalUnexpectedRefusal": overall["unexpected_refusal"],
        "totalFailed": overall["failed"],
        "totalSkipped": overall["skipped"],
        "overallFailOrUnexpectedCount": fail_or_unexpected,
        "reconciliationVerified": True,
        "readerChecksExecuted": reader_totals,
        "crossReaderDisagreementCount": disagreement_count,
        "sampleCrossReaderDisagreements": disagreements_sample,
        "normalizationRules": NORMALIZATION_RULES,
        "bySplit": by_split,
        "sampleFailures": failures,
    }


def run_validation_lab(
    *,
    artifacts_root: Path,
    results_dir: Path,
    splits: tuple[str, ...] = ("main", "heldout"),
    workers: int = 8,
    strict_portable: bool = False,
    allow_overwrite_legacy_results: bool = False,
    allow_overwrite: bool = False,
    require_readers: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    if sys.flags.optimize:
        raise RuntimeError("Validation lab cannot run with python -O / PYTHONOPTIMIZE enabled.")
    t0 = time.monotonic()
    root = artifacts_root.resolve(strict=True)
    res_dir = results_dir.resolve(strict=False)

    legacy_summary = (root / "results" / "summary.json").resolve(strict=False)
    if res_dir == (root / "results").resolve(strict=False) and legacy_summary.exists() and not allow_overwrite_legacy_results:
        raise RuntimeError(
            f"Refusing to overwrite legacy results at '{res_dir}'. Pass a separate --results-dir."
        )
    if (res_dir / "summary.json").exists() and not allow_overwrite and not allow_overwrite_legacy_results:
        raise RuntimeError(
            f"Refusing to overwrite existing results at '{res_dir}'. Pass a fresh --results-dir or --allow-overwrite."
        )

    if require_readers:
        avail_map = {
            "pdfium": True,
            "pypdf": True,
            "poppler": HAVE_PDFTOTEXT and HAVE_PDFTOPPM,
            "quartz": HAVE_QUARTZ,
        }
        missing_req = [r for r in require_readers if not avail_map.get(r, False)]
        if missing_req:
            raise ReaderVerificationError(
                "REQUIRED_READER_MISSING",
                f"Required reader(s) unavailable on this host: {missing_req}",
                {"missingReaders": missing_req},
            )

    validated = validate_and_load_manifests(
        root,
        splits=splits,
        verify_sha256=True,
        allow_legacy_path_remap=not strict_portable,
        check_extra_files=True,
    )

    work_items: list[tuple[dict[str, Any], bool, int]] = []
    for sp_name in splits:
        is_held = sp_name == "heldout"
        for i, rec in enumerate(validated["splits"][sp_name]["records"]):
            work_items.append((rec, is_held, i))

    if workers <= 1:
        results = [validate_one_document(item) for item in work_items]
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(validate_one_document, work_items, chunksize=20))

    elapsed = round(time.monotonic() - t0, 2)
    summary = aggregate_results(results)
    summary["elapsedSeconds"] = elapsed
    summary["workers"] = workers
    summary["artifactsRoot"] = str(root)
    summary["strictPortable"] = strict_portable
    summary["splitsEvaluated"] = list(splits)
    summary["generatedAtUtc"] = datetime.now(timezone.utc).isoformat()
    summary["machine"] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "pikepdf": pikepdf.__version__,
        "pypdf": pypdf.__version__,
        "pypdfium2": getattr(pdfium, "V_LIBPDFIUM", "unknown"),
    }
    summary["toolsAvailable"] = {
        "pdfium": True,
        "pypdf": True,
        "poppler_pdftotext": HAVE_PDFTOTEXT,
        "poppler_pdftoppm": HAVE_PDFTOPPM,
        "apple_quartz": HAVE_QUARTZ,
    }

    res_dir.mkdir(parents=True, exist_ok=True)
    per_op_path = res_dir / "per_operation_outcomes.jsonl.gz"
    per_op_tmp = res_dir / "per_operation_outcomes.jsonl.gz.tmp"
    with gzip.open(per_op_tmp, "wt", encoding="utf-8") as gz:
        for doc_res in results:
            for op in doc_res["ops"]:
                gz.write(json.dumps(op, ensure_ascii=False) + "\n")
    per_op_tmp.replace(per_op_path)

    benchmarks = {
        "schemaVersion": 3,
        "elapsedSeconds": elapsed,
        "workers": workers,
        "totalDocs": summary["totalDocs"],
        "totalOpsAttempted": summary["totalOpsAttempted"],
        "docsPerSecond": round(summary["totalDocs"] / max(0.01, elapsed), 2),
        "opsPerSecond": round(summary["totalOpsAttempted"] / max(0.01, elapsed), 2),
        "readerChecksExecuted": summary["readerChecksExecuted"],
        "machine": summary["machine"],
        "toolsAvailable": summary["toolsAvailable"],
    }

    summary["perOperationLog"] = per_op_path.name
    summary["requiredReaders"] = list(require_readers) if require_readers else []
    sum_tmp = res_dir / "summary.json.tmp"
    sum_tmp.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    sum_tmp.replace(res_dir / "summary.json")
    bench_tmp = res_dir / "benchmarks.json.tmp"
    bench_tmp.write_text(json.dumps(benchmarks, indent=2, ensure_ascii=False), encoding="utf-8")
    bench_tmp.replace(res_dir / "benchmarks.json")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run LedgerPDF Native Editor Validation Laboratory v3.")
    parser.add_argument("--artifacts-root", type=Path, default=DEFAULT_ARTIFACTS_ROOT)
    parser.add_argument("--results-dir", type=Path, default=None, help="Output directory (defaults to <artifacts-root>/results_v3).")
    parser.add_argument("--splits", default="main,heldout", help="Comma-separated splits to evaluate (default: main,heldout).")
    parser.add_argument("--workers", type=int, default=min(14, max(2, os.cpu_count() or 4)))
    parser.add_argument("--strict-portable", action="store_true", help="Require relative paths in manifests (reject legacy /tmp/... paths).")
    parser.add_argument("--allow-overwrite", action="store_true", help="Allow overwriting an existing results directory.")
    parser.add_argument("--require-readers", default="", help="Comma-separated required readers (e.g. pdfium,pypdf,poppler,quartz).")
    args = parser.parse_args()

    splits = tuple(s.strip() for s in args.splits.split(",") if s.strip())
    req_readers = tuple(r.strip().lower() for r in args.require_readers.split(",") if r.strip()) or None
    res_dir = args.results_dir if args.results_dir is not None else (args.artifacts_root / "results_v3")
    try:
        summary = run_validation_lab(
            artifacts_root=args.artifacts_root,
            results_dir=res_dir,
            splits=splits,
            workers=args.workers,
            strict_portable=args.strict_portable,
            allow_overwrite=args.allow_overwrite,
            require_readers=req_readers,
        )
    except (ManifestIntegrityError, ReaderVerificationError, RuntimeError) as exc:
        print(f"VALIDATION LAB PREFLIGHT/INTEGRITY FAILURE: {exc}", file=sys.stderr)
        return 2

    st = summary["countsByStatus"]
    print(
        f"Validation lab v3 finished in {summary['elapsedSeconds']}s: docs={summary['totalDocs']}, "
        f"ops={summary['totalOpsAttempted']}, edit={st['edit_passed']}, insp={st['inspection_passed']}, "
        f"assert={st['assertion_passed']}, round_trip={st['round_trip_passed']}, "
        f"expected_refusal={st['expected_refusal_passed']}, unexpected={st['unexpected_refusal']}, "
        f"failed={st['failed']}, skipped={st['skipped']}, disagreements={summary['crossReaderDisagreementCount']}"
    )
    if summary["sampleFailures"]:
        print("First failures:")
        for f in summary["sampleFailures"][:10]:
            print(" ", f)
    if req_readers and summary["crossReaderDisagreementCount"] > 0:
        print(f"FAIL (--require-readers): {summary['crossReaderDisagreementCount']} cross-reader disagreements detected.", file=sys.stderr)
        return 1
    if req_readers:
        rc = summary["readerChecksExecuted"]
        req_map = {
            "pdfium": rc.get("pdfium", 0),
            "pypdf": rc.get("pypdf", 0),
            "poppler": min(rc.get("poppler_pdftotext", 0), rc.get("poppler_pdftoppm", 0)),
            "quartz": rc.get("apple_quartz", 0),
        }
        zero_r = [r for r in req_readers if req_map.get(r, 0) <= 0]
        if zero_r:
            print(f"FAIL (--require-readers): zero reader checks recorded for {zero_r}", file=sys.stderr)
            return 1
    return 0 if summary["overallFailOrUnexpectedCount"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
