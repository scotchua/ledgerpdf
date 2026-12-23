# Validation Laboratory v2 & v3 Results & Delta Analysis

Follow-up verification executed on branch `gemini/native-editor-repairs` (rooted at `b8f3f04b06b1edc5e61f8295428607a14f4cb183`, continuing `gemini/advanced-native-pdf-editor`), addressing manifest portability, strict operation taxonomy, full independent multi-reader extraction/pixel/position checks, preview/commit integrity, poisoned calibration controls (**C1–C5**), and full background Electron + Desktop/CLI/MCP parity workflows.

Historical v1 validation artifacts (`results/summary.json` and [VALIDATION-RESULTS.md](VALIDATION-RESULTS.md)) are **preserved untouched and marked superseded**.

---

## 1. Machine & Environment Requirements

- **OS:** `macOS 27.3` (Build `26C60`), `arm64` (`Darwin Kernel Version 27.3.0`, verified via `sw_vers` and `uname -a`)
- **Workers:** 14 parallel worker processes (`ProcessPoolExecutor`)
- **Python Environment:** `Python 3.14.6` (`engine/.venv`), `pikepdf 10.11.0`, `pypdf 7.3.1`, `pypdfium2`, `ReportLab`, `Pillow`, `PyObjC Quartz` (Apple CoreGraphics)
- **External CLI Readers:** Poppler `pdftotext` & `pdftoppm` (`26.08.0`)
- **Desktop Stack (Development Build):** `Node.js v24.16.0`, `Electron v43.8.7` (`app/out/` compiled development bundle)

> [!IMPORTANT]
> Desktop UI workflows were verified against the **compiled development Electron application (`app/out/`)** in hidden background mode (`WPT_DEV_SHOW_WINDOW='0'`). No packaged DMG/MSI/AppImage installer was built or claimed from this branch (`app/scripts/build-engine.mjs` remained untouched per team ownership boundaries). Cross-OS packaging and native Windows/Linux Electron runs remain host-specific until executed on Windows/Linux runners.

---

## 2. Portable Corpus Replay Proof (AC1)

All **3,500 main** and **200 frozen held-out** PDFs (zero alterations to original bytes; every SHA-256 preserved) were exported into a read-only portable corpus root (`corpus_portable`, verified under both standard and spaces+multi-script Unicode paths) with POSIX `relPath` manifests:
- **Strict rules enforced by [manifest_portability.py](../../tools/validation/manifest_portability.py):**
  - Rejects legacy `/tmp/...` or external absolute paths in `--strict-portable` mode (`PATH_OUTSIDE_ROOT`)
  - Rejects missing files (`MISSING_FILE`), altered bytes (`SHA256_MISMATCH`), duplicate `docId` (`DUPLICATE_DOC_ID`), duplicate file `sha256` (`DUPLICATE_SHA256`), `..` traversal or symlink escapes (`PATH_OUTSIDE_ROOT`), wrong split directories (`SPLIT_MEMBERSHIP_MISMATCH`), and unlisted PDFs (`EXTRA_CORPUS_FILES`)
  - Verified by dedicated negative/portability pytest cases in [test_validation_lab.py](../../tools/validation/test_validation_lab.py)

---

## 3. Delta Analysis: Validation Lab v1 -> v2 -> v3 (`results_v3/summary.json`)

> [!NOTE]
> The shift from v1 (`34,349` ops) to v2 (`34,961` ops) and v3 (`36,261` ops) is **not** a pure reclassification of identical operations:
> - **v1 -> v2 (+612 ops):** Reclassified inspections/assertions/round-trips out of `edit_passed`, AND added image/vector/tagged assertions plus path-based & exact-refusal checks (`+580` expected refusals).
> - **v2 -> v3 (+1,300 ops):** Added **tagged** and **shared_objects** round-trip undo/redo & save/reopen parity (`+550` round trips), added `TAGGED_UNMARKED_INSERT_FORBIDDEN` + preview/commit refusal matrix (`SOURCE_CHANGED`, `PREVIEW_MISMATCH`, `OUTPUT_EXISTS` -> `+220` expected refusals), and added financial coordinate/sign/evidence-invalidation assertions (`+530` assertions).

