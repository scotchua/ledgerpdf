/** Native, bounded wire contract for an image-only redacted PDF copy. */
import { z } from 'zod'

const sha = z.string().regex(/^[a-f0-9]{64}$/)
export const redactionPageLimit = 30
export const redactionOutputByteLimit = 256 * 1024 * 1024
const maxPagePixels = 8_000_000
const pageCount = z.number().int().min(1).max(redactionPageLimit)
const pageIndex = z.number().int().min(0).max(redactionPageLimit - 1)
const label = z.string().max(1024)
const pixels = z.number().int().min(1).max(40_000)
const png = z.string().min(12).max(8 * 1024 * 1024)
  .refine(value => value.startsWith('iVBORw0KGgo') && /^[A-Za-z0-9+/]+={0,2}$/.test(value))

export const redactionCopyRectSchema = z.tuple([
  z.number().finite().min(0).max(1), z.number().finite().min(0).max(1),
  z.number().finite().min(0).max(1), z.number().finite().min(0).max(1)
]).refine(([left, top, right, bottom]) => left < right && top < bottom)

const maskPixels = z.tuple([
  z.number().int().min(0).max(40_000), z.number().int().min(0).max(40_000),
  pixels, pixels
])

export const redactionCopyInfoSchema = z.object({
  source_sha256: sha,
  page_count: pageCount,
  labels: z.array(label).min(1).max(redactionPageLimit),
  raster_dpi: z.literal(144),
  page_index: pageIndex.optional(),
  label: label.optional(),
  width_pixels: pixels.optional(),
  height_pixels: pixels.optional(),
  before_png: png.optional()
}).refine(value => value.labels.length === value.page_count &&
  (value.page_index === undefined
    ? value.label === undefined && value.width_pixels === undefined &&
      value.height_pixels === undefined && value.before_png === undefined
    : value.page_index < value.page_count && value.label === value.labels[value.page_index] &&
      value.width_pixels !== undefined && value.height_pixels !== undefined &&
      value.width_pixels * value.height_pixels <= maxPagePixels))

const previewFields = {
  source_sha256: sha,
  page_count: pageCount,
  page_index: pageIndex,
  label,
  rect: redactionCopyRectSchema,
  mask_pixels: maskPixels,
  width_pixels: pixels,
  height_pixels: pixels,
  raster_dpi: z.literal(144),
  preview_id: sha
}

function validMask(value: z.infer<z.ZodObject<typeof previewFields>>): boolean {
  const [left, top, right, bottom] = value.rect
  const [ml, mt, mr, mb] = value.mask_pixels
  const { width_pixels: width, height_pixels: height } = value
  return value.page_index < value.page_count && width * height <= maxPagePixels &&
    ml < mr && mt < mb && mr <= width && mb <= height &&
    ml === Math.floor(left * width) && mt === Math.floor(top * height) &&
    mr === Math.ceil(right * width) && mb === Math.ceil(bottom * height)
}

export const redactionCopyPreviewSchema = z.object({
  ...previewFields,
  before_png: png.optional(),
  after_png: png.optional()
}).refine(value => validMask(value))

export const redactionCopyApplySchema = z.object({
  ...previewFields,
  output_path: z.string().min(1).max(4096),
  output_sha256: sha
}).refine(value => validMask(value))

export type RedactionCopyInfo = z.infer<typeof redactionCopyInfoSchema>
export type RedactionCopyPreview = z.infer<typeof redactionCopyPreviewSchema>
export type RedactionCopyApply = z.infer<typeof redactionCopyApplySchema>

export const redactionBatchLimit = 64
const areaSchema = z.object({ page_index: pageIndex, rect: redactionCopyRectSchema })
export const redactionBatchAreasSchema = z.array(areaSchema.strict()).min(1).max(redactionBatchLimit)
const maskedArea = areaSchema.extend({ mask_pixels: maskPixels.refine(
  ([l, t, r, b]) => l < r && t < b) })
const batchFields = {
  source_sha256: sha, page_count: pageCount, raster_dpi: z.literal(144), batch_id: sha,
  areas: z.array(maskedArea).min(1).max(redactionBatchLimit)
}

export const redactionBatchPreviewSchema = z.object({
  ...batchFields, page_index: pageIndex, label, width_pixels: pixels, height_pixels: pixels,
  page_preview_id: sha, before_png: png.optional(), after_png: png.optional()
}).refine(value => value.page_index < value.page_count &&
  value.areas.every(area => area.page_index < value.page_count) &&
  value.areas.some(area => area.page_index === value.page_index) &&
  value.areas.filter(area => area.page_index === value.page_index).every(area =>
    validMask({ ...value, ...area, preview_id: value.page_preview_id })))

export const redactionBatchApplySchema = z.object({
  ...batchFields, output_path: z.string().min(1).max(4096), output_sha256: sha,
  verified_page_count: pageCount,
  verified_pages: z.array(z.object({ page_index: pageIndex, page_preview_id: sha })).min(1).max(redactionPageLimit)
}).refine(value => {
  const affected = new Set(value.areas.map(area => area.page_index))
  return value.verified_page_count === value.page_count && value.verified_pages.length === affected.size &&
    value.verified_pages.every((item, i, all) => item.page_index < value.page_count &&
      affected.has(item.page_index) && (i === 0 || all[i - 1].page_index < item.page_index))
})

export type RedactionBatchArea = z.infer<typeof areaSchema>
export type RedactionBatchPreview = z.infer<typeof redactionBatchPreviewSchema>
export type RedactionBatchApply = z.infer<typeof redactionBatchApplySchema>
export function sameRedactionAreas(a: RedactionBatchArea[], b: RedactionBatchArea[]): boolean {
  return a.length === b.length && a.every((area, i) => area.page_index === b[i].page_index &&
    area.rect.every((edge, n) => edge === b[i].rect[n]))
}
