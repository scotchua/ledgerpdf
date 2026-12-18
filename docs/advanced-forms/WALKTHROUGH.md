# Walkthrough — Advanced Fillable Forms & Calculations (`FORM-04` & `FORM-05`)

## 1. Preparer Desktop UI (`FormAuthorWorkspace`)

1. Open **Tools -> Create fillable PDF** (`.form-author-trigger`) and select a saved static PDF.
2. Add fields across single or multiple pages:
   - `text`, `checkbox`, `dropdown`, `radio` (including cross-page linked widgets and keyboard arrow positioning on individual option boxes), `date`, and blank unsigned `signature` placeholders.
   - **Canonical Date Input Rule (`AF-docs-7`):** Date fields accept zero-padded calendar strings matching the field's configured `date_format` (`YYYY-MM-DD`, `MM/DD/YYYY`, `DD/MM/YYYY`, or English `MMM DD, YYYY`) or canonical ISO `YYYY-MM-DD` fallback. Ambiguous single-digit dates (e.g., `4/5/2026`, `2026-1-2`) and invalid calendar dates (`2026-02-29`) are strictly refused so `MM/DD/YYYY` vs `DD/MM/YYYY` fields never guess silently.
3. Configure metadata and layout in the inspector:
   - Set `/TU` descriptions, `required` and `read_only` `/Ff` flags, defaults (`/DV`), align/distribute multi-selected fields, duplicate (`Ctrl/Cmd+D`), undo/redo (`Ctrl/Cmd+Z`), and adjust zoom or explicit/reading-order tab order (`explicit`, `row`, `column`, `structure`).
4. Attach deterministic numeric formatting and `Decimal` calculations:
   - Select display format (`number`, `currency`, `percent`, rounding modes `half_up` / `half_even` / `floor` / `ceiling`) and calculation operations (`sum`, `difference`, `product`, `ratio`, `percent`, `round`, `if_blank`, or safe AST `formula`).
5. Click **Test fill draft** (`#form-author-test-draft`, wired to Desktop IPC `formAuthor:draftFill`) to evaluate inputs, date parsing, overrides, and live recalculation strictly in memory with zero disk output.
6. Click **Preview ... new fields**, inspect the rendered PNG and field list, then click **Save a separate PDF…** to write a new file while leaving the source PDF unchanged.

## 2. Preparer Fill & Override UI (`FormCopyWorkspace`)

1. Open **Tools -> Fill a PDF form** (`.form-copy-trigger`) and choose the authored PDF.
2. Select a calculated field (e.g., `total_rev`) to inspect `.form-copy-deps` source dependency links and jump directly to upstream inputs; unsigned signature slots and read-only fields display a non-fillable placeholder notice, and calculated fields reject direct value edits (`FORM_PROTECTED_FIELD`) while offering explicit override/reset controls when `allow_override=True`.
3. Queue edits across pages and click **Preview recalculation** (`formCopy:calcPreview`) to inspect calculated totals, explicit calculation order, and override status before generating the full visual preview and saving a separate filled copy.

## 3. Agent / MCP Parity (`app/src/mcp/server.ts`)

The public MCP server exposes matching workflows bound to approved folders and SHA-256 document/plan tokens (no silent self-approval; all 7 baseline tool names preserved):
- Inspection & Recalculation Preview: `form_fields` (field list, metadata, calculations, `/CO` calculation order, current override status), `form_calc_preview` (read-only recalculation, override, and reset preview verified against `source_sha256`).
- Single-Field Fill: `form_fill_preview`, `form_fill_apply`.
- Multi-Page Batch Fill / Overrides / Reset: `form_batch_preview`, `form_batch_apply`.
- Form Authoring: `form_author_preview` (returns PNG preview + scalar field metadata), `form_author_apply`.
- Desktop-only note: in-memory draft testing (`formAuthor:draftFill` / `form_author_draft_fill`) is Desktop UI / IPC only and is intentionally not registered as an MCP tool.
