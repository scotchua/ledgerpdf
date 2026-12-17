# Native PDF Editor Benchmarks

Measured directly on this workstation (macOS ARM64, Python 3.14.6 venv) via [benchmark_perf.py](file:///tmp/ledgerpdf-gemini-advanced-editor/tools/validation/benchmark_perf.py) against synthetic LedgerPDF documents of **1, 10, 50, and 120 pages** (`18` text rows per page), inspecting, previewing (with before/after/diff PNG generation via PDFium), and atomically applying a paragraph reflow edit to the final page.

## 1. Latency & Memory Profile (`benchmarks.json`)

| Page Count | File Size (KiB) | Inspect Last Page (ms) | Preview w/ Diff PNGs (ms) | Apply Atomic Copy (ms) | Traced Python Peak (`tracemalloc`, MiB) | Process Max RSS (MiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1.6 | 103.08 | 209.60 | 149.79 | 75.41 | 215.61 |
| 10 | 7.9 | 55.95 | 176.36 | 151.14 | 46.76 | 219.23 |
| 50 | 35.9 | 61.46 | 202.68 | 189.81 | 48.59 | 229.69 |
| 120 | 85.3 | 77.75 | 262.35 | 260.13 | 48.67 | 231.78 |

*Observations:*
- Page inspection, preview rendering, and atomic apply remain **sub-270 ms** even on page 120 of a 120-page document because stream parsing and pixel diffing operate strictly on the single target page rather than decoding every page's streams.
- Python heap allocation (`tracemalloc` peak) stays flat around **~48.7 MiB** across 10 -> 120 pages, with process max RSS growing by only **16.17 MiB** from 1 page to 120 pages.
- Full 120-page validation test ([test_native_editor_reliability.py](file:///tmp/ledgerpdf-gemini-advanced-editor/engine/tests/test_native_editor_reliability.py)) also passes under the `< 5s` inspect/preview/apply SLA inside `pytest`.

## 2. Validation Lab Throughput

- Parallel execution (`ProcessPoolExecutor`, 14 workers) completed **3,700 unique synthetic PDFs** and **34,349 real editing, verification, and refusal operations** in **81.61 s** (~**421 ops/s** sustained, including PDFium, `pypdf`, Poppler CLI subprocesses, and Apple Quartz checks).

## 3. Reproduction

```bash
cd /tmp/ledgerpdf-gemini-advanced-editor
engine/.venv/bin/python tools/validation/benchmark_perf.py
```
