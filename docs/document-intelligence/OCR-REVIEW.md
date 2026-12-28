# Correct a recognized word

Open **Document Intelligence → OCR Review → Run Local OCR** on a scan.
Select a word to see its source page and highlight. Use **Show more words**
or **Load more OCR pages** for longer scans.

1. Check the word against the image. The edit field identifies the original
   page even if you visit a different page in the preview.
2. Enter a single replacement word or amount, up to 256 printable characters
   without whitespace. Press Enter or select **Apply Correction**.
3. Check the updated word on its original page. **Reset draft** discards
   typing. **Undo correction** and **Redo correction** step through applied
   edits in order.

Corrections last only for this review. Changing documents, closing the
workspace or successfully running OCR again clears them. The workspace
asks before discarding pending edits. The original PDF, exported files,
recognition confidence and source data remain unchanged. Cancelling an
operation discards its response. Local recognition may still finish.

## Copy an alternative amount

If two OCR readings of the selected amount disagree, the review shows the
original amount and the other reading, exactly as OCR read them. Neither
is verified. Check the page image first.

- **Copy alternative to draft** fills the edit field only. Select **Apply
  Correction** or press Enter again to apply it for this session.
- Copying is unavailable while you have an unapplied draft. Apply it or
  select **Reset draft** first.
- No alternative appears unless the evidence belongs to that exact word
  and page, OCR marked it as conflicting, and it holds exactly two
  different readings that are both plain US-style amounts. A third
  reading, a duplicate record, or an amount containing spaces hides it.
  So does a refused correction that shows the PDF has changed. A hidden
  alternative does not mean the amount is correct.

## Agent access

Use the full-page result from `document_ocr_run` on an approved PDF.
For `document_ocr_correct_word`, send `path`, the returned `fileSha256`
as `expected_sha256`, the zero-based `page_index`, and the selected
word's `wordId`, `box` and `text` as `word_id`, `source_box` and
`original_text`. Send the replacement as `corrected_text`. Keep the
exact four normalized box coordinates. A cropped selection can reuse a
full-page word ID. Run full-page recognition to locate the correct word.

The tool rechecks the selected page and returns a validated proposal with
both texts, the source reference and `sessionOnly: true`. A caller owns
its own undo history. An agent proposal cannot write a person's review,
modify the desktop workspace, or update the PDF. If the file, word or
position changed, run recognition again and reselect the printed word.
