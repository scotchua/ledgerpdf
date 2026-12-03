import { z } from 'zod'

export const EXTRACT_MAX_SOURCE_PAGES = 500
export const EXTRACT_MAX_SELECTED_PAGES = 100

const shaSchema = z.string().regex(/^[0-9a-f]{64}$/)
const labelSchema = z.string().max(1024)
const pageIndexSchema = z.number().int().min(0).max(EXTRACT_MAX_SOURCE_PAGES - 1)
const indicesSchema = z.array(pageIndexSchema).min(1).max(EXTRACT_MAX_SELECTED_PAGES)
  .refine(indices => new Set(indices).size === indices.length)

const sourceShape = {
  source_sha256: shaSchema,
  page_count: z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES)
}

export const extractInfoSchema = z.object({
  ...sourceShape,
  labels: z.array(labelSchema).min(1).max(EXTRACT_MAX_SOURCE_PAGES)
}).refine(info => info.labels.length === info.page_count)

export const extractPlanSchema = z.object({
  source_sha256: shaSchema,
  page_indices: indicesSchema
})

export const extractPreviewSchema = z.object({
  ...sourceShape,
  page_indices: indicesSchema,
  preview_id: z.string().min(1).max(256),
  omitted_bookmarks: z.number().int().min(0).max(1_000_000),
  omitted_links: z.number().int().min(0).max(1_000_000),
  labels: z.array(labelSchema).min(1).max(EXTRACT_MAX_SELECTED_PAGES)
})
  .refine(preview => preview.labels.length === preview.page_indices.length &&
    preview.page_indices.every(index => index < preview.page_count))

export const extractApplySchema = extractPreviewSchema.safeExtend({
  output_path: z.string().min(1), output_sha256: shaSchema
})

export type ExtractInfo = z.infer<typeof extractInfoSchema>
export type ExtractPlan = z.infer<typeof extractPlanSchema>
export type ExtractPreview = z.infer<typeof extractPreviewSchema>
export type ExtractApply = z.infer<typeof extractApplySchema>
export interface ExtractSelection extends ExtractInfo { sourceId: string; name: string }
export interface ExtractSaved { output: string; outputSha256: string; cleanupIncomplete?: true }

/** Preserve the person's order and reject duplicates rather than silently deduping. */
export function physicalPageNumbersToIndices(numbers: number[], pageCount: number): number[] {
  if (!Number.isSafeInteger(pageCount) || pageCount < 1 || pageCount > EXTRACT_MAX_SOURCE_PAGES ||
      !Array.isArray(numbers) || numbers.length < 1 || numbers.length > EXTRACT_MAX_SELECTED_PAGES ||
      numbers.some(number => !Number.isSafeInteger(number) || number < 1 || number > pageCount) ||
      new Set(numbers).size !== numbers.length)
    throw new Error(`Choose 1–${EXTRACT_MAX_SELECTED_PAGES} distinct physical pages within this PDF.`)
  return numbers.map(number => number - 1)
}

/** Examples: `3, 1-2` extracts physical pages 3, 1, 2 in that order. */
export function parseExtractRange(text: string, pageCount: number): number[] {
  const numbers: number[] = []
  if (!text.trim()) throw new Error('Enter physical page numbers, for example 3, 1-2.')
  for (const part of text.split(',')) {
    const match = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(part)
    if (!match) throw new Error('Use comma-separated physical pages or ranges, for example 3, 1-2.')
    const start = Number(match[1]), end = match[2] ? Number(match[2]) : start
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || end < start)
      throw new Error('Use ascending ranges such as 1-3; reorder groups with commas.')
    if (end - start >= EXTRACT_MAX_SELECTED_PAGES || numbers.length + end - start + 1 > EXTRACT_MAX_SELECTED_PAGES)
      throw new Error(`Choose at most ${EXTRACT_MAX_SELECTED_PAGES} pages.`)
    for (let page = start; page <= end; ++page) numbers.push(page)
  }
  return physicalPageNumbersToIndices(numbers, pageCount)
}
