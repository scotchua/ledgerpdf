# LedgerPDF Professional PDF Production Platform — 150-Milestone Inventory & Reuse Map

Base commit: `9d5bd7065c20eb673fcf28a865fb0c9d85eed2c7` (`origin/main`)
Branch: `gemini/professional-pdf-production`
Worktree: `/tmp/ledgerpdf-production`
Durable delivery folder: `<external-delivery-dir> (stored outside Git)`

## Existing Reusable Modules (on `origin/main`)

| Existing module | Reused for | Gaps filled by new `engine/workpaper_engine/production/` |
| --- | --- | --- |
| `compress_copy.py` | Image downsampling, Flate recompression, signature refusal | Space-usage analyzer, image/font dedup, 1-bit mono, JPEG quality, unreachable objects, object streams, metadata/thumbnail cleanup, 6 profiles |
| `crop_page.py` | Single-page CropBox editing, visual comparison | Batch crop, auto-whitespace, odd/even profiles, Trim/Bleed/Art/MediaBox editing, normalization, deskew, N-up, booklet, poster tiling |
| `stamp_copy.py` | Headers/footers, Bates, diagonal watermark basics | Multi-line, L/C/R, dynamic placeholders, ranges, first-page/odd-even, image/PDF watermarks, templates, multi-doc Bates, marked-content update/remove, collision detection |
| `accessibility_inspection.py` & `accessible_export.py` | Static a11y inspection, PDF/UA-1 tagging helpers | Full audit engine (alt text, reading order, headings, table headers, widget `/TU`, link descriptions), interactive tree inspector, reading-order editor, structural repair report |
| `print_preflight.py` & `pdfa_export.py` | Font/color/geometry preflight, PDF/A-2b export, `veraPDF` hook | PDF/A-1b/2b/3b profiles, rules engine, `/Info` vs XMP consistency, ICC inspection/embedding, HTML/JSON standards reports |
| `extract_pages.py`, `bookmark_index.py`, `outline_dest.py`, `page_labels.py` | Page extraction, bookmark outlines, destinations, labels | 100-doc multi-source assembly, nested groups, blank separators, section dividers, clickable TOC & regeneration, printed index, attachments, PDF portfolios, portable manifests |
| `searchable_copy.py`, `ocr.py`, `ocr_provenance.py`, `ocr_vision.py` | OCR integration & provenance | Blank/near-blank detection, border/speckle/hole-punch/bleed-through/background cleanup, adaptive B&W, perspective/curvature correction, mixed-page detection, destructive-op confirmation |
| `edit_copy_io.py`, `pdf_snapshot.py` | Atomic exclusive publication & bounded snapshot reads | Shared `production/common.py` guards + permanent 11-item accounting regression binder fixture |
| `pdf_signatures.py` | Signature validation | Read-only check & explicit refusal across all mutating production operations |

## Phase Ownership & Status Plan

For the complete **one-line-per-milestone (1–150)** matrix listing what each milestone does, where to find it (`desktop screen + agent tool`, `agent tool`, or `engine only`), its proving test, and honest verification status, see [`MILESTONE-MATRIX-150.md`](./MILESTONE-MATRIX-150.md).

| Phase | Milestones | Module(s) |
| --- | --- | --- |
| Phase 1: Optimization | 1–15 | `production/common.py`, `production/optimizer.py` |
| Phase 2: Page Production | 16–30 | `production/page_production.py` |
| Phase 3: Headers/Watermarks/Bates | 31–45 | `production/marks_bates.py` |
| Phase 4: Accessibility | 46–60 | `production/accessibility.py` |
| Phase 5: Archival & Standards | 61–75 | `production/standards.py` |
| Phase 6: Assembly & Portfolios | 76–90 | `production/assembly.py` |
| Phase 7: Cleanup & Scan Restoration | 91–105 | `production/cleanup.py` |
| Phase 8: Batch Automation (20 workflows) | 106–120 | `production/workflows.py` |
| Phase 9: Electron UI & Public MCP | 121–135 | `cli.py`, `app/src/shared/production.ts`, `main/production.ts`, `preload/index.ts`, `DocumentProductionWorkspace.tsx`, `mcp/production.ts` |
| Phase 10: Validation, Benchmarks & Delivery | 136–150 | `tools/production_validation/*`, 25 deliverables + `MANIFEST.sha256` |

## Dependencies Policy

Only already-installed approved free/open-source packages are used (`pikepdf` MPL-2.0, `pypdfium2` BSD-3/Apache-2.0, `pillow` HPND, `numpy` BSD, `reportlab` BSD-3, `openpyxl` MIT, `lxml` BSD-3, `pypdf` BSD-3, `pdfplumber` MIT, `pyobjc-framework-Vision` MIT on macOS, plus local `pdftotext`/`pdftoppm`/`pdfinfo`/`tesseract`). No MuPDF/PyMuPDF (AGPL), no paid SDKs, no cloud processing.
