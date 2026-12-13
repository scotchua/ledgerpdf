#!/usr/bin/env python3
"""Milestone 97: Production Performance Benchmark & Native-vs-OCR Lane Isolation Proof.

Measures:
  - Engine module cold import/startup latency
  - First-page native PDF analysis latency
  - Interactive region OCR latency
  - Multi-page OCR throughput (4-page scanned financial packet)
  - Table recognition latency & throughput
  - Excel export latency
  - Peak RSS memory (MiB) & CPU time
  - Cooperative cancellation latency
  - Concurrent mixed workload: native PDF latency WHILE heavy scanned OCR runs simultaneously
    in DocumentIntelligenceScheduler (proving OCR jobs never starve native PDFs!)
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.document_intelligence import DocumentIntelligenceError
from workpaper_engine.document_intelligence.analyzer import analyze_pdf
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.font_assets import render_frozen_scanned_pdf
from workpaper_engine.document_intelligence.ocr_engine import OcrOptions, ocr_pdf
from workpaper_engine.document_intelligence.scheduler import DocumentIntelligenceScheduler, current_rss_mb
from workpaper_engine.document_intelligence.tables import extract_tables


def _make_native_schedule(path: Path, n_rows: int = 30) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(48, 755, "Performance Benchmark Comparative Schedule")
    c.setFont("Courier-Bold", 8.5)
    c.drawString(48, 732, "Account"); c.drawRightString(340, 732, "2023"); c.drawRightString(460, 732, "2024")
    c.line(46, 728, 465, 728)
    y = 710
    c.setFont("Courier", 8.5)
    for r in range(n_rows):
        c.drawString(48, y, f"Line Item {r + 1:02d}")
        c.drawRightString(340, y, f"{1000 + r * 37:,.2f}")
        c.drawRightString(460, y, f"{1200 + r * 41:,.2f}")
        y -= 18
    c.showPage()
    c.save()


def run_m97_benchmark(out_json: Path) -> dict[str, Any]:
    t_all = time.monotonic()
    cpu_start = time.process_time()

    # 1. Cold Python module startup time
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", "import workpaper_engine.document_intelligence.ocr_engine, workpaper_engine.document_intelligence.tables, workpaper_engine.document_intelligence.export_excel"],
        cwd=str(REPO_ROOT / "engine"),
        capture_output=True,
        timeout=30,
    )
    startup_ms = round((time.monotonic() - t0) * 1000.0, 2)

    with tempfile.TemporaryDirectory(prefix="ledgerpdf_m97_perf_") as td:
        root = Path(td)
        native_pdf = root / "native_30rows.pdf"
        _make_native_schedule(native_pdf, n_rows=30)

        scan_1p = root / "scan_1p.pdf"
        render_frozen_scanned_pdf(
            title="PERF SCAN 1P",
            rows=[("Revenue", "$48,250.00"), ("Expenses", "$19,120.00"), ("Net Income", "$29,130.00")],
            out_pdf=scan_1p,
            font_role="proportional",
            point_size=11.0,
            dpi=200,
            seed=9701,
        )

        # Build 4-page scanned PDF
        from pypdf import PdfReader, PdfWriter
        scan_4p = root / "scan_4p.pdf"
        wr = PdfWriter()
        for pg in range(4):
            p_i = root / f"scan_pg_{pg}.pdf"
            render_frozen_scanned_pdf(
                title=f"PERF SCAN PAGE {pg + 1}",
                rows=[("Line A", f"${1200 + pg * 100:,.2f}"), ("Total", f"${1200 + pg * 100:,.2f}")],
                out_pdf=p_i,
                font_role="monospace",
                point_size=11.0,
                dpi=200,
                seed=9710 + pg,
            )
            wr.add_page(PdfReader(str(p_i)).pages[0])
        with scan_4p.open("wb") as fh:
            wr.write(fh)

        # 2. First-page native analysis
        t0 = time.monotonic()
        analyze_pdf(str(native_pdf))
        first_page_analysis_ms = round((time.monotonic() - t0) * 1000.0, 2)

        # 3. Table recognition
        t0 = time.monotonic()
        tres = extract_tables(str(native_pdf))
        table_rec_ms = round((time.monotonic() - t0) * 1000.0, 2)

        # 4. Excel export
        xlsx_out = root / "perf.xlsx"
        t0 = time.monotonic()
        export_pdf_to_excel(str(native_pdf), xlsx_out, options=ExcelExportOptions(overwrite=True))
        excel_export_ms = round((time.monotonic() - t0) * 1000.0, 2)

        # 5. Interactive region OCR (cropped ROI)
        from workpaper_engine.document_intelligence.ir import BBox
        t0 = time.monotonic()
        ocr_pdf(str(scan_1p), options=OcrOptions(backend="auto", region=BBox(0.05, 0.05, 0.95, 0.45)))
        region_ocr_ms = round((time.monotonic() - t0) * 1000.0, 2)

        # 6. Multi-page OCR (4 pages)
        t0 = time.monotonic()
        ocr_pdf(str(scan_4p), options=OcrOptions(backend="auto"))
        multipage_ocr_4p_ms = round((time.monotonic() - t0) * 1000.0, 2)

        # 7. Cancellation latency (pre-set cancel event)
        from workpaper_engine.document_intelligence import CancelledError as DiCancelledError
        cancel_ev = threading.Event()
        cancel_ev.set()
        t0 = time.monotonic()
        cancelled_ok = False
        try:
            ocr_pdf(str(scan_4p), options=OcrOptions(backend="auto"), cancel=cancel_ev)
        except DiCancelledError:
            cancelled_ok = True
        cancel_latency_ms = round((time.monotonic() - t0) * 1000.0, 3)

        # 8. Concurrent mixed workload: heavy 4-page OCR running in ocr_pool while 4 native PDFs run in native_pool!
        native_latencies_ms: list[float] = []
        with DocumentIntelligenceScheduler() as sched:
            ocr_fut = sched.submit_ocr(ocr_pdf, str(scan_4p), options=OcrOptions(backend="auto"))
            time.sleep(0.05)  # Ensure OCR has actively started in ocr_pool
            nat_t0 = time.monotonic()
            nat_futs = [sched.submit_native(extract_tables, str(native_pdf)) for _ in range(4)]
            for nf in nat_futs:
                _ = nf.result()
                native_latencies_ms.append(round((time.monotonic() - nat_t0) * 1000.0, 2))
            ocr_still_running_after_native = not ocr_fut.done()
            _ = ocr_fut.result()
            sched_metrics = sched.metrics()

    cpu_elapsed = round(time.process_time() - cpu_start, 3)
    rss_mb = current_rss_mb()

    payload = {
        "schemaVersion": "LedgerPDF-M97-Performance-Optimization-1.0",
        "generatedAtUtc": datetime.now(timezone.utc).isoformat(),
        "elapsedSeconds": round(time.monotonic() - t_all, 2),
        "coldStartupMs": startup_ms,
        "coldStartupReturnCode": proc.returncode,
        "firstPageNativeAnalysisMs": first_page_analysis_ms,
        "tableRecognition30RowsMs": table_rec_ms,
        "tablesDetected": len(tres.tables),
        "excelExport30RowsMs": excel_export_ms,
        "interactiveRegionOcrMs": region_ocr_ms,
        "multipageOcr4PagesMs": multipage_ocr_4p_ms,
        "multipageOcrMsPerPage": round(multipage_ocr_4p_ms / 4.0, 2),
        "cancellationVerified": cancelled_ok,
        "cancellationLatencyMs": cancel_latency_ms,
        "mixedWorkloadIsolation": {
            "native4DocsCompletedMs": max(native_latencies_ms),
            "nativeLatenciesMs": native_latencies_ms,
            "nativeCompletedBeforeHeavyOcrFinished": ocr_still_running_after_native,
            "schedulerMetrics": sched_metrics,
        },
        "peakRssMb": rss_mb,
        "processCpuSeconds": cpu_elapsed,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        f"[M97] Performance benchmark complete: startup={startup_ms}ms | native={first_page_analysis_ms}ms | "
        f"regionOCR={region_ocr_ms}ms | cancel={cancel_latency_ms}ms | mixedNative4Docs={max(native_latencies_ms)}ms "
        f"(finishedBeforeOCR={ocr_still_running_after_native}) | RSS={rss_mb}MiB",
        flush=True,
    )
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "tools/document-intelligence/validation-results/m97_performance_optimization.json"
    run_m97_benchmark(target)
