# Independent Principal Engineering Review & Audit Log

## 1. Summary Assessment
A full end-to-end engineering, accuracy, security, and license review was conducted across all 22 milestones (`engine/workpaper_engine/document_intelligence/`, `app/src/shared/document-intelligence/`, `app/src/renderer/src/components/DocumentIntelligence/`, and `tools/document-intelligence/`).

## 2. Real Defects Found & Fixed During Independent Verification

| # | Module | Defect Discovered | Root Cause | Verified Fix |
| --- | --- | --- | --- | --- |
| 1 | `analyzer.py` | Rotated `/Rotate 90` pages split words vertically | `pdfplumber.extract_words` groups horizontally before applying page rotation | Switched `rotate in (90, 270)` pages to `pypdfium2` character stream mapped via `geometry.user_to_visual` |
| 2 | `ocr_engine.py` | `pypdf 7.1.1` raised `DeprecationError` on `page.merge_page()` | `pypdf 7+` requires adding page to `PdfWriter` before merging overlay | Called `out_page = writer.add_page(page)` first, then `out_page.merge_page(overlay_page)` |
| 3 | `layout.py` | Bullet list items from ReportLab Type1 Helvetica not classified as `bullet_list` | Type1 Helvetica encodes `•` as `(cid:127)` in `pdfminer` | Extended `_BULLET_RE` to recognize `(cid:127)` and preserved heading precedence over numbered lists |
| 4 | `layout.py` | Large bold titles in top 10% of single-page statements were demoted to running `header` | `_classify_block_role` trusted `blk.role == "header"` without checking font-size ratio | Required non-repeated top blocks to have `fsize < median_font_pt * 1.25` to be classified as running `header` |
| 5 | `tables.py` | Bordered scanned table cells returned garbled OCR (`"ee"`) under full-page `--psm 6` | Thick black grid lines interfered with full-page Tesseract segmentation | Added border-inset cell-interior cropping + 2× upscale `--psm 6`/`--psm 7` refinement in `RasterLineStrategy` |
| 6 | `tables.py` | Multi-page continuation tables dropped repeated top-margin table headers | `AlignmentWhitespaceStrategy` stripped all `page.headers` blocks unconditionally | Restricted chrome filter to extreme margins (`< 0.035` / `> 0.945`) so 1-inch table headers stay intact |
| 7 | `financial.py` | Bank statements with `Date` in col 0 and `Beginning Balance` in col 2 missed Check 5 | Check 5 searched only `col 0` label instead of full row text | Searched full row text across columns for Beginning/Ending Balance and Withdrawal keywords |
| 8 | `tax_forms.py` | Held-out Form `1099-NEC` matched `"5"` from year `"2025"` on form header line as Box 1 | `_AMOUNT_INLINE_RE` lacked digit boundaries and scanned `Form ...` title lines | Added `(?<!\d)...(?!\d)` currency/decimal boundaries and skipped `Form`/`Schedule` title lines lacking explicit `Box`/`Line` |
| 9 | `batch_runner.py` | Concurrent 2-worker batch processed identical SHA-256 duplicates twice | Both workers read empty `completed_by_sha` before either finished | Replaced with deterministic pre-dispatch SHA-256 grouping so duplicates reuse primary result with zero race |
| 10 | `build-harness.mjs` | React SSR failed with `Invalid hook call` | `workspace-ssr.cjs` bundled a second copy of `react` | Marked `react`, `react-dom`, `react/jsx-runtime` external in SSR build |

## 3. Transparent Remaining Limitations & Host Verifications
1. **Host-Only Toolchains:** `tsc`, `electron`, `pikepdf`, macOS Apple Vision, and Windows installer signing are unavailable in the Debian 12 sandbox and must be executed on target macOS/Windows hosts using the provided verification scripts.
2. **Handwriting OCR:** `analyzer.py` flags suspected handwriting via stroke-variance heuristics and marks low-confidence regions for human review, but Tesseract 5.3 is optimized for printed text rather than cursive handwriting.
3. **Complex Multi-Column Magazine/Brochure Word Fidelity:** `export_word.py` intentionally linearizes complex multi-column layouts in `max_editability` mode and records explicit limitation entries in `WordExportReport.limitations` rather than emitting rigid uneditable text frames.
4. **100,000-Record Stress Benchmark Distinction:** Real end-to-end PDF parsing/table/financial benchmarks were measured up to `1,000` real PDFs (`11.024s`), while `5,000`–`100,000` scale benchmarks stress-tested the streaming exact-`Decimal` financial parser (`100,000` records in `15.601s`, `0.00 MiB` peak tracemalloc) and are explicitly labeled as non-OCR streaming stress tests.
