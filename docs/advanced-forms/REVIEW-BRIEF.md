# Independent Review Brief — LedgerPDF Advanced Fillable Forms (`FORM-04` & `FORM-05`)

## Delivery Identity

- **Base `main` commit:** `e5a530ef19abf3fce231345e496b9525f4e52932`
- **Prior unmerged submission (`gemini/advanced-acroforms`):** `e5f05bc42fbaf56df035e57da71ceb23349b0f15` (left untouched)
- **Repair branch:** `gemini/advanced-acroforms-repairs` (rooted at `e5f05bc42fbaf56df035e57da71ceb23349b0f15`)
- **Progress tracker:** `docs/DESKTOP-PROGRESS.md` intentionally left untouched (`66/100` under rubric v1).
- **Dependencies & packaging:** Zero added packages; `app/package.json`, `app/package-lock.json`, `app/scripts/build-engine.mjs`, and `engine/requirements.lock` untouched.

## Repair Commit History (on `gemini/advanced-acroforms-repairs` from `e5f05bc`)

| Commit | Scope | Description |
|---|---|---|
| `1918de0` | Engine (`FORM-04`, `FORM-05`) | Fixed calculation `/AA` gates, save/reopen rounding drift, `/LedgerCalc` depth/size bounds, identifier tokenizer, date/currency validation, `/UserUnit` scaling, blank text byte-identity, `_verify` reopen/multi-widget/tab checks, Link/Outline `/JS` preflight block, `/CO` validation, `FORM_PROTECTED_FIELD`, and `/AA /C` stripping on override (`form_calc.py`, `form_author.py`, `form_copy.py`). |
| `1c66296` | App IPC / Shared / MCP | Fixed BigInt 12-decimal + strict calendar `valuesMatchFormRequest`, `formCopy:calcPreview` binding via `batchPlan`, override/reset bounds, `engineFieldsMatch` explicit default whitelist, `FORM_PROTECTED_FIELD` mapping, MCP `publicFields`, and complete tool descriptions (`shared/form-*.ts`, `main/form-*.ts`, `mcp/form-*.ts`, `mcp/server.ts`). |
| `aef3062` | Desktop Renderer UI | Fixed React StrictMode `pushHistory`, `draftTesting` lock/`opGen` guards, `tab_index` lifecycle, `calcDependencies`, CSS `calc(70dvh * r / 520px)` zoom rule, radio keyboard arrow movement, kind-switch cleanup, `jumpTargetName` / `overrideInput` resets, and `calcPreview` SHA/pending guards (`FormAuthorWorkspace.tsx`, `FormCopyWorkspace.tsx`, `form-author-adapter.ts`). |
| `9d52077` | UI Undo Snapshot & BigInt Cap | Captured undo/redo history snapshot before ref mutation and aligned shared BigInt magnitude cap to 100 integer digits. |
| `38101be` | Verification & Corpus | Upgraded `test_form_{calc,advanced_author,advanced_copy,author}.py`, `verify-forms-contracts.mjs`, `verify-advanced-forms-mcp.mjs`, `verify-advanced-forms-desktop.py`, `tools/forms_validation/{oracle,generate_corpus,run_validation,test_oracle_mutations}.py`. |
| *(final commit)* | Docs & Disposition | Reconciled `docs/advanced-forms/*` (`AF-docs-1..8`) and added complete `FINDINGS-DISPOSITION.md` covering all 98 `AF-*` IDs. |

*(Prior base commits on `gemini/advanced-acroforms` from `e5a530ef` to `e5f05bc`: `18e2852`, `145c0d8`, `3f357da`, `d43f180`, `1588e65`, `ee209f2`, `194e1aa`, `78c822a`, `21736bf`, `e5f05bc`.)*

## Override Storage, `/AA /C` Stripping & Reset Semantics (`AF-docs-4`)

- **Override Application:** Passing `overrides: { [field]: "<numeric string>" }` on `allow_override: true` marks `overridden: true` inside `/LedgerCalc`, stores the quantized Decimal override value in `/LedgerCalc` and `/V`/`/AP`, evaluates dependent downstream fields in DAG order, and **strips `/AA /C`** (plus recalculates `/CO`) so Acrobat/external viewers will not overwrite the preparer's overridden total. Attempting to edit an `allow_override: false` or calculated field directly raises `FORM_PROTECTED_FIELD`; non-numeric overrides raise `FORM_CALC_INVALID_INPUT`.
- **Reset Override:** Passing `reset_overrides: [field]` sets `overridden: false`, removes the override value, recomputes the field from its DAG formula, updates `/V`/`/AP`, and restores `/AA /C` (`AFSimple_Calculate`) only if the formula meets the strict allowlist (simple `sum`/`product`, `allow_override=False`, `blank_mode="zero"`, `rounding="half_up"`, no `constant`, no explicit `decimals`).

