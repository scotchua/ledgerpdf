/** Public contract for authoring AcroForm fields (FORM-03 / FORM-04 / FORM-05).
 *
 * Inputs and results are camelCase. The engine's snake_case reply is parsed
 * strictly here and only whitelisted scalars cross the MCP boundary; the page
 * raster is returned as one PNG image part, never inside the text. */
import { z } from 'zod'
import { fieldNameSchema, formCalculationSpecSchema, formDateFormatSchema,
  formFormatSpecSchema, formTabOrderModeSchema, safeAsciiTextSchema } from '../shared/form-author'

export const FORM_AUTHOR_MAX_FIELDS = 100
export const FORM_AUTHOR_MAX_PNG_BYTES = 1_500_000

const shaSchema = z.string().regex(/^[a-f0-9]{64}$/i)
const pageSchema = z.number().int().min(1).max(1_000_000)
const nameSchema = fieldNameSchema
const safeTextSchema = safeAsciiTextSchema
const optionTextSchema = z.string().min(1).max(120).regex(/^[\x20-\x7e]+$/).refine(s => s.trim().length > 0)
const rectSchema = z.tuple([z.number().finite(), z.number().finite(),
  z.number().finite(), z.number().finite()])
  .refine(([x, y, w, h]) => x >= 0 && y >= 0 && w > 0 && h > 0 &&
    x + w <= 1.000000001 && y + h <= 1.000000001, 'rect must lie inside the page')

const optionInputSchema = z.strictObject({
  value: optionTextSchema,
  label: optionTextSchema,
  rect: rectSchema.optional(),
  pageNumber: pageSchema.optional(),
  tabIndex: z.number().int().min(0).max(10_000).optional()
})

const widgetInputSchema = z.strictObject({
  pageNumber: pageSchema,
  rect: rectSchema,
  tabIndex: z.number().int().min(0).max(10_000).optional()
})

const optionEngineSchema = z.strictObject({
  value: optionTextSchema,
  label: optionTextSchema,
  rect: rectSchema.optional(),
  page_number: pageSchema.optional(),
  tab_index: z.number().int().min(0).max(10_000).optional()
})

const widgetEngineSchema = z.strictObject({
  page_number: pageSchema,
  rect: rectSchema,
  tab_index: z.number().int().min(0).max(10_000).optional()
})

