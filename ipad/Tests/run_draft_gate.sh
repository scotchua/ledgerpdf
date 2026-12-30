#!/bin/bash
# Only for a dedicated booted iPad simulator with empty draft and fixture paths.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset PYTHONOPTIMIZE
export PYTHONDONTWRITEBYTECODE=1
sim="${1:?Supply a dedicated booted iPad simulator UUID}"
run="$(mktemp -d "${TMPDIR:-/tmp}/ledger-drafts.XXXXXX")"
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
engine/.venv/bin/python ipad/Tests/make_source_fixture.py "$run/control"
(cd "$run/control" && shasum -a 256 -c "$manifest")
models=(ipad/LedgerPDFReader/{LocalPDF,OfflinePDFOutline,OfflinePDFSearch,ReaderPageLabels,ReaderPageLinks,ReaderComments,ReaderFootingExceptions,FootingStrictJSON,PDFNoteCopy,PDFHighlightGeometry,NoteFilePublisher,CalculatorTape,NativeTapeSource}.swift)
swiftc -j 4 "${models[@]}" ipad/Tests/DraftCodecVerifier.swift -lz -o "$run/codec"
"$run/codec" "$run/control" | tee "$run/codec.log"
(cd "$run/control" && shasum -a 256 -c "$manifest")
swiftc ipad/LedgerPDFReader/DraftStore.swift ipad/Tests/DraftStoreVerifier.swift -o "$run/store"
"$run/store" | tee "$run/store.log"
mkdir -p "$run/seed/Second"
cp "$run/control/Evidence.pdf" "$run/seed/"
swift ipad/Tests/make_tape_statement.swift "$run/seed/Statement.pdf"
swift ipad/Tests/make_tape_statement.swift "$run/seed/Second/Statement.pdf" --replacement
files=(Evidence.pdf Statement.pdf Second/Statement.pdf)
(cd "$run/seed" && shasum -a 256 "${files[@]}") > "$run/seed.sha256"
build=(xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader
    -configuration Debug -destination "platform=iOS Simulator,id=$sim" -jobs 4
    -derivedDataPath "$run/dd" CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO)
"${build[@]}" build-for-testing > "$run/build.log" 2>&1 || { tail -30 "$run/build.log"; exit 1; }
container() {
    xcrun simctl get_app_container "$sim" org.ledgerpdf.reader data
}
require_empty() {
    python3 - "$1" "$sim" <<'PY'
from pathlib import Path
import sys
root = Path(sys.argv[1])
if not root.is_absolute() or sys.argv[2] not in root.parts or not root.is_dir():
    raise SystemExit("Unexpected simulator container")
folder = root / "Library/Application Support/LedgerPDFDrafts"
if folder.is_symlink() or folder.resolve() != root.resolve() / "Library/Application Support/LedgerPDFDrafts":
    raise SystemExit("Unexpected draft path")
if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
    raise SystemExit("Expected an empty draft store on this dedicated simulator")
PY
}
if previous="$(container 2>/dev/null)"; then require_empty "$previous"; fi
xcrun simctl install "$sim" "$run/dd/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
dest="$(container)"
require_empty "$dest"
dest="$dest/Documents"
test ! -L "$dest" && test ! -L "$dest/Second" || exit 1
mkdir -p "$dest/Second"
for file in "${files[@]}"; do
    if [[ -e "$dest/$file" || -L "$dest/$file" ]]; then
        echo "Refusing to replace $file. Use a dedicated simulator with empty fixture paths." >&2
        exit 1
    fi
done
for file in "${files[@]}"; do cp -n "$run/seed/$file" "$dest/$file"; done
(cd "$dest" && shasum -a 256 -c "$run/seed.sha256")
rc=0
"${build[@]}" -parallel-testing-enabled NO -only-testing:ReaderUITests/DraftUITests \
    -only-testing:ReaderUITests/DraftHeaderUITests -only-testing:ReaderUITests/DraftPrivacyUITests \
    -resultBundlePath "$run/drafts.xcresult" test-without-building 2>&1 | tee "$run/tests.log" || rc=$?
(cd "$(container)/Documents" && shasum -a 256 -c "$run/seed.sha256") | tee "$run/source-check.log"
xcrun xcresulttool get test-results summary --path "$run/drafts.xcresult" > "$run/summary.json"
xcrun xcresulttool export attachments --path "$run/drafts.xcresult" --output-path "$run/captures"
test "$rc" -eq 0
require_empty "$(container)"
python3 - "$run/summary.json" <<'PY'
import json, sys
with open(sys.argv[1]) as file:
    summary = json.load(file)
if summary['passedTests'] != 11 or summary['failedTests'] or summary['skippedTests']:
    raise SystemExit('Expected eleven passing draft UI tests with no skips')
PY
