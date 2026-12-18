# LedgerPDF Advanced Fillable Forms (`FORM-04` & `FORM-05`) — Baseline, Contracts & Reproduced Gaps

**Branch:** `gemini/advanced-acroforms-second-pass` (cumulative from `main`, rooted on `gemini/advanced-acroforms-repairs` `df9895ef04485b668fd7571946a0674f9fc54024`)  
**Original Baseline `main`:** `e5a530ef19abf3fce231345e496b9525f4e52932`  
**Worktree:** `/tmp/ledgerpdf-gemini-forms-second-pass`

---

## 1. Baseline Verification Summary (Before Modifications)

| Check | Scope | Result | Notes |
|---|---|---|---|
| `pytest engine/tests/test_form_*.py` | `author`, `copy`, `batch`, `choice_copy`, `radio_copy` | **157 passed** (5.53s) | Baseline forms authoring & fill |
| `npm run typecheck` | Web + Node TypeScript configs | **PASS** | Zero errors |
| `npm run build` | Main + Preload + Renderer + `out/mcp-server.cjs` | **PASS** | Clean build |
| App IPC / MCP Verifiers (`verify-form-*.mjs`) | 7 scripts (`author-ipc`, `author-mcp`, `copy-ipc`, `copy-mcp`, `batch-mcp`, `choice-mcp`, `radio-mcp`) | **7/7 PASS** | Strict contracts verified |
| `app/scripts/verify-form-copy-hidden.py` | Hidden Electron + touch + desktop + radio + stale/protected E2E | **PASS** (33s) | `WPT_DEV_SHOW_WINDOW=0`, isolated CDP |
| `tools/desktop_progress.py` | Scorecard baseline | **66/100** | `FORM-04` (2 pts) and `FORM-05` (1 pt) open |

---

## 2. Layer-by-Layer Contract Map

### 2.1 PDF Engine Layer (`engine/workpaper_engine/form_author.py`, `form_copy.py`, `geometry.py`)
- **Geometry & Coordinate Contract (`geometry.py`):**
  - Normalized top-left visual coordinates `[left, top, width, height]` in `[0, 1]` relative to page `CropBox` (display space after `/Rotate`).
  - `visual_to_user(geom, nx, ny)` and `user_to_visual(geom, ux, uy)` convert bijectively between display space and PDF user space.
  - `appearance_matrix(rotate)` produces counter-clockwise Form XObject `/Matrix` entries to keep appearances upright on rotated pages (`90`, `180`, `270`).
- **Authoring Contract (`form_author.py`):**
  - Commands: `form_author_preview`, `form_author_apply`.
  - Baseline inputs: `path`, `expected_sha256`, `preview_page_number`, `fields: [{kind, name, page_number, rect}]`.
  - Baseline refusal codes: `FORM_UNSAFE_DOCUMENT`, `FORM_UNSUPPORTED_FIELD`, `FORM_UNSUPPORTED_PAGE`, `FORM_SOURCE_CHANGED`, `FORM_INVALID_VALUE`, `FORM_NAME_CONFLICT`, `FORM_OUTPUT_EXISTS`, `FORM_RENDER_MISMATCH`, `FORM_WRITE_FAILED`.
  - **Unified Safety Refusal Predicate (`FORM_UNSAFE_DOCUMENT`, Fail-Closed, Zero Mutation):**
    Both authoring (`engine/workpaper_engine/form_author.py`) and copy/fill (`engine/workpaper_engine/form_copy.py`) refuse the source document without mutating source or writing output when **any** of the following holds:
    1. Encrypted PDF (`reader.is_encrypted`).
    2. Active signature or tamper-risk structure matching **any** of: `/ByteRange` anywhere in document objects (even when `/SigFlags == 0`), **any** `/Type /Sig` dictionary unconditionally (with or without `/V`), non-integer `/SigFlags` or `/SigFlags > 0`, or document/MDP `/Perms` locks. (Unsigned blank `/FT /Sig` placeholder fields have `/Type /Annot` with `/Subtype /Widget` and no `/Type /Sig`, `/V`, `/SV`, `/Lock`, `/ByteRange`, or `/SigFlags`.)
    3. Unsupported interactive/layer structures: dynamic `/XFA`, `/NeedAppearances`, optional content layers (`/OCProperties` / `/OC`), or private working binder / `session_store` documents.
    4. Untrusted JavaScript or action dictionaries outside LedgerPDF's verified allowlist: any `/OpenAction`, `/Names /JavaScript`, `/Outlines` `/A` `/JS`, non-field annotation `/AA` or `/A` `/JS` (including `/Link` and shared-indirect targets), recursive `/A /Next` JS chains, or `/JS`/`/JavaScript` unreachable from `AcroForm /Fields /AA`.
    5. Malformed, cyclic-beyond-spec, deeply nested, or oversized (> 65,536 UTF-8 bytes) `/LedgerCalc` metadata or `/CO` references outside valid `field_tree_objgens`.
    Verified by `test_refuses_byterange_with_sigflags_zero`, `test_refuses_type_sig_dictionary_without_v`, `test_preflight_blocks_link_outline_nonfield_aa_and_next_js` (`engine/tests/test_form_advanced_copy.py`), and `test_unsafe_documents_are_refused_without_mutation` (`engine/tests/test_form_author.py`).
    - Reads bounded immutable source snapshot (`<= 128 MiB`), verifies SHA-256 at read and immediately prior to exclusive atomic publication (`publish_new_pdf`).
    - Renders before/after via `pypdfium2` and asserts zero unauthorized pixel mutations outside newly authored widget rectangles.
