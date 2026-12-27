# Limitations and Interoperability: Advanced Fillable Forms (`FORM-04` and `FORM-05`)

## Status of This Revision

- **Third-pass repair (`AF-calc-12`, `AF-calc-13`, author `NEW-1`, `AF-agent-1/8`, `FM3-1`, `FM3-2`, `AF-docs-2`):** committed with agent changes in `669c5f4` and `9631d90`. Not self-approved; independent final signoff is pending. No merge or full Acrobat parity is claimed.
- **Tests:** the coordinator ran `python -m pytest engine/tests/test_form_*.py tools/forms_validation/test_oracle_mutations.py` on QA base `9631d90` and on `c324b12` (`215 passed, 1 warning` each), including the tests listed in [External Calculation Gate Tests](#external-calculation-gate-tests). The 215 are 202 baseline at `691d744`, 9 engine cases added up to `c450a0e`, and 4 oracle tests added at `9631d90` (rotation after authoring, authored rotation, radio export, checkbox state). Node `verify-forms-contracts.mjs` and real public MCP checks passed separately at `9631d90`.
- **Hidden desktop E2E, re-run at `9631d90`:** three private processes, zero activations and zero visible windows; near-tie `1.01%`, exact half-even tie `1.00%`; four negative controls refused.
- **Corpus multi-reader validation, re-run at `9631d90` under `python -O`:** 10 actual edits, 1 inspection, 19 expected refusals, zero failures. `pypdf`, PDFium (`pypdfium2`), Poppler and Apple PDFKit each ran 10 checks. Acrobat `NOT_RUN`. Reader versions, check levels and scope notes in the matrix below are from the second-pass run after `6eff987`.

## Reader Interoperability Matrix (Second-Pass Detail; Counts Re-Run at `9631d90`)

The second pass reported these results for the **10** actual-edit cases in the synthetic corpus (local-only `results.json`, `schema_version: 2`, run under `python -O`), plus hidden desktop and MCP end-to-end outputs. The `9631d90` re-run produced the same per-reader counts, with Acrobat again `NOT_RUN`:

| Reader / Engine | Check Level (`results.json`) | Reported Status | Scope and Explicit Boundaries |
|---|---|---|---|
| `pypdf` (`7.3.1`) | `structure_and_values` | **PASS (10/10)** | Raw PDF dictionaries (`/AcroForm`, `/Fields`, `/V`, `/DV`, `/TU`, `/Ff`, `/Opt`, `/MK`, `/Tabs`, `/CO`, `/AA`, `/LedgerCalc`), decoded field values, and unsigned signature placeholder `/SigFlags`. Does **not** execute `/AA` JavaScript. |
| `pypdfium2` (`5.12.1`) | `render_and_pixel_diff` | **PASS (10/10)** | Renders `0`/`90`/`180`/`270` rotations (including post-author `90°` binder rotation), non-zero `CropBox`, and `/UserUnit`; checks non-blank appearances and pixel invariance outside authored or edited widgets. Does **not** execute `/AA` JavaScript. |
| Poppler (`pdfinfo`, `pdftoppm`, `pdftotext`) | `info_and_render_smoke` | **PASS (10/10)** | Structural metadata, rasterization, and appearance smoke check. Does **not** execute `/AA` JavaScript. |
| Apple PDFKit / Quartz (`PyObjC 12.2.1`) | `widget_values` | **PASS (10/10)** | Annotation counts, `widgetStringValue`, `/Btn` kid states, and non-blank `/Ch` export and label match. Static saved values only. Does **not** verify interactive recalculation. |
| Adobe Acrobat DC | GUI / interactive JavaScript execution | **NOT_RUN (10/10)** | Not launched (no safe headless path without GUI or licensing side effects). Emitted `/AA` scripts are inspected structurally only. No external reader has executed any emitted `/AA` script. |

## External Reader Arithmetic and Display Bounds (`AF-docs-2`)

LedgerPDF evaluates every formula locally with Python `Decimal` (28-digit `localcontext`, bounded AST, no JavaScript runtime). **LedgerPDF does not claim that Acrobat or any other external reader reproduces its results.** External readers that run `AF*` scripts compute in IEEE-754 binary64, which differs from `Decimal` on:

- **Binary rounding:** `0.1 + 0.2` is `0.30000000000000004` in binary64. Decimal ties round differently: `0.5 × 2.01` is exactly `1.005` in `Decimal` (half-up `1.01`), but the binary64 product is `1.00499999999999989…` (rounds to `1.00`).
- **Safe integer precision:** binary64 represents integers exactly only up to `2^53` (`9,007,199,254,740,992`). Scaled values near that limit lose cents.
- **Input precision:** LedgerPDF quantizes stored inputs to the field's display decimals. External keystroke scripts (`AFNumber_Keystroke`) accept extra fractional digits and keep them. `1.004` typed into a 2-decimal field counts as `1.00` in LedgerPDF and `1.004` in an external sum.

### What LedgerPDF Saves

- **`/AP`** shows LedgerPDF's `Decimal` result formatted (for example `$1,250.00`, `($1,250.00)`, `21.50%`). **`/V` and `/DV`** hold the same number in plain text (`1250`, `-1250`, `0.215`) when the box carries `AFNumber_*` or `AFPercent_*` actions, and the formatted text otherwise.
- **Forms saved by 0.3.6 and earlier** hold formatted text in `/V`. LedgerPDF still opens them, but Acrobat reads `$1,250.00` as not a number, so editing an amount there stops with an error. A box is saved the new way when its value next changes in LedgerPDF.
- **`/AcroForm /LedgerCalc`** holds the declarative format and calculation specs. It is unchanged by `/AA` gating: suppressed calculations keep their full metadata.
- **Checked in Acrobat 26.003 (macOS), 2026-12-24** with `tools/delivery_validation/verify_acrobat_forms.py`: every field kind filled in either program opens in the other, a signature box can be signed there, and the boxes labeled "Acrobat & LedgerPDF" on the four sample forms show the same results. No other reader has been checked.
- **LedgerPDF re-evaluates in `Decimal`.** When it next recalculates the form, it evaluates from stored inputs rather than trusting an externally computed total. Pre-existing binary-float `/V` text (for example `0.30000000000000004`) is accepted on reopen via `allow_extra_frac=True` and quantized to the field format (`test_acrobat_binary_float_stored_value_quantized_on_reopen`).

### Display Actions (`/AA /F`, `/AA /K`)

| Format | Emitted | External Display Bound |
|---|---|---|
| `number` / `currency`, `rounding: "half_up"`, `negative_style` `minus` or `parens` | `AFNumber_Format` + `AFNumber_Keystroke` | LedgerPDF-saved values already sit on the display grid. Values typed in an external reader with more fractional digits are rounded by that reader in binary64 (`1.005` may display as `1.00` where LedgerPDF shows `1.01`). Checked in Acrobat 26.003: `1.005`, `2.675` and `10.005%` display as `1.01`, `2.68` and `10.01%`, the same as LedgerPDF, and `-0.004` displays as `($0.00)`, which LedgerPDF accepts. Other readers are unverified. |
| `percent`, `half_up`, `minus` | `AFPercent_Format` + `AFPercent_Keystroke` | Adobe documents `AFPercent_*` as treating the field value as a fraction and multiplying by 100. LedgerPDF stores the fraction (`0.215`). |
| Numeric dates `YYYY-MM-DD`, `MM/DD/YYYY`, `DD/MM/YYYY` | `AFDate_FormatEx` + `AFDate_KeystrokeEx` | Fixed zero-padded mask. Unverified in any external reader. |
| `trailing_minus`, `rounding` other than `half_up`, `parens` on percent, `MMM DD, YYYY` | **None** | LedgerPDF writes `/V` and `/AP` only. |

### Calculation Action (`/AA /C` + `/CO`)

LedgerPDF emits `AFSimple_Calculate("SUM", …)` only when **all** of the following hold. One shared field-local predicate (`_external_sum_script`) is used both to decide eligibility and to emit, and one graph pass (`external_calc_action_fields`) decides the form-wide result, so eligibility and emission cannot drift apart.

1. **Operation:** `op == "sum"`. `product` is **never** emitted (with or without `constant`); binary products add fractional digits and create half-up ties.
2. **Options:** `allow_override == False`, not overridden, `blank_mode == "zero"`, `rounding == "half_up"`, no explicit `decimals`, no `constant`.
3. **Total format:** `number` or `currency` with emitted `AFNumber_*` actions (`half_up`, `minus` or `parens`).
4. **Referenced fields:** every reference is a `text` field in the same authoring plan with an emitted `number` or `currency` format whose `decimals` do not exceed the total's. References to pre-existing PDF fields, or to percent, unformatted, date, checkbox, radio, dropdown, or signature fields, fail closed.
5. **Names:** every referenced name matches `[A-Za-z0-9_ -]{1,120}` and appears once. Names with other characters (for example `Line #1`) make the calculation LedgerPDF-only.
6. **Magnitude (`AF-calc-13`):** for the values being saved, `n × Σ|inputs| × 10^decimals ≤ 2^50` (`EXTERNAL_SUM_SCALED_LIMIT`). This is an analytic first-order bound (binary64 error stays under half a display unit while the product is below `2^52`, so `2^50` leaves a 4x margin). It is not an external runtime test.
7. **Transitive closure (`AF-calc-12`):** a calculation loses `/AA /C` when any calculation it depends on, or any calculation that depends on it, is ineligible, at any depth. In `a, b → s1 = sum → s2 = sum → s3 = sum → f = formula`, none of `s1`, `s2`, `s3` gets `/AA /C`. The second-pass rule suppressed only `s3`. Unrelated sums, including sums that share plain inputs with a LedgerPDF-only calculation, keep `/AA /C`.
8. **Fail closed:** `build_allowlisted_actions` emits `/C` only when the caller passes `has_ledger_only_dependents=False` explicitly. Omitting it (`None`) or passing anything else emits no `/C`. Duplicate names, cycles, malformed specs, or unparseable saved values remove eligibility.

**Supported external inputs.** Even when `/AA /C` is emitted, external results are expected to agree with LedgerPDF only for inputs typed with no more fractional digits than the input field's display decimals and within the magnitude bound above. External readers enforce neither. These are design bounds, not measured results.

**Mixed chains in external readers.** When an external reader edits an input that feeds a LedgerPDF-only calculation, that calculation and its suppressed chain keep the last LedgerPDF-saved values until LedgerPDF recalculates. Sums still carrying `/AA /C` that share the edited input update in the external reader. Suppression prevents a partially recalculated chain; it does not keep LedgerPDF-only totals current outside LedgerPDF.

### Existing Documents, Fill and Copy

- The third-pass `/AA /C` gate changes authoring only (`form_author.py`, `form_calc.py`). Its separate MCP reply guard changes (`FM3-1`, `FM3-2`) do not alter engine fill or copy.
- Fill and copy (`form_copy.py`) never generate new `/AA /C`. On override they strip `/AA /C` and store it as `saved_c_action` in `/LedgerCalc`. On `reset_overrides` they restore the saved script if it still matches the script allowlist (`test_override_and_reset_restores_aa_c_byte_identically`). Fill does not re-run the authoring eligibility graph or the magnitude bound.
- If another program saves an active manual override with more decimal places than its format shows, fill, calculation preview and save refuse the form until each such override is explicitly replaced or reset (`test_override_with_hidden_digits_refuses_other_edits`).
- PDFs authored before this patch may carry `/AA /C` on fields this patch would now suppress (products, upstream sums more than one level from a LedgerPDF-only calculation). They are not rewritten.

### External Calculation Gate Tests

Added in the third pass (passed in the `9631d90` run; see status above):

- `engine/tests/test_form_calc.py`: `test_omitted_or_non_false_suppression_input_fails_closed`, `test_unsafe_arithmetic_options_names_and_formats_never_emit_c`, `test_external_calc_eligibility_transitive_closure_branching_and_unrelated_control`, `test_external_calc_eligibility_input_grid_magnitude_and_fail_closed`.
- `engine/tests/test_form_advanced_author.py` (saved-PDF `/AA` inspection with `pikepdf`): `test_saved_pdf_aa_c_transitive_closure_branching_unrelated_and_unsafe_arithmetic` (sum → sum → sum → formula, branching, unrelated control, product, oversized values, `/CO`, `/V`, `/DV`, `/LedgerCalc`), and `test_saved_aa_c_gate_on_rotated_and_user_unit_pages_with_defaults` (rotation and `/UserUnit` pairs `(0, 1)`, `(90, 2)`, `(180, 1)`, `(270, 0.5)`).

Existing tests updated to pass the now-required suppression input explicitly, with unchanged acceptance criteria: `test_allowlisted_aa_validation`. Unchanged and still applicable: `test_mixed_chain_omits_aa_c_on_upstream_sum`, `test_author_all_six_kinds_metadata_tab_order_and_preservation`, `test_override_and_reset_restores_aa_c_byte_identically`.

## Signed and Rotated Page Support Bounds

- **Signatures:** LedgerPDF authors only blank, unsigned `/FT /Sig` placeholders. It never signs, never writes `/V`, `/ByteRange`, or `/SigFlags` on a placeholder, and refuses signed or certified sources under the predicate below. No cryptographic signature validity is claimed.
- **Rotation and units:** authoring supports `/Rotate` `0`, `90`, `180`, `270` (other angles refused with `FORM_UNSUPPORTED_PAGE`), non-zero `CropBox`, and `/UserUnit` greater than `0` and at most `10`. Widgets carry `/MK /R` equal to the page rotation, and appearance streams use `appearance_matrix` to stay upright.
- **Coverage:** `test_all_rotations_with_cropbox_and_all_field_kinds`, `test_user_unit_bounds_legacy_text_bytes_and_draft_checkbox_default`, `test_user_unit_0_5_and_10_and_10_01_refusal`, and the new `test_saved_aa_c_gate_on_rotated_and_user_unit_pages_with_defaults`. External rendering of rotated widgets was checked only by `pypdfium2`, Poppler, and PDFKit in the second pass. Acrobat was not run.

## Security and Unified Refusal Boundaries (`AF-docs-3`)

Across both authoring (`engine/workpaper_engine/form_author.py`) and copy/fill (`engine/workpaper_engine/form_copy.py`), LedgerPDF enforces one fail-closed refusal policy with no source or output mutation:

- **Unified Safety Refusal Predicate (`FORM_UNSAFE_DOCUMENT`, Fail-Closed, Zero Mutation):**
  Both authoring (`engine/workpaper_engine/form_author.py`) and copy/fill (`engine/workpaper_engine/form_copy.py`) refuse the source document without mutating source or writing output when **any** of the following holds:
  1. Encrypted PDF (`reader.is_encrypted`).
  2. Active signature or tamper-risk structure matching **any** of: `/ByteRange` anywhere in document objects (even when `/SigFlags == 0`), **any** `/Type /Sig` dictionary unconditionally (with or without `/V`), non-integer `/SigFlags` or `/SigFlags > 0`, or document/MDP `/Perms` locks. (Unsigned blank `/FT /Sig` placeholder fields have `/Type /Annot` with `/Subtype /Widget` and no `/Type /Sig`, `/V`, `/SV`, `/Lock`, `/ByteRange`, or `/SigFlags`.)
  3. Unsupported interactive/layer structures: dynamic `/XFA`, `/NeedAppearances`, optional content layers (`/OCProperties` / `/OC`), or private working binder / `session_store` documents.
  4. Untrusted JavaScript or action dictionaries outside LedgerPDF's verified allowlist: any `/OpenAction`, `/Names /JavaScript`, `/Outlines` `/A` `/JS`, non-field annotation `/AA` or `/A` `/JS` (including `/Link` and shared-indirect targets), recursive `/A /Next` JS chains, or `/JS`/`/JavaScript` unreachable from `AcroForm /Fields /AA`.
  5. Malformed, cyclic-beyond-spec, deeply nested, or oversized (> 65,536 UTF-8 bytes) `/LedgerCalc` metadata or `/CO` references outside valid `field_tree_objgens`.
  Verified by `test_refuses_byterange_with_sigflags_zero`, `test_refuses_type_sig_dictionary_without_v`, `test_preflight_blocks_link_outline_nonfield_aa_and_next_js` (`engine/tests/test_form_advanced_copy.py`), and `test_unsafe_documents_are_refused_without_mutation` (`engine/tests/test_form_author.py`).

- **Protected and Invalid Field Operations:**
  - Blank signature placeholders (`kind: "signature"`), `read_only` fields (`Ff & 1`), and direct edits to calculated fields raise `FORM_PROTECTED_FIELD`; only explicit valid `overrides` on `allow_override=True` fields are permitted.
  - Malformed formulas, cyclic dependencies, unknown field references, division by zero, overflow (magnitude above `999,999,999,999,999.999999`, about `10^15`), more than 12 input fractional digits, invalid or non-zero-padded dates, and wrong option or kind inputs fail closed without writing output.

- **Zero New External Dependencies:**
  - No npm or PyPI dependencies were added. `app/package.json`, `app/package-lock.json`, `app/scripts/build-engine.mjs`, and `engine/requirements.lock` are unchanged from `e5a530ef19abf3fce231345e496b9525f4e52932`.

## Remaining Environment Boundaries

- **Adobe Acrobat DC and other JavaScript-capable readers:** not executed (`acrobat: NOT_RUN`). Every external arithmetic and display statement above is a design bound, not a measured result.
- **Windows host CI:** pure-Python `WindowsPurePath` filename syntax checks ran on macOS (`windows_pure_path_syntax_only: PASS`); native Windows x64 execution requires running the reproduction suite on a Windows host.
- **Outside-Git artifact paths:** corpus packages, bundle and patch files, raw command logs, and `results.json` under local `/tmp/ledgerpdf-gemini-forms-second-pass*` paths are local verification outputs outside the Git tree.
