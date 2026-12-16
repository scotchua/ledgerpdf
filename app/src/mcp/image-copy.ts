/** Bounded public image-copy results. Engine previews may contain PNG bytes. */
import { z } from 'zod'
import { editCopyIdSchema, sha256Schema } from './edit-copy'

const rect = z.tuple([z.number(), z.number(), z.number(), z.number()])
  .refine(([left, top, right, bottom]) =>
    left >= 0 && top >= 0 && right <= 1 && bottom <= 1 && left < right && top < bottom)
const dimension = z.number().int().min(1).max(100_000)
const target = z.object({
  id: editCopyIdSchema,
  rect,
  width: dimension,
  height: dimension
})

// Crop size in PDF points for ordinary upright default-unit pages. Older engines
// and unsupported geometry omit both; a lone or malformed value is refused.
const pagePoints = z.number().positive().refine(Number.isFinite)

export const imageTargetsSchema = z.object({
  sha256: sha256Schema,
  parentSha256: sha256Schema.optional(),
  pageCount: z.number().int().min(1),
  pageIndex: z.number().int().min(0),
  targetCount: z.number().int().min(0),
  capped: z.boolean(),
  nextOffset: z.number().int().min(0).nullable().optional(),
  pageWidthPt: pagePoints.optional(),
  pageHeightPt: pagePoints.optional(),
  targets: z.array(target).max(500)
}).refine((value) => (value.pageWidthPt === undefined) === (value.pageHeightPt === undefined), {
  message: 'pageWidthPt and pageHeightPt must be returned together'
})

const imagePreviewFields = {
  sha256: sha256Schema,
  pageIndex: z.number().int().min(0),
  targetId: editCopyIdSchema,
  rect,
  before: z.string().max(500),
  after: z.string().max(500),
  previewId: editCopyIdSchema,
  affectedLinks: z.number().int().min(0),
  replacementSha256: sha256Schema
}
export const imagePreviewSchema = z.object(imagePreviewFields)
export const imageApplySchema = z.object({
  ...imagePreviewFields,
  output: z.string(),
  outputSha256: sha256Schema
})

export function publicImageTargets(value: unknown): unknown {
  const result = imageTargetsSchema.parse(value)
  return { ...result, pageNumber: result.pageIndex + 1 }
}

export function publicImagePreview(value: unknown): unknown {
  const result = imagePreviewSchema.parse(value)
  return { ...result, pageNumber: result.pageIndex + 1 }
}

export function publicImageApply(value: unknown): unknown {
  const result = imageApplySchema.parse(value)
  return { ...result, pageNumber: result.pageIndex + 1 }
}
