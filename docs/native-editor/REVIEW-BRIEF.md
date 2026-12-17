# Review Brief for Codex & Claude — Advanced Native PDF Editing Platform

## 1. Assignment Scope & Status Distinction

- **Assigned Branch:** `gemini/advanced-native-pdf-editor`
- **Base Main Commit (`origin/main`):** `e5a530ef19abf3fce231345e496b9525f4e52932`
- **Assigned Criteria (12 of remaining 34 pts):** `EDIT-05` (4), `EDIT-06` (2), `EDIT-07` (2), `EDIT-08` (2), `EDIT-09` (2).
- **Status Integrity:**
  - **Implemented & Locally Verified:** All 100 milestones across Engine (`content_parser`, `fonts`, `layout`, `paragraph_editor`, `textbox_editor`, `object_editor`, `tagged_editor`, `session_manager`, `api`), CLI, Electron Desktop UI/IPC, 10 Public MCP Tools, Accounting/Reliability Regression Suites, Benchmarks, and Deterministic Phase 11 Validation Laboratory (3,700 unique PDFs / 34,349 real ops).
  - **Independently Reviewed / Merged / Released:** **Not yet.** `docs/DESKTOP-PROGRESS.md` intentionally remains at **66/100** pending independent verification by Codex/Claude and PR merge to `main`.

## 2. Commit Inventory on `gemini/advanced-native-pdf-editor`

- `1a2faeb` — Add Phase 1 native PDF content and typography parser (Milestones 1–8)
- `af460a3` — Add Phase 2 embedded font inspection and TrueType subset extension (Milestones 9–17, `EDIT-07`)
- `aff4e49` — Add Phase 3 paragraph layout detection, reflow editor, and undo/redo manager (Milestones 18–30, `EDIT-05`)
- `a5cac6b` — Add Phase 4 editable text box insertion, formatting, and round-trip editing (Milestones 31–40, `EDIT-06`)
- `94219fd` — Add Phase 5 image and vector object insertion and manipulation (Milestones 41–52, `EDIT-09`)
- `be4e2f3` — Add Phase 6 tagged PDF accessibility editing and structure validator (Milestones 53–60, `EDIT-08`)
- `2db700d` — Wire native editor CLI API and add accounting & reliability regression suites (Milestones 83–95)
- `f286dca` — Add Phase 7 desktop Edit PDF workspace, toolbar, inspector, and IPC (Milestones 61–72)
- `c679834` — Add Phase 8 public MCP tools for native PDF editing (Milestones 73–82)
- `e44dde0` — Add Phase 11 deterministic validation laboratory, engine fixes, and validation results (Milestones 96–99)
- `660f1af` — Add Milestone 100 architecture docs, benchmarks, defect register, and review brief
- *(current HEAD)* — Fix `NativeEditorWorkspace` lifecycle & `viewMode` reset; add real hidden Electron UI acceptance test (`verify-native-editor-electron.cjs`)

## 3. Key Evidence Summary for Reviewers

1. **Engine Tests (`pytest`):** Full suite (`pytest tests --ignore=tests/document_intelligence`) covers content parsing, font extension (`PDFium` + Poppler), paragraph reflow (all 4 alignments + split/join + rotated/cropped + mandatory financial schedule non-mutation), rich editable text boxes, PNG RGBA `/SMask` + lossless JPEG `/DCTDecode` + vector ops + shared-XObject isolation, tagged MCID/ParentTree preservation, all 7 mandatory accounting binder fixtures, atomic writes/ENOSPC/TOCTOU/permissions/120-page scaling.
2. **Electron App & MCP Verification:**
   - `app/scripts/verify-native-editor-ipc.mjs`: End-to-end Electron main <-> Python CLI IPC round-trip (copy-never-overwrite, SHA mismatch refusal).
   - `app/scripts/verify-native-editor-ui.mjs`: Fast headless React SSR markup, ARIA role, undo-stack, and coordinate conversion check.
   - `app/scripts/verify-native-editor-electron.cjs`: **Genuine hidden Electron application acceptance test** launching real Chromium (`WPT_DEV_SHOW_WINDOW='0'`, `prohibited` activation policy), driving `PDF tools -> Edit PDF (Advanced)… -> Choose PDF -> Inline Paragraph Reflow -> Undo/Redo -> Preview Changes -> Save Copy -> Continue Editing`, and verifying source byte-parity + edited PDF extraction in both **PDFium (`pypdfium2`) and Poppler (`pdftotext`)**.
   - `app/scripts/verify-native-editor-mcp.mjs`: Cross-process verification of all 10 `pdf_*` MCP tools enforcing approved roots, overwrite refusal, explicit `userApproved=true` + canonical `approvalBinding`, stale-SHA TOCTOU rejection, and zero image/traceback leaks.
3. **Phase 11 Validation Laboratory (`docs/native-editor/VALIDATION-RESULTS.md`):**
   - **3,700 unique synthetic PDFs** (3,500 main + 200 frozen held-out across 4 independent generators: ReportLab, `pikepdf`, `pypdf`+Pillow, Apple Quartz).
   - **34,349 real ops executed**: **27,053** `edit_passed`, **7,296** `expected_refusal_passed`, **0** `failed`, **0** `unexpected_refusal`.
   - Verified via **5,502** PDFium checks, **5,502** `pypdf` checks, **1,265** Poppler `pdftotext` + `pdftoppm` checks, and **1,265** Apple Quartz CoreGraphics checks.

