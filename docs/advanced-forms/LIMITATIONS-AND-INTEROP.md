# Limitations & Interoperability — Advanced Fillable Forms (`FORM-04` & `FORM-05`)

## Reader Interoperability Matrix

Verified across all **9** unique actual-edit cases in the deduplicated synthetic corpus (local-only verification output `results.json` with `schema_version: 2`) plus hidden desktop and MCP end-to-end outputs:

| Reader / Engine | Exact Check Level (`results.json`) | Status | Scope Verified & Explicit Boundaries |
|---|---|---|---|
| `pypdf` (`7.3.1`) | `structure_and_values` | **PASS (9/9)** | Verifies raw PDF dictionaries (`/AcroForm`, `/Fields`, `/V`, `/DV`, `/TU`, `/Ff`, `/Opt`, `/MK`, `/Tabs`, `/CO`, `/AA`, `/LedgerCalc`), decoded field values, and unsigned signature placeholder `/SigFlags`. Does **not** execute `/AA` JavaScript. |
| `pypdfium2` (`5.12.1`) | `render_and_pixel_diff` | **PASS (9/9)** | Renders pages across `0`/`90`/`180`/`270` rotations, non-zero `CropBox`, and `/UserUnit`, verifying non-blank appearances and pixel invariance outside authored/edited widgets. Does **not** execute `/AA` JavaScript. |
| Poppler (`pdfinfo`, `pdftoppm`, `pdftotext`) | `info_and_render_smoke` | **PASS (9/9)** | Independent C++ structural metadata, page rasterization, and appearance smoke check. Does **not** execute `/AA` JavaScript. |
| Apple PDFKit / Quartz (`PyObjC 12.2.1`) | `widget_values` | **PASS (9/9)** | Verifies macOS `PDFDocument` annotation counts and widget `widgetStringValue` / `buttonWidgetState` against expected values. Checks saved static values/widgets only — does **not** verify interactive macOS Preview JavaScript recalculation. |
| Adobe Acrobat DC | GUI / interactive JavaScript execution | **NOT_RUN (9/9)** | Installed locally on macOS, but excluded from automation because no safe headless CLI exists without GUI launch or Adobe licensing/activation side effects. External interactive `/AA` recalculation in Acrobat remains unexecuted here. |

## Allowlisted `/AA` Interoperability Matrix (`AF-docs-2`)

LedgerPDF evaluates all formulas locally using Python `Decimal` (28-digit `localcontext`, exact AST evaluation, no JS runtime). When authoring or editing PDFs, LedgerPDF emits Acrobat-allowlisted `/AA` scripts **only** when Adobe Reader/Acrobat built-in actions match LedgerPDF's exact semantics; otherwise `/AA /C` or `/F`/`/K` is intentionally omitted so external readers display LedgerPDF's computed `/V` and `/AP` rather than diverging:

| Category | Operation / Format Spec | `/AA` Actions Emitted | External Reader Behavior |
|---|---|---|---|
| **Number / Currency Format** (`/AA /F`, `/AA /K`) | `kind: "number"` or `"currency"`, `rounding == "half_up"`, `negative_style in {"minus", "parens"}`, `currency_symbol` | `AFNumber_Format(...)` + `AFNumber_Keystroke(...)` | Formatted numeric display/keystroke in supporting readers. |
| **Percent Format** (`/AA /F`, `/AA /K`) | `kind: "percent"`, `rounding == "half_up"`, `negative_style == "minus"` | `AFPercent_Format(...)` + `AFPercent_Keystroke(...)` | Formatted percent display/keystroke in supporting readers. |
| **Date Format** (`/AA /F`, `/AA /K`) | `date_format in {"YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"}` | `AFDate_FormatEx(...)` + `AFDate_KeystrokeEx(...)` | Fixed zero-padded numeric date mask. |
| **Non-representable Formats** | `trailing_minus`, `rounding != "half_up"` (`half_even`, `floor`, `ceiling`), `negative_style: "parens"` on percent, or `date_format: "MMM DD, YYYY"` | **None emitted** (`{}`) | LedgerPDF writes exact `/V` & `/AP`; external readers avoid locale/rounding mismatch. |
| **Simple Sum / Product Calc** (`/AA /C` + `/CO`) | `op in {"sum", "product"}` AND `allow_override == False` AND `overridden == False` AND `blank_mode == "zero"` AND `rounding == "half_up"` AND `decimals is None` AND `constant is None` | `AFSimple_Calculate("SUM" \| "PRD", ...)` + `/CO` | Supported by Acrobat `AFSimple_Calculate` without semantic drift. |
| **Advanced / Exact Calcs & Overrides** (`/AA /C`) | `product` with `constant`, `difference`, `ratio`, `percent`, `round`, `if_blank`, `formula` AST, `blank_mode in {"skip", "propagate_blank"}`, explicit `decimals`, `allow_override == True`, or `overridden == True` | **None emitted** (and existing `/AA /C` is stripped when an override is active; restored on reset if eligible) | **LedgerPDF-only recalculation:** pre-calculated exact `Decimal` result written to `/V` & `/AP`. Acrobat manual keystrokes will not recompute these fields without re-saving through LedgerPDF. |

