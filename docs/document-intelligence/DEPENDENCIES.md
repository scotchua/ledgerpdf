# Software Bill of Materials (SBOM) & Dependencies

All dependencies used by LedgerPDF Document Intelligence Platform are free, open-source, locally installed, and verified free of AGPL/GPL copyleft obligations in the core engine.

## 1. Python Core Runtime Dependencies (Verified in Sandbox)

| Package | Verified Version | License | Role |
| --- | --- | --- | --- |
| `pypdf` | `7.1.1` | BSD-3-Clause | PDF reading, merging OCR invisible text layers, bookmarks, packet splitting |
| `pypdfium2` | installed (Apache-2.0/BSD) | Apache-2.0 / BSD-3-Clause | High-speed local PDF rendering, rotated character geometry, raster extraction |
| `pdfplumber` | `0.11.10` | MIT | Born-digital word, line, rectangle, and vector geometry extraction |
| `pdfminer.six` | `20260107` | MIT | Underlying PDF text layout parser for `pdfplumber` |
| `reportlab` | `4.3.1` | BSD-3-Clause | Invisible OCR text overlay PDFs, reverse Office/Markup/Image→PDF, synthetic test fixtures |
| `opencv-python-headless` | `4.11.0` | Apache-2.0 | Local scan preprocessing (deskew, dewarp, CLAHE, borders) & raster table grid detection |
| `Pillow` | `13.0.0` | MIT-CMU (HPND) | Image format conversion (`png`, `jpeg`, `tiff`, `webp`, `bmp`) & multipage TIFF handling |
| `numpy` | `2.1.3` | BSD-3-Clause | Vectorized projection profiles, gutter detection, visual round-trip comparison |
| `scipy` | `1.15.2` | BSD-3-Clause | Scientific/signal utilities |
| `openpyxl` | `3.1.5` | MIT | Editable `.xlsx` creation, styling, formulas, and independent reopen verification |
| `python-docx` | `1.1.2` | MIT | Editable `.docx` creation (styles, native tables, OOXML hyperlinks, sections, images) |
| `python-pptx` | `1.0.2` | MIT | Editable `.pptx` creation (text boxes, native tables, shapes, images, speaker notes) |
| `lxml` | `6.1.0` | BSD-3-Clause | Well-formed XML export & fast HTML parsing |
| `beautifulsoup4` | `4.15.0` | MIT | Safe local HTML parsing with script & remote-resource stripping |
| `striprtf` | `0.0.28` | BSD-3-Clause | Independent verification of exported `.rtf` documents |
| `onnxruntime` | `1.32.0` | MIT | Optional local ONNX OCR backend registration |

## 2. Local System Binaries

| Binary | Verified Version | License | Required? | Isolation |
| --- | --- | --- | --- | --- |
| `tesseract` (`/usr/bin/tesseract`) | `5.3.0` (`eng`, `osd`) | Apache-2.0 | Required for OCR | Subprocess invocation with isolated temp dir |
| `soffice` / LibreOffice | `7.4.7.2` | MPL-2.0 | Strictly optional | Out-of-process headless subprocess only; disabled cleanly when absent |

## 3. Desktop UI & Harness (Node/TypeScript)

| Package | License | Role |
| --- | --- | --- |
| `react` / `react-dom` | MIT | Isolated Document Intelligence Desktop UI (`11` workspaces) |
| `zod` | MIT | Runtime validation contracts for all 32 MCP tools |
| `esbuild` | MIT | Dev-only harness bundler (not a runtime dependency) |

## 4. Explicitly Excluded Packages (Enforced by Automated AST Test)
- `pymupdf` / `fitz` (**AGPL-3.0**) — **NEVER imported**
- `html2text` (**GPL-3.0**) — **NEVER imported**
- `ghostscript` / `gs` (**AGPL-3.0**) — **NEVER imported or invoked**
