# Agent instructions

## Desktop progress reporting

- `docs/DESKTOP-PROGRESS.md` is the desktop progress checklist. `tools/desktop_progress.py` is its only calculator.
- In a feature PR, mark a row earned only when the PR delivers its whole acceptance outcome. Set Merged to the PR number, cite the test or verification files that prove it and run them. Run `python3 tools/desktop_progress.py` before asking for review.
- Feature PRs change only Status, Merged and Evidence. Rubric changes need their own PR with a version bump and a rebaseline row.
- Never merge on your own. Merge only when the requester asks.
- After each requested merge, confirm the merge commit is on main. Then run `python3 tools/desktop_progress.py --compare <merge>^1 <merge>` and the cited tests on main.
- Report straight to the requester in chat with
  - the prior and new score
  - the signed change
  - each earned item, or why the change is zero
  - the tests run and their results
  - the largest remaining gaps
- Work in an open PR does not count. Say so if asked for the score before it merges.