## Security & Unified Refusal Boundaries (`AF-docs-3`)

Across **both** authoring (`form_author.py`) and copy/fill (`form_copy.py`), LedgerPDF enforces one unified fail-closed refusal policy with zero source or output mutation:

1. **Refused Document & Security Structures (`FORM_UNSAFE_DOCUMENT`):**
   - Encrypted PDFs (`reader.is_encrypted`).
   - Signed or signature-bearing PDFs matching **any** of: `/ByteRange` (anywhere on active signature/dictionaries, **even when `/SigFlags == 0`**), `/Type /Sig` dictionaries with non-empty `/V`, or `/AcroForm /SigFlags > 0` (except creating/inspecting unsigned blank `/FT /Sig` structural placeholders when `/SigFlags` is absent/zero and no `/ByteRange` exists). Covered by `test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock` in `engine/tests/test_form_advanced_copy.py` (tests `/ByteRange` with `/SigFlags 0`).
   - Document/MDP locks (`/Perms`).
   - Dynamic XFA forms (`/XFA`), `/NeedAppearances`, optional content layers (`/OC`), and private working binder / session store documents.
   - Untrusted `/AA` or `/JS`/`/JavaScript` actions outside the LedgerPDF allowlist, **including `/A /JS` on Link and Outline objects** (covered by `test_preflight_blocks_link_and_outline_js_and_linked_widgets_render_all_copies` in `engine/tests/test_form_advanced_copy.py`) and malformed/oversized (> 65,536 bytes or deeply nested) `/LedgerCalc` metadata.
2. **Protected & Invalid Field Operations:**
   - Blank signature placeholders (`kind: "signature"`), `read_only` fields (`Ff & 1`), and un-overridable calculated fields raise `FORM_PROTECTED_FIELD` (`form_copy.py` refuses direct edits even to calculated fields; only explicit valid `overrides` on `allow_override=True` fields are permitted).
   - Malformed formulas, cyclic dependencies, unknown field references, division by zero, overflows (> `10^18` or > 12 input fraction digits), invalid calendar/non-zero-padded dates, and wrong option/kind inputs fail closed without writing output.
3. **Zero New External Dependencies:**
   - No npm or PyPI dependencies were added. `app/package.json`, `app/package-lock.json`, `app/scripts/build-engine.mjs`, and `engine/requirements.lock` are unchanged from `e5a530ef19abf3fce231345e496b9525f4e52932`.

## Remaining Environment Boundaries
- **Host Adobe Acrobat DC:** Not executed automatically to prevent desktop GUI popups or Adobe licensing prompts (`acrobat: NOT_RUN` in corpus results).
- **Windows Host CI:** Pure-Python `WindowsPurePath` filename normalization checks ran on macOS (`windows_pure_path_check: PASS`); native Windows x64 runtime execution requires running the documented reproduction suite on a Windows host.
- **Outside-Git Artifact Paths:** Corpus packages, bundle/patch files, and `results.json` stored under local `/tmp/ledgerpdf-gemini-forms-repairs*` paths are local verification outputs outside the Git tree.
