# Interactive vector print (CONV-03)

Answer: `system_viewer` and `system_print` now hand the exact verified spool PDF to the OS print dialog. They no longer export page PNGs.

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
  - The adapter hashes the spool, writes those exact bytes to its own `0700` folder, reads the copy back and hashes it again, and loads only the copy. A pathname swapped after the hash cannot change what prints. The copy is removed when the window closes.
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

- `vectorMode` is true only when the verified spool has no raster-wrapped pages and the dialog reported submission. A scanned-image page prints as an image and the result says so (`vectorMode: false`, page numbers in `reason`).
- `printed: true` means the dialog reported submission to the OS print system, never proof of paper output.
- Cancelled, failed and refused results report `vectorMode: false` and `printed: false`.

## Preserved behavior

- Renderer trust (`assertTrusted`), source restrictions (`assertSourcesAllowed`) and sender binding (spool belongs to the preparing `webContents`).
- Single use. The first non-cancel action claims the spool. A second `print:execute` (including cancel) while the dialog is open is refused.
- Cleanup runs after the consumer finishes: on success, cancel, failure, and when the window is destroyed or navigates mid-dialog (deferred until the dialog settles). `before-quit` still force-cleans.
- A spool stays pending until its folder is confirmed gone. The pending count reaches zero only after the removal completed, and `cleanedUp` is true only when the removal succeeded. A failed removal returns `cleanedUp: false`, keeps the spool pending and is retried by later cleanup.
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
  - static source guard: exactly one `executeJavaScript` call site, running the constant probe on a frame; no `webContents.executeJavaScript`, `eval` or `new Function`; no interpolation in the probe; no viewport read; no shell or external program; `silent: false` only

  No window, dialog, printer, shell or network.
- `npm run verify:print-ipc`: existing headless IPC checks, updated for the removed PNG path.
- Both run in `npm run verify`.

## Host-only checks (not run in the headless tests)

- macOS: confirm the native print sheet appears for a hidden-window `webContents.print` of a PDF, shows every page at its own size and rotation, and that the print preview and a "Save as PDF" from that dialog keep selectable text and hairlines.
- Windows: same checks with a Microsoft Print to PDF queue, then run `pdffonts` and `pdftotext` on the output.
- In a real hidden BrowserWindow, confirm the frame tree matches the binding: the top frame URL is the private copy and the viewer is a direct child at `chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html`. Confirm the probe returns the pre-ready and ready shapes described above and that `docLength_` equals the page count for a two-page mixed-size spool and a one-page spool. Then confirm both print with exact sizes and text, never a one-page file-name sheet. Raise `viewerReadyTimeoutMs` only if a slow host fails closed.
- Status of the real-host check. The filename-only failure and the pre-ready and ready probe values above were observed directly on hidden Electron before this change. The fix itself (the probe-gated print) has only been exercised against fakes. It has not been re-run on a real host, and the exact `index.html` pathname, the direct-child position and the embed selector are taken from that observation. If a pinned Electron update changes them the adapter refuses (fails closed) rather than printing, so a refusal after an Electron upgrade means these checks need to be redone.
- The Electron dependency is `^43.2.0` in `app/package.json`; the lock file fixes the exact build.
- Confirm cancel in the native dialog yields a `cancelled` failure reason on both platforms.

## Known gap: private copy removal failure is not reported (PRINT-2)

- The PRINT-2 cleanup test passes. It covers the spool folder removal in `print.ts`, which does report a failed removal (`cleanedUp: false`, spool kept pending and retried).
- The adapter's own private copy folder (`ledgerpdf-print-view-*`) is different. The `finally` block in `createElectronPdfPrintAdapter` removes it with `rm(...).catch(() => undefined)`, so a removal failure there is swallowed. The adapter result does not carry it, `cleanedUp` does not reflect it, and nothing retries it. The copy is a read-only (`0400`) file in a `0700` folder in the OS temp directory, so a leftover would be a read-protected copy of the printed PDF until the OS clears temp.
- This says nothing about the print job. A job the dialog reported as submitted is still `submitted` and `printed: true`; only the leftover copy would go unreported. No fix is included here. A fix needs the adapter result to carry a copy-removed flag (or a retry on `before-quit`) and a test seam for the removal, and should not change the submitted, cancelled or failed status.
