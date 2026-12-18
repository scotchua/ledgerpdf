# Independent Review Brief — LedgerPDF Advanced Fillable Forms (`FORM-04` & `FORM-05`)

## Delivery Identity

- **Branch:** `gemini/advanced-acroforms-second-pass`
- **Original Baseline `main`:** `e5a530ef19abf3fce231345e496b9525f4e52932` (left untouched)
- **Prior Unmerged Branches Left Untouched:**
  - `gemini/advanced-acroforms` (`e5f05bc42fbaf56df035e57da71ceb23349b0f15`)
  - `gemini/advanced-acroforms-repairs` (`df9895ef04485b668fd7571946a0674f9fc54024`)
- **Progress tracker:** `docs/DESKTOP-PROGRESS.md` intentionally left untouched (`66/100` under rubric v1).
- **Dependencies & packaging:** Zero added packages; `app/package.json`, `app/package-lock.json`, `app/scripts/build-engine.mjs`, and `engine/requirements.lock` untouched.

## Second-Pass Commit History (on `gemini/advanced-acroforms-second-pass` from `df9895e`)

| Commit | Scope | Description |
|---|---|---|
| `b72e1a9` | Engine (`FORM-04`, `FORM-05`) | Reduced mixed-chain upstream `/AA /C` leakage (`has_ledger_only_dependents`, one level only; completed by the third-pass patch as `AF-calc-12`), UTF-8 `/LedgerCalc` byte cap, Acrobat binary-float `/V` reopen quantization (`allow_extra_frac`), `/UserUnit` slack, non-int `/SigFlags` refusal, `/DV` + blank `/Ch` `/I == []` reopen verify, explicit tab order `/Tabs` cleanup & `tab_order_mode` persistence, non-field annot `/AA` & recursive `/A /Next` JS preflight block, and `R1-1` `saved_c_action` restore on `reset_overrides`. |
| `776abfb` | App IPC / Shared / MCP | Eliminated percent sub-basis-point truncation (`SCALE_FRAC = 14`), bounded `draft_values`, added strict `FORMAT_ENGINE_DEFAULTS`/`calcEngineDefaultsFor`/`optionEngineDefaultsFor`, element-wise same-length option/widget comparison with `1e-6` rect tolerance, order-independent `deepEqualNormalized`, `tab_order_mode` binding, `PublicFormCalcPreview` type replacing cast, and `collectIndependentFormMeta` independent metadata binding in `server.ts`. |
| `1a34bc3` | Desktop Renderer UI | Fixed `draftTesting` lock recovery in `finally`/`choose`/`makePreview`, synced `widgets[0]` on `duplicateSelected`/`alignSelected`, matched `activeRadioOpt` by `page_index`, added `locked` guard to `moveTabOrder`, fixed `effectiveTabOrder` badge numbers, bounded cross-page `jumpHops <= 24`. |
| `c3c0cc9` | Engine & MCP Follow-Up | Preserved `/LedgerCalc` metadata for multi-page radios (`need_meta`), floored `_fit_font_size` so exact `24x12` fields fit Letter/A4 `_fits_text` clip bounds, and mapped same-source refusal to `FORM_OUTPUT_EXISTS`. |
| `6eff987` | Verification & Oracle | Fixed `_pdfkit_verify` (strict blank `/Ch` + single-kid `/Btn` radio state/string check), upgraded `_extract_ap_text` paren/bracket/hex tokenizer, added `darwin` PDFKit proof test, real post-author `90°` binder rotation, independent hand-built `pikepdf` legacy AcroForm, `test_refuses_type_sig_dictionary_without_v`, `1.005000000001%` live Python parity, `AF-agent-4` same-length substitutions, `override_lie`, and exact MCP error codes. |
| *(docs commit)* | Docs & Consolidated Disposition | Reconciled `docs/advanced-forms/*` (`AF-docs-1..8`) and updated `FINDINGS-DISPOSITION.md` into one consolidated 101-ID table covering both `forms-review-e5f05bc.json` and `forms-review-df9895e.json`. |
| `669c5f4`, `9631d90` (QA base) | Third pass: Engine, MCP Guards, Tests & Docs (`AF-calc-12`, `AF-calc-13`, author `NEW-1`, `AF-agent-1/8`, `FM3-1`, `FM3-2`, `AF-docs-2`) | Transitive `/AA /C` suppression with one shared eligibility and emission predicate, fail-closed suppression input, `sum`-only binary-safe external calculation gate, missing `parse_ledger_calc_metadata` import, saved-PDF `/AA` tests, MCP recalculated-row and protected direct-change guards checked against authoritative field definitions, and honest external arithmetic bounds. Verified by the coordinator on `9631d90` (see below); pending independent final signoff. See `FINDINGS-DISPOSITION.md` Section 8. |

