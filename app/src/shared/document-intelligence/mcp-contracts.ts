/**
 * Milestone 15: Typed MCP Agent Tool Contracts (32 Tools) — TypeScript + Zod
 *
 * Isolated under app/src/shared/document-intelligence/ (does NOT modify
 * existing production MCP registry or IPC handlers). Mirrors Python
 * `engine/workpaper_engine/document_intelligence/mcp_tools.py`.
 */

import { z } from 'zod';

export const BBoxSchema = z.tuple([
  z.number().min(0).max(1),
  z.number().min(0).max(1),
  z.number().min(0).max(1),
  z.number().min(0).max(1),
]);

export const PaginationSchema = z.object({
  offset: z.number().int().min(0).default(0),
  limit: z.number().int().min(1).max(100).default(50),
});

export const WriteGateSchema = z.object({
  preview_only: z.boolean().optional(),
  confirm_token: z.string().min(8).optional(),
  overwrite: z.boolean().optional(),
});

export const PathInputSchema = z.object({
  path: z.string().min(1),
  expected_sha256: z.string().length(64).optional(),
});

export const DOCUMENT_INTELLIGENCE_MCP_TOOLS = [
  'document_analyze',
  'document_classify_pages',
  'document_get_ir',
  'document_ocr_run',
  'document_ocr_region',
  'document_ocr_searchable_pdf',
  'document_ocr_quality_report',
  'document_ocr_correct_word',
  'document_layout_reconstruct',
  'document_extract_by_mode',
  'document_tables_extract',
  'document_tables_correct',
  'document_tables_save_config',
  'document_financial_parse_amount',
  'document_financial_classify',
  'document_financial_validate',
  'document_export_excel',
  'document_export_word',
  'document_export_pptx',
  'document_export_universal',
  'document_convert_to_pdf',
  'document_template_match',
  'document_template_apply',
  'document_template_batch_excel',
  'document_tax_recognize',
  'document_separation_detect',
  'document_separation_export',
  'document_workpaper_create_tape',
  'document_workpaper_sync_exceptions',
  'document_batch_submit',
  'document_batch_status',
  'document_extraction_audit',
] as const;

export type DocumentIntelligenceToolName = (typeof DOCUMENT_INTELLIGENCE_MCP_TOOLS)[number];

export const MCP_TOOL_INPUT_SCHEMAS: Record<DocumentIntelligenceToolName, z.ZodObject<any>> = {
  document_analyze: PathInputSchema.extend({ detect_handwriting: z.boolean().optional() }),
  document_classify_pages: PathInputSchema.merge(PaginationSchema.partial()),
  document_get_ir: PathInputSchema.extend({ pages: z.array(z.number().int().min(0)).optional() }).merge(PaginationSchema.partial()),
  document_ocr_run: PathInputSchema.extend({
    pages: z.array(z.number().int().min(0)).optional(),
    backend: z.enum(['auto', 'tesseract', 'macos-vision', 'onnxruntime', 'windows-ocr']).optional(),
  }).merge(PaginationSchema.partial()),
  document_ocr_region: PathInputSchema.extend({
    pages: z.array(z.number().int().min(0)).optional(),
    region: BBoxSchema,
    backend: z.enum(['auto', 'tesseract', 'macos-vision', 'onnxruntime', 'windows-ocr']).optional(),
  }),
  document_ocr_searchable_pdf: PathInputSchema.extend({ output_path: z.string().min(1) }).merge(WriteGateSchema),
  document_ocr_quality_report: PathInputSchema.extend({ pages: z.array(z.number().int().min(0)).optional() }),
  // A caller can submit a proposed correction, never a reviewer identity.
  document_ocr_correct_word: PathInputSchema.extend({
    expected_sha256: z.string().regex(/^[a-f0-9]{64}$/i),
    page_index: z.number().int().min(0),
    word_id: z.string().min(1),
    source_box: BBoxSchema,
    original_text: z.string().min(1),
    corrected_text: z.string().min(1),
  }),
  document_layout_reconstruct: PathInputSchema,
  document_extract_by_mode: PathInputSchema.extend({ mode: z.enum(['exact_visual', 'logical_reading_order', 'plain_text', 'structured_document', 'accessibility_reading_order']) }),
  document_tables_extract: PathInputSchema.extend({ pages: z.array(z.number().int().min(0)).optional(), join_multipage: z.boolean().optional() }).merge(PaginationSchema.partial()),
  document_tables_correct: PathInputSchema.extend({ header_rows: z.array(z.number().int().min(0)).optional(), reassign: z.tuple([z.number().int(), z.number().int(), z.string()]).optional() }),
  document_tables_save_config: PathInputSchema.extend({ output_path: z.string().min(1) }).merge(WriteGateSchema),
  document_financial_parse_amount: z.object({ raw: z.string(), normal_balance: z.enum(['DR', 'CR']).optional() }),
  document_financial_classify: PathInputSchema,
  document_financial_validate: PathInputSchema,
  document_export_excel: PathInputSchema.extend({
    output_path: z.string().min(1),
    profile: z.enum([
      'exact_appearance',
      'editable_accounting',
      'clean_analysis',
      'normalized_transactions',
      'evidence_linked',
      'prior_year_comparison',
      'reconciliation_review',
    ]).optional(),
  }).merge(WriteGateSchema),
  document_export_word: PathInputSchema.extend({ output_path: z.string().min(1), profile: z.enum(['max_visual_fidelity', 'max_editability', 'clean_reconstruction', 'accessible']).optional() }).merge(WriteGateSchema),
  document_export_pptx: PathInputSchema.extend({ output_path: z.string().min(1), mode: z.enum(['max_fidelity', 'editable_reconstruction', 'presentation_cleanup']).optional() }).merge(WriteGateSchema),
  document_export_universal: PathInputSchema.extend({ output_path: z.string().min(1), format: z.enum(['docx', 'xlsx', 'pptx', 'csv', 'tsv', 'json', 'xml', 'html', 'markdown', 'txt', 'rtf', 'png', 'jpeg', 'tiff', 'webp', 'svg']) }).merge(WriteGateSchema),
  document_convert_to_pdf: PathInputSchema.extend({ output_path: z.string().min(1) }).merge(WriteGateSchema),
  document_template_match: PathInputSchema.extend({ template_paths: z.array(z.string().min(1)) }),
  document_template_apply: PathInputSchema.extend({ template_path: z.string().min(1) }),
  document_template_batch_excel: z.object({ template_path: z.string().min(1), paths: z.array(z.string().min(1)), output_path: z.string().min(1) }).merge(WriteGateSchema),
  document_tax_recognize: PathInputSchema,
  document_separation_detect: PathInputSchema,
  document_separation_export: PathInputSchema.extend({ output_path: z.string().min(1) }).merge(WriteGateSchema),
  document_workpaper_create_tape: PathInputSchema.extend({ binder_id: z.string().optional(), source_id: z.string().optional(), col_index: z.number().int().min(0).optional() }),
  document_workpaper_sync_exceptions: PathInputSchema.extend({ binder_id: z.string().optional(), source_id: z.string().optional() }),
  document_batch_submit: z.object({ paths: z.array(z.string().min(1)), output_dir: z.string().min(1).describe('Folder inside an approved folder where every batch file is written. Required.'), recipe: z.enum(['accounting', 'tax_organizer']).optional() }),
  document_batch_status: z.object({ job_id: z.string().min(1) }),
  document_extraction_audit: PaginationSchema.partial(),
};

