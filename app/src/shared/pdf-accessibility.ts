import { z } from 'zod'

export const ACCESSIBILITY_DEFAULT_LIMIT = 10
export const ACCESSIBILITY_MAX_LIMIT = 20
export const ACCESSIBILITY_MAX_PAGES = 10_000

const index = z.number().int().min(0).max(ACCESSIBILITY_MAX_PAGES - 1)
const presence = z.enum(['present', 'absent', 'unknown'])

/** Only scalar observations may cross the native boundary. */
export const pdfAccessibilityReportSchema = z.object({
  source_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  page_count: z.number().int().min(1).max(ACCESSIBILITY_MAX_PAGES),
  start_page_index: index,
  limit: z.number().int().min(1).max(ACCESSIBILITY_MAX_LIMIT),
  next_page_index: index.nullable(),
  title_state: presence,
  language_state: presence,
  marked_state: z.enum(['marked', 'unmarked', 'absent', 'unknown']),
  structure_tree_state: z.enum(['present', 'empty', 'absent', 'unknown']),
  pages: z.array(z.object({
    page_index: index,
    text_state: z.enum(['present', 'none', 'unknown']),
  }).strict()).min(1).max(ACCESSIBILITY_MAX_LIMIT),
}).strict().refine(report => {
  const end = Math.min(report.start_page_index + report.limit, report.page_count)
  return report.pages.length === end - report.start_page_index
    && report.pages.every((page, offset) => page.page_index === report.start_page_index + offset)
    && report.next_page_index === (end < report.page_count ? end : null)
}, 'Invalid accessibility page window')

export type PdfAccessibilityReport = z.infer<typeof pdfAccessibilityReportSchema>
export interface PdfAccessibilitySelection {
  sourceId: string
  name: string
  report: PdfAccessibilityReport
}

export function matchesAccessibilityWindow(report: PdfAccessibilityReport, startPageIndex: number,
  limit: number, expectedSha256?: string): boolean {
  return report.start_page_index === startPageIndex && report.limit === limit
    && (expectedSha256 === undefined || report.source_sha256 === expectedSha256.toLowerCase())
}
