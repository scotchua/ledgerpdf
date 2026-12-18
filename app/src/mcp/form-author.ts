/** Public contract for authoring AcroForm fields (FORM-03 / FORM-04 / FORM-05).
 *
 * Inputs and results are camelCase. The engine's snake_case reply is parsed
 * strictly here and only whitelisted scalars cross the MCP boundary; the page
 * raster is returned as one PNG image part, never inside the text. */
import { z } from 'zod'
import { fieldNameSchema, formCalculationSpecSchema, formDateFormatSchema,
  formFormatSpecSchema, formTabOrderModeSchema, safeAsciiTextSchema,
  type FormAuthorTabOrderMode } from '../shared/form-author'

export const FORM_AUTHOR_MAX_FIELDS = 100
export const FORM_AUTHOR_MAX_PNG_BYTES = 1_500_000
/** Documented normalized coordinate comparison tolerance for option/widget/field rect round-trips. */
export const FORM_AUTHOR_RECT_TOLERANCE = 1e-6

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
  tab_order_mode: formTabOrderModeSchema.optional(),
  fields: z.array(engineFieldSchema).min(1).max(FORM_AUTHOR_MAX_FIELDS),
  page_png: z.string().min(1).max(Math.ceil(FORM_AUTHOR_MAX_PNG_BYTES * 4 / 3) + 8)
})

const engineApplySchema = enginePreviewSchema.omit({ page_png: true }).extend({
  output_path: z.string().min(1),
  output_sha256: shaSchema
})

export type FormAuthorApply = z.infer<typeof engineApplySchema>

function sameRect(a: readonly number[], b: readonly number[]): boolean {
  return a.length === 4 && b.length === 4 && a.every((v, i) => Math.abs(v - b[i]) <= FORM_AUTHOR_RECT_TOLERANCE)
}

function deepEqualNormalized(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length &&
      a.every((item, i) => deepEqualNormalized(item, b[i]))
  }
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false
  const ao = a as Record<string, unknown>, bo = b as Record<string, unknown>
  const aKeys = Object.keys(ao).filter(k => ao[k] !== undefined)
  const bKeys = Object.keys(bo).filter(k => bo[k] !== undefined)
  return aKeys.length === bKeys.length &&
    aKeys.every(k => Object.prototype.hasOwnProperty.call(bo, k) && deepEqualNormalized(ao[k], bo[k]))
}

const FORMAT_DEFAULTS = new Map<string, (v: unknown) => boolean>([
  ['currency_symbol', v => v === '$'],
  ['decimals', v => v === 2],
  ['rounding', v => v === 'half_up'],
  ['thousands_sep', v => v === true],
  ['negative_style', v => v === 'minus'],
  ['date_format', v => v === 'YYYY-MM-DD']
])

function calcDefaultsFor(calc: Record<string, unknown>): ReadonlyMap<string, (v: unknown) => boolean> {
  const op = String(calc.op ?? '')
  const defaultBlank = (op === 'sum' || op === 'difference' || op === 'product') ? 'skip' : 'propagate_blank'
  return new Map<string, (v: unknown) => boolean>([
    ['blank_mode', v => v === defaultBlank],
    ['rounding', v => v === 'half_up'],
    ['decimals', v => v === 2],
    ['zero_denominator', v => v === 'error'],
    ['scale', v => v === '1'],
    ['dependencies', v => Array.isArray(v) && v.every(item => typeof item === 'string' && item.length > 0)]
  ])
}

function subsetMatch(
  requested: Record<string, unknown>,
  echoed: Record<string, unknown>,
  allowedDefaults: ReadonlyMap<string, (v: unknown) => boolean> = new Map()
): boolean {
  const reqKeys = Object.keys(requested).filter(k => requested[k] !== undefined)
  const echoKeys = Object.keys(echoed).filter(k => echoed[k] !== undefined)
  return reqKeys.every(k => Object.prototype.hasOwnProperty.call(echoed, k) && deepEqualNormalized(requested[k], echoed[k])) &&
    echoKeys.every(k => {
      if (Object.prototype.hasOwnProperty.call(requested, k)) return true
      const check = allowedDefaults.get(k)
      return check ? check(echoed[k]) : false
    })
}