## Requirement-to-Test Traceability Matrix (`AF-docs-4`)

| Requirement / Diagnostic | Named Automated Tests |
|---|---|
| Zero vs missing (`blank_mode`: `zero`, `skip`, `propagate_blank`), accounting parens/commas/`$`, max 12 frac digits, non-digit currency symbol | `engine/tests/test_form_calc.py`: `test_zero_vs_missing_and_accounting_numeric_parsing`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta` |
| Rounding modes (`half_up`, `half_even`, `floor`, `ceiling`), ties (`1.005`, `0.1+0.2`), save/reopen rounding drift | `test_rounding_modes_and_currency_formatting`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`; Corpus: `calc_rounding_currency`, `calc_all_ops_rounding_ties` |
| Operations (`sum`, `difference`, `product` +/- constant, `ratio`, `percent`, `round`, `if_blank` eager branch validation, AST `formula`, `Income-Expenses` subtraction, injection refusal) | `test_all_operations_zero_vs_missing_and_dag_order`, `test_formula_ast_sum_round_and_overrides_reset`, `test_formula_rejects_code_injection`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta` |
| Cycle, unknown ref, div by zero, overflow, invalid spec (`FORM_CALC_*`) & deeply nested `/LedgerCalc` guard | `test_cycle_unknown_ref_div_zero_and_overflow_diagnostics`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`; Corpus: 5 `refuse_calc_*` + `refuse_corrupt_ledgercalc` |
| Strict calendar dates & zero-padded format matching (`YYYY-MM-DD`, `MM/DD/YYYY`, `DD/MM/YYYY`, `MMM DD, YYYY`), ISO fallback | `test_strict_calendar_date_validation`, `test_calc_repair_edge_cases_...`, `app/scripts/verify-forms-contracts.mjs` |
| Allowlisted `/AA` generation + `/AA /C` stripping on `constant` products, `allow_override=True`, active override, non-`half_up`, `trailing_minus` | `test_allowlisted_aa_validation`, `test_author_all_six_kinds_metadata_tab_order_and_preservation` (inspects emitted widget `/AA`), `test_recalculation_override_reset_and_multi_page_widget_sync` |
| Overrides, reset, direct edit refusal (`FORM_PROTECTED_FIELD`), checkbox `"1"`/`"0"` calc inputs | `engine/tests/test_form_advanced_copy.py`: `test_recalculation_override_reset_and_multi_page_widget_sync`, `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock`; `verify-advanced-forms-mcp.mjs`; `verify-advanced-forms-desktop.py` |
| All 6 field kinds (`text`, `checkbox`, `dropdown`, `radio`, `date`, `signature`), `/TU`, `/Ff`, `/DV`, `/Annots` + `/Tabs`, multi-page widgets, `0/90/180/270` rotations + non-zero `CropBox` + `/UserUnit <= 10`, legacy blank text bytes | `engine/tests/test_form_advanced_author.py`: `test_author_all_six_kinds_metadata_tab_order_and_preservation`, `test_all_rotations_with_cropbox_and_all_field_kinds`, `test_draft_fill_mode_in_memory_without_disk_writes`, `test_user_unit_bounds_legacy_text_bytes_and_draft_checkbox_default` |
| Safety refusals: `/ByteRange` even when `/SigFlags 0`, `/Perms` DocMDP, signature/readonly fill, Link/Outline `/A /JS`, `/CO` validation | `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock`, `test_preflight_blocks_link_and_outline_js_and_linked_widgets_render_all_copies`; Corpus: `refuse_signed_byterange`, `refuse_perms_docmdp`, `refuse_link_js`, `refuse_untrusted_js` |
| BigInt/calendar `valuesMatchFormRequest`, `calcPreview` SHA binding, override bounds, `engineFieldsMatch` | `app/scripts/verify-forms-contracts.mjs`, `app/scripts/verify-advanced-forms-mcp.mjs` |
| Oracle integrity (valid baseline, bad AP, bad dropdown, wrong calc total, true field swap, shifted non-first widget, stale grant/bad tab/false sig, `-O` failure exit `1`) | `tools/forms_validation/test_oracle_mutations.py` (8 independent tests) |
| Desktop 6-kind authoring + keyboard radio move + draft fill + save + fill + override + reset + 4-reader oracle | `app/scripts/verify-advanced-forms-desktop.py`, `app/scripts/verify-form-copy-hidden.py` |

