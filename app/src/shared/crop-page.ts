import { z } from 'zod'
import { EXTRACT_MAX_SOURCE_PAGES } from './extract-pages'

const sha = z.string().regex(/^[0-9a-f]{64}$/)
const point = z.number().finite().min(-1_000_000_000).max(1_000_000_000)
const nonnegativePoint = z.number().finite().min(0).max(20_000)
  .refine(value => /^\d+(?:\.\d{1,3})?$/.test(String(value)))
const box = z.tuple([point, point, point, point])
  .refine(([left, bottom, right, top]) => right > left && top > bottom)
const size = z.tuple([z.number().finite().min(1).max(20_000),
  z.number().finite().min(1).max(20_000)])
const png = z.string().min(12).max(8 * 1024 * 1024)
  .refine(value => value.startsWith('iVBORw0KGgo') && /^[A-Za-z0-9+/]+={0,2}$/.test(value))

export const cropMarginsSchema = z.object({
  left: nonnegativePoint, top: nonnegativePoint,
  right: nonnegativePoint, bottom: nonnegativePoint
}).refine(margins => Object.values(margins).some(value => value > 0))

const identity = {
  source_sha256: sha,
  page_count: z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES),
  page_index: z.number().int().min(0).max(EXTRACT_MAX_SOURCE_PAGES - 1)
}
const infoShape = {
  ...identity,
  label: z.string().max(1024),
  media_box: box,
  crop_box: box,
  display_size: size,
  rotation: z.union([z.literal(0), z.literal(90), z.literal(180), z.literal(270)]),
  before_png: png.optional()
}

type Geometry = {
  crop_box: [number, number, number, number]
  display_size: [number, number]
  rotation: 0 | 90 | 180 | 270
}

function userUnit({ crop_box: [x0, y0, x1, y1], display_size, rotation }: Geometry) {
  const swapped = rotation === 90 || rotation === 270
  const width = swapped ? y1 - y0 : x1 - x0
  const height = swapped ? x1 - x0 : y1 - y0
  const scale = display_size[0] / width
  return Math.abs(height * scale - display_size[1]) < 0.001 ? scale : null
}

function matchesCropEdges(result: Geometry & {
  new_crop_box: [number, number, number, number]
  margins: z.infer<typeof cropMarginsSchema>
}) {
  const unit = userUnit(result)
  if (unit === null) return false
  const [x0, y0, x1, y1] = result.crop_box
  const [a, b, c, d] = result.new_crop_box
  const actual = [a - x0, b - y0, x1 - c, y1 - d]
  const { left, right, top, bottom } = result.margins
  const expected = {
    0: [left, bottom, right, top], 90: [top, left, bottom, right],
    180: [right, top, left, bottom], 270: [bottom, right, top, left]
  }[result.rotation]
  return actual.every((delta, i) => Math.abs(delta * unit - expected[i]) < 0.001)
}

export const cropPageInfoSchema = z.object(infoShape)
  .refine(info => info.page_index < info.page_count && userUnit(info) !== null &&
    info.crop_box[0] >= info.media_box[0] && info.crop_box[1] >= info.media_box[1] &&
    info.crop_box[2] <= info.media_box[2] && info.crop_box[3] <= info.media_box[3])

export const cropPagePlanSchema = z.object({
  source_sha256: sha,
  page_index: identity.page_index,
  margins: cropMarginsSchema
})

export const cropPagePreviewSchema = z.object({
  ...infoShape,
  margins: cropMarginsSchema,
  new_crop_box: box,
  new_display_size: size,
  preview_id: z.string().min(1).max(256),
  after_png: png.optional()
}).refine(result => result.page_index < result.page_count && matchesCropEdges(result) &&
  result.new_crop_box[0] >= result.crop_box[0] &&
  result.new_crop_box[1] >= result.crop_box[1] &&
  result.new_crop_box[2] <= result.crop_box[2] &&
  result.new_crop_box[3] <= result.crop_box[3] &&
  Math.abs(result.new_display_size[0] -
    (result.display_size[0] - result.margins.left - result.margins.right)) < 0.01 &&
  Math.abs(result.new_display_size[1] -
    (result.display_size[1] - result.margins.top - result.margins.bottom)) < 0.01)

export const cropPageApplySchema = cropPagePreviewSchema.safeExtend({
  output_path: z.string().min(1), output_sha256: sha
})

export type CropMargins = z.infer<typeof cropMarginsSchema>
export type CropPageInfo = z.infer<typeof cropPageInfoSchema>
export type CropPagePlan = z.infer<typeof cropPagePlanSchema>
export type CropPagePreview = z.infer<typeof cropPagePreviewSchema>
export type CropPageApply = z.infer<typeof cropPageApplySchema>
