# LedgerPDF Document Intelligence Platform — Architecture

## 1. Design Goals & Nonnegotiable Principles
- **100% Local & Offline:** Zero cloud services, zero external AI APIs, zero automatic network calls, zero telemetry.
- **Permissive License Core:** Zero AGPL or GPL dependencies (`pymupdf`/`fitz`, `html2text`, and Ghostscript are strictly prohibited and guarded by an automated AST test in `test_milestone20_security.py`).
- **Original Document Immutability:** Every reader operates on read-only snapshots; every writer uses atomic temporary-file replacement (`os.replace`) and explicitly refuses to overwrite source files (`ORIGINAL_PROTECTED`).
- **Strict Provenance & Accounting Integrity:** Every extracted or inferred datum carries a `SourceRef` (`fileSha256`, `pageIndex`, `pageNumber`, normalized `[0,1]` `box`, `provenance` in `{"extracted", "ocr", "inferred"}`, `confidence`, `engine`). All financial parsing and validation uses exact `decimal.Decimal` and integer cents — zero binary `float` arithmetic.
- **iPadOS Portability:** `ir.py` defines a library-agnostic JSON-serializable Intermediate Document Model (`IR_SCHEMA_VERSION = "1.0.0"`) designed to map 1-to-1 to Swift `Codable` structs on iPadOS.

## 2. Module Inventory (`engine/workpaper_engine/document_intelligence/`)

| Module | Milestone | Responsibility |
| --- | --- | --- |
| `__init__.py` | M1 | Typed `DocumentIntelligenceError`, cooperative `CancelToken`, `ProgressCallback`, `IR_SCHEMA_VERSION` |
| `ir.py` | M1 | Library-agnostic JSON IR (`BBox`, `SourceRef`, `WordSpan`, `LineSpan`, `TextBlock`, `TableIR`, `PageModel`, `DocumentModel`) |
| `analyzer.py` | M1 | Universal PDF analyzer classifying all 20 page/document traits with rotated-page `pypdfium2` geometry support |
| `preprocess.py` | M2 | 12-stage OpenCV image preprocessing pipeline (polarity, dark borders + inverse coords, deskew, dewarp, CLAHE, faint-text recovery) |
| `ocr_engine.py` | M2 | Local Tesseract 5.3 OCR + pluggable backends (`tesseract`, `onnxruntime`, `macos-vision`), OSD, appearance-preserving Searchable PDF, QA & reversible `OcrCorrectionHistory` |
| `layout.py` | M3 | 23 semantic element types, multi-column reading order, hyphenation & cross-page continuation joining, 5 extraction modes |
| `tables.py` | M4 | `VectorLineStrategy`, `RasterLineStrategy` (with border-inset cell-crop OCR), `AlignmentWhitespaceStrategy` (side-by-side & prose splitting, indented hierarchies), `StrategySelector`, multipage joining, `TableCorrectionSession` |
| `financial.py` | M5 | Exact `Decimal` parser (14+ formats, 6 states, strict dash-safety), 22 statement types, 14 validation checks (never auto-waived) |
| `export_excel.py` | M6 | 4 profiles, 5 layout modes, typed cells, accounting formatting, separated check formulas, Reconciliation & Provenance sheets, formula-injection sanitization |
| `export_word.py` | M7 | 4 profiles, native headings/lists/tables/images/headers/footers/hyperlinks/footnotes/mixed sections, LibreOffice round-trip visual similarity check |
| `export_pptx.py` | M8 | 3 modes, aspect-matched slides, editable text boxes, native tables, shapes, images, speaker notes |
| `export_universal.py` | M9 | All 16 export formats (`docx`, `xlsx`, `pptx`, `csv`, `tsv`, `json`, `xml`, `html`, `markdown`, `txt`, `rtf`, `png`, `jpeg`, `tiff`, `webp`, `svg`) |
| `convert_to_pdf.py` | M10 | Reverse Office/Markup/Text/Multipage-TIFF/Image → PDF with Excel print controls, optional LibreOffice, macro/script/remote-resource blocking |
| `templates.py` | M11 | Versioned JSON accounting templates, anchor/relative regions, validators, strict layout-drift refusal, consolidated Excel batch export |
| `tax_forms.py` | M12 | All 19 US tax forms, multi-year verified schema registry, unknown-revision refusal, checkboxes/flags, strict SSN/EIN PII redaction |
| `separation.py` | M13 | 13 boundary cues, continuation suppression, `SeparationReviewSession` (recoverable blank exclusion), bookmarking, category folder split & inventories |
| `workpaper_adapter.py` | M14 | Evidence-linked Calculator Tapes, Reconciliations, non-closing Review Exceptions, and `.xlsx` workpaper export |
| `mcp_tools.py` | M15 | 32 typed MCP agent tools, capability-scoped approved roots, TOCTOU SHA-256 verification, preview-before-write tokens, untrusted-data isolation |
| `batch_runner.py` | M16 | SQLite WAL crash-recoverable priority queue, worker pool, pause/resume/cancel, SHA-256 dedup, failure isolation, Accounting & Tax Organizer recipes |
| `validation_lab.py` | M18 | Deterministic dev + held-out corpus generator and exact CER/WER/numerical/table/boundary/fidelity evaluator |

## 3. UI & Contracts Isolation
- `app/src/shared/document-intelligence/mcp-contracts.ts` — Zod schemas for all 32 MCP tools.
- `app/src/shared/document-intelligence/types.ts` — Workspace tabs, themes, and client interface.
- `app/src/renderer/src/components/DocumentIntelligence/DocumentIntelligenceWorkspace.tsx` — Embeddable React/TS UI covering all 11 workspaces with Light/Dark/High-Contrast themes, keyboard shortcuts, and live clickable `SourceRef` PDF page highlighting.
- `tools/document-intelligence/harness/` — Offline localhost harness connecting the bundled React UI directly to the real Python `SecureMcpAdapter`.
