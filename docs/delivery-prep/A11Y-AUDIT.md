# Accessibility Audit Record (A11Y-02)

## Scope
- Tagged binder export (`engine/workpaper_engine/accessible_export.py`, opt-in `accessible: true` in `binder.py`)
- New keyboard-accessible workspace dialogs (`PrintPreflightWorkspace`, `PdfAExportWorkspace`, `TextRedactionWorkspace`, `CommentExchangeWorkspace`, `SignatureWorkspace`), all reusing `dialogKeyHandler` (focus trap, `Escape` dismiss, focus restoration on close, `role="dialog"`, `aria-modal="true"`, `aria-label`).

## Automated Checks
1. **Structural PDF/UA-1 (Matterhorn-subset) validator** (`engine/tests/test_accessible_export.py`): **2/2 PASS**
   - Verifies `/MarkInfo /Marked true`, `/Lang`, `/ViewerPreferences /DisplayDocTitle true`, `/Info /Title`, XMP `pdfuaid:part=1`, `/StructTreeRoot`, `/ParentTree`, `/Tabs /S`, and `/TH` `/Scope` attributes.
   - Verifies intentionally untagged PDFs and `/TH` missing `/Scope` fail cleanly.
2. **Hidden Electron Chromium CDP Accessibility Tree Audit** (`app/scripts/verify-desktop-a11y-audit.py`): run post-Commit-8 against built `app/out/main/index.js` with `WPT_DEV_SHOW_WINDOW=0` (results stored in `/tmp/ledgerpdf-gemini-delivery-prep-artifacts/a11y_desktop_audit.json`).

## Pending / Not Run
- **`veraPDF --flavour ua1`:** **NOT RUN** (Java runtime / veraPDF not installed locally; never fabricated).
- **Live macOS VoiceOver spoken announcements:** **PENDING** (cannot run invisibly without activating system VoiceOver UI).
- **Live Windows NVDA spoken announcements:** **PENDING** (requires interactive Windows host).

Do **not** claim full PDF/UA-1 compliance until independent `veraPDF --flavour ua1` and interactive screen-reader checks are completed.
