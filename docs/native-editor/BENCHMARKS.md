# Native PDF Editor Benchmarks

Measured directly on this workstation (`macOS 27.3` Build `26C60`, `Darwin 27.3.0`, `arm64`, Python `3.14.6` venv) via [benchmark_perf.py](../../tools/validation/benchmark_perf.py) against synthetic LedgerPDF documents of **1, 10, 50, and 120 pages** (`18` text rows per page), inspecting, previewing (with before/after/diff PNG generation via PDFium), and atomically applying a paragraph reflow edit to the final page.

## 1. Latency & Memory Profile (`results_v3/benchmarks_perf.json`)

> [!NOTE]
> `benchmark_perf.py` converts `resource.getrusage(resource.RUSAGE_SELF).ru_maxrss` cleanly across OS conventions (`macOS` reports bytes while `Linux` reports KiB).

| Page Count | File Size (KiB) | Inspect Last Page (ms) | Preview w/ Diff PNGs (ms) | Apply Atomic Copy (ms) | Traced Python Peak (`tracemalloc`, MiB) | Process Max RSS (MiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1.6 | 104.87 | 276.81 | 207.21 | 78.14 | 233.55 |
| 10 | 7.9 | 57.44 | 237.58 | 212.17 | 47.93 | 236.03 |
| 50 | 35.9 | 66.17 | 273.58 | 261.39 | 47.98 | 238.14 |
| 120 | 85.3 | 82.06 | 338.42 | 348.31 | 48.88 | 242.80 |

*Observations:*
- Page inspection, preview rendering, and atomic apply remain **<= 350 ms** even on page 120 of a 120-page document because stream parsing and pixel diffing operate strictly on the single target page rather than decoding every page's streams.
- Python heap allocation (`tracemalloc` peak) stays flat around **~48.9 MiB** across 10 -> 120 pages, with process max RSS growing by only **9.25 MiB** from 1 page to 120 pages.
- Full 120-page validation test ([test_native_editor_reliability.py](../../engine/tests/test_native_editor_reliability.py)) passes comfortably under its `< 5s` SLA inside `pytest`.

## 2. Validation Lab v3 Throughput (`results_v3/benchmarks.json`)

- Parallel execution (`ProcessPoolExecutor`, 14 workers) completed **3,700 unique synthetic PDFs** and **36,261 real editing, inspection, assertion, round-trip, and exact-refusal operations** in **152.08 s** (**238.43 ops/s**, **24.33 docs/s** sustained, including 100% PDFium, `pypdf`, and Apple Quartz checks, mandatory Poppler `pdftotext` + `pdftoppm` checks, and full masked surrounding-pixel preservation).
- *(Historical v1 timing of `81.61 s` across `34,349` ops is superseded; see [VALIDATION-RESULTS-V2.md](VALIDATION-RESULTS-V2.md).)*

## 3. Reproduction

```bash
engine/.venv/bin/python tools/validation/benchmark_perf.py --out <artifacts-dir>/results_v3/benchmarks_perf.json
```
