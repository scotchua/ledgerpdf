# LedgerPDF iPad reader prototype

This is an offline, read-only iPad PDF reader. It opens a local PDF through a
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

**Find** searches the saved text layer offline. Press Command-F or tap the
magnifying glass, enter a word or phrase, then select the result by physical
page, original label and surrounding line. Previous and Next move among
occurrences. Close Find to give the page more room while keeping the selected
text highlighted. Scans without a saved text layer need OCR before Find can
read them. The search reports incomplete coverage when it reaches a limit.

The app uses only Apple PDFKit, CoreGraphics, Foundation, SwiftUI, and UIKit.
It does not expose editable workpaper sessions, private review status or
notes, annotation editing, OCR, or external link opening. Phone, web, and
physical iPad use are outside this tested prototype.

## Reproduce the synthetic Simulator check

The fixture generator uses the already installed Python test environment
(ReportLab and pikepdf); those are not app dependencies.

```sh
engine/.venv/bin/python ipad/Tests/make_fixture.py /tmp/ledgerpdf-reader-test.pdf
engine/.venv/bin/python ipad/Tests/make_outline_fixture.py /tmp/ledgerpdf-outline-test.pdf
engine/.venv/bin/python ipad/Tests/make_find_fixture.py /tmp/ledgerpdf-find-test.pdf
# Use an installed, booted iPad simulator. Replace this value with its UDID.
sim_id='<UDID>'
build_dir="$(mktemp -d)"
xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader \
  -configuration Debug -destination "id=$sim_id" -derivedDataPath "$build_dir" \
  CODE_SIGNING_ALLOWED=NO build
xcrun simctl install "$sim_id" "$build_dir/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
container="$(xcrun simctl get_app_container "$sim_id" org.ledgerpdf.reader data)"
cp /tmp/ledgerpdf-reader-test.pdf "$container/Documents/ledgerpdf-reader-test.pdf"
cp /tmp/ledgerpdf-outline-test.pdf "$container/Documents/ledgerpdf-outline-test.pdf"
cp /tmp/ledgerpdf-find-test.pdf "$container/Documents/ledgerpdf-find-test.pdf"
xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader \
  -configuration Debug -destination "id=$sim_id" -derivedDataPath "$build_dir" \
  -parallel-testing-enabled NO CODE_SIGNING_ALLOWED=NO test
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
