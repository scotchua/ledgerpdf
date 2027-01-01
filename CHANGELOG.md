# Changelog

All notable changes will be documented here. LedgerPDF follows Semantic
Versioning once a stable compatibility promise is published.

## [Unreleased]

### Security

- **Redacting text now works on scanned pages.** Before, Redact text in a copy
  took a word out of a scan's searchable text and drew a black box over it, but
  the scanned picture underneath still showed it, and the copy was reported as
  clean. **Check any scan you redacted this way in an earlier version, and make
  the copy again before you share it.** Now, when a match is part of a
  picture or cannot be shown to be gone, the whole copy is rebuilt as new page
  pictures with the words blacked out. Nothing from the old file is carried over,
  so that copy has no links, bookmarks or attached files, and no searchable text
  until you run OCR on it. When OCR is available, scanned pages with a match are
  read before the words are blacked out, and every page with a match is read
  afterwards. If the chosen words can still be read there, no copy is saved. If
  another match turns up, such as the same account number without its label, the
  copy is saved but not reported as clean, and the report names the page. It also names pictures that were never searched and scans
  where some print could not be read. Other files keep their real text.
  **Redact a PDF copy**, where you draw the areas, was not affected.
- **Redacting text now searches form boxes, stamps and notes.** Before, a number
  that was only typed in a form box was not found, stayed in the copy, and the
  copy was reported as clean. **Check any filled form you redacted this way.** A
  form box with a match is blacked out whole, and the copy is rebuilt as pictures.
- **A redacted copy no longer carries attached files.** They cannot be redacted
  here, so they are left out, and the report says how many.
- Searching for text to redact also finds capitals and small letters alike,
  numbers with the special dashes Word uses, numbers printed one digit to a box or
  split over several form boxes, numbers partly printed and partly typed in, EINs
  without a dash, and numbers a scan was read slightly wrong. It no longer stops
  after 500 matches.
- Redacting text checks that every other letter stays where it was. In some files
  the words after a removed name used to shift.
- When OCR is available, pages that keep their real text are also read the way a
  person sees them after the words are removed, and searched once more, for up to
  40 seconds. The report names the pages this did not reach.
- Account numbers printed in groups, after words such as **Account No.**, or below
  that heading in a table are found, and so is the same number wherever else it
  stands without a label. So are SSNs and EINs in a list with commas and no spaces.
- A search for SSNs or EINs also finds nine digits in any other groups after their
  label, and then that number wherever else it stands.
- After a search for account numbers, SSNs or EINs, the window names pages with
  other long numbers that may be one, and, after any search, pages with stamps that
  are pictures, so that you can look at them.
- A redacted copy no longer has the hidden replacement text that some programs add
  for screen readers, because it repeats the words of the page. Descriptions of
  pictures stay unless they have digits or a removed word.
- Names are found with straight or curly apostrophes, with or without accents, with
  letters a font joins, hyphenated at the end of a line, or spaced out.
- A file with a picture that is partly cropped or covered is rebuilt, because the
  hidden part is still in the file.
- Redacting text finds a number that is drawn out of order, runs on to the next
  line of a turned page, or ends in a form box, and covers it with one solid bar
  instead of a bar for each digit.
- Choosing one of two comments with the same words cleans only that comment. A copy
  that has to be rebuilt as pictures has no comments, and the report says how many.

### Added

- **The Windows app reads scans without a separate install.** It now includes
  Tesseract, with English and page orientation data. It runs on your PC and has
  no network code. It uses only that copy, so if the files are damaged, reinstall
  LedgerPDF.
- **Crop pages in the open binder.** Crop page… (PDF tools, the Pages menu, or
  right-click a thumbnail) opens on the page you are viewing. Drag the frame or
  type the margins, for one page or all the selected ones. Marks, tapes, notes,
  drawings and links stay on their spot, and a crop that would cut one off is
  refused and says which pages. It is one Undo, the original PDF is not touched,
  and Remove crop still works after you save and reopen. The send-out check
  reminds you that the hidden part stays in the file. Agents can crop with
  `binder_crop_pages`. A binder with a cropped page needs this version or later
  to open for editing; any PDF reader shows it cropped. Rolling a cropped binder
  forward is refused until the crop is removed.
