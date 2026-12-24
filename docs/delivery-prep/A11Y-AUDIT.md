# Accessibility Audit Record (A11Y-02 — Accessible Exports & Whole-App Keyboard)

## Scope
- Opt-in accessible tagged PDF/UA-1 binder export (`engine/workpaper_engine/accessible_export.py`, `accessible_structure_copy.py`, `binder.py`, `SendOutPreflight.tsx`). Tagged export remains **opt-in** (not the default).
- Whole-app keyboard navigation and dialog accessibility across the main binder shell, `PdfToolsMenu`, `Find in Binder`, `SendOutPreflight`, `PrintPreflightWorkspace`, `PdfAExportWorkspace`, `TextRedactionWorkspace`, `CommentExchangeWorkspace`, `SignatureWorkspace`, and `ShortcutsDialog`.
- Global `:focus-visible` outline (`2px solid var(--primary)`, `outline-offset: 2px`) added in `app/src/renderer/src/styles.css` for keyboard focus visibility across buttons, links, inputs, selects, textareas, and `[tabindex="0"]` controls.

## CI Gate — Pinned `veraPDF` (AC-1)
- Installer: `tools/ci/install-verapdf.sh`
  - Version: `1.28.2`
  - Archive: `verapdf-greenfield-1.28.2-installer.zip`
  - SHA-256: `d1693a5f0bf0997180f6d97e8a5568b0cf39e27eee338d439c8adb58435c1e89`
- Wired into both `.github/workflows/linux.yml` (`openjdk-17-jre-headless` + `xvfb-run`) and `.github/workflows/macos.yml` (`openjdk@17`) with `WPT_REQUIRE_VERAPDF=1`.
- Both `engine/tests/test_accessible_export.py` and `engine/tests/test_accessible_ci_matrix.py` **fail** when `veraPDF` is absent under `CI=true` or `WPT_REQUIRE_VERAPDF=1` (never silently skip).
- `engine/workpaper_engine/pdfa_export.py:_find_verapdf()` honors `VERAPDF_BIN` before `PATH`.

## Automated Checks Run Locally (macOS, no Java runtime)
1. **Engine accessible export & CI matrix suites** (`engine/tests/test_accessible_export.py`, `test_accessible_native_notes.py`, `test_accessible_structure_copy.py`, `test_accessible_ci_matrix.py`):
   - **207 passed, 1 skipped** (`test_verapdf_ua1_independent_json_validation_when_present` skipped locally because Java / `veraPDF` is not installed on this macOS host; under `CI=true` or `WPT_REQUIRE_VERAPDF=1` it **fails** instead of skipping).
   - Structural PDF/UA-1 checks, note/popup `/OBJR` + `/StructParent` + `/Alt` checks, source-structure preservation checks, AC-2 matrix (including both `flatten=True` and `flatten=False` tapes), AC-3 negative controls, and AC-1 missing-veraPDF refusal proof **PASS**.
2. **Real desktop app accessible export verifier** (`npm run verify:desktop-accessible-export`, `app/scripts/verify-desktop-accessible-export.cjs`, `WPT_DEV_SHOW_WINDOW=0`):
   - Opens a synthetic embedded-font PDF in hidden Electron, opens Send-Out Preflight (`ControlOrMeta+e`), verifies the tagged export checkbox starts unchecked (opt-in default), enables it with a title, exports through the real `SendOutPreflight` -> `session.ts` -> main IPC -> `export_binder` path, and runs `validate_accessible_file`.
   - **PASS** locally (`structuralValidation.passed === true`, `verifiedCompliant === false` since `veraPDF` is `NOT_RUN` locally); wired into Linux and macOS CI with `WPT_REQUIRE_VERAPDF=1`.
