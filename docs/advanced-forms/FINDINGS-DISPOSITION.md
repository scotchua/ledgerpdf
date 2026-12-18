# Consolidated Independent Review Findings Disposition (`e5f05bc` & `df9895e`)

This consolidated ledger accounts for all **101** unique review finding IDs across both review rounds:
- **Round 1 (`forms-review-e5f05bc.json`):** all **98** `AF-*` findings raised on `gemini/advanced-acroforms` (`e5f05bc`).
- **Round 2 (`forms-review-df9895e.json`):** all **68** IDs referenced on `gemini/advanced-acroforms-repairs` (`df9895e`), comprising Round-1 findings re-checked (closed or repeated) plus **3 new** findings (`AF-calc-11`, `R1-1`, `AF-agent-9`).

All Round-2 fixes and verification upgrades were completed on isolated branch `gemini/advanced-acroforms-second-pass` (leaving `gemini/advanced-acroforms-repairs` `df9895e`, `gemini/advanced-acroforms` `e5f05bc`, `main` `e5a530ef`, and `docs/DESKTOP-PROGRESS.md` `66/100` untouched).

---

## Failing-Before Reproductions (Executed Before Each Pass)

- **Round 1 Unmodified `e5f05bc`:** `AF-calc-1/3` constant product & overridable field emitted `AFSimple_Calculate`; `AF-calc-2` emitted `AFNumber_Format` for `half_even`/`trailing_minus`; `AF-author2-1` draft checkbox `null` failed with `FORM_INVALID_VALUE`; `AF-fill1-1` Link `/A /JS` passed `_preflight`; `AF-fill2-1` direct edit on calculated field succeeded; `AF-ipc-2` accepted wrong dates, leading zeros, prefix garbage, and `2^53` int collisions.
- **Round 2 Unmodified `df9895e` (`/tmp/ledgerpdf-gemini-forms-second-pass-artifacts/failing_before.log`):**
  - `AF-ipc-2`: `valuesMatchFormRequest('1.005000000001%', '1.01%', ...)` returned `False` while matching `'1.00%'` due to `scaled / 100n` truncation vs Python `Decimal`.
  - `AF-agent-4`: `formAuthorMatches` accepted same-length swapped `options` and `widgets`.
  - `AF-validation-2`: `_pdfkit_verify` returned `PASS` on blank dropdown `""` and wrong radio kid `buttonWidgetStateString`.
  - `AF-fill1-1`: `_preflight` returned `True` on non-field annotation `/AA` JS and `/A /Next` JS chains.
  - `R1-1`: `override -> reset_overrides` lost allowlisted `/AA /C` (`False`).

## Third-Pass Verification (Coordinator, QA Base `9631d90`)

- `python -m pytest engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py` -> **`215 passed, 1 warning`** at `9631d90` and `c324b12` (202 baseline at `691d744` + 9 engine cases up to `c450a0e` + 4 oracle tests at `9631d90`: rotation after authoring, authored rotation, radio export, checkbox state)
- Typecheck and MCP rebuild -> **passed**. Separately from pytest, Node `verify-forms-contracts.mjs` and real public MCP advanced forms checks -> **passed**
- Hidden desktop E2E re-run: three private processes, zero activations and zero visible windows; near-tie `1.01%`, exact half-even tie `1.00%`; four negative controls refused
- Corpus multi-reader validation under `python -O` re-run: `actual_edit` **10**, `inspection` **1**, `expected_refusal` **19**, failures **0**; `pypdf`, PDFium, Poppler and Apple PDFKit **10** checks each; Acrobat `NOT_RUN`
- No Acrobat verification or Windows native completion is claimed. Pending independent final signoff.

## Historical Second-Pass Passing-After Verification (Scoped to Commit `6eff987`)

- `engine/.venv/bin/python -m pytest -v engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py` -> **`202 passed, 1 warning in 6.02s`** (0 skipped, 0 failed)
- `engine/.venv/bin/python -O tools/forms_validation/run_validation.py` -> **`actual_edit: 10 PASS, inspection: 1 PASS, expected_refusal: 19 REFUSED_AS_EXPECTED, failures: 0`** in **`2.01s`** (`pypdf: 10 PASS`, `pypdfium2: 10 PASS`, `Poppler: 10 PASS`, `Apple PDFKit/Quartz: 10 PASS` (`widget_values`), `Adobe Acrobat DC: 10 NOT_RUN`; `macos_unicode_spaces: PASS`, `windows_pure_path_syntax_only: PASS`)
- `npm --prefix app run typecheck && npm --prefix app run build` -> **PASS** (`2.438s` build)
- All 9 Node IPC/Contracts/MCP suites (`verify-forms-contracts.mjs`, 7x `verify-form-*.mjs`, `verify-advanced-forms-mcp.mjs`) -> **9/9 PASS** in **`27.613s`**
- `WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-advanced-forms-desktop.py` -> **PASS (`13.250s`)**
- `WPT_DEV_SHOW_WINDOW=0 python3 app/scripts/verify-form-copy-hidden.py` -> **PASS (`30.303s`)**
- `python3 tools/desktop_progress.py` -> **`66/100`**

