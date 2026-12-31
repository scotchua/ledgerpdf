# LedgerPDF iPad reader prototype

This offline iPad app reads an original PDF and can save a separate annotated
copy. It opens a local PDF through a
security-scoped, coordinated read into an immutable snapshot (128 MiB limit).
It shows physical page position and native PDF page labels, including blank,
Unicode, and duplicate labels. PDFKit renders the visible CropBox, rotation,
and saved static annotation appearances. Only explicit internal GoTo links
are touchable. Back returns to the prior reading position. External link actions and PDF
scripts are never dispatched by the reader.

**Outline** displays the bookmarks saved in the PDF. Expand a heading to
see its entries, then select a destination by title, physical page and
original page label. A wide landscape window keeps the outline beside the
page. Smaller windows show a sheet. Back restores the reading location and
zoom from before the jump. External actions and unrecognized destinations
appear as unavailable. The reader reports when an outline exceeds its limits.

Tap **Page labels…** beside the current label, or press Command-L, to
browse the PDF’s original labels. Type a complete, case-sensitive label or
choose **Blank labels only**. Duplicate labels list each physical page
separately. Pick the intended row, then use **Back** to restore the previous
zoom and reading position. Physical page entry remains available. The browser
reports omitted pages when a viewer label disagrees with the saved label
table, or when more than 5,000 physical pages would need to be scanned.

**Reading ruler** places a horizontal guide across the page. Tap the ruler
beside the original page label or press Shift-Command-R. Drag its yellow
handle to the row you want to follow. The line stays at that height while
you zoom or pan. VoiceOver can adjust the handle in small steps, and a
focused handle responds to the Up and Down arrow keys. The ruler hides
during note placement. Opening another PDF starts with the ruler off.

**Find** searches the saved text layer offline. Press Command-F or tap the
magnifying glass, enter a word or phrase, then select the result by physical
page, original label and surrounding line. Previous and Next move among
occurrences. Close Find to give the page more room while keeping the selected
text highlighted. Scans without a saved text layer need OCR before Find can
read them. The search reports incomplete coverage when it reaches a limit.

To keep a highlight, select the intended Find occurrence and tap **Highlight
result**. Inspect the actual highlighted page in the preview, enter a new PDF
filename, and choose a folder in Files. The new annotation is a standard
yellow PDF highlight. A match that wraps across lines gets a separate
highlight band for each line. Other occurrences are left alone.

The first version supports up to four lines and 256 printable ASCII characters
of dark, horizontal, left-to-right text, with at least two letters or digits
per line. Rotated pages qualify when the text reads horizontally on screen.
LedgerPDF checks individual character positions and rendered ink on both the
original and the reopened copy. Pages with images, arbitrary graphics,
invisible text or uncertain character positions show an explanation. The
writer also checks the file eligibility used for **Add note**. The original
PDF stays at its original location.

**Links on this page** lists verified internal PDF destinations on the current page.
Open it from the reader or press **Command–Shift–K**. Choose the annotation
number and destination page to follow a link. A calculator tape’s figure link
shows the printed source region. **Back** returns to the part of the original
page that you were reading. The list reports omitted or overlapping links.
External links and actions stay outside this list.

