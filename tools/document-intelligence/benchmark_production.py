#!/usr/bin/env python3
"""Milestone 44: Genuine Unique-PDF Scale, Memory, Latency & Recovery Benchmarks.

Eliminates fake deduplication inflation completely! Every document in the unique
scale suites (`100`, `500`, `1,000` unique PDFs, `1,000`-page single PDF, and
`10,000`-page mixed batch) has distinct accounting content and a unique SHA-256.

Deduplication cache-hit throughput is measured in a SEPARATE, explicitly labeled
benchmark so real unique-document throughput is never conflated with cache hits.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence import CancelledError
from workpaper_engine.document_intelligence.analyzer import AnalysisOptions, analyze_pdf
from workpaper_engine.document_intelligence.batch_runner import BatchQueueRunner
from workpaper_engine.document_intelligence.export_excel import (
    ExcelExportOptions,
    export_large_table_streaming,
    export_pdf_to_excel,
)
from workpaper_engine.document_intelligence.financial import analyze_financial_pdf
from workpaper_engine.document_intelligence.layout import reconstruct_layout
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.platform_utils import peak_rss_mb
from workpaper_engine.document_intelligence.tables import extract_tables


def _peak_rss_mb() -> float:
    return peak_rss_mb(include_children=False)


def _make_unique_financial_pdf(path: Path, doc_idx: int, pages: int = 1) -> str:
    c = canvas.Canvas(str(path), pagesize=letter)
    for pg in range(pages):
        c.setFont("Helvetica-Bold", 11)
        c.drawString(72, 745, f"Unique Engagement Schedule #{doc_idx:05d} - Page {pg + 1}")
        c.setFont("Helvetica-Bold", 9)
        c.drawString(72, 710, "Account")
        c.drawRightString(490, 710, "2025")
        c.setFont("Helvetica", 9)
        a1 = 10000 + doc_idx * 17 + pg * 3
        a2 = 5000 + doc_idx * 11 + pg * 5
        tot = a1 + a2
        c.drawString(72, 690, f"Service Line A-{doc_idx}-{pg}")
        c.drawRightString(490, 690, f"${a1:,.2f}")
        c.drawString(72, 672, f"Service Line B-{doc_idx}-{pg}")
        c.drawRightString(490, 672, f"${a2:,.2f}")
        c.drawString(72, 654, "Total Revenue")
        c.drawRightString(490, 654, f"${tot:,.2f}")
        c.showPage()
    c.save()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_unique_scan_pdf(path: Path, idx: int) -> str:
    img = Image.new("RGB", (900, 320), color=(252, 252, 252))
    d = ImageDraw.Draw(img)
    d.text((40, 40), f"SCANNED RECEIPT #{idx:04d}  DATE: 2025-05-{(idx % 28) + 1:02d}", fill=(10, 10, 10))
    d.text((40, 110), f"VENDOR: LOCAL SUPPLY CO #{idx}", fill=(15, 15, 15))
    d.text((40, 180), f"TOTAL PAID: ${(idx + 1) * 42}.50", fill=(10, 10, 10))
    img.save(str(path), "PDF", resolution=150.0)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_unique_batch(count: int, td: Path, label: str) -> dict[str, Any]:
    batch_dir = td / label
    batch_dir.mkdir(parents=True, exist_ok=True)
    gen_t0 = time.monotonic()
    paths: list[Path] = []
    shas: set[str] = set()
    for i in range(count):
        p = batch_dir / f"u_{i:05d}.pdf"
        shas.add(_make_unique_financial_pdf(p, i, pages=1))
        paths.append(p)
    gen_s = time.monotonic() - gen_t0

    cpu_t0 = time.process_time()
    wall_t0 = time.monotonic()
    db = batch_dir / "queue.sqlite"
    runner = BatchQueueRunner(db, max_workers=4, max_retries=0)
    runner.enqueue(paths)
    summary = runner.run(
        lambda fp: {
            "pages": analyze_pdf(str(fp), options=AnalysisOptions(detect_handwriting=False)).page_count
        },
        deduplicate=False,  # STRICTLY NO DEDUPLICATION!
    )
    wall_s = max(0.001, time.monotonic() - wall_t0)
    cpu_s = time.process_time() - cpu_t0
    comp = summary["counts"].get("completed", 0)
    fail = summary["counts"].get("failed", 0)
    if comp != count or fail != 0:
        raise RuntimeError(f"Benchmark {label} failed: completed={comp}/{count}, failed={fail}")
    return {
        "benchmark": label,
        "uniqueDocuments": count,
        "distinctSha256Count": len(shas),
        "deduplicationEnabled": False,
        "completed": summary["counts"].get("completed", 0),
        "failed": summary["counts"].get("failed", 0),
        "generationSeconds": round(gen_s, 3),
        "processingWallSeconds": round(wall_s, 3),
        "cpuSeconds": round(cpu_s, 3),
        "cpuPercent": round((cpu_s / wall_s) * 100.0, 1),
        "uniqueDocsPerSecond": round(count / wall_s, 2),
        "peakRssMb": _peak_rss_mb(),
    }


def run_all_benchmarks(out_json: Path) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="docintel_bench_") as td_str:
        td = Path(td_str)

        # 1-3: Genuine unique PDF batches (100, 500, 1,000 unique PDFs — zero dedup!)
        for n in (100, 500, 1000):
            res = _run_unique_batch(n, td, f"unique_{n}_pdfs")
            results.append(res)
            print(f"[BENCH] {res['benchmark']}: {res['completed']}/{n} unique PDFs in {res['processingWallSeconds']}s ({res['uniqueDocsPerSecond']} docs/s, RSS {res['peakRssMb']} MB)", flush=True)

        # 4: Individual 1,000-page PDF
        p1000 = td / "single_1000_page.pdf"
        g0 = time.monotonic()
        sha1000 = _make_unique_financial_pdf(p1000, 99999, pages=1000)
        g_s = time.monotonic() - g0
        t0 = time.monotonic()
        c0 = time.process_time()
        model1000 = analyze_pdf(str(p1000), options=AnalysisOptions(detect_handwriting=False))
        w_s = max(0.001, time.monotonic() - t0)
        c_s = time.process_time() - c0
        r1000 = {
            "benchmark": "single_1000_page_pdf",
            "pageCount": model1000.page_count,
            "fileSha256": sha1000[:16],
            "generationSeconds": round(g_s, 3),
            "processingWallSeconds": round(w_s, 3),
            "cpuSeconds": round(c_s, 3),
            "pagesPerSecond": round(model1000.page_count / w_s, 2),
            "peakRssMb": _peak_rss_mb(),
        }
        results.append(r1000)
        print(f"[BENCH] single_1000_page_pdf: {model1000.page_count} pages in {r1000['processingWallSeconds']}s ({r1000['pagesPerSecond']} pages/s)", flush=True)

        # 5: Mixed 10,000-page genuine unique batch (20 unique 500-page PDFs = 10,000 unique pages!)
        mix_dir = td / "mixed_10000_pages"
        mix_dir.mkdir()
        mg0 = time.monotonic()
        mix_paths = []
        mix_shas = set()
        for i in range(20):
            mp = mix_dir / f"big_{i:02d}_500p.pdf"
            mix_shas.add(_make_unique_financial_pdf(mp, 50000 + i, pages=500))
            mix_paths.append(mp)
        mg_s = time.monotonic() - mg0
        mt0 = time.monotonic()
        mc0 = time.process_time()
        total_pages_analyzed = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [
                pool.submit(
                    analyze_pdf,
                    str(p),
                    options=AnalysisOptions(detect_handwriting=False),
                )
                for p in mix_paths
            ]
            for f in futs:
                total_pages_analyzed += f.result().page_count
        mw_s = max(0.001, time.monotonic() - mt0)
        mc_s = time.process_time() - mc0
        r10k = {
            "benchmark": "mixed_10000_page_batch",
            "uniqueDocuments": 20,
            "distinctSha256Count": len(mix_shas),
            "totalPagesAnalyzed": total_pages_analyzed,
            "generationSeconds": round(mg_s, 3),
            "processingWallSeconds": round(mw_s, 3),
            "cpuSeconds": round(mc_s, 3),
            "pagesPerSecond": round(total_pages_analyzed / mw_s, 2),
            "peakRssMb": _peak_rss_mb(),
        }
        results.append(r10k)
        print(f"[BENCH] mixed_10000_page_batch: {total_pages_analyzed} unique pages in {r10k['processingWallSeconds']}s ({r10k['pagesPerSecond']} pages/s)", flush=True)

        # 6: Scanned-only Tesseract OCR batch (10 unique scanned PDFs)
        scan_dir = td / "scanned_only_ocr"
        scan_dir.mkdir()
        scan_paths = []
        for i in range(10):
            sp = scan_dir / f"scan_{i:02d}.pdf"
            _make_unique_scan_pdf(sp, i)
            scan_paths.append(sp)
        st0 = time.monotonic()
        ocr_words = 0
        for sp in scan_paths:
            ores = ocr_pdf(str(sp), options=OcrOptions(backend="tesseract"))
            ocr_words += sum(len(pg.words) if hasattr(pg, "words") else len(pg.get("words", [])) for pg in ores.get("pages", []))
        sw_s = max(0.001, time.monotonic() - st0)
        rscan = {
            "benchmark": "scanned_only_10_unique_ocr",
            "uniqueDocuments": 10,
            "engine": "tesseract",
            "wordsExtracted": ocr_words,
            "processingWallSeconds": round(sw_s, 3),
            "docsPerSecond": round(10 / sw_s, 2),
            "peakRssMb": _peak_rss_mb(),
        }
        results.append(rscan)
        print(f"[BENCH] scanned_only_10_unique_ocr: 10 scans ({ocr_words} words) in {rscan['processingWallSeconds']}s", flush=True)

        # 7: Large financial table & 6,000-row streaming Excel export
        big_rows = [["Row", "Account", "Prior", "Current", "Variance"]] + [
            [i, f"Acct-{i:05d}", f"${i * 10.0:,.2f}", f"${i * 11.25:,.2f}", f"${i * 1.25:,.2f}"]
            for i in range(1, 6001)
        ]
        xl_out = td / "large_6000_rows.xlsx"
        xt0 = time.monotonic()
        xrep = export_large_table_streaming(big_rows, xl_out, overwrite=True)
        xw_s = max(0.001, time.monotonic() - xt0)
        rxl = {
            "benchmark": "large_excel_6000_rows_streaming",
            "rows": 6000,
            "cells": xrep.cell_count,
            "numericCells": xrep.numeric_cell_count,
            "outputSizeKb": round(xl_out.stat().st_size / 1024.0, 2),
            "processingWallSeconds": round(xw_s, 3),
            "rowsPerSecond": round(6000 / xw_s, 1),
            "peakRssMb": _peak_rss_mb(),
        }
        results.append(rxl)
        print(f"[BENCH] large_excel_6000_rows_streaming: 6000 rows in {rxl['processingWallSeconds']}s ({rxl['outputSizeKb']} KB)", flush=True)

        # 8: Cancellation latency on 1,000-page PDF
        cancel_ev = threading.Event()
        cancel_t0 = time.monotonic()
        cancelled_ms = None
        def _trigger() -> None:
            time.sleep(0.05)
            cancel_ev.set()
        thr = threading.Thread(target=_trigger, daemon=True)
        thr.start()
        try:
            analyze_pdf(str(p1000), options=AnalysisOptions(detect_handwriting=False), cancel=cancel_ev)
        except CancelledError:
            cancelled_ms = round((time.monotonic() - cancel_t0 - 0.05) * 1000.0, 2)
        thr.join(timeout=2.0)
        results.append({
            "benchmark": "cancellation_latency_1000_page_pdf",
            "cancelledCleanly": cancelled_ms is not None,
            "cancellationLatencyMs": max(0.0, cancelled_ms) if cancelled_ms is not None else None,
        })

        # 9: Separate, explicitly labeled SHA-256 Deduplication Cache-Hit Benchmark (NOT mixed with unique throughput!)
        dedup_dir = td / "dedup_cache_hit_only"
        dedup_dir.mkdir()
        seed_pdf = dedup_dir / "seed.pdf"
        _make_unique_financial_pdf(seed_pdf, 777, pages=1)
        dup_paths = [seed_pdf] * 1000
        dt0 = time.monotonic()
        drunner = BatchQueueRunner(dedup_dir / "dedup.sqlite", max_workers=4)
        drunner.enqueue(dup_paths)
        dsum = drunner.run(lambda fp: {"pages": analyze_pdf(str(fp)).page_count}, deduplicate=True)
        dw_s = max(0.001, time.monotonic() - dt0)
        results.append({
            "benchmark": "deduplication_cache_hit_1000_identical_refs_SEPARATE",
            "note": "Explicitly separated SHA-256 deduplication benchmark (1 unique PDF + 999 cache hits); NOT unique-PDF throughput.",
            "completed": dsum["counts"].get("completed", 0),
            "deduplicated": dsum["counts"].get("deduplicated", 0),
            "processingWallSeconds": round(dw_s, 3),
            "peakRssMb": _peak_rss_mb(),
        })

        # 10: Milestone 71 — Separated Phase Timings (25 unique financial PDFs)
        phase_dir = td / "separated_phases"
        phase_dir.mkdir()
        phase_pdfs = []
        for i in range(25):
            pp = phase_dir / f"ph_{i:03d}.pdf"
            _make_unique_financial_pdf(pp, 80000 + i, pages=1)
            phase_pdfs.append(pp)

        t_an0 = time.monotonic()
        models = [analyze_pdf(str(pp), options=AnalysisOptions(detect_handwriting=False)) for pp in phase_pdfs]
        t_an = time.monotonic() - t_an0

        t_ly0 = time.monotonic()
        layouts = [reconstruct_layout(m) for m in models]
        t_ly = time.monotonic() - t_ly0

        t_tb0 = time.monotonic()
        tables = [extract_tables(str(pp)) for pp in phase_pdfs]
        t_tb = time.monotonic() - t_tb0

        t_fn0 = time.monotonic()
        fins = [analyze_financial_pdf(str(pp)) for pp in phase_pdfs]
        t_fn = time.monotonic() - t_fn0

        t_xl0 = time.monotonic()
        for idx, pp in enumerate(phase_pdfs):
            export_pdf_to_excel(str(pp), phase_dir / f"ph_{idx:03d}.xlsx", options=ExcelExportOptions(overwrite=True))
        t_xl = time.monotonic() - t_xl0

        t_e2e = t_an + t_ly + t_tb + t_fn + t_xl
        results.append({
            "benchmark": "separated_pipeline_phases_25_unique_docs",
            "uniqueDocuments": 25,
            "phasesSeconds": {
                "analysisOnly": round(t_an, 3),
                "layoutOnly": round(t_ly, 3),
                "tableExtractionOnly": round(t_tb, 3),
                "financialValidationOnly": round(t_fn, 3),
                "excelExportOnly": round(t_xl, 3),
                "endToEndSum": round(t_e2e, 3),
            },
            "endToEndDocsPerSecond": round(25 / max(0.001, t_e2e), 2),
            "peakRssMb": _peak_rss_mb(),
        })
        print(f"[BENCH] separated_pipeline_phases_25_unique_docs: analysis={t_an:.2f}s layout={t_ly:.2f}s tables={t_tb:.2f}s financial={t_fn:.2f}s excel={t_xl:.2f}s", flush=True)

        # 11: Concurrent Multi-Job Execution (4 simultaneous mixed jobs: analysis, table, financial, Excel)
        ct0 = time.monotonic()
        def _job(kind: str, p: Path, idx: int) -> str:
            if kind == "analyze":
                return str(analyze_pdf(str(p), options=AnalysisOptions(detect_handwriting=False)).page_count)
            if kind == "tables":
                return str(len(extract_tables(str(p)).tables))
            if kind == "financial":
                return str(len(analyze_financial_pdf(str(p)).to_dict()))
            export_pdf_to_excel(str(p), phase_dir / f"conc_{idx}.xlsx", options=ExcelExportOptions(overwrite=True))
            return "xlsx_ok"

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [
                pool.submit(_job, ["analyze", "tables", "financial", "excel"][i % 4], phase_pdfs[i], i)
                for i in range(16)
            ]
            conc_out = [f.result() for f in futs]
        cw_s = max(0.001, time.monotonic() - ct0)
        results.append({
            "benchmark": "concurrent_multi_job_16_tasks_4_workers",
            "tasksCompleted": len(conc_out),
            "processingWallSeconds": round(cw_s, 3),
            "tasksPerSecond": round(len(conc_out) / cw_s, 2),
            "peakRssMb": _peak_rss_mb(),
        })

    payload = {
        "schemaVersion": "LedgerPDF-Production-Benchmarks-2.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "host": {
            "platform": sys.platform,
            "rssUnitSource": "bytes_converted_to_MiB" if sys.platform == "darwin" else "KiB_converted_to_MiB",
            "cpuCount": os.cpu_count(),
            "pythonVersion": sys.version.split()[0],
        },
        "benchmarks": results,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote genuine production benchmarks to {out_json}", flush=True)
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/docintel_production_benchmarks.json")
    run_all_benchmarks(target)
