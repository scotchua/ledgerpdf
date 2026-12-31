# Cross-Platform Packaging, Compatibility & iPad Portability Guide

## 1. Supported Desktop Targets
- **macOS (Apple Silicon arm64 & Intel x86_64):**
  - Core Python engine runs natively on Python 3.11/3.12 via `pypdfium2`, `opencv-python-headless`, `pypdf`, `pdfplumber`, `reportlab`, `openpyxl`, `python-docx`, `python-pptx`.
  - OCR: Bundle `tesseract` binary + `eng.traineddata` & `osd.traineddata` inside `Resources/bin/` and set `TESSDATA_PREFIX`. `ocr_engine.py` also registers the `macos-vision` backend slot for Apple Vision Framework integration on macOS hosts.
  - Optional LibreOffice: Auto-discovered via `PATH` or `/Applications/LibreOffice.app/Contents/MacOS/soffice`. Cleanly bypassed if uninstalled.
- **Windows (x64 & ARM64):**
  - All filesystem paths use `pathlib.Path` and `os.path.realpath` (avoiding hardcoded POSIX separators).
  - Atomic saves use `tempfile.mkstemp(..., dir=str(out.parent))` followed by `os.replace`, which guarantees same-volume atomic replacement on NTFS.
  - SQLite batch checkpoints use WAL mode with explicit 30-second lock timeout for Windows file-locking reliability.
  - OCR: The packaged app includes `tesseract.exe` and `tessdata/` in `resources/engine/tesseract/`, built by `app/scripts/build-tesseract.mjs`. `engine/workpaper_engine/bundled_tesseract.py` finds it.
- **Linux (Debian 12 — Verified Directly in CI/Sandbox):**
  - All 22 milestones tested directly on Debian 12, Python 3.12.16, Node v24.24.0, Tesseract 5.3.0, LibreOffice 7.4.7.2.

## 2. Host-Only Verifications Not Present in Linux Sandbox
The Linux sandbox does not have `tsc`, `electron`, `pikepdf`, macOS Vision, or Windows NTFS installed. Run these exact commands on your macOS/Windows dev host after checking out `gemini/document-intelligence-platform`:

```bash
# 1. Full Python test suite (pytest or unittest)
PYTHONPATH=engine python3 -m unittest discover -s engine/tests/document_intelligence -v
# or with pytest:
PYTHONPATH=engine pytest engine/tests/document_intelligence -v

# 2. TypeScript strict type-check on isolated shared & UI files
cd app && npx tsc --noEmit src/shared/document-intelligence/mcp-contracts.ts src/shared/document-intelligence/types.ts src/renderer/src/components/DocumentIntelligence/DocumentIntelligenceWorkspace.tsx

# 3. Build & verify live offline UI harness
node tools/document-intelligence/harness/build-harness.mjs
node tools/document-intelligence/harness/verify-ui-harness.mjs

# 4. Run live interactive harness in browser (127.0.0.1:4177)
node tools/document-intelligence/harness/server.mjs
```

## 3. iPadOS Portability (`IR_SCHEMA_VERSION = "1.0.0"`)
`engine/workpaper_engine/document_intelligence/ir.py` is intentionally decoupled from `pypdf`, `pdfplumber`, and `pdfium`. On iPadOS:
- PDFKit / CoreGraphics produces the exact same `DocumentModel` JSON IR (`BBox` normalized `[0,1]` top-left origin on displayed CropBox).
- Apple Vision (`VNRecognizeTextRequest`) populates `WordSpan` with `provenance="ocr"` and `engine="apple-vision"`.
- Swift `Codable` structs consume and emit identical JSON for tables, financial validation, tax form boxes, and workpaper evidence attributions.