**Footing exceptions** (Command–Shift–E) lists the footing findings saved in a
LedgerPDF binder, offline and read-only. A finding stays outstanding whatever
the page status, marks, tape or follow-ups say. A finding on a live page opens
that physical page, found from the page's stable ID; Back returns to your place.
A finding whose page was removed appears as its own row with the former page and
label and has no jump, even if another page now has that number or label. The
reader reads the session from both saved copies (document attachment and page
attachment), checks the envelope, the session checksum (over the exact saved
bytes of Python's compact, sorted, ASCII-escaped session) and the page-geometry
fingerprint with its page count, and uses a surviving copy when the other is
damaged. It says "Cannot confirm" and never reports a clean state when the
session is absent, unreadable, unsupported, omits the register, has two copies
that disagree, or has damaged entries. If the page layout changed since saving,
the findings stay listed and jumps are turned off. The same applies when
the page stamps do not match the saved page IDs and binder token in order.
Two otherwise intact copies must agree on the page token and evidence
metadata. These checks establish page identity for the register. They do
not verify the individual figures in a saved desktop tape.
See [Calculator Tape](CalculatorTape.md) to link a native Find result in
the current session. Only binders written in
session formats 8 to 13 are eligible. The reader verifies ordinary, single-revision
PDFs with a classic cross-reference table and a plain or single Flate session
stream. The actual stored and decoded attachment must each fit within 16 MiB.
The reader opens files up to 128 MiB. The panel checks up to 100,000
cross-reference slots and 10,000 physical pages, and displays up to 2,000
findings. The session must retain the desktop writer's JSON encoding.

Another PDF app may append a revision when it saves a comment or rewrite the
file using compressed objects or linearization. A binder in these formats can
still open for reading, but the panel shows “Cannot confirm.” Use a fresh
editable LedgerPDF export to review the findings. The iPad’s note-copy tool
accepts ordinary PDFs and declines binders with saved attachments.

The synthetic binders come from the real engine writer:
`engine/.venv/bin/python ipad/Tests/make_footing_fixture.py <dir>` writes the
`ledgerpdf-footing-*.pdf` files that the Debug-only `--reader-footing-*-fixture`
launch arguments open from Documents (copy them in as above). `FootingUITests`
is the functional check. Without installing anything, the fixture input contract
is checked with `python3 -m unittest ipad.Tests.test_footing_fixture` from the
repository root. `ipad/Tests/ReaderFootingVerifier.swift` is a headless
verifier for the reader and navigation model.

**Add note** places one standard PDF sticky note on an eligible page. Tap the
page, enter the note, and review the preview. Choose a folder in Files and a
new filename to save. Recipients with a PDF annotation viewer can read the
note text. LedgerPDF preserves the original bytes and prior annotations and
checks that the source still matches when it publishes the copy.

**Saved comments** opens the notes and text-markup comments already in the
local PDF. Choose a row by its physical page, page label and annotation number.
The reader outlines the selected annotation. **Back** restores the previous
zoom and reading position. Long comments can be expanded in the list.
The author shown is the name recorded in the PDF. The reader reports omitted
annotations, including hidden annotations, replies and rich-text comments.
It can read a standard note produced by **Add note** after the copy is reopened.

**Draw on a copy** opens a fitted view of the current physical page. Draw in
blue with one finger or Apple Pencil. **Undo last stroke** and **Clear draft**
change the drawing before you save. An accessible button can add a short mark
at the page center. **Preview ink copy** shows the reopened PDF with the ink.
Pick a folder in Files and a new filename to save a separate copy. The copy
contains one standard PDF ink annotation with its own printable appearance.
Each drawing supports 24 strokes and 8,192 points in total.

The note writer supports single-revision, classic cross-reference PDFs up to
32 MiB and 200 pages. Signed, encrypted, tagged, form, attachment, and private
workpaper PDFs remain available for reading when supported by the reader.
Saving a note adds a revision, so another note on that copy is outside this
pilot. LedgerPDF uses the installed Apple frameworks. Physical iPad, Apple
Pencil, and third-party Files provider behavior await device testing.
Ink copies use the same eligible source format and also decline output-intent PDFs.

## Calculator Tape

Choose **Calculator Tape** in an open PDF or use Shift–Command–T.
Use synthetic figures only. The [tape](CalculatorTape.md) stays in the window
unless you choose **Drafts → Save Draft**. A saved snapshot expires 24 hours
after its first save. Reopen the same PDF to resume or discard it.
See the [iPad build roadmap and acceptance gates](ROADMAP.md).

## Reader acceptance checks

Use two fresh, booted iPad simulators. Run these commands from the repository
root. Both runners use unsigned Debug builds, check source hashes, refuse
to replace seeded PDFs and print the location of their evidence.

```sh
STAGE2_SIM="$READER_UUID" bash ipad/Tests/run_reader_regressions.sh
bash ipad/Tests/run_reader_layout.sh "$KEYBOARD_UUID"
```

The first runner uses the desktop app dependencies, the engine virtual
environment and Poppler. It generates two independent flattened synthetic
exports with the desktop acceptance script. The fixture generator fixes
the synthetic review time, assigns form names in paint order and uses a
deterministic document ID. It compares rendered pages after fixing the clock,
and checks all three links against the raw export. The two results must match
byte for byte and meet the digest pinned in ReaderPageLinksVerifier. The
desktop export path and the iPad app do not normalize user files.

Keep the software keyboard available on both simulators. The layout suite
requires at least 1210 points in landscape. An 11-inch iPad Pro (M4) on
iPadOS 27.2 supports the full matrix. Four groups
exercise 96 combinations of constrained reader width, appearance, text size,
keyboard visibility and input validity. Inspect the captures for clipped values.
These checks cover the live view inside a simulator window. Physical window
management, VoiceOver, keyboard traversal and paste need separate evidence
under [the acceptance plan](ROADMAP.md).

The following individual fixture recipes are useful for diagnosis. They do
not establish a complete stage pass.

## Reproduce the synthetic Simulator check

The fixture generator uses the already installed Python test environment
(ReportLab and pikepdf); those are not app dependencies.

```sh
engine/.venv/bin/python ipad/Tests/make_fixture.py /tmp/ledgerpdf-reader-test.pdf
engine/.venv/bin/python ipad/Tests/make_outline_fixture.py /tmp/ledgerpdf-outline-test.pdf
engine/.venv/bin/python ipad/Tests/make_find_fixture.py /tmp/ledgerpdf-find-test.pdf
engine/.venv/bin/python ipad/Tests/make_highlight_fixture.py /tmp/ledgerpdf-highlight-test.pdf
note_fixtures="$(mktemp -d)"
engine/.venv/bin/python ipad/Tests/make_note_fixture.py "$note_fixtures"
# Use an installed, booted iPad simulator. Replace this value with its UDID.
sim_id='<UDID>'
build_dir="$(mktemp -d)"
xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader \
  -configuration Debug -destination "id=$sim_id" -derivedDataPath "$build_dir" \
  CODE_SIGNING_ALLOWED=NO build
xcrun simctl install "$sim_id" "$build_dir/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
container="$(xcrun simctl get_app_container "$sim_id" org.ledgerpdf.reader data)"
cp /tmp/ledgerpdf-reader-test.pdf "$container/Documents/ledgerpdf-reader-test.pdf"
# Tape tests use their own pair on a fresh synthetic simulator.
mkdir -p "$container/Documents/Second"
swift ipad/Tests/make_tape_statement.swift "$container/Documents/Statement.pdf"
swift ipad/Tests/make_tape_statement.swift "$container/Documents/Second/Statement.pdf" --replacement
cp /tmp/ledgerpdf-outline-test.pdf "$container/Documents/ledgerpdf-outline-test.pdf"
cp /tmp/ledgerpdf-find-test.pdf "$container/Documents/ledgerpdf-find-test.pdf"
cp /tmp/ledgerpdf-highlight-test.pdf "$container/Documents/ledgerpdf-highlight-test.pdf"
cp "$note_fixtures/ordinary.pdf" "$container/Documents/ledgerpdf-note-test.pdf"
cp "$note_fixtures/private.pdf" "$container/Documents/ledgerpdf-note-protected-test.pdf"
cp "$note_fixtures/ordinary.pdf" "$container/Documents/ledgerpdf-note-change-test.pdf"
xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader \
  -configuration Debug -destination "id=$sim_id" -derivedDataPath "$build_dir" \
  -parallel-testing-enabled NO -skip-testing:ReaderUITests/TapeGateTests \
  -skip-testing:ReaderUITests/TapeUITests CODE_SIGNING_ALLOWED=NO test
```

The Debug-only `--reader-ui-fixture` launch opens that Documents file.
`ReaderUITests` checks the printed red stamp, explicit link destination after
zoom and pan, Back, labels, and the 90-degree cropped page in both a rotated
session and a cold landscape start. Its screenshots use
`XCUIScreen.main.screenshot()`: this Simulator version serializes
`XCUIApplication.screenshot()` with a false black strip in landscape.

The verified run used an iPad Air 11-inch (M4) Simulator on iOS 27.2.
The outline checks use the Debug-only `--reader-outline-fixture` launch
argument to exercise headings, duplicate titles, unavailable actions and
the return to a zoomed page. Hardware keyboard and VoiceOver behavior on a
physical iPad still need device testing.
The simulator tests run headlessly. To verify the source copy, compare its
SHA-256 with the original fixture after the run.

`FindUITests` uses the separate Debug-only `--reader-find-fixture` argument.
It checks two identical phrases on the same page, a match on a rotated blue
text line, original page labels, keyboard navigation and visible highlights.

`NoteUITests` checks a Unicode sticky note on a rotated, zoomed page, the
accessible placement action, cancellation, and refusal of protected or
changed sources. Recopy the three note fixtures before repeating these tests.

### Review Binder simulation

Open a synthetic PDF and choose **Binder** (Shift–Command–B). Create a review
from the open pages. In **Preparer**, mark pages, add comments and attach
named snapshots of committed calculator entries. Changing the live tape leaves
existing snapshots alone. Switch to **Reviewer** with the role button to raise
findings. In **Queue**, the preparer submits a correction and the reviewer
returns or resolves it. Reviewers sign each page explicitly. Reopening a
finding or changing page evidence removes the affected sign-off.

This is a single-window role simulation. Closing the panel preserves the
review in memory. Replacing the PDF or ending the session loses it. Protected
calculator drafts exclude all binder work. The simulation provides no identity
verification, durable approvals, collaboration or PDF export. See the
[synthetic review checks](Tests/Binder/README.md) for scope and limitations.
