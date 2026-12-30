#!/bin/bash
# Isolated host and unsigned iPad checks for native, session-only tape evidence.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset PYTHONOPTIMIZE
export PYTHONDONTWRITEBYTECODE=1
py=engine/.venv/bin/python
sim="${1:?Supply a dedicated, booted iPad simulator UUID}"
run="$(mktemp -d "${TMPDIR:-/tmp}/ledger-source.XXXXXX")"
echo "Evidence in $run"
git rev-parse HEAD > "$run/head.txt"
xcrun simctl list devices booted -j > "$run/devices.json"
python3 - "$run/devices.json" "$sim" <<'PY'
import json, sys
with open(sys.argv[1]) as file:
    devices = json.load(file)["devices"]
if not any(d["udid"] == sys.argv[2] and d["state"] == "Booted"
           and d.get("deviceTypeIdentifier", "").startswith("com.apple.CoreSimulator.SimDeviceType.iPad-")
           for group in devices.values() for d in group):
    raise SystemExit("Expected the UUID of a dedicated booted iPad simulator")
PY
manifest="$PWD/ipad/Tests/source-fixtures.sha256"
"$py" ipad/Tests/make_source_fixture.py "$run/control"
(cd "$run/control" && shasum -a 256 -c "$manifest")
models=(ipad/LedgerPDFReader/{LocalPDF,OfflinePDFOutline,OfflinePDFSearch,ReaderPageLabels,ReaderPageLinks,ReaderComments,ReaderFootingExceptions,FootingStrictJSON,PDFNoteCopy,PDFHighlightGeometry,NoteFilePublisher,CalculatorTape,NativeTapeSource}.swift)
swiftc -j 4 "${models[@]}" ipad/Tests/NativeTapeVerifier.swift -lz -o "$run/check"
"$run/check" "$run/control" | tee "$run/host.log"
(cd "$run/control" && shasum -a 256 -c "$manifest")
"$py" ipad/Tests/make_footing_fixture.py "$run/footing" > "$run/fixtures.log"
mkdir "$run/seed"
cp "$run/control/Evidence.pdf" "$run/seed/"
cp "$run/footing/ledgerpdf-footing-test.pdf" "$run/seed/"
(cd "$run/seed" && shasum -a 256 Evidence.pdf ledgerpdf-footing-test.pdf) > "$run/seed.sha256"
build=(xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader
    -configuration Debug -destination "platform=iOS Simulator,id=$sim"
    -derivedDataPath "$run/dd" CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO)
"${build[@]}" build-for-testing > "$run/build.log" 2>&1 || { tail -30 "$run/build.log"; exit 1; }
xcrun simctl install "$sim" "$run/dd/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
documents() {
    echo "$(xcrun simctl get_app_container "$sim" org.ledgerpdf.reader data)/Documents"
}
dest="$(documents)"
mkdir -p "$dest"
for file in Evidence.pdf ledgerpdf-footing-test.pdf; do
    if [[ -e "$dest/$file" || -L "$dest/$file" ]]; then
        echo "Refusing to replace $file. Use a dedicated simulator with empty fixture paths." >&2
        exit 1
    fi
done
cp "$run/seed/"*.pdf "$dest/"
(cd "$dest" && shasum -a 256 -c "$run/seed.sha256")
rc=0
"${build[@]}" -parallel-testing-enabled NO -only-testing:ReaderUITests/TapeSourceUITests \
    -resultBundlePath "$run/source.xcresult" test-without-building 2>&1 | tee "$run/tests.log" || rc=$?
(cd "$(documents)" && shasum -a 256 -c "$run/seed.sha256") | tee "$run/source-check.log"
xcrun xcresulttool get test-results summary --path "$run/source.xcresult" > "$run/summary.json"
xcrun xcresulttool export attachments --path "$run/source.xcresult" --output-path "$run/captures"
test "$rc" -eq 0
python3 - "$run/summary.json" <<'PY'
import json, sys
with open(sys.argv[1]) as file:
    summary = json.load(file)
if summary['passedTests'] != 5 or summary['failedTests'] or summary['skippedTests']:
    raise SystemExit('Expected five passing source-link UI tests with no skips')
PY
