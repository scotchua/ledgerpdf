# LedgerPDF Desktop Delivery Preparation Matrix — Repair Follow-Up (`DP-01`, `DP-02`, `DP-03`)

**Branch:** `gemini/pdf-delivery-prep-repairs`  
**Base commit (original delivery branch):** `f2ffd045af8dd117dae798206f40a202bf2dc4ea` (`gemini/pdf-delivery-prep`)  
**Original fork `main` base:** `ddd98cc314b07afccf6f172ee02856f66a7ee359`  
**Status:** Release blockers `DP-01`, `DP-02`, and `DP-03` repaired and verified in the real hidden compiled Electron app; **NO points claimed**, **NO merge/publish/PR**, pending independent full-source review.

## Repair Commits (`f2ffd04..HEAD`)
| Blocker | Commit | Summary |
|---|---|---|
| **DP-02** | `d626edb` | Two-phase `print:preflight_prepare` / `print:execute` IPC in `app/src/main/print.ts`, honest `PrintExecutionOutcome` (`viewer_handoff` / `virtual_captured` / `cancelled` / `failed`, `printed: false`), `0700` temp-dir cleanup on success/cancel/error/destroy/navigation/`before-quit`, interactive `PrintPreflightWorkspace.tsx`, and `app/scripts/verify-print-ipc.mjs` (6 checks, 0 leaked temp dirs, 0 shell calls in headless mode). |
| **DP-03** | `3a31fad` | Optional `accessible` / `accessible_meta` in `session.ts`, accessible PDF/UA structure-tag checkbox + title/lang inputs with honest pending disclosures in `SendOutPreflight.tsx`, wired through `App.tsx`. |
| **DP-01 / DP-02** | `a536317` | Shared `app/src/main/delivery-dialogs.ts` (`hiddenDevTest` scripted save/open sequences, source overwrite refusal); upgraded `pdfa-export.ts`, `text-redaction.ts`, `comment-exchange.ts`, `pdf-signatures.ts`, `main/index.ts` (post-save `allowInput` for in-place reload verification); exposed 13 new preload methods + updated `printBinder` return type; upgraded all 4 interactive workspaces; mounted all 5 workspaces in `App.tsx` with 4 new `PdfToolsMenu` items (22 total), `modalState` isolation, and honest `printBinder` status messaging; updated `verify-binder-toolbar.ts` (41/41 pass). |
| **E2E + Docs** | (this commit) | Fixed `pg.index` field mismatch in `app/src/main/comment-exchange.ts` caught by the hidden Electron E2E test; added `app/scripts/verify-delivery-prep-desktop.py` (all 6 real desktop UI workflows + stale-source refusal + CDP AXTree dialog checks); added `verify:print-ipc` and `verify:delivery-prep-desktop` to `app/package.json`; updated docs. |

## Failing Baseline Evidence (at `f2ffd04`)
Recorded in `/tmp/ledgerpdf-gemini-delivery-prep-repairs-artifacts/failing_baseline.txt`:
- **DP-01:** `CommentExchangeWorkspace`, `PdfAExportWorkspace`, `PrintPreflightWorkspace`, `SignatureWorkspace`, `TextRedactionWorkspace` had **0 external renderer references**; **13/13** preload methods were missing.
- **DP-02:** `app/src/main/print.ts:141,145` invoked `shell.openPath` and returned `printed: true`; `App.tsx:3732` displayed `"Sent ${res.pages} page(s) to the printer..."`; `preload/index.ts:171` omitted `preflight` from the return type.
- **DP-03:** **0 matches** for `\baccessible\b` in `session.ts`, `SendOutPreflight.tsx`, and `App.tsx`.