3. **Whole-app hidden Electron keyboard verifier** (`npm run verify:desktop-keyboard`, `app/scripts/verify-desktop-keyboard.cjs`, `WPT_DEV_SHOW_WINDOW=0`):
   - **PASS**: verifies every visible button has a non-empty accessible name, `Tab` traversal visits toolbar controls, `.pdf-tools-trigger`, and thumbnail rail without traps and with **zero** invisible-focus elements (via CDP `Emulation.setFocusEmulationEnabled`, no OS focus stealing), `PdfToolsMenu` keyboard flow (`Enter`, `ArrowDown`, `Escape`), forward `Tab` (10 steps) and backward `Shift+Tab` (4 steps) containment and strict `/pdf-tools-trigger/` focus return across all 7 dialogs, and `Find in Binder` focus restoration.
4. **Toolbar, language default, & usability checks**: `node app/scripts/verify-accessible-lang-default.mjs` (**ok**), `npm run verify:binder-toolbar` (**41 checks PASS**), `npm run verify:desktop-usability` (**28 checks PASS**).
5. **Pre-existing CDP audit script** (`npm run verify:desktop-a11y`, `app/scripts/verify-desktop-a11y-audit.py`): **NOT_PASSING / timed out** waiting for `--remote-debugging-port=9337` on this host (script not modified in this branch).

## Binder Content Matrix (AC-2)

| Content type | Result | Code / Detail |
|---|---|---|
| Embedded-font text & headings | **PASS** | Tagged `/H1`–`/H6`, `/P`, `/MCID`, `/StructTreeRoot`, `/ParentTree`, `/MarkInfo`, `/Lang`, `/DisplayDocTitle`, XMP `pdfuaid:part=1` |
| Tables (caption, headers, rows) | **PASS** | `/Table` -> `/Caption`, `/TR`, `/TH` with `/Scope`, `/TD` |
| Native sticky notes (`/Text` + reciprocal `/Popup`) | **PASS** | `/Annot` element with `/OBJR` (note + popup), unique `/StructParent`, `/Alt` matching note `/Contents` |
| Imported embedded-font pages (multi-source) | **PASS** | Tagged cleanly across multiple source PDFs |
| Already-tagged imported pages (homogeneous) | **PASS** | Preserved via `accessible_structure_copy.py` |
| Tick marks (`flatten=True`) | **REFUSED** (no output) | `PDFUA_UNSUPPORTED_CONTENT`: `Page 1 contains untagged XObject/image/shading painting operator (Do) without accessible structure or Alt text; refusing to label real content as Artifact or apply a blanket wrapper.` |
| Tick marks (`flatten=False`) | **REFUSED** (no output) | `PDFUA_UNTAGGED_ANNOTATIONS`: `Page 1 contains 1 annotation(s) without PDF/UA-1 structure associations (/OBJR and /StructParent; ISO 14289-1 clause 7.18) that this export cannot tag (only ordinary /Text sticky notes are supported; found Stamp).` |
| Calculator tapes (`flatten=True` or `False`) | **REFUSED** (no output) | `PDFUA_UNEMBEDDED_FONT`: `Cannot export PDF/UA-1: 2 font reference(s) are not embedded (Courier, Helvetica on page(s) 1). Re-export or recreate the source PDF with embedded fonts (ISO 14289-1 clause 7.21.4.1) before applying PDF/UA-1 tagging.` |
| Scanned / image-only pages | **REFUSED** (no output) | `PDFUA_UNSUPPORTED_CONTENT`: `Page 1 contains untagged XObject/image/shading painting operator (Do) without accessible structure or Alt text; refusing to label real content as Artifact or apply a blanket wrapper.` |
| Unembedded fonts (Standard-14 Helvetica, etc.) | **REFUSED** (no output) | `PDFUA_UNEMBEDDED_FONT`: `Cannot export PDF/UA-1: 1 font reference(s) are not embedded (Helvetica on page(s) 1). Re-export or recreate the source PDF with embedded fonts (ISO 14289-1 clause 7.21.4.1) before applying PDF/UA-1 tagging.` |
| Mixed tagged + untagged imported pages | **REFUSED** (no output) | `PDFUA_UNSUPPORTED_SOURCE_STRUCTURE`: refuses mixing tagged and untagged sources in one accessible export |

