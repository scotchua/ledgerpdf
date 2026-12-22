#!/usr/bin/env python3
"""Scale benchmark suite for 10-, 100-, 1,000-, and 10,000-page synthetic PDFs (M143-M144)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import resource
import sys
import tempfile
import time
from typing import Any

import pikepdf
from pikepdf import Dictionary, Name

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from workpaper_engine.production.accessibility import audit_accessibility
from workpaper_engine.production.optimizer import analyze_space_usage, optimize_pdf
from workpaper_engine.production.standards import inspect_standards


def _rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes; Linux reports kilobytes
    return round(usage / (1024.0 * 1024.0) if sys.platform == "darwin" else usage / 1024.0, 2)


def _generate_n_page_pdf(out_path: Path, n_pages: int) -> float:
    t0 = time.perf_counter()
    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    # Share one lightweight stream template per chunk for fast deterministic generation
    for i in range(n_pages):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.obj[Name("/Resources")] = Dictionary(Font=Dictionary({"/F1": font}))
        content = f"BT /F1 10 Tf 54 720 Td (Benchmark Page {i + 1} of {n_pages}  Amount $8,175.00) Tj ET\n".encode("ascii")
        pg.obj[Name("/Contents")] = pdf.make_stream(content)
    pdf.save(out_path, linearize=False, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    pdf.close()
    return round((time.perf_counter() - t0) * 1000.0, 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--page-counts", nargs="+", type=int, default=[10, 100, 1000, 10000])
    args = parser.parse_args()

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="scale-bench-") as td:
        tdir = Path(td)
        for n in args.page_counts:
            pdf_path = tdir / f"bench_{n}p.pdf"
            gen_ms = _generate_n_page_pdf(pdf_path, n)
            size_bytes = pdf_path.stat().st_size

            row: dict[str, Any] = {
                "pages": n,
                "sourceBytes": size_bytes,
                "generateMs": gen_ms,
                "measured": True,
                "metrics": {},
            }

            # Space analysis
            t0 = time.perf_counter()
            sp = analyze_space_usage(pdf_path)
            dt = (time.perf_counter() - t0) * 1000.0
            row["metrics"]["spaceAnalyze"] = {
                "elapsedMs": round(dt, 1),
                "pagesPerSec": round(n / max(dt / 1000.0, 1e-6), 1),
                "reportedPages": sp["pageCount"],
            }

            # Standards inspect
            t0 = time.perf_counter()
            st = inspect_standards(pdf_path)
            dt = (time.perf_counter() - t0) * 1000.0
            row["metrics"]["standardsInspect"] = {
                "elapsedMs": round(dt, 1),
                "pagesPerSec": round(n / max(dt / 1000.0, 1e-6), 1),
                "pdfVersion": st["pdfVersion"],
            }

            # Accessibility audit (for <= 10,000 pages)
            t0 = time.perf_counter()
            aa = audit_accessibility(pdf_path)
            dt = (time.perf_counter() - t0) * 1000.0
            row["metrics"]["a11yAudit"] = {
                "elapsedMs": round(dt, 1),
                "pagesPerSec": round(n / max(dt / 1000.0, 1e-6), 1),
                "errorCount": aa["errorCount"],
            }

            # Optimize (<= 1,000 pages full run; 10,000 pages also measured if fast)
            opt_out = tdir / f"bench_{n}p_opt.pdf"
            t0 = time.perf_counter()
            op = optimize_pdf(pdf_path, opt_out, profile="office")
            dt = (time.perf_counter() - t0) * 1000.0
            row["metrics"]["optimizeOffice"] = {
                "elapsedMs": round(dt, 1),
                "pagesPerSec": round(n / max(dt / 1000.0, 1e-6), 1),
                "afterBytes": op["afterBytes"],
            }
            opt_out.unlink(missing_ok=True)
            pdf_path.unlink(missing_ok=True)
            row["peakRssMb"] = _rss_mb()
            rows.append(row)
            print(f"Bench {n}p: gen={gen_ms}ms space={row['metrics']['spaceAnalyze']['elapsedMs']}ms opt={row['metrics']['optimizeOffice']['elapsedMs']}ms rss={row['peakRssMb']}MB", flush=True)

    payload = {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "measuredOnly": True,
        "projectionsIncluded": False,
        "workloads": rows,
    }
    (out_dir / "scale-benchmarks.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    md_lines = [
        "# LedgerPDF Production Platform — Measured Scale Benchmarks",
        "",
        f"- **Platform:** `{sys.platform}` / Python `{payload['python']}`",
        "- **All figures below are actual measured runs (zero projections, zero cache-hit reuse).**",
        "",
        "| Pages | Source Bytes | Space Audit (ms) | Standards Inspect (ms) | A11y Audit (ms) | Optimize Office (ms) | Peak RSS (MB) |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        m = r["metrics"]
        md_lines.append(
            f"| {r['pages']:,} | {r['sourceBytes']:,} | {m['spaceAnalyze']['elapsedMs']} | {m['standardsInspect']['elapsedMs']} | {m['a11yAudit']['elapsedMs']} | {m['optimizeOffice']['elapsedMs']} | {r['peakRssMb']} |"
        )
    (out_dir / "scale-benchmarks.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