- **Edit PDF (Native Workspace).** Edit a paragraph and it rewraps in its own
  column with the original font, size and color. Add text boxes, images and
  shapes, and move, align or reorder them. Tagged PDFs keep a consistent
  structure. Every edit is previewed and saved as a new file, and a save is
  refused if another page changed, the new text does not read back, or it cannot
  be seen. An edit that touches a figure linked to a tape needs your approval,
  including when an agent asks. See `docs/native-editor/KNOWN-LIMITATIONS.md`.
- **Type any character in Edit PDF.** When your edit needs a letter or digit the
  PDF's own copy of its font leaves out, LedgerPDF adds it from the same font on
  your computer, including Mac font collections and OpenType fonts. If you don't
  have that font, it names the characters and asks before using a similar one,
  for that edit only and only for those characters. The menu that approved a
  font ahead of time is gone.
- **Split PDF.** Split one PDF into separate files by top-level bookmark or by a
  fixed number of pages. A preview lists each file, its pages and anything that
  will be removed, and every file is checked page for page against the source
  before any is written. Signed files and fillable forms are refused. The source
  never changes. Agents can preview and run a split inside approved folders, but
  splitting a LedgerPDF binder needs your approval.
- **Ask me before each change**, in Agent access. When it is on, every change an
  agent makes to the open binder waits. A card names the agent, says what the
  change would do and on which page, and you approve or reject that one change.
  Until then the binder, its undo history, its journal and its saved file stay
  as they were. The words come from comparing the two binders, not from the
  agent. Reading is never held. The agent is told whether it was approved,
  rejected, expired (after 5 minutes) or dropped, and a change that was not
  approved can never apply later. If the binder changes while something waits,
  that request is refused and the agent asks again. The card takes no focus;
  ⇧⌘A (Ctrl+Shift+A on Windows) goes to it. The default is unchanged: agents you
  let in write directly until you choose otherwise, and the choice is remembered.
  An agent started before this version must be restarted to use it while asking
  is on. While asking is on, an agent cannot refresh a cover memo in place; it
  deletes the old cover page and adds a new one, each approved on its own.

### Fixed: forms that go back and forth with Acrobat

- Amount and percent boxes are now saved as plain numbers under the formatted
  text. Acrobat read "$1,250.75" as not a number, so editing an amount there
  showed an error and broke the totals. In a form saved by 0.3.6 or earlier, a
  box is saved the new way when its value next changes in LedgerPDF.
- Text, amounts and percents typed in Acrobat, and boxes cleared there, open
  here. Before, anything typed there with a space in it, and most amounts, was
  refused. A form where the saved value and the printed one disagree is still
  refused.

### Fixed: approving agent changes

- A long list of ordinary changes can no longer push a serious one off the
  approval card. Rewritten history, entries recorded as yours, unlabelled marks
  and unknown parts come first, and each kind says how many it leaves out.
- The card says when a change removes or adds the "agent work" label.
- When the binder window is too slow to answer, you and the agent are told the
  change may or may not have been applied, instead of that it failed.

### Page boxes in the print check

- The desktop print check lists the media, crop, trim, bleed and art boxes in
  inches, groups pages whose boxes match and points out the ones that differ.

### Form tab order and signature fields

- The form field list, the author's field list and the tab numbers now follow
  the order a PDF reader's Tab key uses on each page, then page order.
- A saved fillable PDF lists the fields in the author's order. A PDF 2.0 file
  also states it with `/Tabs /W`, which earlier versions do not allow.
  Row and column order keep `/R` and `/C`; a page's existing `/S` is kept.
- An empty signature field reads as a place to sign. LedgerPDF still does not sign.

### Changed

- The desktop binder review row now holds Find, Edit a copy, **PDF tools** and
  **Review binder**. Compare pages, Inspect PDF, PDF title/language, Fill a form,
  Extract / crop, OCR copy, Redact a copy and Locate original moved, unchanged,
  into the PDF tools menu (arrow keys, Home, End, Escape and Tab work; Fill a form
  keeps its shortcut). The menu opens on screen at any window width. Review binder
  carries its open-item count inside the button, with a spoken description for
  none, one or several. The long review status line is gone; the Review dialog
  has that detail. At narrow desktop widths and under 820 px the row wraps instead
  of hiding or clipping controls. Touch devices keep the touch navigation and
  Tools sheet.
### Fixed

