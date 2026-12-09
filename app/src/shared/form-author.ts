import { z } from 'zod'
import { EXTRACT_MAX_SOURCE_PAGES } from './extract-pages'

/**
 * Authoring a fillable PDF: shared contracts between main, preload and renderer.
 *
 * Rectangles are normalized, top-left, over the DISPLAYED crop of a page:
 * [left, top, width, height], each in 0..1, exactly what `crop_page_info` rasters.
 * Page numbers are one-based physical pages. The renderer never supplies a path.
 */
export const FORM_AUTHOR_MAX_FIELDS = 100
export const FORM_AUTHOR_MAX_NAME = 64
/** Base64 characters, not bytes. Same ceiling the crop-page raster already uses. */
export const FORM_AUTHOR_MAX_RASTER_CHARS = 8 * 1024 * 1024
export const FORM_AUTHOR_MAX_RASTER_PIXELS = 4096

export type FormAuthorKind = 'text' | 'checkbox'
export type FormAuthorRect = [number, number, number, number]

const shaSchema = z.string().regex(/^[0-9a-f]{64}$/)
const pageNumberSchema = z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES)
const pageCountSchema = z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES)
const previewIdSchema = z.string().min(1).max(256)
// No dots: a dot would create a hierarchical AcroForm name the person did not type.
const nameSchema = z.string().min(1).max(FORM_AUTHOR_MAX_NAME).regex(/^[A-Za-z][A-Za-z0-9_-]*$/)
const rectSchema = z.tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()])
  .refine(([left, top, width, height]) => left >= 0 && top >= 0 && width > 0 && height > 0 &&
    left + width <= 1.00001 && top + height <= 1.00001)
const fieldShape = { kind: z.enum(['text', 'checkbox']), name: nameSchema, page_number: pageNumberSchema, rect: rectSchema }
const distinctNames = (fields: { name: string }[]): boolean =>
  new Set(fields.map(field => field.name.toLowerCase())).size === fields.length
const rasterBase64 = z.string().min(32).max(FORM_AUTHOR_MAX_RASTER_CHARS)
  .refine(value => /^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(value))

/** Pixel size from the PNG header only. Null unless the bytes start as a PNG. */
export function pngPixelSize(base64: string): [number, number] | null {
  if (typeof base64 !== 'string' || base64.length < 32) return null
  let bytes: string
  try { bytes = atob(base64.slice(0, 32)) } catch { return null }
  const signature = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]
  if (!signature.every((value, index) => bytes.charCodeAt(index) === value) || bytes.slice(12, 16) !== 'IHDR')
    return null
  const word = (at: number): number => bytes.charCodeAt(at) * 2 ** 24 + (bytes.charCodeAt(at + 1) << 16) +
    (bytes.charCodeAt(at + 2) << 8) + bytes.charCodeAt(at + 3)
  return [word(16), word(20)]
}

/**
 * A raster must be a bounded PNG whose proportions match the displayed page.
 * Rounding each axis up by less than one pixel bounds the cross product by w + h.
 */
export function rasterMatchesDisplay(base64: string, display: readonly [number, number]): [number, number] | null {
  const size = pngPixelSize(base64)
  if (!size) return null
  const [width, height] = size
  if (width < 1 || height < 1 || width > FORM_AUTHOR_MAX_RASTER_PIXELS || height > FORM_AUTHOR_MAX_RASTER_PIXELS) return null
  return Math.abs(width * display[1] - height * display[0]) <= display[0] + display[1] ? size : null
}

// ---- renderer to main -------------------------------------------------------

export const formAuthorFieldSchema = z.strictObject(fieldShape)
export const formAuthorPlanSchema = z.strictObject({
  source_sha256: shaSchema,
  fields: z.array(formAuthorFieldSchema).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  preview_page_number: pageNumberSchema
})

export type FormAuthorField = z.infer<typeof formAuthorFieldSchema>
export type FormAuthorPlan = z.infer<typeof formAuthorPlanSchema>

// ---- engine to main (never forwarded as-is) ---------------------------------
// ASSUMPTION, reconcile with the engine owner: raster key `page_png`, optional
// `source_sha256` / `preview_page_number` echoes, and `output` or `output_path`.

export const formAuthorNativePreviewSchema = z.object({
  preview_id: previewIdSchema,
  page_count: pageCountSchema,
  source_sha256: shaSchema.optional(),
  preview_page_number: pageNumberSchema.optional(),
  fields: z.array(z.object(fieldShape)).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  page_png: rasterBase64
})

export const formAuthorNativeApplySchema = z.object({
  preview_id: previewIdSchema,
  page_count: pageCountSchema,
  source_sha256: shaSchema.optional(),
  fields: z.array(z.object(fieldShape)).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  output: z.string().min(1).optional(),
  output_path: z.string().min(1).optional(),
  output_sha256: shaSchema
}).refine(result => (result.output ?? result.output_path) !== undefined)

export type FormAuthorNativePreview = z.infer<typeof formAuthorNativePreviewSchema>
export type FormAuthorNativeApply = z.infer<typeof formAuthorNativeApplySchema>

// ---- main to renderer: the only shapes that cross the bridge ----------------

export interface FormAuthorRaster {
  /** Base64 PNG of the displayed page, bounded in size and pixels by main. */
  png: string
  width: number
  height: number
}

export interface FormAuthorSelection {
  /** Opaque handle tied to the window that chose the file. */
  sourceId: string
  /** Basename only. */
  name: string
  page_count: number
  source_sha256: string
}

export interface FormAuthorInspection {
  source_sha256: string
  page_count: number
  page_number: number
  label: string
  /** Displayed (cropped, rotated) page size in PDF points. */
  display_size: [number, number]
  rotation: 0 | 90 | 180 | 270
  raster: FormAuthorRaster
}

export interface FormAuthorPreview {
  preview_id: string
  source_sha256: string
  page_count: number
  preview_page_number: number
  fields: FormAuthorField[]
  raster: FormAuthorRaster
}

export interface FormAuthorSaved {
  /** Basename of the new PDF. The full path stays in main. */
  outputName: string
  outputSha256: string
  field_count: number
  cleanupIncomplete?: true
}
