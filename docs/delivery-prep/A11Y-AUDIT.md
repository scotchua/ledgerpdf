# Accessibility Audit Record (A11Y-02 & Desktop Repairs)

## Scope
- Opt-in accessible tagged binder export (`engine/workpaper_engine/accessible_export.py`, `binder.py`, `session.ts`, `SendOutPreflight.tsx`, `App.tsx`).
- Five integrated keyboard-accessible workspace dialogs (`PrintPreflightWorkspace`, `PdfAExportWorkspace`, `TextRedactionWorkspace`, `CommentExchangeWorkspace`, `SignatureWorkspace`), each mounted in `App.tsx`, registered in `BinderModalState` / `modalState`, using `dialogKeyHandler` for focus trap, `Escape` dismissal, focus restoration to `.pdf-tools-trigger`, `role="dialog"`, `aria-modal="true"`, and `aria-label`.

## Automated Checks Verified
1. **Structural PDF/UA-1 (Matterhorn-subset) validator** (`engine/tests/test_accessible_export.py`): **PASS**.
2. **Real Hidden Electron E2E & Live CDP Accessibility Tree** (`app/scripts/verify-delivery-prep-desktop.py`, `WPT_DEV_SHOW_WINDOW=0`):
   - Verified `Accessibility.getFullAXTree` exposes `role="dialog"` for all 6 dialogs: `PrintPreflightWorkspace`, `PdfAExportWorkspace`, `TextRedactionWorkspace`, `CommentExchangeWorkspace`, `SignatureWorkspace`, and `SendOutPreflight`.
   - Verified keyboard entry (`ArrowDown` + `Enter` inside `PdfToolsMenu`, `ControlOrMeta+e` for `SendOutPreflight`), `Escape`/`Cancel` dismissal, and focus restoration to `.pdf-tools-trigger`.
   - Verified ordinary desktop user opt-in checkbox in `SendOutPreflight` emits `/MarkInfo /Marked true`, `/Lang en-US`, `/ViewerPreferences /DisplayDocTitle true`, `/StructTreeRoot`, `/Tabs /S`, and XMP `pdfuaid:part=1` in the saved recipient copy.
   - Note: this resolves the earlier `verify-desktop-a11y-audit.py` CDP timeout by reusing `app/scripts/lib/hidden_cdp.py`.

## Pending / Not Run
- **`veraPDF --flavour ua1`:** **NOT_RUN** (Java runtime / veraPDF not installed locally; conformance stays pending).
- **`veraPDF --flavour 2b`:** **NOT_RUN** (Java runtime / veraPDF not installed locally; conformance stays pending).
- **Live macOS VoiceOver spoken announcements:** **PENDING** (cannot run invisibly without activating system VoiceOver UI).
- **Live Windows NVDA spoken announcements:** **PENDING** (requires interactive Windows host).

Do **not** claim PDF/A-2b or PDF/UA-1 compliance until the corresponding independent `veraPDF` validation and interactive screen-reader checks pass.