*(Prior repair commits from `e5f05bc` to `df9895e`: `1918de0`, `1c66296`, `aef3062`, `9d52077`, `38101be`, `df9895e`. Original feature commits from `e5a530ef` to `e5f05bc`: `18e2852`, `145c0d8`, `3f357da`, `d43f180`, `1588e65`, `ee209f2`, `194e1aa`, `78c822a`, `21736bf`, `e5f05bc`.)*

## Override Storage, `/AA /C` Stripping & Reset Semantics (`AF-docs-4`, `R1-1`)

- **Override Application:** Passing `overrides: { [field]: "<numeric string>" }` on `allow_override: true` marks `overridden: true` inside `/LedgerCalc`, stores the quantized Decimal override value in `/LedgerCalc` and `/V`/`/AP`, evaluates dependent downstream fields in DAG order, preserves any pre-existing allowlisted `/AA /C` action dictionary in `/LedgerCalc`'s `saved_c_action` (serialized PDF `/AA /C` payload when eligible), **strips `/AA /C`** (deleting empty `/AA`), and recomputes `/CO` so external readers do not overwrite the preparer's overridden total. Attempting to edit an `allow_override: false` or calculated field directly raises `FORM_PROTECTED_FIELD`; non-numeric overrides raise `FORM_CALC_INVALID_INPUT`.
- **Reset Override:** Passing `reset_overrides: [field]` sets `overridden: false`, clears the stored override value, recomputes the field from its DAG formula, updates `/V` and `/AP`, and **restores** the field's `/AA /C` from `saved_c_action` (byte-identical) when a saved script exists and still matches the script allowlist. Fill and copy never generate a new `/AA /C` and do not re-run the authoring eligibility graph. Authoring-time eligibility is defined in `LIMITATIONS-AND-INTEROP.md` (Calculation Action). Verified by `test_override_and_reset_restores_aa_c_byte_identically` (`engine/tests/test_form_advanced_copy.py`).

## Requirement-to-Test Traceability Matrix (`AF-docs-4`)

