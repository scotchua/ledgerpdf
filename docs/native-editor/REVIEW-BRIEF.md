# Review Brief for Codex & Claude — Advanced Native PDF Editing Platform

## 1. Assignment Scope & Status Distinction

- **Assigned Branch:** `gemini/native-editor-repairs` (continuing `gemini/advanced-native-pdf-editor`, rooted at `b8f3f04b06b1edc5e61f8295428607a14f4cb183`; original `main` base `e5a530ef19abf3fce231345e496b9525f4e52932`)
- **Assigned Criteria (12 of remaining 34 pts):** `EDIT-05` (4), `EDIT-06` (2), `EDIT-07` (2), `EDIT-08` (2), `EDIT-09` (2).
- **Status Integrity:**
  - **Implemented & Locally Verified:** Engine (`content_parser`, `fonts`, `layout`, `paragraph_editor`, `textbox_editor`, `object_editor`, `tagged_editor`, `session_manager`, `api`), CLI, Electron Desktop UI/IPC, 10 Public MCP Tools, Accounting/Reliability Regression Suites, Benchmarks, Deterministic Phase 11 Validation Laboratory **v3** (3,700 unique PDFs / 36,261 real ops), and full review-finding disposition ([REPAIR-DISPOSITION.md](REPAIR-DISPOSITION.md)).
  - **Independently Reviewed / Merged / Released:** **Not yet.** [docs/DESKTOP-PROGRESS.md](../DESKTOP-PROGRESS.md) intentionally remains untouched at **66/100** pending independent verification by Codex/Claude and PR merge to `main`.

## 2. Repair Commit Inventory on `gemini/native-editor-repairs` (`b8f3f04..HEAD`)

- `3110b9c` — `editor(ui): fix Shift-click paragraph target, preview snapshot race, busy split, and modal gating`
- `0878758` — `editor(ipc,mcp,api): bind image bytes into preview digest, enforce output safety, and acknowledge evidence impact`
- `210eaad` — `editor(tagged,objects,textbox): fix tagged delete/update/routing, shared MCIDs, /ActualText, and stream/resource safety`
- `7b0c12a` — `editor(engine): fix font licensing/encoding, AFM widths, content parser, layout, and paragraph state safety`
- `f7f9929` — `editor(validation,tests): fix P0-4 financial verifier, add C1-C5 controls, lab hardening, and regression matrix`
- `0d40e4e` — `editor(engine,ui,tests): enforce deterministic PDF IDs across preview/apply and sync multi-select ref`
- `f3dbb0d` — `editor(ui,tests): omit redundant paragraph alignment on tagged edits and pass sourceId to IPC chooseImage`
- `e373c45` — `editor(layout,lab): group symmetrically nested centered lines and check TAGGED_UNMARKED_INSERT_FORBIDDEN`
- *(HEAD)* — `docs(native-editor): update architecture, validation v3, benchmarks, and full repair disposition`

## 3. Key Evidence Summary for Reviewers

1. **Engine & Validation Tests (`pytest` — 57/57 passing):** `engine/tests/test_native_editor_*.py` (**44** tests across 8 files: accounting, content, fonts, objects, paragraph, reliability, tagged, textbox) + `tools/validation/test_validation_lab.py` (**13** tests covering portability, all 6 outcome-corruption mutations, and all 5 poisoned calibration controls **C1–C5**).
2. **Electron App & MCP Verification (all run cleanly against `app/out/` after code changes):**
   - `app/scripts/verify-native-editor-ipc.mjs`: End-to-end Electron main <-> Python CLI IPC round-trip (copy-never-overwrite, `bigint` inode/SHA pinning, pinned image-asset bytes, preview cancel/supersede).
   - `app/scripts/verify-native-editor-ui.mjs`: Fast headless React SSR markup, ARIA role, undo-stack (`NativeEditorUndoStack`), and coordinate conversion check.
   - `app/scripts/verify-native-editor-electron.cjs` & `app/scripts/verify-native-editor-desktop-workflow.cjs`: **Genuine hidden Electron application acceptance tests** launching real Chromium (`WPT_DEV_SHOW_WINDOW='0'`, `prohibited` activation policy), driving `PDF tools -> Edit PDF (Native Workspace)… -> Choose PDF -> Shift-click multi-select / Inline Paragraph Reflow / Textbox / Cancel Preview / Undo-Redo / Preview Changes / Save Copy -> Continue Editing`, and verifying source byte-parity + edited PDF extraction in both **PDFium (`pypdfium2`) and Poppler (`pdftotext`)**.
   - `app/scripts/verify-native-editor-mcp.mjs` & `app/scripts/verify-native-editor-parity.mjs`: Cross-process verification of all 10 `pdf_*` MCP tools and Desktop IPC / CLI / MCP 6-scenario parity (enforcing approved roots, overwrite refusal, caller-asserted `userApproved=true` + canonical `approvalBinding` with ops digest + image-byte digest, stale-SHA TOCTOU rejection, and zero recursive image/traceback leaks).
