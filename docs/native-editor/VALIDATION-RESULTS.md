# Independent Validation Laboratory Results (Phase 11 — Historical v1 Snapshot)

> [!WARNING]
> **Superseded:** This v1 snapshot (`34,349` ops) is **superseded** by Validation Lab v2 and Validation Lab v3 in [VALIDATION-RESULTS-V2.md](VALIDATION-RESULTS-V2.md), which enforce strict operation taxonomy separation (`edit` / `inspection` / `assertion` / `round_trip` / `expected_refusal`), exact `NativeEditRefusal.code` + byte immutability checks, full `pypdf`/Quartz/PDFium/Poppler cross-reader verification, and poisoned calibration controls.

- **Corpus location (outside Git):** `<artifacts-root>`
- **Generation script:** [generate_corpus.py](../../tools/validation/generate_corpus.py)
- **Runner script:** [run_validation_lab.py](../../tools/validation/run_validation_lab.py)
- **Execution environment:** 14 worker processes (`ProcessPoolExecutor`), macOS ARM64, elapsed **81.61 s**
- **Uniqueness verification:** 3,700 unique synthetic PDFs (0 duplicate SHA-256 digests within or across splits; frozen held-out hashes verified before evaluation)
- **Independent PDF generators:** ReportLab, `pikepdf` direct content streams, `pypdf` + Pillow, Apple Quartz / CoreGraphics (`CGPDFContextCreateWithURL`)

## 1. Aggregate Outcomes

| Metric | Total | Main Corpus (3,500 docs) | Held-Out Frozen Corpus (200 docs) |
|---|---:|---:|---:|
| Generated unique PDFs | **3,700** | 3,500 | 200 |
| Attempted real operations | **34,349** | 32,531 | 1,818 |
| Successful native edits (`edit_passed`) | **27,053** | 25,626 | 1,427 |
| Expected safety refusals (`expected_refusal_passed`) | **7,296** | 6,905 | 391 |
| Unexpected refusals (`unexpected_refusal`) | **0** | 0 | 0 |
| Failures (`failed`) | **0** | 0 | 0 |
| Untested | **0** | 0 | 0 |

> [!NOTE]
> Safety refusals (e.g., overlap with neighboring schedules, column overflow without explicit user permission, missing glyphs without approved font substitution, out-of-CropBox placement, missing `/Alt` text on tagged images, malformed `/StructTreeRoot`, and corrupt PDFs) are counted separately under `expected_refusal_passed` and are never conflated with successful edits (`edit_passed`).

## 2. Independent Reader Verification Counts

| Reader / Validator | Role | Checks Executed |
|---|---|---:|
| PDFium (`pypdfium2`) | Text extraction + visual bounding-box/pixel containment (100% of edited artifacts) | **5,502** |
| `pypdf` | Independent structural & text extraction parse (100% of edited artifacts) | **5,502** |
| Poppler `pdftotext` | CLI text extraction across 100% held-out + 20% stratified main corpus | **1,265** |
| Poppler `pdftoppm` | Independent PNG rasterization across 100% held-out + 20% stratified main corpus | **1,265** |
| Apple Quartz (`CGPDFDocument`) | Native CoreGraphics PDF parse, CropBox check & CGBitmapContext rasterize (100% held-out + 20% main) | **1,265** |

## 3. Main Corpus Breakdown (3,500 Documents)

| Category | Docs Generated | Attempted Ops | `edit_passed` | `expected_refusal_passed` | Failed | Unexpected Refusal |
|---|---:|---:|---:|---:|---:|---:|
| `native_text` | 1,000 | 11,250 | 9,000 | 2,250 | 0 | 0 |
| `subset_fonts` | 500 | 4,500 | 3,500 | 1,000 | 0 | 0 |
| `multi_column` | 500 | 4,000 | 3,000 | 1,000 | 0 | 0 |
| `accounting` | 500 | 4,000 | 3,500 | 500 | 0 | 0 |
| `rotated_cropped` | 250 | 2,062 | 1,500 | 562 | 0 | 0 |
| `tagged` | 250 | 2,469 | 1,876 | 593 | 0 | 0 |
| `shared_objects` | 250 | 2,250 | 1,750 | 500 | 0 | 0 |
| `mixed_content` | 250 | 2,000 | 1,500 | 500 | 0 | 0 |
| **Total Main** | **3,500** | **32,531** | **25,626** | **6,905** | **0** | **0** |

## 4. Frozen Held-Out Corpus Breakdown (200 Documents)

| Category | Docs Generated | Attempted Ops | `edit_passed` | `expected_refusal_passed` | Failed | Unexpected Refusal |
|---|---:|---:|---:|---:|---:|---:|
| `native_text` | 40 | 450 | 360 | 90 | 0 | 0 |
| `subset_fonts` | 25 | 225 | 175 | 50 | 0 | 0 |
| `multi_column` | 25 | 200 | 150 | 50 | 0 | 0 |
| `accounting` | 30 | 240 | 210 | 30 | 0 | 0 |
| `rotated_cropped` | 20 | 165 | 120 | 45 | 0 | 0 |
| `tagged` | 20 | 198 | 152 | 46 | 0 | 0 |
| `shared_objects` | 20 | 180 | 140 | 40 | 0 | 0 |
| `mixed_content` | 20 | 160 | 120 | 40 | 0 | 0 |
| **Total Held-Out** | **200** | **1,818** | **1,427** | **391** | **0** | **0** |

## 5. Reproduction Command

```bash
engine/.venv/bin/python tools/validation/generate_corpus.py --artifacts-root <artifacts-root> --clean
engine/.venv/bin/python tools/validation/run_validation_lab.py --artifacts-root <artifacts-root> --strict-portable
```