| Requirement / Diagnostic | Named Automated Tests (Full Untruncated Names) |
|---|---|
| Zero vs missing (`blank_mode`: `zero`, `skip`, `propagate_blank`), accounting parens/commas/`$`, max 12 frac digits, non-digit currency symbol | `engine/tests/test_form_calc.py`: `test_zero_vs_missing_and_accounting_numeric_parsing`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta` |
| Rounding modes (`half_up`, `half_even`, `floor`, `ceiling`), ties (`1.005`, `1.005000000001%`, `0.1+0.2`), save/reopen rounding drift, Acrobat binary-float `/V` reopen | `engine/tests/test_form_calc.py`: `test_rounding_modes_and_currency_formatting`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`, `test_acrobat_binary_float_stored_value_quantized_on_reopen`, `test_percent_rounding_no_truncation_all_modes_positive_negative_and_ties`, `test_exponent_notation_rejected_and_binary_mul_vs_prod_skip`; Corpus: `calc_rounding_currency`, `calc_all_ops_rounding_ties` |
| Operations (`sum`, `difference`, `product` +/- constant, `ratio`, `percent`, `round`, `if_blank` eager branch validation, AST `formula`, `Income-Expenses` subtraction, injection refusal) | `engine/tests/test_form_calc.py`: `test_all_operations_zero_vs_missing_and_dag_order`, `test_formula_ast_sum_round_and_overrides_reset`, `test_formula_rejects_code_injection`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta` |
| Cycle, unknown ref, div by zero, overflow, invalid spec (`FORM_CALC_*`) & UTF-8 byte / depth bounded `/LedgerCalc` guard | `engine/tests/test_form_calc.py`: `test_cycle_unknown_ref_div_zero_and_overflow_diagnostics`, `test_ledger_calc_utf8_byte_limit`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`; Corpus: 5 `refuse_calc_*` + `refuse_corrupt_ledgercalc` |
| Strict calendar dates & zero-padded format matching (`YYYY-MM-DD`, `MM/DD/YYYY`, `DD/MM/YYYY`, `MMM DD, YYYY`), ISO fallback | `engine/tests/test_form_calc.py`: `test_strict_calendar_date_validation`, `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`; `app/scripts/verify-forms-contracts.mjs` |
| Allowlisted `/AA` generation, mixed-chain upstream `/AA /C` omission, `/AA /C` stripping on override & `saved_c_action` byte-identical restore on reset | `engine/tests/test_form_calc.py`: `test_allowlisted_aa_validation`, `test_mixed_chain_omits_aa_c_on_upstream_sum`; `engine/tests/test_form_advanced_author.py`: `test_author_all_six_kinds_metadata_tab_order_and_preservation`; `engine/tests/test_form_advanced_copy.py`: `test_recalculation_override_reset_and_multi_page_widget_sync`, `test_override_and_reset_restores_aa_c_byte_identically` |
| Third-pass external calculation gate (`AF-calc-12`, `AF-calc-13`): transitive `/AA /C` suppression, shared eligibility and emission predicate, fail-closed suppression input, binary-unsafe arithmetic refusal, saved-PDF `/AA` inspection (passed at `9631d90`) | `engine/tests/test_form_calc.py`: `test_omitted_or_non_false_suppression_input_fails_closed`, `test_unsafe_arithmetic_options_names_and_formats_never_emit_c`, `test_external_calc_eligibility_transitive_closure_branching_and_unrelated_control`, `test_external_calc_eligibility_input_grid_magnitude_and_fail_closed`; `engine/tests/test_form_advanced_author.py`: `test_saved_pdf_aa_c_transitive_closure_branching_unrelated_and_unsafe_arithmetic`, `test_saved_aa_c_gate_on_rotated_and_user_unit_pages_with_defaults` |
| Overrides, reset, direct edit refusal (`FORM_PROTECTED_FIELD`), checkbox `"1"`/`"0"` calc inputs | `engine/tests/test_form_advanced_copy.py`: `test_recalculation_override_reset_and_multi_page_widget_sync`, `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock`; `engine/tests/test_form_calc.py`: `test_unit_level_allow_override_false_and_non_numeric_override_refused`; `app/scripts/verify-advanced-forms-mcp.mjs`; `app/scripts/verify-advanced-forms-desktop.py` |
| All 6 field kinds (`text`, `checkbox`, `dropdown`, `radio` multi-page & 3-widget, `date`, `signature`), `/TU`, `/Ff`, `/DV`, `/Annots` + `/Tabs`, `0/90/180/270` rotations + `CropBox` + `/UserUnit <= 10`, exact Letter/A4 `24x12` rects, legacy blank text bytes | `engine/tests/test_form_advanced_author.py`: `test_author_all_six_kinds_metadata_tab_order_and_preservation`, `test_all_rotations_with_cropbox_and_all_field_kinds`, `test_draft_fill_mode_in_memory_without_disk_writes`, `test_user_unit_bounds_legacy_text_bytes_and_draft_checkbox_default`, `test_user_unit_0_5_and_10_and_10_01_refusal`, `test_non_int_sigflags_refused_safely`, `test_legacy_exact_minimum_rect_letter_and_a4`, `test_three_widget_linked_field_and_multipage_radio_reopen` |
| Safety refusals: standalone `/ByteRange` + `/SigFlags 0`, standalone `/Type /Sig` without `/V`, `/Perms` DocMDP, signature/readonly fill, Link/Outline/non-field `/AA`/shared-indirect/recursive `/Next` JS, `/CO` validation | `engine/tests/test_form_advanced_copy.py`: `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock`, `test_refuses_byterange_with_sigflags_zero`, `test_refuses_type_sig_dictionary_without_v`, `test_preflight_blocks_link_outline_nonfield_aa_and_next_js`; Corpus: `refuse_signed_byterange`, `refuse_signed_byterange_sigflags0`, `refuse_type_sig_without_v`, `refuse_perms_docmdp`, `refuse_link_js`, `refuse_untrusted_js` |
| BigInt/10^14 percent parity & calendar `valuesMatchFormRequest`, `calcPreview` SHA binding, override bounds, `engineFieldsMatch`, `AF-agent-4` same-length substitutions, MCP error codes | `app/scripts/verify-forms-contracts.mjs`, `app/scripts/verify-advanced-forms-mcp.mjs` |
| Third-pass MCP guards (`AF-agent-1/8`, `FM3-1`, `FM3-2`): every recalculated row checked against authoritative listed field definitions (id, stored value, page, calculation, override lock), listed `format`/`date_format` authoritative, direct changes to read-only/calculated fields refused | `app/scripts/verify-forms-contracts.mjs` direct guard tests on `verifyOverrideReplies`, `formBatchMatchesRequest`, `formFillMatchesMeta` (sections `Overrides & resets (AF-agent-1)`, `Dates`, `FM3-1`, `FM3-2`, `Single-field fill guard`) |
| Oracle integrity (valid baseline, bad AP, bad dropdown, wrong calc total, true swap, shifted non-first widget, stale grant/bad tab/false sig, `-O` failure exit `1`, tokenizer, darwin PDFKit direct proof) | `tools/forms_validation/test_oracle_mutations.py` (10 independent tests at `6eff987`; 4 more at `9631d90`: rotation after authoring, authored rotation, radio export, checkbox state) |
| Desktop 6-kind authoring + keyboard radio move + draft fill + save + fill + override + reset + 4-reader oracle | `app/scripts/verify-advanced-forms-desktop.py`, `app/scripts/verify-form-copy-hidden.py` |

