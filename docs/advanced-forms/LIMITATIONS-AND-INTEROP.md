# Limitations & Interoperability — Advanced Fillable Forms (`FORM-04` & `FORM-05`)

## Reader Interoperability Matrix

Verified across all **10** unique actual-edit cases in the deduplicated synthetic corpus (local-only verification output `results.json` with `schema_version: 2`, executed under `python -O`) plus hidden desktop and MCP end-to-end outputs:

| Reader / Engine | Exact Check Level (`results.json`) | Status | Scope Verified & Explicit Boundaries |
|---|---|---|---|
| `pypdf` (`7.3.1`) | `structure_and_values` | **PASS (10/10)** | Verifies raw PDF dictionaries (`/AcroForm`, `/Fields`, `/V`, `/DV`, `/TU`, `/Ff`, `/Opt`, `/MK`, `/Tabs`, `/CO`, `/AA`, `/LedgerCalc`), decoded field values, and unsigned signature placeholder `/SigFlags`. Does **not** execute `/AA` JavaScript. |
| `pypdfium2` (`5.12.1`) | `render_and_pixel_diff` | **PASS (10/10)** | Renders pages across `0`/`90`/`180`/`270` rotations (including post-author `90°` binder rotation), non-zero `CropBox`, and `/UserUnit`, verifying non-blank appearances and pixel invariance outside authored/edited widgets. Does **not** execute `/AA` JavaScript. |
| Poppler (`pdfinfo`, `pdftoppm`, `pdftotext`) | `info_and_render_smoke` | **PASS (10/10)** | Independent C++ structural metadata, page rasterization, and appearance smoke check. Does **not** execute `/AA` JavaScript. |
| Apple PDFKit / Quartz (`PyObjC 12.2.1`) | `widget_values` | **PASS (10/10)** | Verifies macOS `PDFDocument` annotation counts, widget `widgetStringValue`, `/Btn` per-kid `buttonWidgetState` + `buttonWidgetStateString`, and strict non-blank `/Ch` export/label match. Checks saved static values/widgets only — does **not** verify interactive macOS Preview JavaScript recalculation. |
| Adobe Acrobat DC | GUI / interactive JavaScript execution | **NOT_RUN (10/10)** | Installed locally on macOS, but excluded from automation because no safe headless CLI exists without GUI launch or Adobe licensing/activation side effects. Emitted `/AA` scripts are inspected structurally (`test_allowlisted_aa_validation`, `test_author_all_six_kinds_metadata_tab_order_and_preservation`, `test_mixed_chain_omits_aa_c_on_upstream_sum`); external reader recalculation remains unverified (`NOT_RUN`). |

## Allowlisted `/AA` Interoperability Matrix (`AF-docs-2`)

LedgerPDF evaluates all formulas locally using Python `Decimal` (28-digit `localcontext`, exact AST evaluation, no JS runtime). When authoring or editing PDFs, LedgerPDF emits Acrobat-allowlisted `/AA` scripts **only** when Adobe Reader/Acrobat built-in actions match LedgerPDF's exact semantics; otherwise `/AA /C` or `/F`/`/K` is intentionally omitted (and existing `/AA /C` is stripped on active overrides and restored from `saved_c_action` on reset) so external readers display LedgerPDF's computed `/V` and `/AP` rather than diverging:

| Category | Operation / Format Spec | `/AA` Actions Emitted | External Reader Behavior & Known Divergence Bounds |
|---|---|---|---|
| **Number / Currency Format** (`/AA /F`, `/AA /K`) | `kind: "number"` or `"currency"`, `rounding == "half_up"`, `negative_style in {"minus", "parens"}`, `currency_symbol` | `AFNumber_Format(...)` + `AFNumber_Keystroke(...)` | Formatted numeric display/keystroke in supporting readers. |
| **Percent Format** (`/AA /F`, `/AA /K`) | `kind: "percent"`, `rounding == "half_up"`, `negative_style == "minus"` | `AFPercent_Format(...)` + `AFPercent_Keystroke(...)` | Formatted percent display/keystroke in supporting readers. |
| **Date Format** (`/AA /F`, `/AA /K`) | `date_format in {"YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"}` | `AFDate_FormatEx(...)` + `AFDate_KeystrokeEx(...)` | Fixed zero-padded numeric date mask. |
| **Non-representable Formats** | `trailing_minus`, `rounding != "half_up"` (`half_even`, `floor`, `ceiling`), `negative_style: "parens"` on percent, or `date_format: "MMM DD, YYYY"` | **None emitted** (`{}`) | LedgerPDF writes exact `/V` & `/AP`; external readers avoid locale/rounding mismatch. |
| **Simple Sum / Product Calc** (`/AA /C` + `/CO`) | `op in {"sum", "product"}` AND `allow_override == False` AND `overridden == False` AND `blank_mode == "zero"` AND `rounding == "half_up"` AND `decimals is None` AND `constant is None` AND no Ledger-only downstream dependents (`has_ledger_only_dependents == False`) | `AFSimple_Calculate("SUM" \| "PRD", ...)` + `/CO` | **Binary-float note (`AF-calc-11`):** Even when allowlisted, Acrobat JS executes IEEE-754 binary64 arithmetic (`0.1 + 0.2 = 0.30000000000000004`, integers `> 2^53`, decimal rounding ties) whereas LedgerPDF evaluates 28-digit `Decimal`. Emitted `/AA` scripts are inspected structurally (`test_allowlisted_aa_validation`, `test_author_all_six_kinds_metadata_tab_order_and_preservation`); external Acrobat runtime recalculation is unverified (`NOT_RUN`). Reopening an Acrobat-saved binary-float `/V` cleanly quantizes pre-existing stored `/V` values via `allow_extra_frac=True`. |
| **Mixed-Chain Upstream / Advanced / Exact Calcs & Overrides** (`/AA /C`) | Upstream simple sums feeding Ledger-only formulas (`has_ledger_only_dependents == True`, tested by `test_mixed_chain_omits_aa_c_on_upstream_sum`), `product` with `constant`, `difference`, `ratio`, `percent`, `round`, `if_blank`, `formula` AST, `blank_mode in {"skip", "propagate_blank"}` (note: AST binary `*` mirrors explicit `PROD()` skip-all-blanks under `blank_mode="skip"`), explicit `decimals`, `allow_override == True`, or `overridden == True` | **None emitted** (and existing `/AA /C` is saved in `/LedgerCalc` `saved_c_action` and stripped while overridden; restored on `reset_overrides`) | **LedgerPDF-only recalculation:** pre-calculated exact `Decimal` result written to `/V` & `/AP`. External readers display LedgerPDF's persisted totals without stale/partial interactive recalculation. |

