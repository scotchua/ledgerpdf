# Desktop progress

This checklist tracks the desktop goal. That goal is an Acrobat replacement with
integrated accounting workpapers and agent support. Run
`python3 tools/desktop_progress.py` for the current score. The calculator reads
only this file.

Rubric version 1

## What the score means

- The score counts planning points out of 100 across fixed, weighted criteria.
- Version 1 is calibrated so the main tree after PR #23 scores 66. That matches
  the estimate given after #23 merged. It is a planning measure. It does not
  measure Acrobat parity or time remaining.
- Each criterion is earned whole or not at all. There are no partial points.
- iPad work is deferred and scored separately. It never counts here.

## Baseline

- Version 1 was checked against main after PR #23 at commit
  `27a1296f6f44226618fba2c0993f99701b6aae06`.
- Rows marked `#23` were verified in that tree. They were not all delivered by
  #23.
- Every earned row cites test or verification files present in that tree.

## Rules

- A row counts only after its PR merges into main and its cited tests pass on
  main. A proposal in an open PR counts for nothing.
- An earned row names its merge PR and cites at least one test, verify or check
  file.
- An open row states the acceptance outcome still owed. It carries `none` for
  Merged and Evidence.
- Feature PRs change only Status, Merged and Evidence.
- IDs, categories, points, category totals and criterion wording are the rubric.
  Change them only in a dedicated PR that bumps the rubric version and adds a
  rebaseline row. The calculator fails a comparison when the rubric changes
  without that bump.
- Prefer new rows under a new version over rewording existing ones.

## Commands

- `python3 tools/desktop_progress.py` validates and scores the working tree.
- `python3 tools/desktop_progress.py --rev main` scores a revision.
- `python3 tools/desktop_progress.py --compare <merge>^1 <merge>` reports the
  old and new score, the signed change and the items that changed.

## Categories

<!-- categories:start -->
| Category | Points |
| --- | --- |
| Editing | 20 |
| Workpapers | 18 |
| Organization and navigation | 10 |
| Markup and comparison | 8 |
| Forms | 8 |
| OCR and tables | 10 |
| Conversion | 7 |
| Privacy and preservation | 7 |
| Agents | 6 |
| Accessibility and release | 4 |
| Digital signatures | 2 |
<!-- categories:end -->

## Checklist