## Third-Pass Verification (Coordinator, QA Base `9631d90`)

- `python -m pytest engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py` -> **`215 passed, 1 warning`** at `9631d90` and at `c324b12`. Accounting: 202 baseline tests at `691d744`, plus 9 engine cases added up to `c450a0e`, plus 4 oracle tests added in `tools/forms_validation/test_oracle_mutations.py` at `9631d90` (rotation after authoring, authored rotation, radio export, checkbox state). Per-file counts and timings were not recorded for this run.
- App typecheck and MCP rebuild -> **passed**. Separately from pytest, Node `verify-forms-contracts.mjs` and the real public MCP advanced forms checks -> **passed** at `9631d90`.
- Hidden desktop E2E, re-run at `9631d90`: three private processes, zero activations and zero visible windows; near-tie case displayed `1.01%`, exact half-even tie displayed `1.00%`; four negative controls refused.
- Corpus multi-reader validation under `python -O`, re-run at `9631d90`: `actual_edit` **10**, `inspection` **1**, `expected_refusal` **19**, failures **0**. `pypdf`, PDFium, Poppler and Apple PDFKit each passed **10** checks. Acrobat was not run (`NOT_RUN`).
- Timings, reader versions, portability checks and the build, baseline Node suite and progress results in the historical section below remain scoped to `6eff987`. No Windows native completion is claimed for this candidate.
- **Supplemental one-off (not permanent coverage):** on separate head `c450a0e`, an existing LedgerCalc merge probe created currency field A, then added currency field B in a new copy, and verified both entries were present and A was unchanged. No committed test covers this merge path.
- Status: pending independent final signoff. No approval, merge or full parity is claimed.

## Historical Second-Pass Verification Results (Separate Runs After `6eff987`, `AF-docs-5`)

All runs below were executed independently after the last second-pass code/test commit (`6eff987`) with raw command logs captured in the report tarball (`logs/`). They are scoped to `6eff987` and predate the third pass; current `9631d90` results are in the section above.

1. **Python Unit, Regression & Oracle Mutation Suite (`pytest`, `logs/pytest.log`):**
   - Command: `engine/.venv/bin/python -m pytest -v engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py`
   - Result: **`202 passed, 1 warning in 6.02s`** (0 skipped, 0 failed).
   - Per-file breakdown:
     - `engine/tests/test_form_author.py`: **50**
     - `engine/tests/test_form_copy.py`: **36**
     - `engine/tests/test_form_radio_copy.py`: **34**
     - `engine/tests/test_form_choice_copy.py`: **23**
     - `engine/tests/test_form_batch.py`: **15**
     - `engine/tests/test_form_calc.py`: **15**
     - `engine/tests/test_form_advanced_author.py`: **12**
     - `tools/forms_validation/test_oracle_mutations.py`: **10**
     - `engine/tests/test_form_advanced_copy.py`: **7**
     - **Sum:** `50 + 36 + 34 + 23 + 15 + 15 + 12 + 10 + 7 = 202`.
