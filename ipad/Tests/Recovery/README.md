# Stage 4A · recovery simulation

Run `bash ipad/Tests/run_recovery_gate.sh` from the repository root on macOS with Swift and Python 3. The runner verifies the frozen inputs, rejects 11 intentionally invalid variations, compiles the standalone Swift checks and reports the temporary log directory.

This is a test-only experiment. The reader still loses its tape when the session ends. No recovery store ships in the application. Only synthetic values enter this model. The simulated clock, live windows and checkpoints exist in process memory.

## What the checks establish

- The 23 preset cases in [the control file](recovery-vectors.json) describe document, window and revision identities independently of the implementation. The verifier compares the entire ordered tape, running totals, stated amount and variance after each action. Missing amounts and zero are distinct.
- A window can inspect an offer without replacing its active tape. Only an explicit request can prepare and activate the offered revision. Replacing the document, cancelling, discarding, publishing a newer revision or reaching the deadline prevents late activation. An expired request cannot be revived by rewinding the synthetic clock.
- The test uses a synthetic window key, open session ID and immutable source digest. The filename is for display. Two windows may hold different checkpoints for the same document. A checkpoint includes draft edits, links and undo history. Discard removes recovery state for that key and leaves the active tape alone.
- The test deadline is tick 120. Eligibility ends at that tick. No real retention duration has been chosen.
- First saves and replacements each run 100 times at each of four simulated termination points surrounding staging and publication. Two further groups of 100 interrupt replacement before publication to model exhaustion and interrupted migration. The termination tests repeat fixed steps with fresh identities. The check distinguishes unchecked staging from a verified snapshot ready to publish. The exhaustion and conversion tests cycle through zero to three staged rows, including all rows without the commit record. Conversion uses synthetic decimal strings. Before publication, only the previous complete version can return. After publication, the new complete version must return. A plausible balanced fragment alone produces a recovery failure.

A simulated relaunch reconstructs only the lab from its in-memory state. It keeps a synthetic identity across that boundary. The reader cannot yet prove identity across actual process launches. Device lock, termination, migration, backup exclusion, protected writes and deletion from persistent storage all require separate verification before field use.