- **Fill Contract (`form_copy.py`):**
  - Commands: `form_fields`, `form_fill_preview`, `form_fill_apply`, `form_batch_preview`, `form_batch_apply`.
  - Baseline supported field kinds: `text` (`/Tx`), `checkbox` (`/Btn`), noneditable combo `choice` (`/Ch`), same-page single-select `radio` (`/Btn` with `1 << 15`).
  - Unified security invariants: enforces the Unified Safety Refusal Predicate above (blocking arbitrary `/AA`, `/OpenAction`, `/Names /JavaScript`, non-field `/AA`, recursive `/A /Next` JS, `/Outlines` JS, `/ByteRange`, `/Type /Sig`, `/Perms`), refuses hidden/password/encrypted/signed fields, and preserves unrelated pages, `/Annots`, and existing field appearances bit-for-bit.

### 2.2 CLI Dispatch Layer (`engine/workpaper_engine/cli.py`)
- Single-shot JSON stdin -> JSON stdout protocol; catches typed `FormAuthorRefusal` and `FormCopyRefusal` so filesystem paths and stack traces never leak across the process boundary.

### 2.3 Main Process IPC & Preload (`app/src/main/form-author.ts`, `form-copy.ts`, `app/src/preload/index.ts`, `app/src/shared/form-*.ts`)
- Holds opaque `sourceId` handles bound to canonical `nativeRealpath`, `(dev, ino)`, `sha256`, monotonically incrementing `generation`, and one pinned `preview` per handle.
- Uses staged publication (`createEditCopyStage` / `publishEditCopyStage` / `cleanupEditCopyStage`) with synchronous pre-link validation (`currentSync`).
- Rejects application-private working copies (`isActiveWorkingCopy` / stage paths).

### 2.4 Public MCP Layer (`app/src/mcp/form-author.ts`, `form-copy.ts`, `app/src/mcp/server.ts`)
- Enforces `resolveEditCopyPdf` approved-folder allowlist, SHA-256 checks, `assertNoActiveLiveEndpoint()`, and strict `zod` parsing (`z.strictObject` on authoring inputs).
- Preserves all 7 baseline MCP tools unchanged in name: `form_fields`, `form_fill_preview`, `form_fill_apply`, `form_batch_preview`, `form_batch_apply`, `form_author_preview` (returns PNG image content block + scalar metadata), `form_author_apply`.
- Adds `form_calc_preview` for read-only recalculation/override/reset preview with source SHA-256 verification.
- Note: `formAuthor:draftFill` (`form_author_draft_fill` engine CLI command) is exposed strictly on the Desktop UI / IPC layer for in-memory pre-save draft testing and is not an MCP tool.

### 2.5 Desktop Renderer UI (`FormAuthorWorkspace.tsx`, `form-author-adapter.ts`, `FormCopyWorkspace.tsx`)
- Modal accessible dialogs (`aria-modal="true"`, `background.inert = true`, Escape handling, return focus).
- `FormAuthorWorkspace`: supports text & checkbox placement/drag/resize/arrow nudge, name/rect editing, preview, cancel-safe save.
- `FormCopyWorkspace`: multi-page queue (up to 24 changes), canvas box click-to-select with overlap disambiguation, text/checkbox/choice/radio editors, before/after crop preview, save.

---

## 3. Reproduced Baseline Gaps vs `FORM-04` and `FORM-05` Requirements

1. **Missing Field Kinds in Authoring (`FORM-04`):**
   - Attempting to author `dropdown`, `radio`, `date`, or blank `signature` fails with `FORM_INVALID_VALUE` (`unknown-kind`).
2. **Rotated Pages & `/UserUnit` Authoring/Fill Gaps (`FORM-04`):**
   - `form_author.py` explicitly raises `FORM_UNSUPPORTED_PAGE` for text fields on pages with `/Rotate != 0` and refuses any page with `/UserUnit != 1`.
   - `form_copy.py` does not compensate `/Matrix` cleanly across newly authored rotated text/date/dropdown appearances or `/UserUnit != 1`.
3. **Field Metadata, Multi-Page Widgets & Tab Order (`FORM-04`):**
   - No support for `/TU` descriptions, `/Ff` required (`1 << 1`) or read-only (`1 << 0`), `/DV` defaults, intentional multi-page linked widgets under one parent field, or configurable keyboard tab ordering (`/Annots` + `/Tabs`).
4. **Desktop Authoring Ergonomics & Draft Test-Fill (`FORM-04`):**
   - No multi-select, alignment/distribution, duplication, undo/redo, tab-order editor, zoom, high-contrast/reduced-space polish, or in-workspace fill-mode test of the draft before save.
5. **Financial Calculation & Number Formatting Engine (`FORM-05`):**
   - No `Decimal` calculation engine (sums, differences, products, ratios, percentages, rounding, conditional blanks).
   - No zero vs missing distinction, negative/currency formatting, dependency DAG topological sort, cycle/unknown-ref/overflow/div-zero/invalid-input diagnostics, transparent overrides/reset, or allowlisted interoperable `/AA` + `/CO` generation.
6. **Desktop & Agent Parity for Calculations (`FORM-05`):**
   - `FormAuthorWorkspace` lacks calculation/format authoring & source dependency inspection.
   - `FormCopyWorkspace` and MCP lack calculation preview (`form_calc_preview`), live recalculated totals preview, source dependency links, and transparent override/reset controls.
