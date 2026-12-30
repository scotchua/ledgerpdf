# Protected local drafts · Stage 4B

Use only synthetic PDFs and a dedicated, booted iPad simulator with empty fixture paths and no saved drafts. Run from the repository root with Xcode's simulator SDK, the engine virtual environment used by the source gate and the unchanged [fixture hashes](source-fixtures.sha256).

```sh
bash ipad/Tests/run_recovery_gate.sh
bash ipad/Tests/run_draft_gate.sh "$SIMULATOR_UDID"
```

Keep the printed evidence directory. Record the commit, Xcode, simulator model and OS. Inspect the screenshots, test summary, source hashes and store results. Stop on any failure, skip, mismatched digest or leftover draft. Preserve failed inputs for diagnosis. Run the [prior suites](../ROADMAP.md) on the same revision before advancement.

## Required outcomes

1. All six source controls match before and after codec checks. Restore checked signed cents, unknown totals, pending edits and Undo. Verify every source link again, including links reachable only by Undo, before rebinding to the new open session. Reject changed bytes, bad geometry, overflow and malformed or oversized content.
2. Run the host store verifier at its default 100 repetitions. For each of 15 write boundaries kill a fresh child process during first save, update and migration (4,500 terminations). Verify actual SIGKILL exit. Reopen without trusting staging files. Require the complete committed revision appropriate to the boundary, or no published draft on an interrupted first save before publication. Never restore a fragment. Inject ENOSPC around publication and check revision and payload together. These are real host filesystem operations with simulated exhaustion.
3. Require recovery of an empty store interrupted during directory creation. A read failure must never produce a deceptively partial list. Check stale tickets, independent revisions, corrupt and unsupported records, exclusion flags, interrupted migration, staging cleanup and expiry. Updates keep the original deadline. At 24 hours the draft is ineligible. Suspension or protected-data loss can defer physical removal until the next available scan. Discard deletes the snapshot including Undo without clearing live work.
4. Require all eleven unsigned UI tests, zero skips. Typing alone creates no draft. Check explicit Save, relaunch without automatic restore, Resume with pending input and Undo, confirmation and cancellation, same-name replacement, a verified source jump, compact keyboard access and revocation before activation. Confirm replacement even when the only work is pending input or Undo. Use a second draft coordinator to change or discard a shared snapshot. Reject stale resume results and preserve the live tape and the other window’s revision when saving separately. With a saved draft and source Back visible, check large text, tappable controls and non-overlapping header frames at 375, 520, 834, 899, 900 and 1210 points. Inspect the opaque cover over the reader. Recheck both statements and the evidence PDF after the run. Require an empty store.

## Limits of local evidence

The simulator probe reads backup exclusion on both the directory and file. When the simulator omits the protection attribute, only a Debug simulator launched with an explicit synthetic draft test flag can exercise that path. An unexpected protection class fails. Ordinary app launches and device builds require complete protection. The macOS verifier requires a persisted Time Machine exclusion marker on each temporary file and its directory.

Before field use, verify protection and denial during lock, the actual app switcher snapshot, force quit, restart, offline reopen, backup and restore exclusion, and expiry cleanup on authorized physical hardware. A simulated revocation, cover preview or host process kill cannot establish those results.
