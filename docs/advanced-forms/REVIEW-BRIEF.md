# Independent Review Brief — LedgerPDF Advanced Fillable Forms (`FORM-04` & `FORM-05`)

## Delivery Identity

- **Base `main` commit:** `e5a530ef19abf3fce231345e496b9525f4e52932`
- **Branch:** `gemini/advanced-acroforms`
- **Worktree:** `/tmp/ledgerpdf-gemini-advanced-acroforms`
- **Code & verification commit before docs:** `21736bf` (see commit table below; `HEAD` advances by the final docs commit)
- **Progress tracker:** `docs/DESKTOP-PROGRESS.md` intentionally left untouched (`66/100` under rubric v1).
- **Dependencies & packaging:** Zero added packages; `app/scripts/build-engine.mjs`, `package-lock.json`, and `engine/requirements.lock` untouched.

## Commit History (from `e5a530ef`)

| Commit | Scope | Description |
|---|---|---|
| `18e2852` | Docs / Baseline | Contracts, reproduced baseline gaps, and defect register (`BASELINE-AND-CONTRACTS.md`, `DEFECTS.md`). |
| `145c0d8` | Engine (`FORM-05`) | Deterministic `Decimal` calculation DAG, rounding modes, currency/date formatting, override/reset, and allowlisted `/AA` validator (`form_calc.py`, `test_form_calc.py`). |
| `3f357da` | Engine (`FORM-04`) | Advanced AcroForm authoring & copy: `dropdown`, `radio` multi-page, `date`, blank `signature`, `/TU`, `/Ff`, `/DV`, `/Annots` + `/Tabs`, `0/90/180/270` rotations, non-zero `CropBox`, `/UserUnit` (`form_author.py`, `form_copy.py`, tests). |
| `d43f180` | App UI / IPC / MCP | Shared schemas, main IPC handlers, MCP adapters, Create & Fill workspaces (`FormAuthorWorkspace.tsx`, `FormCopyWorkspace.tsx`, `styles.css`). |
| `1588e65` | App Schemas | Tightened option-count and union `scale` schema refinements (`app/src/{shared,mcp}/form-author.ts`). |
| `ee209f2` | **Shared Wiring (Isolated)** | Strictly isolated shared-file wiring for `engine/workpaper_engine/cli.py`, `app/src/preload/index.ts`, and `app/src/mcp/server.ts`. |
| `194e1aa` | Engine Fix | Exposed field `name` in `_has_advanced_meta()` when `/TU` description differs (`engine/workpaper_engine/form_copy.py`). |
| `78c822a` | App Fix | Added `engineFieldsMatch()` in `app/src/main/form-author.ts` and `valuesMatchFormRequest()` in `form-copy.ts` for normalized calculation/date echoes. |
| `21736bf` | Verification | Frozen synthetic corpus generator, multi-reader oracle, oracle mutation suite, MCP E2E (`verify-advanced-forms-mcp.mjs`), and hidden Electron E2E (`verify-advanced-forms-desktop.py`). |

## Verification Results (All Run After Final Code Edits)

### 1. Automated Unit, Regression & Build Checks
- **Pytest (`test_form_*.py` + `test_oracle_mutations.py`):** `175 passed, 1 warning in 4.37s` (no skipped or weakened tests).
- **App Typecheck & Build:** `npm run typecheck && npm run build` -> exit `0`.
- **Progress Check (`tools/desktop_progress.py`):** `66/100 planning points, rubric v1` (unchanged).

### 2. Corpus Validation & Oracle Mutation Suite (`tools/forms_validation/run_validation.py`)
Elapsed total runtime: **`3.83s`** (corpus output artifacts stored outside Git in `/tmp/ledgerpdf-gemini-advanced-acroforms-artifacts`).
Counts are reported separately so refusals and inspections never inflate actual edit pass counts:
- **Actual edits (`actual_edit`):** **19 / 19 PASS**
  - Cross-reader matrix on all 19 edited PDFs: `pypdf`: **19 PASS**, `pypdfium2`: **19 PASS**, `Poppler`: **19 PASS**, `Apple PDFKit/Quartz`: **19 PASS**, `Adobe Acrobat DC`: **19 NOT_RUN**.
  - Cross-platform portability checks: `macos_unicode_spaces: PASS`, `windows_pure_path_check: PASS`.
- **Read-only inspection checks (`inspection`):** **1 / 1 PASS** (no source mutation, `/AcroForm` dependency tree check).
- **Expected safety refusals (`expected_refusal`):** **15 / 15 REFUSED_AS_EXPECTED** (encrypted, signed `/SigFlags`, locked `/Perms`, XFA, untrusted `/AA`/`/JS`, private binder path, overlap, invalid calc/date/number inputs, protected read-only/signature writes).
- **Failures:** **0**.
- **Oracle mutation test (`test_oracle_mutations.py`):** `1 passed in 4.54s` (verified before commit via `pytest` and included in the `175 passed` post-edit run; oracle accepts valid PDF and rejects all 6 planted corruptions).

### 3. End-to-End IPC, MCP & Hidden Electron Desktop Tests
- **8 Node IPC/MCP scripts (all exit `0`):**
  - Baseline: `verify-form-author-ipc.mjs`, `verify-form-author-mcp.mjs`, `verify-form-batch-mcp.mjs`, `verify-form-choice-mcp.mjs`, `verify-form-copy-ipc.mjs`, `verify-form-copy-mcp.mjs`, `verify-form-radio-mcp.mjs` -> **7 / 7 PASS**.
  - Advanced MCP (`verify-advanced-forms-mcp.mjs`): **PASS** (author/fill/calc/override/reset, stale/replay/unauthorized/same-name/changed-source/denied-write guards & multi-reader oracle).
- **2 Hidden Electron E2E scripts (`WPT_DEV_SHOW_WINDOW=0`, all exit `0`):**
  - Baseline (`verify-form-copy-hidden.py`): **PASS** (`31s`).
  - Advanced Create -> Draft Test Fill -> Save -> Fill -> Override/Recalc Preview -> Save (`verify-advanced-forms-desktop.py`): **PASS** (`11s`), with oracle verifying final saved output (`pypdf`, `pypdfium2`, `poppler`, `pdfkit`: `PASS`).

## Separate Delivery Artifacts

Stored outside Git and separate from all native-editor deliverables:
- Git bundle: `/tmp/ledgerpdf-gemini-advanced-acroforms.bundle`
- Cumulative patch: `/tmp/ledgerpdf-gemini-advanced-acroforms.patch`
- Validation corpus + results archive: `/tmp/ledgerpdf-gemini-advanced-acroforms-report.tar.gz`
- SHA-256 checksums: `/tmp/ledgerpdf-gemini-advanced-acroforms-artifacts/MANIFEST.sha256`

## Reproduction Commands (Clean Checkout)

```bash
git clone /tmp/ledgerpdf-gemini-advanced-acroforms.bundle ledgerpdf-acroforms-verify
cd ledgerpdf-acroforms-verify
# Engine & oracle mutation tests:
engine/.venv/bin/pytest engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py
# Frozen corpus & multi-reader validation:
engine/.venv/bin/python tools/forms_validation/run_validation.py --artifact-dir /tmp/acroforms-val-out
# App build & hidden E2E (requires app/node_modules and Playwright Python):
npm --prefix app run typecheck && npm --prefix app run build
node app/scripts/verify-advanced-forms-mcp.mjs
WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-advanced-forms-desktop.py
```