---

## 1. Calculation Engine Findings (`AF-calc-1..11`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence & Residual Bounds |
|---|---|---|---|---|
| `AF-calc-1` | Round 1 + Repeated in `df9895e` | Constant `product` emitted `AFSimple_Calculate`; mixed chains still emitted `/AA /C` on upstream `sum` feeding Ledger-only downstream formulas. | **Partially fixed (R1 + R2); superseded by `AF-calc-12`** | `1918de0`, `b72e1a9` added the `has_ledger_only_dependents` gate, but `form_author.py` `has_ledger_only_downstream` suppressed only one level upstream. See Section 8. Acrobat runtime recalculation remains `NOT_RUN`. |
| `AF-calc-2` | Round 1 (Closed in `df9895e`) | `trailing_minus`, non-`half_up`, and `MMM DD, YYYY` emitted incompatible `/AA /F`/`/K`. | **Fixed (R1)** | `1918de0` (`form_calc.py:1292`). Verified by `test_allowlisted_aa_validation` & `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-calc-3` | Round 1 (Closed in `df9895e`) | `/AA /C` emitted on `allow_override=True` or active overrides. | **Fixed (R1)** | `1918de0` (`form_calc.py:1292`, `form_copy.py`). Verified by `test_recalculation_override_reset_and_multi_page_widget_sync` & `test_override_and_reset_restores_aa_c_byte_identically`. |
| `AF-calc-4` | Round 1 (Closed in `df9895e`) | Save/reopen rounding drift when downstream read unrounded intermediates. | **Fixed (R1)** | `1918de0` (`form_calc.py`). Quantizes stored `numeric_vals`; verified by `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-calc-5` | Round 1 + Repeated in `df9895e` | Large/deep `/LedgerCalc` uncaught `RecursionError` and character-vs-UTF-8 byte cap. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_calc.py:1404` `parse_ledger_calc_metadata` UTF-8 byte cap `> 65536`). Verified by `test_ledger_calc_utf8_byte_limit`. |
| `AF-calc-6` | Round 1 | Identifier tokenizer merged `Income-Expenses`. | **Fixed (R1)** | `1918de0` (`form_calc.py` `[A-Za-z_][A-Za-z0-9_]*`). Verified by `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-calc-7` | Round 1 | Global context / unbounded frac digits / extreme exponents (`1E-30`) & `a*b` vs `PROD`. | **Fixed (R1 + R2 Verified)** | `1918de0`, `6eff987` (`form_calc.py:125` `parse_numeric` + 28-digit `localcontext`). Verified by `test_exponent_notation_rejected_and_binary_mul_vs_prod_skip`. |
| `AF-calc-8` | Round 1 | Digit/sign `currency_symbol` corrupted numeric parsing. | **Fixed (R1)** | `1918de0` (`form_calc.py`). Verified by `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-calc-9` | Round 1 | Locale `%b` parsing and un-enforced zero-padded dates. | **Fixed (R1)** | `1918de0` (`form_calc.py`). Verified by `test_strict_calendar_date_validation` & `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-calc-10` | Round 1 | Empty calc field name `KeyError` & lazy `if_blank` branch check. | **Fixed (R1)** | `1918de0` (`form_calc.py`). Verified by `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-calc-11` | **New in `df9895e`** | Acrobat JS binary-float `/V` (`0.30000000000000004`) reopen failure & "identical" wording overclaim. | **Fixed (R2)** | `b72e1a9` (`form_calc.py:125` `allow_extra_frac=True` for pre-existing unmodified `/V`; strict 12-frac cap retained for user input/overrides). Verified by `test_acrobat_binary_float_stored_value_quantized_on_reopen`; float bounds documented in `LIMITATIONS-AND-INTEROP.md`. |

## 2. Authoring Engine Findings (`AF-author1-1..5`, `AF-author2-1..8`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence & Residual Bounds |
|---|---|---|---|---|
| `AF-author1-1` | Round 1 (Closed in `df9895e`) | Rotated page authoring/fill consistency across 0/90/180/270. | **Fixed & Verified (R1 + R2)** | `form_author.py`, `form_copy.py`. Verified by `test_all_rotations_with_cropbox_and_all_field_kinds` & real post-author `binder_rotate_after_author` (`6eff987`). |
| `AF-author1-2` | Round 1 (Closed in `df9895e`) | `/UserUnit` bounds (`<= 10.0`) & legacy `_widget_box_user` slack. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9`, `c3c0cc9` (`form_author.py:497,662` `_widget_box_user`, `_fit_font_size`). Verified by `test_user_unit_0_5_and_10_and_10_01_refusal` & `test_non_int_sigflags_refused_safely` & `test_three_widget_linked_field_and_multipage_radio_reopen` & `test_legacy_exact_minimum_rect_letter_and_a4`. |
| `AF-author1-3` | Round 1 | Legacy blank `_text_content` integer byte compatibility when `unit == 1.0`. | **Fixed (R1)** | `1918de0` (`form_author.py`). Verified by `test_user_unit_bounds_legacy_text_bytes_and_draft_checkbox_default`. |
| `AF-author1-4` | Round 1 | Rect minimum `-0.05` tolerance tightened to `-1e-4`. | **Fixed (R1)** | `1918de0` (`form_author.py`). Verified by `test_form_author.py` & `test_three_widget_linked_field_and_multipage_radio_reopen` & `test_legacy_exact_minimum_rect_letter_and_a4`. |
| `AF-author1-5` | Round 1 | Radio option geometry / multi-page metadata persistence. | **Fixed (R1 + R2)** | `1918de0`, `c3c0cc9` (`form_author.py:1105` `need_meta`). Verified by `test_three_widget_linked_field_and_multipage_radio_reopen` & `test_legacy_exact_minimum_rect_letter_and_a4`. |
| `AF-author2-1` | Round 1 | `form_author_draft_fill` checkbox `default_value: None` crash. | **Fixed (R1)** | `1918de0` (`form_author.py`). Verified by `test_user_unit_bounds_legacy_text_bytes_and_draft_checkbox_default`. |
| `AF-author2-2` | Round 1 (Re-checked in `df9895e`) | `_verify` reopen value/type assertions including `/DV` and blank `/Ch` `/I == []`. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_author.py:1217` `_verify`). Verified by `test_author_all_six_kinds_metadata_tab_order_and_preservation`. |
| `AF-author2-3` | Round 1 | `_verify` checked only first widget / first radio page. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_author.py:1217`). Verified across `test_form_advanced_author.py`. |
| `AF-author2-4` | Round 1 + Note in `df9895e` | `_verify` `/SigFlags` invariance & non-int `/SigFlags` crash risk. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_author.py:1148` `_sig_flags_safe` refuses non-int `/SigFlags` with `FORM_UNSAFE_DOCUMENT`). Verified by `test_user_unit_0_5_and_10_and_10_01_refusal` & `test_non_int_sigflags_refused_safely`. |
| `AF-author2-5` | Round 1 | Silent `/LedgerCalc` parse exception swallow on merge; stale `tab_order_mode`. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_author.py`). Verified by `test_calc_repair_edge_cases_rounding_drift_dates_currency_and_deep_meta`. |
| `AF-author2-6` | Round 1 | `allow_override: False` protection enforcement (`FORM_PROTECTED_FIELD`). | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified by `test_unit_level_allow_override_false_and_non_numeric_override_refused`. |
| `AF-author2-7` | Round 1 (Re-checked in `df9895e`) | PDF 2.0 `/Tabs /A`, dead `has_custom_tabs`, stale `/Tabs` in explicit mode. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_author.py:791` `_order_page_annots` returns ordered names & strips stale `/Tabs` in explicit mode). Verified in `test_form_advanced_author.py`. |
| `AF-author2-8` | Round 1 | Checkbox minimum stroke width (`0.5` on small boxes). | **Accepted Intentionally** | Preserves scaled checkbox proportions without breaking legacy rendering (`test_form_author.py` & `verify-form-copy-hidden.py` PASS). |

## 3. Fill / Copy Engine Findings (`AF-fill1-1..6`, `AF-fill2-1..7`, `R1-1`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence & Residual Bounds |
|---|---|---|---|---|
| `AF-fill1-1` | Round 1 + Repeated in `df9895e` | `_preflight` missed non-field annot `/AA`/`/A /JS` (direct & shared-indirect) and recursive `/A /Next` JS chains. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_copy.py:134,152` `_preflight` & `_action_has_js`). Verified by `test_preflight_blocks_link_outline_nonfield_aa_and_next_js`. |
| `AF-fill1-2` | Round 1 (Closed in `df9895e`) | Multi-page / ReadOnly radios gated strictly by group metadata rather than global `/LedgerCalc`. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_copy.py:388` `isinstance(meta_fields, dict)`). Verified by `test_three_widget_linked_field_and_multipage_radio_reopen` & `test_legacy_exact_minimum_rect_letter_and_a4`. |
| `AF-fill1-3` | Round 1 (Closed in `df9895e`) | Multi-widget `_text_ap` loop rendered all linked copies. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified by `test_preflight_blocks_link_outline_nonfield_aa_and_next_js`. |
| `AF-fill1-4` | Round 1 | Signature placeholders & `read_only` fields write refusal. | **Enforced (R1)** | `form_copy.py` (`FORM_PROTECTED_FIELD`). Verified by `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock`. |
| `AF-fill1-5` | Round 1 | `/CO` entries validated against `field_tree_objgens`. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified in `test_form_advanced_copy.py`. |
| `AF-fill1-6` | Round 1 (Re-checked in `df9895e`) | `description` / `_rect` double call / `as exc` cleanup. | **Benign / Nonmaterial** | Intentional metadata behavior; verified across MCP/Pytest suites. |
| `AF-fill2-1` | Round 1 | Direct edit to calculated field refused with `FORM_PROTECTED_FIELD`. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified by `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock`. |
| `AF-fill2-2` | Round 1 | `overrides` / `form_calc_preview` blocked on `read_only`, `signature`, non-calculated, `allow_override=False`. | **Fixed (R1 + R2)** | `1918de0`, `6eff987` (`form_copy.py`). Verified by `test_unit_level_allow_override_false_and_non_numeric_override_refused`. |
| `AF-fill2-3` | Round 1 | `form_calc_preview` shared `_sha()`, 24-change cap, duplicate-field refusal. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified in `test_form_advanced_copy.py`. |
| `AF-fill2-4` | Round 1 | `_verify_visual_changes` refused missing radio targets. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified in `test_form_radio_copy.py`. |
| `AF-fill2-5` | Round 1 | Checkbox `"1"`/`"0"` calc inputs passed cleanly. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified in `test_form_advanced_copy.py`. |
| `AF-fill2-6` | Round 1 | Same-page multi-widget `widget_boxes` merged without collision. | **Fixed (R1)** | `1918de0` (`form_copy.py`). Verified in `test_preflight_blocks_link_outline_nonfield_aa_and_next_js`. |
| `AF-fill2-7` | Round 1 (Re-checked in `df9895e`) | Persist `/LedgerCalc` only when calculations/saved_c_action exist + emit `format`/`date_format`. | **Fixed (R1 + R2)** | `1918de0`, `b72e1a9` (`form_copy.py`). Verified in `test_form_advanced_copy.py`. |
| `R1-1` | **New in `df9895e` (Material)** | `override -> reset_overrides` stripped allowlisted `/AA /C` permanently instead of restoring it. | **Fixed (R2)** | `b72e1a9` (`form_copy.py:1581-1671` `saved_c_action` saved in `/LedgerCalc`, empty `/AA` dropped, byte-identical `/AA /C` restored on `reset_overrides`). Verified by `test_override_and_reset_restores_aa_c_byte_identically`. |

## 4. IPC & Shared Schema Findings (`AF-ipc-1..8`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence & Residual Bounds |
|---|---|---|---|---|
| `AF-ipc-1` | Round 1 | `formCopy:calcPreview` bound via `batchPlan` + `source_sha256`. | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/main/form-copy.ts:151,197` `batchPlan` + `verifyOverridesInReply`). Verified in `verify-forms-contracts.mjs`. |
| `AF-ipc-2` | Round 1 + Repeated in `df9895e` | Percent `scaled / 100n` truncated sub-basis-point values (`1.005000000001%` vs Python Decimal). | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/shared/form-copy.ts:16,187` `SCALE_FRAC = 14`, `MAX_INPUT_FRAC = 12`, `valuesMatchFormRequest`). Verified against live Python Decimal across all 6 modes/ties in `verify-forms-contracts.mjs`. |
| `AF-ipc-3` | Round 1 (Re-checked in `df9895e`) | `overrides`/`reset_overrides`/`draft_values` bounded + disjoint + unknown keys rejected. | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/shared/form-author.ts:256`, `app/src/main/form-copy.ts:151,197`). Verified in `verify-forms-contracts.mjs`. |
| `AF-ipc-4` | Round 1 | `nativeBatch` rejected bogus `preview_field_id`. | **Fixed (R1)** | `1c66296` (`app/src/main/form-copy.ts`). Verified in `verify-forms-contracts.mjs`. |
| `AF-ipc-5` | Round 1 | Added deterministic contract unit suite covering all IPC invariants. | **Fixed (R1 + R2)** | `38101be`, `6eff987` (`app/scripts/verify-forms-contracts.mjs` PASS). |
| `AF-ipc-6` | Round 1 (Re-checked in `df9895e`) | Tightened `FORMAT_ENGINE_DEFAULTS`, `calcEngineDefaultsFor`, `optionEngineDefaultsFor`, `tab_order_mode` binding. | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/main/form-author.ts:166,260,278`). Verified in `verify-forms-contracts.mjs`. |
| `AF-ipc-7` | Round 1 | Bounded `formAuthor:draftFill` reply arrays (`evaluated`, `calculation_order`). | **Fixed (R1)** | `1c66296` (`app/src/shared/form-author.ts`). Verified in `verify-forms-contracts.mjs`. |
| `AF-ipc-8` | Round 1 | Added `FORM_PROTECTED_FIELD` error mapping & multi-page radio `min(1)` docs. | **Fixed (R1)** | `1c66296` (`app/src/main/form-copy.ts`, `shared/form-author.ts`). Verified in `verify-form-copy-ipc.mjs`. |

## 5. MCP / Agent Findings (`AF-agent-1..9`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence & Residual Bounds |
|---|---|---|---|---|
| `AF-agent-1` | Round 1 | Pytest coverage across 5 new kinds, `FORM_CALC_*`, overrides/reset, save/reopen. | **Fixed (R1 + R2); extended in third pass** | At `6eff987`: `test_form_calc.py` (15), `test_form_advanced_author.py` (12), `test_form_advanced_copy.py` (7), `verify-advanced-forms-mcp.mjs`. Third pass (`669c5f4`, `9631d90`): `verifyOverrideReplies` checks every recalculated row against authoritative listed field definitions; direct guard tests in `verify-forms-contracts.mjs` (`Overrides & resets (AF-agent-1)`, `FM3-1`). Node `verify-forms-contracts.mjs` and real public MCP checks passed at `9631d90`; these are not pytest and are not part of the `215 passed` pytest total. |
| `AF-agent-2` | Round 1 | Kind-specific `superRefine` checks across MCP & shared authoring schemas. | **Fixed (R1)** | `1c66296` (`app/src/mcp/form-author.ts`, `shared/form-author.ts`). Verified in `verify-advanced-forms-mcp.mjs`. |
| `AF-agent-3` | Round 1 | MCP `formOverridesSchema` & `resetOverrides` bounds/disjointness + `'signature'` exclusion. | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/mcp/form-copy.ts`). Verified in `verify-advanced-forms-mcp.mjs`. |
| `AF-agent-4` | Round 1 + Repeated in `df9895e` | Same-length swapped `options`/`widgets` accepted; `JSON.stringify` order sensitivity; `tabOrderMode` + `FORM_OUTPUT_EXISTS` mapping. | **Fixed (R1 + R2)** | `1c66296`, `776abfb`, `c3c0cc9` (`app/src/mcp/form-author.ts:14,212,396`, `app/src/mcp/form-copy.ts:220`). Element-wise `options`/`widgets` + `1e-6` rect tolerance + `deepEqualNormalized` verified in `verify-forms-contracts.mjs` & `verify-advanced-forms-mcp.mjs`. |
| `AF-agent-5` | Round 1 | MCP tool descriptions aligned in `app/src/mcp/server.ts`. | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/mcp/server.ts:1476,1510,1548,2822,2870,2914,2985,3028`). |
| `AF-agent-6` | Round 1 | `form_calc_preview` / `form_batch_*` `source_sha256` & independent metadata binding. | **Fixed (R1 + R2)** | `1c66296`, `776abfb` (`app/src/mcp/server.ts:2822` `collectIndependentFormMeta`). Verified in `verify-advanced-forms-mcp.mjs`. |
| `AF-agent-7` | Round 1 | Non-empty batch/override/reset check inside `formBatchMatchesRequest`. | **Fixed (R1)** | `1c66296` (`app/src/mcp/form-copy.ts`). Verified in `verify-advanced-forms-mcp.mjs`. |
| `AF-agent-8` | Round 1 | Strict BigInt + calendar normalization & `dateFormat` pass-through in MCP/shared. | **Fixed (R1 + R2); extended in third pass** | `1c66296`, `776abfb` (`app/src/shared/form-copy.ts:187`). Third pass: `formBatchMatchesRequest` treats listed `format`/`date_format` as authoritative and refuses reply-injected specs (`verify-forms-contracts.mjs` `Dates` section). Verified in `verify-forms-contracts.mjs` & `verify-advanced-forms-mcp.mjs`; contracts passed at `9631d90`. |
| `AF-agent-9` | **New in `df9895e`** | Unsafe `{sourceSha256}` cast on `form_calc_preview` result in `app/src/mcp/server.ts`. | **Fixed (R2)** | `776abfb` (`app/src/mcp/form-copy.ts:181` typed `PublicFormCalcPreview`; `app/src/mcp/server.ts:2822`). Typecheck PASS. |

## 6. Desktop Renderer UI Findings (`AF-fillUI-1..6`, `AF-createUI1-1..7`, `AF-createUI2-1..9`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence |
|---|---|---|---|---|
| `AF-fillUI-1` | Round 1 | `jumpTargetName` state reset on `changePage` error/close. | **Fixed (R1)** | `aef3062` (`FormCopyWorkspace.tsx`). |
| `AF-fillUI-2` | Round 1 | Jump queue matched `page_index` alongside `field_id`. | **Fixed (R1)** | `aef3062` (`FormCopyWorkspace.tsx`). |
| `AF-fillUI-3` | Round 1 | Reset `overrideInput` on focus & hid direct edit on calc fields. | **Fixed (R1)** | `aef3062` (`FormCopyWorkspace.tsx:70,584`). |
| `AF-fillUI-4` | Round 1 | `calcPreview` SHA-256, pending, and generation guards. | **Fixed (R1)** | `aef3062` (`FormCopyWorkspace.tsx`). |
| `AF-fillUI-5` | Round 1 | Override numeric placeholder & helper hint (`FormCopyWorkspace.tsx`). | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormCopyWorkspace.tsx:584`). |
| `AF-fillUI-6` | Round 1 | Bounded cross-page `jumpHops <= 24` & preserved race-guard comments. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormCopyWorkspace.tsx:55,194`). |
| `AF-createUI1-1` | Round 1 | StrictMode-safe `pushHistory` outside `setDrafts` using `draftsRef`. | **Fixed (R1)** | `aef3062`, `9d52077` (`FormAuthorWorkspace.tsx`). Verified in `verify-advanced-forms-desktop.py`. |
| `AF-createUI1-2` | Round 1 + Repeated in `df9895e` | `draftTesting` lock could stick hung on error/close/choose. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormAuthorWorkspace.tsx:998,1256` `finally { setDraftTesting(false) }`, reset on `choose`/`makePreview`, included in `working`). Verified in `verify-advanced-forms-desktop.py`. |
| `AF-createUI1-3` | Round 1 | Unset `tab_index` preserved until explicit reorder. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI1-4` | Round 1 | `moveTabOrder` reset `tabMode` to `'explicit'` & guarded `if (locked) return`. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormAuthorWorkspace.tsx:797`). |
| `AF-createUI1-5` | Round 1 | Client `calcDependencies` tokenizer matched `[A-Za-z_][A-Za-z0-9_]*`. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI1-6` | Round 1 | Deferred `beginDrag` `pushHistory` until actual movement. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI1-7` | Round 1 | Radio arrow key option movement & `choice` default options. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-1` | Round 1 | Kind-switch & `planFrom` stripped stale metadata. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-2` | Round 1 | `disabled={locked}` across all authoring controls. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-3` | Round 1 | Integer `0..6` truncation on `Decimals`. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-4` | Round 1 | Tracked `selectedOptIdx` for keyboard arrow positioning. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-5` | Round 1 (Re-checked in `df9895e`) | `duplicateSelected` & `alignSelected` synced `widgets[0]`. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-6` | Round 1 | Synced `autoReadOnly` cleanly when toggling calculations. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-7` | Round 1 (Re-checked in `df9895e`) | `activeRadioOpt` & per-page option focus matched by `page_index`. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormAuthorWorkspace.tsx:1101`). |
| `AF-createUI2-8` | Round 1 | Unitless aspect-ratio arithmetic replacing CSS `px/px`. | **Fixed (R1)** | `aef3062` (`FormAuthorWorkspace.tsx`). |
| `AF-createUI2-9` | Round 1 (Re-checked in `df9895e`) | Tab badges displayed `effectiveTabOrder` matching active `tabMode`. | **Fixed (R1 + R2)** | `aef3062`, `1a34bc3` (`FormAuthorWorkspace.tsx:1126`). |

