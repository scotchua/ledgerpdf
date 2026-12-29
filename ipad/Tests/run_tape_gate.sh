#!/bin/bash
# Use a dedicated, already booted iPad simulator. Never target a physical device.
set -euo pipefail
cd "$(dirname "$0")/../.."
sim="${1:?Pass a dedicated booted iPad simulator UUID}"
work="$(mktemp -d "${TMPDIR:-/tmp}/ledger-tape.XXXXXX")"
echo "Evidence in $work"
xcrun simctl list devices booted -j > "$work/devices.json"
python3 - "$work/devices.json" "$sim" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    devices = json.load(stream)["devices"]
if not any(d["udid"] == sys.argv[2] and d["state"] == "Booted"
           and d.get("deviceTypeIdentifier", "").startswith("com.apple.CoreSimulator.SimDeviceType.iPad-")
           for group in devices.values() for d in group):
    sys.exit("Expected the UUID of a booted iPad simulator")
PY
swiftc ipad/LedgerPDFReader/CalculatorTape.swift ipad/Tests/TapeVerifier.swift -o "$work/check"
"$work/check"
mkdir "$work/Second"
swift ipad/Tests/make_tape_statement.swift "$work/Statement.pdf"
swift ipad/Tests/make_tape_statement.swift "$work/Second/Statement.pdf" --replacement
cp "$work/Statement.pdf" "$work/ledgerpdf-reader-test.pdf"
build=(xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader
    -configuration Debug -destination "platform=iOS Simulator,id=$sim"
    -derivedDataPath "$work/dd" CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO)
"${build[@]}" build-for-testing
xcrun simctl install "$sim" "$work/dd/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
documents() {
    echo "$(xcrun simctl get_app_container "$sim" org.ledgerpdf.reader data)/Documents"
}
files=(Statement.pdf Second/Statement.pdf ledgerpdf-reader-test.pdf)
dest="$(documents)"
for file in "${files[@]}"; do
    if [[ -e "$dest/$file" ]]; then
        echo "Use a fresh simulator. Refusing to overwrite $file." >&2
        exit 1
    fi
done
mkdir -p "$dest/Second"
for file in "${files[@]}"; do cp "$work/$file" "$dest/$file"; done
(cd "$work" && shasum -a 256 "${files[@]}") > "$work/sources.sha256"
"${build[@]}" -parallel-testing-enabled NO -only-testing:ReaderUITests/TapeGateTests \
    -only-testing:ReaderUITests/TapeUITests -resultBundlePath "$work/check.xcresult" test-without-building
(cd "$(documents)" && shasum -a 256 -c "$work/sources.sha256")
xcrun xcresulttool get test-results summary --path "$work/check.xcresult" > "$work/summary.json"
python3 - "$work/summary.json" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    result = json.load(stream)
if result["passedTests"] != 4 or result["skippedTests"] or result["failedTests"]:
    sys.exit("Expected four passing tests and no skips or failures")
PY
xcrun xcresulttool export attachments --path "$work/check.xcresult" --output-path "$work/captures"
echo "Automated checks passed. Inspect captures against ipad/Tests/TapeGate.md."