3. **Phase 11 Validation Laboratory v3 ([VALIDATION-RESULTS-V2.md](VALIDATION-RESULTS-V2.md)):**
   - **3,700 unique synthetic PDFs** (3,500 main + 200 frozen held-out across 4 independent generators: ReportLab, `pikepdf`, `pypdf`+Pillow, Apple Quartz).
   - **36,261 real ops executed** with strict `--strict-portable` and `--require-readers pdfium,pypdf,poppler,quartz`: **10,726** `edit_passed`, **4,258** `inspection_passed`, **8,129** `assertion_passed`, **5,052** `round_trip_passed`, **8,096** `expected_refusal_passed`, **0** `failed`, **0** `unexpected_refusal`, **0** `crossReaderDisagreementCount`.

## 4. Reproduction Instructions (macOS, Windows, Linux)

From the cloned repository root (or cloned portable Git bundle `ledgerpdf-gemini-native-editor-repairs.bundle`):

### macOS
```bash
python3 tools/desktop_progress.py
cd app && npm ci && npm run typecheck && npm run build && npm run build:mcp
cd ../engine && python3 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock
.venv/bin/python -m pytest -q tests/test_native_editor_*.py ../tools/validation/test_validation_lab.py
cd ../app
WPT_DEV_SHOW_WINDOW=0 npm run verify:native-editor
node scripts/verify-native-editor-parity.mjs
WPT_DEV_SHOW_WINDOW=0 node scripts/verify-native-editor-desktop-workflow.cjs
cd .. && engine/.venv/bin/python tools/validation/generate_corpus.py --artifacts-root <artifacts-root> --clean
engine/.venv/bin/python tools/validation/manifest_portability.py --export-from <artifacts-root> --to <portable-root> --clean
engine/.venv/bin/python tools/validation/run_validation_lab.py --artifacts-root <portable-root> --results-dir <results-v3-dir> --strict-portable --require-readers pdfium,pypdf,poppler,quartz
```

### Linux (`x64` headless)
Run the same commands above, wrapping Electron tests in `xvfb-run -a` and dropping `quartz` from `--require-readers`:
```bash
cd app && xvfb-run -a npm run verify:native-editor
cd .. && engine/.venv/bin/python tools/validation/run_validation_lab.py --artifacts-root <portable-root> --results-dir <results-v3-dir> --strict-portable --require-readers pdfium,pypdf,poppler
```

### Windows (`x64` PowerShell)
```powershell
python tools\desktop_progress.py
cd app; npm ci; npm run typecheck; npm run build; npm run build:mcp
cd ..\engine; python -m venv .venv; .venv\Scripts\pip install --require-hashes -r requirements.lock
.venv\Scripts\python -m pytest -q tests\test_native_editor_*.py ..\tools\validation\test_validation_lab.py
cd ..\app
$env:WPT_DEV_SHOW_WINDOW="0"; npm run verify:native-editor
node scripts\verify-native-editor-parity.mjs
node scripts\verify-native-editor-desktop-workflow.cjs
cd ..; engine\.venv\Scripts\python tools\validation\generate_corpus.py --artifacts-root <artifacts-root> --clean
engine\.venv\Scripts\python tools\validation\manifest_portability.py --export-from <artifacts-root> --to <portable-root> --clean
engine\.venv\Scripts\python tools\validation\run_validation_lab.py --artifacts-root <portable-root> --results-dir <results-v3-dir> --strict-portable --require-readers pdfium,pypdf,poppler
```

## 5. Proposed `docs/DESKTOP-PROGRESS.md` Update (Do NOT Apply Until Independent Review & Merge)

- **Important `EDIT-07` Scoping Note (`NE-15-4`):** As written, `EDIT-07` states *"Edit any character in an embedded subset font by extending the subset, verified by extraction and render comparison on a fixed corpus."* LedgerPDF implements verified subset extension for **TrueType (`glyf`/`loca`) subsets where a matching permissive local reference font resource is available** (such as bundled `Liberation Sans`, with `OS/2 fsType` enforcing `0x0002`/`0x0100`/`0x0200`/`0x0004` refusals); CFF/Type1C subsets, unmatched subsets (e.g. Apple Quartz `AAAAAB+Helvetica`), and missing-glyph third-party fonts require explicit user-approved substitution or explicit refusal. Accordingly, unless reviewers narrow the criterion text, **`EDIT-07` should be scored conservatively (partial / scoped pending reviewer sign-off)** rather than claiming unrestricted arbitrary-font recovery.
- `EDIT-05` (4 pts), `EDIT-06` (2 pts), `EDIT-08` (2 pts), and `EDIT-09` (2 pts) (**10 pts**; or **12 pts** if reviewers accept the scoped `EDIT-07` TrueType reference-corpus definition) cite v3 evidence (`VALIDATION-RESULTS-V2.md`, `REPAIR-DISPOSITION.md`, `engine/tests/test_native_editor_*.py`, `app/scripts/verify-native-editor-*.{mjs,cjs}`).