## Negative Controls (AC-3)
Starting from a passing accessible binder export, `validate_accessible_file` fails (`structuralValidation.passed === false`, `verifiedCompliant === false`, and `independentValidator.passed === false` whenever `veraPDF` runs) for:
1. Deleted `/StructTreeRoot`
2. Removed `/MCID` child from `/StructTreeRoot` (untagged text run)
3. Deleted `/Lang` from catalog
4. Deleted `/Title` from `/Info` and `<dc:title>` from XMP metadata

## Impact of Making Tagged Export the Default (NOT Enabled — Scott's Decision)
Tagged export remains **opt-in**. Making it the default for recipient binder exports would immediately change behavior for common accounting binders:
- Any binder containing **Standard-14 unembedded fonts** (Helvetica, Courier, Times-Roman — including typical ReportLab/legacy workpapers and **every calculator tape** rendered with Courier) would **fail to export** with `PDFUA_UNEMBEDDED_FONT` until fonts are embedded.
- Any binder containing **tick marks**, **stamps**, **drawings/vector paths**, or **scanned receipts/images** would **fail to export** with `PDFUA_UNSUPPORTED_CONTENT` (flattened) or `PDFUA_UNTAGGED_ANNOTATIONS` (unflattened).
- Any binder mixing **tagged and untagged source PDFs** would **fail to export** with `PDFUA_UNSUPPORTED_SOURCE_STRUCTURE`.
- Ordinary recipient copies would require embedded-font text-only sources (plus supported `/Text` sticky notes) unless the exporter gains font embedding, `/Figure` + Alt-text tagging for scans/images, and `/Artifact` or accessible tagging for tick marks and tapes.

## Still Pending / Not Run Locally
- **Local `veraPDF --flavour ua1` execution:** **NOT_RUN** on this macOS host (no Java runtime installed). Enforced in GitHub Actions Linux and macOS CI via `tools/ci/install-verapdf.sh` and `WPT_REQUIRE_VERAPDF=1`.
- **Local `veraPDF --flavour 2b` execution:** **NOT_RUN** on this macOS host (no Java runtime installed).
- **Live macOS VoiceOver & Windows NVDA spoken announcements:** **PENDING** (require interactive OS screen readers).

## Manual Screen-Reader Verification Checklist (Human Required)
Run with **VoiceOver (macOS, Cmd+F5)** and **NVDA (Windows)** on both the desktop app and an exported tagged PDF opened in Adobe Acrobat / Preview:
1. [ ] Main binder toolbar buttons announce accurate labels (`Find`, `Edit a copy`, `PDF tools`, `Review binder` including open exception count description).
2. [ ] `PDF tools` menu announces role, item count, and active item on `ArrowDown`/`ArrowUp`, and announces return to `PDF tools` on `Escape`.
3. [ ] Each modal dialog (`SendOutPreflight`, `PrintPreflightWorkspace`, `PdfAExportWorkspace`, `TextRedactionWorkspace`, `CommentExchangeWorkspace`, `SignatureWorkspace`, `ShortcutsDialog`) announces dialog title, moves focus inside, keeps `Tab`/`Shift+Tab` contained, and announces trigger name upon close.
4. [ ] Live status/error alerts (`role="status"` / `role="alert"`) are spoken once when validations pass or fail without losing focus.
5. [ ] Exported tagged workpaper PDF reads in correct visual order (heading -> paragraphs -> table caption -> column headers paired with cell values -> sticky note `/Alt` text).
6. [ ] Negative amounts, `$250.00` variance, and parentheses figures are read clearly with currency/sign intact.
7. [ ] Document title (not raw filename) and document language (`en-US`) are announced when opened.

Do **not** claim PDF/UA-1 or PDF/A-2b compliance until CI `veraPDF` passes on the exact artifact and the human screen-reader checklist above is recorded.