## 7. Tests, Validation Harness & Documentation Findings (`AF-tests-1..11`, `AF-validation-1..5`, `AF-docs-1..8`)

| ID | Round Status | Summary | Final Disposition | Code / Test Evidence |
|---|---|---|---|---|
| `AF-tests-1` | Round 1 | Expanded hidden Electron E2E (`verify-advanced-forms-desktop.py`) across all 6 kinds, override/reset, & 4-reader oracle. | **Fixed (R1 + R2)** | `38101be`, `6eff987` (`13.250s` PASS). |
| `AF-tests-2` | Round 1 | Asserted source SHA-256 invariance after every apply/refusal in MCP E2E. | **Fixed (R1 + R2)** | `38101be`, `6eff987` (`verify-advanced-forms-mcp.mjs` hashes source PDFs too). |
| `AF-tests-3` | Round 1 | Unified `previewId` contract check in MCP E2E. | **Fixed (R1)** | `38101be`, `1c66296`. |
| `AF-tests-4` | Round 1 | Replaced loose `FORM_*` checks with exact single expected error codes (`FORM_ACCESS_DENIED`, `FORM_OUTPUT_EXISTS`, `FORM_WRITE_FAILED`). | **Fixed (R1 + R2)** | `38101be`, `6eff987` (`verify-advanced-forms-mcp.mjs`). |
| `AF-tests-5` | Round 1 | Added negative override refusal tests (`allow_override: false`, non-calculated, non-numeric) at both pytest and MCP layers. | **Fixed (R1 + R2)** | `test_unit_level_allow_override_false_and_non_numeric_override_refused` & `verify-advanced-forms-mcp.mjs`. |
| `AF-tests-6` | Round 1 | Verified emitted widget `/AA /F`, `/AA /K`, `/AA /C` structurally on authored PDFs. | **Fixed (R1 + R2); extended in third pass** | `test_author_all_six_kinds_metadata_tab_order_and_preservation`, `test_mixed_chain_omits_aa_c_on_upstream_sum` (unit-level only). Third pass adds saved-PDF `/AA` inspection; see Section 8. |
| `AF-tests-7` | Round 1 | Verified rotated `/UserUnit 2` visual rect placement explicitly. | **Fixed (R1)** | `38101be` (`test_form_author.py`). |
| `AF-tests-8` | Round 1 | Added explicit before/after SHA-256 checks in `test_form_advanced_copy.py`. | **Fixed (R1)** | `38101be`. |
| `AF-tests-9` | Round 1 | Non-trivial rounding ties (`1.005`, `0.1+0.2`, `1.005000000001%`) in formulas. | **Fixed (R1 + R2)** | `38101be`, `6eff987` (`test_form_calc.py`). |
| `AF-tests-10` | Round 1 | Clarified plan-binding vs stale-source tests in `verify-advanced-forms-mcp.mjs`. | **Fixed (R1)** | `38101be`. |
| `AF-tests-11` | Round 1 | Standalone `/ByteRange` + `/SigFlags 0` & `/Type /Sig` without `/V` tests + oracle alignment. | **Fixed (R1 + R2)** | `test_refuses_byterange_with_sigflags_zero`, `test_refuses_type_sig_dictionary_without_v` (`6eff987`). |
| `AF-validation-1` | Round 1 | Replaced bare `assert`s, counted portability failures, enforced `-O` failure check (`test_validation_runner_reports_failure_under_minus_O`). | **Fixed (R1 + R2)** | `38101be`, `6eff987` (`tools/forms_validation/run_validation.py`). |
| `AF-validation-2` | Round 1 + Repeated in `df9895e` | `_pdfkit_verify` passed blank `/Ch` and wrong radio kid; weak AP tokenizer. | **Fixed (R1 + R2)** | `6eff987` (`tools/forms_validation/oracle.py` strict `/Ch` export/label + per-kid `buttonWidgetState`/`buttonWidgetStateString` + paren/bracket/hex AP tokenizer + `test_pdfkit_direct_rejects_blank_wrong_choice_wrong_radio_swapped_and_missing`). |
| `AF-validation-3` | Round 1 (Re-checked in `df9895e`) | Real post-author `90°` `binder_rotate_after_author` + clean distinct `10/1/19` counts. | **Fixed (R1 + R2)** | `6eff987` (`run_validation.py`). |
| `AF-validation-4` | Round 1 | Rounding ties separating `half_even` vs `half_up` + `refuse_override_disabled` msg check. | **Fixed (R1 + R2)** | `6eff987` (`generate_corpus.py`, `run_validation.py`). |
| `AF-validation-5` | Round 1 | Independent hand-built `pikepdf` legacy AcroForm + 10 split oracle mutation tests + source SHA check on stale refusal. | **Fixed (R1 + R2)** | `6eff987` (`generate_corpus.py`, `test_oracle_mutations.py`). |
| `AF-docs-1` | Round 1 | Reconciled MCP tool names vs `server.ts` (`1476,1510,1548,2822,2870,2914,2985,3028`) & noted `formAuthor:draftFill` Desktop-only. | **Fixed (R1 + R2)** | `BASELINE-AND-CONTRACTS.md`, `WALKTHROUGH.md`, `REVIEW-BRIEF.md`. |
| `AF-docs-2` | Round 1 + Repeated in `df9895e` + Reopened in third pass | Honest `/AA` table (Acrobat binary-float drift, mixed-chain `/AA /C` omission, "emitted scripts inspected structurally; Acrobat runtime `NOT_RUN`"). The R2 text still claimed exact Acrobat semantics and no stale chains. | **Revised in third pass (`669c5f4`, `9631d90`); pending independent final signoff** | See Section 8 and `LIMITATIONS-AND-INTEROP.md`. |
| `AF-docs-3` | Round 1 + Repeated in `df9895e` | Exact word-for-word Unified Safety Refusal Predicate placed identically in `BASELINE-AND-CONTRACTS.md` & `LIMITATIONS-AND-INTEROP.md` citing standalone `/ByteRange`/`/Type /Sig`/non-field JS tests. | **Fixed (R1 + R2)** | `BASELINE-AND-CONTRACTS.md`, `LIMITATIONS-AND-INTEROP.md`. |
| `AF-docs-4` | Round 1 + Repeated in `df9895e` | Untruncated test names, exact per-file pytest counts summing to `202`, and complete `saved_c_action` Reset Override semantics. | **Fixed (R1 + R2)** | `REVIEW-BRIEF.md`. |
| `AF-docs-5` | Round 1 | Separate post-`6eff987` timings reported verbatim from raw `logs/*`. | **Fixed (R1 + R2)** | `REVIEW-BRIEF.md`, `/tmp/ledgerpdf-gemini-forms-second-pass-report.tar.gz`. |
| `AF-docs-6` | Round 1 (Re-checked in `df9895e`) | Explicit accepted numeric formatting tokens (`$`, `,`, `(...)`, `%`, `+`/`-`, trailing `-`), `10^14` percent scaling, and strict `engineFieldsMatch` defaults documented. | **Fixed (R1 + R2)** | `DEFECTS.md`. |
| `AF-docs-7` | Round 1 | Zero-padded canonical date input rule & single-digit refusal documented. | **Fixed (R1)** | `WALKTHROUGH.md`. |
| `AF-docs-8` | Round 1 | Local `/tmp` paths & raw logs labeled local-only outside Git. | **Fixed (R1 + R2)** | `LIMITATIONS-AND-INTEROP.md`, `REVIEW-BRIEF.md`. |

