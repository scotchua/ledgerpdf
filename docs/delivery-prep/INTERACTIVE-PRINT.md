# Interactive vector print (CONV-03)

Answer: `system_viewer` and `system_print` send the verified spool PDF, unchanged, to Chromium's built-in PDF viewer, which opens the system print dialog. They no longer export page PNGs. The app cannot show that the OS or printer receives unchanged bytes, or that driver output stays vector. That depends on the system and the printer.

## Flow

- `print:preflight_prepare` exports the flattened vector PDF into a `0700` temp folder and runs `print_preflight`. Unchanged.
- `print:execute` with `system_viewer` or `system_print` (same path, either name):
  - Refused first in background or headless mode. No dialog, no window, no engine call.
  - Refused if the adapter reports unavailable (any platform other than macOS and Windows). The reason tells the person to use Save vector spool.
  - Otherwise `verifyExactSpool` in `app/src/main/print.ts`:
    - hashes the spool and requires it to equal the preflight `source_sha256`
    - makes it read-only
    - runs `verify_vector_spool` and requires the same SHA-256, the same page count and a `rasterWrappedPages` list
    - re-hashes after verification
  - The `InteractivePrintAdapter` in `app/src/main/print-system.ts` then receives `{ pdfPath, sha256, pages }`. It re-hashes again before use.