## Real Hidden Electron E2E Results (`verify-delivery-prep-desktop.py`)
Ran with `WPT_DEV_SHOW_WINDOW=0` via `app/scripts/lib/hidden_cdp.py` on a synthetic mixed-size PDF (Letter `612x792` + Legal `612x1008`, embedded `LiberationSans-Regular`, 0.25pt hairline grid, 5pt vector label, SSN `123-45-6789`, near-match `123-45-6799`, native `/Text` review comment):
- **DP-02 Print Preflight:** keyboard open (`ArrowDown` + `Enter`), CDP AXTree `role="dialog"`, `Escape` cancel + focus restored to `.pdf-tools-trigger`, virtual vector spool captured at **300 DPI** and **600 DPI** (`hasPaths: true`, `hasText: true`, `imageCount: 0`, embedded `AAAAAA+LiberationSans` verified by `pdffonts` + `pdftotext` + `pikepdf`), headless `system_viewer` refused, **0 leaked `ledgerpdf-print-*` temp dirs**.
- **DP-01 PDF/A-2b Export:** keyboard open, AXTree `role="dialog"`, `Cancel` + focus restore, save-dialog cancel (0 output), save copy, honest `NOT_RUN` veraPDF status, `Re-inspect saved copy`, independent `pikepdf` check (`/GTS_PDFA1`, `pdfaid:part=2`, `pdfaid:conformance=B`).
- **DP-01 Vector Text Redaction:** keyboard open, AXTree `role="dialog"`, `Search & preview` matched both SSNs (`2`), `Escape` cancel + focus restore, reopened and unchecked near-match `*******6799`, saved redacted copy (`1 match(es) excised`, `0 rasterized page(s)`), `Re-check saved copy` reported `1` remaining match, independent `pdftotext` + `pypdfium2` + raw bytes confirmed `123-45-6789` absent and `123-45-6799` preserved (`imageCount: 0`).
- **DP-01 Comment Status & XFDF:** keyboard open, AXTree `role="dialog"`, `Cancel` + focus restore, saved `Accepted` review status reply copy (`/State /Accepted`, `/IRT` verified by `pikepdf`), exported XFDF (`353` bytes), imported XFDF into copy, reloaded statuses.
- **DP-01 Digital Signatures:** keyboard open, AXTree `role="dialog"`, `Escape` cancel + focus restore, signed separate copy with ephemeral synthetic identity, integrity vs trust displayed separately, `Re-validate saved copy`, Poppler `pdfsig` exited `0` (`Signature is Valid.`).
- **DP-03 Accessible Tagged Binder Export:** opened `SendOutPreflight` via `ControlOrMeta+e`, checked `Include accessible PDF/UA structure tags`, confirmed honest pending veraPDF/VoiceOver/NVDA notice, saved separate recipient copy, independent `pikepdf` verified `/MarkInfo /Marked true`, `/Lang en-US`, `/ViewerPreferences /DisplayDocTitle true`, `/StructTreeRoot`, `/Tabs /S`, XMP `pdfuaid:part=1`.
- **Stale-source refusal:** mutated disk copy between preview and save -> refused with `SOURCE_CHANGED`, zero output written.
- **Original hash preservation:** source SHA-256 `a040bd5a10960df24bd46178ee1b85b54339aba1a62674400ce0b2d33487ea7b` unchanged across all workflows.

## Remaining Gaps / Pending External Checks
- **`veraPDF --flavour 2b` (PDF/A-2b):** **NOT_RUN** (Java / veraPDF not installed locally).
- **`veraPDF --flavour ua1` (PDF/UA-1):** **NOT_RUN** (Java / veraPDF not installed locally).
- **Live macOS VoiceOver and Windows NVDA spoken announcements:** **PENDING**.
- **Windows/Linux native virtual print spool & interactive desktop checks:** **NOT_RUN** on macOS host.
- **Interactive system print dialog (macOS and Windows):** the PNG path was replaced by sending the verified PDF unchanged to Chromium's built-in PDF viewer, which opens the system dialog (see `INTERACTIVE-PRINT.md`). Headless tests cover the boundary with fakes; the native dialog, physical printers and native Windows are **NOT_RUN** and host-only. What the OS and printer driver receive, and whether device output stays vector, are not verified.
- **Temp print file cleanup on quit:** the committed `will-quit` wait is bounded to 3 seconds. A locked, still-active or identity-changed file can remain. Covered headlessly by `verify:quit-cleanup` only.
- **Prior Claude consultation:** `/tmp/ledgerpdf-gemini-delivery-prep-artifacts/claude_review_description_only.json` was a **description-only consultation**, NOT an independent full-source diff review.
