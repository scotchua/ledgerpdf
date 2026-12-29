# Session workspace acceptance · version 1

Baseline 6db10df plus the first local prototype. Synthetic one-page statement and a different two-page statement named identically in another folder. The missing file must fail. No client data. Run on an unsigned iPad Pro 11-inch simulator. Freeze this contract before changing the workspace.

1. TapeVerifier must pass exact cents, malformed formats including 1.005, nil versus zero, both signed limits, addition, edit, deletion and variance overflow, no failed partial changes, and undo.
2. TapeUITests must show 125.50 twice against 250.00 gives +1.00, hide and reopen unchanged, edit to 124.50 gives Balanced 0.00, undo and rotate gives +1.00. Also test 10 consecutive entries without tapping the field again and a negative difference. Stated, calculated and comparison remain together, with distinct status text and symbol.
3. TapeGateTests must preserve pending and committed amounts through failed and cancelled same-name replacement, reset state on confirmation, and show the new page count. Source SHA-256 before and after must match for both PDFs.
4. Move the divider both directions. Rotate mid-entry, constrain the live reader to 520 points, restore it, and verify pending text, reachable submission and page height above 60 points. Verify side vs lower placement at 899 and 900 points. Verify zoomed canvas survives resizing without reset. Inspect screenshots with keyboard and both orientations. Record physical device and accessibility checks separately.

All required checks must pass, with no skips, before the next local stage. Do not change expectations to match a failing implementation.
