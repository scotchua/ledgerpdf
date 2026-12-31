# Synthetic review checks

Run `bash ipad/Tests/run_binder_gate.sh <booted-iPad-UDID>` with the project
engine environment and an empty, dedicated iPad simulator. The script reports
its output directory, checks the frozen expectation file, runs the Swift
verifier and generates the source fixtures. It builds unsigned, checks input
hashes before and after the workflows and requires five passes with no skips.
Inspect the compact and wide captures and retain the summary and logs.

The 24 rows in [expected.csv](expected.csv) are the preset counts. The
roll-forward branch starts from step 12 with an outstanding finding on B.
Its replacement document has pages D, A, C, E. E reuses B’s label. A finding
on B must remain open without a jump even when every new page is signed.
Independent refusal and mutation checks cover stale revisions and sessions,
role limits, amount overflow, source verification and invalidated signatures.

The panel starts a fresh period on the same PDF in physical order after
confirmation. Changed-document mappings are exercised in the model only.
The Debug import example is tied to the synthetic Evidence.pdf digest and
uses an in-memory test schema. Historical signatures carry attribution only.
Desktop review import and persistent migration are outside this simulation.
