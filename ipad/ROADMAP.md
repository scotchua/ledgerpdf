# LedgerPDF for iPad · acceptance plan v1

Build an offline accounting workspace in SwiftUI with the existing UIKit canvas and static PDFKit rendering. Make the handoff from preparer to reviewer and back reproducible. Use native iPad interactions and common, versioned desktop fixtures. Track iPad progress separately from desktop.

## Rules for advancing

The bounded sequence below ends with release verification. Within current authority, continue local synthetic work automatically until the next required test is blocked, the agreed retry limit is reached for one issue, capacity is exhausted or the sequence is complete. Record the last passing revision, failed assertion, artifacts and next action. A blocked check stays open. Resume from that check. Never weaken a test to get a pass.

- **Local** gates run unsigned on isolated simulators with synthetic files. Freeze fixture hashes, expected values and tolerance before implementation. Require every listed local case and prior local suite to pass on the same tree, with no skips. Store commands, logs, OS and simulator model, source digests, screenshots and independent reviewer findings outside the app. Re-run after changes. Use geometry and state assertions for layout rather than pixel-identical screenshots.
- **Device** gates require an authorized physical test run. Simulator results cannot close these gates. Record separately so independent local prototypes can proceed.
- **Approval** gates precede retention, new PDF writes, changes to desktop formats, physical installation, real documents, external delivery, signing or release. No such permissions are implied by this plan. Keep high-risk work on hold until its own gate clears.

## 1 · Reconcile beside a statement

Run [session acceptance](Tests/TapeGate.md), the standalone Swift verifier, TapeUITests and TapeGateTests. Check the actual source hashes and compare four captures covering entry, discrepancy, balance and portrait. Preserve a working draft across reversible transitions. Require explicit discard on replacement, including identical filenames.

## 2 · Reader, intake and accessible workspace

Local regression covers ReaderUITests, Outline, Find, PageLabel, PageLinks, ReadingRuler, Comment and Footing suites, plus prior tape gates. Verify saved annotations on synthetic files. Existing copy writer tests belong to the separate-copy lane. Read-only intake cases include a missing file, a locked document, 128 MiB + 1 byte, unsupported actions, blank and repeated labels, rotated crops, stale search tasks and two independent windows. Require a specific refusal or known result for every case, no network or original writes, and no stale search landing or cross-window state.

At 375, 520, 834, 899, 900 and 1210 points test light and dark appearance, default and XXXL text, keyboard open and closed, and invalid entry. All actions must be reachable, with 44-point targets, no clipped values and no overlap. Check focus order from source and position to tape heading, comparison, lines, input and action. Test keyboard navigation, shortcuts and paste without silent decimal changes. Freeze a 200-page, 50 MiB synthetic binder and baseline cold-open time and peak memory on a named simulator. Proposed physical budgets are 1.5 seconds to first interactive page and 300 MiB peak on the agreed minimum iPad. Confirm the reference hardware and budgets before claiming performance.

Device checks include Files and share-sheet intake, security-scoped access revocation, cloud eviction and offline reopen, two windows, Stage Manager, Pencil, keyboard and spoken VoiceOver feedback including repeated errors.

## 3 · Document identity and source-linked tapes

Freeze stable page IDs, supported schema versions and both session anchor fixtures with desktop before linking rows. Keep manual amounts separate from confirmed evidence. Test duplicate figures, insertions, reorders, deleted pages, all four rotations, offset CropBoxes and Back at 1× and 2×. Allow 0.5 PDF point maximum coordinate error. Disable every mismatched digest or geometry jump. Recheck edited amounts and links independently. A balanced tape must leave the separate 250.00 exception outstanding. Missing, conflicting, unsupported and corrupt sessions never imply clean.

## 4 · Recovery before durable review

Local first uses an in-memory fault-injected store and a synthetic clock. Check cancellation, expiry, rollback, same-name replacement and independent windows. Approval is required before writing retained financial data. After approval, use protected atomic revisions, no backup, explicit resume, discard and purge including undo history. Inject termination at each write boundary 100 times, disk exhaustion and interrupted migration. Accept the last complete revision or an explicit recovery failure, with zero partial or mismatched restores. Device checks cover lock, force quit, restart, restore and offline reopen.

## 5 · Binder preparation and review

Exercise create, import, roll-forward, multiple tapes, marks, comments, assignments, findings and review queues. Run a preparer → reviewer → preparer cycle through return, correction, sign-off and reopening. Require exact expected counts and attribution, zero false clean results and no automatic resolution. Changed evidence must invalidate affected sign-offs. Removed pages keep their findings without redirecting to a reused label. Test concurrent revisions and legacy migration before durable use.

## 6 · Separate-copy handoff

Approval precedes new PDF writes. Recheck original bytes, refuse overwrite, cancellation races, changed sources, unsupported metadata and conflicting received copies. Run note, highlight and ink suites and independent PDF verifiers. Freeze iPad and desktop reader revisions. Reopen in both directions and compare each anchor, page identity, annotation, geometry, link, amount, finding and preserved unknown field. Require zero unexplained differences. Check external viewers, print and share previews on authorized devices before delivery.

## 7 · Document production

Pass each part separately and in order. Freeze golden renders at a named resolution and independent extraction expectations per feature. Outside intended edit regions allow no changed pixels with the pinned renderer. Every accepted operation requires undo, source integrity and independent reopen. Unsupported inputs get a clear refusal.

1. Organize pages, rotate, split, merge and update labels, outlines, destinations and evidence mappings.
2. Edit text and images, compare versions, add markup and fill forms. Verify font fallback, reading order, appearances, field values and no action execution.
3. Require separate redaction scope and independent review. Verify zero recoverable target content in text, images, layers, metadata, attachments and prior revisions with a second parser and raw stream checks. Do not label a visual cover as redaction.

## 8 · Offline document intelligence

Freeze the shared document schema and labeled native, scanned, mixed, rotated, table and ambiguous fixtures. Compare OCR, table extraction, reconciliation, tie-outs and evidence export. Require exact confirmed amounts and provenance on every case, no silent posting, explicit unknowns, and no network. Establish a recognition threshold by document class with a held-out corpus before collecting results. Verify manual correction and audit history.

## 9 · Field qualification and distribution

Run all local and device gates from a clean start on minimum and current supported OS versions, including load, interruption, migration, rollback and recovery. Have a non-author run the documented end-to-end workflow. Require privacy and accessibility review, support guide and independent exact-artifact review with no open material defects. Pilot, signing and distribution each require explicit authorization. Record rollback owner and release evidence before distribution.