## 8. Third-Pass Repair (`669c5f4`, `9631d90`; Pending Independent Final Signoff)

Authorized by Scott as a focused repair beyond round two. Scope: engine calculation and authoring (`form_calc.py`, `form_author.py`) with tests, MCP reply guards (`app/src/mcp/form-copy.ts`) with contract tests, and `docs/advanced-forms/*`, committed with agent changes in `669c5f4` and `9631d90`. The coordinator verified QA base `9631d90` (`215 passed, 1 warning` pytest; typecheck, MCP rebuild, Node contracts and real public MCP checks passed; hidden desktop E2E and `-O` corpus multi-reader validation re-run with the results above). Acrobat was not run. No self-approval, merge or full parity is claimed.

| ID | Summary | Disposition | Code / Test Evidence (Passed at `9631d90`) |
|---|---|---|---|
| `AF-calc-12` | `has_ledger_only_downstream` suppressed only one level of upstream `/AA /C`; deeper sums kept recalculating externally while LedgerPDF-only totals stayed stale. Eligibility and emission used two separately written predicates. | **Fixed; pending final signoff** | `form_calc.py` `external_calc_action_fields` computes a fixpoint over normalized dependencies (upstream and downstream, any depth). `_external_sum_script` is the single local predicate for both eligibility and emission. `build_allowlisted_actions` emits `/C` only for explicit `has_ledger_only_dependents=False`. Tests: `test_omitted_or_non_false_suppression_input_fails_closed`, `test_external_calc_eligibility_transitive_closure_branching_and_unrelated_control`, `test_saved_pdf_aa_c_transitive_closure_branching_unrelated_and_unsafe_arithmetic`. |
| author `NEW-1` | `form_author.py` built its own eligibility list (allowed `product`, ignored names and formats) that could disagree with emission. It also called `parse_ledger_calc_metadata` without importing it, so merging into an existing `/LedgerCalc` raised `NameError`. | **Fixed; pending final signoff** | `form_author.py` `_build` now calls `external_calc_action_fields` with each row's saved value and passes `overridden=False` and `has_ledger_only_dependents=name not in eligible`; references outside the plan fail closed. Missing import added. No permanent test covers the merge path. **Supplemental one-off:** on separate head `c450a0e`, an existing LedgerCalc merge probe created currency field A, added currency field B in a new copy, and verified both entries and A unchanged. |
| `AF-calc-13` | External binary64 arithmetic could display different totals from LedgerPDF `Decimal` (products and ties, finer input grids, values near `2^53`). | **Fixed for authoring; external runtime unverified** | `/AA /C` limited to `sum` with an emitted number or currency total format, inputs on the same or coarser display grid, distinct script-safe names, and `n × sum(abs(inputs)) × 10^d ≤ 2^50` on saved values. `product` never emitted. Tests: `test_unsafe_arithmetic_options_names_and_formats_never_emit_c`, `test_external_calc_eligibility_input_grid_magnitude_and_fail_closed`, `test_saved_aa_c_gate_on_rotated_and_user_unit_pages_with_defaults`. Values typed later in an external reader are not bounded. |
| `FM3-1` | MCP reply guard validated recalculated rows only for requested override/reset targets. | **Fixed; pending final signoff** | `app/src/mcp/form-copy.ts` `verifyOverrideReplies` checks every row against authoritative listed field definitions (calculated text kind, id, stored value, listed page, override lock); unrequested overrides refused unless already saved and unlocked. Direct guard and recalculation checks in `verify-forms-contracts.mjs` `FM3-1` section. |
| `FM3-2` | MCP guard did not itself refuse direct changes to read-only or calculated fields. | **Fixed; pending final signoff** | `isProtectedTarget` in `formBatchMatchesRequest` and `formFillMatchesMeta` refuses read-only, calculated and signature targets, with an editable control. Direct guard tests in `verify-forms-contracts.mjs` `FM3-2` and `Single-field fill guard` sections. |
| `AF-docs-2` | Docs claimed exact Acrobat parity and no stale chains; percent stored-value semantics, signed and rotated bounds, and test names were inaccurate. | **Revised; pending final signoff** | `LIMITATIONS-AND-INTEROP.md` rewritten. Incorrect test names in this ledger, `REVIEW-BRIEF.md`, and `DEFECTS.md` corrected to the functions that exist. Overflow bound corrected from `10^18` to about `10^15`. |

`test_allowlisted_aa_validation` now passes `has_ledger_only_dependents=False` explicitly so it still exercises the `allow_override` and `constant` gates and the `{"F", "K", "C"}` emission case. Its acceptance criteria are unchanged.

## Remaining Limitations (`Open Env Boundaries`)
1. **Adobe Acrobat DC Runtime Execution (`acrobat: NOT_RUN`):** Local Acrobat installation is intentionally not launched to avoid GUI/licensing side effects; external interactive `/AA` JavaScript recalculation was inspected structurally rather than executed in Acrobat. External arithmetic and display bounds are design bounds, not measured results.
2. **Windows x64 Native Host Run:** Pure-Python `WindowsPurePath` filename syntax checks ran on macOS (`windows_pure_path_syntax_only: PASS`); full Windows native binary execution awaits Windows runner CI.
3. **Third pass pending independent final signoff:** Section 8 tests passed at `9631d90`, where hidden desktop E2E and `-O` corpus multi-reader validation were also re-run (Acrobat `NOT_RUN`). Timings and reader versions remain scoped to `6eff987`. The `c450a0e` merge probe is a one-off, not permanent coverage.