- **Unsaved work is no longer dropped without asking.** Closing or choosing another
  PDF in Fill form, Create a fillable PDF, Redact a copy or Document Intelligence
  asks first when there are changes, new fields, marked areas or table corrections
  that were not saved. Escape keeps the work.
- **Canceling the file picker no longer leaves a tool empty.** If you cancel while
  the open binder page is still loading, the page opens after all.
- Signing no longer fails on the rare PDF whose stored document ID is mostly
  readable text with a few other bytes.
- PDF tools open on the document you already have open, at the page you are on,
  instead of asking you to find the file again.
- Spreadsheet pages print figures the way their cells show them.
- Table to Excel keeps words and columns in order, and Document Intelligence
  exports the table with your corrections. It no longer shows sample figures,
  and a batch asks where to put its files. Columns printed close together stay
  apart, and a page whose columns cannot be told apart is refused.
- Calculator tapes and text notes near a page edge stay whole on screen, in
  exports and for agents. Escape lets go of a text note.
- At Fit W and Fit P the page you are on stays wholly in view when its
  neighbours are wider.
- Fill a form works on blank forms made by more programs, and going on to the
  next field keeps what you typed in the last one. Forms with dashed field
  borders, and forms that ask the reader to redraw their fields, are still
  refused.
- In the form builder, new fields no longer land on top of each other, fields
  that overlap are named, and the list of fields to total takes commas and
  spaces as you type them.
- In Edit PDF, Add Text Box and Cancel can be clicked, a short paragraph gets an
  editor big enough to type in, and changes you have not saved show on the page.
- A new bookmark takes the name you type, Find no longer hides the word it found,
  long messages at the bottom of the window wrap instead of being cut off, and
  Save no longer proposes a name it will refuse.
- The header, footer and watermark window is laid out, lists of text and form
  fields no longer overlap, and a chosen tab stays readable under the pointer.
- Safe copy, smaller copy, pages as images and searchable copy use the PDF you
  have open and name it first. You can still choose another one. If that file is
  replaced before the copy is made, no copy is made.
- Choosing another PDF in a tool window no longer leaves the last one's page or
  results on screen, and cancelling the picker keeps your queued form entries.
- An export or batch no longer replaces a PDF or an earlier batch's files.
- Document Intelligence no longer has five tabs that did nothing. Results and
  errors are in plain words, and the OCR quality report shows its figures.
- In the table editor, Keep This Version replaces Save Config, which wrote a file
  without your corrections that nothing could open. You can go back to the kept
  version until you open another document or extract again.
- Errors when adding a file or running a PDF tool say what to do, including for
  a PDF locked with a password.
- Two touch-screen buttons no longer fill the top of the desktop window, the
  main button in PDF tool windows stays readable when you point at it, and the
  explanations in the Save menu wrap.
- When an agent's change to the open binder is refused, the agent no longer
  keeps the run number that change would have used. Another agent could be given
  the same number, and undoing one agent's run could then remove the other's work.
- Temporary print files are now cleaned up on a committed quit, within a limit.
  Print cleanup moved from a fire-and-forget `before-quit` hook into the one
  bounded `will-quit` wait that already releases binder working copies and
  leases (`quit-cleanup.ts`). That wait is up to 3 seconds, so a file can still
  remain if removal is locked or slow, if the file is still in use by an active
  print, or if its folder or file identity changed or cannot be read (such a
  file is never removed and never reported as cleaned up). A quit the person
  cancels removes nothing. A leftover file is left to the OS temp cleanup. `verify:quit-cleanup` covers print only,
  binder only, both, nothing pending and a cancelled quit.
- `binder_foot` now decides equal-figure rows and columns in the printed source
  frame, combining the source PDF's `/Rotate` (read by the engine as
  `source_rotate`) with the binder rotation. Physically stacked equal amounts
  refuse at every turn; distinct equal amounts on one printed row foot at 0, 90,
  180 and 270. `binder_find` prints `px` (printed-row position) beside each
  selectable figure. To distinguish equal figures on one row at a quarter
  turn, pass `columnPx` beside `columnNx`. A unique row label still suffices.
  `verify:foot-rotation` covers the public path, save and reopen, a changed
  source PDF and the overlapping-figure refusal.

### Added

- Find editable text on the current page and correct one occurrence of a
  repeated word in eligible runs. Reset text restores the selected wording.
