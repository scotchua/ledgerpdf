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

## Before field use

- Obtain a retention decision before implementing recovery. Use protected,
  atomic local storage excluded from backup, per-window draft identity and
  the source snapshot digest. Require an explicit resume or discard decision,
  expiry rules and removal of undo history. Test termination, device lock,
  offline reopen, two windows and changed bytes under an identical filename.
- Link a confirmed row to the exact source digest, physical page index,
  normalized CropBox region and rotation. Keep manually entered amounts
  distinct from verified evidence. Test duplicate amounts, repeated labels,
  cropped and rotated pages and return navigation.
- Save only to an explicitly selected, separate copy. Validate both desktop
  session anchors and schema versions, preserve unrelated content and open
  findings, and refuse ambiguous or inconsistent metadata. Reopen copies in
  both readers and compare rows, totals, destinations and original hashes.
  This prototype neither writes a tape to PDF nor changes desktop formats.