export const formAuthorFieldSchema = z.strictObject({
  kind: z.enum(['text', 'checkbox', 'dropdown', 'choice', 'radio', 'date', 'signature']),
  name: nameSchema,
  pageNumber: pageSchema,
  rect: rectSchema,
  description: safeTextSchema.optional(),
  required: z.boolean().optional(),
  readOnly: z.boolean().optional(),
  defaultValue: z.union([safeTextSchema, z.boolean()]).optional(),
  options: z.array(optionInputSchema).min(1).max(100).optional(),
  dateFormat: formDateFormatSchema.optional(),
  format: formFormatSpecSchema.optional(),
  calculation: formCalculationSpecSchema.optional(),
  allowOverride: z.boolean().optional(),
  tabIndex: z.number().int().min(0).max(10_000).optional(),
  widgets: z.array(widgetInputSchema).min(1).max(20).optional()
}).superRefine((field, ctx) => {
  if (field.kind === 'radio') {
    if (!field.options || field.options.length < 2 || field.options.some(o => !o.rect)) {
      ctx.addIssue({ code: 'custom', path: ['options'], message: 'radio requires at least 2 options with rects' })
    }
    if (field.widgets !== undefined) {
      ctx.addIssue({ code: 'custom', path: ['widgets'], message: 'radio options define their own widget rects' })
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
  if (field.allowOverride !== undefined && field.calculation === undefined) {
    ctx.addIssue({ code: 'custom', path: ['allowOverride'], message: 'allowOverride requires a calculation' })
  }
  if (field.dateFormat !== undefined && field.kind !== 'date') {
    ctx.addIssue({ code: 'custom', path: ['dateFormat'], message: 'dateFormat applies only to date fields' })
  }
  if (field.format !== undefined && field.format.kind !== 'none' &&
      field.kind !== 'text' && !(field.kind === 'date' && field.format.kind === 'date')) {
    ctx.addIssue({ code: 'custom', path: ['format'], message: 'format applies only to text/date fields' })
  }
  if (field.defaultValue !== undefined) {
    if (field.kind === 'signature') {
      ctx.addIssue({ code: 'custom', path: ['defaultValue'], message: 'signature fields cannot carry defaultValue' })
    } else if (field.kind === 'checkbox') {
      if (typeof field.defaultValue !== 'boolean') {
        ctx.addIssue({ code: 'custom', path: ['defaultValue'], message: 'checkbox defaultValue must be boolean' })
      }
    } else if (typeof field.defaultValue !== 'string') {
      ctx.addIssue({ code: 'custom', path: ['defaultValue'], message: 'defaultValue must be text' })
    } else if ((field.kind === 'dropdown' || field.kind === 'choice' || field.kind === 'radio') &&
      field.defaultValue !== '' && !(field.options?.some(o => o.value === field.defaultValue))) {
      ctx.addIssue({ code: 'custom', path: ['defaultValue'], message: 'defaultValue must match an option export value' })
    }
  }
})

export const formAuthorFieldsSchema = z.array(formAuthorFieldSchema)
  .min(1).max(FORM_AUTHOR_MAX_FIELDS).superRefine((fields, context) => {
    const seen = new Set<string>()
    for (const [index, field] of fields.entries()) {
      if (seen.has(field.name)) context.addIssue({ code: 'custom', path: [index, 'name'],
        message: 'duplicate field name' })
      seen.add(field.name)
    }
  })

export const formAuthorShaSchema = shaSchema
export const formAuthorPageSchema = pageSchema
export const formAuthorTabOrderModeSchema = formTabOrderModeSchema
export type FormAuthorFields = z.infer<typeof formAuthorFieldsSchema>

/** Convert camelCase MCP fields into snake_case engine fields, omitting unset optionals. */
export function formAuthorToEngineFields(fields: FormAuthorFields): object[] {
  return fields.map((f) => {
    const out: Record<string, unknown> = {
      kind: f.kind, name: f.name, page_number: f.pageNumber, rect: f.rect
    }
    if (f.description !== undefined) out.description = f.description
    if (f.required !== undefined) out.required = f.required
    if (f.readOnly !== undefined) out.read_only = f.readOnly
    if (f.defaultValue !== undefined) out.default_value = f.defaultValue
    if (f.options !== undefined) {
      out.options = f.options.map((o) => ({
        value: o.value, label: o.label,
        ...(o.rect !== undefined ? { rect: o.rect } : {}),
        ...(o.pageNumber !== undefined ? { page_number: o.pageNumber } : {}),
        ...(o.tabIndex !== undefined ? { tab_index: o.tabIndex } : {})
      }))
    }
    if (f.dateFormat !== undefined) out.date_format = f.dateFormat
    if (f.format !== undefined) out.format = f.format
    if (f.calculation !== undefined) out.calculation = f.calculation
    if (f.allowOverride !== undefined) out.allow_override = f.allowOverride
    if (f.tabIndex !== undefined) out.tab_index = f.tabIndex
    if (f.widgets !== undefined) {
      out.widgets = f.widgets.map((w) => ({
        page_number: w.pageNumber, rect: w.rect,
        ...(w.tabIndex !== undefined ? { tab_index: w.tabIndex } : {})
      }))
    }
    return out
  })
}

const engineFieldSchema = z.strictObject({
  kind: z.enum(['text', 'checkbox', 'dropdown', 'choice', 'radio', 'date', 'signature']),
  name: nameSchema,
  page_number: pageSchema,
  rect: rectSchema,
  description: safeTextSchema.optional(),
  required: z.boolean().optional(),
  read_only: z.boolean().optional(),
  default_value: z.union([safeTextSchema, z.boolean()]).optional(),
  options: z.array(optionEngineSchema).min(1).max(100).optional(),
  date_format: formDateFormatSchema.optional(),
  format: formFormatSpecSchema.optional(),
  calculation: formCalculationSpecSchema.optional(),
  allow_override: z.boolean().optional(),
  tab_index: z.number().int().min(0).max(10_000).optional(),
  widgets: z.array(widgetEngineSchema).min(1).max(20).optional()
})

const enginePreviewSchema = z.object({
  source_sha256: shaSchema,
  preview_id: z.string().regex(/^[a-f0-9]{64}$/),
  page_count: z.number().int().min(1),
  preview_page_number: pageSchema,
  fields: z.array(engineFieldSchema).min(1).max(FORM_AUTHOR_MAX_FIELDS),
  page_png: z.string().min(1).max(Math.ceil(FORM_AUTHOR_MAX_PNG_BYTES * 4 / 3) + 8)
})

const engineApplySchema = enginePreviewSchema.omit({ page_png: true }).extend({
  output_path: z.string().min(1),
  output_sha256: shaSchema
})

export type FormAuthorApply = z.infer<typeof engineApplySchema>

function subsetMatch(requested: Record<string, unknown>, echoed: Record<string, unknown>): boolean {
  return Object.keys(requested).filter(k => requested[k] !== undefined).every(k => {
    const a = requested[k], b = echoed[k]
    if (Array.isArray(a) && Array.isArray(b)) {
      return a.length === b.length && a.every((v, i) => JSON.stringify(v) === JSON.stringify(b[i]))
    }
    return JSON.stringify(a) === JSON.stringify(b)
  })
}

function formAuthorMatches(
  result: { page_count: number; preview_page_number: number; fields: z.infer<typeof engineFieldSchema>[] },
  fields: FormAuthorFields,
  previewPageNumber: number
): boolean {
  return result.preview_page_number === previewPageNumber &&
    previewPageNumber <= result.page_count &&
    result.fields.length === fields.length &&
    result.fields.every((field, index) => {
      const wanted = fields[index]
      if (field.kind !== wanted.kind || field.name !== wanted.name ||
          field.page_number !== wanted.pageNumber || field.page_number > result.page_count ||
          field.rect.some((value, side) => value !== wanted.rect[side])) return false
      if ((field.description ?? '') !== (wanted.description ?? '')) return false
      if (Boolean(field.required) !== Boolean(wanted.required) || Boolean(field.read_only) !== Boolean(wanted.readOnly)) return false
      if (field.default_value !== wanted.defaultValue) return false
      if ((field.allow_override ?? true) !== (wanted.allowOverride ?? true)) return false
      if (field.tab_index !== wanted.tabIndex) return false
      if (wanted.dateFormat !== undefined && field.date_format !== wanted.dateFormat) return false
      if (wanted.format !== undefined && wanted.format.kind !== 'none' && wanted.kind !== 'date') {
        if (!field.format || !subsetMatch(wanted.format as Record<string, unknown>, field.format as Record<string, unknown>)) return false
      }
      if (wanted.calculation !== undefined) {
        if (!field.calculation || !subsetMatch(wanted.calculation as Record<string, unknown>, field.calculation as Record<string, unknown>)) return false
      }
      if (wanted.options !== undefined && field.options?.length !== wanted.options.length) return false
      if (wanted.widgets !== undefined && field.widgets?.length !== wanted.widgets.length) return false
      return true
    })
}

const publicFields = (fields: z.infer<typeof engineFieldSchema>[]) => fields.map((field) => ({
  kind: field.kind, name: field.name, pageNumber: field.page_number, rect: field.rect,
  ...(field.description !== undefined ? { description: field.description } : {}),
  ...(field.required !== undefined ? { required: field.required } : {}),
  ...(field.read_only !== undefined ? { readOnly: field.read_only } : {}),
  ...(field.default_value !== undefined ? { defaultValue: field.default_value } : {}),
  ...(field.options !== undefined ? {
    options: field.options.map(o => ({
      value: o.value, label: o.label,
      ...(o.rect ? { rect: o.rect } : {}),
      ...(o.page_number !== undefined ? { pageNumber: o.page_number } : {}),
      ...(o.tab_index !== undefined ? { tabIndex: o.tab_index } : {})
    }))
  } : {}),
  ...(field.date_format !== undefined ? { dateFormat: field.date_format } : {}),
  ...(field.format !== undefined ? { format: field.format } : {}),
  ...(field.calculation !== undefined ? { calculation: field.calculation } : {}),
  ...(field.allow_override !== undefined ? { allowOverride: field.allow_override } : {}),
  ...(field.tab_index !== undefined ? { tabIndex: field.tab_index } : {}),
  ...(field.widgets !== undefined ? {
    widgets: field.widgets.map(w => ({
      pageNumber: w.page_number, rect: w.rect,
      ...(w.tab_index !== undefined ? { tabIndex: w.tab_index } : {})
    }))
  } : {})
}))

/** Validate the engine preview against the request; the PNG is returned separately. */
export function parseFormAuthorPreview(value: unknown, fields: FormAuthorFields,
  previewPageNumber: number, sourceSha256: string): { pngBase64: string; metadata: object } {
  const result = enginePreviewSchema.parse(value)
  if (result.source_sha256 !== sourceSha256 || !formAuthorMatches(result, fields, previewPageNumber)) {
    throw new Error('FORM_SOURCE_CHANGED')
  }
  const png = Buffer.from(result.page_png, 'base64')
  if (png.length === 0 || png.length > FORM_AUTHOR_MAX_PNG_BYTES ||
      !png.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) ||
      png.toString('base64') !== result.page_png) {
    throw new Error('FORM_RENDER_MISMATCH')
  }
  return {
    pngBase64: result.page_png,
    metadata: {
      sourceSha256: result.source_sha256, previewId: result.preview_id,
      pageCount: result.page_count, previewPageNumber: result.preview_page_number,
      fields: publicFields(result.fields)
    }
  }
}

/** Validate the engine apply reply against the request that produced it. */
export function parseFormAuthorApply(value: unknown, fields: FormAuthorFields,
  previewPageNumber: number, sourceSha256: string, previewId: string): FormAuthorApply {
  const result = engineApplySchema.parse(value)
  if (result.source_sha256 !== sourceSha256 || result.preview_id !== previewId ||
      !formAuthorMatches(result, fields, previewPageNumber)) {
    throw new Error('FORM_SOURCE_CHANGED')
  }
  return result
}

export function publicFormAuthorApply(result: FormAuthorApply, outputPath: string): object {
  return {
    sourceSha256: result.source_sha256, previewId: result.preview_id,
    pageCount: result.page_count, previewPageNumber: result.preview_page_number,
    fields: publicFields(result.fields), outputPath, outputSha256: result.output_sha256
  }
}

const FORM_AUTHOR_ERRORS = new Set([
  'FORM_UNSAFE_DOCUMENT', 'FORM_UNSUPPORTED_FIELD', 'FORM_UNSUPPORTED_PAGE', 'FORM_SOURCE_CHANGED',
  'FORM_INVALID_VALUE', 'FORM_NAME_CONFLICT', 'FORM_OUTPUT_EXISTS', 'FORM_RENDER_MISMATCH',
  'FORM_WRITE_FAILED', 'FORM_PROTECTED_FIELD', 'FORM_INVALID_DATE',
  'FORM_CALC_CYCLE', 'FORM_CALC_UNKNOWN_REF', 'FORM_CALC_DIV_ZERO',
  'FORM_CALC_OVERFLOW', 'FORM_CALC_INVALID_INPUT', 'FORM_CALC_INVALID_SPEC'
])

export function safeFormAuthorError(value: unknown): string {
  const message = typeof value === 'string' ? value : ''
  const code = message.match(/\bFORM_[A-Z_]+\b/)?.[0]
  return code && FORM_AUTHOR_ERRORS.has(code) ? code : 'FORM_OPERATION_REFUSED'
}
