# Independent License Compliance Review

## Executive Conclusion
**PASS — 100% AGPL-Free and GPL-Free Production Core.**

Every Python module under `engine/workpaper_engine/document_intelligence/` and every TypeScript module under `app/src/shared/document-intelligence/` and `app/src/renderer/src/components/DocumentIntelligence/` relies exclusively on permissive licenses (**MIT**, **BSD-3-Clause**, **Apache-2.0**, **MIT-CMU**) plus optional out-of-process **MPL-2.0** LibreOffice.

## Automated Enforcement
`engine/tests/document_intelligence/test_milestone20_security.py::test_zero_agpl_gpl_imports_in_production_core` parses the Python AST of every production file in `engine/workpaper_engine/document_intelligence/*.py` and fails CI immediately if any of the following forbidden copyleft modules are imported:
- `fitz` / `pymupdf` (AGPL-3.0)
- `html2text` (GPL-3.0)
- `ghostscript` (AGPL-3.0)

## License Breakdown by Category
1. **Permissive Core (MIT / BSD-3-Clause / Apache-2.0 / MIT-CMU):**
   - `pypdf`, `pypdfium2`, `pdfplumber`, `pdfminer.six`, `reportlab`, `opencv-python-headless`, `Pillow`, `numpy`, `scipy`, `openpyxl`, `python-docx`, `python-pptx`, `lxml`, `beautifulsoup4`, `striprtf`, `onnxruntime`, `tesseract` (5.3.0), `react`, `react-dom`, `zod`, `esbuild`.
   - Obligation: Retain copyright & license notices in bundled distribution (`THIRD_PARTY_NOTICES`). No source-disclosure or network-copyleft obligations triggered.
2. **Optional Weak-Copyleft Out-of-Process Binary (MPL-2.0):**
   - LibreOffice (`soffice --headless`): Never linked in-process; invoked strictly as an optional external executable (`use_libreoffice=False` by default for reverse conversion, optional visual round-trip check in Word export). If absent on a customer machine, all core exports and reverse conversions continue operating locally via pure Python (`ReportLab`, `openpyxl`, `python-docx`, `python-pptx`).
3. **Commercial / Paid SDKs / Cloud APIs:**
   - **Zero.** No Adobe SDK, no ABBYY, no Apryse, no cloud OCR, no hosted LLM APIs.
