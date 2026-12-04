/** Bounded native protocol for adding an estimated OCR text layer to one page. */
import { z } from 'zod'

const sha = z.string().regex(/^[a-f0-9]{64}$/)
const pageCount = z.number().int().min(1).max(500)
const pageIndex = z.number().int().min(0).max(499)
const label = z.string().max(1024)
const previewId = sha
const png = z.string().min(12).max(8 * 1024 * 1024)
  .refine((value) => value.startsWith('iVBORw0KGgo') && /^[A-Za-z0-9+/]+={0,2}$/.test(value))

export const searchableCopyBackendSchema = z.enum(['macos-vision', 'tesseract'])
export const searchableCopyWordSchema = z.object({
  text: z.string().min(1).max(160).refine((value) => !/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u.test(value)),
  confidence: z.number().finite().min(0).max(100),
  rect: z.tuple([z.number().finite().min(0).max(1), z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1), z.number().finite().min(0).max(1)])
    .refine(([left, top, right, bottom]) => left < right && top < bottom)
})

export const searchableCopyInfoSchema = z.object({
  source_sha256: sha,
  page_count: pageCount,
  labels: z.array(label).min(1).max(500)
}).refine((value) => value.labels.length === value.page_count)

const previewShape = {
  source_sha256: sha,
  page_count: pageCount,
  page_index: pageIndex,
  label,
  backend: searchableCopyBackendSchema,
  words: z.array(searchableCopyWordSchema).min(1).max(800),
  word_count: z.number().int().min(1).max(800),
  confidence_floor: z.number().finite().min(0).max(100),
  preview_id: previewId,
  before_png: png.optional(),
  after_png: png.optional()
}
export const searchableCopyPreviewSchema = z.object(previewShape)
  .refine((value) => value.page_index < value.page_count &&
    value.word_count === value.words.length &&
    value.words.every(word => word.confidence >= value.confidence_floor))

export const searchableCopyApplySchema = z.object({
  source_sha256: sha,
  page_count: pageCount,
  page_index: pageIndex,
  label,
  backend: searchableCopyBackendSchema,
  word_count: z.number().int().min(1).max(800),
  confidence_floor: z.number().finite().min(0).max(100),
  preview_id: previewId,
  output_path: z.string().min(1).max(4096),
  output_sha256: sha
}).refine((value) => value.page_index < value.page_count)

export type SearchableCopyBackend = z.infer<typeof searchableCopyBackendSchema>
export type SearchableCopyInfo = z.infer<typeof searchableCopyInfoSchema>
export type SearchableCopyPreview = z.infer<typeof searchableCopyPreviewSchema>
export type SearchableCopyApply = z.infer<typeof searchableCopyApplySchema>
