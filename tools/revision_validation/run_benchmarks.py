#!/usr/bin/env python3
"""Scale benchmarks (10/100/400/1000-page pairs + 10,000-page descriptors) and
failure recovery controls for LedgerPDF revision comparison & rollforward.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import resource
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch

import pikepdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.revision.descriptors import (  # noqa: E402
    BoundedDescriptorCache,
    PageDescriptor,
    RevisionInputError,
    index_document,
)
from workpaper_engine.revision.alignment import align_documents  # noqa: E402
from workpaper_engine.revision.reports import _atomic_write_new  # noqa: E402
from workpaper_engine.revision.session_store_compare import (  # noqa: E402
    create_comparison_session,
    load_comparison_session,
    save_comparison_session,
)


def _peak_rss_mb() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes; Linux reports kilobytes
    if sys.platform == "darwin":
        return round(rss / (1024 * 1024), 2)
    return round(rss / 1024, 2)


def _make_n_page_pair(before: Path, after: Path, n_pages: int, *, identical_worst_case: bool = False) -> None:
    cb = canvas.Canvas(str(before), pagesize=letter, invariant=1)
    ca = canvas.Canvas(str(after), pagesize=letter, invariant=1)
    # Inserted cover in after for non-identical case
    if not identical_worst_case:
        ca.drawString(54, 720, "Revised Transmittal Cover 2026")
        ca.showPage()
    for p in range(n_pages):
        if identical_worst_case:
            txt = "REPEATED BLANK TEMPLATE PAGE FOR WORST CASE BOUND CHECK"
        else:
            txt = f"Schedule S-{p:04d} UniqueAnchor-ANCH-{p:05d} Balance ${(1000 + p * 13):,.2f}"
        cb.drawString(54, 720, txt)
        cb.showPage()
        ca.drawString(54, 720, txt)
        ca.showPage()
    cb.save()
    ca.save()


def _bench_pair(n_pages: int, *, identical_worst_case: bool = False, render_visual: bool = False) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"lpdf-bench-{n_pages}-") as td:
        b = Path(td) / "before.pdf"
        a = Path(td) / "after.pdf"
        t_gen = time.perf_counter()
        _make_n_page_pair(b, a, n_pages, identical_worst_case=identical_worst_case)
        gen_ms = round((time.perf_counter() - t_gen) * 1000, 1)

        cache = BoundedDescriptorCache(max_entries=16, max_bytes=128 * 1024 * 1024)
        t_idx_cold = time.perf_counter()
        bi = index_document(b, render_visual=render_visual, fast_mode=not render_visual, cache=cache)
        ai = index_document(a, render_visual=render_visual, fast_mode=not render_visual, cache=cache)
        idx_cold_ms = round((time.perf_counter() - t_idx_cold) * 1000, 1)

        t_idx_warm = time.perf_counter()
        bi_w = index_document(b, render_visual=render_visual, fast_mode=not render_visual, cache=cache)
        ai_w = index_document(a, render_visual=render_visual, fast_mode=not render_visual, cache=cache)
        idx_warm_ms = round((time.perf_counter() - t_idx_warm) * 1000, 1)

        t_al = time.perf_counter()
        al = align_documents(bi_w, ai_w)
        align_ms = round((time.perf_counter() - t_al) * 1000, 1)

        return {
            "pages": n_pages,
            "identicalWorstCase": identical_worst_case,
            "renderVisual": render_visual,
            "genMs": gen_ms,
            "indexColdMs": idx_cold_ms,
            "indexWarmMs": idx_warm_ms,
            "alignMs": align_ms,
            "candidateCount": al["candidateCount"],
            "matchedCount": al["summary"]["matchedCount"],
            "unresolvedCount": al["summary"]["unresolvedCount"],
            "peakRssMb": _peak_rss_mb(),
        }


def _bench_10k_descriptors() -> dict[str, Any]:
    """Synthetic 10,000-page descriptor alignment check for non-quadratic memory/time."""
    n = 10_000
    t0 = time.perf_counter()
    before_pages = []
    after_pages = []
    for i in range(n):
        tok = f"tok_{i:05d}"
        th = sha256(tok.encode("utf-8")).hexdigest()
        d_b = PageDescriptor(
            schemaVersion=1,
            pageIndex=i,
            pageNumber=i + 1,
            pageLabel=f"P-{i+1}",
            mediaBox=[0.0, 0.0, 612.0, 792.0],
            cropBox=[0.0, 0.0, 612.0, 792.0],
            effectiveCropBox=[0.0, 0.0, 612.0, 792.0],
            rotate=0,
            userUnit=1.0,
            displaySizePt=[612.0, 792.0],
            hasNativeText=True,
            isBlank=False,
            isScanLike=False,
            textTruncated=False,
            textSha256=th,
            normText=f"schedule {tok} unique line item",
            wordCount=5,
            headingAnchors=[f"schedule {tok}"],
            headerFooterLines=[],
            tableShape={"amountRows": 0, "amountCells": 0, "maxAmountCols": 0},
            spatialZones=[0] * 16,
            simhash64=f"{(i * 2654435761) & 0xFFFFFFFFFFFFFFFF:016x}",
            shingles=[],
            topTokens=[tok, "schedule", f"s{i}"],
            visualHashesByQuarter={},
            annotCount=0,
            formFieldCount=0,
            hasInvisibleText=False,
        )
        before_pages.append(d_b.to_dict())
    # Shift after pages by +1 (inserted cover at 0)
    cover = PageDescriptor(
        schemaVersion=1,
        pageIndex=0,
        pageNumber=1,
        pageLabel="COV",
        mediaBox=[0.0, 0.0, 612.0, 792.0],
        cropBox=[0.0, 0.0, 612.0, 792.0],
        effectiveCropBox=[0.0, 0.0, 612.0, 792.0],
        rotate=0,
        userUnit=1.0,
        displaySizePt=[612.0, 792.0],
        hasNativeText=True,
        isBlank=False,
        isScanLike=False,
        textTruncated=False,
        textSha256=sha256(b"cover").hexdigest(),
        normText="transmittal cover",
        wordCount=2,
        headingAnchors=["cover"],
        headerFooterLines=[],
        tableShape={"amountRows": 0, "amountCells": 0, "maxAmountCols": 0},
        spatialZones=[0] * 16,
        simhash64="00000000deadbeef",
        shingles=[],
        topTokens=["cover", "transmittal"],
        visualHashesByQuarter={},
        annotCount=0,
        formFieldCount=0,
        hasInvisibleText=False,
    )
    after_pages.append(cover.to_dict())
    for i in range(n - 1):
        d = dict(before_pages[i])
        d["pageIndex"] = i + 1
        d["pageNumber"] = i + 2
        after_pages.append(d)

    build_ms = round((time.perf_counter() - t0) * 1000, 1)
    t_al = time.perf_counter()
    al = align_documents(
        {"sha256": "a" * 64, "pageCount": len(before_pages), "descriptors": before_pages},
        {"sha256": "b" * 64, "pageCount": len(after_pages), "descriptors": after_pages},
    )
    align_ms = round((time.perf_counter() - t_al) * 1000, 1)
    return {
        "descriptorCount": n,
        "buildMs": build_ms,
        "alignMs": align_ms,
        "matchedCount": al["summary"]["matchedCount"],
        "candidateCount": al["candidateCount"],
        "peakRssMb": _peak_rss_mb(),
    }


def _failure_recovery_checks() -> dict[str, Any]:
    checks: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="lpdf-failrec-") as td:
        d = Path(td)
        valid = d / "valid.pdf"
        _make_n_page_pair(valid, d / "valid2.pdf", 2)
        orig_sha = sha256(valid.read_bytes()).hexdigest()

        # 1. Malformed PDF refused
        bad = d / "malformed.pdf"
        bad.write_bytes(b"%PDF-1.4 BROKEN GARBAGE")
        try:
            index_document(bad)
            checks["malformedPdfRefused"] = False
        except Exception:
            checks["malformedPdfRefused"] = True

        # 2. Encrypted PDF refused
        enc = d / "encrypted.pdf"
        with pikepdf.open(str(valid)) as pdf:
            pdf.save(str(enc), encryption=pikepdf.Encryption(owner="owner", user="secret", R=4))
        try:
            index_document(enc)
            checks["encryptedPdfRefused"] = False
        except RevisionInputError:
            checks["encryptedPdfRefused"] = True

        # 3. Deleted source refused
        try:
            index_document(d / "does-not-exist.pdf")
            checks["deletedSourceRefused"] = False
        except Exception:
            checks["deletedSourceRefused"] = True

        # 4. Destination collision refused (original untouched)
        try:
            _atomic_write_new(valid, b"OVERWRITE ATTEMPT")
            checks["destinationCollisionRefused"] = False
        except RevisionInputError as exc:
            checks["destinationCollisionRefused"] = exc.code == "OUTPUT_EXISTS" and sha256(valid.read_bytes()).hexdigest() == orig_sha

        # 5. Simulated ENOSPC during atomic write leaves zero partial output
        enospc_target = d / "enospc-out.json"
        def _boom_publish(_src, _dst):
            raise OSError(28, "No space left on device")
        with patch("workpaper_engine.revision.reports._publish_exclusively", side_effect=_boom_publish):
            try:
                _atomic_write_new(enospc_target, b'{"x":1}')
                checks["enospcCleanlyAborted"] = False
            except RevisionInputError:
                leftovers = list(d.glob(".lpdf-rev-report-*"))
                checks["enospcCleanlyAborted"] = not enospc_target.exists() and not leftovers

        # 6. Changed source detected on session reopen
        sess_file = d / "session.json"
        sess = create_comparison_session(
            before_sha256=orig_sha,
            after_sha256=orig_sha,
            before_name="valid.pdf",
            after_name="valid2.pdf",
            settings_hash="0" * 16,
        )
        save_comparison_session(sess, sess_file)
        changed = d / "changed.pdf"
        changed.write_bytes(valid.read_bytes() + b"\n%modified\n")
        try:
            load_comparison_session(sess_file, before_path=changed)
            checks["changedSourceDetectedOnReopen"] = False
        except RevisionInputError as exc:
            checks["changedSourceDetectedOnReopen"] = exc.code == "SOURCE_CHANGED"

        # 7. Read-only directory refused without creating output
        ro_dir = d / "readonly"
        ro_dir.mkdir()
        os.chmod(ro_dir, 0o500)
        try:
            _atomic_write_new(ro_dir / "out.json", b"{}")
            checks["readOnlyDirRefused"] = False
        except RevisionInputError:
            checks["readOnlyDirRefused"] = not (ro_dir / "out.json").exists()
        finally:
            os.chmod(ro_dir, 0o700)

        checks["originalUntouched"] = sha256(valid.read_bytes()).hexdigest() == orig_sha
    return checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-out", type=Path, required=True)
    args = parser.parse_args()

    t0 = time.perf_counter()
    pair_results = [
        _bench_pair(10, render_visual=True),
        _bench_pair(100, render_visual=False),
        _bench_pair(400, render_visual=False),
        _bench_pair(1000, render_visual=False),
        _bench_pair(100, identical_worst_case=True, render_visual=False),
    ]
    desc_10k = _bench_10k_descriptors()
    recovery = _failure_recovery_checks()
    all_recovery_ok = all(recovery.values())

    report = {
        "schemaVersion": 1,
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "totalElapsedSeconds": round(time.perf_counter() - t0, 2),
        "pairBenchmarks": pair_results,
        "descriptor10kBenchmark": desc_10k,
        "failureRecovery": recovery,
        "allRecoveryPassed": all_recovery_ok,
        "peakRssMbOverall": _peak_rss_mb(),
    }
    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if all_recovery_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
