---
name: ledgerpdf-send-out
description: Prepare the copy of a LedgerPDF binder or PDF that leaves the firm - export, searchable text, page and Bates numbers, a DRAFT watermark, sanitizing and compressing - as new files a person checks before sending. Use for "get this ready to send", "Bates number this", "make a clean copy" or "stamp it DRAFT". Never sends anything. Not for review marks (ledgerpdf-tick-and-tie).
---

# Prepare a send-out copy

Use the connected LedgerPDF MCP server (`binder` and `pdf` tool groups). Every
step writes a NEW file; sources are never changed and existing files are
never overwritten, so choose an unused output name for each step. This skill
never sends, uploads or emails anything; a person does that after checking
the result.

## Order of work

Run only the steps the request asks for, in this order, each step reading the
previous step's output:

1. Export the binder: `binder_export` to one PDF, marks and tapes applied.
2. Redaction, only when asked: `redaction_copy_preview` then apply. Redaction
   turns every page into an image and drops native text, which is why it
   comes before the OCR step.
3. Searchable text: `pdf_ocr_batch_copy` recognizes every scanned page and
   skips pages that already have text. OCR text is an estimate; say so.
4. Numbers and watermark: `pdf_stamp_copy` with a header or footer
   (`{page}`, `{pages}`, `{date}`, `{bates}`), a Bates prefix and start, and a
   diagonal watermark such as DRAFT.
5. Clean: `pdf_sanitize_copy` strips metadata, scripts, attachments and
   hidden content.
6. Smaller file, only when size matters: `pdf_compress_copy`.

## Report

List each output file, the step that made it and any page counts the tools
returned (first and last Bates number, pages recognized, pages skipped). Name
the final file the person should check. If a step refused, stop there and
report the refusal; do not work around it.

## Rules

- Client return information is covered by IRC 7216. Do not move it to another
  engagement, entity or tool without confirmed consent.
- The agent lane stays off for real client documents unless the person has
  approved it for this work.