2. **Corpus Generation & Multi-Reader Validation Under Python `-O` (`logs/validation.log`):**
   - Command: `engine/.venv/bin/python -O tools/forms_validation/generate_corpus.py --out-dir /tmp/ledgerpdf-gemini-forms-second-pass-artifacts && engine/.venv/bin/python -O tools/forms_validation/run_validation.py --artifact-dir /tmp/ledgerpdf-gemini-forms-second-pass-artifacts`
   - Result (`results.json`, `schema_version: 2`, generator `0.117s`, runner `2.01s` / wall `2.166s`):
     - **`actual_edit`:** **10 / 10 PASS** (includes real post-author `90°` `binder_rotate_after_author` and independent `pikepdf` legacy seed)
     - **`inspection`:** **1 / 1 PASS**
     - **`expected_refusal`:** **19 / 19 REFUSED_AS_EXPECTED**
     - **`failures`:** **0**
     - **Readers (`actual_edit`):** `pypdf`: **10 PASS**, `pypdfium2`: **10 PASS**, `Poppler`: **10 PASS**, `Apple PDFKit/Quartz`: **10 PASS** (`widget_values` only), `Adobe Acrobat DC`: **10 NOT_RUN**.
     - **Portability:** `macos_unicode_spaces: PASS`, `windows_pure_path_syntax_only: PASS`.
3. **App Typecheck & Production Build (`logs/build.log`):**
   - Command: `npm --prefix app run typecheck && npm --prefix app run build`
   - Result: Exited `0` (production build `2.438s`).
4. **All 9 Node IPC/Contract/MCP Suites (`logs/contracts_mcp.log`):**
   - Command: sequential run of `verify-forms-contracts.mjs`, all 7 baseline `verify-form-*.mjs` scripts, and `verify-advanced-forms-mcp.mjs`
   - Result: Exited `0` in **`27.613s`** — **9 / 9 PASS**.
5. **Hidden Electron Desktop E2E (`WPT_DEV_SHOW_WINDOW=0`, `logs/desktop_e2e.log`):**
   - `verify-advanced-forms-desktop.py`: Exited `0` in **`13.250s`** (`ORACLE_READERS_OK: {'pypdf': 'PASS', 'pypdfium2': 'PASS', 'poppler': 'PASS', 'pdfkit': 'PASS', 'acrobat': 'NOT_RUN'}`).
   - `verify-form-copy-hidden.py`: Exited `0` in **`30.303s`**.
6. **Scorecard Protection Check (`logs/progress.log`):**
   - `python3 tools/desktop_progress.py`: **`66/100`** (unchanged).

## Local-Only Delivery Artifacts (`AF-docs-8`)

Generated outside Git on the build host (repo-relative paths above remain authoritative):
- Git bundle (cumulative from `e5a530ef`): `/tmp/ledgerpdf-gemini-forms-second-pass.bundle`
- Second-pass incremental patch (vs `df9895ef`): `/tmp/ledgerpdf-gemini-forms-second-pass.patch`
- Cumulative patch (vs `e5a530ef`): `/tmp/ledgerpdf-gemini-forms-second-pass-cumulative.patch`
- Validation corpus + `results.json` + `failing_before.log` + raw `logs/`: `/tmp/ledgerpdf-gemini-forms-second-pass-report.tar.gz`
- SHA-256 checksums: `/tmp/ledgerpdf-gemini-forms-second-pass-artifacts/MANIFEST.sha256`

## Reproduction Commands (Clean Checkout)

```bash
git clone /tmp/ledgerpdf-gemini-forms-second-pass.bundle -b gemini/advanced-acroforms-second-pass ledgerpdf-forms-second-pass-verify
cd ledgerpdf-forms-second-pass-verify
# 1. Engine & oracle mutation tests:
engine/.venv/bin/python -m pytest -v engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py
# 2. Frozen corpus & multi-reader validation under -O:
engine/.venv/bin/python -O tools/forms_validation/generate_corpus.py --out-dir /tmp/forms-second-pass-val-out
engine/.venv/bin/python -O tools/forms_validation/run_validation.py --artifact-dir /tmp/forms-second-pass-val-out
# 3. App typecheck, build, contracts, MCP & hidden E2E (requires app/node_modules and Playwright Python):
npm --prefix app run typecheck && npm --prefix app run build
node app/scripts/verify-forms-contracts.mjs
node app/scripts/verify-advanced-forms-mcp.mjs
WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-advanced-forms-desktop.py
WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-form-copy-hidden.py
```