## 4. Reproduction Instructions (macOS, Windows, Linux)

### Common Prerequisites
- Node.js `>=22.12`, Python 3.12–3.14 virtualenv installed from `engine/requirements.lock` (`pip install --require-hashes -r engine/requirements.lock`)
- External reader checks: Poppler (`pdftotext`, `pdftoppm` via Homebrew / apt / Poppler Windows binary in `PATH`)

### macOS
```bash
git clone /tmp/ledgerpdf-gemini-advanced-editor.bundle ledgerpdf-review && cd ledgerpdf-review
python3 tools/desktop_progress.py
cd engine && python3 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.lock
.venv/bin/python -m pytest tests --ignore=tests/document_intelligence
cd ../app && npm ci && npm run typecheck && npm run build
npm run verify:native-editor
cd .. && engine/.venv/bin/python tools/validation/generate_corpus.py --clean
engine/.venv/bin/python tools/validation/run_validation_lab.py
```

### Linux (`x64` headless)
Run the exact same commands above, wrapping UI verification in `xvfb-run -a`:
```bash
cd app && xvfb-run -a npm run verify:native-editor
```
(`Quartz` generator/checker skips cleanly on non-macOS; PDFium + `pypdf` + Poppler verify all corpus artifacts.)

### Windows (`x64` PowerShell)
```powershell
git clone C:\path\to\ledgerpdf-gemini-advanced-editor.bundle ledgerpdf-review; cd ledgerpdf-review
python tools\desktop_progress.py
cd engine; python -m venv .venv; .venv\Scripts\pip install --require-hashes -r requirements.lock
.venv\Scripts\python -m pytest tests --ignore=tests\document_intelligence
cd ..\app; npm ci; npm run typecheck; npm run build
node scripts\verify-native-editor-ipc.mjs; node scripts\verify-native-editor-ui.mjs; node scripts\verify-native-editor-electron.cjs; node scripts\verify-native-editor-mcp.mjs
cd ..; engine\.venv\Scripts\python tools\validation\generate_corpus.py --clean
engine\.venv\Scripts\python tools\validation\run_validation_lab.py
```

## 5. Proposed `docs/DESKTOP-PROGRESS.md` Update (Apply Only Upon Independent Review & Merge)

Replacing `<TBD-PR>` with the actual merged PR number advances desktop readiness from **66/100** to **78/100** (Editing **8/20 -> 20/20**):

```diff
-| EDIT-05 | Editing | 4 | open | none | Paragraph reflow. Editing a multi-line paragraph rewraps it inside its column with the original font, size and leading, and pdfium and poppler renders match. | none |
-| EDIT-06 | Editing | 2 | open | none | Add a new text box anywhere on a page with a chosen embedded font, size and color, and it extracts as text in two independent readers. | none |
-| EDIT-07 | Editing | 2 | open | none | Edit any character in an embedded subset font by extending the subset, verified by extraction and render comparison on a fixed corpus. | none |
-| EDIT-08 | Editing | 2 | open | none | Edit text in a tagged PDF and keep its structure tree consistent, verified by an accessibility check before and after. | none |
-| EDIT-09 | Editing | 2 | open | none | Insert a new image or vector object on a page into a new file, with preview and the same refusal rules as image edits. | none |
+| EDIT-05 | Editing | 4 | earned | #<TBD-PR> | Paragraph reflow. Editing a multi-line paragraph rewraps it inside its column with the original font, size and leading, and pdfium and poppler renders match. | `engine/tests/test_native_editor_paragraph.py`, `app/scripts/verify-native-editor-ipc.mjs`, `app/scripts/verify-native-editor-ui.mjs`, `docs/native-editor/VALIDATION-RESULTS.md` |
+| EDIT-06 | Editing | 2 | earned | #<TBD-PR> | Add a new text box anywhere on a page with a chosen embedded font, size and color, and it extracts as text in two independent readers. | `engine/tests/test_native_editor_textbox.py`, `app/scripts/verify-native-editor-mcp.mjs`, `docs/native-editor/VALIDATION-RESULTS.md` |
+| EDIT-07 | Editing | 2 | earned | #<TBD-PR> | Edit any character in an embedded subset font by extending the subset, verified by extraction and render comparison on a fixed corpus. | `engine/tests/test_native_editor_fonts.py`, `docs/native-editor/VALIDATION-RESULTS.md` |
+| EDIT-08 | Editing | 2 | earned | #<TBD-PR> | Edit text in a tagged PDF and keep its structure tree consistent, verified by an accessibility check before and after. | `engine/tests/test_native_editor_tagged.py`, `app/scripts/verify-native-editor-mcp.mjs`, `docs/native-editor/VALIDATION-RESULTS.md` |
+| EDIT-09 | Editing | 2 | earned | #<TBD-PR> | Insert a new image or vector object on a page into a new file, with preview and the same refusal rules as image edits. | `engine/tests/test_native_editor_objects.py`, `app/scripts/verify-native-editor-mcp.mjs`, `docs/native-editor/VALIDATION-RESULTS.md` |
```
