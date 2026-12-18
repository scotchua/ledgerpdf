# Limitations & Interoperability — Advanced Fillable Forms (`FORM-04` & `FORM-05`)

## Reader Interoperability Matrix

Verified across all **19** actual-edit cases in the frozen synthetic corpus (`/tmp/ledgerpdf-gemini-advanced-acroforms-artifacts/results.json`) plus hidden desktop and MCP end-to-end outputs:

| Reader / Engine | Scope Verified | Status | Notes |
|---|---|---|---|
| `pypdf` (`7.3.1`) | `/AcroForm`, `/Fields`, `/V`, `/DV`, `/TU`, `/Ff`, `/Opt`, `/MK`, `/Tabs`, `/CO`, `/AA`, `/LedgerCalc` | **PASS (19/19)** | Verifies raw PDF object structure and signature placeholder unsigned state. |
| `pypdfium2` (`5.12.1`) | Visual page rasterization + non-blank field rendering | **PASS (19/19)** | Confirms appearance streams render visibly across `0`/`90`/`180`/`270` rotations, non-zero `CropBox`, and `/UserUnit = 2`. |
| Poppler (`pdfinfo`, `pdftoppm`, `pdftotext`) | Structural metadata, rasterization, and appearance extraction | **PASS (19/19)** | Cross-checks independent C++ poppler rendering. |
| Apple PDFKit / Quartz (`PyObjC 12.2.1`) | Native macOS `PDFDocument` annotation count & widget bounds | **PASS (19/19)** | Confirms macOS native Preview/PDFKit compatibility. |
| Adobe Acrobat DC | Desktop GUI / activation | **NOT_RUN (19/19)** | Explicitly excluded to avoid GUI launch or Adobe licensing/activation side effects during automated runs. |

## Security & Scope Boundaries

1. **Allowlisted `/AA` JavaScript Only (No Arbitrary JS Execution):**
   - LedgerPDF evaluates all calculations locally via `engine/workpaper_engine/form_calc.py` using Python `Decimal` (28-digit local precision) and an AST parser/evaluator without `eval`/`exec`.
   - PDFs containing pre-existing untrusted `/AA` or `/JS` scripts outside the deterministic LedgerPDF allowlist (`AFNumber_Format`, `AFNumber_Keystroke`, `AFPercent_*`, `AFDate_*`, `AFSimple_Calculate`) are rejected with `FORM_UNSAFE_DOCUMENT`.
2. **Unsupported Documents Refused Without Mutation:**
   - Encrypted PDFs, signed PDFs (`/SigFlags` > 0 or existing signature values), `/Perms`-locked documents, XFA forms, private working binder copies, and malformed/cyclic formulas fail closed before writing output.
   - Blank signature placeholders (`kind: "signature"`) are structural AcroForm `/FT /Sig` placeholders without cryptographic keys; filling them directly raises `FORM_PROTECTED_FIELD`.
3. **Zero New External Dependencies or License Changes:**
   - No npm or PyPI dependencies were added. `package.json`, `package-lock.json`, and `engine/requirements.lock` remain unchanged from `e5a530ef19abf3fce231345e496b9525f4e52932`.