- Move or resize one use of a shared image. Place it on the page, center it
  or nudge it with the keyboard. See [Edit a copy](docs/EDIT-A-COPY.md)
  for supported PDFs and how to preview, save and restore a copy.
- Added plain-text replies to native PDF comments. The desktop **Comments**
  panel and `binder_comments` now group replies under the note or highlight
  their /IRT really names (default reply or /RT /R; review status and /RT
  /Group are never replies; missing, shared, unlisted, cross-page and cyclic
  targets are not followed; nesting, count and size are bounded; every omission
  is counted) and give each row an annotation number so equal notes stay
  distinguishable. Flat parents keep their earlier shape. **Reply…** in the
  panel and the public `comment_reply_info`, `comment_reply_preview` and
  `comment_reply_apply` MCP tools write a reply to a new PDF copy. The parent is
  the opaque comment ID of one source revision, resolved by the engine to the real
  parent object; the reply's /IRT is a reference to it, the source, the binder
  and every earlier object are unchanged, agent authors carry "(AI)", and stale
  sources, existing destinations and unsafe documents are refused.
- Added a standard PDF text highlight on selected printed words, written to a
  separate copy of a PDF. **Highlight text…** in the desktop **Comments** panel
  opens a native-dialog workspace for the current physical page: click the first
  and last word on the rendered page (a range may cross a line break), or find a
  repeated word and choose one occurrence, preview, and save to a new file.
  The public `text_highlight_find`, `text_highlight_preview` and
  `text_highlight_apply` MCP tools give bounded discovery (25 matches per call,
  occurrence N of M, line and surrounding words), then bind the source SHA-256,
  physical page, exact word range, expected text, author and preview ID. The
  engine derives one quadrilateral per selected line from the PDF's own text and
  page geometry (rotation, offset CropBox and binder rotation included), never
  from caller geometry, and refuses stale, hidden, covered, rotated, overlapping
  or off-page text, changed sources, existing destinations and unsafe documents.
  The result is a plain /Highlight annotation (QuadPoints, appearance, author,
  "(AI)" for an agent) that `binder_comments` lists with its quads; earlier
  annotations, page content, the source and the binder are unchanged. The
  binder's drawn highlighter (`binder_draw`) is unchanged.
- Added an ordinary native sticky note written to a separate copy of a PDF.
  **Add note…** in the desktop **Comments** panel opens a native-dialog
  workspace for the current physical page: enter the author and text, click the
  rendered page to place the note center (rotation, offset CropBox and binder
  rotation are projected, edges are clamped), preview, and save to a new file.
  The public `native_note_info`, `native_note_preview` and `native_note_apply`
  MCP tools bind the source SHA-256, page, coordinates, author, text and preview
  ID, mark agent authors with "(AI)", refuse changed sources, existing
  destinations and unsafe documents, and publish exclusively. The note is a
  plain /Text annotation with no private binder payload that `binder_comments`
  lists; earlier annotations, page content, the source and the binder are
  unchanged.
- Added read-only review of native PDF sticky notes and highlights. A
  **Comments** panel in the desktop sidebar and the public `binder_comments`
  MCP tool share one source-based listing (kind, author, contents, source and
  binder page, a digest-bound identity per page instance, a displayed top-left
  rect and highlight quads) that respects source and binder rotation and an
  offset CropBox. Choosing a row scrolls to the mark and shows a temporary
  location indicator. Hidden, off-page, private and action-bearing annotations
  are never described, listings are bounded and cursor-paged, a source changed
  after import is refused, and no source, binder, history or LedgerPDF mark is
  modified.
- Added `form_author_preview` and `form_author_apply` (engine and MCP) to author
  blank, named single-line text and unchecked checkbox fields on an ordinary static
  PDF copy. The preview returns a plan-bound `previewId` and one PNG of the chosen
  page; apply re-verifies the source, the saved fields and every page before an
  exclusive publish. The source is never changed, and the new fields fill and save
  with the existing form tools.
- Added a per-finding Resolve or Waive decision for footing exceptions in the
  Review center (confirmation, required reason and initials, retained time and
  attribution). Open and decided findings are counted and read separately; the
  original variance, tape, source anchors and follow-ups are preserved. MCP can
  record only an AI-attributed proposal with `binder_disposition_footing_exception`.
  Saved decisions use binder format 14, so older builds refuse the file.