Every v3 operation is logged row-by-row in `results_v3/per_operation_outcomes.jsonl.gz` with **100% mathematical reconciliation** (`sum(statuses) == sum(kinds) == 36,261`):

| Metric / Outcome Bucket | v1 (Superseded) | v2 (`results_v2`) | **v3 (`results_v3`, Current)** | Main (v3) | Held-Out (v3) | Notes |
|---|---:|---:|---:|---:|---:|---|
| Generated unique PDFs | 3,700 | 3,700 | **3,700** | 3,500 | 200 | Frozen held-out corpus unchanged |
| Total operations attempted | 34,349 | 34,961 | **36,261** | 34,162 | 2,099 | 100% reconciled in `per_operation_outcomes.jsonl.gz` |
| **`edit_passed`** (actual PDF mutations) | *27,053 (mixed)* | 10,726 | **10,726** | 10,157 | 569 | Output SHA verified different from source |
| **`inspection_passed`** | *(bundled in v1)* | 4,258 | **4,258** | 4,031 | 227 | Read-only page/font/structure inspections |
| **`assertion_passed`** | *(bundled in v1)* | 7,599 | **8,129** | 7,688 | 441 | Multi-reader text/pixel/financial-coordinate/structure checks |
| **`round_trip_passed`** | *(bundled in v1)* | 4,502 | **5,052** | 4,756 | 296 | Includes tagged & shared_objects undo/redo + save/reopen |
| **`expected_refusal_passed`** | 7,296 | 7,876 | **8,096** | 7,530 | 566 | Exact `NativeEditRefusal.code` + unchanged source/output |
| **`unexpected_refusal`** | 0 | 0 | **0** | 0 | 0 | Zero unexpected engine refusals |
| **`failed`** | 0 | 0 | **0** | 0 | 0 | Zero assertion, reader, or mutation failures |
| **`skipped`** | 0 | 0 | **0** | 0 | 0 | Zero skipped corpus ops |
| Cross-reader disagreements | *Not tracked* | 0 | **0** | 0 | 0 | All active readers agreed across 100% of checked ops |
| Reconciliation verified | — | `true` | **`true`** | `true` | `true` | `sys.flags.optimize` guarded (`ValidationAssertion`) |
| Elapsed time (14 workers) | 81.61 s | 128.46 s | **152.08 s** | — | — | Required readers: `pdfium,pypdf,poppler,quartz` |

---

## 4. Category Breakdown (Validation Lab v3)

### 4.1 Main Corpus (`main`, 3,500 docs, 34,162 ops)

| Category | Docs | Ops | `edit_passed` | `inspection_passed` | `assertion_passed` | `round_trip_passed` | `expected_refusal_passed` | Failed / Unexpected |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `native_text` | 1,000 | 11,250 | 4,000 | 1,000 | 2,000 | 2,000 | 2,250 | 0 / 0 |
| `subset_fonts` | 500 | 4,500 | 1,000 | 1,000 | 1,000 | 500 | 1,000 | 0 / 0 |
| `multi_column` | 500 | 4,500 | 1,500 | 500 | 500 | 500 | 1,500 | 0 / 0 |
| `accounting` | 500 | 4,625 | 500 | 500 | 2,500 | 500 | 625 | 0 / 0 |
| `rotated_cropped` | 250 | 2,062 | 750 | 250 | 250 | 250 | 562 | 0 / 0 |
| `tagged` | 250 | 2,713 | 657 | 281 | 938 | 244 | 593 | 0 / 0 |
| `shared_objects` | 250 | 2,500 | 1,250 | 250 | 250 | 250 | 500 | 0 / 0 |
| `mixed_content` | 250 | 2,012 | 500 | 250 | 250 | 512 | 500 | 0 / 0 |
| **Total Main** | **3,500** | **34,162** | **10,157** | **4,031** | **7,688** | **4,756** | **7,530** | **0 / 0** |

