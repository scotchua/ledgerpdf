#!/bin/bash
# Reader regression suite on an empty, dedicated iPad simulator. This is a
# prerequisite for Stage 2. Physical checks and layout acceptance are separate.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset PYTHONOPTIMIZE
: "${STAGE2_SIM:?set the dedicated booted iPad simulator UUID}"
run="$(mktemp -d "${TMPDIR:-/tmp}/ledger-reader-stage2.XXXXXX")"
fixtures="$run/fixtures"
seed="$run/seed"
echo "Evidence in $run"
mkdir -p "$seed/Second" "$fixtures"
export PYTHONDONTWRITEBYTECODE=1
py=engine/.venv/bin/python

xcodebuild -version > "$run/xcode.txt"
xcrun simctl list devices booted -j > "$run/devices.json"
python3 - "$run/devices.json" "$STAGE2_SIM" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    devices = json.load(stream)["devices"]
assert any(
    item["udid"] == sys.argv[2] and item["state"] == "Booted"
    and item.get("deviceTypeIdentifier", "").startswith("com.apple.CoreSimulator.SimDeviceType.iPad-")
    for group in devices.values() for item in group
), "Use a dedicated booted iPad simulator UUID"
PY
git rev-parse HEAD > "$run/head.txt"
git status --porcelain=v1 > "$run/status-before.txt"
git diff --binary HEAD > "$run/tracked-before.patch"
# Independently export twice. Both desktop runs must pass their real-PDF tests.
(cd app && npm run build:mcp) > "$run/mcp-build.log"
for i in 1 2; do
  (cd app && node scripts/verify-stated-total-mcp.mjs --ipad-links-fixture "$run/raw$i.pdf") | tee "$run/desktop$i.log"
  "$py" ipad/Tests/make_tape_links_fixture.py "$run/raw$i.pdf" "$run/links$i.pdf"
done
cmp "$run/links1.pdf" "$run/links2.pdf"
GENUINE_TAPE_FIXTURE="$run/links1.pdf"
"$py" -c 'from importlib.metadata import version; import sys, pikepdf; print(sys.version); print("libqpdf", pikepdf.__libqpdf_version__); print("pikepdf", version("pikepdf"), "reportlab", version("reportlab"))' > "$run/fixture-versions.txt"
test "$(shasum -a 256 "$GENUINE_TAPE_FIXTURE" | cut -d ' ' -f 1)" = \
  '8259ce008707fa76a185f2d4ccec8b78e11c408f96072d3e0e0a06faabfc4e6e'

"$py" ipad/Tests/make_fixture.py "$fixtures/ledgerpdf-reader-test.pdf"
"$py" ipad/Tests/make_outline_fixture.py "$fixtures/ledgerpdf-outline-test.pdf"
"$py" ipad/Tests/make_find_fixture.py "$fixtures/ledgerpdf-find-test.pdf"
"$py" ipad/Tests/make_page_links_fixture.py "$fixtures/ledgerpdf-page-links-test.pdf"
"$py" ipad/Tests/make_comments_fixture.py "$fixtures/ledgerpdf-comments-test.pdf"
"$py" ipad/Tests/make_page_label_fixture.py "$fixtures/labels"
"$py" ipad/Tests/make_note_fixture.py "$fixtures/notes"
"$py" ipad/Tests/make_footing_fixture.py "$fixtures/footing"
"$py" ipad/Tests/make_intake_fixtures.py "$fixtures/intake"
"$py" ipad/Tests/make_binder.py "$seed/ledgerpdf-open-benchmark.pdf"
"$py" ipad/Tests/verify_binder.py "$seed/ledgerpdf-open-benchmark.pdf" "$run/renders" \
    --expected-sha256 1eb89354ab21253fd42d14fbfe61aa4c715c3fc1cb5e95ede8eb92934224279f
cp "$fixtures/intake/"{Locked,Oversize}.pdf "$seed/"
cp "$fixtures/ledgerpdf-reader-test.pdf.remote-open.pdf" "$seed/Action.pdf"
swift ipad/Tests/make_tape_statement.swift "$seed/Statement.pdf"
swift ipad/Tests/make_tape_statement.swift "$seed/Second/Statement.pdf" --replacement
(
  cd "$fixtures"
  find . -type f -name '*.pdf' -print | LC_ALL=C sort |
    while IFS= read -r file; do shasum -a 256 "$file"; done
) > "$run/generated-inputs.sha256"