<!-- checklist:start -->
| ID | Category | Points | Status | Merged | Criterion | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| EDIT-01 | Editing | 3 | earned | #23 | Replace or remove one native text run of a saved PDF into a new file, with a before and after preview and restore from the recorded parent. | `engine/tests/test_edit_copy.py`, `engine/tests/test_edit_copy_io.py`, `app/scripts/verify-edit-copy-original-ipc.mjs` |
| EDIT-02 | Editing | 2 | earned | #23 | Change the final digit, final word or one chosen word occurrence in the original embedded font, refused when the fit or glyphs cannot be proven. | `engine/tests/test_edit_copy_digit.py`, `engine/tests/test_edit_copy_word.py`, `engine/tests/test_edit_copy_word_fit.py` |
| EDIT-03 | Editing | 2 | earned | #23 | Replace, move or resize one image use into a new file, refused when the change would hide or reveal other content. | `engine/tests/test_image_copy.py`, `engine/tests/test_image_move_copy.py`, `engine/tests/test_image_resize.py` |
| EDIT-04 | Editing | 1 | earned | #23 | Continue editing a saved copy only while its identity and digest match the saved output. | `app/scripts/verify-edit-copy-continue-ipc.mjs` |
| EDIT-05 | Editing | 4 | earned | #44 | Paragraph reflow. Editing a multi-line paragraph rewraps it inside its column with the original font, size and leading, and pdfium and poppler renders match. | `engine/tests/test_native_editor_acceptance.py`, `engine/tests/test_native_editor_paragraph.py`, `engine/tests/test_native_editor_fonts.py` |
| EDIT-06 | Editing | 2 | earned | #44 | Add a new text box anywhere on a page with a chosen embedded font, size and color, and it extracts as text in two independent readers. | `engine/tests/test_native_editor_acceptance.py`, `engine/tests/test_native_editor_textbox.py` |
| EDIT-07 | Editing | 2 | earned | #53 | Edit any character in an embedded subset font by extending the subset, verified by extraction and render comparison on a fixed corpus. | `engine/tests/test_native_editor_font_corpus.py`, `engine/tests/test_native_editor_fonts.py`, `app/scripts/verify-native-editor-electron.cjs`, `app/scripts/verify-native-editor-ipc.mjs` |
| EDIT-08 | Editing | 2 | earned | #44 | Edit text in a tagged PDF and keep its structure tree consistent, verified by an accessibility check before and after. | `engine/tests/test_native_editor_tagged.py`, `engine/tests/test_native_editor_tag_integrity.py` |
| EDIT-09 | Editing | 2 | earned | #44 | Insert a new image or vector object on a page into a new file, with preview and the same refusal rules as image edits. | `engine/tests/test_native_editor_acceptance.py`, `engine/tests/test_native_editor_objects.py`, `engine/tests/test_native_editor_provenance.py` |
| WP-01 | Workpapers | 3 | earned | #23 | Calculator tapes round each running result to cents, and binder memory stores and recalls exact integer cents. | `engine/tests/test_tape.py`, `app/scripts/verify-calculator-memory.ts`, `app/scripts/verify-calculator-memory-mcp.mjs` |
| WP-02 | Workpapers | 3 | earned | #23 | A printed PDF amount found in the binder adds to a tape with its native sign and a link to its exact source region. | `engine/tests/test_tape_links.py`, `engine/tests/test_signed_separated_figures.py`, `app/scripts/verify-find-to-tape-mcp.mjs` |
| WP-03 | Workpapers | 3 | earned | #23 | Footing exceptions take a Resolve or Waive decision with reason and initials that survives save and reopen with the original finding intact. | `engine/tests/test_footing_disposition_session.py`, `engine/tests/test_detached_footing_session.py`, `app/scripts/verify-footing-disposition-mcp.mjs` |
| WP-04 | Workpapers | 2 | earned | #23 | The exception register counts open and decided findings exactly and refuses a stale confirmation. | `engine/tests/test_exception_register.py`, `app/scripts/verify-exception-register-mcp.mjs` |
| WP-05 | Workpapers | 2 | earned | #23 | Paired connector references jump between lead sheet and schedule and keep exact destinations after reorder and export. | `engine/tests/test_connector_destinations.py`, `app/scripts/verify-connector-peer-mcp.mjs` |
| WP-06 | Workpapers | 2 | earned | #23 | Stated totals and grand totals compare to tape results and print on their own linked row. | `app/scripts/verify-stated-total-mcp.mjs`, `app/scripts/verify-tape-grand-total.ts` |
| WP-07 | Workpapers | 3 | earned | #28 | Reviewer sign-off. Preparer and reviewer initials and dates per workpaper section persist in the binder, show in send-out review and cannot be applied by an agent. | `app/scripts/section-signoff-check.mjs`, `app/scripts/section-signoff-engine-check.ts`, `engine/tests/test_section_signoff_session.py`, `engine/tests/test_section_signoff_evidence.py`, `engine/tests/test_section_signoff_widgets.py`, `app/scripts/verify-section-signoff-hidden.py`, `app/scripts/live-check.mjs` |
| NAV-01 | Organization and navigation | 3 | earned | #23 | Bookmarks move with their pages, and native outline views and named destinations survive reorder, save, reopen and export. | `engine/tests/test_outline_destinations.py`, `engine/tests/test_named_destination_lookup.py`, `app/scripts/verify-model.ts` |
| NAV-02 | Organization and navigation | 2 | earned | #23 | Extract chosen pages or a bookmarked section in any order, or crop a page by measured points, into a new file. | `engine/tests/test_extract_pages.py`, `engine/tests/test_extract_bookmark_sections.py`, `engine/tests/test_crop_page.py` |
| NAV-03 | Organization and navigation | 2 | earned | #23 | Native page labels and internal links are kept and follow their target pages. | `engine/tests/test_page_labels.py`, `engine/tests/test_native_links.py` |
| NAV-04 | Organization and navigation | 2 | earned | #23 | Find an amount or phrase across the binder and highlight its exact position, scans included when OCR is on. | `app/scripts/verify-binder-find.ts`, `app/scripts/verify-binder-find-hidden.py` |
| NAV-05 | Organization and navigation | 1 | earned | #43 | Split one PDF into separate files by top-level bookmark or fixed page count in one operation, each output checked page for page against the source. | `engine/tests/test_split_pdf.py` |
| MK-01 | Markup and comparison | 2 | earned | #23 | Tick marks, stamps, tapes and shapes export as standard annotations that land within tolerance in pdfium and poppler. | `engine/tests/test_graphic_pdf.py`, `engine/tests/test_shape_pdfkit_compatibility.py`, `app/scripts/verify-viewers.mjs` |
| MK-02 | Markup and comparison | 2 | earned | #23 | Native notes, text highlights and replies are listed, added and answered on a new copy without changing the source. | `engine/tests/test_source_comments.py`, `engine/tests/test_native_note_copy.py`, `engine/tests/test_text_highlight_copy.py`, `engine/tests/test_comment_reply_copy.py` |
| MK-03 | Markup and comparison | 2 | earned | #23 | Compare a page or page range of two PDFs with text line deltas and a visual difference image, leaving both files intact. | `engine/tests/test_compare_pages.py`, `engine/tests/test_compare_range.py` |
| MK-04 | Markup and comparison | 1 | earned | #51 | Set a review status (Accepted, Rejected, Cancelled or Completed) on a native comment as a standard status reply that Acrobat displays. | `engine/tests/test_comment_status_copy.py`, `tools/delivery_validation/verify_acrobat_comments.py` |
| MK-05 | Markup and comparison | 1 | earned | #51 | Exchange comments with Acrobat through XFDF import and export with no lost or duplicated annotations on a fixed corpus. | `engine/tests/test_xfdf_exchange.py`, `tools/delivery_validation/verify_acrobat_comments.py` |
| FORM-01 | Forms | 2 | earned | #23 | Fill text and checkbox fields across several pages and save one new interactive PDF whose saved appearances match the values. | `engine/tests/test_form_copy.py`, `engine/tests/test_form_batch.py` |
| FORM-02 | Forms | 2 | earned | #23 | Fill dropdown and radio fields by export value without changing other widgets. | `engine/tests/test_form_choice_copy.py`, `engine/tests/test_form_radio_copy.py` |
| FORM-03 | Forms | 1 | earned | #23 | Author blank text and checkbox fields on a static PDF copy that the fill tools then fill and save. | `engine/tests/test_form_author.py` |
| FORM-04 | Forms | 2 | earned | #51 | Author dropdown, radio, date and signature fields with a set tab order, verified fillable in Acrobat and the app. | `engine/tests/test_form_advanced_author.py`, `engine/tests/test_form_acrobat_saved.py`, `tools/delivery_validation/verify_acrobat_forms.py` |
| FORM-05 | Forms | 1 | earned | #57 | Field calculations and number formats compute the same in the app and Acrobat on a fixed tax form corpus. | `tools/delivery_validation/verify_acrobat_forms.py` |
| OCR-01 | OCR and tables | 3 | earned | #23 | Make a scanned page searchable in a new file with the page image unchanged and words labeled as OCR estimates. | `engine/tests/test_searchable_copy.py`, `engine/tests/test_ocr_writer_provenance.py`, `engine/tests/test_ocr_vision_bridge.py` |
| OCR-02 | OCR and tables | 1 | earned | #23 | Batch OCR adds text layers to the scanned pages of a mixed document and skips pages that already have native text. | `engine/tests/test_searchable_copy.py`, `app/scripts/verify-searchable-copy-mcp.mjs` |
| OCR-03 | OCR and tables | 3 | earned | #23 | Export a page table to an .xlsx file with the source unchanged, and recover bordered, borderless and multipage table structure. | `engine/tests/test_table_export.py`, `engine/tests/document_intelligence/test_milestone4_tables.py` |
| OCR-04 | OCR and tables | 3 | open | none | Measured OCR accuracy. A fixed labeled corpus of scanned financial pages meets documented character and exact-amount thresholds on every release. | none |
| CONV-01 | Conversion | 2 | earned | #23 | Spreadsheets, CSV, Word and Markdown files import as binder pages, and spreadsheet cells extract as real text. | `spike/verify_text.py`, `engine/tests/test_document_pagination.py` |
| CONV-02 | Conversion | 2 | earned | #23 | Export chosen pages to PNG, JPEG or text with the source unchanged and no partial output on failure. | `engine/tests/test_page_export.py` |
| CONV-03 | Conversion | 2 | earned | #56 | Professional print and preflight. Print vector pages at device resolution instead of 144 dpi images, after a preflight report on fonts, color spaces and page boxes. | `app/scripts/verify-delivery-prep-desktop.py`, `app/scripts/verify-vector-print.mjs`, `app/scripts/verify-print-page-boxes.mjs` |
| CONV-04 | Conversion | 1 | earned | #27 | Save a PDF/A copy that passes an independent validator. | `engine/tests/test_pdfa_export.py` |
| PRIV-01 | Privacy and preservation | 2 | earned | #23 | Redact up to 64 areas across pages into a new file with the selected areas permanently blacked out. | `engine/tests/test_redaction_copy.py`, `engine/tests/test_redaction_batch.py` |
| PRIV-02 | Privacy and preservation | 1 | earned | #23 | Sanitize a copy by removing embedded files, JavaScript and launch actions while page content stays unchanged. | `engine/tests/test_sanitize_copy.py` |
| PRIV-03 | Privacy and preservation | 2 | earned | #23 | The binder stays one PDF with its editable session inside, and imported annotations survive editable reopen. | `spike/check_single_file.py`, `app/scripts/verify-single-file.mjs` |
| PRIV-04 | Privacy and preservation | 2 | earned | #26 | Search and redact. Remove every occurrence of a term or pattern such as an SSN or EIN as text without rasterizing whole pages, verified by extraction in two readers. | `engine/tests/test_text_redaction.py` |
| AGT-01 | Agents | 3 | earned | #23 | An MCP agent drives the same binder model as the UI, every action is attributed and journalled, and agent marks are removable by run. | `app/scripts/mcp-check.mjs`, `app/scripts/live-check.mjs` |
| AGT-02 | Agents | 2 | earned | #23 | Standalone agent file access is refused outside user-approved folders, and an agent-compiled engagement binder is checked against a hidden answer key. | `app/scripts/mcp-check.mjs`, `spike/verify_engagement.py` |
| AGT-03 | Agents | 1 | earned | #41 | Per-action approval. A user can hold agent writes to the open binder for individual approval before they apply. | `app/scripts/verify-live-approval.ts`, `app/scripts/live-approval-check.mjs` |
| A11Y-01 | Accessibility and release | 1 | earned | #23 | Inspect a PDF's tagging, title and language read-only, and set the title and language on a new copy. | `engine/tests/test_accessibility_inspection.py`, `engine/tests/test_document_properties_copy.py`, `app/scripts/verify-pdf-accessibility-ipc.mjs` |
| REL-01 | Accessibility and release | 1 | earned | #23 | Release checks tie app and engine versions together and enforce Electron fuses and packaging settings. | `app/scripts/verify-release-config.mjs`, `app/scripts/verify-package.mjs` |
| A11Y-02 | Accessibility and release | 1 | open | none | Accessible output. Binder exports carry tags that pass an independent PDF/UA check, and the desktop UI passes a keyboard and screen reader audit. | none |
| REL-02 | Accessibility and release | 1 | open | none | A signed Windows installer that installs without an unrecognised publisher warning. | none |
| SIG-01 | Digital signatures | 1 | earned | #26 | Validate existing digital signatures and show signer, time and integrity without changing the file. | `engine/tests/test_pdf_signatures.py` |
| SIG-02 | Digital signatures | 1 | earned | #51 | Apply a certificate-based signature that validates in Acrobat and keeps earlier signatures valid. | `app/scripts/verify-certificate-signing-desktop.py`, `tools/delivery_validation/verify_acrobat_signatures.py` |
<!-- checklist:end -->

## Rebaseline log

<!-- rebaseline:start -->
| Version | Baseline | Reason |
| --- | --- | --- |
| 1 | Main after PR #23 at 27a1296f6f44 | Initial calibration to the 66 of 100 estimate given after #23 merged. |
<!-- rebaseline:end -->
