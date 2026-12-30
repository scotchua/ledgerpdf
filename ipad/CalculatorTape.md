# Calculator Tape · synthetic prototype

Open a synthetic PDF. Choose **Calculator Tape** or press Shift–Command–T.
At 900 points or wider the tape docks on the right. Below that width, drag the
drawer handle or adjust its height with VoiceOver. Hide the tape to recover
the full page. The draft stays in this window until the PDF is replaced or
the session ends. Termination loses the draft. Use synthetic inputs only.

Enter dollars with a period and up to two fractional digits. Use ± for a
deduction, then Add or Return. Grouping separators, spaces, currency symbols
and extra decimal places are rejected. Tap an amount to edit it. The circled × beside the amount cancels
the pending edit. Undo covers the last 20 committed changes in this session.
Set **Stated** to compare, or clear its field and choose Unset. An empty tape
has no calculated total. The signed difference is calculated minus stated.
A balanced calculation has no effect on saved footing exceptions.

## Check a figure against its source

1. Finish or cancel the current tape entry. Open **Find** with Command–F.
2. Search for the complete amount, including any minus sign. Select the
   particular result on the page. Two identical amounts can refer to
   different transactions.
3. Choose **Use in Tape**. Compare the highlight, page and surrounding text
   with the printed figure. Choose **Add to Tape** or **Set stated total**.
   Replacing an existing stated amount requires an explicit choice.
4. Tap the page link to return to that occurrence. **Back** restores the
   previous reading position. Changing the amount removes its link. Undo
   restores the amount and link together.

Only plain, unambiguous native text amounts can be linked. Enter unsupported
formats manually after checking the sign and precision. An OCR estimate,
a partial amount or the same occurrence twice cannot supply a second entry.
The user confirms the printed value. The app checks the native text and its
location within one immutable PDF snapshot. It does not independently prove
that the text is visible or that it represents the correct transaction.

Manual entries have no source link. Links live only in this window and are
discarded along with the tape. Saved desktop evidence is unavailable for
source jumps. A saved footing finding may still open its verified page.

## Checks

From the repository root on macOS, run

```sh
swiftc ipad/LedgerPDFReader/CalculatorTape.swift ipad/Tests/TapeVerifier.swift -o /tmp/tape-check
/tmp/tape-check
```

For the complete [stage 1 checks](Tests/TapeGate.md), use a fresh booted
iPad simulator dedicated to this test. The runner builds unsigned, seeds
the Debug fixtures, checks both original PDFs and exports screen captures.
It refuses to replace existing fixture files.

```sh
bash ipad/Tests/run_tape_gate.sh "$sim_id"
```

The Debug-only `--reader-tape-gates` launch exposes the same open path
for a missing file and a different same-named statement, plus buttons to
constrain the reader content to 520, 899 or 900 points. These are layout
tests within the simulator window. Device window management has its own gate.
Use the regular reader fixtures for the original reader suite.

The synthetic invoice amounts are 125.50 and 124.50. Entering the first
twice against 250.00 gives +1.00. Correct the second line, then undo. Verify
the original file hash before and after the run.

For Stage 3, use a separate booted iPad simulator with empty fixture paths.
Use the engine environment and pinned dependencies from the reader suite.

```sh
bash ipad/Tests/run_source_gate.sh "$sim_id"
```

The host verifier checks four rotations, offset crops, duplicate figures,
edited amounts, stale revisions and Back at 1× and 2×. The UI tests use
the same synthetic figures and verify that a balanced manual tape leaves
the saved 250.00 exception outstanding. Inspect the exported captures for
the selected line, its highlight and the linked comparison.

## Recovery simulation

Run `bash ipad/Tests/run_recovery_gate.sh` for the [Stage 4A in-memory checks](Tests/Recovery/README.md).
The simulation uses synthetic checkpoints outside the app. The reader still
keeps the tape only in the open session.

## Before field use

- Obtain a retention decision before implementing recovery. Use protected,
  atomic local storage excluded from backup, per-window draft identity and
  the source snapshot digest. Require an explicit resume or discard decision,
  expiry rules and removal of undo history. Test termination, device lock,
  offline reopen, two windows and changed bytes under an identical filename.
- Verify saved evidence independently across platforms, including stale
  text and mismatched geometry. Confirm the source and destination on
  physical devices before using links with real documents.
- Save only to an explicitly selected, separate copy. Validate both desktop
  session anchors and schema versions, preserve unrelated content and open
  findings, and refuse ambiguous or inconsistent metadata. Reopen copies in
  both readers and compare rows, totals, destinations and original hashes.
  This prototype neither writes a tape to PDF nor changes desktop formats.
