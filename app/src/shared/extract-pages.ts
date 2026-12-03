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

export const extractBookmarkSectionSchema = z.object({
  section_id: shaSchema,
  ordinal: z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES),
  title: z.string().min(1).max(1024),
  first_page: z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES),
  last_page: z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES)
})
export type ExtractBookmarkSection = z.infer<typeof extractBookmarkSectionSchema>

const sectionListSchema = z.object({
  bookmark_sections_status: z.enum(['available', 'none', 'ambiguous']).optional(),
  bookmark_sections: z.array(extractBookmarkSectionSchema).max(EXTRACT_MAX_SOURCE_PAGES).optional()
})
export const extractInfoSchema = z.object({
  ...sourceShape,
  labels: z.array(labelSchema).min(1).max(EXTRACT_MAX_SOURCE_PAGES),
  bookmark_sections_status: z.unknown().optional(),
  bookmark_sections: z.unknown().optional()
}).refine(info => info.labels.length === info.page_count).transform(raw => {
  const { bookmark_sections_status, bookmark_sections, ...info } = raw
  const parsed = sectionListSchema.safeParse({ bookmark_sections_status, bookmark_sections })
  if (parsed.success) {
    const status = parsed.data.bookmark_sections_status
    const sections = parsed.data.bookmark_sections ?? []
    if (!sections.length && status !== 'available')
      return { ...info, ...(status ? { bookmark_sections_status: status, bookmark_sections: sections } : {}) }
    if (status === 'available' && sections.length && new Set(sections.map(s => s.section_id)).size === sections.length &&
        sections.every((s, i) => s.ordinal === i + 1 && s.first_page <= s.last_page &&
          s.last_page === (sections[i + 1]?.first_page ?? info.page_count + 1) - 1))
      return { ...info, bookmark_sections_status: status, bookmark_sections: sections }
  }
  // Outline discovery is optional. Preserve verified physical pages and labels.
  return { ...info, bookmark_sections_status: 'ambiguous' as const, bookmark_sections: [] }
})

export const extractPlanSchema = z.object({
  source_sha256: shaSchema,
  page_indices: indicesSchema,
  section_id: shaSchema.optional()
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
export type ExtractSelection = ExtractInfo & { sourceId: string; name: string }
export interface ExtractSaved { output: string; outputSha256: string; cleanupIncomplete?: true }

export function bookmarkSectionIndices(info: ExtractInfo, sectionId: string): number[] {
  if (info.bookmark_sections_status !== 'available')
    throw new Error('This PDF has no verified bookmark sections. Select physical pages instead.')
  const matches = info.bookmark_sections?.filter(item => item.section_id === sectionId)
  if (matches?.length !== 1) throw new Error('Choose a section from the current PDF.')
  const { first_page: first, last_page: last } = matches[0]
  const length = last - first + 1
  if (!Number.isSafeInteger(length) || length < 1 || length > EXTRACT_MAX_SELECTED_PAGES ||
    !Number.isSafeInteger(first) || first < 1 || last > info.page_count)
    throw new Error(`Choose a bookmark section of up to ${EXTRACT_MAX_SELECTED_PAGES} physical pages.`)
  return Array.from({ length }, (_, i) => first - 1 + i)
}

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
