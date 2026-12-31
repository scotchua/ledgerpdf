#!/bin/bash
# Run only on an isolated, empty iPad simulator with synthetic inputs.
set -euo pipefail
unset PYTHONOPTIMIZE
export PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/../.."
sim="${1:?A dedicated booted iPad simulator is required}"
[[ "${RUN_LABEL:-ledger-binder}" =~ ^[a-zA-Z0-9_-]+$ ]] || exit 2
run=$(mktemp -d "${TMPDIR:-/tmp}/${RUN_LABEL:-ledger-binder}.XXXXXX")
echo "Evidence in $run"
git rev-parse HEAD > "$run/head.txt"
xcrun simctl list devices booted -j > "$run/devices.json"
python3 - "$run/devices.json" "$sim" <<'PY'
import json, sys
devices=json.load(open(sys.argv[1]))["devices"]
assert any(d["udid"]==sys.argv[2] and d["state"]=="Booted" and ".iPad-" in d["deviceTypeIdentifier"] for group in devices.values() for d in group)
PY
printf '%s  %s\n' 9f50b114c1f7fd2e0547c982329f6197d5d5c5d13790b998eaa8142bd2db8cff \
    ipad/Tests/Binder/expected.csv | shasum -a 256 -c -
swiftc -j 4 ipad/LedgerPDFReader/{CalculatorTape,FootingStrictJSON,ReviewBinder}.swift \
    ipad/Tests/BinderVerifier.swift -o "$run/BinderVerifier"
"$run/BinderVerifier" ipad/Tests/Binder/expected.csv | tee "$run/host.log"
manifest="$PWD/ipad/Tests/source-fixtures.sha256"
engine/.venv/bin/python ipad/Tests/make_source_fixture.py "$run/control"
(cd "$run/control" && shasum -a 256 -c "$manifest")
mkdir -p "$run/seed/Second"
cp "$run/control/Evidence.pdf" "$run/seed/"
swift ipad/Tests/make_tape_statement.swift "$run/seed/Statement.pdf"
swift ipad/Tests/make_tape_statement.swift "$run/seed/Second/Statement.pdf" --replacement
files=(Evidence.pdf Statement.pdf Second/Statement.pdf)
(cd "$run/seed" && shasum -a 256 "${files[@]}") > "$run/seed.sha256"
build=(xcodebuild -project ipad/LedgerPDFReader.xcodeproj -scheme LedgerPDFReader
    -configuration Debug -destination "platform=iOS Simulator,id=$sim" -jobs 4
    -derivedDataPath "$run/dd" CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO)
"${build[@]}" build-for-testing > "$run/build.log" 2>&1 || { grep -m 6 'error: ' "$run/build.log" || tail -12 "$run/build.log"; exit 1; }
xcrun simctl install "$sim" "$run/dd/Build/Products/Debug-iphonesimulator/LedgerPDFReader.app"
documents() {
    echo "$(xcrun simctl get_app_container "$sim" org.ledgerpdf.reader data)/Documents"
}
dest="$(documents)"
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
"${build[@]}" -parallel-testing-enabled NO -only-testing:ReaderUITests/BinderUITests \
    -resultBundlePath "$run/binder.xcresult" test-without-building 2>&1 | tee "$run/tests.log" || rc=$?
(cd "$(documents)" && shasum -a 256 -c "$run/seed.sha256") | tee "$run/source-check.log"
xcrun xcresulttool get test-results summary --path "$run/binder.xcresult" > "$run/summary.json"
xcrun xcresulttool export attachments --path "$run/binder.xcresult" --output-path "$run/captures"
test "$rc" -eq 0
python3 - "$run/summary.json" <<'PY'
import json, sys
with open(sys.argv[1]) as file:
    summary = json.load(file)
if summary["passedTests"] != 5 or summary["failedTests"] or summary["skippedTests"]:
    raise SystemExit("Expected five passing binder UI workflows with no skips")
PY
