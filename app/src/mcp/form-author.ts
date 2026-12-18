/** Public contract for authoring AcroForm fields (FORM-03 / FORM-04 / FORM-05).
 *
 * Inputs and results are camelCase. The engine's snake_case reply is parsed
 * strictly here and only whitelisted scalars cross the MCP boundary; the page
 * raster is returned as one PNG image part, never inside the text. */
import { z } from 'zod'
import { formCalculationSpecSchema, formDateFormatSchema, formFormatSpecSchema,
  formTabOrderModeSchema } from '../shared/form-author'

export const FORM_AUTHOR_MAX_FIELDS = 100
export const FORM_AUTHOR_MAX_PNG_BYTES = 1_500_000

const shaSchema = z.string().regex(/^[a-f0-9]{64}$/i)
const pageSchema = z.number().int().min(1).max(1_000_000)
const nameSchema = z.string().min(1).max(120)
  .regex(/^[\x21-\x2d\x2f-\x7e](?:[\x20-\x2d\x2f-\x7e]*[\x21-\x2d\x2f-\x7e])?$/,
    'printable ASCII without periods or edge spaces')
const safeTextSchema = z.string().max(256).regex(/^[\x20-\x7e]*$/)
const rectSchema = z.tuple([z.number().finite(), z.number().finite(),
  z.number().finite(), z.number().finite()])
  .refine(([x, y, w, h]) => x >= 0 && y >= 0 && w > 0 && h > 0 &&
    x + w <= 1.000000001 && y + h <= 1.000000001, 'rect must lie inside the page')

const optionInputSchema = z.strictObject({
  value: z.string().min(1).max(120),
  label: z.string().min(1).max(120),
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
  value: z.string().min(1).max(120),
  label: z.string().min(1).max(120),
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
  if (field.kind === 'radio' && (!field.options || field.options.length < 2 || field.options.some(o => !o.rect))) {
    ctx.addIssue({ code: 'custom', path: ['options'], message: 'radio requires at least 2 options with rects' })
  }
  if ((field.kind === 'dropdown' || field.kind === 'choice') && (!field.options || field.options.length < 1)) {
    ctx.addIssue({ code: 'custom', path: ['options'], message: 'dropdown requires at least 1 option' })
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
      return field.kind === wanted.kind && field.name === wanted.name &&
        field.page_number === wanted.pageNumber && field.page_number <= result.page_count &&
        field.rect.every((value, side) => value === wanted.rect[side])
    })
}

const publicFields = (fields: z.infer<typeof engineFieldSchema>[]) => fields.map((field) => ({
  kind: field.kind, name: field.name, pageNumber: field.page_number, rect: field.rect,
  ...(field.description !== undefined ? { description: field.description } : {}),
  ...(field.required !== undefined ? { required: field.required } : {}),
  ...(field.read_only !== undefined ? { readOnly: field.read_only } : {}),
  ...(field.date_format !== undefined ? { dateFormat: field.date_format } : {}),
  ...(field.calculation !== undefined ? { calculation: field.calculation } : {})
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