function formAuthorMatches(
  result: { page_count: number; preview_page_number: number; tab_order_mode?: FormAuthorTabOrderMode; fields: z.infer<typeof engineFieldSchema>[] },
  fields: FormAuthorFields,
  previewPageNumber: number,
  tabOrderMode: FormAuthorTabOrderMode = 'explicit'
): boolean {
  return result.preview_page_number === previewPageNumber &&
    previewPageNumber <= result.page_count &&
    (result.tab_order_mode ?? 'explicit') === tabOrderMode &&
    result.fields.length === fields.length &&
    result.fields.every((field, index) => {
      const wanted = fields[index]
      if (field.kind !== wanted.kind || field.name !== wanted.name ||
          field.page_number !== wanted.pageNumber || field.page_number > result.page_count ||
          !sameRect(field.rect, wanted.rect)) return false
      if ((field.description ?? '') !== (wanted.description ?? '')) return false
      if (Boolean(field.required) !== Boolean(wanted.required) || Boolean(field.read_only) !== Boolean(wanted.readOnly)) return false
      if (field.default_value !== wanted.defaultValue) return false
      if ((field.allow_override ?? true) !== (wanted.allowOverride ?? true)) return false
      if (field.tab_index !== wanted.tabIndex) return false
      if (wanted.kind === 'date' && field.date_format !== (wanted.dateFormat ?? 'YYYY-MM-DD')) return false
      if (wanted.dateFormat !== undefined && field.date_format !== wanted.dateFormat) return false
      if (wanted.format !== undefined && wanted.format.kind !== 'none' && wanted.kind !== 'date') {
        if (!field.format || !subsetMatch(wanted.format as Record<string, unknown>, field.format as Record<string, unknown>, FORMAT_DEFAULTS)) return false
      } else if (wanted.kind !== 'date' && field.format && field.format.kind !== 'none') {
        return false
      }
      if (wanted.calculation !== undefined) {
        const calcRec = wanted.calculation as Record<string, unknown>
        if (!field.calculation || !subsetMatch(calcRec, field.calculation as Record<string, unknown>, calcDefaultsFor(calcRec))) return false
      } else if (field.calculation !== undefined) {
        return false
      }
      if (wanted.options !== undefined) {
        if (!field.options || field.options.length !== wanted.options.length) return false
        for (let j = 0; j < wanted.options.length; j++) {
          const wo = wanted.options[j], eo = field.options[j]
          if (eo.value !== wo.value || eo.label !== wo.label) return false
          if ((eo.page_number ?? field.page_number) !== (wo.pageNumber ?? wanted.pageNumber)) return false
          if (eo.tab_index !== wo.tabIndex) return false
          if (wo.rect ? (!eo.rect || !sameRect(eo.rect, wo.rect)) : eo.rect !== undefined) return false
        }
      } else if (field.options !== undefined) {
        return false
      }
      if (wanted.widgets !== undefined) {
        if (!field.widgets || field.widgets.length !== wanted.widgets.length) return false
        for (let j = 0; j < wanted.widgets.length; j++) {
          const ww = wanted.widgets[j], ew = field.widgets[j]
          if (ew.page_number !== ww.pageNumber || ew.tab_index !== ww.tabIndex || !sameRect(ew.rect, ww.rect)) return false
        }
      } else if (field.widgets !== undefined) {
        return false
      }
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
  previewPageNumber: number, sourceSha256: string,
  tabOrderMode: FormAuthorTabOrderMode = 'explicit'): { pngBase64: string; metadata: object } {
  const result = enginePreviewSchema.parse(value)
  if (result.source_sha256 !== sourceSha256 || !formAuthorMatches(result, fields, previewPageNumber, tabOrderMode)) {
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
      ...(result.tab_order_mode ? { tabOrderMode: result.tab_order_mode } : {}),
      fields: publicFields(result.fields)
    }
  }
}

/** Validate the engine apply reply against the request that produced it. */
export function parseFormAuthorApply(value: unknown, fields: FormAuthorFields,
  previewPageNumber: number, sourceSha256: string, previewId: string,
  tabOrderMode: FormAuthorTabOrderMode = 'explicit'): FormAuthorApply {
  const result = engineApplySchema.parse(value)
  if (result.source_sha256 !== sourceSha256 || result.preview_id !== previewId ||
      !formAuthorMatches(result, fields, previewPageNumber, tabOrderMode)) {
    throw new Error('FORM_SOURCE_CHANGED')
  }
  return result
}

export function publicFormAuthorApply(result: FormAuthorApply, outputPath: string): object {
  return {
    sourceSha256: result.source_sha256, previewId: result.preview_id,
    pageCount: result.page_count, previewPageNumber: result.preview_page_number,
    ...(result.tab_order_mode ? { tabOrderMode: result.tab_order_mode } : {}),
    fields: publicFields(result.fields), outputPath, outputSha256: result.output_sha256
  }
}

const FORM_AUTHOR_ERRORS = new Set([
  'FORM_UNSAFE_DOCUMENT', 'FORM_UNSUPPORTED_FIELD', 'FORM_UNSUPPORTED_PAGE', 'FORM_SOURCE_CHANGED',
  'FORM_INVALID_VALUE', 'FORM_NAME_CONFLICT', 'FORM_OUTPUT_EXISTS', 'FORM_RENDER_MISMATCH',
  'FORM_WRITE_FAILED', 'FORM_PROTECTED_FIELD', 'FORM_INVALID_DATE', 'FORM_ACCESS_DENIED',
  'FORM_CALC_CYCLE', 'FORM_CALC_UNKNOWN_REF', 'FORM_CALC_DIV_ZERO',
  'FORM_CALC_OVERFLOW', 'FORM_CALC_INVALID_INPUT', 'FORM_CALC_INVALID_SPEC'
])

export function safeFormAuthorError(value: unknown): string {
  const message = typeof value === 'string' ? value : ''
  const code = message.match(/\bFORM_[A-Z_]+\b/)?.[0]
  if (code && FORM_AUTHOR_ERRORS.has(code)) return code
  if (/approved|outside|allowlist/i.test(message)) return 'FORM_ACCESS_DENIED'
  if (/already exists|overwrite|replace|same|differ from its source|EEXIST/i.test(message)) return 'FORM_OUTPUT_EXISTS'
  if (/EACCES|EROFS|EPERM|permission denied|read-only/i.test(message)) return 'FORM_WRITE_FAILED'
  if (/changed while|before publication/i.test(message)) return 'FORM_SOURCE_CHANGED'
  return 'FORM_OPERATION_REFUSED'
}
