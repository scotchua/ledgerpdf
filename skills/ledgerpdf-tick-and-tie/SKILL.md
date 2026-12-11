---
name: ledgerpdf-tick-and-tie
description: Tick, tie and foot figures in an open LedgerPDF binder and leave every result in the binder for a human reviewer. Use when asked to tie a figure between pages, foot a column, check a return against its workpapers, or clear a review queue. Not for building the binder (ledgerpdf-compile) or preparing the copy that goes out (ledgerpdf-send-out).
---

# Tick, tie and foot a binder

Use the connected LedgerPDF MCP server. The `binder` and `review` tool groups
are enough (`LEDGERPDF_TOOLS=binder,review`). Existing authorization applies;
this skill grants no new folder or provider access. Results are drafts for a
licensed reviewer, never conclusions.

## Order of work

1. `binder_status` once for page ids (`pg_*`). They never change when pages move.
2. Locate each figure with `binder_find`. Read the hit's coordinates; do not
   guess them. On spreadsheet pages use `binder_read_cells`, because the
   rendered line cannot tell a beginning balance from an ending one.
3. Tie with `binder_tie`. Give each amount exactly as printed, for example
   `(350.67)`. The tool compares exact cents and records ticks and a
   cross-reference when they agree, or notes and an open-item flag when they
   do not. Never do the arithmetic yourself and never mark a tie by hand.
4. Foot with `binder_foot`: the addends, the stated total and its source
   occurrence. A one-figure comparison needs zero tolerance.
5. Add a calculator tape (`binder_add_tape`) only when the reviewer needs to
   see the addends on the page. `binder_append_found_figure` appends one
   `binder_find` hit to an existing tape; check the original page first,
   because the amount comes from the PDF's text, not from reading the image.
6. Use `binder_place_mark` only for marks the tools above do not place: a
   lettered stamp, a review note or a date stamp. Place it beside the figure
   (the `beside` position from `binder_find`), not on top of it.
7. Finish with `binder_review_queue` and report what is still open, then
   `binder_save` so the reviewer opens the same binder in the desktop app.

## Rules

- Every number you report ties to a page id and a tool result. If a figure
  cannot be found, say so; do not substitute a nearby figure.
- QuickBooks aging reports with customer:job lines: tie only the parent total
  that agrees with the balance sheet. Never add parent and sub-account lines.
- A difference is reported with both figures and the page ids. Do not explain
  it away or choose which side is right.
- Everything this skill adds is stamped as agent work. A person can undo the
  whole run from the history panel, including page moves and rotations.
