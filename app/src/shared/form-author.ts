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
export const FORM_AUTHOR_MAX_NAME = 120
/** Base64 characters, not bytes. Same ceiling the crop-page raster already uses (inspection). */
export const FORM_AUTHOR_MAX_RASTER_CHARS = 8 * 1024 * 1024
export const FORM_AUTHOR_MAX_RASTER_PIXELS = 4096
/** The engine's MAX_IMAGE_BYTES for the placement preview PNG (decoded bytes). */
export const FORM_AUTHOR_MAX_PREVIEW_PNG_BYTES = 1_500_000
const PREVIEW_MAX_CHARS = Math.ceil(FORM_AUTHOR_MAX_PREVIEW_PNG_BYTES / 3) * 4

export type FormAuthorKind = 'text' | 'checkbox' | 'dropdown' | 'choice' | 'radio' | 'date' | 'signature'
export type FormAuthorRect = [number, number, number, number]
export type FormAuthorTabOrderMode = 'explicit' | 'row' | 'column' | 'structure'
export type FormDateFormat = 'YYYY-MM-DD' | 'MM/DD/YYYY' | 'DD/MM/YYYY' | 'MMM DD, YYYY'

export interface FormFormatSpec {
  kind: 'none' | 'number' | 'currency' | 'percent' | 'date'
  decimals?: number
  rounding?: 'half_up' | 'half_even' | 'half_down' | 'floor' | 'ceiling' | 'truncate'
  thousands_sep?: boolean
  negative_style?: 'minus' | 'parens' | 'trailing_minus'
  currency_symbol?: string
  date_format?: FormDateFormat
}

export interface FormCalculationSpec {
  op: 'sum' | 'difference' | 'product' | 'ratio' | 'percent' | 'round' | 'if_blank' | 'formula'
  blank_mode?: 'skip' | 'zero' | 'propagate_blank'
  rounding?: 'half_up' | 'half_even' | 'half_down' | 'floor' | 'ceiling' | 'truncate'
  decimals?: number
  fields?: string[]
  minuend?: string
  subtrahends?: string[]
  constant?: string | number
  numerator?: string
  denominator?: string
  zero_denominator?: 'error' | 'blank'
  scale?: '1' | '100' | 1 | 100
  field?: string
  then_field?: string
  then_value?: string | number
  else_field?: string
  else_value?: string | number
  expression?: string
  dependencies?: string[]
}

export interface FormAuthorOptionSpec {
  value: string
  label: string
  rect?: FormAuthorRect
  page_number?: number
  tab_index?: number
}

export interface FormAuthorWidgetSpec {
  page_number: number
  rect: FormAuthorRect
  tab_index?: number
}

export const shaSchema = z.string().regex(/^[0-9a-f]{64}$/)
const pageNumberSchema = z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES)
const pageCountSchema = z.number().int().min(1).max(EXTRACT_MAX_SOURCE_PAGES)
export const fieldNameSchema = z.string().min(1).max(FORM_AUTHOR_MAX_NAME)
  .regex(/^[\x21-\x2d\x2f-\x7e](?:[\x20-\x2d\x2f-\x7e]*[\x21-\x2d\x2f-\x7e])?$/)
const nameSchema = fieldNameSchema
export const safeAsciiTextSchema = z.string().max(256).regex(/^[\x20-\x7e]*$/)
const safeTextSchema = safeAsciiTextSchema
const safeOptionTextSchema = z.string().min(1).max(120).regex(/^[\x20-\x7e]+$/).refine(s => s.trim().length > 0)
const rectSchema = z.tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()])
  .refine(([left, top, width, height]) => left >= 0 && top >= 0 && width > 0 && height > 0 &&
    left + width <= 1 + 1e-9 && top + height <= 1 + 1e-9)

export const formDateFormatSchema = z.enum(['YYYY-MM-DD', 'MM/DD/YYYY', 'DD/MM/YYYY', 'MMM DD, YYYY'])
export const formRoundingSchema = z.enum(['half_up', 'half_even', 'half_down', 'floor', 'ceiling', 'truncate'])
export const formTabOrderModeSchema = z.enum(['explicit', 'row', 'column', 'structure'])