- Edit a copy's saved screen now offers **Continue editing this copy** after a text
  or image edit, next to **Done**. It starts a fresh selection from the exact saved
  output without a chooser. The app verifies the file's identity and digest when it
  is saved and again before use, pins later reads to that digest, and refuses changed,
  missing, replaced or superseded copies without writing anything. Each pass needs a
  fresh preview and a new output file. A development-only
  `WPT_DEV_EDIT_COPY_SAVE_SEQUENCE` list can script successive save destinations.
- Added **Locate original** to the desktop binder (review bar, and Tools on touch
  and narrow windows). A reviewed source that was moved or renamed can be pointed
  at its new file without the older two-file open. It uses the existing file
  chooser and probe and adopts a file only when its SHA-256, size, kind and page
  count match what was reviewed. A wrong file, a cancel, a missing saved identity
  or a binder that changed meanwhile leaves the binder, the undo and redo history
  and the destination untouched. Success changes only that source's path, is not
  saved until Save, and keeps earlier undo and redo working. `verify:locate-original`
  covers it headlessly. Development builds in the private background mode accept
  `WPT_DEV_RELINK_SOURCE` (path-delimited answers, empty means Cancel) for UI tests.
  The change commits through a pure, replay-safe update that rechecks the binder
  generation, the source's recorded identity and original path, eligibility and the
  exact chosen file against the newest state. Undo and redo are rewritten and
  success is announced only after that commit, so a competing relink, a different
  document, or a removed source is refused without changing anything.
- Save or Copy after a reviewed source was renamed or moved now says the source is
  missing and points to **Locate original**, with no raw path. Other missing-file
  and destination failures keep their own messages.
- Added a read-only recipient-page preview: the engine command
  `recipient_page_preview` and the MCP tool `binder_recipient_page_preview`
  render one physical page of the real flattened export, including any printable
  index pages, as a bounded PNG without writing a PDF or changing the binder.
- Edit a copy's original-font final word may now be respelled with a different number
  of letters on a line that already qualified for a width change, when the whole word
  sits in the run's last string with no spacing number inside or after it. No leading
  letter of the old word has to survive (for example "rate" to "draft"). Every new
  letter is a proven letter the font already embeds, at least one letter remains, and
  the preview re-proves the room to the neighbor and page edge, the unchanged text and
  spacing before the word, the shifted text positions after the run, the visible ink of
  every removed and inserted letter, and every pixel outside the new word. Targets
  advertise the offered letters and length limits; other runs keep the same-length
  options and refusals.