/** Same limits as the engine (corrected_table.py), checked first in the main process. */
export const CORRECTED_TABLE_LIMITS = {
  rows: 10_000,
  cols: 256,
  cells: 200_000,
  cellChars: 32_767,
  totalChars: 5_000_000,
  periodChars: 200,
} as const;

export const CorrectedTableSchema = z
  .object({
    matrix: z
      .array(z.array(z.string().max(CORRECTED_TABLE_LIMITS.cellChars)).min(1).max(CORRECTED_TABLE_LIMITS.cols))
      .min(1)
      .max(CORRECTED_TABLE_LIMITS.rows),
    header_row_count: z.number().int().min(0),
    subtotal_rows: z.array(z.number().int().min(0)).max(CORRECTED_TABLE_LIMITS.rows).optional(),
    column_periods: z.record(z.string().regex(/^(?:0|[1-9]\d{0,3})$/), z.string().max(CORRECTED_TABLE_LIMITS.periodChars)).optional(),
    page_index: z.number().int().min(0).optional(),
  })
  .strict()
  .superRefine((table, ctx) => {
    const rows = table.matrix.length;
    const cols = table.matrix[0]?.length ?? 0;
    const refuse = (message: string) => ctx.addIssue({ code: 'custom', message });
    if (!cols || table.matrix.some((row) => row.length !== cols)) refuse('Every row must have the same number of columns.');
    if (rows * cols > CORRECTED_TABLE_LIMITS.cells) refuse('The table has too many cells.');
    let chars = 0;
    for (const row of table.matrix) for (const text of row) chars += text.length;
    if (chars > CORRECTED_TABLE_LIMITS.totalChars) refuse('The table holds too much text.');
    if (table.header_row_count > rows) refuse('header_row_count is outside the table.');
    if (table.subtotal_rows?.some((r) => r >= rows)) refuse('subtotal_rows is outside the table.');
    if (Object.keys(table.column_periods ?? {}).some((c) => Number(c) >= cols)) refuse('column_periods is outside the table.');
  });

export type CorrectedTableArgs = z.infer<typeof CorrectedTableSchema>;

/**
 * What the desktop screen may send. Only a person at the screen can export a
 * corrected table: the workbook says a person corrected it, so agents are
 * never offered this argument.
 */
export const DESKTOP_TOOL_INPUT_SCHEMAS: Record<DocumentIntelligenceToolName, z.ZodObject<any>> = {
  ...MCP_TOOL_INPUT_SCHEMAS,
  document_export_excel: MCP_TOOL_INPUT_SCHEMAS.document_export_excel.extend({
    corrected_table: CorrectedTableSchema.optional(),
  }),
};

export interface McpToolEnvelope<T = unknown> {
  ok: boolean;
  tool?: DocumentIntelligenceToolName;
  untrustedDocumentData?: boolean;
  securityNotice?: string;
  result?: T;
  error?: { code: string; message: string; details?: Record<string, unknown> };
}