### 4.2 Frozen Held-Out Corpus (`heldout`, 200 docs, 2,099 ops)

| Category | Docs | Ops | `edit_passed` | `inspection_passed` | `assertion_passed` | `round_trip_passed` | `expected_refusal_passed` | Failed / Unexpected |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `native_text` | 40 | 450 | 160 | 40 | 80 | 80 | 90 | 0 / 0 |
| `subset_fonts` | 25 | 225 | 50 | 50 | 50 | 25 | 50 | 0 / 0 |
| `multi_column` | 25 | 225 | 75 | 25 | 25 | 25 | 75 | 0 / 0 |
| `accounting` | 30 | 420 | 30 | 30 | 150 | 30 | 180 | 0 / 0 |
| `rotated_cropped` | 20 | 165 | 60 | 20 | 20 | 20 | 45 | 0 / 0 |
| `tagged` | 20 | 234 | 54 | 22 | 76 | 36 | 46 | 0 / 0 |
| `shared_objects` | 20 | 200 | 100 | 20 | 20 | 20 | 40 | 0 / 0 |
| `mixed_content` | 20 | 180 | 40 | 20 | 20 | 60 | 40 | 0 / 0 |
| **Total Held-Out** | **200** | **2,099** | **569** | **227** | **441** | **296** | **566** | **0 / 0** |

---

## 5. Independent Multi-Reader Text, Geometry, Financial & Poisoned Controls

### 5.1 Reader Check Counts Executed (`results_v3`)

| Reader / Validator | Executed Checks | Share of `edit_passed` (`10,726`) | Coverage Scope |
|---|---:|---:|---|
| PDFium (`pypdfium2`) | **5,739** | **53.5%** per-op (100% of verified edited checkpoints across 3,700 docs) | Word/schedule boxes, text extraction, pixel containment |
| `pypdf` | **5,739** | **53.5%** per-op (100% of verified edited checkpoints) | Text extraction (`y_txt` compared) + `MediaBox`/`CropBox`/`Rotate` |
| Apple Quartz (`CGPDFDocument`) | **5,739** | **53.5%** per-op (100% of verified edited checkpoints) | CoreGraphics text extraction & `CGBitmapContext` pixel diffs |
| Poppler `pdftotext` (`-enc UTF-8`) | **1,265** | **11.8%** per-op | 100% of held-out + 20% stratified main corpus checkpoints |
| Poppler `pdftoppm` | **1,257** | **11.7%** per-op | Same 20%/100% sample on pixel-preservation checks (`1,265 - 1,257 = 8` corresponds to text-only `verify_reader_text` checkpoints without raster diffing) |

*(Why `5,739 < 10,726`: multi-operation documents execute 2–5 sequential edits — e.g., `insert` + `delete` + `split` + `transform` — before running multi-reader text & pixel-preservation assertions on the edited checkpoints and final document.)*

### 5.2 Documented Text Normalization Rules ([reader_verification.py](../../tools/validation/reader_verification.py))

1. **Base normalization:** Apply Unicode `NFC`, expand standard ligatures (`ﬀ`→`ff`, `ﬁ`→`fi`, `ﬂ`→`fl`, `ﬃ`→`ffi`, `ﬄ`→`ffl`), map `\u00a0`, `\u2009`, `\u202f` to ASCII space `' '`, map Unicode minus `\u2212` / dashes cleanly, strip zero-width chars (`\u200b`, `\ufeff`).
2. **Prose rule:** Collapse whitespace runs (`" ".join(s.split())`). Applied symmetrically across PDFium, `pypdf`, Poppler, and Quartz; any needle hit mismatch records `READER_DISAGREEMENT`.
3. **Financial rule:** Whole-token matching only (`_financial_word_matches`, never substring matching inside larger figures like `$18,175.00`); `parse_financial_decimal` uses exact `Decimal`; strips spaces immediately inside accounting parentheses `( 1,250.00 )` → `(1,250.00)`; checks per-reader duplicate occurrences (`8,175.00` >= 2), row Y-bands, and column X-coordinates (`<= 2.5pt` drift) within the **same reader** across before/after states.