export const formFormatSpecSchema = z.strictObject({
  kind: z.enum(['none', 'number', 'currency', 'percent', 'date']),
  decimals: z.number().int().min(0).max(6).optional(),
  rounding: formRoundingSchema.optional(),
  thousands_sep: z.boolean().optional(),
  negative_style: z.enum(['minus', 'parens', 'trailing_minus']).optional(),
  currency_symbol: z.string().max(8).regex(/^[^0-9+\-.,()%]*$/).regex(/^[\x20-\x7e]*$/).optional(),
  date_format: formDateFormatSchema.optional()
})

export const formCalculationSpecSchema = z.object({
  op: z.enum(['sum', 'difference', 'product', 'ratio', 'percent', 'round', 'if_blank', 'formula']),
  blank_mode: z.enum(['skip', 'zero', 'propagate_blank']).optional(),
  rounding: formRoundingSchema.optional(),
  decimals: z.number().int().min(0).max(6).optional(),
  fields: z.array(nameSchema).max(64).optional(),
  minuend: nameSchema.optional(),
  subtrahends: z.array(nameSchema).max(64).optional(),
  constant: z.union([z.string().max(32), z.number().finite()]).optional(),
  numerator: nameSchema.optional(),
  denominator: nameSchema.optional(),
  zero_denominator: z.enum(['error', 'blank']).optional(),
  scale: z.union([z.enum(['1', '100']), z.literal(1), z.literal(100)]).optional(),
  field: nameSchema.optional(),
  then_field: nameSchema.optional(),
  then_value: z.union([z.string().max(64), z.number().finite()]).optional(),
  else_field: nameSchema.optional(),
  else_value: z.union([z.string().max(64), z.number().finite()]).optional(),
  expression: z.string().max(512).optional(),
  dependencies: z.array(nameSchema).max(64).optional()
})

export const formAuthorOptionSchema = z.strictObject({
  value: safeOptionTextSchema,
  label: safeOptionTextSchema,
  rect: rectSchema.optional(),
  page_number: pageNumberSchema.optional(),
  tab_index: z.number().int().min(0).max(10_000).optional()
})

export const formAuthorWidgetSchema = z.strictObject({
  page_number: pageNumberSchema,
  rect: rectSchema,
  tab_index: z.number().int().min(0).max(10_000).optional()
})

const fieldShape = {
  kind: z.enum(['text', 'checkbox', 'dropdown', 'choice', 'radio', 'date', 'signature']),
  name: nameSchema,
  page_number: pageNumberSchema,
  rect: rectSchema,
  description: safeTextSchema.optional(),
  required: z.boolean().optional(),
  read_only: z.boolean().optional(),
  default_value: z.union([safeTextSchema, z.boolean()]).optional(),
  options: z.array(formAuthorOptionSchema).min(1).max(100).optional(),
  date_format: formDateFormatSchema.optional(),
  format: formFormatSpecSchema.optional(),
  calculation: formCalculationSpecSchema.optional(),
  allow_override: z.boolean().optional(),
  tab_index: z.number().int().min(0).max(10_000).optional(),
  widgets: z.array(formAuthorWidgetSchema).min(1).max(20).optional()
}

const distinctNames = (fields: { name: string }[]): boolean =>
  new Set(fields.map(field => field.name)).size === fields.length
const PNG_PATTERN = /^iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/
const rasterBase64 = z.string().min(32).max(FORM_AUTHOR_MAX_RASTER_CHARS).refine(value => PNG_PATTERN.test(value))
const previewRaster = z.string().min(32).max(PREVIEW_MAX_CHARS).refine(value => PNG_PATTERN.test(value) &&
  value.length % 4 === 0 &&
  value.length / 4 * 3 - (value.endsWith('==') ? 2 : value.endsWith('=') ? 1 : 0) <= FORM_AUTHOR_MAX_PREVIEW_PNG_BYTES)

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

/** A raster must be a bounded PNG whose proportions match the displayed page. */
export function rasterMatchesDisplay(base64: string, display: readonly [number, number]): [number, number] | null {
  const size = pngPixelSize(base64)
  if (!size) return null
  const [width, height] = size
  if (width < 1 || height < 1 || width > FORM_AUTHOR_MAX_RASTER_PIXELS || height > FORM_AUTHOR_MAX_RASTER_PIXELS) return null
  return Math.abs(width * display[1] - height * display[0]) <= display[0] + display[1] ? size : null
}

