# Validation Laboratory v2 Results & Honest Delta Analysis

Follow-up verification executed on branch `gemini/advanced-native-pdf-editor` starting from `d75ebb83233ce2bf8fbeee4e4cc659582635809a`, addressing portability, strict operation taxonomy, full independent multi-reader extraction/pixel/position checks, mutation-catching proofs, and full background Electron + Desktop/CLI/MCP parity workflows.

Original v1 validation results (`results/summary.json`, `results/benchmarks.json`, and [VALIDATION-RESULTS.md](file:///tmp/ledgerpdf-gemini-advanced-editor/docs/native-editor/VALIDATION-RESULTS.md)) are **preserved untouched**.

---

## 1. Machine & Environment Requirements

- **OS:** macOS 27.3 (Build `26C60`), `arm64` (`Darwin Kernel Version 27.3.0`)
- **Workers:** 14 parallel worker processes (`ProcessPoolExecutor`)
- **Python Environment:** `Python 3.14.6` (`engine/.venv`), `pikepdf 10.11.0`, `pypdf 7.3.1`, `pypdfium2` (`PDFium`), `ReportLab`, `Pillow`, `PyObjC Quartz` (Apple CoreGraphics)
- **External CLI Readers:** Poppler `pdftotext` & `pdftoppm` (`26.08.0`)
- **Desktop Stack (Development Build):** `Node.js v24.16.0`, `Electron v43.8.7` (`app/out/` compiled bundle)

> [!IMPORTANT]
> Desktop UI workflows were verified against the **compiled development Electron application (`app/out/`)** in hidden background mode (`WPT_DEV_SHOW_WINDOW='0'`). While a pre-branch `/Applications/LedgerPDF.app` binary exists on this host (dated Dec 15), no packaged DMG/MSI/AppImage installer was built or claimed from this development branch (`app/scripts/build-engine.mjs` remained untouched per team ownership boundaries). Cross-OS host-only packaging and Windows/Linux native Electron UI runs remain host-specific until executed on Windows/Linux runners.

---

## 2. Portable Corpus Replay Proof (AC1)

All **3,500 main** and **200 frozen held-out** PDFs (zero alterations to original bytes; every SHA-256 preserved) were exported read-only into a path containing spaces and multi-script Unicode:
- **Source corpus:** `/tmp/ledgerpdf-gemini-validation-artifacts` (untouched)
- **Portable replay root:** `/tmp/ledgerpdf portable replay — café 日本語`
- **Strict rules enforced by [manifest_portability.py](file:///tmp/ledgerpdf-gemini-advanced-editor/tools/validation/manifest_portability.py):**
  - Rejects legacy `/tmp/...` absolute paths in `--strict-portable` mode (`PATH_OUTSIDE_ROOT`)
  - Rejects missing files (`MISSING_FILE`), altered bytes (`SHA256_MISMATCH`), duplicate `docId` (`DUPLICATE_DOC_ID`), duplicate file `sha256` (`DUPLICATE_SHA256`), `..` traversal or symlink escapes (`PATH_OUTSIDE_ROOT`), wrong split directories (`SPLIT_MEMBERSHIP_MISMATCH`), and unlisted PDFs (`EXTRA_CORPUS_FILES`)
  - Verified by 10 dedicated negative/portability pytest cases in [test_validation_lab.py](file:///tmp/ledgerpdf-gemini-advanced-editor/tools/validation/test_validation_lab.py)

---

## 3. Honest Delta: Validation Lab v1 vs v2 (AC2 & AC5)

In v1 (`results/summary.json`), `run_op()` grouped read-only inspections, post-edit reader/pixel assertions, and round-trip undo/redo checks into `edit_passed` (`27,053`) without separating non-mutating checks or validating exact refusal codes and byte immutability on refusal.

In v2 (`results_v2/summary.json`, reconciled 100% against `results_v2/per_operation_outcomes.jsonl.gz`):

| Metric / Outcome Bucket | v1 (`results/summary.json`, Legacy) | v2 (`results_v2/summary.json`, Strict Taxonomy) | Main (v2) | Held-Out (v2) | Notes |
|---|---:|---:|---:|---:|---|
| Generated unique PDFs | 3,700 | **3,700** | 3,500 | 200 | Frozen corpus unchanged |
| Total operations attempted | 34,349 | **34,961** | 33,068 | 1,893 | Every row logged in `per_operation_outcomes.jsonl.gz` |
| **`edit_passed`** (actual PDF mutations) | *27,053 (conflated)* | **10,726** | 10,157 | 569 | Verified output SHA differs from source |
| **`inspection_passed`** | *(bundled in edit_passed)* | **4,258** | 4,031 | 227 | Read-only page/font/tree inspections |
| **`assertion_passed`** | *(bundled in edit_passed)* | **7,599** | 7,188 | 411 | Independent reader text/pixel/schedule checks |
| **`round_trip_passed`** | *(bundled in edit_passed)* | **4,502** | 4,262 | 240 | Undo/redo & save/reopen/re-edit parity |
| **`expected_refusal_passed`** | 7,296 | **7,876** | 7,430 | 446 | Exact `NativeEditRefusal.code` + unchanged source/no stray output |
| **`unexpected_refusal`** | 0 | **0** | 0 | 0 | Zero unexpected engine refusals |
| **`failed`** | 0 | **0** | 0 | 0 | Zero assertion, reader, or mutation failures |
| **`skipped`** | 0 | **0** | 0 | 0 | Zero skipped corpus ops |
| Cross-reader disagreements | *Not tracked* | **0** | 0 | 0 | All active readers agreed across 100% of checked docs |
| Reconciliation verified | — | **true** | true | true | `sum(statuses) == sum(kinds) == 34,961` |
| Elapsed time (14 workers) | 81.61 s | **128.46 s** | — | — | Higher due to 100% `pypdf` + Quartz + pixel preservation |

---

## 4. Category Breakdown (Validation Lab v2)

### 4.1 Main Corpus (`main`, 3,500 docs, 33,068 ops)

| Category | Docs | Ops | `edit_passed` | `inspection_passed` | `assertion_passed` | `round_trip_passed` | `expected_refusal_passed` | Failed / Unexpected |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `native_text` | 1,000 | 11,250 | 4,000 | 1,000 | 2,000 | 2,000 | 2,250 | 0 / 0 |
| `subset_fonts` | 500 | 4,500 | 1,000 | 1,000 | 1,000 | 500 | 1,000 | 0 / 0 |
| `multi_column` | 500 | 4,500 | 1,500 | 500 | 500 | 500 | 1,500 | 0 / 0 |
| `accounting` | 500 | 4,025 | 500 | 500 | 2,000 | 500 | 525 | 0 / 0 |
| `rotated_cropped` | 250 | 2,062 | 750 | 250 | 250 | 250 | 562 | 0 / 0 |
| `tagged` | 250 | 2,469 | 657 | 281 | 938 | 0 | 593 | 0 / 0 |
| `shared_objects` | 250 | 2,250 | 1,250 | 250 | 250 | 0 | 500 | 0 / 0 |
| `mixed_content` | 250 | 2,012 | 500 | 250 | 250 | 512 | 500 | 0 / 0 |
| **Total Main** | **3,500** | **33,068** | **10,157** | **4,031** | **7,188** | **4,262** | **7,430** | **0 / 0** |

### 4.2 Frozen Held-Out Corpus (`heldout`, 200 docs, 1,893 ops)

| Category | Docs | Ops | `edit_passed` | `inspection_passed` | `assertion_passed` | `round_trip_passed` | `expected_refusal_passed` | Failed / Unexpected |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `native_text` | 40 | 450 | 160 | 40 | 80 | 80 | 90 | 0 / 0 |
| `subset_fonts` | 25 | 225 | 50 | 50 | 50 | 25 | 50 | 0 / 0 |
| `multi_column` | 25 | 225 | 75 | 25 | 25 | 25 | 75 | 0 / 0 |
| `accounting` | 30 | 270 | 30 | 30 | 120 | 30 | 60 | 0 / 0 |
| `rotated_cropped` | 20 | 165 | 60 | 20 | 20 | 20 | 45 | 0 / 0 |
| `tagged` | 20 | 198 | 54 | 22 | 76 | 0 | 46 | 0 / 0 |
| `shared_objects` | 20 | 180 | 100 | 20 | 20 | 0 | 40 | 0 / 0 |
| `mixed_content` | 20 | 180 | 40 | 20 | 20 | 60 | 40 | 0 / 0 |
| **Total Held-Out** | **200** | **1,893** | **569** | **227** | **411** | **240** | **446** | **0 / 0** |

---

## 5. Independent Multi-Reader Text, Geometry, Financial & Mutation Verification (AC3)

### 5.1 Reader Check Counts Executed

| Reader / Validator | Executed Checks | Coverage Scope |
|---|---:|---|
| PDFium (`pypdfium2`) | **5,739** | 100% of verified edited PDFs + word/schedule boxes + rasterization |
| `pypdf` | **5,739** | 100% text extraction (`y_txt` actually compared!) + `MediaBox`/`CropBox`/inherited `/Rotate` |
| Apple Quartz (`CGPDFDocument` / `PDFKit`) | **5,739** | 100% text extraction & CoreGraphics rasterization across all verified artifacts |
| Poppler `pdftotext` | **1,265** | 100% of held-out corpus + 20% stratified main corpus |
| Poppler `pdftoppm` | **1,257** | Independent PNG rasterization & masked surrounding-pixel preservation |

### 5.2 Documented Text Normalization Rules ([reader_verification.py](file:///tmp/ledgerpdf-gemini-advanced-editor/tools/validation/reader_verification.py))

1. **Base normalization:** Apply Unicode `NFC`, expand standard ligatures (`ﬀ`→`ff`, `ﬁ`→`fi`, `ﬂ`→`fl`, `ﬃ`→`ffi`, `ﬄ`→`ffl`), map `\u00a0`, `\u2009`, `\u202f` to ASCII space `' '`, strip zero-width chars (`\u200b`, `\ufeff`).
2. **Prose rule:** Collapse whitespace runs (`" ".join(s.split())`). Applied symmetrically across PDFium, `pypdf`, Poppler, and Quartz; any boolean hit difference across readers records `READER_DISAGREEMENT` and fails verification.
3. **Financial rule:** Apply prose rule plus strip whitespace directly inside accounting parentheses (`( 1,250.00 )` → `(1,250.00)`) while preserving sign, commas, currency symbols, and decimals. Additionally, `verify_financial_schedule_positions()` checks per-reader word counts, duplicate `$8,175.00` occurrences (`>= 2`), row Y-bands, and column X-coordinates (`<= 2.5pt` drift).

### 5.3 Mutation-Catching Proof (`test_validation_lab.py`)

`test_mutation_suite_catches_all_corrupted_edit_outcomes` proves the evaluator fails loudly on all six corruption classes:
1. **Deliberately wrong replacement text** → rejected with `READER_MISSING_TEXT`.
2. **Swapped / shifted financial amounts** (`8,175.00` → `9,999.00` or shifted row position) → rejected with `FINANCIAL_AMOUNT_MISMATCH` / `FINANCIAL_POSITION_MISMATCH`.
3. **Wrong refusal code or stray output file on refusal** → rejected with `WRONG_REFUSAL_CODE` / `STATE_MUTATED_ON_REFUSAL`.
4. **Unchanged output bytes (`src == out`)** → rejected with `OUTPUT_UNCHANGED`.
5. **Unintended edits outside requested region** (stray vector black box or dropped footer text) → rejected with `OUTSIDE_REGION_PIXEL_CHANGE` / `READER_MISSING_TEXT`.
6. **Cross-reader disagreement** (`/ActualText` / encoding mismatch between readers) → rejected with `READER_DISAGREEMENT` / `READER_MISSING_TEXT`.

---

## 6. Exact Verification Commands Executed

```bash
# Engine regression + Validation Lab unit & mutation tests
cd /tmp/ledgerpdf-gemini-advanced-editor/engine
.venv/bin/python -m pytest tests/test_native_editor_*.py -v
.venv/bin/python -m pytest ../tools/validation/test_validation_lab.py -v

# Portable corpus export & strict validation (spaces + Unicode)
/tmp/ledgerpdf-gemini-advanced-editor/engine/.venv/bin/python \
  /tmp/ledgerpdf-gemini-advanced-editor/tools/validation/manifest_portability.py \
  --export-from /tmp/ledgerpdf-gemini-validation-artifacts \
  --to "/tmp/ledgerpdf portable replay — café 日本語" --clean
/tmp/ledgerpdf-gemini-advanced-editor/engine/.venv/bin/python \
  /tmp/ledgerpdf-gemini-advanced-editor/tools/validation/manifest_portability.py \
  --validate "/tmp/ledgerpdf portable replay — café 日本語" --strict-portable

# Full 3,700-doc v2 validation lab from spaces+Unicode root
/tmp/ledgerpdf-gemini-advanced-editor/engine/.venv/bin/python \
  /tmp/ledgerpdf-gemini-advanced-editor/tools/validation/run_validation_lab.py \
  --artifacts-root "/tmp/ledgerpdf portable replay — café 日本語" \
  --results-dir /tmp/ledgerpdf-gemini-validation-artifacts/results_v2 \
  --strict-portable

# Desktop build, IPC/UI/MCP/Parity + Hidden Chromium Electron workflow tests
cd /tmp/ledgerpdf-gemini-advanced-editor/app
npm run typecheck && npm run build
node scripts/verify-native-editor-parity.mjs
node scripts/verify-native-editor-ipc.mjs
node scripts/verify-native-editor-ui.mjs
node scripts/verify-native-editor-mcp.mjs
node scripts/verify-native-editor-desktop-workflow.cjs
node scripts/verify-native-editor-electron.cjs

# Rubric check (unaltered 66/100)
cd /tmp/ledgerpdf-gemini-advanced-editor && python3 tools/desktop_progress.py
```

All defects uncovered and fixed during follow-up are tracked as `DEF-09` through `DEF-12` in [DEFECT-REGISTER.md](file:///tmp/ledgerpdf-gemini-advanced-editor/docs/native-editor/DEFECT-REGISTER.md).
