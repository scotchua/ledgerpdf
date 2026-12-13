# LedgerPDF Document Intelligence — Native Windows x64 Verification Script (Milestone 73 / DI-017)
# Run in PowerShell 7+ on Windows 10/11 x64 with Python 3.12, Node 22, Poppler, and Tesseract installed.
$ErrorActionPreference = "Stop"

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..\..")
Set-Location $RepoRoot

Write-Host "=== LedgerPDF Document Intelligence: Native Windows Verification ==="
Write-Host "Host: $([System.Environment]::OSVersion.VersionString)"

python -m venv engine\.venv-di-win
engine\.venv-di-win\Scripts\python.exe -m pip install --upgrade pip
engine\.venv-di-win\Scripts\pip.exe install -r engine\requirements.txt

Write-Host "[1/5] Running Document Intelligence Python test suite (incl. DI-007 & DI-016 OpenCV-free)..."
$env:PYTHONPATH = Join-Path $RepoRoot "engine"
engine\.venv-di-win\Scripts\python.exe -m pytest -v engine\tests\document_intelligence\

Write-Host "[2/5] Verifying production desktop & MCP integration..."
node tools\document-intelligence\verify_phase1_production_integration.mjs
node tools\document-intelligence\verify_phase3_table_editor_dom.mjs

Write-Host "[3/5] Checking Windows peak RSS telemetry..."
engine\.venv-di-win\Scripts\python.exe -c "from workpaper_engine.document_intelligence.platform_utils import peak_rss_mb; print('Windows peak_rss_mb:', peak_rss_mb())"

Write-Host "[4/5] Building & verifying --no-opencv permissive sidecar (if PyInstaller installed)..."
$hasPyInstaller = $true
try { engine\.venv-di-win\Scripts\python.exe -c "import PyInstaller" } catch { $hasPyInstaller = $false }
if ($hasPyInstaller) {
    $env:WPT_BUILD_PYTHON = Join-Path $RepoRoot "engine\.venv-di-win\Scripts\python.exe"
    node app\scripts\build-engine.mjs --no-opencv
} else {
    Write-Host "SKIPPED PyInstaller build (install engine\requirements-build.lock to test frozen sidecar)."
}

Write-Host "[5/5] Building app & running MCP acceptance (if app\node_modules installed)..."
if (Test-Path (Join-Path $RepoRoot "app\node_modules")) {
    Push-Location app
    npm run build
    npm run build:mcp
    Pop-Location
    node app\scripts\verify-document-intelligence-mcp.mjs
} else {
    Write-Host "SKIPPED Electron/MCP acceptance (run 'cd app; npm ci' first)."
}

Write-Host "=== Windows Verification Complete ==="