## Security & Unified Refusal Boundaries (`AF-docs-3`)

Across **both** authoring (`engine/workpaper_engine/form_author.py`) and copy/fill (`engine/workpaper_engine/form_copy.py`), LedgerPDF enforces one unified fail-closed refusal policy with zero source or output mutation:

- **Unified Safety Refusal Predicate (`FORM_UNSAFE_DOCUMENT`, Fail-Closed, Zero Mutation):**
  Both authoring (`engine/workpaper_engine/form_author.py`) and copy/fill (`engine/workpaper_engine/form_copy.py`) refuse the source document without mutating source or writing output when **any** of the following holds:
  1. Encrypted PDF (`reader.is_encrypted`).
  2. Active signature or tamper-risk structure matching **any** of: `/ByteRange` anywhere in document objects (even when `/SigFlags == 0`), **any** `/Type /Sig` dictionary unconditionally (with or without `/V`), non-integer `/SigFlags` or `/SigFlags > 0`, or document/MDP `/Perms` locks. (Unsigned blank `/FT /Sig` placeholder fields have `/Type /Annot` with `/Subtype /Widget` and no `/Type /Sig`, `/V`, `/SV`, `/Lock`, `/ByteRange`, or `/SigFlags`.)
  3. Unsupported interactive/layer structures: dynamic `/XFA`, `/NeedAppearances`, optional content layers (`/OCProperties` / `/OC`), or private working binder / `session_store` documents.
  4. Untrusted JavaScript or action dictionaries outside LedgerPDF's verified allowlist: any `/OpenAction`, `/Names /JavaScript`, `/Outlines` `/A` `/JS`, non-field annotation `/AA` or `/A` `/JS` (including `/Link` and shared-indirect targets), recursive `/A /Next` JS chains, or `/JS`/`/JavaScript` unreachable from `AcroForm /Fields /AA`.
  5. Malformed, cyclic-beyond-spec, deeply nested, or oversized (> 65,536 UTF-8 bytes) `/LedgerCalc` metadata or `/CO` references outside valid `field_tree_objgens`.
  Verified by `test_refuses_byterange_with_sigflags_zero`, `test_refuses_type_sig_dictionary_without_v`, `test_preflight_blocks_link_outline_nonfield_aa_and_next_js` (`engine/tests/test_form_advanced_copy.py`), and `test_unsafe_documents_are_refused_without_mutation` (`engine/tests/test_form_author.py`).

- **Protected & Invalid Field Operations:**
  - Blank signature placeholders (`kind: "signature"`), `read_only` fields (`Ff & 1`), and direct edits to calculated fields raise `FORM_PROTECTED_FIELD`; only explicit valid `overrides` on `allow_override=True` fields are permitted.
  - Malformed formulas, cyclic dependencies, unknown field references, division by zero, overflows (> `10^18` or > 12 input fraction digits), invalid calendar/non-zero-padded dates, and wrong option/kind inputs fail closed without writing output.

- **Zero New External Dependencies:**
  - No npm or PyPI dependencies were added. `app/package.json`, `app/package-lock.json`, `app/scripts/build-engine.mjs`, and `engine/requirements.lock` are unchanged from `e5a530ef19abf3fce231345e496b9525f4e52932`.

## Remaining Environment Boundaries
- **Host Adobe Acrobat DC:** Not executed automatically to prevent desktop GUI popups or Adobe licensing prompts (`acrobat: NOT_RUN` in corpus results).
- **Windows Host CI:** Pure-Python `WindowsPurePath` filename syntax checks ran on macOS (`windows_pure_path_syntax_only: PASS`); native Windows x64 runtime execution requires running the documented reproduction suite on a Windows host.
- **Outside-Git Artifact Paths:** Corpus packages, bundle/patch files, raw command logs, and `results.json` stored under local `/tmp/ledgerpdf-gemini-forms-second-pass*` paths are local verification outputs outside the Git tree.