// ---- renderer to main -------------------------------------------------------

export const formAuthorFieldSchema = z.strictObject(fieldShape).superRefine((field, ctx) => {
  if (field.kind === 'radio') {
    if (!field.options || field.options.length < 2 || field.options.some(o => !o.rect)) {
      ctx.addIssue({ code: 'custom', path: ['options'], message: 'radio requires at least 2 options with rects' })
    }
    if (field.widgets !== undefined) {
      ctx.addIssue({ code: 'custom', path: ['widgets'], message: 'radio options carry their own widget rects' })
    }
  } else if (field.kind === 'dropdown' || field.kind === 'choice') {
    if (!field.options || field.options.length < 1) {
      ctx.addIssue({ code: 'custom', path: ['options'], message: 'dropdown requires at least 1 option' })
    }
  } else if (field.options !== undefined) {
    ctx.addIssue({ code: 'custom', path: ['options'], message: 'options are allowed only on radio/dropdown fields' })
  }

  if (field.options) {
    const vals = new Set<string>(), lbls = new Set<string>()
    for (const o of field.options) {
      if (vals.has(o.value.trim()) || lbls.has(o.label.trim())) {
        ctx.addIssue({ code: 'custom', path: ['options'], message: 'option values and labels must be distinct' })
        break
      }
      vals.add(o.value.trim()); lbls.add(o.label.trim())
    }
  }

  if (field.calculation !== undefined && field.kind !== 'text') {
    ctx.addIssue({ code: 'custom', path: ['calculation'], message: 'only text fields may carry calculations' })
  }
  if (field.allow_override !== undefined && field.calculation === undefined) {
    ctx.addIssue({ code: 'custom', path: ['allow_override'], message: 'allow_override requires a calculation' })
  }
  if (field.date_format !== undefined && field.kind !== 'date') {
    ctx.addIssue({ code: 'custom', path: ['date_format'], message: 'date_format applies only to date fields' })
  }
  if (field.format !== undefined && field.format.kind !== 'none' &&
      field.kind !== 'text' && !(field.kind === 'date' && field.format.kind === 'date')) {
    ctx.addIssue({ code: 'custom', path: ['format'], message: 'number formatting applies only to text/date fields' })
  }

  if (field.default_value !== undefined) {
    if (field.kind === 'signature') {
      ctx.addIssue({ code: 'custom', path: ['default_value'], message: 'signature fields cannot carry default_value' })
    } else if (field.kind === 'checkbox') {
      if (typeof field.default_value !== 'boolean') {
        ctx.addIssue({ code: 'custom', path: ['default_value'], message: 'checkbox default_value must be boolean' })
      }
    } else if (typeof field.default_value !== 'string') {
      ctx.addIssue({ code: 'custom', path: ['default_value'], message: 'default_value must be text for non-checkbox fields' })
    } else if ((field.kind === 'dropdown' || field.kind === 'choice' || field.kind === 'radio') &&
      field.default_value !== '' && !(field.options?.some(o => o.value === field.default_value))) {
      ctx.addIssue({ code: 'custom', path: ['default_value'], message: 'default_value must match one option export value' })
    }
  }
})
export const formAuthorPlanSchema = z.strictObject({
  source_sha256: shaSchema,
  fields: z.array(formAuthorFieldSchema).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  preview_page_number: pageNumberSchema,
  tab_order_mode: formTabOrderModeSchema.optional()
})

export const formOverridesRecordSchema = z.record(fieldNameSchema, safeTextSchema)
  .refine(r => Object.keys(r).length <= 100, 'at most 100 overrides')
export const formResetOverridesArraySchema = z.array(fieldNameSchema).max(100)

export const formAuthorDraftFillSchema = z.strictObject({
  source_sha256: shaSchema,
  fields: z.array(formAuthorFieldSchema).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  preview_page_number: pageNumberSchema,
  tab_order_mode: formTabOrderModeSchema.optional(),
  draft_values: z.record(fieldNameSchema, z.union([safeTextSchema, z.boolean()]))
    .refine(r => Object.keys(r).length <= FORM_AUTHOR_MAX_FIELDS, 'at most 100 draft values'),
  overrides: formOverridesRecordSchema.optional(),
  reset_overrides: formResetOverridesArraySchema.optional()
}).refine(d => !d.overrides || !d.reset_overrides ||
  !d.reset_overrides.some(name => Object.prototype.hasOwnProperty.call(d.overrides, name)),
'overrides and reset_overrides cannot target the same field')

