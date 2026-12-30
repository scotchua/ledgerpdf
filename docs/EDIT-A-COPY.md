# Edit a separate copy

This tool changes one saved PDF and writes the result to a new file. The open
binder and the chosen PDF stay unchanged. Unsaved binder changes are not
included. To change the document you have open, use **Edit PDF** instead.

Open **PDF tools** and choose **Edit a separate copy…**, then **Choose a PDF…**. Pick
**Text** or **Image** and choose a page.

Use **+** and **−** above the page to magnify small figures up to 300%.
Focus the enlarged page and use the arrow keys to scroll. **Fit** returns
to the original width. Zooming leaves the PDF and your draft unchanged.

## Text

Tap a native text run on the page or choose its numbered row. Some runs keep
their original font and allow only the final digit, the final word or one
highlighted word to change. A highlighted word keeps its letter count and takes
only the lowercase letters offered. When that word repeats in the run, the row
names its occurrence, such as occurrence 2 of 3, and the other copies must stay
as they are. **Show text runs that can be replaced using Bitstream Vera Sans**
adds runs that need a confirmed font change. **Remove text run** deletes a whole
run where it is offered.

**Find editable text** matches the editable part of each loaded run, ignoring
case. Enter goes to the next match and Shift+Enter to the previous one. Runs not
yet loaded are not searched, and the status line says so. **Load more text
runs** adds them. **Show match** brings the highlighted text into view.
Use **Back to search** or Escape to return with the same query and match.
Choose **Edit match** to begin editing the highlighted result.
**Clear** or Escape ends the search.

Moving to another match while drafting pauses preview and save. During a search,
your draft stays on its original run. **Return to run N** resumes it.
**Back to targets** discards the draft. **Reset text** restores the original wording.

## Image

Choose an image use, then one action.

- **Replace image** changes this use only. The PNG must be opaque 8-bit RGB with one frame and no color profile, within
  16 MiB, 8192 pixels per side and 16 million pixels, at the original aspect
  ratio.
- **Move image** takes distances in points, up to 1440 each way with two
  decimals. **Place on page** centers the image where you next click, and Escape
  cancels it. **Center horizontally**, **Center vertically** and **Center on
  page** fill the distances. Nudge buttons step 1 point, or 10 with Shift.
  Placing and centering need a confirmed page size.
- **Resize image** takes a whole percent from 10 to 400, other than 100. The
  image stays centered with proportions locked.

A move must land on blank page area. Moves and resizes that leave the visible
page or hide or reveal other content are refused.

## Preview, save and continue

Each change needs a preview of the page before and after. Each preview has a
button to go back and change the edit. Saving is a separate step that asks for a
new file. After a text or image save, **Continue editing this copy** opens that
file at the same page. The next save makes another new file.

## Restore

On a copy LedgerPDF edited, **Restore original as a new copy…** asks for the PDF
it was edited from. That file must match the recorded parent exactly, and it is
written to a new file. A copy alone cannot rebuild its parent.

## Limits

Encrypted, signed, tagged and form PDFs are refused, as are pages with layers,
clipping or custom text spacing. Scans have no native text to edit. Nothing here
redacts. A removed run's words stay in the copy's edit history, and a replaced
image's original can remain in the file. Use **Redact a copy…** for
confidential content.