- Edit a copy's original-font final word may now have just its initial letter
  capitalized (for example "rate" to "Rate") on a line that qualified for a width
  change, when the font's own subset provably embeds that capital exactly once, as the
  same glyph and advance as the trusted LiberationSans reference. Targets advertise the
  one offered capital. The preview runs the full width-change proof (predicted origins
  and ink, clear space to the neighbor and page edge, objects in the swept band, the
  letter's own ink, and every pixel and glyph outside the word), still writes only a
  separate new output, and keeps exact restore. A missing, ambiguous or unproven
  capital, any other case or letter change, a length change with a capital, and
  unsafe spacing keep the refusal.
- Added a binder-owned compilation handoff with input hashes/dispositions,
  agent-reported checks and source references, and findings without page targets.
  These findings appear in Review, MCP queues and send-out preflight; humans can
  resolve them while retaining the preparation record. MCP records a handoff once
  in a fresh unsaved binder with `binder_record_handoff`.
- Added a reproducible synthetic engagement acceptance packet, an opt-in external
  Claude Code runner, an independent artifact verifier, and a compilation skill.

### Changed

- `recipient_page_preview` now requires the probe SHA-256 identity of every
  source that contributes a page, in the plan's `source_fingerprints`. A path-only
  plan is refused with `RECIPIENT_PREVIEW_SOURCE_IDENTITY_REQUIRED` instead of
  previewing a file replaced since the plan was made. Direct callers should probe
  each source, keep the fingerprints in the plan and export that same plan. The
  MCP tool and the desktop app already supply them; ordinary export is unchanged.
- Printed-figure selection and `binder_append_found_figure` now keep the sign of
  accounting-style PDF figures whose parentheses or trailing minus are separate
  text: `( 123.45 )` and `123.45 -` link as negative amounts with a source
  rectangle on just the sign and amount. Ambiguous, contradictory, hidden,
  clipped, graphic-only, overlapping or disjoint signs, a detached leading minus
  and `CR`/`DR` markers are refused rather than read as a positive amount.
- Footed calculator tapes on touch and narrow windows keep every evidence row
  reachable: the keypad is the single scroller, the title and memory controls
  stay pinned (memory scrolls on short screens), and rows keep 44px targets.
- Session format v6 preserves filing decisions in handoff version 2, alongside
  section dividers; this build continues to read v1-v5 binders and older handoffs.
  Earlier builds refuse new editable saves.
- Compilation inputs retain filing reasons and quotes verified against their
  own pages. Missing or unverifiable support moves the input to Needs filing
  before the cover is generated and creates one unresolved input review item.
  Review exposes the proposed section and source evidence; quote verification
  does not establish the correctness of the agent's interpretation.
- Shortened compilation covers by linking to page review notes instead of
  repeating them, and tightened compilation instructions around actionable
  findings, unreadable inputs and superseded versions.
- Expanded the engagement verifier to check source hashes, dispositions,
  evidence provenance, bookmark order and actual annotation footprints.
- Advanced the embedded session format to v4 so earlier builds refuse the new
  compilation record rather than silently discarding it. v1-v3 binders remain readable.

- Added a visible Review binder entry above the document. Empty review queues
  now say "No flagged findings" and show pages without review status; Coverage
  separates AI-proposed statuses from human statuses. The review drawer receives
  keyboard focus, contains Tab navigation, and returns focus when closed.
- Recorded the engagement-compilation direction, external-agent boundary,
  binder-owned handoff, prior-year reference, and fresh-binder scope in DECISIONS.md.

### Fixed

- Imported bookmarks keep their native destination view (XYZ with empty axes and
  zoom, Fit, FitB, FitH, FitBH, FitV, FitBV, FitR) instead of always opening as
  Fit. Internal named destinations are resolved to explicit ones. The page is
  remapped through reorder, insert, delete, repeat, save and reopen; a re-targeted
  or newly authored bookmark stays page-level. Web, launch, script, remote and
  chained actions are never carried into a binder, and import (desktop and
  agent) reports bookmarks that could not be kept exactly. No format change:
  older binders still open with page-level destinations.
- Calculator tape captions and drags are now undoable. A focused caption edit
  and a drag each make one undo step while the binder updates live. A tap, an
  unchanged caption, a drag back to the start, or a cancelled drag adds no step
  and keeps the undo and redo history intact.
- Inspector notes, author initials and stamp text now update the binder while
  typing, so changing selection cannot discard an edit. Each focused edit is
  one undo step; Escape cancels it without overwriting a later external update.
  Cmd/Ctrl+S also saves from a focused inspector field.
- Saving a plain PDF or importing another binder now preserves its existing
  LedgerPDF annotations. Imported ownership metadata is retained as provenance,
  so both current and older cleanup logic leave those source marks alone on
  reopen. Current editable marks still replace their prior generation, and
  deleting one does not restore it on the next save.

- Review pass 2026-10-20 (fresh-eyes review):
  - Quitting no longer deletes the autosave, drops the working copy and
    releases the binder lease *before* the unsaved-changes prompt; cleanup
    moved from `before-quit` to `will-quit`, and Cmd+Q followed by "Discard
    changes" now finishes quitting on macOS instead of leaving a windowless app.
  - A lost binder lock (sync client removing the hidden lock folder, a share
    stalling past 30 s) logs instead of raising an uncaught exception that
    showed a crash dialog in the app or killed the MCP process.
  - Live agent access start/stop is serialized, so a double-click on the
    toggle cannot orphan a socket or delete the endpoint file under a handle
    that says on. The live token is compared in constant time.
  - Rotating a page now carries its marks, tapes, shapes and link rects with
    it. Before, the page turned under the annotations and the export drew
    them over different content. Covered by five new model checks.
  - One page that fails to render shows its error in its own slot; it no
    longer blanks the whole binder until reopen. Failed document, image and
    link loads are no longer cached as permanent failures.
  - Closing a binder destroys its pdf.js document in the worker and clears
    its link hit regions, so a reopened binder no longer shows the previous
    binder's links.
  - After an undo or revert removed the active tape, Esc, Delete, arrows and
    the tool letters were swallowed; the keyboard gate now follows the tape
    that exists. Modifier shortcuts and Tab pass through a focused tape card.
    Holding Delete or `[`/`]` no longer cascades through pages.
  - MCP `binder_read_page`, `binder_find` and `binder_read_cells` now check
    the approved folders at read time, as the server header and README state;
    sources that entered a live session from outside those folders, or whose
    folder was removed later, were readable. `binder_add_cover` refuses to
    write through a symbolic link. README tool count corrected to 38.
  - Engine: `read_session` falls back to the page-level copy when the
    document-level copy is damaged, instead of reporting "no session" with an
    intact copy present. Probe tolerates null `/Annots` entries and non-JSON
    private data. CSV row and column truncation is reported, chart sheets
    are skipped with a warning instead of aborting the import, and read-only
    workbooks re-measure their own dimensions so a wrong `<dimension>` tag no
    longer drops rows. A sheet that would exceed the per-sheet page cap is
    refused loudly instead of silently truncated. A killed engine now runs
    its cleanup and removes temp files. OCR settings (`WPT_TESSERACT`,
    `WPT_OCR_ENGINE`, `TESSDATA_PREFIX`) reach the engine. Fixed an unbound
    variable when a page rendered empty for OCR.
  - A second launch with a relative path resolves it against that launch's
    working directory.

- Compilation section headings now group imported document bookmarks through
  `binder_add_section`, preserving their nested outlines and page order.
- Evidence references display the worksheet name once in Review and generated
  covers, including references already qualified with a sheet name.
- `binder_find` now reserves room for the whole mark and nearby text, using
  displayed page dimensions. It reports when no nearby position fits instead
  of clamping a mark onto the page edge. Optional `markSize` controls clearance.
- Automatic ties use 14-point marks by default, with matching link areas, so
  adjacent workpaper rows remain distinct. Callers can request another size.
- Footing stamps sit outside their calculator tapes using the tape's actual
  height; the tape no longer paints over the stamp.
- Bundle the handoff validator into Electron main so the packaged app starts
  without relying on development-only `node_modules`.
- Prevented a delayed mark-size preference response from replacing a newer
  placement size while a reviewer resizes and immediately places another mark.

### Security

- Updated Electron to 43.8.7, the MCP SDK to 1.32.2, Vite to 7.3.8 and their
  transitive dependencies within the existing version ranges; only the lockfile
  changed. `npm audit --omit=dev` reports no known vulnerabilities.

### Documentation

- Reordered the README so the architecture, verification approach and
  development model come before the professional-considerations sections, and
  added a source map. The Linux suite now also runs on `main`.

## [0.3.1] - 2026-08-17

### Added

- Added a crash-recovery choice when a newer hidden autosave is found. Review
  marks, notes, shapes, tapes, statuses, and journal work can be recovered into
  the open binder and remain dirty until the reviewer saves.

### Fixed

- Preserved recovery evidence when the reviewer cancels an open or when the
  autosave is corrupt or contains unsaved page-order, rotation, add/remove, or
  bookmark changes. Those structural changes are stopped with an explicit
  warning instead of being rebound to the wrong physical pages or discarded
  silently.

## [0.3.0] - 2026-08-15

### Added

- Remembered placement size separately for each mark and lettered stamp, as a
  per-user preference that survives reopening the app without altering binders.
- Added a placeable date stamp for people and MCP agents. It records the local
  calendar day separately from the UTC placement timestamp, exports and
  flattens like other marks, and cannot be backdated through editable text.

### Changed

- Advanced the embedded session format to v3 for the new date-mark record.
  Older v1/v2 binders remain readable; builds that only understand v2 reject a
  v3 binder explicitly instead of silently drawing a date mark as a tick.
- Bound live agent access to the exact binder window that enabled it. Closing
  that window now ends the socket rather than reopening a blank session under
  the same connection.

### Fixed

- Preserved clickable connector and binder-tie links when a saved binder is
  reopened, while removing the prior generated links from its working copy so
  repeated saves neither drop nor duplicate PDF link annotations.
- Queued live-agent calls until the renderer has registered its listener, and
  replaced the blocking unsaved-changes close dialog with an asynchronous one
  that immediately tells agents what is blocking them instead of timing out.

## [0.2.1] - 2026-08-14

### Changed

- Kept agent-proposed Reviewed and N/A statuses in the human review queue until
  a person confirms them, instead of allowing agent work to close its own
  review requirement.

### Fixed

- Preserved filled PDF form fields and generated missing appearances during
  export, and surfaced successful-engine warnings that were previously lost.
- Refused multi-page image files instead of silently importing only their first
  frame, with conversion-to-PDF guidance in the error.
- Kept live-agent run state out of desktop sessions, saves, autosaves and
  exports; reset that state when the desktop switches binders; and attributed
  agent-set page statuses explicitly rather than printing them as human work.
- Prevented a live agent from replacing the binder on screen with a new empty
  binder, and rebased asynchronous imports and legend generation onto the
  latest live session so concurrent work is not lost.
- Opened Windows and Linux file-association launches correctly when the app is
  cold, and refused macOS agent-registration commands from temporary DMG or
  translocated paths.
- Aligned the frozen engine and embedded binder provenance version with the app
  release version, with source and packaged version-match checks.
- Described structural-only agent runs as having nothing to undo instead of
  claiming they had already been reverted.

## [0.2.0] - 2026-08-13

### Added

- Added a Review Center that brings open notes and crosses, source coverage,
  page-status progress, connector integrity, and agent-run history into one
  reviewer workflow with direct page jumps and run-level undo.
- Added a send-out preflight before permanent flattened copies are created,
  separating items that need attention from advisories and requiring an
  explicit second confirmation to send with open review items.

### Changed

- Made reviewer decisions time-aware: Reviewed or N/A resolves findings that
  existed when the status was applied, while a later finding reopens the page
  without deleting the earlier review evidence.

## [0.1.4] - 2026-08-12

### Fixed

- Replaced the ambiguous `by AI` status with an `AI-created items` total and
  displayed shapes alongside marks and tapes, so every page item contributing
  to the total is visible.
- Distinguished logged agent actions from the items still present in a binder,
  and made each run's Undo count match every mark, tape, shape, link, and
  bookmark that Undo will actually remove.

## [0.1.3] - 2026-08-12

### Fixed

- Detect LedgerPDF copies whose marks were flattened into permanent page
  content and warn before opening them as a new binder, so a printed note icon
  is not mistaken for a broken clickable comment. Existing flattened copies are
  recognized as well as newly created ones.

## [0.1.2] - 2026-08-12

### Added

- Let `binder_export` replace its own prior export at the same canonical path
  only when the file's SHA-256 still matches the provenance recorded in this
  binder's journal. Modified, unrelated, symlinked, or mid-export replacement
  files remain protected.

## [0.1.1] - 2026-08-11

### Security

- Made the visible approved-folder list authoritative and removed environment
  overrides for it from the shipped application.
- Added cross-process binder leases and live revision checks so concurrent
  agents or a user-and-agent race fail safely instead of replacing newer work.
- Prevented standalone agents from silently overwriting unrelated existing
  binders, exports, or cover memos.

### Fixed

- Made every new/reopened window query authoritative live-agent state so the
  indicator cannot display "off" while the local socket is active.
- Clarified that the status-bar switch controls only the binder on screen and
  that approved folders grant persistent standalone read/write access.
- Made long mark and shape notes wrap in the inspector instead of clipping.
- Made OCR fall back to Tesseract when macOS Vision is installed but fails at
  runtime, while still reporting which engine produced the reading.

## [0.1.0] - 2026-08-11

Initial public alpha.

### Security

- Disabled PDF-embedded scripting and upgraded PDF.js to a patched release.
- Enforced owner-only, atomic binder working copies on POSIX.
- Enforced approved-folder boundaries on live agent pushes and bounded local
  socket messages.

### Packaging

- Made release builds clean-output-first and required the MCP server bundle.
- Added project licensing and third-party notices to packaged applications.
- Added platform-independent MCP registration and complete macOS notarization
  credential handling.

[Unreleased]: https://github.com/charliebarmore/ledgerpdf/compare/v0.3.1...HEAD
[0.3.1]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.3.1
[0.3.0]: https://github.com/charliebarmore/ledgerpdf/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.2.1
[0.2.0]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.2.0
[0.1.4]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.1.4
[0.1.3]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.1.3
[0.1.2]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.1.2
[0.1.1]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.1.1
[0.1.0]: https://github.com/charliebarmore/ledgerpdf/releases/tag/v0.1.0
