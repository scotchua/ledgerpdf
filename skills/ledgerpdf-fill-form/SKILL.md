---
name: ledgerpdf-fill-form
description: Fill fields in a PDF form with LedgerPDF into a new copy, from values the person supplies or names a source for, with a preview before every write. Use for "fill this form", "complete these fields" or "put these values into the PDF". Not for making a flat PDF fillable (form_author tools) and not for deciding what a tax form should say.
---

# Fill a PDF form

Use the connected LedgerPDF MCP server (`forms` tool group). The source PDF is
never changed; filled values go to a new file. Values come from the person or
from a source they name. Never invent a value; if one is missing, leave the
field empty and list it.

## Order of work

1. `form_fields` for each page that has fields. Note each field's opaque id,
   type and, for dropdowns and radio groups, the exact export values. Pass the
   source SHA-256 it returns to every later call.
2. Match each requested value to one field. If a label is ambiguous, ask
   rather than guess.
3. One field: `form_fill_preview` then `form_fill_apply` with the preview id.
   Several fields: `form_batch_preview` (up to 24) then `form_batch_apply`
   with the exact plan token.
4. Check the preview's before and after values match the request before
   applying. Dropdown and radio values are export values; the label a person
   sees may differ.

## Report

The output file, each field filled with its value, and every field left empty
with the reason. Tax positions and form content are drafts for licensed
review, never final.

## Refusals

Password, hidden, scripted and signed fields are refused by design. Report
them; do not try to fill them another way.
