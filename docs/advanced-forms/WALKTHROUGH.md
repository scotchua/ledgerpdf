# Walkthrough — Advanced Fillable Forms & Calculations (`FORM-04` & `FORM-05`)

## 1. Preparer Desktop UI (`FormAuthorWorkspace`)

1. Open **Tools -> Create fillable PDF** (`.form-author-trigger`) and select a saved static PDF.
2. Add fields across single or multiple pages:
   - `text`, `checkbox`, `dropdown`, `radio` (including cross-page linked widgets), `date` (`YYYY-MM-DD`, `MM/DD/YYYY`, `DD/MM/YYYY`, `MMM DD, YYYY`), and blank unsigned `signature` placeholders.
3. Configure metadata and layout in the inspector:
   - Set `/TU` descriptions, `required` and `read_only` `/Ff` flags, defaults (`/DV`), align/distribute multi-selected fields, duplicate (`Ctrl/Cmd+D`), undo/redo (`Ctrl/Cmd+Z`), and adjust zoom or tab order (`explicit`, `row`, `column`, `structure`).
4. Attach deterministic numeric formatting and `Decimal` calculations:
   - Select display format (`number`, `currency`, `percent`, rounding modes `half_up` / `half_even` / etc.) and calculation operations (`sum`, `difference`, `product`, `ratio`, `percent`, `round`, `if_blank`, or safe AST `formula`).
5. Click **Test fill draft** (`#form-author-test-draft`) to evaluate inputs, date parsing, overrides, and live recalculation strictly in memory with zero disk output.
6. Click **Preview ... new fields**, inspect the rendered PNG and field list, then click **Save a separate PDF…** to write a new file while leaving the source PDF unchanged.

## 2. Preparer Fill & Override UI (`FormCopyWorkspace`)

1. Open **Tools -> Fill a PDF form** (`.form-copy-trigger`) and choose the authored PDF.
2. Select a calculated field (e.g., `total_rev`) to inspect `.form-copy-deps` source dependency links and jump directly to upstream inputs; unsigned signature slots display a non-fillable placeholder notice.
3. Queue edits across pages and click **Preview recalculation** to inspect calculated totals, explicit calculation order, and override status before generating the full visual preview and saving a separate filled copy.

## 3. Agent / MCP Parity

The public MCP server (`app/src/mcp/server.ts`) exposes matching workflows bound to approved paths and SHA-256 document/plan tokens:
- `form_author_inspect` / `form_author_preview` / `form_author_apply` / `form_author_draft_fill`
- `form_copy_inspect` / `form_copy_preview_recalc` / `form_copy_preview` / `form_copy_apply` and `form_batch_preview` / `form_batch_apply`
