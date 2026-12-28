/**
 * Milestone 40: Production MCP Server Registrar for all 32 Document Intelligence Tools.
 *
 * Registers every tool in `DOCUMENT_INTELLIGENCE_MCP_TOOLS` on LedgerPDF's real
 * `McpServer`, validating inputs via Zod (`MCP_TOOL_INPUT_SCHEMAS`), enforcing
 * LedgerPDF's `readAgentRootsSync()` approved-folder capability grants, and
 * dispatching over `runEngine({ cmd: 'docintel_invoke', ... })`.
 */

import path from 'node:path'
import { liveDir } from '../shared/live-endpoint'
import {
  DOCUMENT_INTELLIGENCE_MCP_TOOLS,
  MCP_TOOL_INPUT_SCHEMAS,
  type DocumentIntelligenceToolName
} from '../shared/document-intelligence/mcp-contracts'

export interface McpToolRegistrar {
  registerTool: (
    name: string,
    config: { title: string; description: string; inputSchema: any },
    handler: (args: any) => Promise<{ content: Array<{ type: 'text'; text: string }>; isError?: boolean }>
  ) => unknown
}

export interface DocIntelMcpDependencies {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  readApprovedRoots: () => string[] | Promise<string[]>
  includeTool?: (name: string) => boolean
}

const TOOL_DESCRIPTIONS: Record<DocumentIntelligenceToolName, string> = {
  document_analyze: 'Analyze a local PDF into the versioned IR (20 page/document traits).',
  document_classify_pages: 'Classify each page of a PDF (digital/scanned/hybrid/rotated/category).',
  document_get_ir: 'Retrieve bounded Intermediate Document Model (IR) page structure.',
  document_ocr_run: 'Run genuine local OCR (Tesseract, macOS Vision, ONNX Runtime) on a PDF.',
  document_ocr_region: 'Run local OCR on a normalized [x0, y0, x1, y1] page region.',
  document_ocr_searchable_pdf: 'Create an appearance-preserving searchable PDF copy (preview+confirm required).',
  document_ocr_quality_report: 'Audit OCR confidence, suspicious tokens, and unrecognized ink regions.',
  document_ocr_correct_word: 'Validate one OCR correction proposal for the caller’s current session. Use document_ocr_run fileSha256 as expected_sha256, the zero-based page_index, word_id, exact original_text and source_box copied from word.box. Keep the returned change in caller memory only. Nothing is saved to the PDF or attributed to a human reviewer.',
  document_layout_reconstruct: 'Reconstruct 23 semantic layout element types & reading order.',
  document_extract_by_mode: 'Extract document content in any of 5 structured/reading-order modes.',
  document_tables_extract: 'Extract bordered, scanned raster, and borderless financial tables with SourceRef.',
  document_tables_correct: 'Apply reversible table corrections (headers, cell text, data types).',
  document_tables_save_config: 'Save reusable table extraction JSON config (preview+confirm required).',
  document_financial_parse_amount: 'Parse a financial string using exact Decimal arithmetic (dash-safe).',
  document_financial_classify: 'Classify a document across 22 accounting & financial statement types.',
  document_financial_validate: 'Run exact-Decimal financial footing, roll-forward, and reconciliation checks.',
  document_export_excel: 'Export PDF tables to editable accounting Excel .xlsx (preview+confirm required).',
  document_export_word: 'Export PDF to editable Word .docx with native tables & headings (preview+confirm required).',
  document_export_pptx: 'Export PDF to editable PowerPoint .pptx slides (preview+confirm required).',
  document_export_universal: 'Export PDF to any of 16 universal formats (preview+confirm required).',
  document_convert_to_pdf: 'Convert local Office/Markup/Image files to PDF blocking macros & remote URLs (preview+confirm required).',
  document_template_match: 'Auto-match a PDF against reusable accounting extraction templates.',
  document_template_apply: 'Apply an accounting extraction template with strict layout-drift refusal.',
  document_template_batch_excel: 'Export consolidated multi-doc template batch to Excel (preview+confirm required).',
  document_tax_recognize: 'Recognize 19 US IRS tax forms with date-role separation, revision guard & PII redaction.',
  document_separation_detect: 'Detect document boundaries across multi-document packets using 13 cues.',
  document_separation_export: 'Split and organize separated packet PDFs + inventories (preview+confirm required).',
  document_workpaper_create_tape: 'Create an evidence-linked exact-Decimal calculator tape from an extracted table column.',
  document_workpaper_sync_exceptions: 'Sync financial discrepancies into open review exceptions without closing prior open items.',
  document_batch_submit: 'Run a crash-recoverable SQLite batch accounting or tax-organizer recipe. output_dir is required and must be inside an approved folder.',
  document_batch_status: 'Query progress, counts, and ETA for a local batch job.',
  document_extraction_audit: 'Read paginated, PII-redacted Document Intelligence audit trail.'
}

export function registerDocumentIntelligenceMcpTools(
  server: McpToolRegistrar,
  deps: DocIntelMcpDependencies
): DocumentIntelligenceToolName[] {
  const registered: DocumentIntelligenceToolName[] = []

  for (const toolName of DOCUMENT_INTELLIGENCE_MCP_TOOLS) {
    if (deps.includeTool && !deps.includeTool(toolName)) continue
    const schema = MCP_TOOL_INPUT_SCHEMAS[toolName]
    server.registerTool(
      toolName,
      {
        title: toolName.replace(/_/g, ' '),
        description: TOOL_DESCRIPTIONS[toolName],
        inputSchema: schema.shape
      },
      async (args: Record<string, unknown>) => {
        const roots = await deps.readApprovedRoots()
        if (!roots || !roots.length) {
          return {
            isError: true,
            content: [{
              type: 'text',
              text: JSON.stringify({
                ok: false,
                error: {
                  code: 'NO_APPROVED_ROOTS',
                  message: 'No approved folders configured in LedgerPDF Agent Access. Approve a folder in LedgerPDF first.'
                }
              })
            }]
          }
        }
        const parsed = schema.safeParse(args ?? {})
        if (!parsed.success) {
          return {
            isError: true,
            content: [{
              type: 'text',
              text: JSON.stringify({
                ok: false,
                error: {
                  code: 'INVALID_ARGUMENTS',
                  message: parsed.error.issues.map((i) => `${i.path.join('.')}: ${i.message}`).join('; ')
                }
              })
            }]
          }
        }
        const raw = await deps.runEngine({
          cmd: 'docintel_invoke',
          tool: toolName,
          args: parsed.data,
          approved_roots: roots,
          // The app's own data folder. App state never goes in an approved folder.
          state_dir: path.join(liveDir(), 'document-intelligence')
        })
        const envelope = (raw.result ?? raw) as { ok?: boolean }
        return {
          isError: !envelope.ok,
          content: [{ type: 'text', text: JSON.stringify(envelope, null, 2) }]
        }
      }
    )
    registered.push(toolName)
  }
  return registered
}