### 5.3 Mutation-Catching & Poisoned Calibration Proof (`test_validation_lab.py`)

`test_validation_lab.py` (**13/13 passing**) proves the verifier rejects all 6 corruption classes AND all 5 poisoned calibration controls (**C1–C5**):
- **M1–M6:** Wrong replacement text (`READER_MISSING_TEXT`), swapped/shifted financial figures (`FINANCIAL_AMOUNT_MISMATCH` / `FINANCIAL_POSITION_MISMATCH`), wrong refusal code / stray output file (`WRONG_REFUSAL_CODE` / `STATE_MUTATED_ON_REFUSAL`), unchanged bytes (`OUTPUT_UNCHANGED`), unintended outside-region edits (`OUTSIDE_REGION_PIXEL_CHANGE` / `READER_MISSING_TEXT`), cross-reader disagreement (`READER_DISAGREEMENT` / `READER_MISSING_TEXT`).
- **C1:** `8,175.00` altered to `8,175.05` on page 1 -> fails loudly (`FINANCIAL_AMOUNT_MISMATCH`).
- **C2:** Negative parentheses stripped (`(1,250.00)` -> `1,250.00`) -> fails loudly (`FINANCIAL_AMOUNT_MISMATCH`).
- **C3:** Unrelated figure shifted vertically by `12pt` -> fails loudly (`FINANCIAL_POSITION_MISMATCH`).
- **C4:** `9,999.00` substituted as wrong text without changing `8,175.00` -> fails loudly (`READER_MISSING_TEXT`).
- **C5:** Untouched page 2 cleared in a 2-page PDF -> fails loudly (`UNTOUCHED_PAGE_MUTATED`).

---

## 6. Exact Verification Commands Executed (Repo-Relative)

```bash
# Engine + validation unit, mutation & C1-C5 regression suite (57 tests)
engine/.venv/bin/python -m pytest -q engine/tests/test_native_editor_*.py tools/validation/test_validation_lab.py

# Portable corpus export & strict validation
engine/.venv/bin/python tools/validation/manifest_portability.py \
  --export-from <source-artifacts-root> --to <portable-artifacts-root> --clean
engine/.venv/bin/python tools/validation/manifest_portability.py \
  --validate <portable-artifacts-root> --strict-portable

# Full 3,700-doc v3 validation lab with all 4 readers required
engine/.venv/bin/python tools/validation/run_validation_lab.py \
  --artifacts-root <portable-artifacts-root> --results-dir <results-v3-dir> \
  --strict-portable --require-readers pdfium,pypdf,poppler,quartz

# Performance benchmarks
engine/.venv/bin/python tools/validation/benchmark_perf.py --out <results-v3-dir>/benchmarks_perf.json

# Desktop build, IPC/UI/MCP/Parity + Hidden Chromium Electron workflow tests
npm --prefix app run typecheck && npm --prefix app run build
WPT_DEV_SHOW_WINDOW=0 npm --prefix app run verify:native-editor
node app/scripts/verify-native-editor-parity.mjs
WPT_DEV_SHOW_WINDOW=0 node app/scripts/verify-native-editor-desktop-workflow.cjs

# Rubric check (unaltered 66/100)
python3 tools/desktop_progress.py
```

All defects and dispositions are tracked in [DEFECT-REGISTER.md](DEFECT-REGISTER.md) and [REPAIR-DISPOSITION.md](REPAIR-DISPOSITION.md).