## Verification Results (Separate Runs After Final Code Commit `38101be` — `AF-docs-5`)

All runs below were executed independently after the last code/test commit (`38101be`) — timings are reported strictly per command and never merged across runs:

1. **Python Unit, Regression & Oracle Mutation Suite (`pytest`):**
   - Command: `engine/.venv/bin/python -m pytest engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py`
   - Result: **`185 passed, 1 warning in 5.45s`** (160 baseline + 17 advanced form/calc + 8 split oracle mutation tests; 0 skipped).
2. **Corpus Validation Under Python `-O` (`tools/forms_validation/run_validation.py`):**
   - Command: `engine/.venv/bin/python -O tools/forms_validation/run_validation.py --artifact-dir <LOCAL_ARTIFACTS_DIR>`
   - Result (`results.json`, `schema_version: 2`, elapsed **`1.9s`**):
     - **`actual_edit`:** **9 / 9 PASS**
     - **`inspection`:** **1 / 1 PASS**
     - **`expected_refusal`:** **17 / 17 REFUSED_AS_EXPECTED**
     - **`failures`:** **0**
     - **Readers (`actual_edit`):** `pypdf`: **9 PASS**, `pypdfium2`: **9 PASS**, `Poppler`: **9 PASS**, `Apple PDFKit/Quartz`: **9 PASS** (`widget_values` only), `Adobe Acrobat DC`: **9 NOT_RUN**.
     - **Portability:** `macos_unicode_spaces: PASS`, `windows_pure_path_check: PASS`.
3. **App Typecheck & All 9 Node IPC/MCP Suites (Single Sequential Run):**
   - Command: `npm --prefix app run typecheck && for s in verify-forms-contracts.mjs verify-form-*.mjs verify-advanced-forms-mcp.mjs; do ...`
   - Result: Exited `0` in **`20s`** — `typecheck`, `verify-forms-contracts.mjs`, all 7 baseline `verify-form-*.mjs` scripts, and `verify-advanced-forms-mcp.mjs` all **PASS**.
4. **App Production Build:**
   - Command: `npm --prefix app run build`
   - Result: Exited `0`.
5. **Hidden Electron Desktop E2E (`WPT_DEV_SHOW_WINDOW=0`):**
   - `verify-advanced-forms-desktop.py`: Exited `0` in **`14s`** (6-kind authoring + keyboard radio move + draft fill + save + reopen/fill + override + save + 4-reader oracle PASS).
   - `verify-form-copy-hidden.py`: Exited `0` in **`32s`** (baseline form copy smoke suite PASS).
6. **Scorecard Protection Check:**
   - `python3 tools/desktop_progress.py`: **`66/100`** (unchanged).

## Local-Only Delivery Artifacts (`AF-docs-8`)

Generated outside Git on the build host (repo-relative paths above remain authoritative):
- Git bundle: `/tmp/ledgerpdf-gemini-forms-repairs.bundle`
- Incremental patch (vs `e5f05bc`): `/tmp/ledgerpdf-gemini-forms-repairs.patch`
- Cumulative patch (vs `e5a530ef`): `/tmp/ledgerpdf-gemini-forms-repairs-cumulative.patch`
- Validation corpus + results + failing-before log: `/tmp/ledgerpdf-gemini-forms-repairs-report.tar.gz`
- SHA-256 checksums: `/tmp/ledgerpdf-gemini-forms-repairs-artifacts/MANIFEST.sha256`

## Reproduction Commands (Clean Checkout)

```bash
git clone /tmp/ledgerpdf-gemini-forms-repairs.bundle -b gemini/advanced-acroforms-repairs ledgerpdf-forms-repairs-verify
cd ledgerpdf-forms-repairs-verify
# 1. Engine & oracle mutation tests:
engine/.venv/bin/python -m pytest engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py
# 2. Frozen corpus & multi-reader validation under -O:
engine/.venv/bin/python -O tools/forms_validation/run_validation.py --artifact-dir /tmp/forms-repairs-val-out
# 3. App typecheck, build, contracts, MCP & hidden E2E (requires app/node_modules and Playwright Python):
npm --prefix app run typecheck && npm --prefix app run build
node app/scripts/verify-forms-contracts.mjs
node app/scripts/verify-advanced-forms-mcp.mjs
WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-advanced-forms-desktop.py
WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-form-copy-hidden.py
```