export type FormAuthorField = z.infer<typeof formAuthorFieldSchema>
export type FormAuthorPlan = z.infer<typeof formAuthorPlanSchema>
export type FormAuthorDraftFillRequest = z.infer<typeof formAuthorDraftFillSchema>

// ---- engine to main (never forwarded as-is) ---------------------------------

export interface FormAcrobatCalcStatus {
  name: string
  acrobat_recalculates: boolean
  action: string | null
  label: 'Acrobat & LedgerPDF' | 'LedgerPDF only'
  reason: string
}

export const formAcrobatCalcStatusSchema = z.object({
  name: nameSchema,
  acrobat_recalculates: z.boolean(),
  action: z.string().max(2048).nullable(),
  label: z.enum(['Acrobat & LedgerPDF', 'LedgerPDF only']),
  reason: z.string().max(512)
})

export const formAuthorNativePreviewSchema = z.object({
  preview_id: shaSchema,
  page_count: pageCountSchema,
  source_sha256: shaSchema,
  preview_page_number: pageNumberSchema,
  tab_order_mode: formTabOrderModeSchema.optional(),
  fields: z.array(z.object(fieldShape)).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  acrobat_calculations: z.array(formAcrobatCalcStatusSchema).max(FORM_AUTHOR_MAX_FIELDS).optional(),
  page_png: previewRaster
})

export const formAuthorNativeApplySchema = z.object({
  preview_id: shaSchema,
  page_count: pageCountSchema,
  source_sha256: shaSchema,
  preview_page_number: pageNumberSchema,
  tab_order_mode: formTabOrderModeSchema.optional(),
  fields: z.array(z.object(fieldShape)).min(1).max(FORM_AUTHOR_MAX_FIELDS).refine(distinctNames),
  acrobat_calculations: z.array(formAcrobatCalcStatusSchema).max(FORM_AUTHOR_MAX_FIELDS).optional(),
  output_path: z.string().min(1),
  output_sha256: shaSchema
})

export const formAuthorNativeDraftFillSchema = z.object({
  source_sha256: shaSchema,
  page_count: pageCountSchema,
  preview_page_number: pageNumberSchema,
  page_png: previewRaster,
  evaluated: z.array(z.object({
    name: nameSchema,
    kind: z.string().min(1).max(32),
    value: z.union([safeTextSchema, z.boolean()]),
    calculated_value: safeTextSchema.optional(),
    overridden: z.boolean().optional(),
    dependencies: z.array(nameSchema).max(64).optional()
  })).max(FORM_AUTHOR_MAX_FIELDS),
  calculation_order: z.array(nameSchema).max(FORM_AUTHOR_MAX_FIELDS),
  acrobat_calculations: z.array(formAcrobatCalcStatusSchema).max(FORM_AUTHOR_MAX_FIELDS).optional()
})

export type FormAuthorNativePreview = z.infer<typeof formAuthorNativePreviewSchema>
export type FormAuthorNativeApply = z.infer<typeof formAuthorNativeApplySchema>

// ---- main to renderer: the only shapes that cross the bridge ----------------

export interface FormAuthorRaster {
  png: string
  width: number
  height: number
}

export interface FormAuthorSelection {
  sourceId: string
  name: string
  page_count: number
  source_sha256: string
}

export interface FormAuthorInspection {
  source_sha256: string
  page_count: number
  page_number: number
  label: string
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
  acrobat_calculations?: FormAcrobatCalcStatus[]
  raster: FormAuthorRaster
}

export interface FormAuthorDraftFillResult {
  source_sha256: string
  page_count: number
  preview_page_number: number
  raster: FormAuthorRaster
  evaluated: {
    name: string
    kind: string
    value: string | boolean
    calculated_value?: string
    overridden?: boolean
    dependencies?: string[]
  }[]
  calculation_order: string[]
  acrobat_calculations?: FormAcrobatCalcStatus[]
}

export interface FormAuthorSaved {
  outputName: string
  outputSha256: string
  field_count: number
  cleanupIncomplete?: true
}
