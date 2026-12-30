#!/bin/bash
# Test-only model. All simulated checkpoints and faults stay in memory.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset PYTHONOPTIMIZE
export PYTHONDONTWRITEBYTECODE=1
run="$(mktemp -d "${TMPDIR:-/tmp}/ledger-recovery.XXXXXX")"
echo "Evidence in $run"
git rev-parse HEAD > "$run/head.txt"
(
    cd ipad/Tests/Recovery
    shasum -a 256 -c control.sha256
    python3 check-recovery-vectors.py --self-test
) | tee "$run/control.log"
swiftc ipad/LedgerPDFReader/CalculatorTape.swift ipad/Tests/Recovery/{RecoveryLab,RecoveryVerifier}.swift -o "$run/check"
"$run/check" ipad/Tests/Recovery/recovery-vectors.json | tee "$run/results.log"
(cd ipad/Tests/Recovery && shasum -a 256 -c control.sha256)