- Production adapter: a hidden, sandboxed Electron window loads a private read-only copy of the verified bytes in Chromium's built-in PDF viewer and calls `webContents.print({ silent: false })`. The OS dialog (macOS and Windows) is the person's confirmation. No shell, no external program, no download, no app picker.
  - The adapter hashes the spool, writes those exact bytes to its own `0700` folder, reads the copy back and hashes it again, and loads only the copy. A pathname swapped after the hash cannot change what prints. The copy is removed when the window closes, and a failed removal is reported and retried (see "Private copy removal" below).
  - Print starts only after the viewer reports a loaded document. The viewer frame existing is not enough: on real hidden Electron the extension frame appears before the PDF is ready, and `printToPDF` at that point produced one page showing only the file name (`print-vector.pdf`) instead of the document pages. The observed pre-ready state was `document.readyState` complete with `loadProgress_` 0, `loadState_` 'loading', `docLength_` 0 and no embed. The ready state was `loadProgress_` 100, `loadState_` 'success', `docLength_` equal to the page count and a shadow-root embed of type `application/x-google-chrome-pdf`.
  - Frame binding (`findSpoolViewerFrame`): the top frame must be this exact private copy, and the viewer must be a direct child of it with URL `chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html` (query or hash allowed; no credentials, port, other host, other path or other scheme). If the frame exposes `parent`, it must be the print copy. Zero matching frames means keep waiting. Two matching frames, or a parent that is not the print copy, is an unknown shape and refuses. A viewer-looking frame anywhere else is never used. Script runs in no other frame.
  - Probe (`PDF_VIEWER_PROBE_SCRIPT`): one constant script run with the viewer frame's `executeJavaScript`. It reads `document.querySelector('pdf-viewer')`, `loadState_`, `loadProgress_`, `docLength_` and the shadow-root embed type, and returns a JSON string. Nothing is interpolated into it (no path, URL, page count or user bytes). It never reads the viewport getter, which throws before the document is ready. The reply is capped at 2000 characters and parsed strictly. After the reply arrives the frame is looked up again and must be the same bound frame, so a stale reply is not trusted.
  - Verdicts (`evaluateViewerProbe`). Ready only when `readyState` is complete, `loadState_` is 'success', `loadProgress_` is 100, `docLength_` equals the expected page count (`request.pages`, the verified spool page count) and the embed type is `application/x-google-chrome-pdf`.
    - Keep waiting (the viewer sets its fields one at a time): any of `loadState_`, `loadProgress_`, `docLength_` not set yet (absent or null, as in the first hidden Electron frame `{hasViewer: true, readyState: 'interactive', embedType: null}`), `loadState_` 'loading', no `pdf-viewer` element yet while the page is still loading, success without progress or page count reported yet, success without the embed attached yet, or a page that is not complete yet. Waiting is bounded by the same deadline and fails closed on timeout. A document that never reaches positive success is never printed.
    - Refuse at once: `loadState_` 'failed' (load error, even with other fields unset), `docLength_` different from the expected count once success and progress 100 are reported (mismatch), or any shape not listed above (non-string reply, bad JSON, mistyped fields, unknown `loadState_`, success below 100 percent, another embed type, no `pdf-viewer` on a complete page, the probe's own error marker, a frame that cannot run script).
  - Bounded waiting. `viewerReadyTimeoutMs` (15 seconds by default) is the total budget. Each probe call is raced against the time left, so a rejected, throwing or never-answering `executeJavaScript` cannot stall the print. Rejections are retried inside the budget and refuse when it runs out. A frame event (`did-frame-finish-load`) only wakes the loop early and never counts as readiness. Between probes the loop waits `viewerPollMs` (50 ms by default). There is no fixed delay before print: a ready viewer is acted on immediately. A budget of 0 refuses without probing.
  - On timeout, load error, unknown shape, count mismatch or a dead viewer process the adapter fails closed: nothing is printed, the window and copy are removed, and the person is pointed to Save vector spool. The reason names the last status using fixed strings only, never text from the page.
- The window uses an in-memory session. Network schemes and any file other than the spool are blocked, permissions are denied, popups are denied and top-level navigation is prevented.

## Honest labels

- `vectorMode` is true only when the verified spool source has no raster-wrapped pages and the dialog reported submission. It describes the source PDF, not device output. A scanned-image page is an image and the result says so (`vectorMode: false`, page numbers in `reason`).
- `printed: true` means the dialog reported submission to the OS print system, never proof of paper output or of what the OS or driver received.
- Cancelled, failed and refused results report `vectorMode: false` and `printed: false`.

## Preserved behavior

- Renderer trust (`assertTrusted`), source restrictions (`assertSourcesAllowed`) and sender binding (spool belongs to the preparing `webContents`).
- Single use. The first non-cancel action claims the spool. A second `print:execute` (including cancel) while the dialog is open is refused.
- Cleanup runs after the consumer finishes: on success, cancel, failure, and when the window is destroyed or navigates mid-dialog (deferred until the dialog settles). A committed quit also cleans (see Quit cleanup below); a spool an action still holds is never force-cleaned.
- A spool stays pending until its folder is confirmed gone. The pending count reaches zero only after the removal completed, and `cleanedUp` is true only when the removal succeeded. A failed removal returns `cleanedUp: false`, keeps the spool pending and is retried by later cleanup. The adapter's private copy is part of that: see "Private copy removal" below.
- Virtual capture (`virtual_capture`, 300/600/1200 DPI, `cupsfilter` on macOS or byte passthrough) is untouched.

## Tests

- `npm run verify:print-system` (`app/scripts/verify-print-system.mjs`): headless. A mock adapter captures the bytes at the interactive boundary from a hand-built fixture (Letter with CropBox, rotated Legal landscape with a Square annotation, rotated A4, Helvetica text, hairline line work). Covers geometry, success, cancel, refusal (headless, env background, unavailable), failure cleanup, tamper refusal, raster labelling, trust, source restriction, sender binding, one-use, cleanup after the consumer, `before-quit`, failed and in-flight directory removal, virtual capture and the production adapter against fake window and session classes. The fake models a viewer frame that exists before the document loads and answers the probe with the real pre-ready and ready shapes. Adapter checks:
  - delayed readiness: the frame is present first, the load completes later, print runs only after the loaded state, and the probe is the constant script
  - filename-only frame: complete page, `loadProgress_` 0, 'loading', `docLength_` 0, no embed, refused at the bound (also no embed, partial progress, viewer element not yet created)
  - startup transition observed on hidden Electron (interactive with nothing set, then complete + loading + 0 + 0 + no embed, then success): polled, printed once only after success
  - partial startup states (nothing set, loadState only, success without progress or count, null fields, no embed, page not complete): pending, then print on success; mismatch after startup and a failure with unset fields still refuse
  - never initialized (nothing set, success without progress, success without count, loading forever): polled and refused at the deadline
  - delayed successful one-page document through startup states: prints once, after the load
  - unknown shapes (mistyped fields and other bad shapes) and a viewer load error: refused at once after one probe
  - wrong page count (0, 1, 2, 4, 500 against 3): refused at once; a matching count passes; a missing or invalid expected count never opens a window
  - script failures: always rejecting, throwing, never answering and zero budget refuse inside the bound; transient failures recover
  - frame binding: other extension ids, other pages, userinfo and port tricks, other schemes, a nested viewer lookalike, two viewer frames, a wrong parent, a frame without `executeJavaScript`, another top document, a frame replaced mid-probe and a render process crash during the probe all refuse, and no script runs in any frame other than the one trusted viewer frame
  - cancel and failure mapping, pathname swap after the hash, and cleanup of the private copy
  - private copy removal failure (PRINT-2): submitted, cancelled in the dialog, failed in the dialog and a viewer refusal, each with the removal rejecting and with it returning without removing, each with and without a simultaneous spool removal failure. Asserts the outcome and `printed` are unchanged, `cleanedUp` is false, the reason carries the fixed warning and no path, both removals were attempted, the leftover stays tracked through a failed retry, then real recovery through cleanup or a committed quit leaves no copy and no spool. Also: a successful removal gives no warning, a cancel before the dialog warns when the spool removal fails, a retry never touches a copy in use, and a retry never deletes a replacement folder, symlink or file and never reports one as removed
  - static source guard: exactly one `executeJavaScript` call site, running the constant probe on a frame; no `webContents.executeJavaScript`, `eval` or `new Function`; no interpolation in the probe; no viewport read; no shell or external program; `silent: false` only; no swallowed `rm(...)` in the adapter; no `Scheduled on close` in the print screen

  No window, dialog, printer, shell or network.
- `npm run verify:print-ipc`: existing headless IPC checks, updated for the removed PNG path.
- `npm run verify:quit-cleanup`: the committed-quit lifecycle (see Quit cleanup below).
- All three run in `npm run verify`.

## Host-only checks (not run in the headless tests)

No physical printer or native Windows validation has been done. The checks below are still to run.

- macOS: confirm the native print sheet appears for a hidden-window `webContents.print` of a PDF, shows every page at its own size and rotation, and that the print preview and a "Save as PDF" from that dialog keep selectable text and hairlines.
- Windows: same checks with a Microsoft Print to PDF queue, then run `pdffonts` and `pdftotext` on the output.
- In a real hidden BrowserWindow, confirm the frame tree matches the binding: the top frame URL is the private copy and the viewer is a direct child at `chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html`. Confirm the probe returns the pre-ready and ready shapes described above and that `docLength_` equals the page count for a two-page mixed-size spool and a one-page spool. Then confirm both print with exact sizes and text, never a one-page file-name sheet. Raise `viewerReadyTimeoutMs` only if a slow host fails closed.
- Status of the real-host check. The filename-only failure and the pre-ready and ready probe values above were observed directly on hidden Electron before this change. The fix itself (the probe-gated print) has only been exercised against fakes. It has not been re-run on a real host, and the exact `index.html` pathname, the direct-child position and the embed selector are taken from that observation. If a pinned Electron update changes them the adapter refuses (fails closed) rather than printing, so a refusal after an Electron upgrade means these checks need to be redone.
- The Electron dependency is `^43.2.0` in `app/package.json`; the lock file fixes the exact build.
- Confirm cancel in the native dialog yields a `cancelled` failure reason on both platforms.

## Private copy removal (PRINT-2, fixed)

The adapter's private copy folder (`ledgerpdf-print-view-*`, a read-only `0400` file in a `0700` folder in the OS temp directory) used to be removed with a swallowed `rm(...).catch(() => undefined)`. A failed removal was invisible. It is now reported, tracked and retried.

- Reporting. On every outcome after the copy folder is created (submitted, cancelled, failed, viewer refusal, a hash mismatch, a thrown error) the adapter attempts the removal after the window is destroyed and confirms against the disk that the folder is gone. If it is not, the result carries `privateCopyRemoved: false`. The field is absent when nothing is left behind. It never changes `status`: a submitted job stays `submitted`.
- Combining. `print.ts` always attempts the spool folder removal as well, whatever the print outcome or the copy result. `cleanedUp` is true only when both removals succeeded. `outcome`, `printed` and `vectorMode` are decided before and separately from cleanup.
- Tracking and retry. The adapter keeps each copy it made until the folder is confirmed gone (`pendingPrivateCopies()`, and `pendingPrivateCopyCount()` in `print.ts`). `cleanupPendingPrintSpools` (run by the committed quit, see below) retries the spool folders and every leftover copy through `cleanupLeftovers()`, and settles only after every removal finished.
- Safe retry.
  - A copy whose print window may still be open is marked in use and is never touched by a retry. Two callers share one removal in flight. A spool an action still holds (claimed and not yet disposed) is skipped the same way.
  - Both the spool folder (`print.ts`) and the adapter copy record the identity (device and inode) of the folder, and for the copy the file, as created. Removal runs only while the path is still that exact real directory (and file). The adapter never removes recursively and never removes anything beside its copy file and the empty folder.
  - A changed identity (a folder, symlink or file that replaced ours, ours moved aside) or an identity that cannot be read is left untouched and is reported as NOT removed (`cleanedUp: false`, `privateCopyRemoved: false`, still pending). Success is claimed only when the path is confirmed absent.

## Printable annotations (PRINT-AP-1, fixed)

`verify_vector_spool` renders each page with annotation drawing off, so a printable stamp or form-field appearance that covers vector ink was invisible to it: a page whose only visible vector content sat behind an opaque printable Stamp was reported as vector. The export with `flatten: true` still leaves such source annotations in the file, so a real binder could hit this.

- Rule. A page with a printable annotation or form field that could paint is classified `unknown` with an explicit reason in `pageClassifications[].reason` (and `pages[].contentClassReason`), `vectorPainted` and `imagePainted` are `null`, and `analysisComplete` is false. It is never vector, never scanned and never hybrid, because the appearance cannot be separated into vector and image content.
- What counts as printable and able to paint: the Print flag is set, the Hidden flag is not, and the subtype is not a Popup. A Link counts only with an appearance stream or a border wider than zero. The Invisible flag hides only a subtype the viewer does not know (per ISO 32000, table 165). PDFium and Poppler both paint a known type such as a Stamp whatever its Invisible bit says, so such a Stamp still counts.
- Widgets. A printable widget counts whether or not it has an appearance stream. Viewers disagree about form painting, so that disagreement is never read as an absent appearance.
- Ignored: annotations without the Print flag, Hidden ones, Popups and ordinary navigation links with a zero-width border and no appearance. Pages without printable annotations classify exactly as before.
- Fail closed: an unreadable annotation list, entry or flag value, more than 5,000 annotations on a page, or a second structural read that cannot be opened or has a different page count makes the page (or document) unknown with its own reason.
- Read-only and bounded. The check reads annotation dictionaries with pikepdf from an in-memory copy. It runs no script, creates no form environment and changes nothing.
- Both desktop paths. Virtual capture and interactive system print read the same report, and both already treat `unknownPages` as not vector (`vectorMode: false`, no vector sentence). No change was needed in `print.ts`. The wording they show ("blank, hidden or unverifiable") covers this case; the specific reason stays in the engine report.
- Tests: `engine/tests/test_print_preflight.py` (covered and partially covered stamps, printable widget with scripts, flag matrix, links, mixed pages, fail-closed cases, no mutation). No printer, window or UI.

## Quit cleanup (PRINT-QUIT)

`print.ts` registers no quit hook. A `before-quit` fire-and-forget cleanup cannot be awaited, so the process could exit with `print-vector.pdf` still on disk, and it also ran on a quit the person later cancelled. Print cleanup now rides the one bounded `will-quit` wait in `app/src/main/quit-cleanup.ts`, which `index.ts` registers once with `registerQuitCleanup(app, ...)`.

- Pending work: binders with a working copy or lease, and print files (`pendingPrintSpoolCount()` or `pendingPrivateCopyCount()` above zero). With neither, the quit is not touched.
- Otherwise the quit is held once (`preventDefault`), the binder releases and `cleanupPendingPrintSpools` run together under a single 3 second deadline, then `app.quit()` runs again. A second quit request during the wait does not start a second cleanup.
- The wait is bounded, so cleanup is best effort. A file can remain after quit if removal is locked or slow past 3 seconds, if the file is still in use by an active print, or if its folder or file identity changed or cannot be read. Such files are never force-removed or reported as cleaned up.
- A quit the person cancels (for example "Keep editing") never reaches `will-quit`, so nothing is removed.
- In-use print files are skipped. A quit during an open print dialog leaves that copy to the print action that owns it, or to the OS temp cleanup if the process exits first.
- Test: `npm run verify:quit-cleanup` drives the exact exported handler through an Electron-like app (no window) for print only, binder only, both, no pending work, a cancelled quit, unlock then immediate quit, in-use files, the bounded wait and a replaced folder.
- Warning. When `cleanedUp` is false, `executeSpool` appends a fixed sentence to `reason` on every outcome, including cancel and refusals: a temporary print file could not be removed yet and LedgerPDF will try again when it closes. It names no path or file. The print screen shows `Temp file cleaned up: No, not all removed yet` and keeps the outcome panel open after a cancel with incomplete cleanup, so the warning is not lost. The old `Scheduled on close` label is gone.
- Test seam: `removeCopy(folder, file)` in `ElectronPdfPrintOptions`. The result is always checked against the disk, so a seam that returns without removing is still reported.
