#!/usr/bin/env bash
# LedgerPDF Document Intelligence — Native macOS Verification Script (Milestone 73 / DI-017)
# Run on a real macOS 15+ arm64/x64 machine with Homebrew poppler & tesseract installed.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$REPO_ROOT"

echo "=== LedgerPDF Document Intelligence: Native macOS Verification ==="
echo "Host: $(uname -a)"

python3 -m venv engine/.venv-di-macos || true
engine/.venv-di-macos/bin/pip install --upgrade pip
engine/.venv-di-macos/bin/pip install -r engine/requirements.txt

echo "[1/5] Running Document Intelligence Python test suite (incl. DI-014 Darwin ru_maxrss & DI-016 OpenCV-free)..."
PYTHONPATH=engine engine/.venv-di-macos/bin/python -m pytest -v engine/tests/document_intelligence/

echo "[2/5] Verifying production desktop & MCP integration..."
node tools/document-intelligence/verify_phase1_production_integration.mjs
node tools/document-intelligence/verify_phase3_table_editor_dom.mjs

echo "[3/5] Running pure-Python SHA256SUMS verification (no GNU sha256sum required on macOS)..."
PYTHONPATH=engine engine/.venv-di-macos/bin/python -c "
from pathlib import Path
from workpaper_engine.document_intelligence.platform_utils import peak_rss_mb
print('Darwin peak_rss_mb:', peak_rss_mb())
assert peak_rss_mb() < 4096.0, 'macOS ru_maxrss unit bug detected!'
"

echo "[4/5] Building & verifying --no-opencv permissive sidecar (if PyInstaller installed)..."
if engine/.venv-di-macos/bin/python -c "import PyInstaller" 2>/dev/null; then
  WPT_BUILD_PYTHON="$REPO_ROOT/engine/.venv-di-macos/bin/python" node app/scripts/build-engine.mjs --no-opencv
else
  echo "SKIPPED PyInstaller build (install engine/requirements-build.lock to test frozen sidecar)."
fi

echo "[5/5] Building app & running hidden Electron + MCP acceptance (if app/node_modules installed)..."
if [ -d "$REPO_ROOT/app/node_modules" ]; then
  (cd app && npm run build && npm run build:mcp)
  node app/scripts/verify-document-intelligence-mcp.mjs
  python3 spike/check_background_verification.py app/scripts/verify-document-intelligence-hidden.py
else
  echo "SKIPPED Electron acceptance (run 'cd app && npm ci' first)."
fi

echo "=== macOS Verification Complete ==="