# Host-side verifiers. Each gets its own binary because each defines @main.
models=(ipad/LedgerPDFReader/{LocalPDF,OfflinePDFOutline,OfflinePDFSearch,ReaderPageLabels,ReaderPageLinks,ReaderComments,ReaderFootingExceptions,FootingStrictJSON,PDFNoteCopy,PDFHighlightGeometry,NoteFilePublisher}.swift)
verify() {
  local name="$1"
  shift
  swiftc -j 4 "${models[@]}" "ipad/Tests/$name.swift" -lz -o "$run/$name"
  "$run/$name" "$@" | tee "$run/$name.log"
}
verify ReaderIntakeVerifier "$fixtures/intake"
verify LocalPDFVerifier "$fixtures/ledgerpdf-reader-test.pdf"
verify OfflinePDFOutlineVerifier "$fixtures/ledgerpdf-outline-test.pdf"
verify OfflinePDFSearchVerifier "$fixtures/ledgerpdf-find-test.pdf"
verify ReaderPageLabelVerifier "$fixtures/labels"
verify ReaderPageLinksVerifier "$fixtures/ledgerpdf-page-links-test.pdf" "$GENUINE_TAPE_FIXTURE"
verify ReaderCommentsVerifier "$fixtures/ledgerpdf-comments-test.pdf"
verify ReaderFootingVerifier "$fixtures/footing"
"$py" -m unittest ipad.Tests.test_footing_fixture 2>&1 | tee "$run/footing-fixture.log"
swiftc ipad/LedgerPDFReader/CalculatorTape.swift ipad/Tests/TapeVerifier.swift -o "$run/TapeVerifier"
"$run/TapeVerifier" | tee "$run/TapeVerifier.log"
(cd "$fixtures" && shasum -a 256 -c "$run/generated-inputs.sha256")

cp "$fixtures"/ledgerpdf-{reader,outline,find,page-links,comments}-test.pdf "$seed/"
cp "$GENUINE_TAPE_FIXTURE" "$seed/ledgerpdf-tape-links-test.pdf"
cp "$fixtures/ledgerpdf-comments-test.pdf.empty.pdf" "$seed/ledgerpdf-comments-empty.pdf"
cp "$fixtures/ledgerpdf-comments-test.pdf.saved-note.pdf" "$seed/ledgerpdf-comments-note.pdf"
cp "$fixtures/notes/ordinary.pdf" "$seed/ledgerpdf-note-test.pdf"
for variant in test empty omitted corrupt fallback conflict geometry ordinary; do
  cp "$fixtures/footing/ledgerpdf-footing-$variant.pdf" "$seed/"
done
(
  cd "$seed"
  find . -type f -name '*.pdf' -print | LC_ALL=C sort |
    while IFS= read -r file; do shasum -a 256 "$file"; done
) > "$run/seed.sha256"

build=(xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader
  -configuration Debug -destination "platform=iOS Simulator,id=$STAGE2_SIM"
  -derivedDataPath "$run/dd" CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO)
"${build[@]}" build-for-testing 2>&1 | tee "$run/build.log"
xcrun simctl install "$STAGE2_SIM" "$run/dd/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
documents="$(xcrun simctl get_app_container "$STAGE2_SIM" org.ledgerpdf.reader data)/Documents"
test ! -e "$documents/Missing.pdf" && test ! -L "$documents/Missing.pdf" || exit 1
while IFS= read -r -d '' file; do
  relative="${file#"$seed/"}"
  if [[ -e "$documents/$relative" || -L "$documents/$relative" ]]; then
    echo "Fresh simulator required. Existing seed path $relative" >&2
    exit 1
  fi
done < <(find "$seed" -type f -name '*.pdf' -print0)
mkdir -p "$documents"
cp -R "$seed/." "$documents/"
(cd "$documents" && shasum -a 256 -c "$run/seed.sha256")
selection=()
for suite in ReaderUITests OutlineUITests FindUITests PageLabelUITests PageLinksUITests \
             ReadingRulerUITests CommentUITests FootingUITests TapeUITests TapeGateTests IntakeUITests ReaderKeyboardUITests ReaderLifecycleUITests ReaderWindowUITests; do
  selection+=("-only-testing:ReaderUITests/$suite")
done
test_status=0
"${build[@]}" -parallel-testing-enabled NO "${selection[@]}" \
  -resultBundlePath "$run/reader.xcresult" test-without-building 2>&1 | tee "$run/tests.log" || test_status=$?
documents="$(xcrun simctl get_app_container "$STAGE2_SIM" org.ledgerpdf.reader data)/Documents"
(cd "$documents" && shasum -a 256 -c "$run/seed.sha256") | tee "$run/post-test-source-check.log"
xcrun xcresulttool get test-results summary --path "$run/reader.xcresult" > "$run/summary.json"
xcrun xcresulttool get test-results tests --path "$run/reader.xcresult" > "$run/test-tree.json"
xcrun xcresulttool export attachments --path "$run/reader.xcresult" --output-path "$run/captures"
git status --porcelain=v1 > "$run/status-after.txt"
git diff --binary HEAD > "$run/tracked-after.patch"
cmp "$run/status-before.txt" "$run/status-after.txt"
cmp "$run/tracked-before.patch" "$run/tracked-after.patch"
test "$test_status" -eq 0
python3 - "$run/summary.json" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    result = json.load(stream)
assert result["passedTests"] == 39 and not result["skippedTests"] and not result["failedTests"], result
PY
