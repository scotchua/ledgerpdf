import { z } from 'zod'

export const PRODUCTION_THEMES = ['light', 'dark', 'high-contrast'] as const
export type ProductionTheme = (typeof PRODUCTION_THEMES)[number]

export const PRODUCTION_TABS = [
  'optimize',
  'pages',
  'marks',
  'accessibility',
  'standards',
  'assembly',
  'cleanup',
  'workflows'
] as const
export type ProductionTab = (typeof PRODUCTION_TABS)[number]

export const PRODUCTION_INSPECT_OPS = [
  'production_space_analyze',
  'production_page_boxes_inspect',
  'production_a11y_audit',
  'production_a11y_tree',
  'production_standards_inspect',
  'production_preflight_profile',
  'production_attachments_inspect',
  'production_cleanup_classify',
  'production_cleanup_blanks',
  'production_cleanup_preview',
  'production_marks_preview',
  'production_workflows_list'
] as const
export type ProductionInspectOp = (typeof PRODUCTION_INSPECT_OPS)[number]

export const PRODUCTION_WRITE_OPS = [
  'production_optimize',
  'production_page_boxes_edit',
  'production_crop_batch',
  'production_normalize',
  'production_deskew',
  'production_impose_nup',
  'production_impose_booklet',
  'production_tile_poster',
  'production_marks_apply',
  'production_marks_remove',
  'production_bates_batch',
  'production_a11y_repair',
  'production_pdfa_convert',
  'production_assemble',
  'production_regenerate_toc',
  'production_attachments_add',
  'production_attachments_remove',
  'production_attachments_extract',
  'production_portfolio_create',
  'production_cleanup_apply',
  'production_cleanup_ocr',
  'production_workflow_run'
] as const
export type ProductionWriteOp = (typeof PRODUCTION_WRITE_OPS)[number]

export const productionInspectOpSchema = z.enum(PRODUCTION_INSPECT_OPS)
export const productionWriteOpSchema = z.enum(PRODUCTION_WRITE_OPS)
export const productionThemeSchema = z.enum(PRODUCTION_THEMES)

export interface ProductionPreferences {
  theme: ProductionTheme
  recentProfile: string
  recentWorkflow: string
  recentPreflight: string
}

export const DEFAULT_PRODUCTION_PREFS: ProductionPreferences = {
  theme: 'dark',
  recentProfile: 'office',
  recentWorkflow: 'optimize-financial-statements-email',
  recentPreflight: 'pdfa-2b'
}

export interface ProductionPreviewToken {
  previewId: string
  operation: ProductionWriteOp
  sourcePath: string
  sourceSha256: string
  outputPath: string
  paramsSummary: string
  createdAt: string
}

export interface ProductionHandoffItem {
  id: string
  operation: ProductionWriteOp
  sourcePath: string
  sourceSha256: string
  outputPath: string
  params: Record<string, unknown>
  reason: string
  proposedAt: string
  status: 'pending' | 'approved' | 'rejected'
  resolvedAt?: string
  resolutionNote?: string
}

export interface ProductionResult<T = Record<string, unknown>> {
  ok: boolean
  code?: string
  error?: string
  result?: T
}

export function safeProductionError(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err ?? 'Production operation failed.')
  // Strip local absolute paths and multiline tracebacks before crossing IPC/MCP boundaries
  const firstLine = raw.split(/\r?\n/, 1)[0] ?? 'Production operation failed.'
  return firstLine
    .replace(/\/Users\/[^\s'"]+/g, '[path]')
    .replace(/\/tmp\/[^\s'"]+/g, '[tmp]')
    .replace(/[A-Za-z]:\\[^\s'"]+/g, '[path]')
    .slice(0, 320)
}
